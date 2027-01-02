"""AI budgets (owner's decision, 2 January 2027; the AI spend plan's Govern, MVP): a monthly limit for a person, a workload or a team,
with the month's spend so far, where it is heading, and an email at each alert level. Notify only: nothing is stopped or capped.

What counts for each:
- a person: the AI seats they hold, a month at the seat price, and what the tools report they spent beyond the seat this month;
- a workload: what its sources cost this month (a workspace or project at a provider, a caller or agent on a cloud's AI bill);
- a team: its people, as above, and the workloads owned by one of them or by the team's name (the map on the Workloads page).
A budget is in one currency and counts only the spend in it; spend in another currency is said and never converted. The month runs
on UTC. Where it is heading is the seats plus the rest at the month's pace so far: an estimate, and the page says so. Each alert
level is told once a month. Amounts are whole nanos; the limit is kept in nanos."""
from __future__ import annotations

import calendar
from datetime import date, timedelta
from decimal import Decimal, InvalidOperation
import json
import uuid

from .users import EMAIL

KINDS = {"person": "Person", "workload": "Workload", "team": "Team"}
CURRENCIES = ("USD", "INR", "EUR", "GBP")
ON = ("actual", "forecast")
MOST, MOST_ALERTS, MOST_EMAILS = 200, 6, 20
DEFAULT_ALERTS = [{"percent": 80, "on": "actual"}, {"percent": 100, "on": "actual"}, {"percent": 100, "on": "forecast"}]


class BudgetError(ValueError):
    pass


def clean(data) -> dict:
    if not isinstance(data, dict) or set(data) - {"id", "name", "kind", "target", "limit", "currency", "alerts", "emails"}:
        raise BudgetError("A budget has a name, whom it is for, a monthly limit, a currency, alert levels and email addresses.")
    name = data.get("name").strip() if isinstance(data.get("name"), str) else ""
    if not 1 <= len(name) <= 100 or any(ord(c) < 32 for c in name):
        raise BudgetError("Give the budget a name of up to 100 characters.")
    if data.get("kind") not in KINDS:
        raise BudgetError("Choose whether the budget is for a person, a workload or a team.")
    target = data.get("target").strip() if isinstance(data.get("target"), str) else ""
    if not 1 <= len(target) <= 254 or any(ord(c) < 32 for c in target):
        raise BudgetError("Choose whom the budget is for.")
    if data["kind"] == "person":
        target = target.lower()
        if not EMAIL.fullmatch(target):
            raise BudgetError("A person is named by their email address.")
    try:
        limit = Decimal(str(data.get("limit")).replace(",", "").strip())
    except InvalidOperation:
        limit = Decimal(0)
    if not limit.is_finite() or limit <= 0 or limit > Decimal("1000000000") or limit != limit.quantize(Decimal("0.01")):
        raise BudgetError("Enter the monthly limit as an amount, for example 500 or 500.50.")
    currency = data.get("currency") or "USD"
    if currency not in CURRENCIES:
        raise BudgetError("Choose the budget's currency.")
    alerts = DEFAULT_ALERTS if data.get("alerts") is None else data["alerts"]
    if not isinstance(alerts, list) or not alerts or len(alerts) > MOST_ALERTS or any(
            not isinstance(a, dict) or set(a) != {"percent", "on"} or type(a["percent"]) is not int or not 1 <= a["percent"] <= 1000 or a["on"] not in ON for a in alerts):
        raise BudgetError("An alert level is a percentage from 1 to 1000 of the limit, on the spend so far or on where it is heading.")
    emails = data.get("emails") or []
    if not isinstance(emails, list) or len(emails) > MOST_EMAILS:
        raise BudgetError(f"Give at most {MOST_EMAILS} email addresses.")
    emails = sorted({e.strip().lower() for e in emails if isinstance(e, str) and e.strip()})
    if any(len(e) > 254 or not EMAIL.fullmatch(e) for e in emails):
        raise BudgetError("Check the email addresses: one per line, for example name@company.com.")
    return {"name": name, "kind": data["kind"], "target": target, "limit_nanos": int(limit * 10**9), "currency": currency,
            "alerts": [{"percent": p, "on": on} for p, on in sorted({(a["percent"], a["on"]) for a in alerts})], "emails": emails}


def stored(conn) -> list[dict]:
    return [{**json.loads(r["spec"]), "id": r["id"], "updated_by": r["updated_by"], "updated_at": r["updated_at"]}
            for r in conn.execute("SELECT id, spec, updated_by, updated_at FROM ai_budgets ORDER BY created_at, id")]


