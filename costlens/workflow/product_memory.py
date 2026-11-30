"""Reviewed architecture memory, separate from conversations and financial facts.

The application database remains authoritative. Remote retrieval is accepted only
when its exact contents match the currently authorized source generation.
"""
import json
import os
import re
from datetime import date, datetime, timedelta

from . import storage
from .access import AccessContext
from . import context as catalog
from ..store import transaction, utc_now

KIND = "product_memory_sync"
MAX_CONTEXT = 80_000
CHUNK_SIZE = 14_000
SCHEMA = "reviewed-product-architecture-v1"
_MEMORY_ID = re.compile(r"(?:arn:aws:bedrock-agentcore:([a-z0-9-]+):\d{12}:memory/)?[a-zA-Z][a-zA-Z0-9_-]{0,99}-[a-zA-Z0-9]{10}")


class PublicationFailed(RuntimeError):
    """Sanitized failure, retried by the leased application worker."""


def configuration():
    if os.environ.get("COSTLENS_PRODUCT_MEMORY_ENABLED") != "true":
        return None
    memory_id = os.environ.get("COSTLENS_PRODUCT_MEMORY_ID", "")
    region = os.environ.get("COSTLENS_PRODUCT_MEMORY_REGION", "")
    match = _MEMORY_ID.fullmatch(memory_id)
    if not match or not re.fullmatch(r"[a-z]{2}-[a-z]+-[1-9]", region) or (match[1] and match[1] != region):
        raise ValueError("Configure an existing product memory ID and matching AWS region.")
    return dict(memory_id=memory_id, region=region)


def _client(config):
    import boto3
    from botocore.config import Config
    return boto3.Session(profile_name=os.environ.get("COSTLENS_AWS_PROFILE") or None).client(
        "bedrock-agentcore", region_name=config["region"],
        config=Config(connect_timeout=3, read_timeout=20, retries={"total_max_attempts": 2}))


def _strings(value):
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict):
        for item in value.values():
            yield from _strings(item)
    elif isinstance(value, list):
        for item in value:
            yield from _strings(item)


def snapshot(conn, context, product_id):
    """Only current user-reviewed diagram interpretations enter the snapshot."""
    product = catalog.product_evidence(conn, context, product_id)
    if product is None:
        raise ValueError("Archived products cannot provide current architecture memory.")
    from .diagram_interpretation import accepted_for_product
    diagrams = accepted_for_product(conn, context, product_id)
    if len(diagrams) > 20:
        raise ValueError("This product exceeds the 20-diagram context limit; split it into smaller products.")
    sources = []
    for row in sorted(diagrams, key=lambda r: (r["diagram_id"], r["id"])):
        source = {k: row[k] for k in ("id", "version", "diagram_id", "diagram_version", "product_id",
            "product_version", "source_sha256", "account_id", "account_ids", "team", "workspace_id",
            "reviewed_by", "reviewed_at", "extraction")}
        source.update({k: row[k] for k in ("source_title", "source_reviewed_on", "source_review_after_days") if k in row})
        sources.append(source)
    # Company-wide context is deliberately excluded: it has a broader read scope
    # than a product. It is added locally only after each caller is authorized.
    body = dict(schema=SCHEMA, product=product, diagrams=sources, documented_only=True,
                live_evidence=False, financial_authority=False)
    from ..agent.orchestrator import redact
    if any(redact(value) != value or "-----BEGIN " in value for value in _strings(body)):
        raise ValueError("Reviewed context may contain credentials. Remove them before using architecture memory.")
    text = storage.encode(body)
    if len(text) > MAX_CONTEXT:
        raise ValueError("Reviewed product context exceeds 80,000 characters; reduce or split the product context.")
    return dict(body=body, text=text, generation=storage.digest(body), eligible=bool(sources))


def namespace(context, product_id, generation):
    workspace = storage.digest(context.workspace_id)[:32]
    return f"/costlens/architecture/{workspace}/{product_id}/{generation}/"


def _sync_id(context, product_id, generation, config):
    return storage.digest([context.workspace_id, product_id, generation, config])[:40]


def _rows(conn, context, product_id):
    return [r for r in storage.objects(conn, KIND, context)
            if r.get("workspace_id") == context.workspace_id and r.get("product_id") == product_id]


