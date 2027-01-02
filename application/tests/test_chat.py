"""Ask in Teams: the shared answer, the token check, who may ask, channel scope, the card and the door."""
import base64
import http.client
import json
import threading
import time

import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa

from costlens.agent.orchestrator import Orchestrator
from costlens.chat import access, answer, teams, worker

APP, TENANT = "11111111-2222-3333-4444-555555555555", "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee"
SERVICE = "https://smba.trafficmanager.net/emea/"
ADA = {"sub": "sub-ada", "email": "ada@example.com", "role": "administrator", "enabled": True}
VIC = {"sub": "sub-vic", "email": "vic@example.com", "role": "viewer", "enabled": True}
OLD = {"sub": "sub-old", "email": "old@example.com", "role": "viewer", "enabled": False}
PEOPLE = lambda: [ADA, VIC, OLD]  # noqa: E731


@pytest.fixture
def db(fresh_conn):
    """Eleven days of a small bill ending yesterday, so "last 7 days" has data whatever day the tests run."""
    from datetime import date, timedelta
    today = date.today()
    days = [(today - timedelta(days=back)) for back in range(14, 0, -1)]
    months = sorted({d.strftime("%Y-%m") for d in days})
    for number, month in enumerate(months, 1):
        through = max(d for d in days if d.strftime("%Y-%m") == month).isoformat()
        fresh_conn.execute("INSERT INTO deliveries (id, source_uri, export_name, billing_period, execution_id, export_timestamp, fingerprint, status, data_through, ingested_at) "
                           "VALUES (?, 'test', 'test', ?, ?, ?, ?, 'active', ?, ?)",
                           (number, month, f"e{number}", today.isoformat() + "T00:00:00Z", f"f{number}", through, today.isoformat() + "T00:00:00Z"))
    n = 0
    for back, day in zip(range(14, 0, -1), days):
        for service, usage, kind, dollars in (("AmazonS3", "Requests", "Usage", 5), ("AmazonEC2", "BoxUsage:t3.nano", "Usage", 7 if back > 2 else 19), ("AWSLambda", "Request", "Usage", 17)):
            n += 1
            fresh_conn.execute("""INSERT INTO line_items (delivery_id, billing_period, line_item_id, payer_account_id, account_id, line_item_type, usage_date, service, usage_type,
                operation, resource_id, region, usage_amount, unblended_nanos, on_demand_nanos, amortized_nanos, resource_tags) VALUES (?,?,?,'1','111111111111',?,?,?,?,'','','us-east-1','1',?,0,?,'{}')""",
                               (months.index(day.strftime("%Y-%m")) + 1, day.strftime("%Y-%m"), str(n), kind, day.isoformat(), service, usage, dollars * 10**9, dollars * 10**9))
    fresh_conn.commit()
    return fresh_conn


@pytest.fixture
def teams_on(monkeypatch):
    monkeypatch.setenv("COSTLENS_TEAMS", json.dumps({"app_id": APP, "tenant_id": TENANT}))
    monkeypatch.setenv("COSTLENS_ALLOWED_HOSTS", "costlens.example.com")
    monkeypatch.delenv("COSTLENS_CHAT_QUEUE", raising=False)


def asked(text="cost by service last 7 days", kind="personal", person="99999999-0000-0000-0000-000000000001", activity="act-1", **more):
    place = "19:channel@thread.tacv2" if kind == "channel" else "a:personal-chat"
    return {"platform": "teams", "tenant": TENANT, "kind": kind, "place": place, "place_name": "finops", "thread": place + (";messageid=1" if kind == "channel" else ""),
            "activity": activity, "service": SERVICE, "person": person, "person_id": "29:abc", "person_name": "Ada", "text": text, **more}


def figures(text) -> bool:
    """True when the text holds a money amount."""
    import re
    return bool(re.search(r"[$€₹£]\s?\d", text if isinstance(text, str) else json.dumps(text)))


class Sent(list):
    def __call__(self, found):
        self.append(teams.card(found))

    def text(self):
        return json.dumps(self[-1])


# ---------------------------------------------------------------- the answer
def test_the_answer_is_the_engines_own_words_and_amounts(db):
    found = answer.answer(Orchestrator(db), "cost by service last 7 days", "local", "aws", "https://costlens.example.com")
    assert found["status"] == "ok" and found["title"] == "AWS cost by service"
    assert found["number"]["value"].startswith("$") and found["number"]["value"] in found["sentence"]
    assert [r["name"] for r in found["rows"]][0] == "AWSLambda" and all(r["value"].startswith("$") for r in found["rows"])
    assert found["moved"] and found["moved"][0]["name"] == "AmazonEC2" and found["moved"][0]["value"].startswith("+$")
    assert found["chart"]["kind"] == "line" and len(found["chart"]["series"]) == 3 and all(type(c) is int for s in found["chart"]["series"] for c in s["cents"])
    assert found["link"] == "https://costlens.example.com/?ask=aws&q=cost%20by%20service%20last%207%20days"
    assert len(found["follow_ups"]) <= 3 and found["as_of"]


def test_a_follow_up_changes_the_same_view(db):
    orch = Orchestrator(db)
    first = answer.answer(orch, "cost by service last 7 days", "local", "aws")
    second = answer.answer(orch, "by account", "local", "aws", previous=first["query"], conversation_id=first["conversation_id"])
    assert second["status"] == "ok" and second["query"]["group_by"] == "account" and second["query"]["start"] == first["query"]["start"]
    assert second["number"]["value"] == first["number"]["value"]  # the same money, split another way


