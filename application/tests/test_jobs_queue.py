"""The hourly work runs as one queued job per workspace, so one slow or broken workspace never holds up or stops another."""
import json

from costlens import jobs, lake


class Queue:
    def __init__(self):
        self.sent = []

    def send_message_batch(self, QueueUrl, Entries):
        self.sent += [json.loads(e["MessageBody"])["group"] for e in Entries]
        return {"Successful": Entries}


def test_every_step_belongs_to_one_workspace():
    assert jobs.group_of("scope") == jobs.group_of("ledger") == "aws"
    assert jobs.group_of("azure_anomalies") == "azure" and jobs.group_of("gcp_prices") == "gcp"
    assert jobs.group_of("purge") == jobs.group_of("records") == jobs.group_of("mail") == "upkeep"


def test_the_hourly_start_queues_one_job_per_workspace():
    queue = Queue()
    assert jobs.enqueue("https://sqs/jobs", queue) == queue.sent
    assert {"aws", "kubernetes", "ai", "saas", "upkeep"} <= set(queue.sent) and len(queue.sent) == len(set(queue.sent))


def test_a_queued_job_runs_only_its_own_workspace(monkeypatch, tmp_path):
    monkeypatch.setattr(lake, "refresh", lambda: 1 / 0)  # an AWS step that fails
    monkeypatch.setenv("COSTLENS_WORKER_CONFIG", '{"sources": []}')
    result = jobs.run(str(tmp_path / "jobs.sqlite"), "upkeep")
    assert set(result["done"]) == {"purge", "mail", "records", "restore_drill"} and result["failed"] == {}


def test_the_monthly_restore_drill_restores_compares_and_removes_only_its_scratch_table():
    import sqlite3
    from datetime import datetime, timezone
    from costlens import drill
    from costlens.store import SCHEMA

    class Db:
        def __init__(self):
            self.calls, self.status = [], "CREATING"
        def restore_table_to_point_in_time(self, **kw):
            self.calls.append(("restore", kw["TargetTableName"]))
        def describe_table(self, TableName):
            return {"Table": {"TableStatus": self.status}}
        def scan(self, TableName, Select, **_):
            return {"Count": 4777 if TableName == "records" else 4770}
        def delete_table(self, TableName):
            self.calls.append(("delete", TableName))

    conn = sqlite3.connect(":memory:")
    conn.executescript(SCHEMA)
    db, now = Db(), datetime(2026, 12, 29, tzinfo=timezone.utc)
    assert drill.step(conn, "records", db, now)["state"] == "restoring"
    assert drill.step(conn, "records", db, now)["state"] == "restoring"  # still being restored: wait
    db.status = "ACTIVE"
    assert drill.step(conn, "records", db, now)["state"] == "passed"
    assert db.calls == [("restore", "records-drill"), ("delete", "records-drill")]
    assert drill.step(conn, "records", db, now)["state"] == "passed"  # once a month
