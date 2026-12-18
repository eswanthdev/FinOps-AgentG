"""Saved dashboards: the whole view, its owner, and a period that moves with the calendar.

Only validated queries are stored. The tiles are rebuilt from the query each time, so a saved view always shows current
billing data. A private dashboard is visible to its owner only; a shared one to everybody who can sign in.
"""
from __future__ import annotations

import json
from datetime import date, timedelta

from .agent import dashboard_plan
from .agent.interpreter import _add_months, _month_start
from .query import kpis
from .query.model import CostQuery, is_dimension
from .store import utc_now

MAX_PER_USER = 200


def resolve(period: str, today: date) -> tuple[date, date] | None:
    """(first day, day after the last) of a moving period today, or None for fixed dates."""
    kind, _, n = period.partition(":")
    first = _month_start(today)
    if kind == "mtd":
        return (first, today) if today > first else (_add_months(first, -1), first)  # day one has no billed days yet
    if kind == "months":
        return _add_months(first, -int(n)), first
    if kind == "days":
        return today - timedelta(days=int(n)), today
    return None


def detect(start: date, end: date, today: date) -> str:
    """The moving period these dates stand for today. Whole months win over a count of days."""
    first = _month_start(today)
    if start == first and end == today:
        return "mtd"
    if end == first and start.day == 1 and start < first:
        return f"months:{(first.year - start.year) * 12 + first.month - start.month}"
    return f"days:{(end - start).days}" if end == today else "fixed"


def label(period: str) -> str:
    kind, _, n = period.partition(":")
    if kind == "mtd":
        return "This month so far"
    if kind == "months":
        return "Last month" if n == "1" else f"Last {n} months"
    return f"Last {n} days" if kind == "days" else "Fixed dates"


def _title(value) -> str:
    if not isinstance(value, str) or not 0 < len(value.strip()) <= 120:
        raise ValueError("Give the dashboard a name of 1 to 120 characters.")
    return value.strip()


def _row(conn, user: str, identity: int):
    from . import clouds
    row = conn.execute("SELECT * FROM dashboards WHERE id=?", (identity,)).fetchone()
    if row is not None and clouds.owner(conn, "dashboard", identity) != clouds.current():  # each cloud keeps its own dashboards
        row = None
    if row is None or not (row["shared"] or row["owner"] == user):
        raise ValueError("This dashboard was removed, or its owner has not shared it.")
    return row


def _own(conn, user: str, identity: int, admin: bool):
    row = _row(conn, user, identity)
    if row["owner"] != user and not admin:
        raise PermissionError("Only the owner or an administrator can change this dashboard.")
    return row


def _view(row, user: str, today: date) -> dict:
    spec = json.loads(row["spec_json"])
    period = spec["period"] if spec["follow"] else "fixed"
    start, end = resolve(period, today) or (date.fromisoformat(spec["query"]["start"]), date.fromisoformat(spec["query"]["end"]))
    return {"id": row["id"], "title": row["title"], "shared": bool(row["shared"]), "mine": row["owner"] == user, "updated_at": row["updated_at"],
            "follow": spec["follow"], "can_follow": spec["period"] != "fixed", "period": label(period), "start": start.isoformat(), "end": end.isoformat()}


def listing(conn, user: str, today: date) -> list[dict]:
    from .clouds import keep
    return [_view(r, user, today) for r in keep(conn, "dashboard", conn.execute("SELECT * FROM dashboards WHERE shared=1 OR owner=? ORDER BY title COLLATE NOCASE, id", (user,)).fetchall())]


def save(conn, user: str, data: dict, today: date) -> dict:
    title = _title(data.get("title"))
    if conn.execute("SELECT count(*) FROM dashboards WHERE owner=?", (user,)).fetchone()[0] >= MAX_PER_USER:
        raise ValueError(f"You have {MAX_PER_USER} saved dashboards. Remove one first.")
    second = data.get("second") if isinstance(data.get("second"), str) and is_dimension(data.get("second")) else None
    plan = dashboard_plan.from_query(data.get("query") or {}, title, data.get("asked"), str(data.get("subject") or ""), second, today, data.get("more"), data.get("looks"))
    query = CostQuery.from_dict(plan["query"])
    period = detect(query.start, query.end, today)
    spec = {"query": plan["query"], "asked": plan["asked"], "subject": plan["subject"], "second": second, "more": plan["more"], "looks": plan["looks"], "period": period, "follow": period != "fixed"}
    now = utc_now()
    cur = conn.execute("INSERT INTO dashboards(owner, title, spec_json, shared, created_at, updated_at) VALUES (?,?,?,?,?,?)",
                       (user, title, json.dumps(spec), 0, now, now))
    from . import clouds
    clouds.mark(conn, "dashboard", cur.lastrowid)
    return _view(_row(conn, user, cur.lastrowid), user, today)


def open_(conn, user: str, identity: int, today: date) -> dict:
    """The dashboard to draw now, with the saved period moved to today's dates."""
    row = _row(conn, user, identity)
    spec, view = json.loads(row["spec_json"]), _view(row, user, today)
    query = {**spec["query"], "start": view["start"], "end": view["end"]}
    plan = dashboard_plan.from_query(query, row["title"], spec["asked"], spec["subject"], spec["second"], today, spec.get("more"), spec.get("looks"))
    return {**plan, "target": kpis.month_target(conn, plan), "saved": view}


def change(conn, user: str, identity: int, data: dict, today: date, admin: bool = False) -> dict:
    """Rename, share, or switch between moving and fixed dates."""
    row = _own(conn, user, identity, admin)
    if not data or set(data) - {"title", "shared", "follow"} or any(type(data[k]) is not bool for k in ("shared", "follow") if k in data):
        raise ValueError("Change the name, sharing or dates of a dashboard.")
    spec, view = json.loads(row["spec_json"]), _view(row, user, today)
    if "follow" in data and data["follow"] != spec["follow"]:
        if data["follow"] and spec["period"] == "fixed":
            raise ValueError("These dates do not follow a month or a number of days, so they stay fixed.")
        spec["query"].update(start=view["start"], end=view["end"])  # fixed means the dates shown now
        spec["follow"] = data["follow"]
    conn.execute("UPDATE dashboards SET title=?, spec_json=?, shared=?, updated_at=? WHERE id=?",
                 (_title(data.get("title", row["title"])), json.dumps(spec), int(data.get("shared", bool(row["shared"]))), utc_now(), identity))
    return _view(conn.execute("SELECT * FROM dashboards WHERE id=?", (identity,)).fetchone(), user, today)


def remove(conn, user: str, identity: int, admin: bool = False) -> None:
    from . import clouds
    _own(conn, user, identity, admin)
    conn.execute("DELETE FROM dashboards WHERE id=?", (identity,))
    clouds.forget(conn, "dashboard", identity)
