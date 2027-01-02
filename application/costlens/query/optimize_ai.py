"""AI recommendations live in the AI providers workspace (owner's decision, 2 January 2027).

A cloud's Optimize report is split in two before a page reads it: everything but the AI kind of service for the cloud's own
Optimize page, and the AI kind alone for the AI providers workspace. A recommendation is in exactly one of the two, so a saving
is never shown in both, and each half's totals are the sums of its own service rows. Commitments cover servers and databases,
so they stay with the cloud. The work queue, the waste-first check, Commitments and Govern still read the whole report.
"""
from __future__ import annotations

from . import optimize_sections

SECTION = "ai"
PREFIX = "ai/"
# The views a page shows; the others (actions, waste, commitments, governance) read the whole report.
SPLIT = ("overview", "all", "", "idle", "applications", "application", "unplaced")
NATIVE = {"aws_native": "aws_native", "azure_advisor": "azure_native", "google_recommender": "gcp_native"}


def is_ai(row: dict, component=None) -> bool:
    """Whether a service row or a recommendation belongs to the AI kind of service."""
    return (row.get("section") or optimize_sections.place(row.get("service") or row["key"], component or row.get("component"))) == SECTION


def shown(view: str) -> bool:
    return view in SPLIT or view.startswith(("idle:", "section:", "service:"))


def part(report: dict, ai: bool) -> dict:
    """The AI half of a report, or the rest of it. The report itself is not changed."""
    if report.get("state") != "ok":
        return report
    services = [s for s in report["services"] if is_ai(s) == ai]
    recs = [r for r in report["recommendations"] if is_ai(r) == ai]
    keys = {s["key"] for s in services}
    totals = {**report["totals"],
              "potential_monthly_savings_usd": round(sum(s.get("potential_monthly_savings_usd") or 0 for s in services), 2),
              "monthly_cost_usd": round(sum(s.get("monthly_cost_usd") or 0 for s in services), 2),
              "recommendation_count": len(recs),
              "costlens_rules": sum(1 for r in recs if r.get("source_type") == "costlens_rule")}
    for name, kind in NATIVE.items():
        if name in totals:
            totals[name] = sum(1 for r in recs if r.get("source_type") == kind)
    if ai:
        totals["commitments"] = None
    return {**report, "services": services, "recommendations": recs, "totals": totals,
            "tabs": [t for t in report.get("tabs") or [] if t["key"] in keys]}


def choose(report: dict, view: str) -> tuple[dict, str]:
    """The half of the report a view reads, and the view's name without the workspace's prefix.

    One service is read from the half it is in, whoever asks: a decision on a recommendation names its service, not a workspace."""
    ai, name = view.startswith(PREFIX), view.removeprefix(PREFIX)
    if report.get("state") != "ok" or not (ai or shown(name)):
        return report, name
    if name.startswith("service:"):
        ai = any(s["key"] == name[8:] and is_ai(s) for s in report["services"])
    return part(report, ai), name