def save(conn, data, user: str, now: str) -> dict:
    spec = clean(data)
    known = {b["id"]: b for b in stored(conn)}
    bid = data.get("id")
    if bid is not None and bid not in known:
        raise BudgetError("This budget is no longer there. Refresh to see the list.")
    if bid is None and len(known) >= MOST:
        raise BudgetError(f"At most {MOST} AI budgets.")
    if any(b["name"].lower() == spec["name"].lower() and b["id"] != bid for b in known.values()):
        raise BudgetError("Another AI budget has this name.")
    with conn:
        if bid is None:
            bid = uuid.uuid4().hex
            conn.execute("INSERT INTO ai_budgets (id, spec, created_by, created_at, updated_by, updated_at) VALUES (?, ?, ?, ?, ?, ?)", (bid, json.dumps(spec, sort_keys=True), user, now, user, now))
        else:
            conn.execute("UPDATE ai_budgets SET spec = ?, updated_by = ?, updated_at = ? WHERE id = ?", (json.dumps(spec, sort_keys=True), user, now, bid))
            conn.execute("DELETE FROM ai_budget_state WHERE budget_id = ?", (bid,))
    return {"id": bid, **spec}


def remove(conn, bid) -> bool:
    if not isinstance(bid, str):
        raise BudgetError("Name the budget to remove.")
    with conn:
        conn.execute("DELETE FROM ai_budget_state WHERE budget_id = ?", (bid,))
        return conn.execute("DELETE FROM ai_budgets WHERE id = ?", (bid,)).rowcount > 0


# ------------------------------------------------------------------ what each budget has spent this month
def month(today: date) -> tuple[date, date, int]:
    """(first day, last day, days in the month)."""
    days = calendar.monthrange(today.year, today.month)[1]
    return today.replace(day=1), today.replace(day=days), days


def spend(conn, found: list[dict], today: date) -> dict:
    """What every person, workload and team spent this month. found: the month's sources (`query/ai_workloads` provider and cloud
    sources, read from the first of the month). Returns {kind: {target: {"fixed": {currency: nanos}, "usage": {currency: nanos}}}}."""
    from ..query.ai_providers import identity
    from . import ai_workloads as register
    first = month(today)[0]
    out = {"person": {}, "workload": {}, "team": {}}

    def add(kind, target, part, currency, nanos):
        cell = out[kind].setdefault(target, {"fixed": {}, "usage": {}})
        cell[part][currency] = cell[part].get(currency, 0) + nanos
    price = {r["provider"]: r["seat_price_nanos"] or 0 for r in conn.execute("SELECT provider, seat_price_nanos FROM ai_tool_summary")}
    for r in conn.execute("SELECT provider, user FROM ai_tool_seats"):
        if price.get(r["provider"]):
            add("person", identity(r["user"]), "fixed", "USD", price[r["provider"]])
    for r in conn.execute("SELECT user, SUM(nanos) AS n FROM ai_user_spend WHERE day >= ? AND day <= ? GROUP BY lower(user)", (first.isoformat(), today.isoformat())):
        add("person", identity(r["user"]), "usage", "USD", r["n"])
    by_source = {f["source"]: f for f in found}
    for w in register.listing(conn):
        for s in w["sources"]:
            f = by_source.get(s)
            if f:
                add("workload", w["id"], "usage", f["currency"], f["nanos"])
        out["workload"].setdefault(w["id"], {"fixed": {}, "usage": {}})
    people = register.people_map(conn)
    teams = {v["team"].lower(): v["team"] for v in people.values()}
    for person, facts in out["person"].items():
        team = (people.get(person) or {}).get("team")
        if team:
            for part in ("fixed", "usage"):
                for c, n in facts[part].items():
                    add("team", team, part, c, n)
    for w in register.listing(conn):
        owner = (w["owner"] or "").strip().lower()
        team = people[owner]["team"] if owner in people else teams.get(owner)
        if team:
            for c, n in out["workload"][w["id"]]["usage"].items():
                add("team", team, "usage", c, n)
    return out


