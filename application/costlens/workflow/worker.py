"""Leased, retryable jobs on the existing host. No AWS resources are provisioned."""
import json
import time
import sqlite3
import threading
import logging
import traceback
from datetime import datetime, timedelta, timezone
from uuid import uuid4

from . import storage
from ..store import transaction, utc_now


def enqueue(conn, kind, payload, key, *, available_at=None):
    identity = storage.digest([kind, key])[:32]
    conn.execute("INSERT OR IGNORE INTO wf_jobs(id,kind,payload,status,available_at,updated_at) VALUES (?,?,?,?,?,?)",
                 (identity, kind, storage.encode(payload), "pending", available_at or utc_now(), utc_now()))
    return identity


def claim(conn, now=None):
    now = now or datetime.now(timezone.utc)
    with transaction(conn):
        conn.execute("UPDATE wf_jobs SET status='failed',last_error='Lease expired after final attempt', "
                     "lease_token=NULL,lease_until=NULL,updated_at=? WHERE status='running' AND attempts>=5 AND lease_until<=?",
                     (now.isoformat(), now.isoformat()))
        row = conn.execute("SELECT * FROM wf_jobs WHERE attempts<5 AND available_at<=? AND "
                           "(status='pending' OR (status='running' AND lease_until<=?)) ORDER BY available_at,id LIMIT 1",
                           (now.isoformat(), now.isoformat())).fetchone()
        if not row:
            return None
        token = uuid4().hex
        conn.execute("UPDATE wf_jobs SET status='running',attempts=attempts+1,lease_until=?,lease_token=?,updated_at=? WHERE id=?",
                     ((now+timedelta(minutes=15)).isoformat(), token, now.isoformat(), row["id"]))
        return {**dict(row), "payload": json.loads(row["payload"]), "lease_token": token, "attempts": row["attempts"]+1}


def complete(conn, job, error=None, now=None):
    now = now or datetime.now(timezone.utc)
    status = "complete" if error is None else "failed" if job["attempts"] >= 5 else "pending"
    next_time = now+timedelta(seconds=min(3600, 30*2**job["attempts"]))
    changed = conn.execute("UPDATE wf_jobs SET status=?,last_error=?,available_at=?,lease_until=NULL,lease_token=NULL,updated_at=? "
                           "WHERE id=? AND lease_token=? AND status='running'",
                           (status, str(error or "")[:500], next_time.isoformat(), now.isoformat(), job["id"], job["lease_token"])).rowcount
    if changed != 1:
        raise storage.Conflict("Worker lease expired; another worker owns this job.")


def run_once(conn, handlers):
    job = claim(conn)
    if not job:
        return False
    stop = threading.Event()
    # A shared database is published as a whole, so a second connection cannot renew the lease. Its jobs end within the lease.
    database = None if getattr(conn, "state", None) else conn.execute("PRAGMA database_list").fetchone()[2]
    def heartbeat():
        while not stop.wait(30):
            try:
                now = datetime.now(timezone.utc)
                with sqlite3.connect(database, timeout=20) as lease:
                    changed = lease.execute("UPDATE wf_jobs SET lease_until=?,updated_at=? WHERE id=? AND lease_token=? AND status='running'",
                        ((now+timedelta(minutes=15)).isoformat(), now.isoformat(), job["id"], job["lease_token"])).rowcount
                if changed != 1:
                    return
            except sqlite3.OperationalError:
                # A bounded write transaction can temporarily hold the database.
                continue
    thread = threading.Thread(target=heartbeat, daemon=True) if database else None
    if thread:
        thread.start()
    try:
        if job["kind"] not in handlers:
            raise ValueError("Unknown registered job type.")
        handlers[job["kind"]](job["payload"])
    except Exception as exc:
        # Keep operational errors free of API response bodies and credentials.
        frames = traceback.extract_tb(exc.__traceback__)
        location = frames[-1]
        # The program's own line that made the failing call, past the database wrapper, and for a database error its own words
        # (which constraint or table; never the values).
        ours = next((f for f in reversed(frames) if "costlens" in f.filename and not f.filename.endswith("shared_store.py")), location)
        detail = f" ({str(exc)[:160]})" if isinstance(exc, sqlite3.Error) else ""
        logging.getLogger(__name__).error("Job %s (%s) failed: %s%s at %s:%s from %s:%s", job["id"], job["kind"], type(exc).__name__, detail,
                                          location.name, location.lineno, ours.filename.rsplit("costlens/", 1)[-1], ours.lineno)
        complete(conn, job, type(exc).__name__)
    else:
        complete(conn, job)
    finally:
        stop.set()
        if thread:
            thread.join(timeout=21)
    return True


def schedule(conn, registrations, now=None):
    now = now or datetime.now(timezone.utc)
    for item in registrations:
        interval = max(1, min(168, item.interval_hours))
        slot = int(now.timestamp())//(interval*3600)
        enqueue(conn, "source", {"source_id": item.id}, f"{item.id}:{slot}")
    slot = int(now.timestamp())//3600
    enqueue(conn, "evaluate", {}, f"evaluate:{slot}")
