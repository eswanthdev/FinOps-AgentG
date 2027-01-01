"""What people wrote in CostLens, kept safe outside the one SQLite file.

Decisions, policies, dashboards, budgets, rules, access, purchases and the like cannot be worked out again from the bill. Losing them
is the one failure CostLens must not have (seen on 26, 28 and 29 December 2026: a sample database was saved over the application's).
Three things protect them:

  * a guard: the shared state refuses to save a copy in which a kind of record lost more than half its rows without a DELETE asking
    for it (``shrunk``);
  * a second copy: every saved change is mirrored to a DynamoDB table, one item per record (``Mirror``). A delete leaves a tombstone
    that still holds the row, the table keeps 35 days of point-in-time recovery, and its stream is journalled to a locked bucket;
  * a count per kind of record, logged as a CloudWatch metric, so an alarm fires when a count drops.

Enabled by COSTLENS_RECORDS_TABLE. Without it only the guard and the counts run.
"""
from __future__ import annotations

import hashlib
import json
import logging
import os
import sqlite3
import time
import zlib
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone

log = logging.getLogger("costlens.records")

# Records people wrote (and which workspace each belongs to: cloud_items), and the history that cannot be worked out again (agent
# run costs, the Govern ledger, the days an Action has watched a resource). Derived data (bill lines, recommendations, anomalies found,
# resources, ledgers) is not here: the next job run computes it again. Nor is sample data, which never reaches the state.
RECORDS = (
    "agent_runs", "anomaly_states", "audit_events", "automation_rules", "automation_runs", "automation_seen", "aws_connections",
    "azure_sp_purchases", "budgets", "chat_channels", "chat_people", "chat_questions", "cloud_items", "code_pulls", "gov_ledger_days", "gov_ledger_events", "pipeline_key_uses",
    "cloud_anomaly_alert_monitors", "cloud_anomaly_alerts", "cloud_anomaly_monitors", "cloud_anomaly_sent", "conversation_messages",
    "conversations", "cost_budget_alerts", "cost_budgets", "dashboards", "decision_digests", "decisions", "gcp_cud_purchases",
    "gov_authored_rules", "gov_exceptions", "gov_guardrail_states", "gov_policies", "gov_rule_exceptions", "gov_rule_pull_requests",
    "gov_suggestions_dismissed", "kpi_goals", "kpi_targets", "memories", "notifications", "opt_changes", "opt_states", "pins",
    "pipeline_keys", "rec_facts", "rec_investigations", "rec_outcomes", "rec_questions", "reports", "repositories", "sp_policies",
    "sp_policy_checks", "sp_purchases",
    "user_workspaces", "virtual_tag_versions", "virtual_tags", "wf_events", "wf_objects", "wf_revisions",
)
# Trimmed by age on purpose (audit and conversation retention). Only added to the second copy, never tombstoned, and not guarded.
ROLLING = frozenset({"audit_events", "conversation_messages", "conversations", "notifications", "wf_events", "cloud_anomaly_sent",
                     "agent_runs", "automation_seen", "chat_questions", "code_pulls", "gov_ledger_days", "gov_ledger_events", "pipeline_key_uses"})
GUARDED = tuple(t for t in RECORDS if t not in ROLLING)
# Columns that name another record's counted id: a record put back under a new id takes its references along.
REFERENCES = {
    ("cloud_anomaly_alert_monitors", "alert_id"): "cloud_anomaly_alerts",
    ("cloud_anomaly_alert_monitors", "monitor"): "cloud_anomaly_monitors",
    ("cloud_anomaly_sent", "alert_id"): "cloud_anomaly_alerts",
    ("rec_facts", "investigation_id"): "rec_investigations",
}
SHRINK_FLOOR, ITEM_LIMIT = 4, 350_000


def present(conn) -> set[str]:
    return {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}


def primary_key(conn, table: str) -> list[str]:
    cols = sorted((r[5], r[1]) for r in conn.execute(f"PRAGMA table_info({table})") if r[5])
    return [name for _, name in cols]


