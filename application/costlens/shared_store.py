"""The application database for a host without a disk of its own (AWS Lambda).

The database stays one SQLite file. Its only durable copy is one S3 object; every Lambda environment works on a local copy.
S3 conditional writes keep two environments from overwriting each other:

  * A single statement outside a transaction runs locally at once and is published before the response is sent. If someone else
    published first, the newer copy is loaded and the same statements run again on top of it.
  * An explicit transaction starts from the newest copy and is published at COMMIT. If someone else published in between, it fails
    with Conflict, because its checks were made against older data. Nothing is saved and the user retries.

New record IDs leave a random gap, so two environments saving at the same moment do not give two records one ID, and an ID that was
already sent to a browser stays valid when the statement runs again.

Audit events alone do not cause a write. They are published with the next saved change, or after a few minutes, and are also
written to the server log at once, because a host can disappear before then.
Two more safeguards (records.py): a copy in which a kind of record lost more than half its rows with no DELETE asking for it is never
saved, and every saved change to a record is mirrored to a second store (DynamoDB) when COSTLENS_RECORDS_TABLE is set. Each save
numbers itself (meta 'state_seq'), so an older save never overwrites a newer one in the second copy.
Enabled by COSTLENS_STATE_URI=s3://bucket/key.sqlite. Bucket versioning is the backup.
"""
from __future__ import annotations

import json
import logging
import os
import re
import secrets
import sqlite3
import tempfile
import threading
import time

from . import records
from .workflow.storage import Conflict

log = logging.getLogger("costlens.shared_store")
_WRITE = re.compile(r"\s*(INSERT|UPDATE|DELETE|REPLACE)\b", re.I)
_INSERT = re.compile(r"\s*INSERT\s+(?:OR\s+\w+\s+)?INTO\s+(\w+)", re.I)
_AUDIT = re.compile(r"\s*INSERT\s+INTO\s+audit_events\b", re.I)
_TABLE = re.compile(r"\s*(?:INSERT\s+(?:OR\s+\w+\s+)?INTO|REPLACE\s+INTO|UPDATE(?:\s+OR\s+\w+)?|DELETE\s+FROM)\s+[\"`]?(\w+)", re.I)
AUDIT_LIMIT, AUDIT_SECONDS, ATTEMPTS, BATCH_SECONDS = 50, 300, 6, 2
_STATE = None
_LOCK = threading.RLock()


class Newer(Exception):
    """S3 holds a newer copy than the one this environment started from."""


class Shrinking(RuntimeError):
    """The copy about to be saved lost records that no DELETE asked to remove. It is never saved."""


