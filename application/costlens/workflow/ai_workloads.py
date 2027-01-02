"""The AI workload register (owner's decision, 2 January 2027; the AI spend plan's "What"): each agent, feature or tool that spends on
AI, with a name, an owner, what it is for and whether it serves customers or staff.

A workload is made of sources: a workspace or project at a provider bought directly, or a caller, agent or resource on a cloud's AI
bill. CostLens only proposes what it finds, with a name read from the source; a proposal counts for nothing until an administrator
confirms it. A source belongs to one workload at most, so no spend is counted in two workloads."""
from __future__ import annotations

from datetime import date
from decimal import Decimal, InvalidOperation
import json
import re
import uuid

SERVES = {"customers": "Customers", "staff": "Staff", "": "Not said"}
MAX_SOURCES = 200


class WorkloadError(ValueError):
    pass


def _text(value, label, limit, needed=False) -> str:
    if value is None:
        value = ""
    if not isinstance(value, str) or len(value.strip()) > limit or (needed and not value.strip()) or re.search(r"[\x00-\x1f]", value):
        raise WorkloadError(f"Enter {label} of at most {limit} characters.")
    return value.strip()


CURRENCIES = ("USD", "INR", "EUR", "GBP")
MAX_TICKET_DAYS = 400


def _extras(data: dict) -> dict:
    """What an administrator states about a workload beyond its AI sources: the cloud applications around it, what its people and
    other costs come to in a month, and how many support tickets it handled (a number for the last 30 days, or a count for each day)."""
    apps = data.get("apps") or []
    if not isinstance(apps, list) or len(apps) > 50 or any(not isinstance(a, str) or not 0 < len(a) <= 200 or "|" not in a or re.search(r"[\x00-\x1f]", a) for a in apps):
        raise WorkloadError("Choose the cloud applications from the list.")
    try:
        amount = Decimal(str(data.get("people_amount") or "0").replace(",", "").strip() or "0")
    except InvalidOperation as exc:
        raise WorkloadError("Enter the monthly cost of people as a number.") from exc
    if not amount.is_finite() or not 0 <= amount <= 10**9 or amount != amount.quantize(Decimal("0.01")):
        raise WorkloadError("Enter the monthly cost of people as an amount with at most two decimals.")
    currency = data.get("people_currency") or "USD"
    if currency not in CURRENCIES:
        raise WorkloadError("Choose the currency of the cost of people.")
    tickets = data.get("tickets")
    if tickets in ("", None):
        tickets = None
    elif isinstance(tickets, bool) or not isinstance(tickets, int) or not 0 < tickets <= 10**9:
        raise WorkloadError("Enter the number of tickets as a whole number above zero.")
    days = None
    text = data.get("tickets_csv")
    if text not in (None, ""):
        if not isinstance(text, str) or len(text) > 20_000:
            raise WorkloadError("The ticket file is too long: at most 400 days.")
        days = {}
        for n, line in enumerate(text.replace("\r", "").split("\n"), 1):
            cells = [c.strip().strip('"') for c in re.split(r"[,;\t]", line)]
            if not line.strip() or (n == 1 and not re.fullmatch(r"\d{4}-\d{2}-\d{2}", cells[0])):
                continue  # an empty line, or the heading
            try:
                day, count = date.fromisoformat(cells[0]).isoformat(), int(cells[1])
            except (ValueError, IndexError) as exc:
                raise WorkloadError(f"Line {n} of the ticket file is not a day (2026-12-31) and a number.") from exc
            if count < 0 or count > 10**9 or day in days:
                raise WorkloadError(f"Line {n} of the ticket file has a number below zero or a day that is there twice.")
            days[day] = count
        if not days or len(days) > MAX_TICKET_DAYS:
            raise WorkloadError("The ticket file needs a line for each day: the day, a comma and the number of tickets. At most 400 days.")
    return {"apps": sorted(set(apps)), "people_nanos": int(amount * 10**9), "people_currency": currency, "tickets": tickets, "days": days}


def listing(conn) -> list[dict]:
    sources: dict = {}
    for r in conn.execute("SELECT source, workload_id FROM ai_workload_sources ORDER BY source"):
        sources.setdefault(r["workload_id"], []).append(r["source"])
    extras = {r["workload_id"]: dict(r) for r in conn.execute("SELECT workload_id, apps, people_nanos, people_currency, tickets, tickets_at FROM ai_workload_extras")}
    days: dict = {}
    for r in conn.execute("SELECT workload_id, day, tickets FROM ai_workload_tickets"):
        days.setdefault(r["workload_id"], {})[r["day"]] = r["tickets"]
    out = []
    for r in conn.execute("SELECT id, name, owner, purpose, serves, confirmed_by, updated_at FROM ai_workloads ORDER BY lower(name), id"):
        e = extras.get(r["id"]) or {}
        out.append({**dict(r), "sources": sources.get(r["id"], []), "apps": json.loads(e.get("apps") or "[]"), "people_nanos": e.get("people_nanos") or 0,
                    "people_currency": e.get("people_currency") or "USD", "tickets": e.get("tickets"), "tickets_at": e.get("tickets_at"), "ticket_days": days.get(r["id"], {})})
    return out


