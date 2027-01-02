"""CostLens's own forecast from the bill, for anything the bill can be split by, business groups included.

AWS's forecast cannot see groups whose rules live in CostLens, so this one is worked out here and always named as
CostLens's estimate. The method is small enough to check by hand:

  level    the average cost a day over the last 14 days
  trend    half of the change between the 14 days before and the last 14 days, a day, followed for 30 days and then held
  weekday  each weekday's usual share of an average day, from the last 28 days
  range    how far single days strayed from that pattern over the last 28 days, added up over the days ahead

Amounts are whole cents read from the exact bill figures; the arithmetic is decimal, never floating point.
Fewer than 14 days of history gives no figure.
"""
from __future__ import annotations

import calendar
from datetime import date, timedelta
from decimal import ROUND_HALF_EVEN, Decimal

NEEDED, LEVEL_DAYS, PATTERN_DAYS, TREND_DAYS = 14, 14, 28, 30
WIDTH = Decimal("1.2816")  # 8 of 10 days fall inside this many deviations when days stray independently
HORIZONS = (0, 1, 3, 6, 12)  # months after the current one


def _mean(values):
    return sum(values, Decimal(0)) / len(values) if values else Decimal(0)


def _cents(value: Decimal) -> int:
    return int(value.quantize(Decimal(1), rounding=ROUND_HALF_EVEN))


def month_end(day: date, months: int = 0) -> date:
    """The last day of the month `months` after the month of `day`."""
    month = day.month - 1 + months
    year, month = day.year + month // 12, month % 12 + 1
    return date(year, month, calendar.monthrange(year, month)[1])


def model(history: list[tuple[date, int]]):
    """What the recent days say about a usual day. `history` is consecutive days, oldest first, in cents. None when too short."""
    if len(history) < NEEDED:
        return None
    values = [Decimal(v) for _, v in history]
    level = _mean(values[-LEVEL_DAYS:])
    before = values[-2 * LEVEL_DAYS:-LEVEL_DAYS]
    trend = (level - _mean(before)) / LEVEL_DAYS / 2 if len(before) == LEVEL_DAYS else Decimal(0)
    recent = history[-PATTERN_DAYS:]
    usual = _mean([Decimal(v) for _, v in recent])
    weekday = {}
    if len(recent) == PATTERN_DAYS and usual > 0:
        for w in range(7):
            weekday[w] = _mean([Decimal(v) for d, v in recent if d.weekday() == w]) / usual
    strays = [Decimal(v) - usual * weekday.get(d.weekday(), Decimal(1)) for d, v in recent]
    spread = (_mean([s * s for s in strays])).sqrt() if strays else Decimal(0)
    return {"level": level, "trend": trend, "weekday": weekday, "spread": spread, "last": history[-1][0]}


def day_cost(m, day: date) -> Decimal:
    ahead = min((day - m["last"]).days, TREND_DAYS)
    return max(Decimal(0), (m["level"] + m["trend"] * ahead) * m["weekday"].get(day.weekday(), Decimal(1)))


def project(history: list[tuple[date, int]], until: date) -> dict:
    """Month by month from the day after the last known day to `until`: what is known, what is expected, and the likely range."""
    m = model(history)
    if m is None:
        return {"status": "short", "days": len(history), "needed": NEEDED}
    known = {}
    for d, v in history:
        known[(d.year, d.month)] = known.get((d.year, d.month), 0) + v
    months, day, ahead = [], m["last"] + timedelta(days=1), 0
    first = (m["last"].year, m["last"].month)
    if day > until:
        return {"status": "ok", "months": [], "level": _cents(m["level"]), "trend": _cents(m["trend"]), "through": m["last"].isoformat()}
    cursor = date(m["last"].year, m["last"].month, 1)
    while cursor <= until:
        key, last_day, expected, days = (cursor.year, cursor.month), min(month_end(cursor), until), Decimal(0), 0
        while day <= last_day:
            expected += day_cost(m, day)
            day, days = day + timedelta(days=1), days + 1
        ahead += days
        actual = known.get(key, 0) if key == first else 0
        reach = WIDTH * m["spread"] * Decimal(ahead).sqrt()  # the range covers every forecast day up to the end of this month
        months.append({"month": f"{key[0]:04d}-{key[1]:02d}", "actual": actual, "expected": _cents(expected), "total": actual + _cents(expected),
                       "low": actual + max(0, _cents(expected - reach)), "high": actual + _cents(expected + reach), "days": days,
                       "complete": last_day == month_end(cursor)})
        cursor = month_end(cursor) + timedelta(days=1)
    return {"status": "ok", "months": months, "level": _cents(m["level"]), "trend": _cents(m["trend"]), "through": m["last"].isoformat()}


CUTS = (10, 20)  # the days of a month on which the replay makes its estimate


