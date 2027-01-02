"""Today's AI spend on AWS, within minutes (owner's decision, 2 January 2027): what AWS's own AI cost dashboard opens with.

The bill is about a day late, so this is the one AI figure that is not read from it. It comes from Cost Explorer's `GetCostAndUsage`
with the estimated contracted cost of the three AI usage groups AWS reports this way (Amazon Bedrock tokens, Kiro credits, AWS Quick
agent hours). It is an estimate and can differ from the bill; the page says so. Read-only, at most one paid call in thirty minutes for
each account, and two when hourly data is switched off in Cost Explorer: then only the day's total is shown."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from decimal import ROUND_HALF_EVEN, Decimal
import time

from .money_text import money

GROUPS = ("Bedrock: Inference Model (Token)", "Kiro: Credit Pooling Consumption", "Quick: Agent Hour Consumption")
METRIC = "EstimatedContractedCost"
KEEP_SECONDS = 1800  # owner's decision, 2 January 2027: the data is hourly, so half an hour is often enough
_kept: dict = {}


def _nanos(amount) -> int:
    return int((Decimal(str(amount or "0")) * 10**9).quantize(Decimal(1), rounding=ROUND_HALF_EVEN))


def _buckets(ce, start: str, end: str, granularity: str) -> list[tuple[str, int]]:
    out, token = [], None
    for _ in range(5):
        found = ce.get_cost_and_usage(TimePeriod={"Start": start, "End": end}, Granularity=granularity, Metrics=[METRIC],
                                      Filter={"Dimensions": {"Key": "USAGE_TYPE_GROUP", "Values": list(GROUPS)}}, **({"NextPageToken": token} if token else {}))
        for row in found.get("ResultsByTime") or []:
            total = (row.get("Total") or {}).get(METRIC) or {}
            if (total.get("Unit") or "USD") != "USD":
                raise ValueError("Cost Explorer answered in a currency other than US dollars.")
            out.append((row["TimePeriod"]["Start"], _nanos(total.get("Amount"))))
        token = found.get("NextPageToken")
        if not token:
            break
    return out


def _reason(exc) -> str:
    error = (getattr(exc, "response", None) or {}).get("Error", {})
    if "AccessDenied" in (error.get("Code") or ""):
        return "CostLens may not read Cost Explorer in this account."
    return error.get("Message") or str(exc) or "Cost Explorer did not answer."


def read(ce, now: datetime) -> dict:
    """Today so far (UTC), the same hours of yesterday, and each of the last 24 hours."""
    now = now.astimezone(timezone.utc)
    today = now.replace(hour=0, minute=0, second=0, microsecond=0)
    yesterday, hour = today - timedelta(days=1), now.replace(minute=0, second=0, microsecond=0)
    stamp = lambda t: t.strftime("%Y-%m-%dT%H:%M:%SZ")  # noqa: E731
    base = {"status": "ok", "as_of": stamp(now), "day": today.date().isoformat(), "metric": "Estimated cost at your contracted rates"}
    try:
        rows = dict(_buckets(ce, stamp(yesterday), stamp(hour + timedelta(hours=1)), "HOURLY"))
    except Exception as hourly:  # hourly data is a Cost Explorer setting: without it the day's total still answers
        try:
            days = dict(_buckets(ce, yesterday.date().isoformat(), (today + timedelta(days=1)).date().isoformat(), "DAILY"))
        except Exception as exc:
            return {"status": "unavailable", "reason": _reason(exc)}
        spent, before = days.get(today.date().isoformat(), 0), days.get(yesterday.date().isoformat(), 0)
        return {**base, "hourly": False, "today_nanos": spent, "today": money(spent), "yesterday_nanos": before, "yesterday": money(before), "hours": [],
                "note": "Hourly data is switched off in Cost Explorer, so the last 24 hours are not shown. " + _reason(hourly)}
    at = lambda t: rows.get(stamp(t), 0)  # noqa: E731
    passed = int((hour - today).total_seconds() // 3600) + 1  # the hours of today that have begun
    spent = sum(at(today + timedelta(hours=i)) for i in range(passed))
    before = sum(at(yesterday + timedelta(hours=i)) for i in range(passed))
    last = [(hour - timedelta(hours=23 - i)) for i in range(24)]
    top = max((at(t) for t in last), default=0)
    change = spent - before
    return {**base, "hourly": True, "today_nanos": spent, "today": money(spent), "yesterday_nanos": before, "yesterday": money(before),
            "change_nanos": change, "change": ("+" if change > 0 else "−" if change < 0 else "") + money(abs(change)),
            "change_pct": f"{round(Decimal(change) * 100 / before)}%" if before > 0 else None,
            "hours": [{"start": stamp(t), "nanos": at(t), "cost": money(at(t)), "level": round(at(t) * 100 / top) if top else 0} for t in last]}


def kept(key: str, make) -> dict:
    """One answer for thirty minutes for each account: every call to Cost Explorer is paid for."""
    hit = _kept.get(key)
    if hit and time.monotonic() - hit[0] < KEEP_SECONDS:
        return hit[1]
    found = make()
    if found.get("status") == "ok":
        _kept[key] = (time.monotonic(), found)
    return found