def test_what_cannot_be_charted_is_said_in_words_and_never_replaced(db):
    orch = Orchestrator(db)
    missing = answer.answer(orch, "show our carbon emissions", "local", "aws")
    assert missing["status"] == "unavailable" and "not available" in missing["sentence"] and missing["number"] is None and missing["chart"] is None
    assert answer.answer(orch, "what is our forecast", "local", "aws")["status"] == "module"
    long = answer.link("https://x.example.com", "azure", "why did é cost more? " * 40)
    assert len(long) - len("https://x.example.com") <= 200  # sign-in keeps an address of up to 200 characters


# ---------------------------------------------------------------- the token
@pytest.fixture(scope="module")
def signer():
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    public = json.loads(jwt.algorithms.RSAAlgorithm.to_jwk(key.public_key()))
    keys = {"keys": [{**public, "kid": "k1", "endorsements": ["msteams"]}, {**public, "kid": "k2", "endorsements": ["webchat"]}]}

    def sign(kid="k1", **claims):
        body = {"iss": teams.ISSUER, "aud": APP, "exp": int(time.time()) + 600, "nbf": int(time.time()) - 10, "serviceurl": SERVICE, **claims}
        return "Bearer " + jwt.encode({k: v for k, v in body.items() if v is not None}, key, algorithm="RS256", headers={"kid": kid})
    return sign, lambda: keys


def test_only_the_bot_connectors_own_token_for_this_bot_and_this_message_passes(signer, monkeypatch):
    sign, keys = signer
    monkeypatch.setattr(teams, "_KEYS", {"at": 0.0, "keys": {}})
    activity = {"channelId": "msteams", "serviceUrl": SERVICE}
    assert teams.verify(sign(), activity, APP, keys)["aud"] == APP
    other = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    forged = "Bearer " + jwt.encode({"iss": teams.ISSUER, "aud": APP, "exp": int(time.time()) + 600, "serviceurl": SERVICE}, other, algorithm="RS256", headers={"kid": "k1"})
    for token, message in ((sign(aud="another-bot"), activity), (sign(iss="https://evil.example.com"), activity), (sign(exp=int(time.time()) - 3600), activity),
                           (sign(serviceurl=None), activity), (sign(serviceurl="https://smba.trafficmanager.net/amer/"), activity),
                           (sign(), {**activity, "serviceUrl": "https://evil.example.com/"}), (sign(), {**activity, "channelId": "webchat"}),
                           (sign(kid="k2"), activity), (forged, activity), ("", activity), (sign()[7:], activity), ("Bearer x.y.z", activity)):
        with pytest.raises(PermissionError):
            teams.verify(token, message, APP, keys)


def test_replies_go_to_microsofts_addresses_only():
    assert teams.service_address("https://smba.trafficmanager.net/emea") == SERVICE
    for bad in ("http://smba.trafficmanager.net/emea/", "https://evil.trafficmanager.net/", "https://smba.trafficmanager.net.evil.com/", "https://user@smba.trafficmanager.net/",
                "https://smba.trafficmanager.net:8443/", "", None):
        with pytest.raises(PermissionError):
            teams.service_address(bad)


# ---------------------------------------------------------------- reading a message
def activity(text="<at>CostLens</at> cost by service", kind="channel", tenant=TENANT, **more):
    return {"type": "message", "id": "1700000000001", "channelId": "msteams", "serviceUrl": SERVICE, "text": text,
            "from": {"id": "29:abc", "name": "Ada", "aadObjectId": "99999999-0000-0000-0000-000000000001"}, "recipient": {"id": "28:bot"},
            "conversation": {"id": "19:channel@thread.tacv2;messageid=1700000000000", "conversationType": kind, "tenantId": tenant},
            "channelData": {"tenant": {"id": tenant}, "channel": {"id": "19:channel@thread.tacv2", "name": "finops"}},
            "entities": [{"type": "mention", "text": "<at>CostLens</at>", "mentioned": {"id": "28:bot"}}], **more}


def test_a_message_is_read_without_the_mention_and_only_from_the_configured_tenant():
    found = teams.read(activity(), TENANT)
    assert found["text"] == "cost by service" and found["kind"] == "channel" and found["place"] == "19:channel@thread.tacv2"
    assert found["thread"].endswith(";messageid=1700000000000") and found["person"] == "99999999-0000-0000-0000-000000000001" and found["service"] == SERVICE
    assert teams.read(activity(tenant="ffffffff-bbbb-cccc-dddd-eeeeeeeeeeee"), TENANT) is None
    assert teams.read({**activity(), "from": {"id": "29:abc", "name": "no directory id"}}, TENANT) is None
    assert teams.read({**activity(), "type": "messageReaction"}, TENANT) is None
    personal = teams.read(activity("  what   did we <b>spend</b> &amp; why ", kind="personal"), TENANT)
    assert personal["kind"] == "personal" and personal["text"] == "what did we spend & why" and personal["place"] == "19:channel@thread.tacv2"
    hello = teams.read({**activity(), "type": "installationUpdate", "action": "add"}, TENANT)
    assert hello["hello"] is True and hello["text"] == ""


