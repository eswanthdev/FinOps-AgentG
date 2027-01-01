"""Microsoft Teams: check that a message really comes from Microsoft, read it, draw the answer as a card, and send the reply.

No SDK: the Bot Connector is plain HTTPS and JSON (learn.microsoft.com/azure/bot-service/rest-api/bot-framework-rest-connector-authentication).
Every message carries a token signed by the Bot Connector; it is checked in full before anything is read: signature, issuer,
audience (this bot), time, the service address it names, and that the signing key is endorsed for Teams. Messages from any tenant
but the configured one are dropped.

Settings: COSTLENS_TEAMS='{"app_id": "...", "tenant_id": "..."}' switches the door on. COSTLENS_TEAMS_SECRET names the Secrets
Manager secret with the bot's client_secret; only the function that answers reads it.
"""
from __future__ import annotations

import json
import os
import re
import time
from html import unescape
from urllib.parse import quote, urlencode, urlparse
from urllib.request import Request, urlopen

ISSUER = "https://api.botframework.com"
KEYS_URL = "https://login.botframework.com/v1/.well-known/keys"
MAX_BODY = 256 * 1024
CARD_TYPE = "application/vnd.microsoft.card.adaptive"
_GUID = re.compile(r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}")
_ID = re.compile(r"[\x21-\x7e]{1,400}")
_KEYS = {"at": 0.0, "keys": {}}
_SECRET = {}
STARTERS = ("What did we spend yesterday?", "Cost by service this month", "What changed in the last 7 days?")


def settings() -> dict | None:
    """The bot this copy answers as, or None when Teams is switched off."""
    try:
        found = json.loads(os.environ.get("COSTLENS_TEAMS") or "null")
    except ValueError:
        return None
    if not isinstance(found, dict) or not _GUID.fullmatch(str(found.get("app_id", ""))) or not _GUID.fullmatch(str(found.get("tenant_id", ""))):
        return None
    return {"app_id": found["app_id"].lower(), "tenant_id": found["tenant_id"].lower()}


def service_address(value) -> str:
    """Microsoft's own address for replies, with a closing slash. Anything else is refused, so a reply never goes elsewhere."""
    parts = urlparse(str(value or ""))
    host = (parts.hostname or "").lower()
    if parts.scheme != "https" or parts.port not in (None, 443) or parts.username or not (
            host == "smba.trafficmanager.net" or host.endswith((".botframework.com", ".teams.microsoft.com", ".teams.microsoft.us"))):
        raise PermissionError("This is not a Microsoft Teams service address.")
    return f"https://{host}{parts.path.rstrip('/')}/"


def _keys(kid, fetch=None):
    """The Bot Connector's signing keys, read again at most once a minute and at least once a day."""
    if kid not in _KEYS["keys"] or time.time() - _KEYS["at"] > 86400:
        if time.time() - _KEYS["at"] > 60:
            import jwt
            if fetch:
                data = fetch()
            else:
                with urlopen(KEYS_URL, timeout=4) as response:
                    data = json.loads(response.read(262144))
            _KEYS.update(at=time.time(), keys={k["kid"]: (jwt.PyJWK(k).key, tuple(k.get("endorsements") or ())) for k in data["keys"] if k.get("kid")})
    return _KEYS["keys"][kid]


def verify(authorization: str, activity: dict, app_id: str, fetch=None) -> dict:
    """The token's claims when the request is from the Bot Connector for this bot and this activity, else PermissionError."""
    import jwt
    try:
        scheme, _, token = str(authorization or "").partition(" ")
        if scheme != "Bearer" or not token or len(token) > 8192:
            raise ValueError("no token")
        header = jwt.get_unverified_header(token)
        if header.get("alg") != "RS256":
            raise ValueError("unexpected algorithm")
        key, endorsed = _keys(header["kid"], fetch)
        claims = jwt.decode(token, key, algorithms=["RS256"], audience=app_id, issuer=ISSUER, leeway=300, options={"require": ["exp", "aud", "iss"]})
        named = claims.get("serviceurl") or claims.get("serviceUrl")
        if not named or service_address(named) != service_address(activity.get("serviceUrl")):
            raise ValueError("unexpected service address")
        if activity.get("channelId") != "msteams" or "msteams" not in endorsed:
            raise ValueError("not a Teams message")
        return claims
    except (ValueError, KeyError, TypeError, jwt.PyJWTError, OSError) as exc:
        raise PermissionError("This request is not from Microsoft Teams for this bot.") from exc