def counted(conn, table: str) -> bool:
    """True when the table's id is a counter (INTEGER PRIMARY KEY AUTOINCREMENT)."""
    row = conn.execute("SELECT sql FROM sqlite_master WHERE type = 'table' AND name = ?", (table,)).fetchone()
    return bool(row and "AUTOINCREMENT" in (row[0] or "").upper())


def sort_key(values) -> str:
    """The second copy's sort key: a counted id is zero padded so the newest sorts last."""
    if len(values) == 1 and isinstance(values[0], int):
        return f"{values[0]:020d}"
    return json.dumps(list(values), separators=(",", ":"), default=str)


def counts(conn, tables=GUARDED) -> dict[str, int]:
    have = present(conn)
    return {t: (conn.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0] if t in have else 0) for t in tables}


def shrunk(before: dict | None, after: dict, deleted=frozenset()) -> list[tuple[str, int, int]]:
    """Kinds of record that lost more than half their rows with no DELETE asking for it."""
    if not before:
        return []
    return [(t, n, after.get(t, 0)) for t, n in before.items()
            if t not in deleted and n >= SHRINK_FLOOR and after.get(t, 0) * 2 < n]


def metric(name: str, value: float = 1, **dimensions) -> None:
    """A CloudWatch metric through the embedded metric format: a log line, so the function needs no permission."""
    line = {"_aws": {"Timestamp": int(time.time() * 1000), "CloudWatchMetrics": [{"Namespace": "CostLens", "Dimensions": [list(dimensions)],
            "Metrics": [{"Name": name, "Unit": "Count"}]}]}, name: value, **dimensions}
    print(json.dumps(line, default=str), flush=True)


def rows(conn, table: str) -> dict[str, dict]:
    """Every row of a kind of record, by its second-copy sort key."""
    cursor = conn.execute(f"SELECT * FROM {table}")
    names = [d[0] for d in cursor.description]
    keys = primary_key(conn, table) or names
    return {sort_key([r[names.index(k)] for k in keys]): dict(zip(names, r)) for r in cursor}


def digest(row: dict) -> str:
    return hashlib.sha256(json.dumps(row, sort_keys=True, default=str).encode()).hexdigest()[:32]


def tenant() -> str:
    return os.environ.get("COSTLENS_TENANT", "default").strip() or "default"


def enabled() -> bool:
    return bool(os.environ.get("COSTLENS_RECORDS_TABLE", "").strip())


