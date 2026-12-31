"""Fix the waste first, then commit (owner's decision, 31 December 2026).

A Savings Plan is sized from the use of the last weeks. Use that an open Optimize recommendation would remove (an idle server that
is stopped, a server that is made smaller) is still in that measure, so a plan bought before the fix commits to machines that will
not be there. This module says how much of that there is, before a person or the coverage policy buys.

Three figures, all from recommendations the Optimize report counts (each resource once, nothing estimated here):

- open: every counted recommendation and what they save in a month;
- idle: those of them about a resource nobody uses (optimize_idle);
- covered: those of them that remove use a given kind of Savings Plan pays for, and the same amount per hour.

The hourly amount is a ceiling, not a forecast. A recommendation's saving is in the prices paid today; a plan's commitment is in the
plan's lower prices. So fixes that save $X an hour remove at most $X an hour of what a plan could have covered. The coverage policy
holds back the whole of it, which errs towards buying less. A commitment can be added later and never taken back.

Money is whole cents; an hourly amount is rounded up to the plan's step of $0.001.
"""
from __future__ import annotations

from decimal import ROUND_CEILING, ROUND_HALF_EVEN, Decimal

from . import optimize_idle

HOURS_PER_MONTH = 730  # as the purchase totals count a month
STEP = Decimal("0.001")
MAX_ROWS = 3000
# The services whose use each kind of plan pays for, by the report's service keys. EC2 here is instance use only: disks and addresses
# are EC2-Other. Fargate is under ecs.
PLAN_SERVICES = {
    "COMPUTE_SP": {"ec2", "ecs", "lambda"},
    "EC2_INSTANCE_SP": {"ec2"},
    "SAGEMAKER_SP": {"sagemaker"},
    "DATABASE_SP": {"rds", "dynamodb", "elasticache", "docdb", "neptune", "keyspaces", "timestream", "dms"},
}
# A finding about storage, or about a server that is already stopped, removes no use a plan pays for.
NOT_USE = ("storage", "stopped", "snapshot", "volume", "backup")


def _cents(value) -> int:
    return int((Decimal(str(value or 0)) * 100).quantize(Decimal(1), ROUND_HALF_EVEN))


def _plans(r: dict) -> list[str]:
    words = " ".join(str(r.get(k) or "") for k in ("resource_type", "rule_id", "component")).lower()
    if any(w in words for w in NOT_USE):
        return []
    return [plan for plan, services in PLAN_SERVICES.items() if r.get("service") in services]


def view(report: dict) -> dict:
    """The counted recommendations as small rows, the largest saving first: {"id", "service", "region", "cents", "idle", "plans"}.
    Beyond MAX_ROWS the rest is kept as sums by service, Region, idle and plans, so the totals stay whole."""
    found = [{"id": r["id"], "service": r["service"], "region": r.get("region") or "", "cents": _cents(r.get("monthly_savings_usd")),
              "idle": optimize_idle.is_idle(r), "plans": _plans(r)}
             for r in report["recommendations"] if r.get("counted") and (r.get("kind") or "resource") == "resource"]
    found = sorted((r for r in found if r["cents"] > 0), key=lambda r: (-r["cents"], r["id"]))
    more = {}
    for r in found[MAX_ROWS:]:
        key = (r["service"], r["region"], r["idle"], tuple(r["plans"]))
        kept = more.setdefault(key, {"service": r["service"], "region": r["region"], "idle": r["idle"], "plans": r["plans"], "count": 0, "cents": 0})
        kept["count"] += 1
        kept["cents"] += r["cents"]
    return {"view": "waste", "rows": found[:MAX_ROWS], "more": list(more.values()), "window": report.get("window"), "generated": report.get("generated")}


def _usd(cents: int) -> str:
    return f"{Decimal(cents) / 100:.2f}"


def hourly(cents: int) -> Decimal:
    """A month's saving as an amount per hour, rounded up to $0.001."""
    return (Decimal(cents) / 100 / HOURS_PER_MONTH).quantize(STEP, ROUND_CEILING)


def _sum(rows: list[dict]) -> dict:
    return {"count": sum(r.get("count", 1) for r in rows), "monthly_usd": _usd(sum(r["cents"] for r in rows))}


def summary(found: dict, kept: set | frozenset = frozenset(), plan_type: str | None = None, region: str = "", commitment: str | None = None) -> dict:
    """What is open before a commitment. kept: recommendations a person decided to keep or marked wrong; they are not waste.
    With a plan type, also what the open fixes would remove of the use that plan pays for, and how much of the order that could be."""
    rows = [r for r in found["rows"] if r["id"] not in kept] + list(found.get("more") or [])
    out = {"open": _sum(rows), "idle": _sum([r for r in rows if r["idle"]]), "window": found.get("window"), "generated": found.get("generated")}
    if plan_type in PLAN_SERVICES:
        mine = [r for r in rows if plan_type in r["plans"] and (plan_type != "EC2_INSTANCE_SP" or r["region"] == region)]
        per_hour = hourly(sum(r["cents"] for r in mine))
        out["covered"] = {**_sum(mine), "plan_type": plan_type, "hourly_usd": str(per_hour)}
        if commitment is not None:
            asked = Decimal(commitment)
            at_most = min(asked, per_hour)
            out["covered"].update({"could_be_unused_hourly_usd": str(at_most.quantize(STEP)), "left_hourly_usd": str((asked - at_most).quantize(STEP)),
                                   "share_pct": int((at_most * 100 / asked).quantize(Decimal(1), ROUND_CEILING)) if asked else 0})
    return out


def hold_back(found: dict, kept: set | frozenset, plan_type: str) -> Decimal:
    """The hourly amount the coverage policy does not buy while fixes are open: the whole ceiling."""
    return Decimal(summary(found, kept, plan_type)["covered"]["hourly_usd"])