def _text(activity: dict) -> str:
    """What the person typed: the bot's own @mention, other tags and extra spaces removed."""
    text = str(activity.get("text") or "")
    for entity in activity.get("entities") or []:
        if isinstance(entity, dict) and entity.get("type") == "mention" and isinstance(entity.get("text"), str):
            text = text.replace(entity["text"], " ")
    text = unescape(re.sub(r"<[^>]{0,200}>", " ", text))
    return " ".join(text.split())[:500]


def read(activity: dict, tenant_id: str) -> dict | None:
    """The question in a Teams activity, with only what answering it needs. None for anything that is not a person's message from
    the configured tenant (and for the bot being added, which gets a greeting: kind "hello")."""
    if not isinstance(activity, dict) or activity.get("channelId") != "msteams":
        return None
    sender, talk, data = (activity.get(k) if isinstance(activity.get(k), dict) else {} for k in ("from", "conversation", "channelData"))
    tenant = str((data.get("tenant") or {}).get("id") or talk.get("tenantId") or "").lower()
    if tenant != tenant_id or not _ID.fullmatch(str(talk.get("id") or "")) or not _ID.fullmatch(str(activity.get("id") or "")):
        return None
    kind = {"personal": "personal", "channel": "channel", "groupChat": "group"}.get(talk.get("conversationType") or "personal")
    if kind is None:
        return None
    where = data.get("channel") if isinstance(data.get("channel"), dict) else {}
    place = str(where.get("id") or data.get("teamsChannelId") or "") if kind == "channel" else talk["id"].split(";")[0]
    if not _ID.fullmatch(place):
        return None
    base = {"platform": "teams", "tenant": tenant, "kind": kind, "place": place, "place_name": str(where.get("name") or talk.get("name") or "")[:120],
            "thread": talk["id"], "activity": activity["id"], "service": service_address(activity.get("serviceUrl")),
            "person": "", "person_id": "", "person_name": "", "text": ""}
    bot = str((activity.get("recipient") or {}).get("id") or "")
    if activity.get("type") in ("conversationUpdate", "installationUpdate"):
        added = activity.get("action") == "add" or any(isinstance(m, dict) and m.get("id") == bot for m in activity.get("membersAdded") or [])
        return {**base, "hello": True} if added and bot else None
    if activity.get("type") != "message" or not _GUID.fullmatch(str(sender.get("aadObjectId") or "")) or not _ID.fullmatch(str(sender.get("id") or "")):
        return None
    return {**base, "person": sender["aadObjectId"].lower(), "person_id": sender["id"], "person_name": str(sender.get("name") or "")[:120], "text": _text(activity)}


# ------------------------------------------------------------------ the card
def _block(text: str, **more) -> dict:
    return {"type": "TextBlock", "text": text, "wrap": True, **more}


def _facts(title: str, rows: list[dict]) -> list[dict]:
    if not rows:
        return []
    return [_block(title, weight="Bolder", spacing="Medium"),
            {"type": "FactSet", "facts": [{"title": r["name"], "value": " · ".join(v for v in (r["value"], r.get("share")) if v)} for r in rows]}]


def _picture(chart: dict | None) -> list[dict]:
    """Teams draws the chart itself. Its coordinates are the engine's cents as units of the currency; they are drawn, never read as money."""
    if not chart:
        return []
    units = lambda cents: round(cents / 100, 2)  # noqa: E731 - a position on an axis; every amount shown as text is the engine's own string
    if chart["kind"] == "line":
        return [{"type": "Chart.Line", "title": chart["title"], "yAxisTitle": chart["axis"], "fallback": "drop", "spacing": "Medium",
                 "data": [{"legend": s["name"], "values": [{"x": x, "y": units(c)} for x, c in zip(chart["x"], s["cents"])]} for s in chart["series"]]}]
    return [{"type": "Chart.VerticalBar", "title": chart["title"], "yAxisTitle": chart["axis"], "fallback": "drop", "spacing": "Medium",
             "data": [{"x": x, "y": units(c)} for x, c in zip(chart["x"], chart["series"][0]["cents"])]}]


def _actions(found: dict) -> list[dict]:
    actions = [{"type": "Action.OpenUrl", "title": "Open in CostLens", "url": found["link"]}] if found.get("link") else []
    # a suggested question is sent back as if the person typed it, so it is answered under the same rules as any question
    return actions + [{"type": "Action.Submit", "title": s[:60], "data": {"msteams": {"type": "messageBack", "text": s, "displayText": s}}}
                      for s in (found.get("follow_ups") or [])[:3]]


