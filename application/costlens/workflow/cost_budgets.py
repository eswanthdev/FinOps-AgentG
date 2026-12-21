"""Budgets kept in CostLens: a limit for any part of the bill, business groups included, checked against the bill.

AWS Budgets cannot see a business group, and CostLens does not write budgets to AWS. So these live here: a budget is
a limit, a period, the same filters as a cost query, alert levels and the email addresses to tell. Each hour the bill
is read once for every budget; what was found is kept so the page opens fast. An alert goes out once for each level
in each period. Amounts are whole cents from the exact bill figures; the limit is kept in nano-USD.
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


def clean(data) -> dict:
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
        raise ValueError("Enter the limit in dollars and cents, for example 2500 or 2500.50.")
    metric = data.get("metric", "amortized")
    credits = data.get("credits", "exclude")  # before credits unless asked: a bill that credits pay in full would always read zero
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
    return {"name": name, "period": data["period"], "limit_nanos": int(limit * 100) * NANOS_PER_CENT, "metric": metric, "credits": credits,
            "filters": {k: sorted(set(v)) for k, v in sorted(filters.items())}, "alerts": [{"percent": p, "on": on} for p, on in alerts], "emails": emails}


def save(conn, user: str, data, now: str) -> dict:
    spec = clean(data)
    budget_id = data.get("id") if isinstance(data, dict) else None
    if budget_id is None:
        if conn.execute("SELECT COUNT(*) FROM cost_budgets WHERE deleted = 0").fetchone()[0] >= MOST:
            raise ValueError(f"There are already {MOST} budgets. Remove one first.")
        budget_id = uuid.uuid4().hex
    elif not isinstance(budget_id, str) or not ID.fullmatch(budget_id) or not conn.execute("SELECT 1 FROM cost_budgets WHERE id = ? AND deleted = 0", (budget_id,)).fetchone():
        raise ValueError("This budget no longer exists. Refresh and try again.")
    conn.execute("INSERT INTO cost_budgets (id, spec, created_by, created_at, updated_by, updated_at, deleted) VALUES (?, ?, ?, ?, ?, ?, 0) "
                 "ON CONFLICT(id) DO UPDATE SET spec = excluded.spec, updated_by = excluded.updated_by, updated_at = excluded.updated_at",
                 (budget_id, json.dumps(spec, sort_keys=True), user, now, user, now))
    return {"id": budget_id, **spec}


def remove(conn, budget_id, user: str, now: str) -> None:
    if not isinstance(budget_id, str) or not ID.fullmatch(budget_id):
        raise ValueError("Choose a budget from the list.")
    conn.execute("UPDATE cost_budgets SET deleted = 1, updated_by = ?, updated_at = ? WHERE id = ?", (user, now, budget_id))


def stored(conn) -> list[dict]:
    rows = conn.execute("SELECT b.id, b.spec, b.updated_by, b.updated_at, s.measured, s.measured_at FROM cost_budgets b LEFT JOIN cost_budget_state s ON s.budget_id = b.id "
                        "WHERE b.deleted = 0 ORDER BY b.created_at").fetchall()
    return [{"id": r[0], **json.loads(r[1]), "updated_by": r[2], "updated_at": r[3], "measured": json.loads(r[4]) if r[4] else None, "measured_at": r[5]} for r in rows]


def measure(spec: dict, run_query, today: date) -> dict:
    """Billed so far in the period, what the period is expected to end at, and how that stands against the limit."""
    first, last = window(spec["period"], today)
    start = min(first, today - timedelta(days=91))
    result = run_query({"start": start.isoformat(), "end": (today + timedelta(days=1)).isoformat(), "kind": "explore", "granularity": "daily", "metric": spec["metric"],
                        "credits": spec.get("credits", "exclude"), "group_by": None, "filters": spec["filters"], "top_n": 1, "chart": "auto"})
    limit = spec["limit_nanos"] // NANOS_PER_CENT
    found = {"period_start": first.isoformat(), "period_end": last.isoformat(), "limit": limit, "actual": 0, "expected": None, "low": None, "high": None, "state": "on_track", "through": None}
    by_day = dict(zip(result.get("buckets") or [], result.get("bucket_totals_cents") or [])) if result.get("status") == "ok" else {}
    if not by_day:
        return {**found, "state": "no_data"}
    known = sorted(date.fromisoformat(d) for d in by_day)
    days = [known[0] + timedelta(days=i) for i in range((known[-1] - known[0]).days + 1)]  # a day without any cost is a day of zero, not a gap
    cost = {d: by_day.get(d.isoformat(), 0) for d in days}
    found["actual"] = sum(v for d, v in cost.items() if d >= first)
    found["through"] = known[-1].isoformat()
    settled = [(d, cost[d]) for d in days if d < today - timedelta(days=1)]
    model = forecast.model(settled)
    if model is not None:
        ahead = [model["last"] + timedelta(days=i) for i in range(1, (last - model["last"]).days + 1)]
        expected = sum((forecast.day_cost(model, d) for d in ahead), Decimal(0))
        reach = forecast.WIDTH * model["spread"] * Decimal(len(ahead)).sqrt()
        base = sum(v for d, v in settled if d >= first)
        found.update(expected=max(found["actual"], base + forecast._cents(expected)), low=max(found["actual"], base + max(0, forecast._cents(expected - reach))),
                     high=max(found["actual"], base + forecast._cents(expected + reach)))
    found["state"] = "exceeded" if found["actual"] >= limit else "will_exceed" if found["expected"] is not None and found["expected"] >= limit else "on_track"
    return found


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


def message(budget: dict, measured: dict, alert: dict, site: str) -> tuple[str, str]:
    what = "Billed cost" if alert["on"] == "actual" else "Expected cost"
    subject = f"CostLens budget {budget['name']}: {what.lower()} reached {alert['percent']}% of the limit"[:100]
    scope = "; ".join(f"{k}: {', '.join(v)}" for k, v in budget["filters"].items()) or "the whole bill"
    lines = [f"Budget: {budget['name']} ({budget['period']}, {measured['period_start']} to {measured['period_end']})", f"Covers: {scope}", f"Limit: {dollars(measured['limit'])}",
             f"Billed so far: {dollars(measured['actual'])}"]
    if measured["expected"] is not None:
        lines.append(f"Expected by the end of the period: {dollars(measured['expected'])} (CostLens's estimate, likely between {dollars(measured['low'])} and {dollars(measured['high'])})")
    lines += ["", f"{what} has reached {alert['percent']}% of the limit.", "You get this once for this level in this period.", "", site]
    return subject, "\n".join(lines)


def check_all(conn, run_query, today: date, now: str, send=None, site: str = "") -> dict:
    """The hourly check: measure every budget, keep what was found, and tell each reached level once."""
    done = {"budgets": 0, "alerts": 0, "failed": 0}
    for budget in stored(conn):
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
                subject, text = message(budget, measured, alert, site)
                sent = sum(1 for email in budget["emails"] if send(email, subject, text))
            told(conn, budget["id"], measured["period_start"], alert, now, sent)
            done["alerts"] += 1
    return done
