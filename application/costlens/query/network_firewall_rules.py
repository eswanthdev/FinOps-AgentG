"""Network Firewall billing investigations, limited to evidence available from CUR."""
from datetime import timedelta

SERVICE = "networkfirewall"
PRODUCT_SQL = "line_item_product_code = 'AWSNetworkFirewall'"
SOURCE = "Customer-defined Network Firewall rules"
VALIDATION = ("Validate with the network, security and application owners, including availability, disaster recovery, "
              "routing, firewall policy, endpoint health, logging and compliance requirements.")


def component(usage_type, operation):
    label = (usage_type + " " + operation).lower()
    if "secondary" in label:
        return "Secondary endpoints"
    if "advanced" in label and ("inspection" in label or "tls" in label):
        return "Advanced Inspection"
    if "threat" in label and ("protection" in label or "inspection" in label):
        return "Advanced Threat Protection"
    if "traffic-gb-processed" in label:
        return "Traffic processing"
    if "endpoint-hour" in label:
        return "Endpoint hours"
    return "Other or unmapped"

RULES = {
    "network-firewall-cost-growth": {
        "title": "Network Firewall cost growth",
        "test": "Per account and Region, projected monthly cost is at least $250 and the latest 7-day cost is at least 20% and $50 higher than the preceding 7 days.",
        "parameters": {"min_projected_usd": (250, 0, 1000000), "growth_pct": (20, 0, 1000000),
                       "min_increase_usd": (50, 0, 1000000)},
    },
    "network-firewall-resource-id-coverage-gap": {
        "title": "Network Firewall resource ID coverage gap",
        "test": "Per account and Region, projected monthly cost is at least $100 and less than 80% of 7-day cost has a resource ID.",
        "parameters": {"min_projected_usd": (100, 0, 1000000), "min_coverage_pct": (80, 0, 100)},
        "category": "governance",
    },
}


def build_sql(table, where, through, literal, max_rows):
    latest = literal((through - timedelta(days=6)).isoformat())
    return (
        f"SELECT line_item_usage_account_id AS account_id, coalesce(product_region_code, '') AS region, "
        f"coalesce(line_item_usage_type, '') AS usage_type, coalesce(line_item_operation, '') AS operation, "
        f"CAST(sum(CASE WHEN date(line_item_usage_start_date) >= DATE {latest} THEN line_item_unblended_cost ELSE 0 END) AS VARCHAR) AS cost7, "
        f"CAST(sum(CASE WHEN date(line_item_usage_start_date) < DATE {latest} THEN line_item_unblended_cost ELSE 0 END) AS VARCHAR) AS prev7, "
        f"CAST(sum(CASE WHEN date(line_item_usage_start_date) >= DATE {latest} AND nullif(trim(line_item_resource_id), '') IS NOT NULL "
        f"THEN line_item_unblended_cost ELSE 0 END) AS VARCHAR) AS attributed7 "
        f"FROM {table} WHERE {where} AND {PRODUCT_SQL} "
        "AND line_item_line_item_type IN ('Usage', 'SavingsPlanCoveredUsage', 'DiscountedUsage') "
        f"GROUP BY 1, 2, 3, 4 ORDER BY sum(line_item_unblended_cost) DESC LIMIT {max_rows}"
    )


def evaluate(rows, param, on):
    groups = {}
    for row in rows:
        key = (row["account_id"], row["region"])
        group = groups.setdefault(key, {"cost7": 0.0, "prev7": 0.0, "attributed7": 0.0, "labels": []})
        for field in ("cost7", "prev7", "attributed7"):
            group[field] += float(row[field] or 0)
        group["labels"].append(row)
    findings = []
    for (account, region), group in groups.items():
        cost, previous, attributed = group["cost7"], group["prev7"], group["attributed7"]
        projected = cost * 30 / 7
        growth = (cost - previous) / previous * 100 if previous > 0 else None
        rid = "network-firewall-cost-growth"
        if (on(rid) and projected >= param(rid, "min_projected_usd") and cost - previous >= param(rid, "min_increase_usd")
                and growth is not None and growth >= param(rid, "growth_pct")):
            labels = sorted(group["labels"], key=lambda r: float(r["cost7"] or 0) - float(r["prev7"] or 0), reverse=True)
            components = {}
            for row in labels:
                name = component(row["usage_type"], row["operation"])
                totals = components.setdefault(name, [0.0, 0.0])
                totals[0] += float(row["cost7"] or 0)
                totals[1] += float(row["prev7"] or 0)
            summary = "; ".join(f"{name}: ${values[0]:.2f} vs ${values[1]:.2f}" for name, values in components.items())
            breakdown = "; ".join(
                f"{r['usage_type'] or '(missing usage type)'} / {r['operation'] or '(no operation)'}: "
                f"${float(r['cost7'] or 0):.2f} vs ${float(r['prev7'] or 0):.2f}"
                for r in labels if float(r["cost7"] or 0) or float(r["prev7"] or 0)
            )
            findings.append(dict(rule_id=rid, account_id=account, region=region, projected=projected,
                                 classification="COST_SIGNAL", kind="resource",
                                 logic=f"Latest 7 days ${cost:.2f} versus ${previous:.2f} in the previous 7 days; "
                                       f"increase ${cost - previous:.2f} ({growth:.1f}%). "
                                       f"Components (latest vs previous): {summary}. Billing labels: {breakdown}. "
                                       + VALIDATION))
        rid = "network-firewall-resource-id-coverage-gap"
        coverage = attributed / cost * 100 if cost > 0 else None
        if on(rid) and projected >= param(rid, "min_projected_usd") and coverage is not None and coverage < param(rid, "min_coverage_pct"):
            findings.append(dict(rule_id=rid, account_id=account, region=region, projected=projected,
                                 classification="PARTIAL_EVIDENCE", kind="governance",
                                 logic=f"Latest 7-day cost ${cost:.2f}: ${attributed:.2f} has a resource ID and "
                                       f"${cost - attributed:.2f} does not; coverage {coverage:.1f}%. "
                                       "Resource IDs alone do not prove that processing can be matched to endpoints."))
    return findings
