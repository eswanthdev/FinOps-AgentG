"""CostLens's Optimize rules, kept out of the code (owner's decision, 29 December 2026).

Every rule CostLens checks for AWS, Azure, Google Cloud and Kubernetes is a document in one DynamoDB table, with the cloud as the
partition key, so one cloud's rules are one quick query:

    pk = "aws" | "azure" | "gcp" | "k8s"     sk = "<rule id>"            the rule as it is now
                                               sk = "<rule id>#v000007"    each earlier version, kept for history and roll back

A second index, "by-service", is keyed by svc = "<cloud>#<service>" (aws#rds, azure#virtual-machine, k8s#k8s-workload) and the rule
id, so one service's rules are one query (owner's decision, 29 December 2026). Only the current version of a rule carries svc, so
earlier versions stay out of the index. The service is worked out from the rule (service_of), never typed in.

A document says what the rule is called and tells people, whether it is on, its thresholds and its sources. The code keeps only the
routines that measure (the bill queries, the metrics, the price lookups) and the allowed range of each threshold: a rule naming a
routine the code does not have is listed as not evaluated, so an edit can never produce an unmeasured recommendation.

Only the CostLens team edits rules (COSTLENS_RULE_EDITORS, set by the operator on the stack): customers and their administrators read
them. Every edit is a new version, conditional on the one the editor saw.

Where the rules come from:
  * COSTLENS_RULES_STORE: the table. Each successful read is also kept in S3 (rules/<cloud>.json beside the state), and used if the
    table cannot be read, with an alarm (RulesUnavailable). There is no copy in the code to fall back to.
  * COSTLENS_RULES_DIR: a folder of <cloud>.json files, for running CostLens locally and for the tests.
"""
from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import threading
import time
from datetime import datetime, timezone
from pathlib import Path

log = logging.getLogger("costlens.rules")
CLOUDS = ("aws", "azure", "gcp", "k8s")
READ_SECONDS = 60
_CACHE: dict[str, tuple[float, list[dict], str]] = {}
_LOCK = threading.Lock()


class RulesUnavailable(RuntimeError):
    """No rules could be read: not from the table, not from its last copy."""


def kind() -> str:
    if os.environ.get("COSTLENS_RULES_STORE", "").strip():
        return "dynamodb"
    if os.environ.get("COSTLENS_RULES_DIR", "").strip():
        return "folder"
    return "none"


def source(cloud: str) -> dict:
    found = _CACHE.get(cloud)
    return {"type": found[2] if found else kind(), "table": os.environ.get("COSTLENS_RULES_STORE", "").strip() or None, "cloud": cloud}


def _client():
    import boto3
    from botocore.config import Config
    return boto3.client("dynamodb", config=Config(connect_timeout=3, read_timeout=10, retries={"max_attempts": 3, "mode": "adaptive"}))


def _table() -> str:
    return os.environ["COSTLENS_RULES_STORE"].strip()


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _query(db, cloud: str) -> list[dict]:
    items, start = [], None
    while True:
        request = {"TableName": _table(), "KeyConditionExpression": "pk = :p", "ExpressionAttributeValues": {":p": {"S": cloud}}}
        if start:
            request["ExclusiveStartKey"] = start
        page = db.query(**request)
        items += page.get("Items", [])
        start = page.get("LastEvaluatedKey")
        if not start:
            return items


INDEX = "by-service"


def slug(text) -> str:
    return re.sub(r"[^a-z0-9]+", "-", str(text or "").lower()).strip("-") or "other"


def service_of(cloud: str, doc: dict) -> str:
    """The service a rule belongs to: AWS by its service (after the code's moves, such as EBS into EC2-Other), Azure and Google Cloud
    by the kind of resource it checks, Kubernetes by its family. Settings documents are "settings"."""
    if str(doc.get("id", "")).startswith("_"):
        return "settings"
    if cloud == "aws":
        from .query.optimization_rules import seed_service
        return slug(seed_service(str(doc.get("id")), str(doc.get("service") or "other").strip().lower()))
    return slug(doc.get("resource") or doc.get("family") or doc.get("service"))