# ---------------------------------------------------------------- who is asking
def test_a_chat_person_is_the_costlens_person_with_the_same_email_and_is_asked_once(fresh_conn):
    calls = []
    email = lambda: calls.append(1) or "Vic@Example.com"  # noqa: E731
    assert access.person(fresh_conn, "teams", TENANT, "p1", "Vic", email, PEOPLE)["sub"] == "sub-vic"
    assert access.person(fresh_conn, "teams", TENANT, "p1", "Vic", email, PEOPLE)["sub"] == "sub-vic" and len(calls) == 1
    assert access.person(fresh_conn, "teams", TENANT, "p2", "Old", lambda: "old@example.com", PEOPLE) is None  # sign-in stopped
    assert access.person(fresh_conn, "teams", TENANT, "p3", "Eve", lambda: "eve@elsewhere.com", PEOPLE) is None
    assert access.person(fresh_conn, "teams", TENANT, "p4", "Nobody", lambda: "", PEOPLE) is None
    stopped = lambda: [ADA, {**VIC, "enabled": False}]  # noqa: E731
    assert access.person(fresh_conn, "teams", TENANT, "p1", "Vic", email, stopped) is None  # checked again at every question


def test_only_an_administrator_connects_a_channel_and_only_to_what_they_may_open(fresh_conn):
    with pytest.raises(PermissionError):
        access.connect_channel(fresh_conn, "teams", TENANT, "c1", "finops", (), VIC, ("aws",))
    with pytest.raises(PermissionError):
        access.connect_channel(fresh_conn, "teams", TENANT, "c1", "finops", ("azure",), ADA, ("aws",))
    assert access.channel(fresh_conn, "teams", TENANT, "c1") is None
    assert access.connect_channel(fresh_conn, "teams", TENANT, "c1", "finops", (), ADA, ("aws", "azure")) == ("aws",)
    assert access.connect_channel(fresh_conn, "teams", TENANT, "c1", "finops", ("azure", "aws"), ADA, ("aws", "azure")) == ("aws", "azure")
    assert access.channel(fresh_conn, "teams", TENANT, "c1") == ("aws", "azure")
    with pytest.raises(PermissionError):
        access.disconnect_channel(fresh_conn, "teams", TENANT, "c1", VIC)
    assert access.disconnect_channel(fresh_conn, "teams", TENANT, "c1", ADA) and access.channel(fresh_conn, "teams", TENANT, "c1") is None


def test_the_cloud_is_the_one_named_and_never_one_outside_the_scope():
    assert access.cloud_for("cost by service", ("aws", "azure")) == "aws"
    assert access.cloud_for("azure cost by service", ("aws", "azure")) == "azure"
    assert access.cloud_for("by subscription", ("aws", "azure"), last="azure") == "azure"
    assert access.cloud_for("gcp cost", ("aws",)) is None and access.cloud_for("cost", ()) is None


def test_a_message_delivered_twice_is_taken_once(fresh_conn, monkeypatch):
    assert access.begin(fresh_conn, "teams", "a1", TENANT, "p", "personal", "x") is True
    assert access.begin(fresh_conn, "teams", "a1", TENANT, "p", "personal", "x") is False
    monkeypatch.setattr(access, "RETRY_AFTER", -1)  # a question cut off while working may be tried once more
    assert access.begin(fresh_conn, "teams", "a1", TENANT, "p", "personal", "x") is True
    access.finish(fresh_conn, "teams", "a1", "ok", "sub-ada", "aws")
    assert access.begin(fresh_conn, "teams", "a1", TENANT, "p", "personal", "x") is False


# ---------------------------------------------------------------- answering
def test_a_direct_message_is_answered_with_the_persons_own_access(db, teams_on):
    sent = Sent()
    status, user, cloud = worker.respond(db, asked(), sent, lambda: "ada@example.com", PEOPLE)
    assert (status, user, cloud) == ("ok", "sub-ada", "aws")
    card = sent[-1]
    kinds = [b["type"] for b in card["body"]]
    assert card["version"] == "1.5" and "Chart.Line" in kinds and kinds.count("FactSet") == 2 and len(json.dumps(card)) < 28000
    assert card["actions"][0] == {"type": "Action.OpenUrl", "title": "Open in CostLens", "url": "https://costlens.example.com/?ask=aws&q=cost%20by%20service%20last%207%20days"}
    assert all(a["data"]["msteams"]["type"] == "messageBack" for a in card["actions"][1:])
    follow = Sent()
    assert worker.respond(db, asked("by account", activity="act-2"), follow, lambda: "ada@example.com", PEOPLE)[0] == "ok"
    assert "AWS cost by account" in follow.text()  # the thread kept what it showed


def test_someone_unknown_stopped_or_limited_gets_no_figures(db, teams_on, monkeypatch):
    for email, people in (("eve@elsewhere.com", PEOPLE), ("old@example.com", PEOPLE)):
        sent = Sent()
        assert worker.respond(db, asked(person="99999999-0000-0000-0000-0000000000ff"), sent, lambda e=email: e, people)[0] == "unknown_person"
        assert not figures(sent.text()) and "People page" in sent.text()
    monkeypatch.setenv("COSTLENS_ACCESS_POLICY", json.dumps({"sub-vic": {"role": "viewer", "accounts": ["111111111111"]}}))
    sent = Sent()
    assert worker.respond(db, asked(person="99999999-0000-0000-0000-0000000000aa"), sent, lambda: "vic@example.com", PEOPLE)[0] == "limited"
    assert not figures(sent.text())


