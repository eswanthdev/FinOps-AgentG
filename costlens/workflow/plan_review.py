"""Inspect Terraform JSON without executing it or retaining raw/sensitive values."""
from datetime import datetime, timezone
from decimal import Decimal
from .economics import number
from .storage import digest
from ..agent.policy_language import matches

FIELDS = {
    "aws_instance": ("instance_type", "tenancy", "availability_zone", "tags"),
    "aws_ebs_volume": ("type", "size", "iops", "throughput", "availability_zone", "tags"),
    "aws_db_instance": ("instance_class", "engine", "engine_version", "license_model", "multi_az", "storage_type", "allocated_storage", "iops", "tags"),
}
SERVICES = {"aws_instance": "ec2", "aws_ebs_volume": "ebs", "aws_db_instance": "rds"}


def clean(values, sensitive, unknown, fields):
    if sensitive is True or unknown is True:
        return {"unavailable_fields": [f for f in fields if f != "tags"]}
    values = values if isinstance(values, dict) else {}
    sensitive = sensitive if isinstance(sensitive, dict) else {}
    unknown = unknown if isinstance(unknown, dict) else {}
    out = {}
    unavailable = [f for f in fields if f != "tags" and (sensitive.get(f) or unknown.get(f))]
    if unavailable:
        out["unavailable_fields"] = unavailable
    for field in fields:
        if sensitive.get(field) or unknown.get(field):
            continue
        value = values.get(field)
        if field == "tags":
            # Tags can contain credentials; cost ownership keys only.
            if isinstance(value, dict):
                out[field] = {k: str(v)[:128] for k, v in value.items() if k.lower() in ("team", "application", "environment", "cost-center")}
        elif type(value) in (str, int, bool) and len(str(value)) <= 128:
            out[field] = value
    return out


def price(kind, values, region, hours, rates):
    if values is None:
        return {"usd": "0", "complete": True}
    if values.get("unavailable_fields"):
        return {"usd": None, "complete": False, "reason": "Required configuration values are unknown or sensitive."}
    zone = values.get("availability_zone")
    if zone and not zone.startswith(region):
        return {"usd": None, "complete": False, "reason": "Configured availability zone differs from the pricing region."}
    candidates = [r for r in rates if r.get("resource_type") == kind and r.get("region") == region
                  and r.get("as_of") and r.get("source") and r.get("attributes")
                  and all(k in r["attributes"] for k in values if k not in ("tags", "availability_zone"))
                  and all(values.get(k) == v for k, v in r["attributes"].items())]
    # Each quote describes a complete supported configuration, including storage.
    if len(candidates) != 1:
        return {"usd": None, "complete": False, "reason": "No unique dated quote matches this configuration."}
    quote = candidates[0]
    if quote.get("unit") not in ("hour", "month", "components") or not quote.get("complete_configuration"):
        return {"usd": None, "complete": False, "reason": "Pricing does not cover the complete configuration."}
    amount = sum(number(c["usd"])*(hours if c["unit"] == "Hrs" else Decimal(1)) for c in quote["components"]) if quote["unit"] == "components" else number(quote["usd"]) * (hours if quote["unit"] == "hour" else Decimal(1))
    return {"usd": str(amount), "complete": True, "quote_id": quote.get("id", digest(quote)),
            "source": quote["source"], "as_of": quote["as_of"], "synthetic": quote.get("synthetic", False), "assumptions": quote.get("assumptions", []), "components": quote.get("components", [])}


def review(plan, *, region, hours, rates, policies=()):
    hours = number(hours)
    if not 0 < hours <= 744:
        raise ValueError("Supply monthly operating hours between 0 and 744.")
    if not isinstance(plan, dict) or not str(plan.get("format_version", "")).startswith("1."):
        raise ValueError("Use Terraform show -json with format version 1.x.")
    changes = plan.get("resource_changes", [])
    if not isinstance(changes, list) or len(changes) > 5000:
        raise ValueError("A plan can contain up to 5,000 resource changes.")
    result, total, priced = [], Decimal(0), 0
    for item in changes:
        if not isinstance(item, dict):
            raise ValueError("Invalid Terraform resource change.")
        change = item.get("change", {})
        if change.get("actions") == ["no-op"]:
            continue
        kind = item.get("type", "")
        # Do not retain Terraform addresses, which can include user-supplied map keys.
        row = dict(resource_type=kind if kind in FIELDS else "unsupported", index=len(result)+1,
                   operations=[x for x in change.get("actions", []) if x in {"create", "update", "delete", "read"}])
        if kind not in FIELDS:
            result.append(dict(row, complete=False, reason="Resource type is not priced in this release."))
            continue
        before = clean(change.get("before"), change.get("before_sensitive"), {}, FIELDS[kind]) if change.get("before") is not None else None
        after = clean(change.get("after"), change.get("after_sensitive"), change.get("after_unknown"), FIELDS[kind]) if change.get("after") is not None or change.get("after_unknown") else None
        old, new = price(kind, before, region, hours, rates), price(kind, after, region, hours, rates)
        complete = old["complete"] and new["complete"]
        delta = Decimal(new["usd"])-Decimal(old["usd"]) if complete else None
        if complete:
            priced += 1
            total += delta
        facts = {**(after or {}), "region": region}
        if kind == "aws_ebs_volume":
            facts["volume_type"] = facts.get("type")
        checks = [dict(policy_id=p["id"], result=("non_compliant" if outcome else "compliant") if outcome is not None else "unknown")
                  for p in policies if p.get("spec", {}).get("service") == SERVICES[kind]
                  for outcome in [matches(facts, p["spec"])]] if after is not None else []
        result.append(dict(row, before=before, after=after, before_price=old, after_price=new,
                           complete=complete, monthly_delta_usd=str(delta) if delta is not None else None, policy_results=checks))
    return dict(resources=result, priced_count=priced, changed_count=len(result),
                priced_monthly_delta_usd=str(total), complete=priced == len(result), region=region,
                assumptions=[f"{hours} operating hours per month.", "USD configuration quotes exclude unpriced usage-dependent charges.",
                             "No Terraform command or infrastructure change was executed."],
                reviewed_at=datetime.now(timezone.utc).isoformat())
