"""Resource-level FinOps checks over the billing window and optimizer snapshot."""
import json
from collections import defaultdict
from datetime import date, timedelta


SERVICES = {"AmazonEC2": "EC2", "AmazonRDS": "RDS", "AmazonS3": "S3", "AWSLambda": "Lambda",
            "AmazonDynamoDB": "DynamoDB", "AmazonCloudWatch": "CloudWatch", "AWSGlue": "Glue"}


def utilization(row, end):
    if row is None:
        return "Unknown", "No matching Compute Optimizer observation"
    stamp = row["last_refresh"][:10]
    if not (end - timedelta(days=1) <= date.fromisoformat(stamp) <= end) or row["lookback_days"] < 14:
        return "Unknown", f"Compute Optimizer refreshed {stamp}, lookback {row['lookback_days']} days"
    if any(row[k] in (None, "") for k in ("cpu_max", "memory_max")):
        return "Unknown", "Compute Optimizer is missing a CPU or memory peak"
    cpu, memory = float(row["cpu_max"]), float(row["memory_max"])
    status = "Non-compliant" if max(cpu, memory) < 10 else "Pass"
    return status, f"Compute Optimizer {stamp}, {row['lookback_days']} days: peak CPU {cpu:g}%, memory {memory:g}%"


def evaluate(conn, report):
    window = report["window"]
    end = date.fromisoformat(window["end"])
    policies = [p for p in report["policies"] if p["enabled"]]
    optimizer = {r["instance_arn"]: r for r in conn.execute("SELECT * FROM co_ec2_recommendations")}
    resources = defaultdict(list)
    for row in conn.execute("""
        SELECT DISTINCT account_id, region, service, resource_id, usage_type, resource_tags
        FROM line_items WHERE usage_date BETWEEN ? AND ? AND resource_id != ''
        AND line_item_type IN ('Usage', 'SavingsPlanCoveredUsage', 'DiscountedUsage')
        ORDER BY service, account_id, region, resource_id, usage_type, resource_tags
    """, (window["start"], window["end"])):
        account, region, product, resource, usage, tags = row
        service = SERVICES.get(product, product)
        if product == "AmazonEC2":
            if resource.startswith("vol-"):
                service = "EBS"
            elif resource.startswith("nat-"):
                service = "NAT Gateway"
        resources[service, account, region, resource].append((usage, json.loads(tags)))

    rows = []
    for (service, account, region, resource), observations in resources.items():
        def record(rule, status, evidence):
            rows.append(dict(service=service, account=account, region=region, resource=resource,
                             rule=rule, status=status, evidence=evidence))

        for policy in policies:
            params = policy["params"]
            kind = policy["kind"]
            if kind == "required_tag":
                key = params["key"]
                missing = any(not str(tags.get(key) or "").strip() for _, tags in observations)
                record(policy["name"], "Non-compliant" if missing else "Pass",
                       f"CUR: {key} missing on billed usage" if missing else f"CUR: {key} present throughout billed usage")
            elif kind == "allowed_regions":
                status = "Unknown" if region in ("", "global") else "Pass" if region in params["regions"] else "Non-compliant"
                record(policy["name"], status, f"CUR billing region: {region or 'unspecified'}")
            elif kind == "restricted_instance" and service == "EC2" and account in params["accounts"]:
                usage = {u for u, _ in observations if "BoxUsage:" in u}
                restricted = any(u.split("BoxUsage:")[1].split(".")[0] in params["families"] for u in usage)
                record(policy["name"], "Non-compliant" if restricted else "Pass" if usage else "Unknown",
                       "CUR: " + (", ".join(sorted(usage)) or "instance family unavailable"))
        if service == "EC2" and resource.startswith("i-"):
            arn = f"arn:aws:ec2:{region}:{account}:instance/{resource}"
            record("Review EC2 with peak CPU and memory below 10%", *utilization(optimizer.get(arn), end))
    return rows


def storage_checks(rows, metrics, day):
    buckets = sorted({(r["account"], r["region"], r["resource"]) for r in rows if r["service"] == "S3"})
    results = []
    for account, region, bucket in buckets:
        values = {m["value"] for m in metrics if
                  (m["account_id"], m["region"], m["bucket"]) == (account, region, bucket)
                  and m["metric"] == "IncompleteMultipartUploadStorageBytes"
                  and m["aggregation_level"] == "bucket" and m["unit"] == "bytes"
                  and m["observation_date"] == day}
        status, evidence = "Unknown", f"No unambiguous bucket metric for {day}"
        if len(values) == 1:
            value = values.pop()
            if isinstance(value, (int, float)) and value >= 0:
                status = "Non-compliant" if value >= 10 * 1024**3 else "Pass"
                evidence = f"Synthetic MCP metric {day}: {value / 1024**3:g} GiB in incomplete uploads"
        results.append(dict(service="S3", account=account, region=region, resource=bucket,
                            rule="Review incomplete multipart uploads at 10 GiB or more", status=status, evidence=evidence))
    return results


def policy_observations(conn, report):
    """Typed billing evidence, keyed like the resource checks and limited to their window."""
    services = {(r["account"], r["region"], r["resource"]): r["service"].lower().replace(" ", "_")
                for r in report.get("service_checks", [])}
    window = report["window"]
    facts = []
    for r in conn.execute("""
        SELECT account_id, region, resource_id, service, SUM(amortized_nanos) AS spend,
               COUNT(*) AS observed, COUNT(amortized_nanos) AS priced
        FROM line_items WHERE usage_date BETWEEN ? AND ?
        AND line_item_type IN ('Usage', 'SavingsPlanCoveredUsage', 'DiscountedUsage')
        GROUP BY account_id, region, resource_id, service
    """, (window["start"], window["end"])):
        service = services.get((r["account_id"], r["region"], r["resource_id"]))
        if service:
            facts.append(dict(account=r["account_id"], region=r["region"], resource_id=r["resource_id"],
                service=service, window_amortized_usage_usd=r["spend"]/1e9 if r["priced"] == r["observed"] else None))
    return facts