def test_a_person_without_the_workspace_is_not_answered_about_it(db, teams_on):
    db.execute("INSERT INTO user_workspaces(user_id, workspaces, updated_at, updated_by) VALUES ('sub-vic', 'azure', 'now', 'ada')")
    sent = Sent()
    assert worker.respond(db, asked("aws cost by service", person="99999999-0000-0000-0000-0000000000aa"), sent, lambda: "vic@example.com", PEOPLE)[0] == "outside_scope"
    assert not figures(sent.text()) and "Azure only" in sent.text()


def test_a_channel_answers_only_once_an_administrator_connected_it_and_only_in_its_scope(db, teams_on):
    sent = Sent()
    assert worker.respond(db, asked(kind="channel"), sent, lambda: "vic@example.com", PEOPLE)[0] == "not_connected"
    assert not figures(sent.text()) and "@CostLens connect" in sent.text()
    assert worker.respond(db, asked("connect", kind="channel", person="99999999-0000-0000-0000-0000000000aa"), sent, lambda: "vic@example.com", PEOPLE)[0] == "refused"
    assert worker.respond(db, asked("connect", kind="channel"), sent, lambda: "ada@example.com", PEOPLE)[0] == "connected"
    status, user, cloud = worker.respond(db, asked(kind="channel", person="99999999-0000-0000-0000-0000000000ee"), sent, lambda: "stranger@example.com", PEOPLE)
    assert status == "ok" and cloud == "aws" and user.startswith("chat-") and "Chart.Line" in sent.text()  # anyone in the channel, as the channel
    assert worker.respond(db, asked("azure cost by service", kind="channel"), sent, lambda: "ada@example.com", PEOPLE)[0] == "outside_scope"
    assert worker.respond(db, asked("disconnect", kind="channel"), sent, lambda: "ada@example.com", PEOPLE)[0] == "disconnected"
    assert worker.respond(db, asked(kind="channel"), sent, lambda: "ada@example.com", PEOPLE)[0] == "not_connected"
    events = [r[0] for r in db.execute("SELECT event_type FROM audit_events WHERE event_type LIKE 'chat.%' ORDER BY id")]
    assert events == ["chat.channel_connected", "chat.channel_disconnected"]


class FakeTeams:
    """Stands in for the Bot Connector: keeps what was sent."""
    def __init__(self, email="ada@example.com", fail=False):
        self.sent, self.address, self.fail = [], email, fail

    def deliver(self, asked_, found):
        if self.fail and not self.sent:
            self.sent.append("refused")
            raise OSError("Teams is down")
        self.sent.append(teams.message(teams.card(found)))

    def typing(self, asked_):
        self.sent.append({"type": "typing"})

    def email(self, asked_):
        return self.address


def test_the_worker_answers_once_records_the_question_and_always_says_something(db, teams_on, tmp_path, monkeypatch):
    path = str(tmp_path / "test.sqlite")
    monkeypatch.setattr(access, "people", PEOPLE)
    bot = FakeTeams()
    assert worker.handle(path, asked(), bot) == "ok" and worker.handle(path, asked(), bot) == "seen"
    assert [a["type"] for a in bot.sent] == ["typing", "message"] and bot.sent[1]["attachments"][0]["contentType"] == teams.CARD_TYPE
    row = db.execute("SELECT status, user_id, cloud, kind FROM chat_questions WHERE activity='act-1'").fetchone()
    assert tuple(row) == ("ok", "sub-ada", "aws", "personal")
    detail = json.loads(db.execute("SELECT detail FROM audit_events WHERE event_type='chat.asked'").fetchone()[0])
    assert detail["status"] == "ok" and detail["user"] == "sub-ada" and "text" not in detail  # who and where, never the question's words
    monkeypatch.setattr(worker.answer, "answer", lambda *a, **k: 1 / 0)
    broken = FakeTeams()
    assert worker.handle(path, asked(activity="act-9"), broken) == "failed" and "could not answer" in json.dumps(broken.sent[-1])
    monkeypatch.setenv("COSTLENS_CHAT_DAILY", "1")
    limited = FakeTeams()
    assert worker.handle(path, asked(activity="act-10"), limited) == "limit" and not figures(limited.sent)
    monkeypatch.delenv("COSTLENS_TEAMS")
    assert worker.handle(path, asked(activity="act-11"), FakeTeams()) == "ignored"  # switched off: nothing is read or sent


# ---------------------------------------------------------------- the door
def test_the_door_is_shut_until_teams_is_configured_and_opens_only_to_microsofts_token(tmp_path, signer, monkeypatch):
    from costlens import store
    from costlens.server import serve
    sign, keys = signer
    db_path = str(tmp_path / "door.sqlite")
    store.connect(db_path).close()
    monkeypatch.delenv("COSTLENS_TEAMS", raising=False)
    monkeypatch.setattr(teams, "_KEYS", {"at": time.time(), "keys": {k["kid"]: (jwt.PyJWK(k).key, tuple(k["endorsements"])) for k in keys()["keys"]}})
    queued = []
    monkeypatch.setattr(worker, "enqueue", lambda asked_, db_: queued.append(asked_))
    httpd = serve(db_path, "127.0.0.1", 0)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()

    def post(body, token, kind="application/json"):
        c = http.client.HTTPConnection("127.0.0.1", httpd.server_address[1])
        c.request("POST", "/api/teams/messages", body=json.dumps(body), headers={"Content-Type": kind, "Authorization": token})
        answer_ = c.getresponse()
        return answer_.status, answer_.read()
    try:
        message = {**activity(), "serviceUrl": SERVICE}
        assert post(message, sign())[0] == 404  # switched off
        monkeypatch.setenv("COSTLENS_TEAMS", json.dumps({"app_id": APP, "tenant_id": TENANT}))
        assert post(message, "")[0] == 403 and post(message, sign(aud="another-bot"))[0] == 403 and not queued
        assert post(message, "Bearer " + base64.b64encode(b"nonsense").decode())[0] == 403
        assert post(message, sign())[0] == 200 and len(queued) == 1 and queued[0]["text"] == "cost by service"
        assert set(queued[0]) == {"platform", "tenant", "kind", "place", "place_name", "thread", "activity", "service", "person", "person_id", "person_name", "text"}
        other_tenant = activity(tenant="ffffffff-bbbb-cccc-dddd-eeeeeeeeeeee")
        assert post(other_tenant, sign())[0] == 200 and len(queued) == 1  # accepted from Microsoft, and dropped
    finally:
        httpd.shutdown()
        httpd.server_close()


