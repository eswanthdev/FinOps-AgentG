"""Budgets kept in CostLens: a limit for any part of the bill, business groups included, checked against the bill.

AWS Budgets cannot see a business group, and CostLens does not write budgets to AWS. So these live here: a budget is
a limit, a period, the same filters as a cost query, alert levels and the email addresses to tell. Each hour the bill
is read once for every budget; what was found is kept so the page opens fast. An alert goes out once for each level
in each period. Amounts are whole cents from the exact bill figures; the limit is kept in nanos of the bill's currency.

A budget belongs to one cloud's workspace. Azure budgets (owner's decision, 23 December 2026) read the Azure cost export through the
same queries, in the bill's currency, on actual cost: the export has no amortized cost and no credits.
"""
from __future__ import annotations

import json
import re
import uuid
from datetime import date, timedelta
from decimal import Decimal, InvalidOperation

from ..query import forecast
from ..query.model import CostQuery
from .users import EMAIL

PERIODS = ("monthly", "quarterly", "yearly")
MOST, MOST_ALERTS, MOST_EMAILS = 100, 10, 20
ON = ("actual", "forecast")
NANOS_PER_CENT = 10_000_000
ID = re.compile(r"[0-9a-f]{32}")


def window(period: str, today: date) -> tuple[date, date]:
    """The first and last day of the budget period that holds `today`."""
    if period == "monthly":
        first = today.replace(day=1)
        return first, forecast.month_end(first)
    if period == "quarterly":
        first = date(today.year, 3 * ((today.month - 1) // 3) + 1, 1)
        return first, forecast.month_end(first, 2)
    return date(today.year, 1, 1), date(today.year, 12, 31)


def clean(data, cloud: str = "aws") -> dict:
    """Exactly what a budget may hold; anything else is refused before it is kept."""
    if not isinstance(data, dict) or set(data) - {"id", "name", "period", "limit", "metric", "credits", "filters", "alerts", "emails"}:
        raise ValueError("A budget has a name, a period, a limit, a cost type, a choice about credits, filters, alert levels and email addresses.")
    name = data.get("name").strip() if isinstance(data.get("name"), str) else ""
    if not 1 <= len(name) <= 100 or any(ord(c) < 32 for c in name):
        raise ValueError("Give the budget a name of up to 100 characters.")
    if data.get("period") not in PERIODS:
        raise ValueError("Choose a monthly, quarterly or yearly budget.")
    try:
        limit = Decimal(str(data.get("limit")).replace(",", "").strip())
    except InvalidOperation:
        limit = Decimal(0)
    if not limit.is_finite() or limit <= 0 or limit > Decimal("1000000000") or limit != limit.quantize(Decimal("0.01")):
        raise ValueError("Enter the limit as an amount, for example 2500 or 2500.50." if cloud in ("azure", "gcp") else "Enter the limit in dollars and cents, for example 2500 or 2500.50.")
    metric = data.get("metric", "unblended" if cloud in ("azure", "gcp") else "amortized")
    credits = data.get("credits", "exclude")  # before credits unless asked: a bill that credits pay in full would always read zero
    if cloud == "azure" and (metric != "unblended" or credits != "exclude"):
        raise ValueError("Azure budgets use actual cost: the Azure cost export has no amortized cost and no credits.")
    if cloud == "gcp" and metric != "unblended":
        raise ValueError("Google Cloud budgets use the cost on the billing export, before or after credits; it has no amortized cost.")
    filters = data.get("filters") or {}
    CostQuery.from_dict({"start": "2026-01-01", "end": "2026-01-02", "metric": metric, "credits": credits, "granularity": "daily", "group_by": None, "filters": filters}).validate()
    alerts = data.get("alerts") or []
    if not isinstance(alerts, list) or len(alerts) > MOST_ALERTS or any(
            not isinstance(a, dict) or set(a) != {"percent", "on"} or type(a["percent"]) is not int or not 1 <= a["percent"] <= 1000 or a["on"] not in ON for a in alerts):
        raise ValueError("An alert level is a percentage from 1 to 1000 of the limit, on billed or on expected cost.")
    alerts = sorted({(a["percent"], a["on"]) for a in alerts})
    emails = data.get("emails") or []
    if not isinstance(emails, list) or len(emails) > MOST_EMAILS:
        raise ValueError(f"Give at most {MOST_EMAILS} email addresses.")
    emails = sorted({e.strip().lower() for e in emails if isinstance(e, str) and e.strip()})
    if any(len(e) > 254 or not EMAIL.fullmatch(e) for e in emails):
        raise ValueError("Check the email addresses: one per line, for example name@company.com.")
    spec = {"name": name, "period": data["period"], "limit_nanos": int(limit * 100) * NANOS_PER_CENT, "metric": metric, "credits": credits,
            "filters": {k: sorted(set(v)) for k, v in sorted(filters.items())}, "alerts": [{"percent": p, "on": on} for p, on in alerts], "emails": emails}
    if cloud != "aws":
        spec["cloud"] = cloud
    return spec


def save(conn, user: str, data, now: str, cloud: str = "aws") -> dict:
    spec = clean(data, cloud)
    budget_id = data.get("id") if isinstance(data, dict) else None
    if budget_id is None:
        if conn.execute("SELECT COUNT(*) FROM cost_budgets WHERE deleted = 0").fetchone()[0] >= MOST:
            raise ValueError(f"There are already {MOST} budgets. Remove one first.")
        budget_id = uuid.uuid4().hex
    elif not isinstance(budget_id, str) or not ID.fullmatch(budget_id) or budget_id not in {b["id"] for b in stored(conn, cloud)}:
        raise ValueError("This budget no longer exists. Refresh and try again.")
    conn.execute("INSERT INTO cost_budgets (id, spec, created_by, created_at, updated_by, updated_at, deleted) VALUES (?, ?, ?, ?, ?, ?, 0) "
                 "ON CONFLICT(id) DO UPDATE SET spec = excluded.spec, updated_by = excluded.updated_by, updated_at = excluded.updated_at",
                 (budget_id, json.dumps(spec, sort_keys=True), user, now, user, now))
    return {"id": budget_id, **spec}


def remove(conn, budget_id, user: str, now: str, cloud: str = "aws") -> None:
    if not isinstance(budget_id, str) or not ID.fullmatch(budget_id) or budget_id not in {b["id"] for b in stored(conn, cloud)}:
        raise ValueError("Choose a budget from the list.")
    conn.execute("UPDATE cost_budgets SET deleted = 1, updated_by = ?, updated_at = ? WHERE id = ?", (user, now, budget_id))


def stored(conn, cloud: str = "aws") -> list[dict]:
    """The budgets of one cloud's workspace."""
    rows = conn.execute("SELECT b.id, b.spec, b.updated_by, b.updated_at, s.measured, s.measured_at FROM cost_budgets b LEFT JOIN cost_budget_state s ON s.budget_id = b.id "
                        "WHERE b.deleted = 0 ORDER BY b.created_at").fetchall()
    found = [{"id": r[0], **json.loads(r[1]), "updated_by": r[2], "updated_at": r[3], "measured": json.loads(r[4]) if r[4] else None, "measured_at": r[5]} for r in rows]
    return [b for b in found if b.get("cloud", "aws") == cloud]


def measure(spec: dict, run_query, today: date) -> dict:
    """Billed so far in the period, what the period is expected to end at, and how that stands against the limit."""
    first, last = window(spec["period"], today)
    start = min(first, today - timedelta(days=91))
    result = run_query({"start": start.isoformat(), "end": (today + timedelta(days=1)).isoformat(), "kind": "explore", "granularity": "daily", "metric": spec["metric"],
                        "credits": spec.get("credits", "exclude"), "group_by": None, "filters": spec["filters"], "top_n": 1, "chart": "auto"})
    limit = spec["limit_nanos"] // NANOS_PER_CENT
    found = {"period_start": first.isoformat(), "period_end": last.isoformat(), "limit": limit, "actual": 0, "expected": None, "low": None, "high": None, "state": "on_track", "through": None,
             "billed": [], "path_from": None, "path": [], "reaches": None, "reached": False, "room_a_day": None, "drivers": []}
    by_day = dict(zip(result.get("buckets") or [], result.get("bucket_totals_cents") or [])) if result.get("status") == "ok" else {}
    if not by_day:
        return {**found, "state": "no_data"}
    known = sorted(date.fromisoformat(d) for d in by_day)
    days = [known[0] + timedelta(days=i) for i in range((known[-1] - known[0]).days + 1)]  # a day without any cost is a day of zero, not a gap
    cost = {d: by_day.get(d.isoformat(), 0) for d in days}
    found["actual"] = sum(v for d, v in cost.items() if d >= first)
    found["through"] = known[-1].isoformat()
    running = 0
    for i in range((min(known[-1], last) - first).days + 1):  # billed so far, day by day, for the picture of the period
        running += cost.get(first + timedelta(days=i), 0)
        found["billed"].append(running)
        if running >= limit and not found["reached"]:
            found.update(reached=True, reaches=(first + timedelta(days=i)).isoformat())
    settled = [(d, cost[d]) for d in days if d < today - timedelta(days=1)]
    model = forecast.model(settled)
    if model is not None:
        ahead = [d for d in (model["last"] + timedelta(days=i) for i in range(1, (last - model["last"]).days + 1)) if d >= first]  # only days of this period
        base = sum(v for d, v in settled if d >= first)
        expected, path = Decimal(0), []
        for d in ahead:
            expected += forecast.day_cost(model, d)
            path.append(max(base + forecast._cents(expected), found["billed"][(d - first).days] if (d - first).days < len(found["billed"]) else 0))
            if path[-1] >= limit and found["reaches"] is None:
                found["reaches"] = d.isoformat()
        reach = forecast.WIDTH * model["spread"] * Decimal(len(ahead)).sqrt()
        found.update(expected=max(found["actual"], base + forecast._cents(expected)), low=max(found["actual"], base + max(0, forecast._cents(expected - reach))),
                     high=max(found["actual"], base + forecast._cents(expected + reach)), path=path, path_from=ahead[0].isoformat() if ahead else None)
    found["state"] = "exceeded" if found["actual"] >= limit else "will_exceed" if found["expected"] is not None and found["expected"] >= limit else "on_track"
    left = (last - min(known[-1], last)).days
    if found["actual"] < limit and left > 0:
        found["room_a_day"] = (limit - found["actual"]) // left  # what may still be spent each remaining day to end on the limit
    if found["state"] != "on_track":
        try:
            found["drivers"] = drivers(spec, run_query, today, first)
        except Exception:  # noqa: BLE001 - the budget is measured even when the reasons cannot be read
            found["drivers"] = []
    return found


MOVERS, LOOK_BACK = 3, 30


def drivers(spec: dict, run_query, today: date, first: date) -> list[dict]:
    """What grew most inside this budget: the settled days of the period so far (30 at most) beside the same number of days before them."""
    end = today - timedelta(days=2)  # the last settled day
    days = min((end - first).days + 1, LOOK_BACK)
    if days < 3:
        return []
    start = end - timedelta(days=days - 1)
    one = [v for v in (spec["filters"].get("service") or [])]
    split = "usage_type" if len(one) == 1 else "service"
    result = run_query({"start": (start - timedelta(days=days)).isoformat(), "end": (end + timedelta(days=1)).isoformat(), "kind": "explore", "granularity": "daily", "metric": spec["metric"],
                        "credits": spec.get("credits", "exclude"), "group_by": split, "filters": spec["filters"], "top_n": 12, "chart": "auto"})
    if result.get("status") != "ok" or not result.get("series"):
        return []
    now_days = {(start + timedelta(days=i)).isoformat() for i in range(days)}
    found = []
    for s in result["series"]:
        if s["key"] == "Other":
            continue
        now = sum(v for day, v in zip(result["buckets"], s["values_cents"]) if day in now_days)
        before = sum(v for day, v in zip(result["buckets"], s["values_cents"]) if day not in now_days)
        if now - before > 0:
            found.append({"name": s.get("name") or s["key"], "before": before, "now": now, "more": now - before, "days": days, "by": split})
    return sorted(found, key=lambda m: (-m["more"], m["name"]))[:MOVERS]


def nice(cents: int) -> int:
    """A limit someone would choose: rounded up to two leading digits, in whole dollars, at least one dollar."""
    dollars_up = max(1, -(-cents // 100))
    step = 10 ** max(0, len(str(dollars_up)) - 2)
    return -(-dollars_up // step) * step * 100


HEADROOM = Decimal("1.10")  # a suggested limit leaves a tenth above what the bill says


def suggest(conn, run_query, today: date, group_by: str | None, metric: str = "amortized", credits: str = "exclude", cloud: str = "aws") -> dict:
    """A monthly limit for the whole bill or for each line of one split: the higher of the average of the last three whole months
    and what this month is expected to end at, plus a tenth, rounded up. Lines that already have a monthly budget are marked."""
    this_month = today.replace(day=1)
    back = this_month
    for _ in range(3):
        back = (back - timedelta(days=1)).replace(day=1)
    shape = {"kind": "explore", "metric": metric, "credits": credits, "group_by": group_by or None, "filters": {}, "top_n": 12, "chart": "auto"}
    months = run_query({**shape, "start": back.isoformat(), "end": this_month.isoformat(), "granularity": "monthly"})
    recent = run_query({**shape, "start": (today - timedelta(days=45)).isoformat(), "end": (today + timedelta(days=1)).isoformat(), "granularity": "daily"})
    ahead = forecast.report(recent, 0, today) if recent.get("status") == "ok" else {"status": "no_data"}

    def month_end_total(line):
        return line["months"][0]["total"] if line and line.get("status") == "ok" and line.get("months") else None

    have = {json.dumps(b["filters"], sort_keys=True) for b in stored(conn, cloud) if b["period"] == "monthly"}
    lines = []

    def add(key, name, filters, past, expected):
        usual = sum(past) // len(past) if past else None
        base = max([v for v in (usual, expected) if v is not None], default=None)
        if base is None or base <= 0:
            return
        lines.append({"key": key, "name": name, "filters": filters, "past": past, "usual": usual, "expected": expected,
                      "suggested": nice(forecast._cents(Decimal(base) * HEADROOM)), "has": json.dumps(filters, sort_keys=True) in have})

    ok = months.get("status") == "ok"
    if not group_by:
        add("", "Whole bill", {}, list(months["bucket_totals_cents"]) if ok else [], month_end_total(ahead.get("whole")))
    else:
        coming = {line["key"]: line for line in ahead.get("lines", [])}
        past = {s["key"]: (s.get("name") or s["key"], list(s["values_cents"])) for s in months.get("series", [])} if ok else {}
        for key in list(past) + [k for k in coming if k not in past]:
            if key in ("Other", "(untagged)"):  # no filter can name what is left over
                continue
            name = past[key][0] if key in past else coming[key]["name"]
            add(key, name, {group_by: [key]}, past[key][1] if key in past else [], month_end_total(coming.get(key)))
        lines.sort(key=lambda line: (-line["suggested"], line["name"]))
    return {"lines": lines, "months": list(months.get("buckets") or []) if ok else [], "group_by": group_by or None, "headroom_pct": 10}


def keep(conn, budget_id: str, measured: dict, now: str) -> None:
    conn.execute("INSERT INTO cost_budget_state (budget_id, measured, measured_at) VALUES (?, ?, ?) ON CONFLICT(budget_id) DO UPDATE SET measured = excluded.measured, measured_at = excluded.measured_at",
                 (budget_id, json.dumps(measured, sort_keys=True), now))


def due(conn, budget: dict, measured: dict) -> list[dict]:
    """The alert levels that are reached now and were not yet told in this period."""
    told = {(r[0], r[1]) for r in conn.execute("SELECT percent, on_what FROM cost_budget_alerts WHERE budget_id = ? AND period_start = ?", (budget["id"], measured["period_start"]))}
    reached = []
    for a in budget["alerts"]:
        value = measured["actual"] if a["on"] == "actual" else measured["expected"]
        if value is not None and value * 100 >= a["percent"] * measured["limit"] and (a["percent"], a["on"]) not in told:
            reached.append({**a, "value": value})
    return reached


def told(conn, budget_id: str, period_start: str, alert: dict, now: str, sent: int) -> None:
    conn.execute("INSERT INTO cost_budget_alerts (budget_id, period_start, percent, on_what, value, sent_to, told_at) VALUES (?, ?, ?, ?, ?, ?, ?) ON CONFLICT DO NOTHING",
                 (budget_id, period_start, alert["percent"], alert["on"], alert["value"], sent, now))


def history(conn, budget_id: str) -> list[dict]:
    return [{"period_start": r[0], "percent": r[1], "on": r[2], "value": r[3], "sent_to": r[4], "told_at": r[5]} for r in conn.execute(
        "SELECT period_start, percent, on_what, value, sent_to, told_at FROM cost_budget_alerts WHERE budget_id = ? ORDER BY told_at DESC LIMIT 20", (budget_id,))]


def dollars(cents: int) -> str:
    return f"${cents // 100:,}.{cents % 100:02d}"


def message(budget: dict, measured: dict, alert: dict, site: str, dollars=dollars) -> tuple[str, str]:
    what = "Billed cost" if alert["on"] == "actual" else "Expected cost"
    subject = f"CostLens budget {budget['name']}: {what.lower()} reached {alert['percent']}% of the limit"[:100]
    scope = "; ".join(f"{k}: {', '.join(v)}" for k, v in budget["filters"].items()) or "the whole bill"
    lines = [f"Budget: {budget['name']} ({budget['period']}, {measured['period_start']} to {measured['period_end']})", f"Covers: {scope}", f"Limit: {dollars(measured['limit'])}",
             f"Billed so far: {dollars(measured['actual'])}"]
    if measured["expected"] is not None:
        lines.append(f"Expected by the end of the period: {dollars(measured['expected'])} (CostLens's estimate, likely between {dollars(measured['low'])} and {dollars(measured['high'])})")
    if measured.get("reaches"):
        lines.append(f"{'Passed the limit on' if measured.get('reached') else 'Expected to reach the limit on'} {measured['reaches']}")
    elif measured.get("room_a_day") is not None:
        lines.append(f"Room left: {dollars(measured['room_a_day'])} a day keeps it within the limit")
    for m in measured.get("drivers") or []:
        lines.append(f"Grew most: {m['name']}, {dollars(m['now'])} in the last {m['days']} days against {dollars(m['before'])} in the {m['days']} days before")
    lines += ["", f"{what} has reached {alert['percent']}% of the limit.", "You get this once for this level in this period.", "", site]
    return subject, "\n".join(lines)


def check_all(conn, run_query, today: date, now: str, send=None, site: str = "", cloud: str = "aws", money=dollars) -> dict:
    """The hourly check of one cloud's budgets: measure each, keep what was found, and tell each reached level once.
    money(cents) writes an amount in the bill's currency for the alert email."""
    done = {"budgets": 0, "alerts": 0, "failed": 0}
    for budget in stored(conn, cloud):
        try:
            measured = measure(budget, run_query, today)
        except Exception:  # noqa: BLE001 - one budget that cannot be read must not stop the others
            done["failed"] += 1
            continue
        keep(conn, budget["id"], measured, now)
        done["budgets"] += 1
        for alert in due(conn, budget, measured):
            sent = 0
            if send is not None:
                subject, text = message(budget, measured, alert, site, money)
                sent = sum(1 for email in budget["emails"] if send(email, subject, text))
            told(conn, budget["id"], measured["period_start"], alert, now, sent)
            done["alerts"] += 1
    return done
