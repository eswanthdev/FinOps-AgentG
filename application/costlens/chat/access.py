"""Who is asking in chat, which channel is connected to what, and the record of every question.

A person in chat is the CostLens person with the same work email. The chat service gives the sender's email (it is never typed),
the bot takes messages from one tenant only, and the match is made against the sign-in service's people. Their role and
workspaces are read again at every question, so someone whose sign-in was stopped gets no answer from chat either.

A direct message is answered with that person's own access. A channel is answered with the channel's scope: the workspaces an
administrator connected it to, never the asker's wider access, because everyone in the channel reads the answer.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import time
from datetime import datetime, timedelta, timezone

from ..workflow import access as workflow_access
from ..workflow import workspace_access

CLOUDS = ("aws", "azure", "gcp")  # the workspaces Ask answers in; Kubernetes, AI providers and SaaS have pages of their own
DAILY = 300  # questions a day for each chat service, unless COSTLENS_CHAT_DAILY says otherwise
RETRY_AFTER = 240  # seconds: a question still "working" after this was cut off, and the queue may try it once more
KEEP_DAYS = 90
_PEOPLE = {"at": 0.0, "found": []}


def now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def people() -> list[dict]:
    """Everyone in the sign-in service with their role, kept a minute. Without a sign-in service (a local run) there is one person."""
    from ..workflow import users
    if not users.available():
        return [{"sub": "local", "email": os.environ.get("COSTLENS_LOCAL_EMAIL", "").lower(), "role": "administrator", "enabled": True}]
    if time.time() - _PEOPLE["at"] > 60:
        _PEOPLE.update(at=time.time(), found=users.listing(users.client(), users.pool()))
    return _PEOPLE["found"]


def _usable(found: dict | None) -> dict | None:
    return found if found and found.get("enabled") and found.get("role") in workflow_access.ROLES and found.get("sub") else None


def person(conn, platform: str, tenant: str, key: str, name: str, email_of, listed=people) -> dict | None:
    """The CostLens person behind a chat sender, or None. `email_of()` asks the chat service for the sender's email, once."""
    known = conn.execute("SELECT user_id FROM chat_people WHERE platform=? AND tenant=? AND person=?", (platform, tenant, key)).fetchone()
    everyone = listed()
    if known:
        return _usable(next((p for p in everyone if p["sub"] == known[0]), None))
    email = str(email_of() or "").strip().lower()
    if not re.fullmatch(r"[^@\s]{1,64}@[^@\s]{1,190}", email):
        return None
    found = _usable(next((p for p in everyone if p.get("email", "").lower() == email), None))
    if found:
        conn.execute("INSERT OR REPLACE INTO chat_people(platform, tenant, person, user_id, email, name, linked_at) VALUES (?,?,?,?,?,?,?)",
                     (platform, tenant, key, found["sub"], email, name[:120], now()))
    return found


def context(found: dict):
    """The access of a CostLens person asking in a direct message: the same as when they are signed in."""
    return workflow_access.for_person(found["sub"], found["role"])


def channel_context(platform: str, key: str):
    """A connected channel reads as a viewer of its own. It has no memories and no saved conversations of any person."""
    return workflow_access.AccessContext("chat-" + hashlib.sha256(f"{platform}|{key}".encode()).hexdigest()[:32],
                                         os.environ.get("COSTLENS_WORKSPACE_ID", "customer"), "viewer", unrestricted=True)


def clouds_of(workspaces) -> tuple[str, ...]:
    return tuple(c for c in CLOUDS if c in workspaces)


def channel(conn, platform: str, tenant: str, key: str) -> tuple[str, ...] | None:
    """The clouds a channel is connected to, or None when nobody connected it."""
    row = conn.execute("SELECT workspaces FROM chat_channels WHERE platform=? AND tenant=? AND channel=?", (platform, tenant, key)).fetchone()
    return clouds_of(row[0].split(",")) if row else None


def connect_channel(conn, platform: str, tenant: str, key: str, name: str, wanted, by: dict, may: tuple[str, ...]) -> tuple[str, ...]:
    """An administrator connects a channel to clouds they may open themselves. Returns what it is connected to."""
    if "admin" not in workflow_access.ROLES[by["role"]]:
        raise PermissionError("Only a CostLens administrator or approver can connect a channel.")
    chosen = clouds_of(wanted) or may[:1]
    if not chosen or any(c not in may for c in chosen):
        raise PermissionError("You can connect a channel only to workspaces you may open yourself.")
    conn.execute("INSERT OR REPLACE INTO chat_channels(platform, tenant, channel, name, workspaces, connected_by, connected_at) VALUES (?,?,?,?,?,?,?)",
                 (platform, tenant, key, name[:120], ",".join(chosen), by["sub"], now()))
    return chosen