# ---------------------------------------------------------------- what an administrator installs, and what AWS gets
def test_the_teams_app_package_names_the_bot_and_holds_no_secret():
    import io
    import zipfile
    from costlens.chat import teams_app
    held = zipfile.ZipFile(io.BytesIO(teams_app.package(APP, "costlens.example.com")))
    assert sorted(held.namelist()) == ["color.png", "manifest.json", "outline.png"]
    manifest = json.loads(held.read("manifest.json"))
    assert manifest["id"] == APP and manifest["bots"][0]["botId"] == APP and manifest["bots"][0]["scopes"] == ["personal", "team", "groupChat"]
    assert manifest["validDomains"] == ["costlens.example.com"] and len(manifest["description"]["short"]) <= 80 and "secret" not in json.dumps(manifest).lower()
    assert held.read("color.png")[:8] == b"\x89PNG\r\n\x1a\n" and held.read("color.png")[16:24] == (192).to_bytes(4, "big") * 2
    for bad in (("not-an-id", "costlens.example.com"), (APP, "https://costlens.example.com"), (APP, "")):
        with pytest.raises(ValueError):
            teams_app.manifest(*bad)


def test_nothing_for_chat_exists_in_aws_until_a_door_is_switched_on_and_the_chat_function_only_reads():
    import pathlib
    import re
    text = (pathlib.Path(__file__).resolve().parents[2] / "infrastructure/us-east-1/costlens-app.yaml").read_text()
    for name in ("TeamsAppId", "TeamsTenantId", "SlackTeamId", "SlackAppId"):
        assert f'{name}: {{Type: String, Default: ""' in text
    assert "HasChat: !Or [!Condition HasTeams, !Condition HasSlack]" in text
    chat = text.split("  # ---- Ask in chat (Teams, Slack).")[1].split("  Conversations:  #")[0]
    made = dict((name, following.strip()) for name, _, following in re.findall(r"^  (\w+):.*\n    Type: (AWS::[\w:]+)\n(.*)\n", chat, re.M))
    assert made == {**dict.fromkeys(("ChatDeadLetter", "ChatQueue", "ChatRole", "ChatSend", "Chat", "ChatFromQueue", "ChatFailedAlarm"), "Condition: HasChat"),
                    "SlackSigning": "Condition: HasSlack"}
    role = chat.split("  ChatRole:")[1].split("  ChatSend:")[0]
    assert re.findall(r'Action: (\[[^\]]*\]|"[^"]*")', role) == [
        '"sts:AssumeRole"', '["sqs:ReceiveMessage", "sqs:DeleteMessage", "sqs:GetQueueAttributes", "sqs:ChangeMessageVisibility"]',
        '["cognito-idp:ListUsers", "cognito-idp:ListUsersInGroup"]', '"secretsmanager:GetSecretValue"', '"bedrock:InvokeModel"']
    assert re.findall(r"secret:\$\{(\w+)\}-\?{6}", role) == ["TeamsSecretName", "SlackSecretName"]  # the bots' own secrets and no other
    assert "BuyerSecret" not in chat and "COSTLENS_GCP_BUY" not in chat and "COSTLENS_RULE_EDITORS" not in chat
    send = chat.split("  ChatSend:")[1].split("  SlackSigning:")[0]
    assert re.findall(r'Action: "([^"]*)"', send) == ["sqs:SendMessage"] and "Roles: [!Ref WebRole]" in send
    signing = chat.split("  SlackSigning:")[1].split("  Chat:")[0]  # the web function checks signatures; it never gets a bot token
    assert re.findall(r"secret:\$\{(\w+)\}", signing) == ["SlackSigningSecretName"] and "Roles: [!Ref WebRole]" in signing
    web = text.split("  Web:\n")[1].split("  Jobs:")[0]
    assert "COSTLENS_TEAMS: !If [HasTeams," in web and "COSTLENS_SLACK: !If [HasSlack," in web and 'COSTLENS_CHAT_QUEUE: !If [HasChat, !Ref ChatQueue, ""]' in web
    assert "COSTLENS_TEAMS_SECRET" not in web and "COSTLENS_SLACK_SECRET" not in web


# ---------------------------------------------------------------- "Open in CostLens" on a card
from tests.test_ui import app_url, browser, page, pytestmark as needs_browser  # noqa: E402,F401