def card(found: dict) -> dict:
    """An answer as an Adaptive Card: a sentence, a number, a chart, the top lines, what moved, and the way into CostLens."""
    body = []
    if found.get("title"):
        body.append(_block(found["title"], weight="Bolder", size="Medium"))
    number = found.get("number")
    if number:
        change = [{"type": "Column", "width": "stretch", "verticalContentAlignment": "Bottom", "items": [
            _block(number["change"] + (f" vs {number['compared']}" if number.get("compared") else ""), isSubtle=not number.get("direction"),
                   color={"up": "Attention", "down": "Good"}.get(number.get("direction"), "Default"))]}] if number.get("change") else []
        body.append({"type": "ColumnSet", "columns": [{"type": "Column", "width": "auto", "items": [_block(number["value"], size="ExtraLarge", weight="Bolder")]}, *change]})
        if number.get("label"):
            body.append(_block(number["label"], isSubtle=True, spacing="None"))
    if found.get("sentence"):
        body.append(_block(found["sentence"]))
    body += _picture(found.get("chart")) + _facts("Largest", found.get("rows") or []) + _facts("What moved", found.get("moved") or [])
    small = ([f"Bill data through {found['as_of']}."] if found.get("as_of") else []) + list(found.get("notes") or [])
    if small:
        body.append(_block(" ".join(small), isSubtle=True, size="Small", spacing="Medium"))
    return {"type": "AdaptiveCard", "$schema": "http://adaptivecards.io/schemas/adaptive-card.json", "version": "1.5",
            "body": body or [_block("I have no answer to that.")], "actions": _actions(found)}


def note(text: str, follow_ups=(), link: str = "") -> dict:
    """A card with words only: a greeting, a refusal, or how to connect."""
    return card({"sentence": text, "follow_ups": list(follow_ups), "link": link})


def message(found_card: dict, summary: str = "") -> dict:
    return {"type": "message", "summary": summary[:150] or "CostLens", "attachments": [{"contentType": CARD_TYPE, "content": found_card}]}


# ------------------------------------------------------------------ the reply
def _secret() -> str:
    if "value" not in _SECRET:
        import boto3
        raw = boto3.client("secretsmanager").get_secret_value(SecretId=os.environ["COSTLENS_TEAMS_SECRET"])["SecretString"]
        try:
            _SECRET["value"] = json.loads(raw)["client_secret"]
        except (ValueError, KeyError, TypeError):
            _SECRET["value"] = raw.strip()
    return _SECRET["value"]


def _http(method: str, url: str, token: str | None = None, body: dict | None = None, form: dict | None = None) -> dict:
    data = json.dumps(body).encode() if body is not None else urlencode(form).encode() if form is not None else None
    headers = {"Content-Type": "application/json" if body is not None else "application/x-www-form-urlencoded"} if data else {}
    if token:
        headers["Authorization"] = "Bearer " + token
    with urlopen(Request(url, data=data, method=method, headers=headers), timeout=15) as response:  # noqa: S310 - Microsoft's own addresses only
        raw = response.read(1_000_000)
    return json.loads(raw) if raw.strip() else {}


class Connector:
    """Replies through the Bot Connector as this bot. `http` and `secret` can be replaced in tests."""
    def __init__(self, config: dict, http=_http, secret=_secret):
        self.config, self.http, self.secret = config, http, secret
        self._value, self._until = "", 0.0

    def token(self) -> str:
        if time.time() > self._until:
            got = self.http("POST", f"https://login.microsoftonline.com/{self.config['tenant_id']}/oauth2/v2.0/token", form={
                "grant_type": "client_credentials", "client_id": self.config["app_id"], "client_secret": self.secret(),
                "scope": "https://api.botframework.com/.default"})
            self._value, self._until = got["access_token"], time.time() + max(60, int(got.get("expires_in", 3600)) - 300)
        return self._value

    def send(self, asked: dict, activity: dict) -> dict:
        """Post into the conversation the question came from. A channel thread's id names the thread, so the reply lands in it."""
        return self.http("POST", f"{service_address(asked['service'])}v3/conversations/{quote(asked['thread'], safe='')}/activities", self.token(), body=activity)

    def typing(self, asked: dict) -> None:
        try:
            self.send(asked, {"type": "typing"})
        except Exception:  # noqa: BLE001 - only a courtesy; the answer follows either way
            pass

    def email(self, asked: dict) -> str:
        """The sender's email as Microsoft holds it, from the conversation's member list."""
        base = asked["thread"].split(";")[0]
        member = self.http("GET", f"{service_address(asked['service'])}v3/conversations/{quote(base, safe='')}/members/{quote(asked['person_id'], safe='')}", self.token())
        return str(member.get("email") or member.get("userPrincipalName") or "")
