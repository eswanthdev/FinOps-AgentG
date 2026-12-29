"""Ask conversations in their own DynamoDB table, out of the state file.

Asking is the most frequent write in CostLens. Kept in the state file, every question and answer rewrote the whole file and
competed with saves of decisions and policies. Here each message is one item, written on its own:

  * a conversation:  pk "<tenant>#u#<user>", sk "c#<conversation id>"  (title, created_at, updated_at)
  * a message:       pk "<tenant>#c#<conversation id>", sk "m#<nanoseconds>"  (role, text, run_id, created_at)

Items expire by themselves (DynamoDB TTL on "expires"): a conversation the chat retention after its last message, a message three
times that after it was written, so an active conversation keeps its older turns. Which workspace a conversation belongs to stays
in the state (cloud_items), where the other kinds are kept. Enabled by COSTLENS_CONVERSATIONS_TABLE.
"""
from __future__ import annotations

import os
import time
from datetime import datetime, timezone

DAY = 86400


def enabled() -> bool:
    return bool(os.environ.get("COSTLENS_CONVERSATIONS_TABLE", "").strip())


def _tenant() -> str:
    return os.environ.get("COSTLENS_TENANT", "default").strip() or "default"


def _days() -> int:
    from .session import DEFAULT_RETENTION_DAYS
    return int(os.environ.get("COSTLENS_CHAT_RETENTION_DAYS", DEFAULT_RETENTION_DAYS))


def _epoch(iso: str) -> int:
    return int(datetime.fromisoformat(iso.replace("Z", "+00:00")).replace(tzinfo=timezone.utc).timestamp()) if iso else int(time.time())


class Table:
    def __init__(self, name: str | None = None, client=None):
        self.name = name or os.environ["COSTLENS_CONVERSATIONS_TABLE"].strip()
        if client is None:
            import boto3
            from botocore.config import Config
            client = boto3.client("dynamodb", config=Config(connect_timeout=3, read_timeout=10, retries={"max_attempts": 4, "mode": "adaptive"}))
        self.db = client

    def _user(self, user_id):
        return {"S": f"{_tenant()}#u#{user_id}"}

    def _chat(self, conversation_id):
        return {"S": f"{_tenant()}#c#{conversation_id}"}

    def _query(self, **request):
        start = None
        while True:
            if start:
                request["ExclusiveStartKey"] = start
            page = self.db.query(TableName=self.name, **request)
            yield from page.get("Items", [])
            start = page.get("LastEvaluatedKey")
            if not start or request.get("Limit"):
                return

    # conversations
    def header(self, user_id: str, conversation_id: str) -> dict | None:
        item = self.db.get_item(TableName=self.name, Key={"pk": self._user(user_id), "sk": {"S": f"c#{conversation_id}"}}, ConsistentRead=True).get("Item")
        return _header(item) if item else None

    def create(self, user_id: str, conversation_id: str, title: str, now: str) -> None:
        self.db.put_item(TableName=self.name, Item={"pk": self._user(user_id), "sk": {"S": f"c#{conversation_id}"}, "title": {"S": title},
                                                    "created_at": {"S": now}, "updated_at": {"S": now}, "expires": {"N": str(_epoch(now) + _days() * DAY)}})

    def add(self, user_id: str | None, conversation_id: str, role: str, text: str, run_id, now: str, ns: int | None = None) -> None:
        item = {"pk": self._chat(conversation_id), "sk": {"S": f"m#{ns or time.time_ns():020d}"}, "role": {"S": role}, "text": {"S": text},
                "created_at": {"S": now}, "expires": {"N": str(_epoch(now) + 3 * _days() * DAY)}}
        if run_id is not None:
            item["run_id"] = {"N": str(run_id)}
        self.db.put_item(TableName=self.name, Item=item)
        if user_id:
            self.db.update_item(TableName=self.name, Key={"pk": self._user(user_id), "sk": {"S": f"c#{conversation_id}"}},
                                UpdateExpression="SET updated_at = :u, expires = :e", ConditionExpression="attribute_exists(pk)",
                                ExpressionAttributeValues={":u": {"S": now}, ":e": {"N": str(_epoch(now) + _days() * DAY)}})

    def listing(self, user_id: str, limit: int = 400) -> list[dict]:
        found = [_header(i) for i in self._query(KeyConditionExpression="pk = :p AND begins_with(sk, :c)",
                                                  ExpressionAttributeValues={":p": self._user(user_id), ":c": {"S": "c#"}})]
        found.sort(key=lambda c: (c["updated_at"], c["id"]), reverse=True)
        return found[:limit]

    def messages(self, conversation_id: str, newest: int | None = None) -> list[dict]:
        request = {"KeyConditionExpression": "pk = :p AND begins_with(sk, :m)", "ExpressionAttributeValues": {":p": self._chat(conversation_id), ":m": {"S": "m#"}}}
        if newest:
            request.update(ScanIndexForward=False, Limit=newest)
        rows = [{"role": i["role"]["S"], "text": i["text"]["S"], "run_id": int(i["run_id"]["N"]) if "run_id" in i else None,
                 "created_at": i["created_at"]["S"]} for i in self._query(**request)]
        return list(reversed(rows)) if newest else rows

    def delete(self, user_id: str, conversation_id: str) -> bool:
        if not self.header(user_id, conversation_id):
            return False
        keys = [{"pk": i["pk"], "sk": i["sk"]} for i in self._query(KeyConditionExpression="pk = :p", ExpressionAttributeValues={":p": self._chat(conversation_id)},
                                                                     ProjectionExpression="pk, sk")]
        keys.append({"pk": self._user(user_id), "sk": {"S": f"c#{conversation_id}"}})
        for start in range(0, len(keys), 25):
            pending = {self.name: [{"DeleteRequest": {"Key": k}} for k in keys[start:start + 25]]}
            for _ in range(5):
                left = self.db.batch_write_item(RequestItems=pending).get("UnprocessedItems") or {}
                if not left:
                    break
                pending = left
                time.sleep(0.2)
        return True


