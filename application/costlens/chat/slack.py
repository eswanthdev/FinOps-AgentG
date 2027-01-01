"""Slack: check that a request really comes from Slack, read it, draw the answer as blocks, and send the reply.

No SDK: Slack's Events API and Web API are plain HTTPS. Every request is signed with the app's signing secret
(docs.slack.dev/authentication/verifying-requests-from-slack): HMAC-SHA256 over "v0:<timestamp>:<raw body>", compared in
constant time, and refused when it is more than five minutes old. Events from any workspace or app but the configured ones
are dropped.

Settings: COSTLENS_SLACK='{"team_id": "T...", "app_id": "A..."}' switches the two doors on. COSTLENS_SLACK_SIGNING_SECRET names
the secret with the signing secret (the web function reads it to check requests). COSTLENS_SLACK_SECRET names the secret with
the bot token; only the function that answers reads it.
"""
from __future__ import annotations

import hashlib
import hmac
import json
import logging
import os
import re
import time
from html import unescape
from urllib.parse import urlencode
from urllib.request import Request, urlopen

log = logging.getLogger("costlens.chat")
MAX_BODY = 256 * 1024
WINDOW = 300  # seconds a signed request stays valid
_TEAM, _APP = re.compile(r"T[A-Z0-9]{6,20}"), re.compile(r"A[A-Z0-9]{6,20}")
_ID = re.compile(r"[A-Z0-9]{6,24}")
_TS = re.compile(r"\d{6,12}\.\d{1,9}")
_SECRETS = {}


def settings() -> dict | None:
    """The Slack app this copy answers as, or None when Slack is switched off."""
    try:
        found = json.loads(os.environ.get("COSTLENS_SLACK") or "null")
    except ValueError:
        return None
    if not isinstance(found, dict) or not _TEAM.fullmatch(str(found.get("team_id", ""))) or not _APP.fullmatch(str(found.get("app_id", ""))):
        return None
    return {"team_id": found["team_id"], "app_id": found["app_id"]}


def _secret(variable: str, key: str) -> str:
    """A secret's value, read once. The secret is JSON with `key`, or the bare value."""
    if variable not in _SECRETS:
        import boto3
        raw = boto3.client("secretsmanager").get_secret_value(SecretId=os.environ[variable])["SecretString"]
        try:
            _SECRETS[variable] = json.loads(raw)[key]
        except (ValueError, KeyError, TypeError):
            _SECRETS[variable] = raw.strip()
    return _SECRETS[variable]


def signing_secret() -> str:
    return _secret("COSTLENS_SLACK_SIGNING_SECRET", "signing_secret")


def bot_token() -> str:
    return _secret("COSTLENS_SLACK_SECRET", "bot_token")


def verify(timestamp: str, signature: str, raw: bytes, secret: str, now: float | None = None) -> None:
    """Passes only for a request Slack signed within the last five minutes. Raises PermissionError otherwise."""
    try:
        age = abs((now if now is not None else time.time()) - int(timestamp))
    except (TypeError, ValueError):
        age = WINDOW + 1
    expected = "v0=" + hmac.new(secret.encode(), b"v0:" + str(timestamp).encode() + b":" + raw, hashlib.sha256).hexdigest()
    if not secret or age > WINDOW or not hmac.compare_digest(expected.encode(), str(signature or "").encode()):
        raise PermissionError("This request is not from Slack for this app.")


def _text(text) -> str:
    """What the person typed: mentions removed, links reduced to their words, Slack's escapes undone."""
    text = re.sub(r"<@[A-Z0-9]+(\|[^>]*)?>", " ", str(text or ""))
    text = re.sub(r"<[^>|]{1,400}\|([^>]{0,200})>", r"\1", text)
    text = re.sub(r"<(?:https?://|mailto:)([^>]{1,400})>", r"\1", text)
    return " ".join(unescape(text).split())[:500]


