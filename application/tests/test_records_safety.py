"""What people wrote must never be lost: the shrink guard, the second copy in DynamoDB and putting back records a bad save removed."""
import json
import sqlite3
import zlib

import pytest

from costlens import jobs, records, recovery, shared_store
from costlens.store import SCHEMA, transaction
from costlens.workflow.storage import migrate
from tests.test_serverless import S3, pin, titles


class Failed(Exception):
    def __init__(self, code):
        self.response = {"Error": {"Code": code}}


class Dynamo:
    """A DynamoDB table with the conditions the second copy uses."""
    def __init__(self):
        self.items = {}

    def put_item(self, TableName, Item, ConditionExpression=None, ExpressionAttributeValues=None):
        key = (Item["pk"]["S"], Item["sk"]["S"])
        old = self.items.get(key)
        if old and "s" in old and int(old["s"]["N"]) > int(ExpressionAttributeValues[":s"]["N"]):
            raise Failed("ConditionalCheckFailedException")
        self.items[key] = Item

    def update_item(self, TableName, Key, UpdateExpression, ConditionExpression, ExpressionAttributeNames, ExpressionAttributeValues):
        key = (Key["pk"]["S"], Key["sk"]["S"])
        old = self.items.get(key)
        if not old or int(old["s"]["N"]) > int(ExpressionAttributeValues[":s"]["N"]):
            raise Failed("ConditionalCheckFailedException")
        old.update({"d": ExpressionAttributeValues[":t"], "s": ExpressionAttributeValues[":s"], "at": ExpressionAttributeValues[":at"],
                    "why": ExpressionAttributeValues[":why"]})

    def get_item(self, TableName, Key, ConsistentRead=False):
        found = self.items.get((Key["pk"]["S"], Key["sk"]["S"]))
        return {"Item": found} if found else {}

    def query(self, TableName, KeyConditionExpression, ExpressionAttributeValues, ProjectionExpression=None, ExclusiveStartKey=None):
        pk = ExpressionAttributeValues[":p"]["S"]
        return {"Items": [v for (p, _), v in sorted(self.items.items()) if p == pk]}

    def kept(self, table):
        return {sk: (json.loads(zlib.decompress(v["row"]["B"])), v["d"]["BOOL"]) for (p, sk), v in self.items.items() if p == f"default#{table}"}


@pytest.fixture()
def shared(tmp_path, monkeypatch):
    s3, db = S3(), Dynamo()
    monkeypatch.setattr(records, "_MIRROR", records.Mirror("records", db))
    monkeypatch.setenv("COSTLENS_RECORDS_TABLE", "records")
    state = shared_store.SharedState("s3://state-bucket/app/costlens.sqlite", s3)
    return s3, db, lambda name="app": shared_store.connect(tmp_path / f"{name}.sqlite", state)


def test_a_save_that_lost_records_nobody_deleted_is_refused(shared, capsys):
    s3, _, open_state = shared
    conn = open_state()
    for n in range(6):
        pin(conn, f"dashboard {n}")
    conn.flush()
    saved = s3.objects["app/costlens.sqlite"]
    sqlite3.Connection.execute(conn, "DELETE FROM pins")  # what a different file looks like: the records are simply not there
    pin(conn, "new")
    with pytest.raises(shared_store.Shrinking):
        conn.flush()
    assert s3.objects["app/costlens.sqlite"] == saved and '"StateShrinkRefused"' in capsys.readouterr().out
    assert len(titles(open_state())) == 6


def test_deleting_on_purpose_is_saved(shared):
    s3, _, open_state = shared
    conn = open_state()
    for n in range(6):
        pin(conn, f"dashboard {n}")
    conn.flush()
    conn.execute("DELETE FROM pins WHERE id > 0")
    conn.flush()
    assert titles(conn) == []


def test_seeing_a_shrunk_copy_raises_the_alarm(tmp_path, capsys):
    s3 = S3()
    one, two = (shared_store.SharedState("s3://state-bucket/app/costlens.sqlite", s3) for _ in range(2))
    a = shared_store.connect(tmp_path / "a.sqlite", one)
    for n in range(6):
        pin(a, f"d{n}")
    a.flush()
    b = shared_store.connect(tmp_path / "b.sqlite", two)
    empty = sqlite3.connect(":memory:")
    empty.executescript(SCHEMA)
    migrate(empty)
    s3.objects["app/costlens.sqlite"] = empty.serialize()  # someone else saved a nearly empty copy
    capsys.readouterr()
    two.refresh(b)
    assert '"StateShrinkSeen"' in capsys.readouterr().out