def _status(conn, context, product_id, value, config):
    rows = _rows(conn, context, product_id)
    current = next((r for r in rows if r["generation"] == value["generation"] and r["destination"] == config), None) if config else None
    state = "off" if config is None else "blocked" if not value["eligible"] else "stale" if rows and current is None else "configured"
    reason = "Product memory is not enabled for this installation." if config is None else "Accept a current diagram interpretation before publishing memory." if not value["eligible"] else "Reviewed context has not been published yet."
    active_job = False
    if current and value["eligible"]:
        state = current["status"]
        reason = current.get("reason", "")
        job = conn.execute("SELECT status FROM wf_jobs WHERE id=?", (current.get("job_id", ""),)).fetchone()
        active_job = bool(job and job["status"] in ("pending", "running"))
        if state == "pending" and job and job["status"] == "failed":
            state, reason = "failed", "The publication worker exhausted its retries. Queue another sync after correcting access."
    return dict(configured=config is not None, status=state, current=state == "ready",
                can_sync=config is not None and value["eligible"] and context.role != "viewer" and state != "ready" and not active_job,
                product_version=value["body"]["product"]["version"], generation=value["generation"],
                accepted_diagrams=len(value["body"]["diagrams"]), reason=reason,
                job_id=(current or {}).get("job_id"), last_synced_at=(current or {}).get("published_at"))


def status(conn, context, product_id):
    product = storage.get(conn, "product_context", product_id)
    catalog.check_product(context, product)
    config = None
    try:
        config = configuration()
        value = snapshot(conn, context, product_id)
        return _status(conn, context, product_id, value, config)
    except ValueError as exc:
        return dict(configured=config is not None, status="blocked", current=False, can_sync=False,
                    product_version=product["version"], generation=None, accepted_diagrams=0,
                    reason=str(exc), job_id=None, last_synced_at=None)


def _enqueue(conn, context, product_id, value, config):
    from .worker import enqueue
    identity = _sync_id(context, product_id, value["generation"], config)
    old = storage.get(conn, KIND, identity)
    if old and old["status"] == "ready":
        return _status(conn, context, product_id, value, config)
    if old:
        job = conn.execute("SELECT status FROM wf_jobs WHERE id=?", (old.get("job_id", ""),)).fetchone()
        if job and job["status"] in ("pending", "running"):
            return _status(conn, context, product_id, value, config)
    # Stable request time/token and exact bytes survive timeout-after-write.
    captured_at = old["captured_at"] if old else utc_now()
    payload = dict(sync_id=identity, workspace_id=context.workspace_id)
    job_id = enqueue(conn, "product_memory", payload, [identity, (old or {}).get("version", 0)])
    product = value["body"]["product"]
    row = dict(workspace_id=context.workspace_id, account_id=product["account_id"], account_ids=product["account_ids"],
               team=product["team"], product_id=product_id, product_version=product["version"],
               generation=value["generation"], namespace=namespace(context, product_id, value["generation"]),
               snapshot=value["body"], destination=config, authorization=context.to_dict(), captured_at=captured_at,
               record_ids=(old or {}).get("record_ids", {}), batch_round=(old or {}).get("batch_round", 0),
               status="pending", reason="Reviewed context is queued for AgentCore Memory.", job_id=job_id)
    storage.put(conn, KIND, identity, row, context.user_id, (old or {}).get("version", 0))
    return _status(conn, context, product_id, value, config)


def request_publish(conn, context, product_id, version, request_key):
    context.require("write")
    if type(version) is not int or version < 1:
        raise ValueError("The current product version is required.")
    def operation():
        config = configuration()
        if config is None:
            raise ValueError("Product memory is not enabled for this installation.")
        value = snapshot(conn, context, product_id)
        if value["body"]["product"]["version"] != version:
            raise storage.Conflict("Product context changed. Reload before syncing memory.")
        if not value["eligible"]:
            raise ValueError("Accept a current diagram interpretation before publishing memory.")
        return _enqueue(conn, context, product_id, value, config)
    return storage.mutate(conn, context, request_key, dict(operation="publish_product_memory", product_id=product_id, version=version), operation)


def auto_enqueue(conn, context, product_id):
    """Caller owns transaction; failed eligibility never rolls back reviewed edits."""
    context.require("write")
    try:
        config = configuration()
        if config is None:
            return dict(status="off", queued=False)
        value = snapshot(conn, context, product_id)
        if not value["eligible"]:
            return dict(status="blocked", queued=False, reason="No current accepted diagram interpretation.")
        return _enqueue(conn, context, product_id, value, config)
    except (ValueError, PermissionError) as exc:
        return dict(status="blocked", queued=False, reason=str(exc))