class SharedState:
    def __init__(self, uri: str, s3=None, owner: str | None = None):
        match = re.fullmatch(r"s3://([a-z0-9][a-z0-9.-]{1,61}[a-z0-9])/([A-Za-z0-9_/.-]{1,512}\.sqlite)", uri)
        if not match:
            raise ValueError("COSTLENS_STATE_URI must be s3://bucket/name.sqlite")
        self.bucket, self.key = match.groups()
        self.owner = {"ExpectedBucketOwner": owner} if owner else {}
        if s3 is None:
            import boto3
            from botocore.config import Config
            s3 = boto3.client("s3", config=Config(connect_timeout=3, read_timeout=15, retries={"max_attempts": 3}))
        self.s3 = s3
        self.etag = None
        self.path = None  # the one local file this state is the copy of
        self.audit, self.audit_since = [], 0.0
        self.counts = None  # rows per kind of record in the copy last loaded or saved

    @staticmethod
    def _code(exc):
        return str((getattr(exc, "response", None) or {}).get("Error", {}).get("Code", ""))

    def refresh(self, conn) -> bool:
        """Load the newest copy into this connection, then put its unpublished statements back on top."""
        request = dict(Bucket=self.bucket, Key=self.key, **self.owner)
        if self.etag:
            request["IfNoneMatch"] = self.etag
        try:
            found = self.s3.get_object(**request)
        except Exception as exc:
            if self._code(exc) in ("304", "NotModified"):
                return False
            if self._code(exc) in ("NoSuchKey", "404"):
                self.etag = None
                return False
            raise
        body = found["Body"].read()
        with tempfile.NamedTemporaryFile(suffix=".sqlite") as handle:
            handle.write(body)
            handle.flush()
            source = sqlite3.connect(handle.name)
            try:
                source.backup(conn)
            finally:
                source.close()
        self.etag = found["ETag"]
        loaded = records.counts(conn)
        lost = records.shrunk(self.counts, loaded)
        if lost:  # someone saved a copy with far fewer records: alarm at once, the second copy and bucket versions still hold them
            log.error("the saved state lost records: %s", lost)
            records.metric("StateShrinkSeen")
        self.counts = loaded
        conn.replay(self.audit + conn.pending)
        return True

    def publish(self, conn) -> None:
        condition = {"IfMatch": self.etag} if self.etag else {"IfNoneMatch": "*"}
        now = records.counts(conn)
        lost = records.shrunk(self.counts, now, getattr(conn, "deleted", set()))
        if lost:
            log.error("refused to save a copy that lost records: %s", lost)
            records.metric("StateShrinkRefused")
            raise Shrinking("This change would have removed records nobody asked to delete, so it was not saved. Try again.")
        sqlite3.Connection.execute(conn, "INSERT INTO meta(key, value) VALUES ('state_seq', '1') "
                                         "ON CONFLICT(key) DO UPDATE SET value = CAST(value AS INTEGER) + 1")
        seq = int(sqlite3.Connection.execute(conn, "SELECT value FROM meta WHERE key = 'state_seq'").fetchone()[0])
        try:
            saved = self.s3.put_object(Bucket=self.bucket, Key=self.key, Body=conn.serialize(), ContentType="application/vnd.sqlite3",
                                       ServerSideEncryption="AES256", **condition, **self.owner)
        except Exception as exc:
            if self._code(exc) in ("PreconditionFailed", "412", "ConditionalRequestConflict", "409"):
                raise Newer() from exc
            raise
        self.etag = saved["ETag"]
        self.audit.clear()
        self.counts = now
        touched = getattr(conn, "touched", set())
        if isinstance(conn, SharedConnection):
            conn.touched, conn.deleted = set(), set()
        self.mirror(conn, touched, seq)

    @staticmethod
    def mirror(conn, touched, seq) -> None:
        """Copy the saved changes to the second store. A failure never fails the save: the hourly check copies what was missed."""
        copy = records.mirror()
        which = [t for t in touched if t in records.RECORDS]
        if copy is None or not which:
            return
        try:
            copy.sync(conn, which, seq)
        except Exception as exc:  # noqa: BLE001
            log.error("records were saved but not copied to the second store: %s", type(exc).__name__)
            records.metric("RecordMirrorFailed")