def disconnect_channel(conn, platform: str, tenant: str, key: str, by: dict) -> bool:
    if "admin" not in workflow_access.ROLES[by["role"]]:
        raise PermissionError("Only a CostLens administrator or approver can disconnect a channel.")
    return conn.execute("DELETE FROM chat_channels WHERE platform=? AND tenant=? AND channel=?", (platform, tenant, key)).rowcount > 0


def allowed(conn, found_context) -> tuple[str, ...]:
    """The clouds a person may ask about: their workspaces. A role limited to some accounts gets none; chat cannot apply that limit yet."""
    if not found_context.unrestricted or found_context.teams:
        return ()
    return clouds_of(workspace_access.allowed(conn, found_context))


def cloud_for(question: str, may: tuple[str, ...], last: str = "") -> str | None:
    """The cloud a question is about: the one it names, else the one this thread was about, else the first the asker may open.
    None when it names a cloud the asker may not open."""
    text = question.lower()
    named = ("azure" if re.search(r"\bazure\b", text) else "gcp" if re.search(r"\bgcp\b|google cloud", text)
             else "aws" if re.search(r"\baws\b|\bamazon\b", text) else "")
    if named:
        return named if named in may else None
    return last if last in may else may[0] if may else None


def begin(conn, platform: str, activity: str, tenant: str, place: str, kind: str, who: str) -> bool:
    """Record a question once. False when this message was already taken, so the queue sending it twice gives one answer."""
    moment = now()
    done = conn.execute("INSERT OR IGNORE INTO chat_questions(platform, activity, tenant, place, kind, person, status, created_at) VALUES (?,?,?,?,?,?,?,?)",
                        (platform, activity, tenant, place, kind, who, "working", moment)).rowcount
    if done:
        old = (datetime.now(timezone.utc) - timedelta(days=KEEP_DAYS)).isoformat(timespec="seconds")
        conn.execute("DELETE FROM chat_questions WHERE created_at < ?", (old,))
        conn.execute("DELETE FROM chat_threads WHERE updated_at < ?", (old,))
        return True
    cut = (datetime.now(timezone.utc) - timedelta(seconds=RETRY_AFTER)).isoformat(timespec="seconds")
    return conn.execute("UPDATE chat_questions SET created_at=? WHERE platform=? AND activity=? AND status='working' AND created_at < ?",
                        (moment, platform, activity, cut)).rowcount > 0


def finish(conn, platform: str, activity: str, status: str, user_id: str = "", cloud: str = "") -> None:
    conn.execute("UPDATE chat_questions SET status=?, user_id=?, cloud=? WHERE platform=? AND activity=?", (status[:40], user_id, cloud, platform, activity))


def over_limit(conn, platform: str) -> bool:
    limit = int(os.environ.get("COSTLENS_CHAT_DAILY") or DAILY)
    day = datetime.now(timezone.utc).date().isoformat()
    return conn.execute("SELECT count(*) FROM chat_questions WHERE platform=? AND created_at >= ?", (platform, day)).fetchone()[0] > limit


def recall(conn, platform: str, thread: str) -> dict:
    """What this thread last showed, so "only production" or "by account" changes the same view."""
    row = conn.execute("SELECT cloud, previous_json, conversation_id FROM chat_threads WHERE platform=? AND thread=?", (platform, thread)).fetchone()
    if not row:
        return {"cloud": "", "previous": None, "conversation_id": None}
    try:
        previous = json.loads(row[1]) or None
    except ValueError:
        previous = None
    return {"cloud": row[0], "previous": previous if isinstance(previous, dict) else None, "conversation_id": row[2] or None}


def remember(conn, platform: str, thread: str, cloud: str, query: dict | None, conversation_id: str | None) -> None:
    conn.execute("INSERT OR REPLACE INTO chat_threads(platform, thread, cloud, previous_json, conversation_id, updated_at) VALUES (?,?,?,?,?,?)",
                 (platform, thread, cloud, json.dumps(query or None), conversation_id or "", now()))
