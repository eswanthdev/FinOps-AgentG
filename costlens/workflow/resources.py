"""Canonical resource evidence, retaining provenance and explicit missing facts."""
from datetime import datetime, timedelta, timezone
from . import storage, actions
from ..agent.authored_rules import _facts
from ..store import transaction, get_meta

SERVICES = {"EbsVolume": "ebs", "Ec2Instance": "ec2", "RdsDbInstance": "rds", "S3Bucket": "s3",
            "AmazonEC2": "ec2", "AmazonRDS": "rds", "AmazonS3": "s3"}
from ..optimization_catalog import service_key


def identity(workspace, account, region, service, resource):
    return storage.digest([workspace, account, region, service, resource])[:32]


def instant(value):
    if not value:
        return None
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00")).replace(tzinfo=timezone.utc) if len(value) == 10 else datetime.fromisoformat(value.replace("Z", "+00:00")).astimezone(timezone.utc)
    except (ValueError, TypeError):
        return None


def missing_reason(row, fields=(), now=None):
    now = now or datetime.now(timezone.utc)
    sources = {row.get("fact_sources", {}).get(f, row.get("source")) for f in fields} or {row.get("source")}
    if any(row.get("source_health", {}).get(s) is False for s in sources):
        return "The latest source refresh failed or was incomplete; retained evidence cannot establish current compliance."
    if row.get("synthetic"):
        return None  # Synthetic demonstrations retain their explicitly displayed observation date.
    stamps = row.get("fact_observed_at", {})
    observations = [instant(stamps.get(f, row.get("observed_at"))) for f in fields] or [instant(row.get("observed_at"))]
    if any(t is None for t in observations):
        return "Observation timestamp is unavailable."
    if any(t > now+timedelta(minutes=5) or now-t > timedelta(hours=row.get("freshness_hours", 48)) for t in observations):
        return "Configuration evidence is stale; refresh it before establishing compliance."
    return None


def source_status(conn, context, source, complete):
    """Retain the last good facts while explicitly withholding current compliance."""
    for row in storage.objects(conn, "resource", context):
        if source not in {row.get("source"), *row.get("fact_sources", {}).values()}:
            continue
        health = dict(row.get("source_health", {}))
        if health.get(source) is complete:
            continue
        health[source] = complete
        storage.put(conn, "resource", row["id"], dict(row, source_health=health), "source-refresh", row["version"])


def merge(old, incoming):
    """Retain independent facts by observation time, including their provenance."""
    old = old or {}
    payload = {**old, **incoming}
    old_time, new_time = instant(old.get("observed_at")), instant(incoming.get("observed_at"))
    if old_time and (not new_time or old_time > new_time):
        for key in ("observed_at", "source", "relationships", "team", "synthetic"):
            if key in old:
                payload[key] = old[key]
    facts, stamps, sources = dict(old.get("facts", {})), dict(old.get("fact_observed_at", {})), dict(old.get("fact_sources", {}))
    for field, value in incoming.get("facts", {}).items():
        prior = instant(stamps.get(field, old.get("observed_at")))
        if field not in facts or not prior or (new_time and new_time >= prior):
            facts[field], stamps[field], sources[field] = value, incoming.get("observed_at"), incoming.get("source")
    payload.update(facts=facts, fact_observed_at=stamps, fact_sources=sources)
    return payload


def synchronize(conn, context, optimization, governance):
    rows = {}
    synthetic = bool(optimization.get("synthetic_data")) or get_meta(conn, "data_mode") == "synthetic"
    as_of = governance.get("source_snapshot_as_of") or optimization.get("source_snapshot_as_of") or (optimization.get("reference_date") if synthetic else None)
    def add(fact):
        account = fact.get("account_id") or fact.get("account", "")
        resource = fact.get("resource_id", "")
        service = service_key(fact.get("service", ""), fact.get("resource_type", ""), fact.get("resource_arn", ""))
        if not account or not resource or not context.permits(account, fact.get("team", "")):
            return None
        key = identity(context.workspace_id, account, fact.get("region", ""), service, resource)
        row = rows.setdefault(key, dict(account_id=account, resource_id=resource, service=service,
                   region=fact.get("region", ""), team=fact.get("team", ""), facts={}, opportunities=[],
                   relationships=[], source="published-evidence", observed_at=as_of, synthetic=synthetic))
        return row
    for finding in optimization.get("opportunities", []):
        row = add(finding)
        if row is not None:
            row["opportunities"].append(finding)
            row["facts"].update({"account": row["account_id"], "region": row["region"], "resource_id": row["resource_id"]})
    for fact in _facts(governance):
        row = add(fact)
        if row is not None:
            row["facts"].update(fact)
    with transaction(conn):
        for key, row in rows.items():
            old = storage.get(conn, "resource", key)
            row = merge(old, row)
            row = {k: v for k, v in row.items() if k not in ("id", "version", "created_at", "updated_at")}
            if old and storage.digest({k: old.get(k) for k in row}) == storage.digest(row):
                continue
            storage.put(conn, "resource", key, row, "evidence-refresh", old["version"] if old else 0)
        evidence = {f["id"]: f for f in optimization.get("opportunities", [])}
        for row in storage.objects(conn, "action", context):
            if row["source"] == "optimize" and row["source_id"] in evidence:
                actions.refresh(conn, row, evidence[row["source_id"]])
    return len(rows)


def record(conn, context, evidence):
    context.check(evidence)
    for required in ("account_id", "resource_id", "service", "observed_at", "source"):
        if not evidence.get(required):
            raise ValueError(f"Resource evidence requires {required}.")
    key = identity(context.workspace_id, evidence["account_id"], evidence.get("region", ""), evidence["service"], evidence["resource_id"])
    old = storage.get(conn, "resource", key)
    if not instant(evidence["observed_at"]):
        raise ValueError("Resource evidence requires a valid observation timestamp.")
    payload = merge(old, evidence)
    return storage.put(conn, "resource", key, payload, "collector", old["version"] if old else 0)
