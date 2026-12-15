"""Recommendation reviews: agent investigations and the outcome a person records for each Optimize recommendation.

Stored in the application database. Outcomes are review state only; nothing here changes AWS.
"""
from __future__ import annotations

import json
import re

from .store import utc_now

OUTCOMES = {"confirmed_waste": "Confirmed waste", "keep_justified": "Keep (justified)", "needs_owner": "Needs owner"}
REC_ID = re.compile(r"[\w:/.@+=,#%\-]{1,200}")
SERVICE = re.compile(r"[a-z0-9_]{1,40}")
MAX_NOTE = 1000


def valid_id(recommendation_id) -> str:
    if not isinstance(recommendation_id, str) or not REC_ID.fullmatch(recommendation_id):
        raise ValueError("Invalid recommendation ID.")
    return recommendation_id


def save_investigation(conn, user_id: str, recommendation_id: str, result: dict, run_id: int | None) -> dict:
    service = ((result.get("recommendation") or {}).get("service") or "")[:40]
    trace = [{k: step.get(k) for k in ("tool", "input", "status") if k in step} for step in result.get("trace", [])][:40]
    cur = conn.execute(
        "INSERT INTO rec_investigations(recommendation_id, service, user_id, created_at, status, verdict, confidence, answer, trace_json, model, run_id) "
        "VALUES (?,?,?,?,?,?,?,?,?,?,?)",
        (recommendation_id, service, user_id, utc_now(), "ok" if result.get("status") == "ok" else result.get("reason") or result.get("status") or "failed",
         result.get("verdict"), result.get("confidence"), (result.get("message") or "")[:20000], json.dumps(trace), result.get("model"), run_id))
    return investigation(conn, cur.lastrowid)


def investigation(conn, investigation_id: int) -> dict | None:
    row = conn.execute("SELECT * FROM rec_investigations WHERE id = ?", (investigation_id,)).fetchone()
    return _investigation(row) if row else None


def _investigation(row) -> dict:
    out = {k: row[k] for k in ("id", "recommendation_id", "service", "user_id", "created_at", "status", "verdict", "confidence", "answer", "model", "run_id")}
    out["trace"] = json.loads(row["trace_json"] or "[]")
    return out


def set_outcome(conn, user_id: str, recommendation_id: str, outcome: str | None, note: str = "", service: str = "",
                investigation_id: int | None = None) -> dict | None:
    """Record, replace or (outcome None) clear the reviewer's outcome for one recommendation."""
    valid_id(recommendation_id)
    if outcome is None:
        conn.execute("DELETE FROM rec_outcomes WHERE recommendation_id = ?", (recommendation_id,))
        return None
    if outcome not in OUTCOMES:
        raise ValueError("Outcome must be one of: " + ", ".join(OUTCOMES) + ".")
    if not isinstance(note, str) or len(note) > MAX_NOTE:
        raise ValueError(f"Note must be text of at most {MAX_NOTE} characters.")
    if service and not SERVICE.fullmatch(service):
        raise ValueError("Invalid service.")
    if investigation_id is not None and not (isinstance(investigation_id, int) and investigation(conn, investigation_id)):
        raise ValueError("Unknown investigation.")
    conn.execute("INSERT INTO rec_outcomes(recommendation_id, service, outcome, note, user_id, updated_at, investigation_id) VALUES (?,?,?,?,?,?,?) "
                 "ON CONFLICT(recommendation_id) DO UPDATE SET service = excluded.service, outcome = excluded.outcome, note = excluded.note, "
                 "user_id = excluded.user_id, updated_at = excluded.updated_at, investigation_id = excluded.investigation_id",
                 (recommendation_id, service, outcome, note.strip(), user_id, utc_now(), investigation_id))
    return outcome_of(conn, recommendation_id)


def outcome_of(conn, recommendation_id: str) -> dict | None:
    row = conn.execute("SELECT * FROM rec_outcomes WHERE recommendation_id = ?", (recommendation_id,)).fetchone()
    return {**dict(row), "label": OUTCOMES[row["outcome"]]} if row else None


def reviews(conn, service: str) -> dict:
    """Latest investigation and the outcome per recommendation of one service."""
    if not SERVICE.fullmatch(service or ""):
        raise ValueError("Invalid service.")
    latest = conn.execute("SELECT * FROM rec_investigations WHERE id IN (SELECT max(id) FROM rec_investigations WHERE service = ? "
                          "GROUP BY recommendation_id)", (service,)).fetchall()
    out = {row["recommendation_id"]: {"investigation": _investigation(row), "outcome": None} for row in latest}
    for row in conn.execute("SELECT * FROM rec_outcomes WHERE service = ?", (service,)):
        out.setdefault(row["recommendation_id"], {"investigation": None, "outcome": None})["outcome"] = {**dict(row), "label": OUTCOMES[row["outcome"]]}
    return {"service": service, "reviews": out, "outcomes": OUTCOMES}