class Mirror:
    """The second copy: one DynamoDB item per record. Writes are conditional on the state's save number, so an older save never
    overwrites a newer one, and a delete only marks the item (the row stays in it)."""

    def __init__(self, table: str, client=None, owner: str | None = None):
        self.table = table
        if client is None:
            import boto3
            from botocore.config import Config
            client = boto3.client("dynamodb", config=Config(connect_timeout=3, read_timeout=10, retries={"max_attempts": 4, "mode": "adaptive"}))
        self.db = client
        self.seen: dict[str, dict[str, tuple[str, bool]]] = {}

    def _pk(self, table):
        return f"{tenant()}#{table}"

    def _load(self, table) -> dict:
        found, start = {}, None
        while True:
            request = dict(TableName=self.table, KeyConditionExpression="pk = :p", ExpressionAttributeValues={":p": {"S": self._pk(table)}},
                           ProjectionExpression="sk, h, d")
            if start:
                request["ExclusiveStartKey"] = start
            page = self.db.query(**request)
            for item in page.get("Items", []):
                found[item["sk"]["S"]] = (item.get("h", {}).get("S", ""), bool(item.get("d", {}).get("BOOL")))
            start = page.get("LastEvaluatedKey")
            if not start:
                return found

    def _put(self, table, sk, row, seq, now) -> bool:
        body = zlib.compress(json.dumps(row, default=str, separators=(",", ":")).encode())
        if len(body) > ITEM_LIMIT:
            log.error("record %s/%s is too large for the second copy", table, sk[:40])
            metric("RecordTooLarge", Table=table)
            return False
        try:
            self.db.put_item(TableName=self.table, Item={"pk": {"S": self._pk(table)}, "sk": {"S": sk}, "h": {"S": digest(row)}, "s": {"N": str(seq)},
                             "d": {"BOOL": False}, "at": {"S": now}, "row": {"B": body}},
                             ConditionExpression="attribute_not_exists(s) OR s <= :s", ExpressionAttributeValues={":s": {"N": str(seq)}})
        except Exception as exc:  # noqa: BLE001
            if "ConditionalCheckFailed" not in (getattr(exc, "response", {}) or {}).get("Error", {}).get("Code", ""):
                raise
        return True

    def _tombstone(self, table, sk, seq, now, reason) -> None:
        try:
            self.db.update_item(TableName=self.table, Key={"pk": {"S": self._pk(table)}, "sk": {"S": sk}},
                                UpdateExpression="SET d = :t, s = :s, #at = :at, why = :why",
                                ConditionExpression="attribute_exists(pk) AND (attribute_not_exists(s) OR s <= :s)",
                                ExpressionAttributeNames={"#at": "at"},
                                ExpressionAttributeValues={":t": {"BOOL": True}, ":s": {"N": str(seq)}, ":at": {"S": now}, ":why": {"S": reason}})
        except Exception as exc:  # noqa: BLE001
            if "ConditionalCheckFailed" not in (getattr(exc, "response", {}) or {}).get("Error", {}).get("Code", ""):
                raise

    def sync(self, conn, which=None, seq: int = 0, fresh: bool = False, reason: str = "deleted", mark_missing: bool = True) -> dict:
        """Bring the second copy in line with this copy of the state for the given kinds of record (all when None). With
        mark_missing=False a live item the state lacks is not marked deleted but listed under "missing", to be put back."""
        have = present(conn)
        tables = [t for t in (which or RECORDS) if t in RECORDS and t in have]
        if fresh:
            self.seen.clear()
        missing = [t for t in tables if t not in self.seen]
        if missing:
            with ThreadPoolExecutor(max_workers=8) as pool:
                for t, found in zip(missing, pool.map(self._load, missing)):
                    self.seen[t] = found
        now = datetime.now(timezone.utc).isoformat(timespec="seconds")
        report = {"put": 0, "tombstoned": 0, "missing": {}}
        work = []
        for t in tables:
            local, known = rows(conn, t), self.seen[t]
            for sk, row in local.items():
                h = digest(row)
                if t in ROLLING:
                    if sk not in known:
                        work.append(("put", t, sk, row, h))
                elif known.get(sk) != (h, False):
                    work.append(("put", t, sk, row, h))
            if t not in ROLLING:
                for sk, (h, dead) in list(known.items()):
                    if not dead and sk not in local:
                        if mark_missing:
                            work.append(("tomb", t, sk, None, h))
                        else:
                            report["missing"].setdefault(t, []).append(sk)

        def run(job):
            kind, t, sk, row, h = job
            if kind == "put":
                if self._put(t, sk, row, seq, now):
                    self.seen[t][sk] = (h, False)
                    return "put"
                return None
            self._tombstone(t, sk, seq, now, reason)
            self.seen[t][sk] = (h, True)
            return "tombstoned"
        with ThreadPoolExecutor(max_workers=8) as pool:
            for done in pool.map(run, work):
                if done:
                    report[done] += 1
        return report

    def items(self, table: str, keys) -> list[dict]:
        """The rows of the given items (live ones only), for putting back."""
        found = []
        for sk in keys:
            item = self.db.get_item(TableName=self.table, Key={"pk": {"S": self._pk(table)}, "sk": {"S": sk}}, ConsistentRead=True).get("Item")
            if item and not item.get("d", {}).get("BOOL"):
                found.append(json.loads(zlib.decompress(item["row"]["B"])))
        return found

    def rows_of(self, table: str, include_deleted: bool = True) -> list[dict]:
        """The rows the second copy holds for a kind of record, for a restore."""
        found, start = [], None
        while True:
            request = dict(TableName=self.table, KeyConditionExpression="pk = :p", ExpressionAttributeValues={":p": {"S": self._pk(table)}})
            if start:
                request["ExclusiveStartKey"] = start
            page = self.db.query(**request)
            for item in page.get("Items", []):
                if include_deleted or not item.get("d", {}).get("BOOL"):
                    found.append(json.loads(zlib.decompress(item["row"]["B"])))
            start = page.get("LastEvaluatedKey")
            if not start:
                return found


