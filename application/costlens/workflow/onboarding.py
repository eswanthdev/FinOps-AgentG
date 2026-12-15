"""Resumable, administrator-owned AWS connection validation on the host worker.

No credentials, arbitrary SQL or IAM mutations are accepted from the browser.
Validation uses the worker's deployment role and the production ingestion parser.
"""
import json
import os
import re
from dataclasses import asdict
from datetime import datetime, timedelta, timezone
from urllib.parse import urlparse

from . import storage, worker
from ..ingest.native import SourceRegistration, RegisteredS3Source, ingest_registered
from ..store import connect, transaction

MODULES = ("Visualize", "Optimize", "Govern", "Actions", "Anomalies", "Budgets & forecasting")
IDENTITY = "aws"
TTL = timedelta(hours=24)


class Waiting(ValueError):
    pass


class SetupError(ValueError):
    """An actionable message built solely from trusted configuration checks."""


def instant():
    return datetime.now(timezone.utc)


def timestamp(value):
    result = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if result.tzinfo is None:
        raise ValueError("Evidence timestamps require a timezone.")
    return result


def admin(context):
    context.require("admin")
    if not context.unrestricted or context.teams:
        raise PermissionError("AWS onboarding requires an installation administrator with all-account access.")


def configuration(raw):
    if not isinstance(raw, dict) or set(raw) != {"account_id", "region", "accounts", "sources", "athena"}:
        raise ValueError("Provide the AWS account, region, account scope, sources and Athena connection only.")
    if not isinstance(raw["account_id"], str) or not re.fullmatch(r"\d{12}", raw["account_id"]):
        raise ValueError("The deployment account must be a 12-digit AWS account ID.")
    if not isinstance(raw["region"], str) or not re.fullmatch(r"[a-z]{2}(?:-gov)?-[a-z]+-\d", raw["region"]):
        raise ValueError("Enter an AWS region such as eu-central-1.")
    accounts = raw["accounts"]
    if (not isinstance(accounts, list) or not 1 <= len(accounts) <= 50
            or any(not isinstance(a, str) or not re.fullmatch(r"\d{12}", a) for a in accounts)
            or len(accounts) != len(set(accounts))):
        raise ValueError("Enter 1–50 distinct billing account IDs.")
    items = raw["sources"]
    if not isinstance(items, list) or not 1 <= len(items) <= 10:
        raise ValueError("Register between 1 and 10 export sources, including one CUR source.")
    registrations = []
    fields = {"id", "kind", "bucket", "prefix", "manifest_suffix", "freshness_hours", "discovery"}
    for item in items:
        if not isinstance(item, dict) or set(item)-fields:
            raise ValueError("Unsupported source settings; credentials and roles are configured during deployment.")
        if any(not isinstance(v, str) for k, v in item.items() if k != "freshness_hours"):
            raise ValueError("Source fields must be text, except the freshness interval.")
        if not {"id", "kind", "bucket", "prefix"} <= set(item):
            raise ValueError("Each export needs an ID, kind, bucket and prefix.")
        suffix = item.get("manifest_suffix", "Manifest.json")
        if not re.fullmatch(r"[A-Za-z0-9_.-]{1,100}\.json", suffix):
            raise ValueError("Manifest suffix must be a JSON filename.")
        reg = SourceRegistration(**item, region=raw["region"], accounts=tuple(accounts))
        registrations.append(asdict(reg))
    if len({r["id"] for r in registrations}) != len(registrations) or sum(r["kind"] == "cur" for r in registrations) != 1:
        raise ValueError("Use distinct source IDs and exactly one authoritative CUR export.")
    for index, left in enumerate(registrations):
        for right in registrations[index+1:]:
            if left["bucket"] == right["bucket"] and (left["prefix"].startswith(right["prefix"]) or right["prefix"].startswith(left["prefix"])):
                raise ValueError("Export prefixes must not overlap.")
    athena = raw["athena"]
    if not isinstance(athena, dict) or set(athena) != {"database", "table", "workgroup", "results_uri", "table_uri"}:
        raise ValueError("Provide the Athena database, CUR table, workgroup, table location and results prefix.")
    for key in ("database", "table"):
        if not isinstance(athena[key], str) or not re.fullmatch(r"[a-z][a-z0-9_]{0,127}", athena[key]):
            raise ValueError("Athena database and table names must use lowercase letters, numbers and underscores.")
    if not isinstance(athena["workgroup"], str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,128}", athena["workgroup"]):
        raise ValueError("Invalid Athena workgroup.")
    for key in ("results_uri", "table_uri"):
        uri = athena[key]
        if (not isinstance(uri, str) or not re.fullmatch(r"s3://[a-z0-9][a-z0-9.-]{1,61}[a-z0-9]/[A-Za-z0-9_=/.-]+/", uri)
                or any(p in (".", "..") for p in urlparse(uri).path.split("/"))):
            raise ValueError("Use explicit S3 prefixes ending in / for Athena locations.")
    cur = next(r for r in registrations if r["kind"] == "cur")
    if not athena["table_uri"].startswith(f"s3://{cur['bucket']}/{cur['prefix']}"):
        raise ValueError("The CUR table location must be inside the registered CUR prefix.")
    if urlparse(athena["results_uri"]).netloc in {r["bucket"] for r in registrations}:
        raise ValueError("Athena results must use a separate application-owned bucket.")
    return dict(account_id=raw["account_id"], region=raw["region"], accounts=sorted(accounts), sources=registrations, athena=athena)


