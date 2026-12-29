"""The monthly restore drill: proof that the second copy of the records can really be brought back.

Once a month the records table is restored, from its point-in-time recovery, into a scratch table (<table>-drill). A later hourly
run compares the scratch table with the live one, records the outcome as a metric (an alarm fires on a failed drill) and deletes
the scratch table. Only the scratch table is ever deleted; the jobs function may delete no other table.
"""
from __future__ import annotations

import json
import logging
from datetime import datetime, timezone

from . import records

log = logging.getLogger("costlens.drill")
KEY = "restore_drill"
TOLERANCE = 0.02  # records written between the restore point and the comparison


def _count(db, table: str) -> int:
    total, start = 0, None
    while True:
        request = {"TableName": table, "Select": "COUNT"}
        if start:
            request["ExclusiveStartKey"] = start
        page = db.scan(**request)
        total += page["Count"]
        start = page.get("LastEvaluatedKey")
        if not start:
            return total


def _state(conn) -> dict:
    row = conn.execute("SELECT value FROM meta WHERE key = ?", (KEY,)).fetchone()
    return json.loads(row[0]) if row else {}


def _keep(conn, state: dict) -> None:
    conn.execute("INSERT INTO meta (key, value) VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value = excluded.value", (KEY, json.dumps(state)))


def step(conn, table: str, db=None, now: datetime | None = None) -> dict:
    """One hourly step of the drill: start it once a month, then check and clean up."""
    if db is None:
        import boto3
        db = boto3.client("dynamodb")
    now = now or datetime.now(timezone.utc)
    month, scratch = now.strftime("%Y-%m"), f"{table}-drill"
    state = _state(conn)
    if state.get("month") != month:
        db.restore_table_to_point_in_time(SourceTableName=table, TargetTableName=scratch, UseLatestRestorableTime=True,
                                          BillingModeOverride="PAY_PER_REQUEST")
        state = {"month": month, "started": now.isoformat(timespec="seconds"), "state": "restoring"}
        _keep(conn, state)
        return state
    if state.get("state") != "restoring":
        return state
    try:
        status = db.describe_table(TableName=scratch)["Table"]["TableStatus"]
    except Exception as exc:  # noqa: BLE001
        if "ResourceNotFound" in type(exc).__name__ or "ResourceNotFound" in str(getattr(exc, "response", "")):
            state.update(state="failed", why="the scratch table is missing")
            records.metric("RestoreDrillFailed")
            _keep(conn, state)
            return state
        raise
    if status != "ACTIVE":
        return state
    restored, live = _count(db, scratch), _count(db, table)
    ok = restored > 0 and abs(live - restored) <= max(50, live * TOLERANCE)
    state.update(state="passed" if ok else "failed", restored=restored, live=live, checked=now.isoformat(timespec="seconds"))
    records.metric("RestoreDrillFailed", 0 if ok else 1)
    if not ok:
        log.error("restore drill failed: %s of %s records came back", restored, live)
    db.delete_table(TableName=scratch)
    _keep(conn, state)
    return state
