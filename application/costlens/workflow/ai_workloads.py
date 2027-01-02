"""The AI workload register (owner's decision, 2 January 2027; the AI spend plan's "What"): each agent, feature or tool that spends on
AI, with a name, an owner, what it is for and whether it serves customers or staff.

A workload is made of sources: a workspace or project at a provider bought directly, or a caller, agent or resource on a cloud's AI
bill. CostLens only proposes what it finds, with a name read from the source; a proposal counts for nothing until an administrator
confirms it. A source belongs to one workload at most, so no spend is counted in two workloads."""
from __future__ import annotations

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


def listing(conn) -> list[dict]:
    sources: dict = {}
    for r in conn.execute("SELECT source, workload_id FROM ai_workload_sources ORDER BY source"):
        sources.setdefault(r["workload_id"], []).append(r["source"])
    return [{**dict(r), "sources": sources.get(r["id"], [])} for r in conn.execute(
        "SELECT id, name, owner, purpose, serves, confirmed_by, updated_at FROM ai_workloads ORDER BY lower(name), id")]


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
    wid = wid or uuid.uuid4().hex[:12]
    with conn:
        conn.execute("INSERT INTO ai_workloads (id, name, owner, purpose, serves, confirmed_by, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?) "
                     "ON CONFLICT(id) DO UPDATE SET name = excluded.name, owner = excluded.owner, purpose = excluded.purpose, serves = excluded.serves, "
                     "confirmed_by = excluded.confirmed_by, updated_at = excluded.updated_at", (wid, name, owner, purpose, serves, user or "", now))
        conn.execute("DELETE FROM ai_workload_sources WHERE workload_id = ?", (wid,))
        conn.executemany("INSERT INTO ai_workload_sources (source, workload_id) VALUES (?, ?)", [(s, wid) for s in sources])
    return {"id": wid, "name": name, "sources": sources}


def remove(conn, wid) -> bool:
    if not isinstance(wid, str):
        raise WorkloadError("Name the workload to remove.")
    with conn:
        conn.execute("DELETE FROM ai_workload_sources WHERE workload_id = ?", (wid,))
        return conn.execute("DELETE FROM ai_workloads WHERE id = ?", (wid,)).rowcount > 0