def registrations(config):
    return [SourceRegistration(**{**r, "accounts": tuple(r["accounts"])}) for r in config["sources"]]


def active_registrations(conn):
    active = storage.get(conn, "onboarding_active", IDENTITY)
    return registrations(active["config"]) if active else []


def merge_registrations(conn, static):
    result = {r.id: r for r in static}
    for reg in active_registrations(conn):
        if reg.id in result and result[reg.id] != reg:
            raise ValueError("Wizard registration conflicts with an operator-managed source ID.")
        result[reg.id] = reg
    return list(result.values())


def read(conn):
    row = storage.get(conn, "onboarding", IDENTITY) or dict(version=0, status="draft", config=None, checks=[])
    row = dict(row, modules=[{"name": name, "enabled": True} for name in MODULES])
    if row.get("valid_until") and timestamp(row["valid_until"]) <= instant() and row["status"] in ("validated", "ready"):
        row["status"] = "needs_attention"
        row["notice"] = "Validation expired. Run checks again; existing data is retained."
    if row.get("job_id"):
        job = conn.execute("SELECT status,last_error,attempts,updated_at FROM wf_jobs WHERE id=?", (row["job_id"],)).fetchone()
        row["job"] = dict(job) if job else None
        if job and job["status"] == "failed" and row["status"] == "validating":
            row["status"] = "needs_attention"
            row["notice"] = "Validation job exhausted its retries. Check the worker and retry validation."
    return row