def backtest(history: list[tuple[date, int]]) -> dict:
    """How close this method came on the bill's own past months.

    For every whole month in `history` (consecutive settled days, oldest first, in cents) the estimate for the month's end is made
    again from only what was known on the 10th and on the 20th, and set beside what the month really cost."""
    samples = []
    if history:
        cost, first, last = dict(history), history[0][0], history[-1][0]
        month = first if first.day == 1 else month_end(first) + timedelta(days=1)
        while month_end(month) <= last:
            end = month_end(month)
            actual = sum(cost.get(month + timedelta(days=i), 0) for i in range(end.day))
            for cut in CUTS:
                made = project([(d, v) for d, v in history if d <= month.replace(day=cut)], end)
                if made["status"] == "ok" and made["months"] and actual > 0:
                    m = made["months"][-1]
                    off = (Decimal(m["total"] - actual) * 100 / actual).quantize(Decimal("0.1"), rounding=ROUND_HALF_EVEN)
                    samples.append({"month": f"{month.year:04d}-{month.month:02d}", "day": cut, "expected": m["total"], "low": m["low"], "high": m["high"], "actual": actual,
                                    "off_pct": float(off), "inside": m["low"] <= actual <= m["high"]})
            month = end + timedelta(days=1)
    cuts = []
    for cut in CUTS:
        mine = [s for s in samples if s["day"] == cut]
        if mine:
            typical = (sum((abs(Decimal(str(s["off_pct"]))) for s in mine), Decimal(0)) / len(mine)).quantize(Decimal("0.1"), rounding=ROUND_HALF_EVEN)
            cuts.append({"day": cut, "months": len(mine), "typical_off_pct": float(typical), "inside": sum(1 for s in mine if s["inside"])})
    return {"status": "ok" if samples else "short", "cuts": cuts, "samples": samples}


def settled_days(result: dict, today: date | None = None) -> list[tuple[date, int]]:
    """The whole-bill days of one daily cost query as consecutive days, a day without cost as zero, without today and yesterday."""
    if result.get("status") != "ok" or not result.get("buckets"):
        return []
    by_day = dict(zip(result["buckets"], result["bucket_totals_cents"]))
    given = sorted(date.fromisoformat(b) for b in by_day)
    days = [given[0] + timedelta(days=i) for i in range((given[-1] - given[0]).days + 1)]
    return [(d, by_day.get(d.isoformat(), 0)) for d in days if today is None or d < today - timedelta(days=1)]


def report(result: dict, months_ahead: int, today: date | None = None, until: date | None = None) -> dict:
    """A forecast for the whole and for each line of one daily cost query. `result` is an explore result by day.

    The bill for today and yesterday is still filling up, so with `today` given those days count as not yet known."""
    if until is None and months_ahead not in HORIZONS:
        raise ValueError("Forecast to the end of this month, or 1, 3, 6 or 12 months further.")
    if result.get("status") != "ok" or not result.get("buckets"):
        return {"status": "no_data", "reason": result.get("message") or result.get("summary") or "There is no billing data for these choices."}
    given = [date.fromisoformat(b) for b in result["buckets"]]
    days = [given[0] + timedelta(days=i) for i in range((given[-1] - given[0]).days + 1)]  # a day without any cost is a day of zero, not a gap
    place = {d: i for i, d in enumerate(given)}
    whole_day = lambda values: [values[place[d]] if d in place else 0 for d in days]
    keep = len([d for d in days if today is None or d < today - timedelta(days=1)])
    if not keep:
        return {"status": "no_data", "reason": "The bill has no settled day yet for these choices."}
    days = days[:keep]
    start = today or days[-1]
    if until is None:
        until = month_end(start, months_ahead)
    elif not start < until <= start + timedelta(days=366):
        raise ValueError("Choose a last day after today and within the next 12 months.")

    def one(values):
        history = list(zip(days, values))
        past = {}
        for d, v in history:
            past[f"{d.year:04d}-{d.month:02d}"] = past.get(f"{d.year:04d}-{d.month:02d}", 0) + v
        return {"past": [{"month": k, "actual": v} for k, v in sorted(past.items())], **project(history, until)}

    whole = one(whole_day(result["bucket_totals_cents"])[:keep])
    lines = [{"key": s["key"], "name": s.get("name") or s["key"], **one(whole_day(s["values_cents"])[:keep])} for s in result.get("series", [])] if result["query"].get("group_by") else []
    return {"status": whole["status"] if whole["status"] != "ok" else "ok", "whole": whole, "lines": lines, "until": until.isoformat(), "through": days[-1].isoformat(),
            "first_day": days[0].isoformat(), "group_label": result.get("group_label"), "metric_label": result.get("metric_label"),
            "warnings": [w.replace(" Unobserved days are not filled with zero.", "") for w in result.get("warnings", [])]}  # this forecast does count such a day as zero