def _asked(config: dict, team, app, channel, channel_type, user, text, ts, thread_ts, activity) -> dict | None:
    if team != config["team_id"] or app != config["app_id"] or not all(_ID.fullmatch(str(v or "")) for v in (channel, user)) or not _TS.fullmatch(str(ts or "")):
        return None
    if thread_ts is not None and not _TS.fullmatch(str(thread_ts)):
        return None
    kind = "personal" if channel_type == "im" else "group" if channel_type == "mpim" else "channel"
    root = thread_ts or (None if kind == "personal" else ts)  # in a channel every answer is a thread under the question
    return {"platform": "slack", "tenant": team, "kind": kind, "place": channel, "place_name": "", "thread": f"{channel}:{root}" if root else channel,
            "activity": str(activity)[:120], "service": "", "person": user, "person_id": user, "person_name": "", "text": _text(text),
            "reply_in": root or ""}


def read(body: dict, config: dict) -> dict | None:
    """The question in an Events API delivery: a direct message to the app, or a mention of it. None for anything else,
    including the app's own messages, edits, and events from another workspace or app."""
    if not isinstance(body, dict) or body.get("type") != "event_callback" or not isinstance(body.get("event"), dict):
        return None
    event = body["event"]
    if event.get("bot_id") or event.get("subtype") or event.get("type") not in ("app_mention", "message"):
        return None
    channel_type = event.get("channel_type") or ("channel" if event["type"] == "app_mention" else "")
    if event["type"] == "message" and channel_type != "im":  # in channels only a mention is a question
        return None
    return _asked(config, body.get("team_id"), body.get("api_app_id"), event.get("channel"), channel_type, event.get("user"), event.get("text"),
                  event.get("ts"), event.get("thread_ts"), body.get("event_id") or "")


def read_action(payload: dict, config: dict) -> dict | None:
    """A suggested question someone clicked. It is answered as if that person had typed it, under the same rules."""
    if not isinstance(payload, dict) or payload.get("type") != "block_actions":
        return None
    action = next((a for a in payload.get("actions") or [] if isinstance(a, dict) and str(a.get("action_id", "")).startswith("ask_")), None)
    if not action or not str(action.get("value") or "").strip():
        return None
    where, box = payload.get("channel") or {}, payload.get("container") or {}
    message = payload.get("message") or {}
    ts = box.get("message_ts") or message.get("ts")
    channel_type = "im" if str(where.get("id", "")).startswith("D") else "channel"
    return _asked(config, (payload.get("team") or {}).get("id"), payload.get("api_app_id"), where.get("id"), channel_type, (payload.get("user") or {}).get("id"),
                  action["value"], ts, box.get("thread_ts") or message.get("thread_ts"), f"act-{action.get('action_ts') or payload.get('trigger_id') or ''}")


# ------------------------------------------------------------------ the message
def _safe(text) -> str:
    """Text that Slack shows as written: its three control characters escaped, so a service's name can never make a link or a mention."""
    return str(text or "").replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def _section(text: str) -> dict:
    return {"type": "section", "text": {"type": "mrkdwn", "text": text[:2900]}}


def _lines(title: str, rows: list[dict]) -> list[dict]:
    if not rows:
        return []
    return [_section(f"*{title}*\n" + "\n".join(f"• {_safe(r['name'])}   {_safe(' · '.join(v for v in (r['value'], r.get('share')) if v))}" for r in rows))]