def dispatch(conn, context, method, parts, data):
    admin(context)
    if method == "GET" and not parts:
        return read(conn)
    if method != "POST" or len(parts) != 1 or parts[0] not in ("save", "validate", "finish"):
        raise ValueError("Unknown onboarding operation.")
    action = parts[0]
    allowed = {"version", "request_key", "config"} if action == "save" else {"version", "request_key"}
    if set(data)-allowed:
        raise ValueError("Unsupported onboarding fields. Credentials and readiness cannot be supplied by the caller.")
    config = configuration(data.get("config")) if action == "save" else None
    if type(data.get("version")) is not int or data["version"] < 0:
        raise ValueError("A record version is required.")

    def operation():
        old = storage.get(conn, "onboarding", IDENTITY)
        version = old["version"] if old else 0
        if version != data["version"]:
            raise storage.Conflict("Onboarding changed. Reload before saving.")
        if action == "save":
            return storage.put(conn, "onboarding", IDENTITY, dict(config=config, status="draft", checks=[],
                               account_id=config["account_id"]), context.user_id, version)
        if not old:
            raise ValueError("Save the AWS connection first.")
        if action == "validate":
            row = storage.put(conn, "onboarding", IDENTITY, dict(old, status="validating", checks=[], valid_until=None), context.user_id, version)
            job_id = worker.enqueue(conn, "onboarding", {"version": row["version"]+1}, f"validate:{row['version']}")
            return storage.put(conn, "onboarding", IDENTITY, dict(row, job_id=job_id), context.user_id, row["version"])
        if (old["status"] != "validated" or not old.get("valid_until") or timestamp(old["valid_until"]) <= instant()
                or not old.get("checks") or any(c["status"] != "passed" for c in old["checks"])
                or old.get("config_hash") != storage.digest(old["config"])):
            raise ValueError("Run validation and resolve every required check before finishing.")
        active = storage.get(conn, "onboarding_active", IDENTITY)
        storage.put(conn, "onboarding_active", IDENTITY, {"config": old["config"], "account_id": old["account_id"]}, context.user_id,
                    active["version"] if active else 0)
        for reg in registrations(old["config"]):
            worker.enqueue(conn, "source", {"source_id": reg.id}, f"onboarding:{reg.id}:{old['version']}")
        return storage.put(conn, "onboarding", IDENTITY, dict(old, status="ready", activated_at=instant().isoformat()), context.user_id, version)

    return storage.mutate(conn, context, data.get("request_key", ""), {"action": action, "data": data}, operation)


def client(session, service, region):
    from botocore.config import Config
    return session.client(service, region_name=region, config=Config(connect_timeout=4, read_timeout=20, retries={"max_attempts": 2}))


def source_for(reg, session):
    s3 = client(session, "s3", reg.region)
    if reg.discovery == "compute-optimizer-jobs":
        from ..ingest.compute_exports import ComputeOptimizerSource
        return ComputeOptimizerSource(reg, s3, client(session, "compute-optimizer", reg.region))
    return RegisteredS3Source(reg, s3)


def inspect_source(reg, session, now):
    source = source_for(reg, session)
    refs = source.list_deliveries()
    if not refs:
        raise Waiting("No completed delivery found. Check the prefix and wait for the provider's first export.")
    if len(refs) > 100:
        raise ValueError("More than 100 deliveries found. Register a narrower export prefix.")
    # Select by observed modification time, never by lexical execution ID.
    if reg.discovery == "manifest":
        ref = max(refs, key=lambda r: source.s3.head_object(Bucket=reg.bucket, Key=source.key(r.uri))["LastModified"])
    else:
        def updated(ref):
            jobs = source.optimizer.describe_recommendation_export_jobs(jobIds=[ref.uri], maxResults=1)["recommendationExportJobs"]
            return jobs[0]["lastUpdatedTimestamp"]
        ref = max(refs, key=updated)
    snapshot = source.snapshot(ref)
    observed = timestamp(snapshot.get("source_generated_at") or snapshot["manifest"]["modified"])
    if observed > now + timedelta(minutes=5):
        raise ValueError("Delivery timestamp is in the future. Check provider delivery metadata.")
    expires = observed + timedelta(hours=reg.freshness_hours)
    if expires <= now:
        raise Waiting("Latest delivery is stale. Restore export delivery or correct the expected freshness interval.")
    if not snapshot["rows"]:
        raise Waiting("Delivery contains no rows; schema and account coverage cannot yet be established.")
    # Exercise the real adapter against a disposable database; validation cannot
    # retire existing findings, publish evidence or replace a production period.
    stage = connect(":memory:")
    try:
        class SnapshotSource:
            config = reg
            def snapshot(self, _):
                return snapshot
        ingest_registered(stage, SnapshotSource(), ref)
        if reg.kind == "cur":
            accounts = {r[0] for r in stage.execute("SELECT DISTINCT account_id FROM line_items")}
            missing = set(reg.accounts)-accounts
            if missing:
                raise Waiting("No billing rows for expected accounts: " + ", ".join(sorted(missing)) + ". Review the account scope or wait for delivery.")
            through = stage.execute("SELECT MAX(usage_date) FROM line_items").fetchone()[0]
            if now - timestamp(through + "T00:00:00+00:00") > timedelta(hours=reg.freshness_hours+24):
                raise Waiting("Delivery is recent but its billing observations are stale. Include the current reporting period.")
        elif reg.kind != "business-metrics":
            from .normalization import normalize
            for raw in snapshot["rows"]:
                normalize(raw, reg.kind)
    finally:
        stage.close()
    return dict(message=f"Validated {len(snapshot['rows'])} rows across {len(snapshot['objects'])} objects; source reads and decryption succeeded.",
                source_id=reg.id, delivery_id=snapshot["id"], observed_at=observed.isoformat(), valid_until=expires.isoformat(),
                manifest=snapshot["manifest"], objects=snapshot["objects"], period=snapshot.get("period"))