@needs_browser
def test_the_link_on_an_answer_opens_the_same_question_in_costlens(page, app_url):
    page.goto(app_url + "/?ask=aws&q=cost%20by%20service%20last%2030%20days")
    page.locator(".msg-user .bubble", has_text="cost by service last 30 days").wait_for()  # asked here, in the Ask tab, not on the first page
    assert page.evaluate("document.getElementById('app').dataset.workspace") == "aws"
    assert page.url.rstrip("/") == app_url  # the question leaves the address once it is asked
    page.goto(app_url + "/?ask=elsewhere&q=cost")  # a cloud that does not exist is not a question link
    page.wait_for_load_state("networkidle")
    assert page.locator(".msg-user").count() == 0
    assert not page.errors


# ================================================================ Slack
import hashlib  # noqa: E402
import hmac  # noqa: E402
from urllib.parse import urlencode  # noqa: E402

from costlens.chat import chart, slack  # noqa: E402

TEAM, SLACK_APP, SIGNING = "T0123ABCD", "A0123ABCD", "8f742231b10e8888abcd99yyyzzz85a5"
CONFIG = {"team_id": TEAM, "app_id": SLACK_APP}


def signed(raw: bytes, secret=SIGNING, at=None):
    stamp = str(int(at if at is not None else time.time()))
    return stamp, "v0=" + hmac.new(secret.encode(), b"v0:" + stamp.encode() + b":" + raw, hashlib.sha256).hexdigest()


def event(text="<@U0BOT0001> cost by service last 7 days", kind="app_mention", channel="C0123CHAN", **more):
    inner = {"type": kind, "user": "U0ADA0001", "text": text, "ts": "1767270000.000100", "channel": channel, "event_ts": "1767270000.000100", **more}
    return {"type": "event_callback", "team_id": TEAM, "api_app_id": SLACK_APP, "event_id": "Ev0123ABCD", "event_time": 1767270000, "event": inner}


def test_only_a_request_slack_signed_in_the_last_five_minutes_passes():
    raw = b'{"type":"event_callback"}'
    slack.verify(*signed(raw), raw, SIGNING)
    stamp, signature = signed(raw)
    for bad in ((stamp, signature, raw + b" ", SIGNING), (stamp, signature, raw, "another-secret"), (stamp, "v0=" + "0" * 64, raw, SIGNING), (stamp, "", raw, SIGNING),
                ("", signature, raw, SIGNING), ("soon", signature, raw, SIGNING), (stamp, signature, raw, ""), (*signed(raw, at=time.time() - 400), raw, SIGNING),
                (*signed(raw, at=time.time() + 400), raw, SIGNING)):
        with pytest.raises(PermissionError):
            slack.verify(*bad)


def test_a_slack_question_is_a_mention_or_a_direct_message_from_the_configured_workspace_and_app():
    found = slack.read(event(), CONFIG)
    assert found["text"] == "cost by service last 7 days" and found["kind"] == "channel" and found["place"] == "C0123CHAN" and found["person"] == "U0ADA0001"
    assert found["thread"] == "C0123CHAN:1767270000.000100" and found["reply_in"] == "1767270000.000100" and found["activity"] == "Ev0123ABCD"
    threaded = slack.read(event(thread_ts="1767260000.000900"), CONFIG)
    assert threaded["thread"] == "C0123CHAN:1767260000.000900" and threaded["reply_in"] == "1767260000.000900"  # a follow-up stays in its thread
    direct = slack.read(event("what did we spend &amp; <https://x.example.com|why>", "message", "D0123DM00", channel_type="im"), CONFIG)
    assert direct["kind"] == "personal" and direct["text"] == "what did we spend & why" and direct["thread"] == "D0123DM00" and direct["reply_in"] == ""
    assert slack.read(event("cost by service", "message", channel_type="channel"), CONFIG) is None  # in a channel only a mention is a question
    assert slack.read(event(bot_id="B01"), CONFIG) is None and slack.read(event(subtype="message_changed"), CONFIG) is None  # never its own or an edit
    assert slack.read({**event(), "team_id": "T9999OTHER"}, CONFIG) is None and slack.read({**event(), "api_app_id": "A9999OTHER"}, CONFIG) is None
    assert slack.read({"type": "url_verification", "challenge": "x"}, CONFIG) is None


def test_a_clicked_suggestion_is_a_question_from_the_person_who_clicked():
    payload = {"type": "block_actions", "team": {"id": TEAM}, "api_app_id": SLACK_APP, "user": {"id": "U0VIC0002"}, "channel": {"id": "C0123CHAN"}, "trigger_id": "1.2.abc",
               "container": {"type": "message", "message_ts": "1767270001.000200", "channel_id": "C0123CHAN", "thread_ts": "1767270000.000100"},
               "actions": [{"action_id": "ask_1", "value": "Now by account", "action_ts": "1767270005.111"}]}
    found = slack.read_action(payload, CONFIG)
    assert found["text"] == "Now by account" and found["person"] == "U0VIC0002" and found["thread"] == "C0123CHAN:1767270000.000100" and found["activity"] == "act-1767270005.111"
    assert slack.read_action({**payload, "actions": [{"action_id": "open"}]}, CONFIG) is None  # the link button asks nothing
    assert slack.read_action({**payload, "team": {"id": "T9999OTHER"}}, CONFIG) is None