class SharedConnection(sqlite3.Connection):
    state: SharedState | None = None

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.pending: list[tuple] = []
        self.touched: set[str] = set()  # tables written since the last save, for the second copy
        self.deleted: set[str] = set()  # tables a DELETE asked to shrink since the last save
        self._inside = False
        self._before = 0
        self._since = 0.0

    def replay(self, statements) -> None:
        """Run statements again on a newer copy. A record keeps the ID it was first given."""
        for sql, parameters, table, record in statements:
            again = super().execute(sql, parameters)
            if record and again.rowcount == 1 and again.lastrowid != record:
                super().execute(f"UPDATE {table} SET id = ? WHERE id = ?", (record, again.lastrowid))

    def _numbered(self, sql) -> str | None:
        """The table, when the statement adds a record with a counted ID. Moves its counter by a random step."""
        found = _INSERT.match(sql)
        if not found or not super().execute("SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ? AND sql LIKE '%AUTOINCREMENT%'", (found[1],)).fetchone():
            return None
        step = 1 + secrets.randbelow(1_000_000)
        if not super().execute("UPDATE sqlite_sequence SET seq = seq + ? WHERE name = ?", (step, found[1])).rowcount:
            super().execute("INSERT INTO sqlite_sequence(name, seq) VALUES (?, ?)", (found[1], step))
        return found[1]

    def _track(self, sql) -> None:
        if _WRITE.match(sql):
            found = _TABLE.match(sql)
            if found:
                self.touched.add(found[1])
                if sql.lstrip()[:6].upper() == "DELETE":
                    self.deleted.add(found[1])

    def executemany(self, sql, parameters):
        if self.state is not None:
            self._track(sql)
        return super().executemany(sql, parameters)

    def execute(self, sql, parameters=()):
        if self.state is None:
            return super().execute(sql, parameters)
        self._track(sql)
        word = sql.lstrip()[:8].upper()
        if word.startswith("BEGIN"):
            self.flush()
            self.state.refresh(self)
            cursor = super().execute(sql)
            self._inside, self._before = True, self.total_changes
            return cursor
        if word.startswith("ROLLBACK") and not re.match(r"\s*ROLLBACK\s+TO\b", sql, re.I):  # ROLLBACK TO a savepoint stays inside
            self._inside = False
            return super().execute(sql)
        if word.startswith("COMMIT"):
            cursor = super().execute(sql)
            self._inside = False
            if self.total_changes != self._before:
                try:
                    self.state.publish(self)
                except Newer:
                    self.state.etag = None  # the local copy holds a change that was not saved: load the saved one next
                    self.state.refresh(self)
                    raise Conflict("Someone else saved a change at the same moment. Nothing was saved. Try again.") from None
                except Exception:
                    self.state.etag = None
                    raise
            return cursor
        if self._inside or not _WRITE.match(sql):
            return super().execute(sql, parameters)
        if _AUDIT.match(sql):
            if not self.state.audit:
                self.state.audit_since = time.monotonic()
            self.state.audit.append((sql, parameters, None, None))
            print(json.dumps({"event": "audit", "values": list(parameters)}, default=str), flush=True)
            return super().execute(sql, parameters)
        # Start each group of changes from the newest copy, so new record IDs do not collide with another environment's.
        if self.pending and time.monotonic() - self._since > BATCH_SECONDS:
            self.flush()
        if not self.pending:
            self._since = time.monotonic()
            try:
                self.state.refresh(self)
            except sqlite3.OperationalError:
                pass  # a read is still open on this connection; publishing checks the version again
        table = self._numbered(sql)
        cursor = super().execute(sql, parameters)
        self.pending.append((sql, parameters, table, cursor.lastrowid if table and cursor.rowcount == 1 else None))
        return cursor

    def flush(self) -> None:
        """Publish single statements. Call before the response is sent: the host may be frozen right after it."""
        state = self.state
        if state is None or self._inside:
            return
        late = state.audit and (len(state.audit) >= AUDIT_LIMIT or time.monotonic() - state.audit_since > AUDIT_SECONDS)
        if not self.pending and not late:
            return
        for attempt in range(ATTEMPTS):
            try:
                state.publish(self)
                self.pending.clear()
                return
            except Newer:
                state.refresh(self)
                time.sleep(0.05 * attempt)
            except Shrinking:
                self.pending.clear()  # nothing in this batch is saved; the next request starts from the saved copy
                state.etag = None
                raise
            except Exception:
                state.etag = None  # the local copy holds a change that was not saved
                raise
        state.etag = None
        raise RuntimeError("The change could not be saved because the database is busy. Try again.")

    def close(self) -> None:
        try:
            self.flush()
        except Exception as exc:  # noqa: BLE001 - responses flush first, so this is the last resort
            log.error("state was not saved: %s", type(exc).__name__)
        super().close()


def connect(db_path, state: SharedState | None = None) -> SharedConnection:
    """Open the local copy and bring it up to date. Tables are created before and after, because the saved copy can be older."""
    from .store import SCHEMA
    from .workflow.storage import migrate
    state = state or current()
    where = os.path.realpath(str(db_path))
    with _LOCK:  # one local file per shared state: another file opened through it would be saved over the application's data
        if state.path not in (None, where):
            raise ValueError(f"Only the application database is shared; {os.path.basename(where)} must be opened as a local file.")
        state.path = where
    conn = sqlite3.connect(str(db_path), timeout=10, isolation_level=None, factory=SharedConnection)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA journal_mode = DELETE")
    for step in range(2):
        conn.executescript(SCHEMA)
        migrate(conn)
        if step == 0 and not state.refresh(conn):
            break
    conn.state = state
    return conn


def enabled() -> bool:
    return bool(os.environ.get("COSTLENS_STATE_URI", "").strip())


def current() -> SharedState:
    global _STATE
    with _LOCK:
        if _STATE is None:
            _STATE = SharedState(os.environ["COSTLENS_STATE_URI"].strip(), owner=os.environ.get("COSTLENS_ACCOUNT") or None)
        return _STATE
