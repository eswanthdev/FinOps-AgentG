"""What a commitment would have done, worked out by CostLens from the bill, for clouds that give no analysis of their own.

A commitment is a fixed amount each hour, paid whether it is used or not. Each hour it pays for eligible use at the discounted price,
the use with the largest discount first, until the amount is spent; the rest of the use is paid at the normal price. Microsoft applies
an Azure savings plan this way, and Google applies a resource-based commitment the same way for one machine series in one region
(one discount rate, so the order does not matter there).

The cost copies CostLens keeps give one total a day, not each hour. A day is treated as hours of equal use, so a day whose use came
in bursts shows a little more saving than the hourly truth. Every result says so. Money is integer nano-units of the bill's currency;
discount rates are Decimal fractions from the cloud's own price list. Nothing here reads or changes a cloud.
"""
from __future__ import annotations

from decimal import ROUND_HALF_EVEN, Decimal

HOURS_A_MONTH = Decimal(730)
NANO = Decimal(10**9)
DAILY_NOTE = ("The bill gives one total a day, so each day is treated as hours of equal use. Where use came in bursts within a day, "
              "the real saving is a little lower than shown.")


def _day(lines, hours: int, hourly: Decimal) -> tuple[Decimal, Decimal, Decimal]:
    """(normal-price use covered, commitment used, commitment paid) of one day. lines: (rate, normal-price nanos)."""
    paid = hourly * hours
    left, covered = paid, Decimal(0)
    for rate, normal in sorted(lines, key=lambda line: -line[0]):
        if left <= 0:
            break
        if rate <= 0 or rate >= 1 or normal <= 0:
            continue
        price = Decimal(normal) * (1 - rate)
        if price <= left:
            covered += Decimal(normal)
            left -= price
        else:
            covered += left / (1 - rate)
            left = Decimal(0)
    return covered, paid - left, paid


def run(days: list[dict], hourly: Decimal) -> dict:
    """The commitment (nano-units an hour) applied to each day. days: {"day", "hours", "lines": [(rate, nanos)], "covered_now": nanos}."""
    hourly = Decimal(hourly)
    each, eligible, covered, used, paid, before = [], Decimal(0), Decimal(0), Decimal(0), Decimal(0), Decimal(0)
    for d in days:
        normal = sum((Decimal(n) for rate, n in d["lines"] if 0 < rate < 1 and n > 0), Decimal(0))
        c, u, p = _day(d["lines"], d["hours"], hourly)
        now = Decimal(d.get("covered_now") or 0)
        each.append({"day": d["day"], "eligible": normal, "covered": c, "used": u, "paid": p, "covered_now": now})
        eligible, covered, used, paid, before = eligible + normal, covered + c, used + u, paid + p, before + now
    return {"days": each, "eligible": eligible, "covered": covered, "used": used, "paid": paid, "covered_now": before,
            "hours": sum(d["hours"] for d in days)}


def _pct(part: Decimal, whole: Decimal):
    return float((part * 100 / whole).quantize(Decimal("0.1"), ROUND_HALF_EVEN)) if whole > 0 else None


def _units(nanos: Decimal, places="0.01"):
    return float((Decimal(nanos) / NANO).quantize(Decimal(places), ROUND_HALF_EVEN))


def point(found: dict, hourly: Decimal) -> dict:
    """One commitment's result, a month at a time (730 hours), in the shape the Purchase Analyzer pages show."""
    hours = Decimal(found["hours"] or 0)
    month = (lambda v: Decimal(v) * HOURS_A_MONTH / hours) if hours else (lambda v: Decimal(0))  # noqa: E731
    saving = found["covered"] - found["paid"]
    still = found["eligible"] - found["covered"]
    whole = found["eligible"] + found["covered_now"]
    return {"hourly": _units(Decimal(hourly), "0.001"), "coverage_pct": _pct(found["covered_now"] + found["covered"], whole), "utilization_pct": _pct(found["used"], found["paid"]),
            "savings_month": _units(month(saving)), "savings_pct": _pct(saving, found["eligible"]), "wastage_month": _units(month(found["paid"] - found["used"])),
            "commitment_month": _units(month(found["paid"])), "on_demand_month": _units(month(still)), "total_month": _units(month(found["paid"] + still))}


def breakpoints(days: list[dict]) -> list[Decimal]:
    """The hourly amounts at which the saving can turn: the amount that covers each day fully. The best commitment is one of them."""
    out = set()
    for d in days:
        if d["hours"]:
            spend = sum((Decimal(n) * (1 - rate) for rate, n in d["lines"] if 0 < rate < 1 and n > 0), Decimal(0))
            if spend > 0:
                out.add(spend / d["hours"])
    return sorted(out)


def best(days: list[dict], step: Decimal | None = None) -> Decimal | None:
    """The hourly amount that saves the most, or None when no amount saves anything. step: round to the amounts that can be bought."""
    candidates = set()
    for b in breakpoints(days):
        if step:
            low = (b / step).to_integral_value(rounding="ROUND_FLOOR") * step
            candidates.update(x for x in (low, low + step) if x > 0)
        else:
            candidates.add(b)
    scored = []
    for c in candidates:
        found = run(days, c)
        scored.append((found["covered"] - found["paid"], -c, c))
    top = max(scored, default=None)
    return top[2] if top and top[0] > 0 else None


def for_coverage(days: list[dict], target: Decimal, step: Decimal | None = None) -> Decimal | None:
    """The smallest hourly amount that reaches the target share (0 to 100) of eligible use covered, with what is held now."""
    top = max(breakpoints(days), default=None)
    if top is None:
        return None

    def share(c):
        found = run(days, c)
        whole = found["eligible"] + found["covered_now"]
        return (found["covered_now"] + found["covered"]) * 100 / whole if whole > 0 else Decimal(0)
    if share(top) < target:
        return top
    low, high = Decimal(0), top
    for _ in range(60):
        mid = (low + high) / 2
        low, high = (low, mid) if share(mid) >= target else (mid, high)
    if step:
        high = (high / step).to_integral_value(rounding="ROUND_CEILING") * step
    return high


def curve(days: list[dict], amounts: int = 16, step: Decimal | None = None) -> list[tuple[Decimal, dict]]:
    """The result of evenly spaced hourly amounts, up to the one that covers the busiest day, and the best one among them."""
    top = max(breakpoints(days), default=None)
    if top is None:
        return []
    picks = {top * k / amounts for k in range(1, amounts + 1)}
    if step:
        picks = {max(step, (p / step).to_integral_value() * step) for p in picks}
    found = best(days, step)
    if found:
        picks.add(found)
    return [(c, run(days, c)) for c in sorted(picks)]


def daily(found: dict) -> list[dict]:
    """The days of one result, for the day-by-day table: still at the normal price, coverage now and with, use of the commitment."""
    out = []
    for d in found["days"]:
        whole = d["eligible"] + d["covered_now"]
        out.append({"day": d["day"], "on_demand": _units(d["eligible"] - d["covered"]), "commitment": _units(d["paid"]),
                    "coverage_now_pct": _pct(d["covered_now"], whole), "coverage_pct": _pct(d["covered_now"] + d["covered"], whole), "utilization_pct": _pct(d["used"], d["paid"])})
    return out