def svc(cloud: str, doc: dict) -> dict:
    return {"S": f"{cloud}#{service_of(cloud, doc)}"}


def _doc(item: dict) -> dict:
    doc = json.loads(item["doc"]["S"])
    return {**doc, "version": int(item.get("version", {}).get("N", "1")), "edited_by": item.get("edited_by", {}).get("S"),
            "edited_at": item.get("edited_at", {}).get("S")}


def _snapshot_key(cloud: str):
    uri = os.environ.get("COSTLENS_STATE_URI", "").strip()
    if not uri.startswith("s3://"):
        return None
    bucket, _, key = uri[5:].partition("/")
    return bucket, f"rules/{cloud}.json"


def _keep_snapshot(cloud: str, docs: list[dict]) -> None:
    where = _snapshot_key(cloud)
    if not where:
        return
    try:
        import boto3
        boto3.client("s3").put_object(Bucket=where[0], Key=where[1], Body=json.dumps(docs, sort_keys=True).encode(), ServerSideEncryption="AES256",
                                      ContentType="application/json")
    except Exception as exc:  # noqa: BLE001 - the table still has them; the next read tries again
        log.error("the last copy of the %s rules was not kept: %s", cloud, type(exc).__name__)


def _last_snapshot(cloud: str) -> list[dict] | None:
    where = _snapshot_key(cloud)
    if not where:
        return None
    try:
        import boto3
        return json.loads(boto3.client("s3").get_object(Bucket=where[0], Key=where[1])["Body"].read())
    except Exception:  # noqa: BLE001
        return None


def _read(cloud: str) -> tuple[list[dict], str]:
    mode = kind()
    if mode == "folder":
        path = Path(os.environ["COSTLENS_RULES_DIR"]) / f"{cloud}.json"
        return (json.loads(path.read_text(encoding="utf-8")) if path.is_file() else []), "folder"
    if mode == "none":
        raise RulesUnavailable("No rules source is set up: COSTLENS_RULES_STORE (the table) or COSTLENS_RULES_DIR (a folder).")
    try:
        docs = [_doc(i) for i in _query(_client(), cloud) if "#v" not in i["sk"]["S"]]
    except Exception as exc:  # noqa: BLE001 - fall back to the last copy read
        from . import records
        records.metric("RulesUnavailable")
        kept = _last_snapshot(cloud)
        if kept is None:
            raise RulesUnavailable(f"The {cloud} rules could not be read ({type(exc).__name__}) and there is no last copy.") from exc
        log.error("the %s rules table could not be read (%s); its last copy is used", cloud, type(exc).__name__)
        return kept, "last copy"
    docs.sort(key=lambda d: d["id"])
    return docs, "dynamodb"


def documents(cloud: str) -> list[dict]:
    """Every rule of one cloud, on or off, as it is now. Read again at most once a minute."""
    if cloud not in CLOUDS:
        raise ValueError(f"unknown cloud {cloud!r}")
    with _LOCK:
        hit = _CACHE.get(cloud)
        if hit and time.monotonic() - hit[0] < READ_SECONDS:
            return hit[1]
    docs, how = _read(cloud)
    digest = hashlib.sha256(json.dumps(docs, sort_keys=True, default=str).encode()).hexdigest()
    with _LOCK:
        before = _CACHE.get(cloud)
        _CACHE[cloud] = (time.monotonic(), docs, how)
    if how == "dynamodb" and docs and (not before or hashlib.sha256(json.dumps(before[1], sort_keys=True, default=str).encode()).hexdigest() != digest):
        _keep_snapshot(cloud, docs)
    return docs


def by_id(cloud: str) -> dict[str, dict]:
    return {d["id"]: d for d in documents(cloud)}


def forget() -> None:
    """Drop what was read, so the next look reads the rules again (after an edit, and in tests)."""
    with _LOCK:
        _CACHE.clear()


def param(cloud: str, rule_id: str, name: str, default=None):
    """One threshold of one rule, as the table has it."""
    return (by_id(cloud).get(rule_id) or {}).get("parameters", {}).get(name, default)