_MIRROR = None


def mirror() -> Mirror | None:
    global _MIRROR
    if not enabled():
        return None
    if _MIRROR is None:
        _MIRROR = Mirror(os.environ["COSTLENS_RECORDS_TABLE"].strip())
    return _MIRROR


HEAL_KEY = "heal_candidates"


def reconcile(conn) -> dict:
    """Hourly: compare every kind of record with the second copy from scratch, and log the counts.

    The second copy is where a record's existence is decided. Every delete a person makes is marked there before the answer is
    sent, so a live item the state no longer holds was lost, not deleted: it is counted and alarmed on at once (RecordsMissing),
    and put back into the state if it is still missing an hour later (RecordsHealed). The hour lets a delete whose mark was still
    on its way land first. Kinds trimmed by age (ROLLING) are never put back."""
    import json as _json
    found = counts(conn, RECORDS)
    for table, n in found.items():
        if n:
            metric("Records", n, Table=table)
    copy = mirror()
    if copy is None:
        return {"records": sum(found.values())}
    seq = int((conn.execute("SELECT value FROM meta WHERE key = 'state_seq'").fetchone() or [0])[0] or 0)
    report = copy.sync(conn, seq=seq, fresh=True, mark_missing=False)
    missing = {t: sks for t, sks in report.pop("missing").items() if t not in ROLLING}
    row = conn.execute("SELECT value FROM meta WHERE key = ?", (HEAL_KEY,)).fetchone()
    before = _json.loads(row[0]) if row else {}
    due = {t: [sk for sk in sks if sk in set(before.get(t, []))] for t, sks in missing.items()}
    due = {t: sks for t, sks in due.items() if sks}
    healed = heal(conn, copy, due) if due else 0
    waiting = {t: [sk for sk in sks if sk not in set(due.get(t, []))] for t, sks in missing.items()}
    waiting = {t: sks[:500] for t, sks in waiting.items() if sks}
    conn.execute("INSERT INTO meta (key, value) VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value = excluded.value", (HEAL_KEY, _json.dumps(waiting)))
    metric("RecordsMissing", sum(len(v) for v in missing.values()))
    metric("RecordsHealed", healed)
    return {"records": sum(found.values()), **report, "missing": sum(len(v) for v in missing.values()), "healed": healed}


def heal(conn, copy: Mirror, wanted: dict[str, list[str]]) -> int:
    """Put the given records back into the state from the second copy. Returns how many came back."""
    from . import recovery
    rows_back = {t: copy.items(t, sks) for t, sks in wanted.items()}
    rows_back = {t: r for t, r in rows_back.items() if r}
    if not rows_back:
        return 0
    done = recovery.merge(conn, [rows_back], apply=True)
    return sum(v["back"] + v["new_id"] for v in done["tables"].values())


def restore_all(conn, apply: bool) -> dict:
    """Operator: put back every live record of the second copy the state lacks, now (after the state itself was lost)."""
    copy = mirror()
    if copy is None:
        raise ValueError("there is no second copy (COSTLENS_RECORDS_TABLE)")
    missing = {}
    for t in GUARDED:
        if t not in present(conn):
            continue
        known = copy._load(t)
        local = rows(conn, t)
        lacking = [sk for sk, (h, dead) in known.items() if not dead and sk not in local]
        if lacking:
            missing[t] = lacking
    if not apply:
        return {"applied": False, "missing": {t: len(v) for t, v in missing.items()}}
    return {"applied": True, "missing": {t: len(v) for t, v in missing.items()}, "back": heal(conn, copy, missing)}
