"""Scoped optimization coverage, evidence checks and AWS recommendation refresh."""
from datetime import datetime
from decimal import Decimal, InvalidOperation
import json
import os

from .. import optimization_catalog as catalog
from ..store import utc_now
from . import storage, resources

MAX_PAGES = 5
MAX_ROWS = 500


def configuration(context):
    config = json.loads(os.environ.get("COSTLENS_COLLECTOR_CONFIG", "{}"))
    return dict(accounts=sorted(a for a in config.get("accounts", []) if context.permits(a)),
                regions=sorted(config.get("regions", [])), can_refresh=not context.teams and context.role != "viewer")


def selected(value):
    if value == "all":
        return value
    key = catalog.service_key(value)
    if key == "other":
        raise ValueError("Choose a supported optimization service.")
    return key


def _matches(value, operator, expected):
    if operator == "eq":
        return value == expected if type(value) is type(expected) else None
    if operator == "in":
        return isinstance(value, str) and value.lower() in expected
    if operator == "empty":
        return not value if isinstance(value, (dict, list)) else None
    if operator == "gt":
        if isinstance(value, bool):
            return None
        try:
            number = Decimal(str(value))
            return number > Decimal(str(expected)) if number.is_finite() else None
        except InvalidOperation:
            return None
    raise ValueError("Unsupported catalogue condition.")


def evaluate(check, resource):
    fields = check["requires"]
    facts = resource.get("facts", {})
    missing = [f for f in fields if facts.get(f) is None]
    stale = resources.missing_reason(resource, fields)
    result = dict(resource_id=resource["resource_id"], account_id=resource["account_id"],
                  region=resource.get("region", ""), team=resource.get("team", ""),
                  service=check["service"], check_id=check["id"], resource_key=resource["id"],
                  state="needs_evidence", missing=missing, reason=stale or "", synthetic=bool(resource.get("synthetic")),
                  observed_at=resource.get("observed_at"), source=resource.get("source"))
    if missing or stale:
        return result
    if not check["conditions"]:
        result.update(state="review_required", reason="Application or architecture review is required; no automatic finding is asserted.")
        return result
    comparisons = [_matches(facts[f], op, expected) for f, op, expected in check["conditions"]]
    if any(v is None for v in comparisons):
        result["reason"] = "Evidence contains an invalid metric value."
        return result
    result["state"] = "opportunity" if all(comparisons) else "not_flagged"
    result["reason"] = check["guidance"] if all(comparisons) else "The observed facts do not match this check; this is not a service-wide compliance result."
    if result["state"] == "opportunity":
        result.update(id=storage.digest([resource["id"], check["id"]])[:32], title=check["title"]+": "+resource["resource_id"],
                      action=check["id"], recommended=check["title"], counted=False, savings_nanos=None,
                      action_plan=check["guidance"], risks=["An engineer must review dependencies and perform any AWS change."], blockers=[],
                      evidence_version=storage.digest([check, {f: facts[f] for f in fields},
                                                       {f: resource.get("fact_observed_at", {}).get(f, resource.get("observed_at")) for f in fields}]),
                      evidence={f: facts[f] for f in fields}, documentation=check["documentation"])
    return result


def report(conn, context, service="all"):
    context.require("read")
    service = selected(service)
    inventory = storage.objects(conn, "resource", context)
    checks, findings = [], []
    for check in catalog.catalogue(service):
        matching = [r for r in inventory if catalog.service_key(r["service"]) == check["service"]]
        assessments = [evaluate(check, r) for r in matching] if check["mode"] in ("evidence", "review") else []
        findings.extend(r for r in assessments if r["state"] == "opportunity")
        checks.append(dict(check, resources=len(matching), evaluated=sum(r["state"] in ("opportunity", "not_flagged") for r in assessments),
                           opportunities=sum(r["state"] == "opportunity" for r in assessments),
                           needs_evidence=sum(r["state"] == "needs_evidence" for r in assessments),
                           missing=sorted({f for r in assessments for f in r["missing"]}),
                           evidence_issues=sorted({r["reason"] for r in assessments if r["state"] == "needs_evidence" and r["reason"]}),
                           state=("no_inventory" if not matching else "needs_evidence" if any(r["state"] == "needs_evidence" for r in assessments)
                                  else "evaluated") if check["mode"] == "evidence" else check["mode"]))
    native = []
    for batch in storage.objects(conn, "optimization_snapshot", context):
        health = batch.get("refresh_status", "ok")
        for row in batch.get("recommendations", []):
            if not context.permits(row["account_id"], row.get("team", "")) or service != "all" and row["service"] != service:
                continue
            stale = resources.missing_reason(row)
            native.append(dict(row, state="needs_evidence" if stale or health != "ok" else "provider_recommendation",
                               blockers=[stale or "The latest AWS refresh is incomplete or failed."] if stale or health != "ok" else [],
                               source_status=health))
    exports = [r for r in storage.objects(conn, "finding", context)
               if service == "all" or catalog.service_key(r.get("service", "")) == service]
    for row in exports:
        records = [storage.get(conn, "source_recommendation", ref["id"]) for ref in row.get("evidence_refs", [])]
        records = [r for r in records if r and context.permits(r["account_id"], r.get("team", ""))]
        issues = [resources.missing_reason(r) for r in records]
        related = next((r for r in inventory if (r["account_id"], r.get("region", ""), r["resource_id"], r["service"]) ==
                        (row["account_id"], row.get("region", ""), row["resource_id"], row["service"])), None)
        if related:
            issues.append(resources.missing_reason(related))
        row["blockers"] = list(dict.fromkeys([*row.get("blockers", []), *[reason for reason in issues if reason]]))
        if not records:
            row["blockers"].append("Source delivery observations are unavailable.")
        row["state"] = "needs_evidence" if row["blockers"] else "provider_recommendation"
        row["observed_at"] = min((r.get("observed_at") or "" for r in records), default=None)
        row["source"] = "Registered recommendation export"
    # Provider alternatives share a conflict group; estimates are never summed here.
    dedup = {}
    for row in native + exports:
        key = (row["account_id"], row.get("region", ""), row.get("resource_id", ""), row.get("action", ""), row.get("recommended", ""))
        if key not in dedup:
            dedup[key] = dict(row, counted=False, savings_nanos=None)
    batches = [dict(account_id=b["account_id"], region=b["region"], collected_at=b.get("collected_at"),
                    refresh_status=b.get("refresh_status", "ok"), refresh_error=b.get("refresh_error"),
                    last_attempt_at=b.get("last_attempt_at")) for b in storage.objects(conn, "optimization_snapshot", context)]
    return dict(service=service, services=list(catalog.SERVICES.values()), checks=checks,
                findings=findings, provider_findings=list(dedup.values()), sources=batches,
                source_sheet=catalog.SHEET_URL, reviewed_on=catalog.REVIEWED_ON, access=context.to_dict(), **configuration(context))


