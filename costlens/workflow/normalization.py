"""Conservative normalization of provider recommendations into shared findings.

Source estimates stay unvalidated. Missing deliveries never retire prior findings.
"""
import json
from . import storage, resources, actions
from ..money import parse_usd_to_nanos
from ..optimization_catalog import service_key


def normalize(raw, source):
    def field(*names, default=""):
        return next((raw[n] for n in names if raw.get(n) not in (None, "")), default)
    account = str(field("account_id", "accountId"))
    arn = str(field("resource_arn", "resourceArn", "instanceArn", "volumeArn", "dbInstanceArn"))
    parts = arn.split(":", 5)
    region = str(field("region", default=parts[3] if len(parts) == 6 else ""))
    resource = str(field("resource_id", "resourceId", default=parts[5] if len(parts) == 6 else ""))
    if len(parts) == 6 and parts[4] and parts[4] != account:
        raise ValueError("Recommendation ARN conflicts with its account.")
    if len(parts) == 6 and parts[2] == "ec2" and "/" in resource and resource.split("/", 1)[0] in ("instance", "volume", "snapshot", "natgateway", "elastic-ip"):
        resource = resource.split("/", 1)[1]
    if len(parts) == 6:
        prefix = {"ecr":"repository/", "lambda":"function:", "dynamodb":"table/",
                  "elasticfilesystem":"file-system/", "fsx":"file-system/", "logs":"log-group:"}.get(parts[2])
        if prefix and resource.startswith(prefix):
            resource = resource[len(prefix):]
            if parts[2] == "logs":
                resource = resource.removesuffix(":*")
    if resource.startswith("db:"):
        resource = resource[3:]
    kind = str(field("current_resource_type", "currentResourceType", "resourceType"))
    service = service_key(str(field("service")), kind, arn)
    if service == "other":
        service = "ebs" if resource.startswith("vol-") else "ec2" if resource.startswith("i-") else "other"
    action = str(field("action_type", "actionType"))
    target = str(field("recommended_resource_summary", "recommendedResourceSummary", "recommendationOptions_1_instanceType"))
    if not action and field("finding") == "OVER_PROVISIONED" and target:
        action = "Rightsize"
    claim = field("estimated_monthly_savings_after_discount", "estimatedMonthlySavings", "recommendationOptions_1_estimatedMonthlySavings_value", default=None)
    currency = field("currency_code", "currencyCode", "recommendationOptions_1_estimatedMonthlySavings_currency")
    amount = parse_usd_to_nanos(str(claim)) if claim is not None and currency == "USD" else None
    if amount is not None and amount < 0:
        raise ValueError("Invalid negative provider savings claim.")
    facts = {"account": account, "region": region, "resource_id": resource}
    for key, names in {"volume_type": ("volumeType", "volume_type"), "instance_type": ("currentInstanceType", "instance_type"),
                       "instance_class": ("currentDBInstanceClass", "instance_class")}.items():
        value = field(*names)
        if value:
            facts[key] = value
    return dict(account_id=account, resource_id=resource, region=region, service=service, action=action,
                recommended=target, source_claim_nanos=amount, source_kind=source, facts=facts)


def synchronize(conn, context):
    records = storage.objects(conn, "source_recommendation", context)
    groups = {}
    for record in records:
        row = normalize(record["evidence"], record["source_kind"])
        if not row["resource_id"]:
            continue
        resource_key = resources.identity(context.workspace_id, row["account_id"], row["region"], row["service"], row["resource_id"])
        evidence = dict(row, observed_at=record.get("observed_at"), source=record["source_id"], synthetic=False,
                        freshness_hours=record.get("freshness_hours", 48), team="")
        if evidence["observed_at"]:
            resources.record(conn, context, evidence)
        if not row["action"]:
            continue
        key = storage.digest([resource_key, row["action"], row["recommended"]])[:32]
        group = groups.setdefault(key, dict(id=key, account_id=row["account_id"], resource_id=row["resource_id"], region=row["region"],
                    service=row["service"], team="", action=row["action"], recommended=row["recommended"],
                    title=f"{row['action']}: {row['resource_id']}", counted=False, savings_nanos=None,
                    action_plan="Review provider evidence, dependencies and risk; document the engineer's implementation plan.",
                    risks=["Provider estimates have not been independently validated."], blockers=[],
                    conflict_group=resource_key, evidence_refs=[], source_claims=[]))
        group["evidence_refs"].append({"id": record["id"], "version": record["version"], "delivery_id": record["delivery_id"]})
        group["source_claims"].append({"source": record["source_kind"], "nanos": row["source_claim_nanos"]})
    for key, row in groups.items():
        row["evidence_version"] = storage.digest(row["evidence_refs"])
        old = storage.get(conn, "finding", key)
        if not old or any(old.get(k) != v for k, v in row.items()):
            storage.put(conn, "finding", key, row, "normalizer", old["version"] if old else 0)
        for action in storage.objects(conn, "action", context):
            if action["source_id"] == key:
                actions.refresh(conn, action, row)
    return list(groups.values())
