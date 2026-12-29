"""Optimize by kind of service, with the same sections as What-if: Compute, Storage, Network and so on.

AWS bills disks, public addresses and data transfer together as "EC2-Other". Here each part goes to the section it belongs to.
Amounts are whole cents, so the services of a section and the sections of the report always add up."""
from __future__ import annotations

from decimal import ROUND_HALF_EVEN, Decimal

from . import sections

SERVICE = {"ec2": "compute", "ecs": "compute", "lambda": "compute", "mgn": "compute", "workspaces": "compute",
           "s3": "storage", "ebs": "storage", "efs": "storage", "fsx": "storage", "backup": "storage", "ecr": "storage",
           "elb": "network", "vpc": "network", "networkfirewall": "network", "directconnect": "network", "route53": "network", "apigateway": "network",
           "rds": "databases", "dynamodb": "databases", "elasticache": "databases", "memorydb": "databases", "q": "ai",
           "cloudwatch": "monitoring", "cloudtrail": "monitoring", "config": "monitoring", "grafana": "monitoring", "ssm": "monitoring",
           "kms": "security", "waf": "security", "shield": "security", "guardduty": "security", "securityhub": "security", "secretsmanager": "security",
           "iam": "security", "accessanalyzer": "security",
           "redshift": "analytics", "opensearch": "analytics", "athena": "analytics", "glue": "analytics", "emr": "analytics", "kinesis": "analytics",
           "firehose": "analytics", "msk": "analytics", "quicksight": "analytics",
           # Services added with the AWS rules of 29 December 2026. Messaging, media, location and IoT data services stay in Other.
           "amplify": "compute", "apprunner": "compute", "appstream": "compute", "workspacesweb": "compute", "deadline": "compute",
           "evs": "compute", "gamelift": "compute", "m2": "compute", "outposts": "compute", "pcs": "compute", "braket": "compute",
           "healthomics": "compute", "codebuild": "compute", "codepipeline": "compute", "devicefarm": "compute",
           "datasync": "storage", "transfer": "storage", "snowball": "storage", "drs": "storage", "codeartifact": "storage",
           "cloudwan": "network", "appsync": "network", "arc": "network",
           "dax": "databases", "dms": "databases", "docdb": "databases", "dsql": "databases", "keyspaces": "databases", "neptune": "databases",
           "healthlake": "databases", "lex": "ai", "translate": "ai",
           "appflow": "analytics", "flink": "analytics", "mwaa": "analytics", "cleanrooms": "analytics", "entityresolution": "analytics",
           "devopsguru": "monitoring", "resiliencehub": "monitoring", "fis": "monitoring", "computeoptimizer": "monitoring",
           "cloudformation": "monitoring",
           "fms": "security", "privateca": "security", "verifiedpermissions": "security", "iotdevicedefender": "security"}
# The parts of EC2-Other: label in the report -> (section, name on the page).
PARTS = {"EBS volumes": ("storage", "Disks"), "EBS snapshots": ("storage", "Disk snapshots"), "Other EBS features": ("storage", "Other disk features"),
         "Public IPv4": ("network", "Public IP addresses"), "NAT gateways": ("network", "NAT gateways"), "Data transfer": ("network", "Data transfer"),
         "CPU credits": ("compute", "CPU credits"), "Other EC2 features": ("compute", "Other EC2 charges"), "EC2-Other overall": ("compute", "EC2-Other in general")}
REST = "Other EC2 features"


def place(service: str, component: str | None = None) -> str:
    if service == "ec2_other":
        return PARTS.get(component or REST, PARTS[REST])[0]
    return SERVICE.get(service) or sections.place(service, "", "")[0]


def _cents(usd) -> int:
    return int((Decimal(str(usd or 0)) * 100).quantize(Decimal(1), ROUND_HALF_EVEN))


def build(report: dict) -> list[dict]:
    """Every section with something in it: its cost, its recommendations, what they could save, and its services."""
    found = {key: [] for key in sections.SECTIONS}
    for s in report["services"]:
        key, recs = s["key"], [r for r in report["recommendations"] if r["service"] == s["key"]]
        saving = lambda rows: sum(_cents(r.get("monthly_savings_usd")) for r in rows if r.get("counted") and r.get("kind", "resource") == "resource")
        if key != "ec2_other" or not s.get("components"):
            found[s.get("section") or place(key)].append({"key": key, "component": None, "name": s.get("label") or key, "cost": _cents(s.get("monthly_cost_usd")), "saving": saving(recs),
                                      "recommendation_count": len(recs), "checked": bool(s.get("has_logic"))})
            continue
        parts = {c["label"]: _cents(c.get("monthly_cost_usd")) for c in s["components"]}
        left = _cents(s.get("monthly_cost_usd")) - sum(parts.values())
        if left < 0 or left <= len(parts):  # rounding of the parts
            parts[max(parts, key=parts.get)] += left
        else:
            parts[REST] = parts.get(REST, 0) + left
        for label, cost in parts.items():
            mine = [r for r in recs if (r.get("component") or REST) == label]
            if cost or mine:
                section, name = PARTS.get(label, (PARTS[REST][0], label))
                found[section].append({"key": key, "component": label, "name": name, "cost": cost, "saving": saving(mine), "recommendation_count": len(mine), "checked": True})
    out = []
    for key, rows in found.items():
        if rows:
            rows.sort(key=lambda r: (-r["cost"], -r["saving"], r["name"]))
            out.append({"id": key, "name": sections.SECTIONS[key], "monthly_cost_usd": sum(r["cost"] for r in rows) / 100, "potential_monthly_savings_usd": sum(r["saving"] for r in rows) / 100,
                        "recommendation_count": sum(r["recommendation_count"] for r in rows),
                        "services": [{**{k: v for k, v in r.items() if k not in ("cost", "saving")}, "monthly_cost_usd": r["cost"] / 100, "potential_monthly_savings_usd": r["saving"] / 100} for r in rows]})
    return out