def test_the_slack_message_has_the_engines_amounts_and_nothing_in_it_can_become_a_link_or_a_mention(db):
    found = answer.answer(Orchestrator(db), "cost by service last 7 days", "local", "aws", "https://costlens.example.com")
    found["rows"][0]["name"] = "<!channel> <https://evil.example.com|AWSLambda> & co"
    made = slack.blocks(found)
    kinds = [b["type"] for b in made]
    assert kinds[0] == "header" and kinds[-1] == "actions" and "context" in kinds and len(made) <= 50
    text = json.dumps(made, ensure_ascii=False)
    assert found["number"]["value"] in text and "&lt;!channel&gt; &lt;https://evil.example.com|AWSLambda&gt; &amp; co" in text and "<!channel>" not in text
    buttons = made[-1]["elements"]
    assert buttons[0]["url"] == found["link"] and all(b["action_id"].startswith("ask_") and b["value"] for b in buttons[1:]) and len(buttons) <= 4
    assert slack.blocks(worker.note("Hello"))[0]["text"]["text"] == "Hello"


def test_the_chart_is_a_picture_in_the_sites_colours(db):
    found = answer.answer(Orchestrator(db), "cost by service last 7 days", "local", "aws")
    picture = chart.png(found["chart"])
    assert picture[:8] == b"\x89PNG\r\n\x1a\n" and 5_000 < len(picture) < 400_000
    from PIL import Image
    import io
    image = Image.open(io.BytesIO(picture)).convert("RGB")
    assert image.size == (1200, 630) and {(61, 90, 241), (244, 114, 48)} <= {colour for _, colour in image.getcolors(1 << 24)}  # --c1 and --c2 of web/design.css
    assert chart.png(None) is None and chart.png({"kind": "line", "x": [], "series": []}) is None
    assert chart._ticks(612345)[-1] >= 612345 and chart._label(200000) == "2k" and chart._label(1500) == "15"


class FakeSlackApi:
    """Stands in for Slack's Web API: keeps every call."""
    def __init__(self, email="ada@example.com", refuse=()):
        self.calls, self.address, self.refuse = [], email, refuse

    def __call__(self, method, url, token=None, form=None, body=None, raw=None):
        name = url.rsplit("/", 1)[-1] if url.startswith("https://slack.com/api/") else "upload"
        self.calls.append((name, form or body or len(raw or b""), token))
        if name in self.refuse:
            return {"ok": False, "error": "not_allowed"}
        return {"ok": True, "user": {"profile": {"email": self.address}}, "upload_url": "https://files.slack.com/upload/v1/abc", "file_id": "F0123FILE"}


def test_slack_gets_the_answer_in_the_thread_then_the_chart_and_a_channel_must_be_connected_first(db, tmp_path, monkeypatch):
    monkeypatch.setenv("COSTLENS_SLACK", json.dumps(CONFIG))
    monkeypatch.setenv("COSTLENS_ALLOWED_HOSTS", "costlens.example.com")
    monkeypatch.setattr(access, "people", PEOPLE)
    path = str(tmp_path / "test.sqlite")
    api = FakeSlackApi()
    bot = slack.Connector(CONFIG, http=api, token=lambda: "xoxb-test")
    assert worker.handle(path, slack.read(event(), CONFIG), bot) == "not_connected"
    assert [c[0] for c in api.calls] == ["chat.postMessage"] and not figures(api.calls[0][1]) and api.calls[0][1]["thread_ts"] == "1767270000.000100"
    assert worker.handle(path, slack.read({**event("<@U0BOT0001> connect"), "event_id": "Ev2"}, CONFIG), bot) == "connected"
    assert api.calls[1][0] == "users.info" and api.calls[1][1] == {"user": "U0ADA0001"}  # the email comes from Slack, never from the message
    api.calls.clear()
    assert worker.handle(path, slack.read({**event(), "event_id": "Ev3"}, CONFIG), bot) == "ok"
    assert [c[0] for c in api.calls] == ["chat.postMessage", "files.getUploadURLExternal", "upload", "files.completeUploadExternal"]
    posted, done = api.calls[0][1], api.calls[3][1]
    assert posted["channel"] == "C0123CHAN" and posted["thread_ts"] == "1767270000.000100" and figures(posted["blocks"]) and posted["text"]
    assert done["channel_id"] == "C0123CHAN" and done["thread_ts"] == "1767270000.000100" and json.loads(done["files"])[0]["id"] == "F0123FILE"
    assert api.calls[2][2] is None and all(c[2] == "xoxb-test" for c in api.calls if c[0] != "upload")  # the bot token never goes to the upload address
    assert worker.handle(path, slack.read({**event(), "event_id": "Ev3"}, CONFIG), bot) == "seen"  # Slack retrying a delivery gets one answer
    row = db.execute("SELECT status, cloud, kind FROM chat_questions WHERE platform='slack' AND activity='Ev3'").fetchone()
    assert tuple(row) == ("ok", "aws", "channel")
    no_files = FakeSlackApi(refuse=("files.getUploadURLExternal",))
    assert worker.handle(path, slack.read({**event(), "event_id": "Ev4"}, CONFIG), slack.Connector(CONFIG, http=no_files, token=lambda: "x")) == "ok"  # no picture is not a failed answer
    direct = FakeSlackApi(email="eve@elsewhere.com")
    asked_ = slack.read({**event("cost by service", "message", "D0123DM00", channel_type="im", user="U0EVE0009"), "event_id": "Ev5"}, CONFIG)
    assert worker.handle(path, asked_, slack.Connector(CONFIG, http=direct, token=lambda: "x")) == "unknown_person"
    assert not figures(direct.calls[-1][1]) and "thread_ts" not in direct.calls[-1][1]