def _access(row):
    raw = row["authorization"]
    return AccessContext(**{**raw, "accounts": tuple(raw["accounts"]), "teams": tuple(raw["teams"])})


def _current(conn, row):
    context = _access(row)
    catalog.check_product(context, row)
    value = snapshot(conn, context, row["product_id"])
    return value["eligible"] and value["generation"] == row["generation"] and configuration() == row["destination"]


def _records(row):
    text = storage.encode(row["snapshot"])
    parts = [text[i:i+CHUNK_SIZE] for i in range(0, len(text), CHUNK_SIZE)]
    return [dict(requestIdentifier=f"part-{i}", namespaces=[row["namespace"]],
                 content={"text": f"{SCHEMA}\ngeneration={row['generation']}\npart={i+1}/{len(parts)}\n" + chunk},
                 timestamp=datetime.fromisoformat(row["captured_at"])) for i, chunk in enumerate(parts)]


def _save_state(conn, row, state, reason, **values):
    current = storage.get(conn, KIND, row["id"])
    if state == "failed" and current["status"] in ("ready", "stale"):
        return current  # A slower failed retry cannot replace an acknowledgement.
    return storage.put(conn, KIND, row["id"], dict(current, status=state, reason=reason, **values),
                       "product-memory-worker", current["version"])


def publish_job(conn, payload, *, client=None):
    if not isinstance(payload, dict) or set(payload) != {"sync_id", "workspace_id"}:
        raise ValueError("Invalid product memory job.")
    row = storage.get(conn, KIND, payload["sync_id"])
    if row is None or row["workspace_id"] != payload["workspace_id"]:
        raise PermissionError("Memory job belongs to another workspace.")
    try:
        valid = _current(conn, row)
    except (ValueError, PermissionError):
        valid = False
    if not valid:
        with transaction(conn):
            _save_state(conn, row, "stale", "Sources, authorization scope or memory configuration changed; publication was skipped.")
        return dict(status="stale")
    if row["status"] == "ready":
        return dict(status="ready")
    records = _records(row)
    acknowledged = row.get("record_ids", {})
    missing = [r for r in records if r["requestIdentifier"] not in acknowledged]
    token = storage.digest([row["id"], row.get("batch_round", 0), [r["requestIdentifier"] for r in missing]])
    try:
        response = (client or _client(row["destination"])).batch_create_memory_records(
            memoryId=row["destination"]["memory_id"], clientToken=token, records=missing)
        expected = {r["requestIdentifier"] for r in missing}
        successful = response.get("successfulRecords", [])
        failed = response.get("failedRecords", [])
        successes = {
                r.get("requestIdentifier") for r in successful if r.get("status") == "SUCCEEDED" and r.get("memoryRecordId")
                }
        failures = {r.get("requestIdentifier") for r in failed if r.get("status") == "FAILED"}
        if (len(successes) != len(successful) or len(failures) != len(failed)
                or successes & failures or successes | failures != expected):
            raise PublicationFailed("AgentCore did not acknowledge every reviewed context record.")
        record_ids = {**acknowledged, **{r["requestIdentifier"]: r["memoryRecordId"] for r in successful}}
        if failures:
            # Explicit record failures can use a new token on the next attempt.
            # Timeouts retain the original token because write outcome is unknown.
            with transaction(conn):
                _save_state(conn, row, "failed", "Some memory records were rejected; only unacknowledged records will be retried.",
                            record_ids=record_ids, batch_round=row.get("batch_round", 0)+1)
            raise PublicationFailed("Some reviewed records were not acknowledged.")
    except Exception:
        with transaction(conn):
            _save_state(conn, row, "failed", "AgentCore Memory publication failed; current reviewed context remains available locally.")
        raise PublicationFailed("AgentCore Memory publication failed.") from None
    with transaction(conn):
        try:
            current = _current(conn, row)
        except (ValueError, PermissionError):
            current = False
        if not current:
            _save_state(conn, row, "stale", "Sources changed during publication; this namespace will not be used for current answers.")
            return dict(status="stale")
        _save_state(conn, row, "ready", "Reviewed context was acknowledged by AgentCore Memory.",
                    published_at=utc_now(), record_ids=record_ids)
    return dict(status="ready", records=len(records))