def test_every_saved_record_is_copied_and_a_delete_keeps_the_row(shared):
    _, db, open_state = shared
    conn = open_state()
    pin(conn, "kept")
    conn.flush()
    ((sk, (row, dead)),) = db.kept("pins").items()
    assert row["title"] == "kept" and not dead
    conn.execute("DELETE FROM pins WHERE title = 'kept'")
    conn.flush()
    row, dead = db.kept("pins")[sk]
    assert row["title"] == "kept" and dead  # marked, never removed


def test_an_older_save_never_overwrites_a_newer_copy():
    db = Dynamo()
    copy = records.Mirror("records", db)
    conn = sqlite3.connect(":memory:")
    conn.executescript(SCHEMA)
    conn.execute("INSERT INTO pins(id, title, query_json, created_at) VALUES (1, 'new', '{}', 'now')")
    copy.sync(conn, ["pins"], seq=5)
    conn.execute("UPDATE pins SET title = 'old'")
    records.Mirror("records", db).sync(conn, ["pins"], seq=4)
    assert [r["title"] for r, _ in db.kept("pins").values()] == ["new"]


def test_a_record_the_state_lost_is_put_back_from_the_second_copy_an_hour_later(shared, capsys):
    _, db, open_state = shared
    conn = open_state()
    pin(conn, "a")
    pin(conn, "b")
    conn.flush()
    sqlite3.Connection.execute(conn, "DELETE FROM pins WHERE title = 'b'")  # lost: no delete was asked for or mirrored
    first = records.reconcile(conn)
    assert first["missing"] == 1 and first["healed"] == 0 and '"RecordsMissing": 1' in capsys.readouterr().out  # alarmed at once
    assert sorted((r["title"], d) for r, d in db.kept("pins").values()) == [("a", False), ("b", False)]  # never marked deleted
    second = records.reconcile(conn)  # an hour later it is still missing: it comes back
    assert second["healed"] == 1 and sorted(titles(conn)) == ["a", "b"]


def test_a_record_deleted_on_purpose_is_never_put_back(shared):
    _, _, open_state = shared
    conn = open_state()
    pin(conn, "a")
    pin(conn, "b")
    conn.flush()
    conn.execute("DELETE FROM pins WHERE title = 'b'")
    conn.flush()
    records.reconcile(conn)
    assert records.reconcile(conn)["healed"] == 0 and titles(conn) == ["a"]


def test_every_lost_record_can_be_put_back_at_once(shared):
    _, _, open_state = shared
    conn = open_state()
    for n in range(3):
        pin(conn, f"p{n}")
    conn.flush()
    sqlite3.Connection.execute(conn, "DELETE FROM pins")
    assert records.restore_all(conn, apply=False) == {"applied": False, "missing": {"pins": 3}}
    assert records.restore_all(conn, apply=True)["back"] == 3 and len(titles(conn)) == 3


def _copy(*dashboards):
    conn = sqlite3.connect(":memory:")
    conn.executescript(SCHEMA)
    migrate(conn)
    for id_, title in dashboards:
        conn.execute("INSERT INTO dashboards(id, owner, title, spec_json, shared, created_at, updated_at) VALUES (?, 'u', ?, '{}', 0, 't', 't')", (id_, title))
    return conn


def test_only_the_records_a_bad_save_removed_come_back_and_newer_ones_stay(tmp_path):
    good = _copy((1, "costs by team"), (2, "ai spend"), (3, "gp2 volumes"))
    bad = _copy()
    target = sqlite3.connect(tmp_path / "now.sqlite", isolation_level=None)
    target.executescript(SCHEMA)
    migrate(target)
    target.execute("INSERT INTO dashboards(id, owner, title, spec_json, shared, created_at, updated_at) VALUES (1, 'u', 'made today', '{}', 0, 't', 't')")
    target.execute("INSERT INTO dashboards(id, owner, title, spec_json, shared, created_at, updated_at) VALUES (3, 'u', 'gp2 volumes', '{}', 0, 't', 't')")
    lost = recovery.victims(good, bad)
    dry = recovery.merge(target, [lost], apply=False)
    assert dry["tables"]["dashboards"] == {"back": 1, "new_id": 1, "already_there": 1, "examples": ["ai spend"]}
    assert target.execute("SELECT COUNT(*) FROM dashboards").fetchone()[0] == 2  # a dry run writes nothing
    recovery.merge(target, [lost], apply=True)
    assert sorted(r[0] for r in target.execute("SELECT title FROM dashboards")) == ["ai spend", "costs by team", "gp2 volumes", "made today"]