def blocks(found: dict) -> list[dict]:
    """An answer as Slack blocks: the number, a sentence, the largest lines, what moved, and the way into CostLens. The chart follows as a picture."""
    out = []
    if found.get("title"):
        out.append({"type": "header", "text": {"type": "plain_text", "text": str(found["title"])[:150], "emoji": False}})
    number = found.get("number")
    if number:
        arrow = {"up": "▲ ", "down": "▼ "}.get(number.get("direction"), "")
        change = f"   {arrow}{_safe(number['change'])}" + (f" vs {_safe(number['compared'])}" if number.get("compared") else "") if number.get("change") else ""
        out.append(_section(f"*{_safe(number['value'])}*{change}" + (f"\n_{_safe(number['label'])}_" if number.get("label") else "")))
    if found.get("sentence"):
        out.append(_section(_safe(found["sentence"])))
    out += _lines("Largest", found.get("rows") or []) + _lines("What moved", found.get("moved") or [])
    small = ([f"Bill data through {found['as_of']}."] if found.get("as_of") else []) + list(found.get("notes") or [])
    if small:
        out.append({"type": "context", "elements": [{"type": "mrkdwn", "text": _safe(" ".join(small))[:2900]}]})
    buttons = [{"type": "button", "action_id": "open", "text": {"type": "plain_text", "text": "Open in CostLens", "emoji": False}, "url": found["link"]}] if found.get("link") else []
    buttons += [{"type": "button", "action_id": f"ask_{i}", "text": {"type": "plain_text", "text": s[:75], "emoji": False}, "value": s[:500]}
                for i, s in enumerate((found.get("follow_ups") or [])[:3])]
    if buttons:
        out.append({"type": "actions", "elements": buttons})
    return out or [_section("I have no answer to that.")]


# ------------------------------------------------------------------ the reply
def _http(method: str, url: str, token: str | None = None, form: dict | None = None, body: dict | None = None, raw: bytes | None = None) -> dict:
    data = raw if raw is not None else json.dumps(body).encode() if body is not None else urlencode(form or {}).encode()
    headers = {"Content-Type": "application/octet-stream" if raw is not None else "application/json; charset=utf-8" if body is not None else "application/x-www-form-urlencoded"}
    if token:
        headers["Authorization"] = "Bearer " + token
    with urlopen(Request(url, data=data, method=method, headers=headers), timeout=15) as response:  # noqa: S310 - Slack's own addresses only
        answer = response.read(1_000_000)
    try:
        return json.loads(answer)
    except ValueError:
        return {"ok": True}


class Connector:
    """Replies through Slack's Web API as the app's bot. `http` and `token` can be replaced in tests."""
    API = "https://slack.com/api/"

    def __init__(self, config: dict, http=_http, token=bot_token):
        self.config, self.http, self.token = config, http, token

    def call(self, method: str, form: dict | None = None, body: dict | None = None) -> dict:
        got = self.http("POST", self.API + method, self.token(), form=form, body=body)
        if not got.get("ok"):
            raise OSError(f"Slack refused {method}: {str(got.get('error'))[:80]}")
        return got

    def typing(self, asked: dict) -> None:
        """Slack shows no "typing" for a bot; the answer itself is the first sign."""

    def email(self, asked: dict) -> str:
        """The sender's email as Slack holds it."""
        profile = (self.call("users.info", form={"user": asked["person_id"]}).get("user") or {}).get("profile") or {}
        return str(profile.get("email") or "")

    def deliver(self, asked: dict, found: dict) -> None:
        """Post the answer where the question was asked, in its thread, then the chart as a picture in the same thread."""
        from . import chart
        thread = {"thread_ts": asked["reply_in"]} if asked.get("reply_in") else {}
        summary = str(found.get("sentence") or found.get("title") or "CostLens")[:300]
        self.call("chat.postMessage", body={"channel": asked["place"], "text": summary, "blocks": blocks(found), "unfurl_links": False, **thread})
        picture = chart.png(found.get("chart"))
        if not picture:
            return
        try:
            slot = self.call("files.getUploadURLExternal", form={"filename": "costlens-chart.png", "length": len(picture)})
            if not str(slot.get("upload_url", "")).startswith("https://files.slack.com/"):
                raise OSError("unexpected upload address")
            self.http("POST", slot["upload_url"], None, raw=picture)
            self.call("files.completeUploadExternal", form={"files": json.dumps([{"id": slot["file_id"], "title": str(found.get("title") or "Chart")[:80]}]),
                                                            "channel_id": asked["place"], **thread})
        except Exception as exc:  # noqa: BLE001 - the numbers are already posted; a missing picture is not a failed answer
            log.warning("chart not posted to Slack: %s: %s", type(exc).__name__, str(exc)[:200])