def measure(budget: dict, spent: dict, today: date) -> dict:
    first, last, days = month(today)
    cell = spent.get(budget["kind"], {}).get(budget["target"]) or {"fixed": {}, "usage": {}}
    c = budget["currency"]
    fixed, usage = cell["fixed"].get(c, 0), cell["usage"].get(c, 0)
    elapsed = (today - first).days + 1
    expected = fixed + round(Decimal(usage) * days / elapsed)
    others = sorted({k for part in ("fixed", "usage") for k in cell[part] if k != c and cell[part][k]})
    limit = budget["limit_nanos"]
    reaches = None
    if usage > 0 and expected > limit and fixed + usage < limit:  # the day the pace of the month reaches the limit
        day = -(-(limit - fixed) * elapsed // usage)  # the first day whose spend at this pace is the limit or more
        reaches = (first + timedelta(days=day - 1)).isoformat()
    return {"period_start": first.isoformat(), "period_end": last.isoformat(), "limit": limit, "currency": c, "actual": fixed + usage, "fixed": fixed, "usage": usage,
            "expected": expected, "elapsed": elapsed, "days": days, "reaches": reaches, "reached": fixed + usage >= limit,
            "other": {k: cell["fixed"].get(k, 0) + cell["usage"].get(k, 0) for k in others}}


def keep(conn, bid: str, measured: dict, now: str) -> None:
    conn.execute("INSERT INTO ai_budget_state (budget_id, measured, measured_at) VALUES (?, ?, ?) ON CONFLICT(budget_id) DO UPDATE SET measured = excluded.measured, measured_at = excluded.measured_at",
                 (bid, json.dumps(measured, sort_keys=True), now))


def kept(conn) -> dict:
    return {r["budget_id"]: {"measured": json.loads(r["measured"]), "at": r["measured_at"]} for r in conn.execute("SELECT budget_id, measured, measured_at FROM ai_budget_state")}


def due(conn, budget: dict, measured: dict) -> list[dict]:
    told = {(r[0], r[1]) for r in conn.execute("SELECT percent, on_what FROM ai_budget_alerts WHERE budget_id = ? AND period_start = ?", (budget["id"], measured["period_start"]))}
    return [{**a, "value": measured["actual" if a["on"] == "actual" else "expected"]} for a in budget["alerts"]
            if measured["actual" if a["on"] == "actual" else "expected"] * 100 >= a["percent"] * measured["limit"] and (a["percent"], a["on"]) not in told]


def told(conn, bid: str, period_start: str, alert: dict, now: str, sent: int) -> None:
    conn.execute("INSERT INTO ai_budget_alerts (budget_id, period_start, percent, on_what, value, sent_to, told_at) VALUES (?, ?, ?, ?, ?, ?, ?) ON CONFLICT DO NOTHING",
                 (bid, period_start, alert["percent"], alert["on"], alert["value"], sent, now))


def history(conn) -> dict:
    out: dict = {}
    for r in conn.execute("SELECT budget_id, period_start, percent, on_what, told_at FROM ai_budget_alerts ORDER BY told_at DESC"):
        out.setdefault(r["budget_id"], []).append({"period_start": r["period_start"], "percent": r["percent"], "on": r["on_what"], "told_at": r["told_at"]})
    return {k: v[:10] for k, v in out.items()}


def message(budget: dict, measured: dict, alert: dict, label: str, site: str, money) -> tuple[str, str]:
    what = "Spend so far" if alert["on"] == "actual" else "Where the month is heading"
    subject = f"CostLens AI budget {budget['name']}: {what.lower()} reached {alert['percent']}% of the limit"[:100]
    lines = [f"AI budget: {budget['name']} ({measured['period_start']} to {measured['period_end']}, UTC)", f"For: {KINDS[budget['kind']].lower()} {label}",
             f"Monthly limit: {money(measured['limit'])}", f"Spent so far: {money(measured['actual'])}" + (f", of which seats {money(measured['fixed'])}" if measured["fixed"] else ""),
             f"Heading for: {money(measured['expected'])} (CostLens's estimate at the pace of the month so far)"]
    if measured.get("reaches"):
        lines.append(f"At this pace it reaches the limit on {measured['reaches']}")
    lines += ["", f"{what} has reached {alert['percent']}% of the limit.", "Nothing is stopped: this is a notice only. You get it once for this level this month.", "", site]
    return subject, "\n".join(lines)


def check_all(conn, found: list[dict], today: date, now: str, send=None, site: str = "", labels: dict | None = None) -> dict:
    """The hourly check: measure every AI budget, keep what was found, and tell each reached level once."""
    from .. import clouds
    from ..query.money_text import money as written
    done = {"budgets": 0, "alerts": 0, "sent": 0}
    spent = spend(conn, found, today)
    for budget in stored(conn):
        measured = measure(budget, spent, today)
        keep(conn, budget["id"], measured, now)
        done["budgets"] += 1
        for alert in due(conn, budget, measured):
            sent = 0
            if send is not None and budget["emails"]:
                with clouds.bill(budget["currency"]):
                    subject, text = message(budget, measured, alert, (labels or {}).get((budget["kind"], budget["target"]), budget["target"]), site, written)
                sent = sum(1 for email in budget["emails"] if send(email, subject, text))
            told(conn, budget["id"], measured["period_start"], alert, now, sent)
            done["alerts"] += 1
            done["sent"] += sent
    conn.commit()
    return done