def on(cloud: str, rule_id: str) -> bool:
    found = by_id(cloud).get(rule_id)
    return bool(found) and found.get("enabled", True) is not False


# ------------------------------------------------------------------ editing (the CostLens team only)

def editors() -> set[str]:
    return {e.strip().lower() for e in os.environ.get("COSTLENS_RULE_EDITORS", "").split(",") if e.strip()}


def may_edit(email: str | None) -> bool:
    return bool(email) and email.strip().lower() in editors()


EDITABLE = ("title", "action", "why", "confidence", "risk", "effort", "enabled", "parameters", "sources", "note")


def write(cloud: str, rule_id: str, changes: dict, by: str, note: str, expect_version: int, db=None) -> dict:
    """A new version of one rule. Fails if someone saved a newer version since the editor read it."""
    if kind() != "dynamodb":
        raise ValueError("Rules can be changed only where they are kept in the rules table.")
    if not note or len(note) > 500:
        raise ValueError("Say why the rule changes (up to 500 characters).")
    unknown = set(changes) - set(EDITABLE)
    if unknown:
        raise ValueError(f"These cannot be changed: {', '.join(sorted(unknown))}.")
    db = db or _client()
    found = db.get_item(TableName=_table(), Key={"pk": {"S": cloud}, "sk": {"S": rule_id}}, ConsistentRead=True).get("Item")
    if not found:
        raise ValueError("There is no such rule.")
    current = _doc(found)
    if current["version"] != expect_version:
        raise ValueError("Someone changed this rule since you opened it. Open it again.")
    if "parameters" in changes:
        old = current.get("parameters") or {}
        new = changes["parameters"]
        if not isinstance(new, dict) or set(new) - set(old):
            raise ValueError("Only the rule's own thresholds can be changed.")
        for k, v in new.items():
            if type(v) is not type(old[k]) and not (isinstance(v, (int, float)) and isinstance(old[k], (int, float)) and not isinstance(v, bool)):
                raise ValueError(f"Threshold {k} must stay a {type(old[k]).__name__}.")
        changes = {**changes, "parameters": {**old, **new}}
    doc = {k: v for k, v in current.items() if k not in ("version", "edited_by", "edited_at")} | changes
    doc["note"] = note
    version, now = current["version"] + 1, _now()
    body = json.dumps(doc, sort_keys=True)
    if len(body) > 300_000:
        raise ValueError("The rule is too large.")
    keep = {"pk": {"S": cloud}, "sk": {"S": f"{rule_id}#v{current['version']:06d}"}, "doc": found["doc"], "version": found.get("version", {"N": "1"}),
            "edited_by": found.get("edited_by", {"S": ""}), "edited_at": found.get("edited_at", {"S": ""})}
    db.transact_write_items(TransactItems=[
        {"Put": {"TableName": _table(), "Item": keep, "ConditionExpression": "attribute_not_exists(sk)"}},
        {"Put": {"TableName": _table(), "Item": {"pk": {"S": cloud}, "sk": {"S": rule_id}, "doc": {"S": body}, "version": {"N": str(version)},
                                                 "edited_by": {"S": by}, "edited_at": {"S": now}, "svc": svc(cloud, doc)},
                 "ConditionExpression": "version = :v", "ExpressionAttributeValues": {":v": {"N": str(current["version"])}}}}])
    forget()
    return {**doc, "version": version, "edited_by": by, "edited_at": now}


def services(cloud: str) -> list[dict]:
    """Each service of one cloud with how many rules it has and how many are on, from the rules already read."""
    found: dict[str, list] = {}
    for d in documents(cloud):
        if not d["id"].startswith("_"):
            found.setdefault(service_of(cloud, d), []).append(d)
    return [{"service": k, "rules": len(v), "on": sum(1 for d in v if d.get("enabled", True) is not False)}
            for k, v in sorted(found.items(), key=lambda kv: (-len(kv[1]), kv[0]))]


