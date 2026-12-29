"""Emails CostLens owes someone, kept until they are sent.

An email is first written down (``queue``), then sent (``deliver``). Writing it down is part of the saved state, so a host that
stops between the decision and the email does not lose the email: the hourly job sends what is still due. Before sending, one
host claims the email in a transaction; another host that tries at the same moment gets a conflict and leaves it alone, so the same
email is not sent twice by two hosts. A failure waits and is tried again (5 minutes, 15 minutes, 1 hour, then every 3 hours), up to
eight times, and the reason is kept.

The body holds the owner's one-time link, so it is blanked once the email is sent or given up, and this table is not copied to the
second store (records.py): an email lost with the state is asked again by the reminder job.
"""
from __future__ import annotations

import hashlib
import logging
from datetime import datetime, timedelta, timezone

from .store import transaction

log = logging.getLogger("costlens.outbox")
MAX_ATTEMPTS, CLAIM_SECONDS = 8, 120
WAITS = (300, 900, 3600)  # then every 3 hours


def _now(now=None) -> datetime:
    return now or datetime.now(timezone.utc)


def _iso(moment: datetime) -> str:
    return moment.isoformat(timespec="seconds")


def queue(conn, to: str, subject: str, text: str, kind: str, ref: str, key: str, now=None) -> str:
    """Write an email down. The same key (one owner, one link) is written once, however often this is called. Returns its id."""
    found = "m" + hashlib.sha256(f"{kind}\n{ref}\n{to}\n{key}".encode()).hexdigest()[:31]
    at = _iso(_now(now))
    conn.execute("INSERT OR IGNORE INTO mail_outbox (id, kind, ref, to_addr, subject, body, created_at, next_at) VALUES (?,?,?,?,?,?,?,?)",
                 (found, kind, ref, to, subject, text, at, at))
    return found


def _claim(conn, ids, now: datetime) -> list[dict]:
    """Take the due emails for this host. A host that saved first wins; the other gets a conflict and sends nothing."""
    at = _iso(now)
    with transaction(conn):
        where = "sent_at IS NULL AND attempts < ? AND next_at <= ? AND (claimed_until IS NULL OR claimed_until < ?)"
        args = [MAX_ATTEMPTS, at, at]
        if ids is not None:
            where += f" AND id IN ({','.join('?' * len(ids))})"
            args += list(ids)
        rows = [dict(zip([d[0] for d in c.description], r)) for c in [conn.execute(f"SELECT * FROM mail_outbox WHERE {where} ORDER BY created_at LIMIT 25", args)] for r in c]
        for row in rows:
            conn.execute("UPDATE mail_outbox SET claimed_until = ? WHERE id = ?", (_iso(now + timedelta(seconds=CLAIM_SECONDS)), row["id"]))
    return rows


def deliver(conn, send, ids=None, now=None) -> dict:
    """Send what is due (only ``ids`` when given). send(to, subject, text) returns None when sent, else a reason."""
    from .workflow.storage import Conflict
    moment = _now(now)
    try:
        rows = _claim(conn, ids, moment) if ids is None or ids else []
    except Conflict:  # another host is sending these now
        return {"sent": 0, "failed": 0, "problems": {}, "given_up": 0}
    sent, problems, given_up = 0, {}, 0
    for row in rows:
        problem = send(row["to_addr"], row["subject"], row["body"])
        tries = row["attempts"] + 1
        if problem is None:
            conn.execute("UPDATE mail_outbox SET sent_at = ?, attempts = ?, claimed_until = NULL, last_error = NULL, body = '' WHERE id = ?", (_iso(_now()), tries, row["id"]))
            sent += 1
        else:
            wait = WAITS[tries - 1] if tries <= len(WAITS) else 10800
            conn.execute("UPDATE mail_outbox SET attempts = ?, claimed_until = NULL, last_error = ?, next_at = ?, body = CASE WHEN ? >= ? THEN '' ELSE body END WHERE id = ?",
                         (tries, str(problem)[:300], _iso(moment + timedelta(seconds=wait)), tries, MAX_ATTEMPTS, row["id"]))
            problems[row["id"]] = str(problem)
            given_up += tries >= MAX_ATTEMPTS
    return {"sent": sent, "failed": len(problems), "problems": problems, "given_up": given_up}


def waiting(conn) -> dict:
    row = conn.execute("SELECT COUNT(*) FILTER (WHERE sent_at IS NULL AND attempts < ?), COUNT(*) FILTER (WHERE sent_at IS NULL AND attempts >= ?) FROM mail_outbox",
                       (MAX_ATTEMPTS, MAX_ATTEMPTS)).fetchone()
    return {"waiting": row[0], "given_up": row[1]}


def purge(conn, days: int = 90, now=None) -> int:
    before = _iso(_now(now) - timedelta(days=days))
    return conn.execute("DELETE FROM mail_outbox WHERE sent_at IS NOT NULL AND sent_at < ?", (before,)).rowcount