def check_athena(config, session):
    from ..query.athena import AthenaScope, AthenaBackend
    a = config["athena"]
    # A typed internal scope can validate one CUR table without changing the
    # deployed agent's full catalog or accepting browser-authored SQL.
    scope = AthenaScope(region=config["region"], account_id=config["account_id"], workspace_id="onboarding",
                        database=a["database"], workgroup=a["workgroup"], results_uri=a["results_uri"],
                        accounts=tuple(config["accounts"]), tables={"cur": a["table"]}, locations={"cur": a["table_uri"]},
                        max_scan_bytes=10_000_000, timeout_seconds=30, max_rows=1)
    backend = AthenaBackend(scope, client(session, "athena", config["region"]), client(session, "glue", config["region"]))
    rows, evidence = backend._execute("cur", f'SELECT line_item_usage_account_id AS account_id FROM "{a["database"]}"."{a["table"]}" LIMIT 1', [])
    if not rows:
        raise Waiting("The registered Athena CUR table has no rows. Check delivery and partition registration.")
    if rows[0].get("account_id") not in config["accounts"]:
        raise ValueError("Athena returned an account outside the registered billing scope.")
    return dict(message="Bounded CUR query succeeded with enforced encryption, scan limit and results destination.", **evidence)


def deployment_checks(conn, config, static, publication):
    for existing in static:
        for reg in registrations(config):
            if existing.kind == reg.kind == "cur" and existing != reg:
                raise SetupError("An operator-managed CUR source already exists. Reconcile it before activating another export.")
            if existing.id == reg.id and existing != reg:
                raise SetupError("Source ID conflicts with an operator-managed registration.")
    cur = next(r for r in config["sources"] if r["kind"] == "cur")
    exports = {r[0] for r in conn.execute("SELECT DISTINCT export_name FROM deliveries WHERE status='active'")}
    if exports and exports != {cur["id"]}:
        raise SetupError("This database already has another authoritative CUR export. Use a separate customer installation or an operator-reviewed migration.")
    active = storage.get(conn, "onboarding_active", IDENTITY)
    if active and active["config"]["account_id"] != config["account_id"]:
        raise SetupError("A different customer account needs a separate installation.")
    if publication and urlparse(publication["uri"]).netloc in {r["bucket"] for r in config["sources"]}:
        raise SetupError("Application publication must use a separate bucket from customer sources.")
    # Hosted agents have an independently deployed scope. Never mark a new
    # connection ready while agents still point at the previous customer's data.
    from .. import cloud_app
    if cloud_app.enabled() or os.environ.get("COSTLENS_BEHIND_AUTH_PROXY") == "true":
        raw = json.loads(os.environ.get("COSTLENS_ATHENA_SCOPE", "{}"))
        a = config["athena"]
        expected = {"account_id": config["account_id"], "region": config["region"], "database": a["database"],
                    "workgroup": a["workgroup"], "results_uri": a["results_uri"]}
        if (any(raw.get(k) != v for k, v in expected.items()) or sorted(raw.get("accounts", [])) != config["accounts"]
                or raw.get("tables", {}).get("cur") != a["table"] or raw.get("locations", {}).get("cur") != a["table_uri"]):
            raise SetupError("The worker needs the same COSTLENS_ATHENA_SCOPE as the deployed agents, matching this connection. Ask the installation administrator to configure it.")
    return {"message": "Customer boundary, existing registrations and application destinations are compatible."}


