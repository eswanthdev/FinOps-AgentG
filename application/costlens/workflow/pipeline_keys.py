"""Keys for a pipeline: the one way into CostLens without a signed-in person, and it opens one route only.

A key lets a build pipeline ask whether the code of a pull request would pass the written policies. It reads no cost, no policy list
and no page. The key is shown once, when it is made. Only its SHA-256 is kept, so it cannot be read back from the database. It can
be revoked, a key may ask a limited number of times an hour, and every use is recorded with the repository and the result.
"""
from __future__ import annotations

import hashlib
import hmac
import re
import secrets
from datetime import datetime, timedelta, timezone

PREFIX, MAX_KEYS, PER_HOUR, KEEP_DAYS = "clk_", 20, 120, 90
SHAPE = re.compile(r"clk_[A-Za-z0-9_-]{40,60}")
NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9 ._/-]{0,59}")


class KeyError_(ValueError):
    """What to tell the person who manages the keys."""


def _hash(key: str) -> str:
    return hashlib.sha256(key.encode()).hexdigest()


def _now(now: datetime | None) -> datetime:
    return now or datetime.now(timezone.utc)


def create(conn, name, user: str, now: datetime | None = None) -> dict:
    """A new key. The returned "key" is the only time it is ever shown."""
    if not isinstance(name, str) or not NAME.fullmatch(name.strip()):
        raise KeyError_("Give the key a name of up to 60 letters, digits, spaces, dots, dashes or slashes, such as the repository it is for.")
    if conn.execute("SELECT count(*) FROM pipeline_keys WHERE revoked_at IS NULL").fetchone()[0] >= MAX_KEYS:
        raise KeyError_(f"There can be {MAX_KEYS} keys in use. Revoke one first.")
    key = PREFIX + secrets.token_urlsafe(36)
    conn.execute("INSERT INTO pipeline_keys(name, key_hash, hint, created_by, created_at) VALUES (?, ?, ?, ?, ?) ON CONFLICT(key_hash) DO NOTHING",
                 (name.strip(), _hash(key), key[-4:], user, _now(now).isoformat(timespec="seconds")))
    return {"key": key, "name": name.strip(), "hint": key[-4:]}


def listing(conn, now: datetime | None = None) -> list[dict]:
    """Every key without its secret: who made it, when it was last used, and how often in the last 30 days."""
    since = (_now(now) - timedelta(days=30)).isoformat()
    out = []
    for row in conn.execute("SELECT id, name, key_hash, hint, created_by, created_at, revoked_at FROM pipeline_keys ORDER BY id"):
        last = conn.execute("SELECT max(used_at), count(*) FROM pipeline_key_uses WHERE key_hash = ? AND used_at >= ?", (row["key_hash"], since)).fetchone()
        out.append({"id": row["id"], "name": row["name"], "hint": row["hint"], "created_by": row["created_by"], "created_at": row["created_at"],
                    "revoked_at": row["revoked_at"], "last_used_at": last[0], "uses_30_days": last[1]})
    return out


def revoke(conn, number, now: datetime | None = None) -> bool:
    if type(number) is not int:
        return False
    return conn.execute("UPDATE pipeline_keys SET revoked_at = ? WHERE id = ? AND revoked_at IS NULL", (_now(now).isoformat(timespec="seconds"), number)).rowcount == 1


def verify(conn, presented) -> dict | None:
    """The key this text is, or None. A key that was revoked, or text that is not a key, is None the same way."""
    if not isinstance(presented, str) or not SHAPE.fullmatch(presented):
        return None
    wanted = _hash(presented)
    row = conn.execute("SELECT id, name, key_hash FROM pipeline_keys WHERE key_hash = ? AND revoked_at IS NULL", (wanted,)).fetchone()
    return {"id": row["id"], "name": row["name"], "hash": row["key_hash"]} if row and hmac.compare_digest(row["key_hash"], wanted) else None


def within_limit(conn, key: dict, now: datetime | None = None) -> bool:
    since = (_now(now) - timedelta(hours=1)).isoformat()
    return conn.execute("SELECT count(*) FROM pipeline_key_uses WHERE key_hash = ? AND used_at >= ?", (key["hash"], since)).fetchone()[0] < PER_HOUR


def used(conn, key: dict, repository: str, result: str, now: datetime | None = None) -> None:
    """One line per use. Lines older than 90 days are dropped."""
    moment = _now(now)
    conn.execute("INSERT INTO pipeline_key_uses VALUES (?, ?, ?, ?) ON CONFLICT(key_hash, used_at) DO NOTHING", (key["hash"], moment.isoformat(), repository[:140], result[:20]))
    conn.execute("DELETE FROM pipeline_key_uses WHERE used_at < ?", ((moment - timedelta(days=KEEP_DAYS)).isoformat(),))
