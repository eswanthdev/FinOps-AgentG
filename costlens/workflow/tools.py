"""Read-only specialist contracts and application-state publication."""
import json
import os
from dataclasses import replace
from urllib.parse import urlparse
from . import storage
from .access import AccessContext
from ..store import utc_now

OWNERS = {"measure_resource": "operate", "measure_commitment": "operate", "allocation_costs": "visualize",
          "billing_coverage": "operate", "resource_configuration": "optimize", "resource_metrics": "optimize", "native_commitments": "optimize",
          "list_actions": "operate", "savings_results": "operate", "policy_results": "operate",
          "resource_evidence": "optimize", "storage_lens_metrics": "optimize", "commitment_scenarios": "optimize", "workflow_findings": "optimize", "unit_costs": "visualize"}
FIELDS = {"measure_resource": ("account", "resource", "start", "end"), "measure_commitment": ("account", "start", "end"),
          "billing_coverage": ("start", "end"), "resource_configuration": ("service", "account", "region", "resource"),
          "resource_metrics": ("service", "account", "region", "resource"), "native_commitments": ("account", "region", "start", "end"),
          "allocation_costs": ("start", "end"), "resource_evidence": ("resource",), "storage_lens_metrics": ("account", "region", "resource"),
          "list_actions": (), "savings_results": (), "policy_results": (), "commitment_scenarios": (), "workflow_findings": (), "unit_costs": ()}
KINDS = {"list_actions": "action", "savings_results": "assessment", "policy_results": "violation",
         "resource_evidence": "resource", "commitment_scenarios": "scenario", "workflow_findings": "finding", "unit_costs": "allocation_result"}
SPECS = [{"name": name, "description": "Read scoped " + name.replace("_", " ") + ". Preserve dates; distinguish estimates from verified outcomes.",
          "input_schema": {"type": "object", "additionalProperties": False,
                           "properties": {field: {"type": "string"} for field in fields}, "required": list(fields)}} for name, fields in FIELDS.items()]


def from_wire(raw, workspace=None, registered_accounts=None):
    if not isinstance(raw, dict) or set(raw) != set(AccessContext.__dataclass_fields__):
        raise PermissionError("Invalid trusted access context.")
    if not isinstance(raw["accounts"], (list, tuple)) or not isinstance(raw["teams"], (list, tuple)):
        raise PermissionError("Invalid trusted access scope.")
    context = AccessContext(**{**raw, "accounts": tuple(raw["accounts"]), "teams": tuple(raw["teams"])})
    context.require("read")
    if workspace and context.workspace_id != workspace:
        raise PermissionError("Workspace mismatch.")
    if registered_accounts is not None and not context.unrestricted and not set(context.accounts) <= set(registered_accounts):
        raise PermissionError("Requested accounts exceed configured scope.")
    return context


def narrow_backend(backend, context):
    if context.teams:
        raise PermissionError("This aggregate tool cannot enforce team-scoped billing access.")
    accounts = backend.scope.accounts if context.unrestricted else tuple(a for a in backend.scope.accounts if a in context.accounts)
    if not accounts:
        raise PermissionError("No authorized accounts for this query.")
    from ..query.athena import AthenaBackend
    return AthenaBackend(replace(backend.scope, accounts=accounts), backend.athena, backend.glue, clock=backend.clock, sleep=backend.sleep)


