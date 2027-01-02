"""Takes one question from the queue, answers it as the Ask tab would, and posts the reply.

The door (server.py) only checks the sender and puts the question on the queue, because Teams and Slack want their own reply
within seconds and an answer can take longer. Here the asker is found, their scope set exactly as a signed-in request sets it, the answer built
(chat/answer.py) and sent. Chat only reads: nothing is bought, changed or approved from a message.

Settings: COSTLENS_CHAT_QUEUE is the queue's address. Without it (a local run) a question is answered in the same process.
"""
from __future__ import annotations

import json
import logging
import os
import re
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

from .. import clouds
from ..workflow import access as workflow_access
from ..workflow import workspace_access
from . import access, answer, slack, teams

log = logging.getLogger("costlens.chat")
NAMES = workspace_access.NAMES
HELP = ("Ask me about your cloud cost in plain words, for example the ones below. I answer from the same bill as CostLens, "
        "and I only read: nothing is bought or changed from chat.")
STARTERS = ("What did we spend yesterday?", "Cost by service this month", "What changed in the last 7 days?")
DOORS = {"teams": teams, "slack": slack}  # each has settings() and a Connector with deliver(), typing() and email()
_CONNECTOR = {}


def note(text: str, follow_ups=()) -> dict:
    """An answer with words only: a greeting, a refusal, or how to connect."""
    return {"status": "note", "sentence": text, "follow_ups": list(follow_ups)}


def site() -> str:
    first = os.environ.get("COSTLENS_ALLOWED_HOSTS", "").split(",")[0].strip()
    return "https://" + first if first else ""


def enqueue(asked: dict, db: str, sqs=None) -> None:
    """Hand a checked question to the worker: onto the queue, or in a thread of this process when there is no queue (a local run)."""
    queue = os.environ.get("COSTLENS_CHAT_QUEUE")
    if not queue:
        threading.Thread(target=handle, args=(db, asked), daemon=True).start()
        return
    if sqs is None:
        import boto3
        sqs = boto3.client("sqs")
    sqs.send_message(QueueUrl=queue, MessageBody=json.dumps(asked))


def connector(platform: str):
    if platform not in _CONNECTOR:
        _CONNECTOR[platform] = DOORS[platform].Connector(DOORS[platform].settings())
    return _CONNECTOR[platform]


def _ai_facts():
    """60 days of the current cloud's AI bill, read as the AI providers page reads it; None where the live site is not there to read it."""
    from .. import cloud_app
    return cloud_app.ai_cost_facts(60) if cloud_app.enabled() else None


def _currency(cloud: str):
    from .. import cloud_app
    if cloud == "azure":
        return cloud_app.azure_currency()
    return cloud_app.gcp_currency() if cloud == "gcp" and cloud_app.enabled() else None


def _command(text: str) -> tuple[str, tuple[str, ...]] | None:
    """"connect", "connect aws azure" or "disconnect", typed in a channel by an administrator."""
    found = re.fullmatch(r"(connect|disconnect)((?:\s+(?:aws|azure|gcp|google cloud))*)", text.lower().strip(" .!"))
    if not found:
        return None
    return found.group(1), tuple(c for c in access.CLOUDS if c in found.group(2).replace("google cloud", "gcp").split())


