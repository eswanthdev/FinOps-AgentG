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


CLOUD_TEXT = {"azure": ("Azure", "Azure Monitor's token counts for Azure OpenAI and Foundry models"), "gcp": ("Google Cloud", "Cloud Monitoring's token counts for Vertex AI publisher models")}


def cloud_now(conn, cloud: str, facts: dict, now: datetime) -> dict:
    """Today's AI spend on Azure or Google Cloud, before the bill: the tokens the cloud counted by the hour (`ingest/ai_cloud_tokens.py`,
    read once an hour) priced at what the bill itself charged for a token over its last 30 days, input and output apart. Neither cloud
    gives a cost this early, so this is CostLens's estimate and the page says so. It cannot see a model or price change of today."""
    from fractions import Fraction
    from . import aicost
    name, source = CLOUD_TEXT[cloud]
    read = conn.execute("SELECT read_at, accounts, errors FROM ai_cloud_tokens_read WHERE cloud = ?", (cloud,)).fetchone()
    if read is None:
        return {"status": "unavailable", "reason": f"{name}'s token counts have not been read yet. They are read once an hour."}
    line = aicost.azure_token_line if cloud == "azure" else aicost.gcp_token_line
    cost, tokens = {"input": 0, "output": 0}, {"input": Fraction(0), "output": Fraction(0)}
    for u in facts.get("usage") or []:
        t = line(u["usage"])
        if not t or t["kind"] not in ("input", "output", "cacheread", "cachewrite"):
            continue
        side = "output" if t["kind"] == "output" else "input"
        cost[side] += u["n"]
        tokens[side] += sum((Fraction(Decimal(a)) for _d, _c, a in u["series"]), Fraction(0)) * aicost._per_unit(u.get("unit") or "")
    rate = {side: Fraction(cost[side]) / tokens[side] for side in cost if tokens[side] > 0 and cost[side] > 0}
    if not rate:
        return {"status": "unavailable", "reason": f"{name}'s bill has no token charge in its last 30 days to price today's tokens with."}
    now = now.astimezone(timezone.utc)
    today = now.replace(hour=0, minute=0, second=0, microsecond=0)
    yesterday, hour = today - timedelta(days=1), now.replace(minute=0, second=0, microsecond=0)
    stamp = lambda t: t.strftime("%Y-%m-%dT%H:%M:%SZ")  # noqa: E731
    counted: dict = {}
    for r in conn.execute("SELECT hour, direction, tokens FROM ai_cloud_tokens WHERE cloud = ? AND hour >= ?", (cloud, stamp(yesterday))):
        counted.setdefault(r["hour"], {})[r["direction"]] = r["tokens"]
    priced = lambda t: sum(Fraction(n) * rate.get(side, 0) for side, n in counted.get(stamp(t), {}).items())  # noqa: E731
    whole = round  # a Fraction rounds half to even, to a whole nano
    passed = int((hour - today).total_seconds() // 3600) + 1
    spent, before = whole(sum(priced(today + timedelta(hours=i)) for i in range(passed))), whole(sum(priced(yesterday + timedelta(hours=i)) for i in range(passed)))
    last = [hour - timedelta(hours=23 - i) for i in range(24)]
    each = [whole(priced(t)) for t in last]
    top, change = max(each, default=0), spent - before
    missing = [side for side in ("input", "output") if side not in rate]
    return {"status": "ok", "as_of": read["read_at"], "day": today.date().isoformat(), "hourly": True, "estimate": True,
            "today_nanos": spent, "today": money(spent), "yesterday_nanos": before, "yesterday": money(before),
            "change_nanos": change, "change": ("+" if change > 0 else "−" if change < 0 else "") + money(abs(change)),
            "change_pct": f"{round(Decimal(change) * 100 / before)}%" if before > 0 else None,
            "tokens_today": sum(n for i in range(passed) for n in counted.get(stamp(today + timedelta(hours=i)), {}).values()),
            "hours": [{"start": stamp(t), "nanos": n, "cost": money(n), "level": round(n * 100 / top) if top else 0} for t, n in zip(last, each)],
            "about": f"CostLens's estimate, not {name}'s figure: {source}, read at the time shown, priced at what the bill charged for a token over its last 30 days. "
                     f"{name} gives no cost before its bill. The day runs on UTC. A model or price that changed today is not in it."
                     + (f" The bill has no {' or '.join(missing)} token charge, so those tokens are not priced." if missing else "")
                     + (f" {read['errors']} account{'s' if read['errors'] != 1 else ''} could not be read." if read["errors"] else "")}


def kept(key: str, make) -> dict:
    """One answer for thirty minutes for each account: every call to Cost Explorer is paid for."""
    hit = _kept.get(key)
    if hit and time.monotonic() - hit[0] < KEEP_SECONDS:
        return hit[1]
    found = make()
    if found.get("status") == "ok":
        _kept[key] = (time.monotonic(), found)
    return found