def save(conn, data: dict, user: str, now: str) -> dict:
    """Make a workload, or change the one named by `id`. Its sources are replaced by the ones given."""
    if not isinstance(data, dict):
        raise WorkloadError("Send the workload as an object.")
    name = _text(data.get("name"), "a name", 80, needed=True)
    owner, purpose = _text(data.get("owner"), "an owner", 120), _text(data.get("purpose"), "a purpose", 300)
    serves = data.get("serves") or ""
    if serves not in SERVES:
        raise WorkloadError("Say whether it serves customers or staff.")
    sources = data.get("sources")
    if not isinstance(sources, list) or not sources or len(sources) > MAX_SOURCES or any(not isinstance(s, str) or not 0 < len(s) <= 300 or "|" not in s or re.search(r"[\x00-\x1f]", s) for s in sources):
        raise WorkloadError("Choose at least one source for the workload.")
    sources = sorted(set(sources))
    known = {w["id"]: w for w in listing(conn)}
    wid = data.get("id")
    if wid is not None and wid not in known:
        raise WorkloadError("This workload is no longer there. Refresh to see the list.")
    if any(w["name"].lower() == name.lower() and w["id"] != wid for w in known.values()):
        raise WorkloadError("Another workload has this name.")
    taken = {s: w["name"] for w in known.values() if w["id"] != wid for s in w["sources"]}
    clash = next((s for s in sources if s in taken), None)
    if clash:
        raise WorkloadError(f"A source is already in the workload {taken[clash]}. A source belongs to one workload.")
    extras = _extras(data)
    used = {a: w["name"] for w in known.values() if w["id"] != wid for a in w["apps"]}
    clash = next((a for a in extras["apps"] if a in used), None)
    if clash:
        raise WorkloadError(f"A cloud application is already around the workload {used[clash]}. Its cost is counted once.")
    wid = wid or uuid.uuid4().hex[:12]
    with conn:
        conn.execute("INSERT INTO ai_workloads (id, name, owner, purpose, serves, confirmed_by, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?) "
                     "ON CONFLICT(id) DO UPDATE SET name = excluded.name, owner = excluded.owner, purpose = excluded.purpose, serves = excluded.serves, "
                     "confirmed_by = excluded.confirmed_by, updated_at = excluded.updated_at", (wid, name, owner, purpose, serves, user or "", now))
        conn.execute("DELETE FROM ai_workload_sources WHERE workload_id = ?", (wid,))
        conn.executemany("INSERT INTO ai_workload_sources (source, workload_id) VALUES (?, ?)", [(s, wid) for s in sources])
        was = known.get(wid) or {}
        conn.execute("INSERT INTO ai_workload_extras (workload_id, apps, people_nanos, people_currency, tickets, tickets_at) VALUES (?, ?, ?, ?, ?, ?) "
                     "ON CONFLICT(workload_id) DO UPDATE SET apps = excluded.apps, people_nanos = excluded.people_nanos, people_currency = excluded.people_currency, "
                     "tickets = excluded.tickets, tickets_at = excluded.tickets_at",
                     (wid, json.dumps(extras["apps"]), extras["people_nanos"], extras["people_currency"], extras["tickets"],
                      None if extras["tickets"] is None else was.get("tickets_at") if was.get("tickets") == extras["tickets"] and was.get("tickets_at") else now[:10]))
        if extras["days"] is not None:  # a new file replaces the days it was given for
            conn.execute("DELETE FROM ai_workload_tickets WHERE workload_id = ?", (wid,))
            conn.executemany("INSERT INTO ai_workload_tickets (workload_id, day, tickets) VALUES (?, ?, ?)", [(wid, d, n) for d, n in extras["days"].items()])
        elif data.get("tickets_clear"):
            conn.execute("DELETE FROM ai_workload_tickets WHERE workload_id = ?", (wid,))
    return {"id": wid, "name": name, "sources": sources}


def remove(conn, wid) -> bool:
    if not isinstance(wid, str):
        raise WorkloadError("Name the workload to remove.")
    with conn:
        conn.execute("DELETE FROM ai_workload_sources WHERE workload_id = ?", (wid,))
        conn.execute("DELETE FROM ai_workload_extras WHERE workload_id = ?", (wid,))
        conn.execute("DELETE FROM ai_workload_tickets WHERE workload_id = ?", (wid,))
        return conn.execute("DELETE FROM ai_workloads WHERE id = ?", (wid,)).rowcount > 0


# ------------------------------------------------------------------ who is in which team
def people_map(conn) -> dict:
    return {r["person"]: {"team": r["team"], "cost_centre": r["cost_centre"]} for r in conn.execute("SELECT person, team, cost_centre FROM ai_people_map")}


def save_people(conn, text) -> int:
    """The whole map from one file: a line for each person with the email, the team and, if there is one, the cost centre. It replaces the map."""
    if not isinstance(text, str) or len(text) > 400_000:
        raise WorkloadError("Paste the list of people: at most 5,000 lines.")
    rows = {}
    for n, line in enumerate(text.replace("\r", "").split("\n"), 1):
        cells = [c.strip().strip('"') for c in re.split(r"[,;\t]", line)]
        if not line.strip() or (n == 1 and cells[0].lower() in ("email", "e-mail", "mail", "person", "user")):
            continue  # an empty line, or the heading
        person = cells[0].lower()
        team, centre = (cells[1] if len(cells) > 1 else ""), (cells[2] if len(cells) > 2 else "")
        if not re.fullmatch(r"[^@\s]{1,64}@[^@\s]{1,190}", person) or not 0 < len(team) <= 80 or len(centre) > 80 or re.search(r"[\x00-\x1f]", team + centre):
            raise WorkloadError(f"Line {n} needs an email, a team and, if there is one, a cost centre.")
        rows[person] = (team, centre)
    if len(rows) > 5000:
        raise WorkloadError("At most 5,000 people.")
    with conn:
        conn.execute("DELETE FROM ai_people_map")
        conn.executemany("INSERT INTO ai_people_map (person, team, cost_centre) VALUES (?, ?, ?)", [(p, t, c) for p, (t, c) in rows.items()])
    return len(rows)