def respond(conn, asked: dict, send, email_of, listed=None) -> tuple[str, str, str]:
    """Answer one question. Returns (what happened, the CostLens user it was answered as, the cloud). `send(found)` posts the reply."""
    from ..agent.orchestrator import Orchestrator
    from ..query import virtual_tags
    platform, tenant, place = asked["platform"], asked["tenant"], asked["place"]
    def say(text, follow_ups=(), status="said"):
        send(note(text, follow_ups))
        return status, "", ""

    def known():
        return access.person(conn, platform, tenant, asked["person"], asked["person_name"], email_of, listed or access.people)
    if asked.get("hello"):
        return say(HELP if asked["kind"] == "personal" else HELP + " In a channel, mention me: @CostLens cost by service this month.", STARTERS, "hello")
    text = asked["text"]
    if asked["kind"] == "personal":
        person = known()
        if not person:
            return say("I could not find a CostLens sign-in for your work email. Ask a CostLens administrator to add you on the People page, then ask me again.", status="unknown_person")
        context = access.context(person)
        may = access.allowed(conn, context)
        if not may:
            return say("Your CostLens access is limited in a way chat cannot apply yet, so I give no answer here. Please use CostLens itself.", status="limited")
    else:
        command = _command(text)
        if command:
            person = known()
            if not person:
                return say("Only a CostLens administrator or approver can connect or disconnect a channel, and I do not know you in CostLens.", status="refused")
            try:
                if command[0] == "disconnect":
                    gone = access.disconnect_channel(conn, platform, tenant, place, person)
                    Orchestrator(conn).audit.record("chat.channel_disconnected", {"platform": platform, "channel": place, "user": person["sub"], "was_connected": gone})
                    return say("This channel is no longer connected to CostLens." if gone else "This channel was not connected.", status="disconnected")
                chosen = access.connect_channel(conn, platform, tenant, place, asked.get("place_name") or "", command[1], person, access.allowed(conn, access.context(person)))
            except PermissionError as exc:
                return say(str(exc), status="refused")
            Orchestrator(conn).audit.record("chat.channel_connected", {"platform": platform, "channel": place, "user": person["sub"], "workspaces": list(chosen)})
            return say(f"This channel is now connected to {', '.join(NAMES[c] for c in chosen)}. Anyone here can ask me about that cost; everyone in the channel sees the answers.",
                       STARTERS, "connected")
        may = access.channel(conn, platform, tenant, place)
        if may is None:
            return say("This channel is not connected to CostLens yet. A CostLens administrator can connect it by writing: @CostLens connect "
                       "(or, for other clouds: @CostLens connect aws azure gcp).", status="not_connected")
        context = access.channel_context(platform, place)
    if not text or text.lower().strip(" ?!.") in ("help", "hi", "hello", "hey"):
        return say(HELP, STARTERS, "help")
    thread = access.recall(conn, platform, asked["thread"])
    cloud = access.cloud_for(text, may, thread["cloud"])
    if cloud is None:
        return say(f"{'This channel is' if asked['kind'] != 'personal' else 'You are'} connected to {', '.join(NAMES[c] for c in may)} only, so I cannot answer about another cloud here.",
                   status="outside_scope")
    tokens = (clouds.CLOUD.set(cloud), workflow_access.CURRENT.set(context), virtual_tags.CURRENT.set(virtual_tags.load(conn)))
    try:
        with clouds.bill(_currency(cloud)):
            found = answer.answer(Orchestrator(conn), text, context.user_id, cloud, site(),
                                  thread["previous"] if thread["cloud"] == cloud else None, thread["conversation_id"] if thread["cloud"] == cloud else None, ai_facts=_ai_facts)
    finally:
        virtual_tags.CURRENT.reset(tokens[2])
        workflow_access.CURRENT.reset(tokens[1])
        clouds.CLOUD.reset(tokens[0])
    send(found)
    if found.get("query") or found.get("conversation_id"):
        access.remember(conn, platform, asked["thread"], cloud, found.get("query") or (thread["previous"] if thread["cloud"] == cloud else None), found.get("conversation_id"))
    return found["status"], context.user_id, cloud


def handle(db: str, asked: dict, connection=None) -> str:
    """One question from the queue. Never answers the same message twice, and always says something, also when it fails."""
    from ..agent.orchestrator import Orchestrator
    from ..cloud_app import CloudUnavailable
    from ..store import connect
    platform = asked.get("platform") if isinstance(asked, dict) else None
    if platform not in DOORS or DOORS[platform].settings() is None:
        return "ignored"
    reply = connection or connector(platform)
    conn = connect(db)
    try:
        if not access.begin(conn, platform, asked["activity"], asked["tenant"], asked["place"], asked["kind"], asked["person"]):
            return "seen"
        if access.over_limit(conn, platform):
            reply.deliver(asked, note("CostLens has answered as many chat questions as it may today. Please ask in CostLens itself, or again tomorrow."))
            access.finish(conn, platform, asked["activity"], "limit")
            return "limit"
        conn.commit()
        getattr(conn, "flush", lambda: None)()  # the question is recorded before the slow part, so a second delivery is turned away
        reply.typing(asked)
        send = lambda found: reply.deliver(asked, found)  # noqa: E731
        try:
            status, user, cloud = respond(conn, asked, send, lambda: reply.email(asked))
        except CloudUnavailable as exc:
            status, user, cloud = "unavailable", "", ""
            send(note(str(exc)))
        except Exception as exc:  # noqa: BLE001 - the person is told; the log has the cause
            log.error("chat answer failed: %s: %s", type(exc).__name__, str(exc)[:300])
            status, user, cloud = "failed", "", ""
            send(note("I could not answer that just now. Please try again, or ask in CostLens itself."))
        access.finish(conn, platform, asked["activity"], status, user, cloud)
        Orchestrator(conn).audit.record("chat.asked", {"platform": platform, "kind": asked["kind"], "place": asked["place"], "person": asked["person"],
                                                       "user": user, "cloud": cloud, "status": status})
        return status
    finally:
        conn.close()


def serve(db: str, port: int) -> None:
    """The queue's side of the Lambda Web Adapter: each event is one batch of questions."""
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def reply(self, status, value):
            body = json.dumps(value, default=str).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):
            self.reply(200 if self.path == "/healthz" else 404, {"status": "ok"})

        def do_POST(self):
            raw = self.rfile.read(min(1_000_000, int(self.headers.get("Content-Length") or 0)))
            if self.path != "/events":
                return self.reply(404, {})
            try:
                records = json.loads(raw or b"{}").get("Records") or []
            except (ValueError, AttributeError):
                records = []
            done = []
            for record in records:
                try:
                    asked = json.loads(record.get("body") or "{}")
                except (ValueError, AttributeError):
                    continue
                try:
                    done.append(handle(db, asked))
                except Exception as exc:  # noqa: BLE001 - the reply itself could not be sent: the queue tries once more
                    log.error("chat question not handled: %s: %s", type(exc).__name__, str(exc)[:300])
                    return self.reply(500, {"error": type(exc).__name__})
            self.reply(200, {"handled": done})
    HTTPServer(("127.0.0.1", port), Handler).serve_forever()