def of_service(cloud: str, service: str, db=None) -> list[dict]:
    """One service's rules: a query on the by-service index of the table, or the rules already read where there is no table."""
    if kind() != "dynamodb":
        return [d for d in documents(cloud) if service_of(cloud, d) == service]
    db = db or _client()
    items, start = [], None
    while True:
        request = {"TableName": _table(), "IndexName": INDEX, "KeyConditionExpression": "svc = :s",
                   "ExpressionAttributeValues": {":s": {"S": f"{cloud}#{service}"}}}
        if start:
            request["ExclusiveStartKey"] = start
        page = db.query(**request)
        items += page.get("Items", [])
        start = page.get("LastEvaluatedKey")
        if not start:
            return sorted((_doc(i) for i in items), key=lambda d: d["id"])


def history(cloud: str, rule_id: str, db=None) -> list[dict]:
    db = db or _client()
    items = db.query(TableName=_table(), KeyConditionExpression="pk = :p AND begins_with(sk, :s)",
                     ExpressionAttributeValues={":p": {"S": cloud}, ":s": {"S": f"{rule_id}#v"}}).get("Items", [])
    return sorted((_doc(i) for i in items), key=lambda d: -d["version"])


def seed(cloud: str, docs: list[dict], by: str = "CostLens", db=None) -> dict:
    """Put in the rules the table does not have yet. A rule already there, edited or not, is never touched."""
    db = db or _client()
    have = {i["sk"]["S"] for i in _query(db, cloud)}
    added = 0
    for doc in docs:
        if doc["id"] in have:
            continue
        db.put_item(TableName=_table(), Item={"pk": {"S": cloud}, "sk": {"S": doc["id"]}, "doc": {"S": json.dumps(doc, sort_keys=True)},
                                              "version": {"N": "1"}, "edited_by": {"S": by}, "edited_at": {"S": _now()}, "svc": svc(cloud, doc)},
                    ConditionExpression="attribute_not_exists(sk)")
        added += 1
    forget()
    return {"cloud": cloud, "added": added, "already_there": len(docs) - added}


# ------------------------------------------------------------------ views the Azure and Google Cloud checks use

class Texts:
    """id -> (title, action, confidence, why, risk, effort, kind of resource) for the rules that are on, read from the store each time.
    Settings documents (ids starting with "_") are not rules. A title may name its thresholds: "older than {old_snapshot_days} days"."""

    FIELDS = ("title", "action", "confidence", "why", "risk", "effort", "resource")

    def __init__(self, cloud: str):
        self.cloud = cloud

    def _live(self) -> dict[str, dict]:
        return {i: d for i, d in by_id(self.cloud).items() if not i.startswith("_") and d.get("enabled", True) is not False}

    @staticmethod
    def _row(doc: dict) -> tuple:
        params = doc.get("parameters") or {}
        try:
            title = str(doc.get("title") or doc["id"]).format(**params)
        except (KeyError, IndexError, ValueError):
            title = str(doc.get("title") or doc["id"])
        return (title, *(str(doc.get(f) or "") for f in Texts.FIELDS[1:]))

    def __getitem__(self, rule_id: str) -> tuple:
        return self._row(self._live()[rule_id])

    def get(self, rule_id: str, default=None):
        doc = self._live().get(rule_id)
        return default if doc is None else self._row(doc)

    def __contains__(self, rule_id) -> bool:
        return rule_id in self._live()

    def __iter__(self):
        return iter(sorted(self._live()))

    def __len__(self) -> int:
        return len(self._live())

    def keys(self):
        return list(self)

    def items(self):
        return [(i, self._row(d)) for i, d in sorted(self._live().items())]


class Links:
    """id -> the rule's first source link, for "Learn more"."""

    def __init__(self, cloud: str):
        self.cloud = cloud

    def _all(self) -> dict[str, str]:
        return {i: d["sources"][0] for i, d in by_id(self.cloud).items() if not i.startswith("_") and d.get("sources")}

    def get(self, rule_id: str, default=None):
        return self._all().get(rule_id, default)

    def __contains__(self, rule_id) -> bool:
        return rule_id in self._all()

    def __iter__(self):
        return iter(sorted(self._all()))

    def __len__(self) -> int:
        return len(self._all())


def setting(cloud: str, name: str, default=None):
    """A threshold every check of one cloud shares (the "_settings" document)."""
    return param(cloud, "_settings", name, default)
