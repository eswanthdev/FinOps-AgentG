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


def _trace(result: dict) -> list[dict]:
    return [{k: step.get(k) for k in ("tool", "input", "status") if k in step} for step in result.get("trace", [])][:40]


def save_investigation(conn, user_id: str, recommendation_id: str, result: dict, run_id: int | None) -> dict:
    service = ((result.get("recommendation") or {}).get("service") or "")[:40]
    trace = _trace(result)
    cur = conn.execute(
        "INSERT INTO rec_investigations(recommendation_id, service, user_id, created_at, status, verdict, confidence, answer, trace_json, model, run_id) "
        "VALUES (?,?,?,?,?,?,?,?,?,?,?)",
        (recommendation_id, service, user_id, utc_now(), "ok" if result.get("status") == "ok" else result.get("reason") or result.get("status") or "failed",
         result.get("verdict"), result.get("confidence"), (result.get("message") or "")[:20000], json.dumps(trace), result.get("model"), run_id))
    made = cur.lastrowid
    if isinstance(result.get("facts"), dict):
        conn.execute("INSERT INTO rec_facts(investigation_id, facts_json) VALUES (?,?)", (made, json.dumps(result["facts"], default=str)[:40000]))
    return investigation(conn, made)


def investigation(conn, investigation_id: int) -> dict | None:
    row = conn.execute("SELECT * FROM rec_investigations WHERE id = ?", (investigation_id,)).fetchone()
    return _investigation(conn, row) if row else None


def latest(conn, recommendation_id: str) -> dict | None:
    row = conn.execute("SELECT * FROM rec_investigations WHERE recommendation_id = ? ORDER BY id DESC LIMIT 1", (recommendation_id,)).fetchone()
    return _investigation(conn, row) if row else None


def save_question(conn, user_id: str, recommendation_id: str, question: str, result: dict, run_id: int | None) -> dict:
    ok = result.get("status") == "ok"
    cur = conn.execute("INSERT INTO rec_questions(recommendation_id, user_id, created_at, status, question, answer, trace_json, run_id) VALUES (?,?,?,?,?,?,?,?)",
                       (recommendation_id, user_id, utc_now(), "ok" if ok else result.get("reason") or result.get("status") or "failed", question[:1000], (result.get("message") or "")[:8000],
                        json.dumps(_trace(result)), run_id))
    return _question(conn.execute("SELECT * FROM rec_questions WHERE id = ?", (cur.lastrowid,)).fetchone())


def _question(row) -> dict:
    return {**{k: row[k] for k in ("id", "recommendation_id", "user_id", "created_at", "status", "question", "answer")}, "trace": json.loads(row["trace_json"] or "[]")}


def questions(conn, recommendation_id: str, limit: int = 30) -> list[dict]:
    """Questions about one recommendation, oldest first."""
    rows = conn.execute("SELECT * FROM rec_questions WHERE recommendation_id = ? ORDER BY id DESC LIMIT ?", (recommendation_id, limit)).fetchall()
    return [_question(r) for r in reversed(rows)]


def _investigation(conn, row) -> dict:
    out = {k: row[k] for k in ("id", "recommendation_id", "service", "user_id", "created_at", "status", "verdict", "confidence", "answer", "model", "run_id")}
    out["trace"] = json.loads(row["trace_json"] or "[]")
    facts = conn.execute("SELECT facts_json FROM rec_facts WHERE investigation_id = ?", (row["id"],)).fetchone()
    try:
        out["facts"] = json.loads(facts["facts_json"]) if facts else None
    except ValueError:  # cut because it was too long
        out["facts"] = None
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
    newest = conn.execute("SELECT * FROM rec_investigations WHERE id IN (SELECT max(id) FROM rec_investigations WHERE service = ? "
                          "GROUP BY recommendation_id)", (service,)).fetchall()
    out = {row["recommendation_id"]: {"investigation": _investigation(conn, row), "outcome": None} for row in newest}
    for row in conn.execute("SELECT * FROM rec_outcomes WHERE service = ?", (service,)):
        out.setdefault(row["recommendation_id"], {"investigation": None, "outcome": None})["outcome"] = {**dict(row), "label": OUTCOMES[row["outcome"]]}
    for rec_id in {r["recommendation_id"] for r in conn.execute("SELECT DISTINCT recommendation_id FROM rec_questions")} & set(out):
        out[rec_id]["questions"] = questions(conn, rec_id)
    return {"service": service, "reviews": out, "outcomes": OUTCOMES}
