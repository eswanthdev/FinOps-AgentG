"""Ask conversations in their own table: the same behaviour as in the state file, and a move that loses no message."""
import sqlite3

import pytest

from costlens.agent import conversation_table, session
from costlens.store import SCHEMA


class Failed(Exception):
    def __init__(self, code):
        self.response = {"Error": {"Code": code}}


class Dynamo:
    def __init__(self):
        self.items = {}

    def put_item(self, TableName, Item):
        self.items[(Item["pk"]["S"], Item["sk"]["S"])] = dict(Item)

    def get_item(self, TableName, Key, ConsistentRead=False):
        found = self.items.get((Key["pk"]["S"], Key["sk"]["S"]))
        return {"Item": found} if found else {}

    def update_item(self, TableName, Key, UpdateExpression, ExpressionAttributeValues, ConditionExpression=None):
        key = (Key["pk"]["S"], Key["sk"]["S"])
        if ConditionExpression and key not in self.items:
            raise Failed("ConditionalCheckFailedException")
        self.items.setdefault(key, {"pk": Key["pk"], "sk": Key["sk"]}).update({"updated_at": ExpressionAttributeValues[":u"], "expires": ExpressionAttributeValues[":e"]})

    def query(self, TableName, KeyConditionExpression, ExpressionAttributeValues, ScanIndexForward=True, Limit=None, ProjectionExpression=None, ExclusiveStartKey=None):
        pk, prefix = ExpressionAttributeValues[":p"]["S"], next((v["S"] for k, v in ExpressionAttributeValues.items() if k != ":p"), "")
        found = sorted((v for (p, s), v in self.items.items() if p == pk and s.startswith(prefix)), key=lambda i: i["sk"]["S"], reverse=not ScanIndexForward)
        return {"Items": found[:Limit] if Limit else found}

    def batch_write_item(self, RequestItems):
        for requests in RequestItems.values():
            for r in requests:
                self.items.pop((r["DeleteRequest"]["Key"]["pk"]["S"], r["DeleteRequest"]["Key"]["sk"]["S"]), None)
        return {}


@pytest.fixture()
def chats(monkeypatch):
    db = Dynamo()
    monkeypatch.setenv("COSTLENS_CONVERSATIONS_TABLE", "chats")
    monkeypatch.setattr(conversation_table, "_TABLE", conversation_table.Table("chats", db))
    conn = sqlite3.connect(":memory:", isolation_level=None)
    conn.row_factory = sqlite3.Row
    conn.executescript(SCHEMA)
    return db, conn


def test_a_conversation_lives_in_the_table_and_not_in_the_state(chats):
    db, conn = chats
    c = session.ensure_conversation(conn, "ana", None, "Why is my bill higher?")
    session.add_message(conn, c, "user", "Why is my bill higher?", user_id="ana")
    session.add_message(conn, c, "assistant", "EC2 grew in us-east-1.", user_id="ana")
    session.add_message(conn, c, "user", "And storage?", user_id="ana")
    assert conn.execute("SELECT COUNT(*) FROM conversations").fetchone()[0] == 0
    assert session.ensure_conversation(conn, "ana", c, "again") == c
    assert [t["role"] for t in session.history(conn, "ana", c)] == ["user", "assistant"]  # the open question is left out
    assert [m["text"] for m in session.get_conversation(conn, "ana", c)["messages"]][-1] == "And storage?"
    assert [x["id"] for x in session.list_conversations(conn, "ana")] == [c]
    assert session.get_conversation(conn, "ben", c) is None and session.history(conn, "ben", c) == []  # never another person's
    assert session.delete_conversation(conn, "ana", c) and not db.items


def test_moving_conversations_out_of_the_state_keeps_every_message(chats):
    db, conn = chats
    conn.execute("INSERT INTO conversations VALUES ('c1', 'ana', 'Bill', '2026-12-20T10:00:00+00:00', '2026-12-20T10:05:00+00:00')")
    for n, (role, text) in enumerate([("user", "why?"), ("assistant", "EC2."), ("user", "storage?")], 1):
        conn.execute("INSERT INTO conversation_messages (id, conversation_id, role, text, created_at) VALUES (?, 'c1', ?, ?, '2026-12-20T10:00:00+00:00')", (n, role, text))
    assert conversation_table.move(conn, conversation_table.table(), apply=False) == {"applied": False, "conversations": 1, "messages": 3}
    assert conversation_table.move(conn, conversation_table.table(), apply=True)["messages"] == 3
    assert conn.execute("SELECT COUNT(*) FROM conversation_messages").fetchone()[0] == 0
    assert [m["text"] for m in conversation_table.table().messages("c1")] == ["why?", "EC2.", "storage?"]
    assert conversation_table.table().header("ana", "c1")["updated_at"] == "2026-12-20T10:05:00+00:00"
