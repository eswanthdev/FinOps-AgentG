"""Versioned workflow objects, append-only revisions and atomic event recording."""
import hashlib
import json
import sqlite3
from pathlib import Path

from ..store import transaction, utc_now

SCHEMA = """
CREATE TABLE IF NOT EXISTS wf_migrations(version INTEGER PRIMARY KEY, applied_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS wf_objects(
 kind TEXT NOT NULL, id TEXT NOT NULL, version INTEGER NOT NULL,
 account_id TEXT NOT NULL, team TEXT NOT NULL, payload TEXT NOT NULL,
 created_at TEXT NOT NULL, updated_at TEXT NOT NULL, PRIMARY KEY(kind,id));
CREATE TABLE IF NOT EXISTS wf_revisions(
 kind TEXT NOT NULL,id TEXT NOT NULL,version INTEGER NOT NULL,payload TEXT NOT NULL,
 actor TEXT NOT NULL,created_at TEXT NOT NULL,PRIMARY KEY(kind,id,version));
CREATE TABLE IF NOT EXISTS wf_events(
 id INTEGER PRIMARY KEY AUTOINCREMENT,kind TEXT NOT NULL,object_id TEXT NOT NULL,
 account_id TEXT NOT NULL,team TEXT NOT NULL,actor TEXT NOT NULL,
 detail TEXT NOT NULL,created_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS wf_requests(
 actor TEXT NOT NULL,request_key TEXT NOT NULL,fingerprint TEXT NOT NULL,
 result TEXT NOT NULL,created_at TEXT NOT NULL,PRIMARY KEY(actor,request_key));
CREATE TABLE IF NOT EXISTS wf_jobs(
 id TEXT PRIMARY KEY,kind TEXT NOT NULL,payload TEXT NOT NULL,status TEXT NOT NULL,
 attempts INTEGER NOT NULL DEFAULT 0,available_at TEXT NOT NULL,lease_until TEXT,
 lease_token TEXT,last_error TEXT NOT NULL DEFAULT '',updated_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS wf_cache(
 cache_key TEXT PRIMARY KEY,payload TEXT NOT NULL,expires_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS wf_files(
 sha256 TEXT PRIMARY KEY,mime TEXT NOT NULL,data BLOB NOT NULL,created_at TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS wf_objects_scope ON wf_objects(kind,account_id,team);
CREATE INDEX IF NOT EXISTS wf_events_scope ON wf_events(account_id,team,id);
"""


class Conflict(ValueError):
    """The record changed since the caller read it."""


def encode(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False)


def digest(value):
    return hashlib.sha256(encode(value).encode()).hexdigest()


def migrate(conn):
    conn.executescript(SCHEMA)
    conn.execute("INSERT OR IGNORE INTO wf_migrations VALUES (1,?)", (utc_now(),))
    conn.execute("INSERT OR IGNORE INTO wf_migrations VALUES (2,?)", (utc_now(),))


def get(conn, kind, identity):
    row = conn.execute("SELECT * FROM wf_objects WHERE kind=? AND id=?", (kind, identity)).fetchone()
    return {**json.loads(row["payload"]), "id": row["id"], "version": row["version"],
            "created_at": row["created_at"], "updated_at": row["updated_at"]} if row else None


def objects(conn, kind, context):
    rows = conn.execute("SELECT id,account_id,team FROM wf_objects WHERE kind=? ORDER BY updated_at DESC,id", (kind,))
    return [get(conn, kind, r["id"]) for r in rows if context.permits(r["account_id"], r["team"])]


def put(conn, kind, identity, payload, actor, expected=0):
    """Caller owns transaction; CAS and history always succeed or fail together."""
    now = utc_now()
    clean = {k: v for k, v in payload.items() if k not in ("id", "version", "created_at", "updated_at")}
    body = encode(clean)
    if expected == 0:
        try:
            conn.execute("INSERT INTO wf_objects VALUES (?,?,1,?,?,?,?,?)",
                         (kind, identity, clean.get("account_id", ""), clean.get("team", ""), body, now, now))
        except sqlite3.IntegrityError as exc:
            raise Conflict("This record already exists. Refresh before changing it.") from exc
    else:
        changed = conn.execute("UPDATE wf_objects SET version=version+1,account_id=?,team=?,payload=?,updated_at=? "
                               "WHERE kind=? AND id=? AND version=?", (clean.get("account_id", ""), clean.get("team", ""),
                               body, now, kind, identity, expected)).rowcount
        if changed != 1:
            raise Conflict("This record changed. Refresh before saving.")
    conn.execute("INSERT INTO wf_revisions VALUES (?,?,?,?,?,?)", (kind, identity, expected+1, body, actor, now))
    event(conn, kind, identity, clean, actor, {"version": expected+1})
    return get(conn, kind, identity)


def event(conn, kind, identity, scope, actor, detail):
    conn.execute("INSERT INTO wf_events(kind,object_id,account_id,team,actor,detail,created_at) VALUES (?,?,?,?,?,?,?)",
                 (kind, identity, scope.get("account_id", ""), scope.get("team", ""), actor, encode(detail), utc_now()))


def mutate(conn, context, key, request, operation):
    if not isinstance(key, str) or not 8 <= len(key) <= 128:
        raise ValueError("A request key of 8–128 characters is required.")
    context.require("write")
    # Role or scope changes invalidate old replies as well as new writes.
    fingerprint = digest([context.to_dict(), request])
    with transaction(conn):
        old = conn.execute("SELECT * FROM wf_requests WHERE actor=? AND request_key=?", (context.user_id, key)).fetchone()
        if old:
            if old["fingerprint"] != fingerprint:
                raise Conflict("Request key was already used for a different change.")
            return json.loads(old["result"])
        result = operation()
        conn.execute("INSERT INTO wf_requests VALUES (?,?,?,?,?)",
                     (context.user_id, key, fingerprint, encode(result), utc_now()))
        return result


def backup(conn, destination):
    target = Path(destination)
    if target.exists():
        raise ValueError("Backup destination already exists.")
    target.parent.mkdir(parents=True, exist_ok=True)
    with sqlite3.connect(target) as copy:
        conn.backup(copy)
        if copy.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
            raise ValueError("Backup integrity check failed.")
    return str(target)