def dispatch(backend, name, arguments, context=None):
    if name not in FIELDS or set(arguments) != set(FIELDS[name]) or any(not isinstance(v, str) or len(v)>256 for v in arguments.values()):
        raise ValueError("Invalid typed workflow tool input.")
    if name in ("measure_resource", "measure_commitment", "allocation_costs"):
        if context:
            backend = narrow_backend(backend, context)
        return getattr(backend, name)(**arguments)
    if name in ("resource_configuration", "resource_metrics", "native_commitments", "storage_lens_metrics"):
        if context is None or context.teams:
            raise PermissionError("Live collectors require an account-scoped trusted identity.")
        context.check({"account_id": arguments["account"]})
        if arguments["account"] not in (*backend.scope.accounts, backend.scope.account_id):
            raise PermissionError("Account is outside the registered data scope.")
        from .collectors import configured
        collector = configured()
        if name == "storage_lens_metrics":
            registered = json.loads(os.environ.get("COSTLENS_COLLECTOR_CONFIG", "{}")).get("storage_lens", {})
            definitions = registered.get(arguments["resource"], [])
            return dict(status="ok", evidence=collector.storage_lens(arguments["account"], arguments["region"], arguments["resource"], definitions))
        method = {"resource_configuration": collector.configuration, "resource_metrics": collector.metrics, "native_commitments": collector.commitments}[name]
        return dict(status="ok", evidence=method(**arguments))
    if name == "billing_coverage":
        scoped = narrow_backend(backend, context) if context else backend
        result = scoped.coverage(**arguments)
        snapshot = read_snapshot(backend)
        deliveries = snapshot.get("records", {}).get("delivery", []) if snapshot else []
        for period in result.get("periods", []):
            matches = [d for d in deliveries if d.get("period") == period["period"] and d.get("status") == "active" and d.get("completeness") == "complete"]
            latest = max(matches, key=lambda d: d.get("collected_at", ""), default={})
            period.update(status=("final" if latest.get("finality") == "final" else "in_progress") if latest else "unknown",
                          execution_id=latest.get("generation"), export_timestamp=latest.get("source_generated_at"))
        return result
    snapshot = read_snapshot(backend)
    if not snapshot:
        return {"status": "unavailable", "reason": "Workflow evidence has not been published."}
    rows = [r for r in snapshot["records"].get(KINDS[name], [])
            if (not r.get("account_id") or r["account_id"] in backend.scope.accounts)
            and (context is None or context.permits(r.get("account_id", ""), r.get("team", "")))]
    if name == "resource_evidence":
        rows = [r for r in rows if r["resource_id"] == arguments["resource"]]
    return dict(status="ok", records=rows[:100], truncated=len(rows)>100, published_at=snapshot["published_at"],
                generation=snapshot["generation"], read_only=True)


def read_snapshot(backend):
    uri = os.environ.get("COSTLENS_WORKFLOW_SNAPSHOT_URI", "")
    if not uri:
        return None
    import boto3
    location = urlparse(uri)
    if location.scheme != "s3" or not location.netloc or not location.path.endswith(".json"):
        raise ValueError("Invalid workflow snapshot URI.")
    from botocore.exceptions import ClientError
    try:
        body = boto3.client("s3", region_name=backend.scope.region).get_object(Bucket=location.netloc,
               Key=location.path.lstrip("/"), ExpectedBucketOwner=backend.scope.account_id)["Body"]
    except ClientError as exc:
        if exc.response.get("Error", {}).get("Code") in ("NoSuchKey", "404", "403", "AccessDenied"):
            return None
        raise
    try:
        data = body.read(4_000_001)
    finally:
        body.close()
    if len(data)>4_000_000:
        raise ValueError("Workflow snapshot exceeds its budget.")
    snapshot = json.loads(data)
    if snapshot["workspace_id"] != backend.scope.workspace_id:
        raise PermissionError("Published workspace mismatch.")
    return snapshot


def publish(conn, context, s3, uri, owner):
    location = urlparse(uri)
    if location.scheme != "s3" or not location.netloc or not location.path.endswith(".json"):
        raise ValueError("Register an application-owned S3 JSON destination.")
    records = {kind: [{k: v for k, v in r.items() if k not in ("comments", "approval", "created_by", "source_evidence")}
                      for r in storage.objects(conn, kind, context)] for kind in set(KINDS.values()) | {"delivery"}}
    from .optimization import report as optimization_report
    coverage = optimization_report(conn, context)
    findings = {r["id"]: r for r in records.get("finding", [])}
    for row in coverage["findings"] + coverage["provider_findings"]:
        findings[row["id"]] = row
    records["finding"] = list(findings.values())
    snapshot = dict(workspace_id=context.workspace_id, records=records, generation=storage.digest(records), published_at=utc_now())
    body = storage.encode(snapshot).encode()
    if len(body)>4_000_000:
        raise ValueError("Workflow publication exceeds its bounded size.")
    s3.put_object(Bucket=location.netloc, Key=location.path.lstrip("/"), Body=body, ContentType="application/json",
                  ExpectedBucketOwner=owner, ServerSideEncryption="AES256")
    return {"generation": snapshot["generation"], "bytes": len(body)}