def _header(item: dict) -> dict:
    return {"id": item["sk"]["S"][2:], "title": item["title"]["S"], "created_at": item["created_at"]["S"], "updated_at": item["updated_at"]["S"]}


_TABLE = None


def table() -> Table | None:
    global _TABLE
    if not enabled():
        return None
    if _TABLE is None:
        _TABLE = Table()
    return _TABLE


def move(conn, target: Table, apply: bool) -> dict:
    """Operator: copy the conversations still in the state file into the table, check them, then remove them from the state."""
    chats = [dict(r) for r in conn.execute("SELECT id, user_id, title, created_at, updated_at FROM conversations")]
    messages = conn.execute("SELECT COUNT(*) FROM conversation_messages").fetchone()[0]
    if not apply:
        return {"applied": False, "conversations": len(chats), "messages": messages}
    moved = 0
    for c in chats:
        target.create(c["user_id"], c["id"], c["title"], c["created_at"])
        for m in conn.execute("SELECT id, role, text, run_id, created_at FROM conversation_messages WHERE conversation_id = ? ORDER BY id", (c["id"],)):
            target.add(None, c["id"], m["role"], m["text"], m["run_id"], m["created_at"], ns=_epoch(m["created_at"]) * 1_000_000_000 + m["id"] % 1_000_000_000)
            moved += 1
        target.db.update_item(TableName=target.name, Key={"pk": target._user(c["user_id"]), "sk": {"S": f"c#{c['id']}"}},
                              UpdateExpression="SET updated_at = :u, expires = :e",
                              ExpressionAttributeValues={":u": {"S": c["updated_at"]}, ":e": {"N": str(_epoch(c["updated_at"]) + _days() * DAY)}})
    checked = sum(len(target.messages(c["id"])) for c in chats)
    if checked < moved:
        return {"applied": False, "error": f"only {checked} of {moved} messages were found in the table; nothing was removed from the state"}
    from ..store import transaction
    with transaction(conn):
        conn.execute("DELETE FROM conversation_messages")
        conn.execute("DELETE FROM conversations")
    return {"applied": True, "conversations": len(chats), "messages": moved}