def _remote_matches(row, client, query):
    expected = {r["content"]["text"] for r in _records(row)}
    seen, token, tokens = set(), None, set()
    for _ in range(3):
        request = dict(memoryId=row["destination"]["memory_id"], namespace=row["namespace"],
                       searchCriteria={"searchQuery": query, "topK": len(expected)}, maxResults=len(expected))
        if token:
            request["nextToken"] = token
        response = client.retrieve_memory_records(**request)
        records = response.get("memoryRecordSummaries")
        if not isinstance(records, list) or len(records) > len(expected):
            return False
        for record in records:
            text = record.get("content", {}).get("text")
            if (record.get("namespaces") != [row["namespace"]] or text not in expected
                    or record.get("memoryRecordId") not in row.get("record_ids", {}).values()):
                return False
            seen.add(text)
        if seen == expected:
            return True
        token = response.get("nextToken")
        if not isinstance(token, str) or not token or len(token) > 4096 or token in tokens:
            break
        tokens.add(token)
    return False


def read_context(conn, context, product_id, query="", *, client=None):
    """Per-request authorization precedes remote reads; no stale cache is trusted."""
    if not isinstance(query, str) or len(query) > 1000:
        raise ValueError("A bounded architecture query is required.")
    product = storage.get(conn, "product_context", product_id)
    catalog.check_product(context, product)
    try:
        value = snapshot(conn, context, product_id)
    except ValueError as exc:
        return dict(status="unavailable", product=None, diagrams=[], company=None, generation=None,
                    memory=dict(status="blocked", source="reviewed_local_context", current=False, reason=str(exc)),
                    documented_only=True, live_evidence=False, financial_authority=False, truncated=True)
    try:
        config = configuration()
        state = _status(conn, context, product_id, value, config)
    except ValueError as exc:
        config = None
        state = dict(status="off", current=False, reason=str(exc))
    remote = False
    if config and state["current"]:
        row = storage.get(conn, KIND, _sync_id(context, product_id, value["generation"], config))
        try:
            # Search only the exact current generation; do not transmit raw user
            # questions (which may themselves contain sensitive information).
            remote = _remote_matches(row, client or _client(config), "Product architecture, dependencies and operating constraints")
        except Exception:
            remote = False
        # Permissions/versions may change while the retrieval is in flight.
        try:
            latest = snapshot(conn, context, product_id)
        except ValueError as exc:
            return dict(status="unavailable", product=None, diagrams=[], company=None, generation=None,
                        memory=dict(status="stale", source="reviewed_local_context", current=False, reason=str(exc)),
                        documented_only=True, live_evidence=False, financial_authority=False, truncated=False)
        if latest["generation"] != value["generation"]:
            value, remote = latest, False
            state = dict(status="stale", current=False, reason="Product context changed during retrieval.")
            if not latest["eligible"]:
                return dict(status="unavailable", product=latest["body"]["product"], diagrams=[], company=None,
                            generation=latest["generation"], memory=dict(state, source="reviewed_local_context"),
                            documented_only=True, live_evidence=False, financial_authority=False, truncated=False)
    company = catalog.company(conn, context)["record"]
    company_unavailable = None
    if company:
        from ..agent.orchestrator import redact
        if any(redact(v) != v or "-----BEGIN " in v for v in _strings(company)):
            company = None
            company_unavailable = "Company context may contain credentials and was excluded from agent context."
    result = {k: value["body"][k] for k in ("product", "diagrams", "documented_only", "live_evidence", "financial_authority")}
    # Review age is a read-time warning, not a change to immutable source content.
    result["diagrams"] = [dict(d) for d in result["diagrams"]]
    for diagram in result["diagrams"]:
        reviewed, days = diagram.get("source_reviewed_on"), diagram.get("source_review_after_days")
        if reviewed and type(days) is int and days > 0:
            diagram["review_due"] = date.fromisoformat(reviewed) + timedelta(days=days) < date.today()
    reason = state["reason"] if not state["current"] or remote else "Remote memory is unavailable or did not match current reviewed sources; using current local context."
    return dict(result, status="ok", generation=value["generation"], company=company, company_unavailable=company_unavailable, truncated=False,
                memory=dict(status=state["status"], source="agentcore_memory" if remote else "reviewed_local_context",
                            current=remote, reason=reason))