def error_message(exc):
    code = getattr(exc, "response", {}).get("Error", {}).get("Code", "")
    if code in ("AccessDenied", "AccessDeniedException", "UnauthorizedOperation", "403"):
        return "Access denied. Check the runtime role, bucket policy, KMS key policy and organization restrictions for this check."
    if code in ("NoSuchKey", "NoSuchBucket", "404"):
        return "Export object or bucket was not found. Check the registration and delivery completeness."
    if isinstance(exc, (Waiting, SetupError)):
        return str(exc)
    # Parser/AWS errors can contain row values or response bodies. Keep those out
    # of persisted reports; the check-specific remedy is safe to show.
    if isinstance(exc, (ValueError, PermissionError)):
        return "Validation failed. Check the source schema, account scope, delivery consistency and configured destinations."
    return "AWS validation could not complete. Check runtime credentials, connectivity and worker dependencies, then retry."


def validate_job(conn, payload, session, static=(), publication=None):
    row = storage.get(conn, "onboarding", IDENTITY)
    if not row or row["version"] != payload["version"] or row["status"] != "validating":
        return  # Saved edits or a newer job invalidate this result.
    config, now, checks = row["config"], instant(), []

    def check(name, operation, remedy):
        try:
            detail = operation()
            checks.append(dict(name=name, status="passed", **detail))
            return True
        except Exception as exc:
            checks.append(dict(name=name, status="waiting" if isinstance(exc, Waiting) else "failed", message=error_message(exc), remedy=remedy))
            return False

    def identity():
        actual = client(session, "sts", config["region"]).get_caller_identity()
        if actual["Account"] != config["account_id"]:
            raise PermissionError("Deployment account mismatch.")
        return dict(message="Worker credentials match the deployment account.", account_id=actual["Account"], principal=actual["Arn"])

    if check("AWS identity", identity, "Confirm the deployment account and the worker's IAM role. No access keys are needed in the wizard."):
        check("Installation compatibility", lambda: deployment_checks(conn, config, static, publication),
              "Use one authoritative CUR export per customer database; align the worker and deployed agent scopes and keep output buckets separate.")
        for reg in registrations(config):
            check("Export: " + reg.id, lambda reg=reg: inspect_source(reg, session, now),
                  f"Check s3:ListBucket/GetObject and kms:Decrypt where needed on s3://{reg.bucket}/{reg.prefix}; supply a supported complete delivery and all expected billing accounts.")
        check("Athena query", lambda: check_athena(config, session),
              "Register the exact CUR table/partitions. Enforce workgroup results, expected owner, encryption and a scan cutoff of at most 10 MB. Grant query and result-read access.")
    status = "needs_attention" if any(c["status"] == "failed" for c in checks) else "waiting_for_data" if any(c["status"] == "waiting" for c in checks) else "validated"
    active = storage.get(conn, "onboarding_active", IDENTITY)
    if status == "validated" and active and storage.digest(active["config"]) == storage.digest(config):
        status = "ready"
    deadline = min([now+TTL] + [timestamp(c["valid_until"]) for c in checks if c.get("valid_until")])
    with transaction(conn):
        current = storage.get(conn, "onboarding", IDENTITY)
        if current["version"] != row["version"]:
            return
        storage.put(conn, "onboarding", IDENTITY, dict(row, status=status, checks=checks, checked_at=now.isoformat(),
                    valid_until=deadline.isoformat(), config_hash=storage.digest(config)), "onboarding-worker", row["version"])


def schedule_revalidation(conn):
    """Recheck expired connections and retry missing data/access once an hour."""
    row = storage.get(conn, "onboarding", IDENTITY)
    if not row or row["status"] not in ("ready", "waiting_for_data", "needs_attention"):
        return
    due = timestamp(row["valid_until"]) if row["status"] == "ready" else timestamp(row["checked_at"])+timedelta(hours=1)
    if due > instant():
        return
    with transaction(conn):
        job_id = worker.enqueue(conn, "onboarding", {"version": row["version"]+1}, f"health:{row['version']}")
        storage.put(conn, "onboarding", IDENTITY, dict(row, status="validating", job_id=job_id), "onboarding-worker", row["version"])
