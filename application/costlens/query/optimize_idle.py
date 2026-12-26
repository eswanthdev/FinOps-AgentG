"""Idle resources: what costs money while doing nothing, grouped by kind of service (Compute, Storage, Network and so on).

A recommendation is about an idle resource when its cloud or its rule says the resource is unused: an idle or stopped server, a disk no
server uses, an address nobody holds, a load balancer or gateway without traffic, a key or secret nobody calls, an old snapshot. Resources
that are merely large for their load (rightsizing) are not idle. The same recommendations stay in the other views; this is one more way
to look at them, so nothing is counted twice.

Amounts are whole cents in the report's currency, so the sections always add up to the total."""
from __future__ import annotations

import re
from decimal import ROUND_HALF_EVEN, Decimal

from . import optimize_sections, sections

# CostLens rules (AWS, Azure, Google Cloud) whose finding is an unused resource. Named outright where the name does not say so.
RULES = {"ec2-remove-idle-instances", "ec2-terminate-stopped-instances", "ebs-delete-unattached-volumes", "ebs-old-snapshots",
         "ebs-old-snapshot-cost-investigation", "ebs-orphaned-ami-snapshot-investigation", "ec2-idle-public-ipv4-address",
         "elb-no-connections-14-days", "nat-gateway-cost-without-visible-bytes", "vpc-unused-nat-gateways",
         "vpc-interface-endpoint-no-visible-traffic", "vpc-inactive-interface-endpoints", "vpc-transit-gateway-idle-attachment",
         "vpc-transit-gateway-idle-attachments", "vpc-direct-connect-idle-connection-signal", "networkfirewall-inactive-firewall",
         "kms-delete-unused-customer-keys", "secretsmanager-delete-unused-secrets", "waf-remove-unused-webacls-rules",
         "gcp-disk-unattached", "gcp-ip-unused", "gcp-snapshot-old", "gcp-vm-stopped-disks",
         "az-disk-unattached", "az-ip-unattached", "az-nat-unused", "az-registry-unused", "az-vm-stopped", "az-vm-deallocated-disks",
         "az-plan-stopped", "az-plan-empty", "az-lb-empty", "az-appgw-empty", "az-snapshot-old"}
# A rule added later is idle when its name says so; little traffic or out-of-hours use is a different saving.
NAMED = re.compile(r"(^|-)(idle|unused|unattached|inactive|stopped|deallocated|empty|orphaned|no-connections|without-visible|old)(-|$)")
NOT_IDLE = re.compile(r"low-utilization|little-traffic|nonprod|nonbusiness|nightly|non-prod")
# The clouds' own recommendations: Cost Optimization Hub stops or deletes idle resources; Google's idle recommenders.
CLOUD_ACTIONS = {"stop", "delete", "idle"}


def is_idle(r: dict) -> bool:
    if (r.get("kind") or "resource") != "resource":
        return False
    rule = r.get("rule_id") or ""
    if rule:
        return rule in RULES or bool(NAMED.search(rule)) and not NOT_IDLE.search(rule)
    if "idle" in (r.get("type_id") or "").lower():  # google.compute.instance.IdleResourceRecommender, google.cloudsql.instance.IdleRecommender
        return True
    return r.get("source_type") == "aws_native" and (r.get("action") or "").strip().lower() in CLOUD_ACTIONS


def _cents(value) -> int:
    return int((Decimal(str(value or 0)) * 100).quantize(Decimal(1), ROUND_HALF_EVEN))


def section_of(r: dict) -> str:
    return r.get("section") or optimize_sections.place(r["service"], r.get("component"))


def _resource(r: dict) -> str:
    return "|".join([r.get("account_id") or "", r.get("resource_key") or r.get("resource_arn") or r.get("resource_id") or r["id"]])


def _kind(r: dict) -> str:
    label = (r.get("resource_type") or "").strip()
    if not label or label.lower() in ("other", "none"):
        label = r.get("service") or "Other"
    return label[:1].upper() + label[1:]


def summarize(rows: list[dict]) -> dict:
    """What a set of idle recommendations comes to. A resource with several findings is counted once: its cost once, and its saving
    only where the report counts it (the largest saving for that resource, whichever view it shows in). A resource costs at least what
    removing it saves: where the bill does not name it, its cost is the largest saving estimated for it."""
    cost, kinds, priced = {}, {}, set()
    for r in rows:
        key = _resource(r)
        known = r.get("current_monthly_cost_usd")
        if known is not None:
            priced.add(key)
        cost[key] = max(cost.get(key, 0), _cents(known), _cents(r.get("monthly_savings_usd")))
        kinds.setdefault(_kind(r), {"resources": set(), "saving": 0})["resources"].add(key)
        if r.get("counted"):
            kinds[_kind(r)]["saving"] += _cents(r.get("monthly_savings_usd"))
    saving = sum(_cents(r.get("monthly_savings_usd")) for r in rows if r.get("counted"))
    return {"resource_count": len(cost), "recommendation_count": len(rows), "monthly_cost_usd": sum(cost.values()) / 100,
            "priced_resources": len(priced), "unpriced_resources": sum(1 for k, v in cost.items() if not v),
            "potential_monthly_savings_usd": saving / 100,
            "kinds": sorted(({"name": name, "resource_count": len(k["resources"]), "monthly_cost_usd": sum(cost[x] for x in k["resources"]) / 100,
                              "potential_monthly_savings_usd": k["saving"] / 100} for name, k in kinds.items()),
                            key=lambda k: (-k["monthly_cost_usd"], -k["resource_count"], k["name"]))}


def view(report: dict, section: str = "") -> dict:
    """{"idle": totals, "idle_sections": one per kind of service with idle resources, "recommendations": the largest first}."""
    rows = [r for r in report["recommendations"] if is_idle(r)]
    by_section = {}
    for r in rows:
        by_section.setdefault(section_of(r), []).append(r)
    parts = [{"id": key, "name": sections.SECTIONS.get(key, key.title()), **summarize(by_section[key])} for key in sections.SECTIONS if key in by_section]
    parts += [{"id": key, "name": key.title(), **summarize(found)} for key, found in by_section.items() if key not in sections.SECTIONS]
    parts.sort(key=lambda s: (-s["monthly_cost_usd"], -s["potential_monthly_savings_usd"], s["name"]))
    if section and section not in by_section:
        raise ValueError("unknown idle view")
    chosen = by_section.get(section, []) if section else rows
    chosen = sorted(chosen, key=lambda r: (not r.get("counted"), -(r.get("monthly_savings_usd") or 0), -(r.get("current_monthly_cost_usd") or 0), r["id"]))
    return {"view": "idle", "idle": summarize(rows), "idle_sections": parts, "section": next((s for s in parts if s["id"] == section), None),
            "recommendations": chosen[:200], "total_recommendations": len(chosen)}