def test_a_record_deleted_before_the_shrink_stays_deleted():
    good, bad = _copy((2, "kept")), _copy()
    assert [r["title"] for r in recovery.victims(good, bad)["dashboards"]] == ["kept"]  # dashboard 1 was deleted earlier: not a victim


def test_maintenance_takes_only_version_ids():
    with pytest.raises(ValueError):
        jobs.maintenance("x.sqlite", {"maintenance": "recover", "versions": [["../../etc", "b"]]})
    with pytest.raises(ValueError):
        jobs.maintenance("x.sqlite", {"maintenance": "drop everything"})


def test_recovery_puts_parents_first_and_skips_what_no_longer_fits(tmp_path):
    good = _copy()
    good.execute("INSERT INTO conversations(id, user_id, title, created_at, updated_at) VALUES ('c1', 'u', 'Why is my bill higher', 't', 't')")
    good.execute("INSERT INTO conversation_messages(conversation_id, role, text, created_at) VALUES ('c1', 'user', 'why?', 't')")
    lost = recovery.victims(good, _copy())
    assert list(lost) == ["conversation_messages", "conversations"]  # found in name order; they must be put back the other way round
    target = sqlite3.connect(tmp_path / "now.sqlite", isolation_level=None)
    target.execute("PRAGMA foreign_keys = ON")
    target.executescript(SCHEMA)
    migrate(target)
    done = recovery.merge(target, [lost], apply=True)
    assert done["skipped"] == {} and target.execute("SELECT COUNT(*) FROM conversation_messages").fetchone()[0] == 1


def test_a_savepoint_rollback_stays_inside_the_shared_transaction(shared):
    s3, _, open_state = shared
    conn = open_state()
    with transaction(conn):
        pin(conn, "kept")
        conn.execute("SAVEPOINT one")
        pin(conn, "undone")
        conn.execute("ROLLBACK TO one")
        conn.execute("RELEASE one")
    assert titles(open_state()) == ["kept"] and s3.puts == 1


def test_a_new_id_never_takes_the_id_of_another_lost_record(tmp_path):
    """Seen live on 29 December 2026: a record put back under a new id took id 48, and the lost record 48 was then silently ignored."""
    good = _copy((1, "old one"), (2, "old two"))
    target = sqlite3.connect(tmp_path / "now.sqlite", isolation_level=None)
    target.executescript(SCHEMA)
    migrate(target)
    target.execute("INSERT INTO dashboards(id, owner, title, spec_json, shared, created_at, updated_at) VALUES (1, 'u', 'made today', '{}', 0, 't', 't')")
    lost = recovery.victims(good, _copy())
    lost["dashboards"].sort(key=lambda r: r["id"])  # the record needing a new id comes first
    done = recovery.merge(target, [lost], apply=True)
    assert done["skipped"] == {} and sorted(r[0] for r in target.execute("SELECT title FROM dashboards")) == ["made today", "old one", "old two"]


def test_sample_rows_of_vendors_with_no_key_are_cleared_and_real_ones_stay(tmp_path, monkeypatch):
    from costlens.store import connect
    monkeypatch.setenv("COSTLENS_SAAS_ELASTIC_KEY", '{"key": "x"}')
    path = tmp_path / "app.sqlite"
    conn = connect(path)
    for vendor in ("elastic", "datadog"):
        conn.execute("INSERT INTO saas_vendors (vendor, name, source) VALUES (?, ?, 'api')", (vendor, vendor))
    conn.close()
    dry = jobs.clear_sample(str(path), apply=False)
    assert dry == {"applied": False, "rows": {"saas_vendors": {"datadog": 1}}}
    jobs.clear_sample(str(path), apply=True)
    assert [r[0] for r in connect(path).execute("SELECT vendor FROM saas_vendors")] == ["elastic"]