def test_the_slack_doors_are_shut_until_configured_and_open_only_to_slacks_signature(tmp_path, monkeypatch):
    from costlens import store
    from costlens.server import serve
    db_path = str(tmp_path / "door.sqlite")
    store.connect(db_path).close()
    monkeypatch.delenv("COSTLENS_SLACK", raising=False)
    monkeypatch.setattr(slack, "signing_secret", lambda: SIGNING)
    queued = []
    monkeypatch.setattr(worker, "enqueue", lambda asked_, db_: queued.append(asked_))
    httpd = serve(db_path, "127.0.0.1", 0)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()

    def post(path, raw, stamp=None, signature=None, kind="application/json"):
        made = signed(raw)
        c = http.client.HTTPConnection("127.0.0.1", httpd.server_address[1])
        c.request("POST", path, body=raw, headers={"Content-Type": kind, "X-Slack-Request-Timestamp": stamp or made[0], "X-Slack-Signature": signature or made[1]})
        answer_ = c.getresponse()
        return answer_.status, json.loads(answer_.read() or b"{}")
    try:
        raw = json.dumps(event()).encode()
        assert post("/api/slack/events", raw)[0] == 404  # switched off
        monkeypatch.setenv("COSTLENS_SLACK", json.dumps(CONFIG))
        assert post("/api/slack/events", raw, signature="v0=" + "0" * 64)[0] == 403 and post("/api/slack/events", raw, *signed(raw, at=time.time() - 900))[0] == 403
        check = json.dumps({"type": "url_verification", "challenge": "3eZbrw1aB"}).encode()
        assert post("/api/slack/events", check, signature="v0=" + "0" * 64)[0] == 403  # the address check is answered only when signed too
        assert post("/api/slack/events", check) == (200, {"challenge": "3eZbrw1aB"}) and not queued
        assert post("/api/slack/events", raw)[0] == 200 and len(queued) == 1 and queued[0]["platform"] == "slack" and queued[0]["text"] == "cost by service last 7 days"
        click = {"type": "block_actions", "team": {"id": TEAM}, "api_app_id": SLACK_APP, "user": {"id": "U0VIC0002"}, "channel": {"id": "D0123DM00"},
                 "container": {"message_ts": "1767270001.000200"}, "actions": [{"action_id": "ask_0", "value": "Now by account", "action_ts": "1767270005.111"}]}
        form = urlencode({"payload": json.dumps(click)}).encode()
        assert post("/api/slack/actions", form, kind="application/x-www-form-urlencoded")[0] == 200 and queued[1]["text"] == "Now by account" and queued[1]["kind"] == "personal"
        assert post("/api/slack/actions", form, signature="v0=" + "1" * 64, kind="application/x-www-form-urlencoded")[0] == 403 and len(queued) == 2
    finally:
        httpd.shutdown()
        httpd.server_close()


def test_the_slack_manifest_asks_for_the_least_and_holds_no_secret():
    from costlens.chat import slack_app
    made = slack_app.manifest("costlens.example.com")
    assert made["oauth_config"]["scopes"]["bot"] == ["app_mentions:read", "chat:write", "files:write", "im:history", "users:read", "users:read.email"]
    assert made["settings"]["event_subscriptions"] == {"request_url": "https://costlens.example.com/api/slack/events", "bot_events": ["app_mention", "message.im"]}
    assert made["settings"]["interactivity"]["request_url"] == "https://costlens.example.com/api/slack/actions" and made["settings"]["socket_mode_enabled"] is False
    assert len(made["display_information"]["description"]) <= 140 and "secret" not in json.dumps(made).lower() and "token" not in json.dumps(made["oauth_config"]).lower()
    with pytest.raises(ValueError):
        slack_app.manifest("https://costlens.example.com")


def test_why_the_ai_bill_changed_is_answered_in_the_pages_own_parts(db):
    from costlens.query import aicost
    days = [f"2026-{m:02d}-{d:02d}" for m, last in ((11, 30), (12, 31)) for d in range(1, last + 1)][-60:]
    series = lambda per_day: [[d, per_day * (2 if i >= 30 else 1), 1_000_000 * (2 if i >= 30 else 1)] for i, d in enumerate(days)]  # noqa: E731
    facts = {"cloud": "aws", "days": [{"day": d, "kind": "tokens", "n": 10 * 10**9 * (2 if i >= 30 else 1), "idle": False} for i, d in enumerate(days)],
             "usage": [{"usage": "USE1-anthropic.claude-sonnet-input-tokens", "unit": "", "n": 0, "series": series(10 * 10**9)}], "who": []}
    asked = []
    found = answer.answer(Orchestrator(db), "why did our AI spend go up?", "local", "aws", "https://costlens.example.com", ai_facts=lambda: asked.append(1) or facts)
    assert asked and found["status"] == "ok" and found["title"] == "Why the AI bill changed"
    assert found["number"]["value"] == aicost.change(facts)["now"] and found["number"]["direction"] == "up"
    assert [r["name"] for r in found["rows"]] == ["Volume"] and "The largest part is volume" in found["sentence"]
    assert teams.card(found) and slack.blocks(found)
    # a question that is not about AI, or not about a change, goes to the planner as before; no AI bill is read for it
    assert answer.answer(Orchestrator(db), "cost by service last 7 days", "local", "aws", ai_facts=lambda: asked.append(2) or facts)["title"] != "Why the AI bill changed"
    assert 2 not in asked
    assert answer.answer(Orchestrator(db), "why did AI spend go up", "local", "aws", ai_facts=lambda: {"cloud": "aws", "days": [], "usage": [], "who": []})["status"] == "no_data"