def resolve_finding(conn, context, identity):
    result = report(conn, context)
    return next((f for f in result["findings"]+result["provider_findings"] if f["id"] == identity), None)


def fetch(collector, context, account, region):
    """Bound calls; reject out-of-scope rows and retain no partial generation."""
    context.require("write")
    if context.teams:
        raise PermissionError("AWS recommendation refresh requires account-level access.")
    context.check({"account_id": account})
    client = collector.client("cost-optimization-hub", account, region)
    args = dict(filter={"accountIds": [account], "regions": [region]}, maxResults=100, includeAllRecommendations=True)
    rows, tokens = [], set()
    for _ in range(MAX_PAGES):
        page = client.list_recommendations(**args)
        for item in page.get("items", []):
            if item.get("accountId") != account or item.get("region") != region:
                raise PermissionError("AWS returned a recommendation outside the requested account or region.")
            if len(rows) >= MAX_ROWS:
                return dict(status="incomplete", reason="AWS recommendation row limit reached; the last complete snapshot was retained.")
            rows.append(_normalize(item, context))
        token = page.get("nextToken")
        if not token:
            return dict(status="ok", recommendations=rows, collected_at=utc_now())
        if token in tokens:
            return dict(status="incomplete", reason="AWS repeated a pagination token; the last complete snapshot was retained.")
        tokens.add(token)
        args["nextToken"] = token
    return dict(status="incomplete", reason="AWS returned more than five pages; the last complete snapshot was retained.")


def _normalize(raw, context):
    from .normalization import normalize
    row = normalize(raw, "cost_optimization_hub_api")
    observed = raw.get("lastRefreshTimestamp")
    observed = observed.isoformat() if isinstance(observed, datetime) else str(observed or "")
    identity = storage.digest([context.workspace_id, row["account_id"], row["region"], row["resource_id"], row["action"], row["recommended"]])[:32]
    return dict(row, id=identity, title=f"{row['action']}: {row['resource_id'] or raw.get('currentResourceType', 'AWS commitment')}",
                resource_type=raw.get("currentResourceType"), recommendation_id=raw.get("recommendationId"),
                source="AWS Cost Optimization Hub", observed_at=observed, freshness_hours=48, team="",
                evidence_version=storage.digest(json.loads(json.dumps(raw, default=str))),
                counted=False, savings_nanos=None, currency=raw.get("currencyCode"),
                action_plan="Review the AWS recommendation, billing, performance, dependencies and rollback plan before implementation.",
                risks=["AWS estimate has not been independently verified.", "Alternative recommendations on this resource may overlap."],
                blockers=[], conflict_group=storage.digest([row["account_id"], row["region"], row["resource_id"]]),
                evidence={k: raw.get(k) for k in ("currentResourceSummary", "recommendedResourceSummary", "restartNeeded", "rollbackPossible", "implementationEffort", "recommendationLookbackPeriodInDays")})


def prepare_refresh(context, data):
    config = configuration(context)
    account, region = data.get("account"), data.get("region")
    if account not in config["accounts"] or region not in config["regions"] or not config["can_refresh"]:
        raise PermissionError("Select an authorized registered account and region.")
    from .collectors import configured
    import boto3
    from botocore.exceptions import BotoCoreError, ClientError
    try:
        collector = configured(boto3.Session(profile_name=os.environ.get("COSTLENS_AWS_PROFILE") or None))
        return fetch(collector, context, account, region)
    except ClientError as exc:
        return dict(status="unavailable", reason=exc.response.get("Error", {}).get("Code", "AWS error")+": "+exc.response.get("Error", {}).get("Message", "Recommendation access is unavailable."))
    except BotoCoreError as exc:
        return dict(status="unavailable", reason=type(exc).__name__+": AWS recommendation service is unavailable.")


def save_refresh(conn, context, data, result):
    identity = storage.digest([context.workspace_id, data["account"], data["region"]])[:32]
    old = storage.get(conn, "optimization_snapshot", identity)
    payload = dict(old or {}, account_id=data["account"], region=data["region"], team="",
                   last_attempt_at=utc_now(), refresh_status=result["status"], refresh_error=result.get("reason"))
    if result["status"] == "ok":
        payload.update(recommendations=result["recommendations"], collected_at=result["collected_at"])
    return storage.put(conn, "optimization_snapshot", identity, payload, context.user_id, old["version"] if old else 0)
