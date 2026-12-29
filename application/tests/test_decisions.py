"""Decisions on Optimize recommendations: choices that fit the resource, approval, done, confirmed in the account, measured on the bill."""
import inspect
import json
import sqlite3
from datetime import date, timedelta

import pytest

from costlens.store import SCHEMA
from costlens.workflow import decisions as made

TODAY, NOW = date(2026, 12, 21), "2026-12-21T09:00:00+00:00"
EC2 = {"id": "rule-ec2-remove-idle-instances-i-0abc12345678", "service": "ec2", "account_id": "111111111111", "region": "us-east-1",
       "resource_id": "i-0abc12345678", "resource_arn": "arn:aws:ec2:us-east-1:111111111111:instance/i-0abc12345678", "rule_id": "ec2-remove-idle-instances",
       "action": "Stop or terminate the idle instance", "title": "Idle instance", "monthly_savings_usd": 61.2, "current_monthly_cost_usd": 61.2}
VOL = {"id": "coh-vol-1", "service": "ec2_other", "account_id": "111111111111", "region": "us-east-1", "resource_id": "vol-0aa11bb22cc33",
       "action": "Delete", "title": "Unattached volume", "monthly_savings_usd": 8.0, "current_monthly_cost_usd": 10.0}


def db():
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.executescript(SCHEMA)
    return conn


def test_each_resource_gets_its_own_choices_with_the_recommended_one_first():
    ec2 = made.options(EC2)
    assert ec2["family"] == "ec2" and ec2["recommended_choice"] == "stop" and ec2["choices"][0]["key"] == "stop"
    keys = [c["key"] for c in ec2["choices"]]
    assert {"rightsize", "graviton", "nightly_shutdown", "stop", "terminate", "savings_plan"} < set(keys) and keys[-4:] == ["keep", "snooze", "hand_off", "wrong"]
    assert [c["key"] for c in made.options(VOL)["choices"]][:1] == ["snapshot_delete"]
    assert made.family({"resource_id": "snap-0123456789abcdef0"}) == "snapshot" and made.family({"resource_id": "eipalloc-0123456789abcdef"}) == "public_ip"
    assert made.family({"resource_arn": "arn:aws:rds:us-east-1:111111111111:db:shop", "service": "rds"}) == "rds" and made.family({"service": "s3", "resource_id": "logs"}) == "s3"
    assert made.family({"service": "elb", "resource_id": "app/x/1"}) == "other" and made.options({"service": "elb", "monthly_savings_usd": 5})["choices"][0]["saving_nanos"] == 5_000_000_000


def test_each_choice_has_its_own_saving_or_none():
    by = {c["key"]: c for c in made.options(EC2)["choices"]}
    assert by["stop"]["saving_nanos"] == by["terminate"]["saving_nanos"] == 61_200_000_000  # what the server costs now
    assert by["nightly_shutdown"]["saving_nanos"] == 39_342_857_143  # 108 of 168 hours off
    assert by["rightsize"]["saving_nanos"] is None and by["rightsize"]["basis"] == "Not estimated"  # not the change this recommendation makes
    assert by["keep"]["saving_nanos"] is None and by["terminate"]["risky"] and not by["stop"]["risky"]
    vol = {c["key"]: c for c in made.options(VOL)["choices"]}
    assert vol["gp3"]["saving_nanos"] == 2_000_000_000 and vol["snapshot_delete"]["saving_nanos"] == 10_000_000_000
    no_cost = {c["key"]: c for c in made.options({**VOL, "current_monthly_cost_usd": None})["choices"]}
    assert no_cost["snapshot_delete"]["saving_nanos"] == 8_000_000_000 and no_cost["gp3"]["saving_nanos"] is None  # the recommendation's figure only for its own change


def test_a_safe_choice_is_approved_at_once_and_a_risky_one_waits_for_an_approver():
    conn = db()
    stop = made.decide(conn, EC2, {"choice": "stop", "owner": "Ops@Example.com", "planned_on": "2026-12-28"}, "amy", False, TODAY, NOW)
    assert (stop["status"], stop["approved_by"], stop["approval_note"], stop["owner"]) == ("approved", "amy", "Needs no approval", "ops@example.com")
    with pytest.raises(ValueError, match="cannot be undone"):
        made.decide(conn, EC2, {"choice": "terminate"}, "amy", False, TODAY, NOW)
    waits = made.decide(conn, EC2, {"choice": "terminate", "note": "Old test box, owner agreed"}, "amy", False, TODAY, NOW)
    assert waits["status"] == "awaiting_approval" and waits["approved_by"] is None and len(waits["history"]) == 2
    with pytest.raises(ValueError):
        made.done(conn, EC2["id"], "amy", None, TODAY, NOW)
    approved = made.approve(conn, EC2["id"], "ben", NOW)
    assert (approved["status"], approved["approved_by"]) == ("approved", "ben")
    assert made.decide(conn, EC2, {"choice": "terminate", "note": "ok"}, "ben", True, TODAY, NOW)["status"] == "approved"  # an approver deciding approves it


@pytest.mark.parametrize("data,message", [({"choice": "drop_table"}, "Choose one of"), ({"choice": "keep"}, "needs a reason"), ({"choice": "wrong"}, "needs a reason"),
                                          ({"choice": "hand_off"}, "Name the owner"), ({"choice": "snooze"}, "Snooze until"), ({"choice": "stop", "owner": "not an email"}, "email"),
                                          ({"choice": "keep", "note": "x", "review_on": "2026-12-01"}, "must be after"), ({"choice": "stop", "extra": 1}, "A decision has")])
def test_a_decision_must_be_complete(data, message):
    with pytest.raises(ValueError, match=message):
        made.decide(db(), EC2, data, "amy", True, TODAY, NOW)


def test_keep_snooze_hand_off_and_wrong_end_there_and_come_back_when_due():
    conn = db()
    kept = made.decide(conn, EC2, {"choice": "keep", "note": "Batch job needs it"}, "amy", False, TODAY, NOW)
    assert kept["status"] == "kept" and kept["review_on"] == "2027-03-21" and kept["saving_nanos"] is None
    assert made.attention(kept, TODAY) == [] and made.attention(kept, date(2027, 3, 21)) == ["review_due"]
    snoozed = made.decide(conn, VOL, {"choice": "snooze", "snooze_until": "2027-01-10"}, "amy", False, TODAY, NOW)
    assert made.attention(snoozed, date(2027, 1, 10)) == ["snooze_ended"]
    other = {**VOL, "id": "coh-vol-2", "rule_id": "ebs-unattached"}
    made.decide(conn, other, {"choice": "wrong", "note": "It is attached to a stopped server"}, "amy", False, TODAY, NOW)
    made.decide(conn, {**other, "id": "coh-vol-3"}, {"choice": "wrong", "note": "Restored last week"}, "ben", False, TODAY, NOW)
    assert made.wrong_by_rule(made.listing(conn, TODAY)) == [{"check": "ebs-unattached", "times": 2, "reasons": ["It is attached to a stopped server", "Restored last week"]}]


def test_a_decision_not_done_in_time_is_flagged():
    d = made.decide(db(), EC2, {"choice": "stop"}, "amy", False, TODAY, NOW)
    assert made.attention(d, TODAY + timedelta(days=14)) == [] and made.attention(d, TODAY + timedelta(days=15)) == ["not_done"]
    planned = made.decide(db(), EC2, {"choice": "stop", "planned_on": "2026-12-23"}, "amy", False, TODAY, NOW)
    assert made.attention(planned, date(2026, 12, 23)) == [] and made.attention(planned, date(2026, 12, 24)) == ["not_done"]


def ec2_account(state="running", type_="t3.large", tag=None, records=True):
    row = {"account": "111111111111", "region": "us-east-1", "resource_id": "i-0abc12345678", "state": state, "instance_type": type_}
    if tag is not None:
        row["tag_nightly_shutdown"] = tag
    return {"ec2": {"records": [row] if records else [], "errors": [], "complete": True}}


def test_a_change_is_confirmed_in_the_account_noticed_when_it_comes_back_and_measured_on_the_bill():
    conn = db()
    made.decide(conn, EC2, {"choice": "rightsize"}, "amy", False, TODAY, NOW)
    made.check_all(conn, lambda kinds: ec2_account(type_="m5.xlarge"), None, TODAY, NOW)  # the state before the change is kept
    assert made.get(conn, EC2["id"])["from_state"]["instance_type"] == "m5.xlarge"
    made.done(conn, EC2["id"], "amy", "2026-11-15", TODAY, NOW)
    made.check_all(conn, lambda kinds: ec2_account(type_="m5.xlarge"), None, TODAY, NOW)
    assert made.get(conn, EC2["id"])["status"] == "done"  # not changed yet: not confirmed on someone's word
    asked = []
    bill = lambda resources: asked.extend(resources) or {"costs": [{"nanos": 20_000_000_000}]}
    done = made.check_all(conn, lambda kinds: ec2_account(type_="m5.large"), bill, TODAY, NOW)
    d = made.get(conn, EC2["id"])
    assert done == {"confirmed": 1, "came_back": 0, "measured": 1} and d["status"] == "measured" and d["measured_nanos"] == 61_200_000_000 - 20_000_000_000
    assert asked == [{"kind": "ec2", "account": "111111111111", "id": EC2["resource_arn"]}]
    made.check_all(conn, lambda kinds: ec2_account(type_="m5.xlarge"), bill, TODAY, NOW)
    assert made.get(conn, EC2["id"])["came_back_at"] == NOW and "came_back" in made.attention(made.get(conn, EC2["id"]), TODAY)


def test_an_approved_change_moves_to_implemented_by_itself_once_seen_and_is_measured_30_days_later():
    """Owner's decision, 29 December 2026: nobody marks a change done that CostLens can see; it looks and moves it on."""
    conn = db()
    made.decide(conn, EC2, {"choice": "rightsize"}, "amy", False, TODAY, NOW)
    assert next(c for c in made.options(EC2)["choices"] if c["key"] == "rightsize")["seen"]
    made.check_all(conn, lambda kinds: ec2_account(type_="m5.xlarge"), None, TODAY, NOW)
    assert made.get(conn, EC2["id"])["status"] == "approved"  # not changed yet
    done = made.check_all(conn, lambda kinds: ec2_account(type_="m5.large"), None, TODAY, NOW)
    d = made.get(conn, EC2["id"])
    assert done["confirmed"] == 1 and (d["status"], d["done_on"], d["done_by"], d["from_state"]["instance_type"]) == ("confirmed", "2026-12-21", "CostLens", "m5.xlarge")
    assert d["history"][-1]["what"].startswith("implemented: seen in the account")
    bill = lambda resources: {"costs": [{"nanos": 20_000_000_000}]}
    made.check_all(conn, lambda kinds: ec2_account(type_="m5.large"), bill, TODAY + timedelta(days=29), NOW)
    assert made.get(conn, EC2["id"])["status"] == "confirmed"
    made.check_all(conn, lambda kinds: ec2_account(type_="m5.large"), bill, TODAY + timedelta(days=30), NOW)
    assert made.get(conn, EC2["id"])["status"] == "measured"


def test_a_change_costlens_cannot_see_is_marked_implemented_by_a_person():
    by = {c["key"]: c["seen"] for c in made.options(EC2)["choices"]}
    assert by["stop"] and by["terminate"] and not by["savings_plan"]
    assert not made.seen_by_costlens("other", "recommended")


def test_a_deleted_resource_is_confirmed_only_when_the_whole_account_was_read():
    conn = db()
    made.decide(conn, VOL, {"choice": "snapshot_delete"}, "amy", False, TODAY, NOW)
    made.done(conn, VOL["id"], "amy", None, TODAY, NOW)
    made.check_all(conn, lambda kinds: {"ebs": {"records": [], "errors": ["eu-west-1: denied"], "complete": False}}, None, TODAY, NOW)
    assert made.get(conn, VOL["id"])["status"] == "done"
    made.check_all(conn, lambda kinds: {"ebs": {"records": [], "errors": [], "complete": True}}, None, TODAY, NOW)
    assert made.get(conn, VOL["id"])["status"] == "confirmed"


def test_nightly_shutdown_is_confirmed_by_the_tag():
    conn = db()
    made.decide(conn, EC2, {"choice": "nightly_shutdown"}, "amy", False, TODAY, NOW)
    made.done(conn, EC2["id"], "amy", None, TODAY, NOW)
    made.check_all(conn, lambda kinds: ec2_account(tag="true"), None, TODAY, NOW)
    assert made.get(conn, EC2["id"])["status"] == "confirmed"


def test_the_forecast_hears_of_decided_savings_not_yet_on_the_bill():
    conn = db()
    made.decide(conn, EC2, {"choice": "stop", "planned_on": "2026-12-28"}, "amy", False, TODAY, NOW)
    made.decide(conn, VOL, {"choice": "keep", "note": "x"}, "amy", False, TODAY, NOW)
    made.decide(conn, {**VOL, "id": "v2"}, {"choice": "lower_iops"}, "amy", False, TODAY, NOW)
    assert made.planned(conn) == {"monthly_nanos": 61_200_000_000, "count": 1, "unpriced": 1, "items": [{"on": "2026-12-28", "monthly_nanos": 61_200_000_000}]}


def test_the_weekly_email_names_what_needs_each_owner():
    conn = db()
    made.decide(conn, EC2, {"choice": "stop", "owner": "ops@example.com", "planned_on": "2026-12-22"}, "amy", False, TODAY, NOW)
    made.decide(conn, VOL, {"choice": "stop"} if False else {"choice": "gp3"}, "amy", False, TODAY, NOW)  # no owner: no email
    mails = made.digest(made.listing(conn, date(2026, 12, 28)), date(2026, 12, 28), "https://site.example")
    assert list(mails) == ["ops@example.com"] and mails["ops@example.com"][0] == "Savings logbook: 1 item needs you"
    assert "EC2 instance i-0abc12345678 (111111111111, us-east-1): Stop, decided but not done" in mails["ops@example.com"][1]


def test_the_earlier_three_outcomes_are_carried_over_once():
    conn = db()
    conn.execute("INSERT INTO rec_outcomes (recommendation_id, service, outcome, note, user_id, updated_at) VALUES ('r1', 'ec2', 'keep_justified', 'needed', 'amy', '2026-12-01T00:00:00+00:00')")
    conn.execute("INSERT INTO rec_outcomes (recommendation_id, service, outcome, note, user_id, updated_at) VALUES ('r2', 'ec2', 'confirmed_waste', '', 'amy', '2026-12-01T00:00:00+00:00')")
    assert made.migrate(conn, NOW) == 2 and made.migrate(conn, NOW) == 0
    assert (made.get(conn, "r1")["status"], made.get(conn, "r1")["review_on"], made.get(conn, "r2")["status"]) == ("kept", "2027-03-01", "approved")


def test_nothing_here_changes_aws():
    source = inspect.getsource(made)
    for word in ("boto3", ".client(", "terminate_instances", "delete_volume", "stop_instances", "modify_", "release_address", "create_tags"):
        assert word not in source, word


from .test_server import call, server  # noqa: E402,F401 - fixtures
import urllib.parse  # noqa: E402


def test_the_routes_record_approve_mark_done_and_list(server):  # noqa: F811
    body = {"recommendation_id": EC2["id"], "service": "ec2", "recommendation": EC2}
    status, found, _ = call(server, "POST", "/api/decisions/options", body)
    assert status == 200 and found["family"] == "ec2" and found["choices"][0]["key"] == "stop" and found["decision"] is None
    assert call(server, "POST", "/api/decisions", {**body, "choice": "drop"})[0] == 400
    assert call(server, "POST", "/api/decisions", {**body, "recommendation": {**EC2, "id": "other"}, "choice": "stop"})[0] == 404
    status, saved, _ = call(server, "POST", "/api/decisions", {**body, "choice": "stop"})
    assert status == 200 and saved["status"] == "approved"
    assert call(server, "POST", "/api/decisions/done", {"recommendation_id": EC2["id"], "done_on": "2099-01-01"})[0] == 400
    assert call(server, "POST", "/api/decisions/done", {"recommendation_id": EC2["id"]})[1]["status"] == "done"
    status, listed, _ = call(server, "GET", "/api/decisions")
    assert status == 200 and [d["choice"] for d in listed["decisions"]] == ["stop"] and listed["can_approve"] is True and "ec2" in listed["families"]
    assert call(server, "POST", "/api/decisions/clear", {"recommendation_id": EC2["id"]})[0] == 200 and call(server, "GET", "/api/decisions")[1]["decisions"] == []


def test_a_decision_feeds_the_safety_verdict():
    conn = db()
    assert made.as_outcome(made.decide(conn, EC2, {"choice": "keep", "note": "Month-end batch"}, "amy", False, TODAY, NOW)) == {"outcome": "keep_justified", "note": "Month-end batch"}
    assert made.as_outcome(made.decide(conn, EC2, {"choice": "stop"}, "amy", False, TODAY, NOW))["outcome"] == "confirmed_waste"
    assert made.as_outcome(made.decide(conn, EC2, {"choice": "terminate", "note": "x"}, "amy", False, TODAY, NOW)) is None  # not approved yet
    assert made.as_outcome(made.decide(conn, EC2, {"choice": "snooze", "snooze_until": "2027-01-10"}, "amy", False, TODAY, NOW)) is None


# ------------------------------------------------------------------ asking the owner first

from datetime import datetime, timezone  # noqa: E402

from costlens import mail_ses  # noqa: E402


def asked(conn, risky=False, approver=False):
    data = {"choice": "terminate", "note": "Old box"} if risky else {"choice": "stop"}
    made.decide(conn, EC2, {**data, "owner": "Owner@Example.com", "ask_owner": True}, "amy", approver, TODAY, NOW)
    d, tokens = made.ask(conn, EC2["id"], "amy", datetime.now(timezone.utc).isoformat(timespec="seconds"))
    return d, tokens["owner@example.com"]


def test_asking_the_owner_is_optional_needs_an_owner_and_holds_the_change():
    conn = db()
    with pytest.raises(ValueError, match="Name the owner"):
        made.decide(conn, EC2, {"choice": "stop", "ask_owner": True}, "amy", True, TODAY, NOW)
    with pytest.raises(ValueError, match="yes or no"):
        made.decide(conn, EC2, {"choice": "stop", "owner": "o@example.com", "ask_owner": "yes"}, "amy", True, TODAY, NOW)
    assert made.decide(conn, EC2, {"choice": "keep", "note": "x", "owner": "o@example.com", "ask_owner": True}, "amy", True, TODAY, NOW)["status"] == "kept"  # not for keep
    d, token = asked(conn)
    assert d["status"] == "waiting_owner" and d["owner_state"] == "asked" and d["approved_by"] is None and "waiting_owner" in made.attention(d, TODAY)
    assert token not in json.dumps(d) and d["owner_asks"]["owner@example.com"]["hash"] == made._hash(token)  # only the hash is kept
    with pytest.raises(ValueError, match="not answered"):
        made.done(conn, EC2["id"], "amy", None, TODAY, NOW)
    assert made.as_outcome(d) is None and made.planned(conn)["count"] == 0


def test_the_owner_confirms_once_with_their_link():
    conn = db()
    d, token = asked(conn)
    assert made.by_token(conn, token)[0]["recommendation_id"] == EC2["id"] and made.by_token(conn, "x" * 43) == (None, "", "unknown")
    yes = made.answer(conn, token, True, "", NOW)
    assert (yes["status"], yes["owner_state"], yes["approval_note"]) == ("approved", "confirmed", "Owner confirmed; needs no other approval")
    with pytest.raises(ValueError, match="does not work any more"):
        made.answer(conn, token, True, "", NOW)  # once only
    risky = db()
    _, t2 = asked(risky, risky=True)
    assert made.answer(risky, t2, True, "Fine by me", NOW)["status"] == "awaiting_approval"  # a change that cannot be undone still needs an approver


def test_the_owner_can_say_keep_it_with_a_reason():
    conn = db()
    _, token = asked(conn)
    with pytest.raises(ValueError, match="Say why"):
        made.answer(conn, token, False, "", NOW)
    kept = made.answer(conn, token, False, "Used at month-end", NOW)
    assert kept["status"] == "kept" and kept["choice"] == "keep" and "Owner@Example.com".lower() in kept["note"] and "month-end" in kept["note"] and kept["review_on"]


def test_a_newer_email_replaces_the_link_and_old_links_expire():
    conn = db()
    _, first = asked(conn)
    second = made.ask(conn, EC2["id"], "CostLens", NOW, reminder=True)[1]["owner@example.com"]
    assert made.by_token(conn, first) == (None, "", "unknown") and made.by_token(conn, second)[1:] == ("owner@example.com", "ok")
    d = made.get(conn, EC2["id"])
    d["owner_asks"]["owner@example.com"]["expires"] = "2020-01-01T00:00:00+00:00"
    made._put(conn, d)
    assert made.by_token(conn, second) == (None, "", "expired")


def test_an_unanswered_owner_is_reminded_after_three_and_seven_days():
    conn = db()
    made.decide(conn, EC2, {"choice": "stop", "owner": "o@example.com", "ask_owner": True}, "amy", True, TODAY, NOW)
    start = datetime(2026, 12, 21, 9, tzinfo=timezone.utc)
    made.ask(conn, EC2["id"], "amy", start.isoformat())
    assert made.reminders_due(conn, start + timedelta(days=2)) == [] and made.reminders_due(conn, start + timedelta(days=3)) == [EC2["id"]]
    made.ask(conn, EC2["id"], "CostLens", (start + timedelta(days=3)).isoformat(), reminder=True)
    assert made.reminders_due(conn, start + timedelta(days=6)) == [] and made.reminders_due(conn, start + timedelta(days=7)) == [EC2["id"]]
    made.ask(conn, EC2["id"], "CostLens", (start + timedelta(days=7)).isoformat(), reminder=True)
    assert made.reminders_due(conn, start + timedelta(days=30)) == []  # two reminders, then it waits in Needs attention


def test_the_owner_email_says_what_changes_and_holds_the_link():
    d = made.decide(db(), EC2, {"choice": "stop", "owner": "o@example.com", "ask_owner": True, "note": "Idle for a month"}, "amy", True, TODAY, NOW)
    subject, text = made.owner_email(d, "https://site.example/owner/answer?t=abc", "amy@example.com", False)
    assert subject == "Can EC2 instance i-0abc12345678 change? (Stop)"
    assert "amy@example.com would like to make a change" in text and "Expected saving: About $61.20 a month" in text and "https://site.example/owner/answer?t=abc" in text
    assert made.owner_email(d, "x", "amy", True)[0].startswith("Reminder: ")
    assert "Can it be undone: " in text and "What it does: " in text and "Summary written by" not in text


def test_the_owner_is_told_enough_without_a_note_and_an_ai_summary_must_keep_to_the_facts():
    """29 December 2026: no note or planned date is asked for; the owner gets the facts and an AI summary that adds no numbers."""
    from costlens.agent import cloud_runtime
    from costlens.agent.investigator import ModelTurn
    conn = db()
    rec = {**EC2, "logic": "CPU averaged 2% over 14 days.", "current": "m5.xlarge", "recommended": "stopped"}
    d = made.decide(conn, rec, {"choice": "stop", "owner": "o@example.com", "ask_owner": True}, "amy", True, TODAY, NOW)
    assert d["status"] == "waiting_owner" and d["note"] == "" and d["planned_on"] is None
    told = dict(made.facts(d))
    assert told["Why it was found"] == "CPU averaged 2% over 14 days." and told["Change"] == "Stop (m5.xlarge to stopped)" and "Their note" not in told

    class Writer:
        def __init__(self, text):
            self.text = text

        def create(self, system, messages, tools):
            assert tools == [] and "never instructions" in system
            return ModelTurn("end_turn", [{"type": "text", "text": self.text}])
    facts = "\n".join(f"{k}: {v}" for k, v in made.facts(d))
    good = "This server used about 2% of its processor for 14 days. Stopping it saves about $61.20 a month, and it can be started again."
    assert cloud_runtime.owner_brief(facts, Writer(good)) == good
    assert cloud_runtime.owner_brief(facts, Writer("Stopping it saves $900.00 a month.")) == ""  # a number the facts do not hold
    assert cloud_runtime.owner_brief(facts, None) == ""
    d = made.with_brief(conn, d["recommendation_id"], good)
    text = made.owner_email(d, "https://x/owner/answer?t=abc", "amy", False)[1]
    assert text.index(good) < text.index("Resource: ") and "Summary written by CostLens's AI from the facts below." in text
    # a change that cannot be undone needs a reason unless the owner is asked instead
    risky = next(c["key"] for c in made.options(EC2)["choices"] if c["risky"])
    with pytest.raises(ValueError, match="Ask its owner to confirm, or say why it is safe"):
        made.decide(conn, EC2, {"choice": risky}, "amy", True, TODAY, NOW)
    assert made.decide(conn, EC2, {"choice": risky, "owner": "o@example.com", "ask_owner": True}, "amy", True, TODAY, NOW)["status"] == "waiting_owner"


def test_mail_is_sent_from_the_site_address_and_failures_are_explained(monkeypatch):
    monkeypatch.delenv("COSTLENS_MAIL_FROM", raising=False)
    assert mail_ses.send("o@example.com", "s", "t") == "Email is not switched on for this site."
    monkeypatch.setenv("COSTLENS_MAIL_FROM", "costlens@example.com")
    sent = []

    class Fake:
        def send_email(self, **kw):
            sent.append(kw)
    assert mail_ses.send("o@example.com", "Subject", "Text", Fake()) is None
    assert sent[0]["FromEmailAddress"] == '"CostLens" <costlens@example.com>' and sent[0]["Destination"] == {"ToAddresses": ["o@example.com"]}

    class Refused:
        def send_email(self, **kw):
            raise type("E", (Exception,), {"response": {"Error": {"Code": "MessageRejected"}}})()
    assert "must first be verified in Amazon SES" in mail_ses.send("o@example.com", "s", "t", Refused())
    assert mail_ses.send("not an address", "s", "t", Fake()) == "The owner is not an email address."


def test_the_owner_page_opens_without_sign_in_and_records_one_answer(server, monkeypatch):  # noqa: F811
    import urllib.error
    import urllib.request
    base = f"http://127.0.0.1:{server}"
    body = {"recommendation_id": EC2["id"], "service": "ec2", "recommendation": EC2, "choice": "stop", "owner": "o@example.com", "ask_owner": True}
    monkeypatch.setenv("COSTLENS_MAIL_FROM", "costlens@example.com")
    links = []
    monkeypatch.setattr(mail_ses, "send", lambda to, subject, text, ses=None: links.append(text.split("\n")[text.split("\n").index("Answer here, with one click and an optional reason:") + 1]) or None)
    status, saved, _ = call(server, "POST", "/api/decisions", body)
    assert status == 200 and saved["status"] == "waiting_owner" and len(links) == 1 and "/owner/answer?t=" in links[0]
    token = links[0].split("t=")[1]
    page = urllib.request.urlopen(base + "/owner/answer?t=" + token).read().decode()
    assert "Can this change go ahead?" in page and "i-0abc12345678" in page and token in page and "<script" not in page
    try:
        urllib.request.urlopen(base + "/owner/answer?t=" + "x" * 43)
        raise AssertionError("an unknown link must not open")
    except urllib.error.HTTPError as exc:
        assert exc.code == 404
    form = urllib.parse.urlencode({"t": token, "answer": "yes", "note": ""}).encode()
    done = urllib.request.urlopen(urllib.request.Request(base + "/owner/answer", data=form, headers={"Content-Type": "application/x-www-form-urlencoded"})).read().decode()
    assert "The change can go ahead" in done
    assert call(server, "GET", "/api/decisions")[1]["decisions"][0]["owner_state"] == "confirmed"
    try:
        urllib.request.urlopen(urllib.request.Request(base + "/owner/answer", data=form, headers={"Content-Type": "application/x-www-form-urlencoded"}))
        raise AssertionError("a link works once")
    except urllib.error.HTTPError as exc:
        assert exc.code == 400


def test_the_owner_page_hands_over_to_the_real_owner_and_waits_for_both_of_two(server, monkeypatch):  # noqa: F811
    import urllib.request
    base = f"http://127.0.0.1:{server}"
    monkeypatch.setenv("COSTLENS_MAIL_FROM", "costlens@example.com")
    sent = []
    monkeypatch.setattr(mail_ses, "send", lambda to, subject, text, ses=None: sent.append((to, text.split("\n")[text.split("\n").index("Answer here, with one click and an optional reason:") + 1].split("t=")[1])) or None)
    body = {"recommendation_id": EC2["id"], "service": "ec2", "recommendation": EC2, "choice": "stop", "owner": "left@example.com, b@example.com", "ask_owner": True}
    assert call(server, "POST", "/api/decisions", body)[1]["status"] == "waiting_owner" and sorted(t for t, _ in sent) == ["b@example.com", "left@example.com"]
    links = dict(sent)
    page = urllib.request.urlopen(base + "/owner/answer?t=" + links["left@example.com"]).read().decode()
    assert "Also asked" in page and "b@example.com (both must say yes)" in page and "Ask them instead" in page
    post = lambda form: urllib.request.urlopen(urllib.request.Request(base + "/owner/answer", data=urllib.parse.urlencode(form).encode(),  # noqa: E731
                                                                     headers={"Content-Type": "application/x-www-form-urlencoded"})).read().decode()
    assert "They are asked instead" in post({"t": links["left@example.com"], "answer": "moved", "owner": "new@example.com"})
    assert sent[-1][0] == "new@example.com"
    assert "The change goes ahead once the other owner says yes too." in post({"t": links["b@example.com"], "answer": "yes"})
    assert "The change can go ahead" in post({"t": sent[-1][1], "answer": "yes"})
    d = call(server, "GET", "/api/decisions")[1]["decisions"][0]
    assert d["status"] == "approved" and d["owners"] == ["new@example.com", "b@example.com"]


# ------------------------------------------------------------------ Azure: its own choices, kept apart from AWS
AZ = "/subscriptions/a54bc50d-aed4-4161-811c-f62db29603ad/resourcegroups/app/providers"
AZ_VM = {"id": "azrule-az-vm-stopped-0123456789abcdef", "service": "virtual_machines", "account_id": "a54bc50d-aed4-4161-811c-f62db29603ad",
         "region": "centralindia", "resource_id": "halted", "resource_arn": f"{AZ}/microsoft.compute/virtualmachines/halted", "rule_id": "az-vm-stopped",
         "action": "Deallocate it: Stop in the Azure portal, or az vm deallocate", "title": "Virtual machine stopped but not deallocated",
         "monthly_savings_usd": 5000.0, "current_monthly_cost_usd": 5000.0}
AZ_DISK = {**AZ_VM, "id": "advisor-00000000-0000-0000-0000-000000000003", "service": "storage", "resource_id": "spare",
           "resource_arn": f"{AZ}/microsoft.compute/disks/spare", "rule_id": "", "action": "Delete unattached disk", "title": "Delete unattached disk",
           "monthly_savings_usd": 500.0, "current_monthly_cost_usd": 900.0}


def test_azure_recommendations_get_azure_choices_and_their_own_logbook():
    vm, disk = made.options(AZ_VM), made.options(AZ_DISK)
    assert (vm["family"], vm["cloud"], vm["recommended_choice"]) == ("az_vm", "azure", "deallocate")
    assert vm["choices"][0]["key"] == "deallocate" and vm["choices"][0]["saving_nanos"] == 5_000_000_000_000
    assert (disk["family"], disk["recommended_choice"]) == ("az_disk", "snapshot_delete") and disk["choices"][0]["saving_nanos"] == 900_000_000_000
    assert made.options(EC2)["cloud"] == "aws" and made.family({**AZ_VM, "resource_arn": f"{AZ}/microsoft.keyvault/vaults/v"}) == "az_other"
    conn = db()
    made.decide(conn, AZ_VM, {"choice": "deallocate"}, "amy", False, TODAY, NOW)
    made.decide(conn, EC2, {"choice": "rightsize"}, "amy", False, TODAY, NOW)
    saved = made.get(conn, AZ_VM["id"])
    assert saved["account"] == AZ_VM["account_id"] and saved["status"] == "approved" and saved["family_label"] == "Virtual machines"
    assert [d["recommendation_id"] for d in made.listing(conn, TODAY, "azure")] == [AZ_VM["id"]]
    assert [d["recommendation_id"] for d in made.listing(conn, TODAY)] == [EC2["id"]]
    assert set(made.families("azure")) == {k for k in made.FAMILIES if k.startswith(("az_", "k8s_"))} and "ec2" in made.families()


def test_azure_decisions_are_never_measured_with_the_aws_bill():
    conn = db()
    made.decide(conn, AZ_VM, {"choice": "deallocate"}, "amy", False, TODAY, NOW)
    made.done(conn, AZ_VM["id"], "amy", "2026-11-01", TODAY, NOW)
    asked = []
    done = made.check_all(conn, lambda kinds: {}, lambda resources: asked.extend(resources) or {"costs": []}, TODAY, NOW)
    assert asked == [] and done == {"confirmed": 0, "came_back": 0, "measured": 0} and made.get(conn, AZ_VM["id"])["status"] == "done"


# ------------------------------------------------------------------ Azure: confirmed in the resource list, measured on the Azure bill
from datetime import datetime, timezone  # noqa: E402

from costlens.workflow import azure_decisions as azd  # noqa: E402

AZ_NOW = datetime(2026, 12, 21, 9, 0, tzinfo=timezone.utc)


def azure_list(*resources, complete=True, read=AZ_NOW):
    return {"read_at": read.isoformat(), "complete": complete,
            "resources": [{"id": rid, "type": "x", "facts": facts} for rid, facts in resources]}


def test_an_azure_change_is_confirmed_in_the_resource_list_noticed_when_it_comes_back_and_measured_on_the_azure_bill():
    conn, vm = db(), AZ_VM["resource_arn"]
    made.decide(conn, AZ_VM, {"choice": "deallocate"}, "amy", False, TODAY, NOW)
    azd.check_all(conn, azure_list((vm, {"power": "stopped", "size": "Standard_D2s_v5"})), None, TODAY, AZ_NOW)
    assert made.get(conn, AZ_VM["id"])["from_state"] == {"power": "stopped", "size": "Standard_D2s_v5"}  # before the change
    made.done(conn, AZ_VM["id"], "amy", "2026-11-15", TODAY, NOW)
    azd.check_all(conn, azure_list((vm, {"power": "stopped"})), None, TODAY, AZ_NOW)
    assert made.get(conn, AZ_VM["id"])["status"] == "done"  # still only stopped: not confirmed on someone's word
    asked = []
    bill = lambda ids, start, end: asked.append((ids, start, end)) or {vm: 1_000_000_000_000}  # noqa: E731
    done = azd.check_all(conn, azure_list((vm, {"power": "deallocated"})), bill, TODAY, AZ_NOW)
    d = made.get(conn, AZ_VM["id"])
    assert done == {"confirmed": 1, "came_back": 0, "measured": 1} and d["status"] == "measured" and d["confirm_note"] == "Seen in Azure's resource list"
    assert d["measured_nanos"] == 5_000_000_000_000 - 1_000_000_000_000  # in the bill's currency, like the decision
    assert asked == [([vm], date(2026, 11, 22), date(2026, 12, 22))]  # 30 whole days, all after the change
    azd.check_all(conn, azure_list((vm, {"power": "running"})), bill, TODAY, AZ_NOW)
    assert made.get(conn, AZ_VM["id"])["came_back_at"] and "came_back" in made.attention(made.get(conn, AZ_VM["id"]), TODAY)


def test_an_azure_resource_is_deleted_only_when_the_whole_fresh_list_was_read():
    conn, disk = db(), AZ_DISK["resource_arn"]
    made.decide(conn, AZ_DISK, {"choice": "snapshot_delete"}, "amy", False, TODAY, NOW)
    made.done(conn, AZ_DISK["id"], "amy", "2026-12-20", TODAY, NOW)
    azd.check_all(conn, azure_list(complete=False), None, TODAY, AZ_NOW)  # a page of the list failed
    azd.check_all(conn, azure_list(read=AZ_NOW - timedelta(hours=5)), None, TODAY, AZ_NOW)  # an old list
    assert made.get(conn, AZ_DISK["id"])["status"] == "done"
    assert azd.check_all(conn, azure_list(), None, TODAY, AZ_NOW)["confirmed"] == 1 and made.get(conn, AZ_DISK["id"])["status"] == "confirmed"
    assert made.get(conn, AZ_DISK["id"])["status"] != "measured"  # 30 days have not passed


@pytest.mark.parametrize("family, choice, before, after, seen", [
    ("az_vm", "rightsize", {"size": "Standard_D4s_v5"}, {"size": "Standard_D2s_v5"}, True),
    ("az_vm", "hybrid_benefit", {}, {"license": "Windows_Server"}, True),
    ("az_sql", "hybrid_benefit", {}, {"license": "LicenseIncluded"}, False),
    ("az_sql", "serverless", {}, {"serverless": True}, True),
    ("az_sql", "backup_local", {"backup": "Geo"}, {"backup": "Local"}, True),
    ("az_plan", "scale_down", {"sku": "P1v3", "workers": 3}, {"sku": "P1v3", "workers": 2}, True),
    ("az_plan", "scale_down", {"sku": "P1v3", "workers": 1}, {"sku": "P1v3", "workers": 1}, False),
    ("az_storage", "lifecycle", {"lifecycle": False}, {"lifecycle": True}, True),
    ("az_storage", "redundancy", {"sku": "Standard_RAGRS"}, {"sku": "Standard_ZRS"}, True),
    ("az_vm", "auto_shutdown", {}, {"power": "deallocated"}, False),  # a schedule is not in the resource list
])
def test_each_azure_choice_is_confirmed_by_what_the_resource_list_shows(family, choice, before, after, seen):
    check = azd.CHECKS.get((family, choice))
    assert bool(check and azd.confirmed(check, before, after, True)) is seen



def test_every_azure_check_names_a_choice_that_exists():
    for (family, choice), check in azd.CHECKS.items():
        assert choice in {c["key"] for c in made.CHOICES[family]}, (family, choice)
        assert azd.confirmed(check, {}, {}, True) in (True, False)


def test_an_azure_change_that_is_undone_is_noticed():
    assert azd.came_back("size", {"size": "D4"}, {"size": "D4"}) and not azd.came_back("size", {"size": "D4"}, {"size": "D2"})
    assert azd.came_back("serverless", {}, {"serverless": False}) and azd.came_back("redundancy", {}, {"sku": "Standard_GRS"})
    assert azd.came_back("license", {}, {"license": None}) and not azd.came_back("gone", {}, None)



def test_two_owners_must_both_say_yes_and_either_can_keep_it():
    """29 December 2026: some changes need two people; each gets their own link."""
    conn = db()
    with pytest.raises(ValueError, match="at most 2 owners"):
        made.decide(conn, EC2, {"choice": "stop", "owner": "a@example.com, b@example.com, c@example.com", "ask_owner": True}, "amy", True, TODAY, NOW)
    d = made.decide(conn, EC2, {"choice": "stop", "owner": "A@example.com, b@example.com", "ask_owner": True}, "amy", True, TODAY, NOW)
    assert (d["owner"], d["owners"]) == ("a@example.com", ["a@example.com", "b@example.com"])
    d, tokens = made.ask(conn, EC2["id"], "amy", NOW)
    assert sorted(tokens) == ["a@example.com", "b@example.com"] and tokens["a@example.com"] != tokens["b@example.com"]
    subject, text = made.owner_email(d, "https://x/owner/answer?t=1", "amy", False, "a@example.com")
    assert "b@example.com is asked too; the change goes ahead only if you both say yes." in text and "Not the owner?" in text
    half = made.answer(conn, tokens["a@example.com"], True, "", NOW)
    assert half["status"] == "waiting_owner" and half["approved_by"] is None
    again = made.ask(conn, EC2["id"], "CostLens", NOW, reminder=True)[1]  # a reminder goes only to the one who has not answered
    assert list(again) == ["b@example.com"]
    both = made.answer(conn, again["b@example.com"], True, "", NOW)
    assert (both["status"], both["approved_by"], both["approval_note"]) == ("approved", "a@example.com and b@example.com", "Owners confirmed; needs no other approval")
    other = db()
    made.decide(other, EC2, {"choice": "stop", "owner": "a@example.com b@example.com", "ask_owner": True}, "amy", True, TODAY, NOW)
    _, tokens = made.ask(other, EC2["id"], "amy", NOW)
    kept = made.answer(other, tokens["b@example.com"], False, "Needed for the audit", NOW)
    assert kept["status"] == "kept" and "b@example.com" in kept["note"] and made.by_token(other, tokens["a@example.com"])[0] is None


def test_someone_who_is_not_the_owner_names_who_is():
    """A stale owner tag, or someone who moved team: they name the owner, who is asked instead with a link of their own."""
    conn = db()
    d, token = asked(conn)
    with pytest.raises(ValueError, match="email address"):
        made.hand_over(conn, token, "not an email", NOW)
    d, owner, fresh = made.hand_over(conn, token, "New@Example.com", NOW)
    assert (owner, d["owner"], d["owners"]) == ("new@example.com", "new@example.com", ["new@example.com"])
    assert made.by_token(conn, token)[0] is None and made.by_token(conn, fresh)[1] == "new@example.com"
    assert "said they are not the owner and named new@example.com" in json.dumps(d["history"])
    assert made.answer(conn, fresh, True, "", NOW)["status"] == "approved"
    loop = db()
    _, token = asked(loop)
    for i in range(made.MAX_HANDOVERS):
        _, _, token = made.hand_over(loop, token, f"p{i}@example.com", NOW)
    with pytest.raises(ValueError, match="passed on too often"):
        made.hand_over(loop, token, "last@example.com", NOW)


def test_the_owner_is_offered_from_the_resource_owner_tag(monkeypatch):
    from costlens import cloud_app
    asked = []
    monkeypatch.setattr(cloud_app, "cached_dimensions", lambda: {"tags": {"Owner": ["x"], "team": ["y"], "env": ["prod"]}})

    def query(raw):
        asked.append((raw["group_by"], raw["filters"]))
        return {"series": [{"name": "Priya@Example.com"}]} if raw["group_by"] == "tag:Owner" else {"series": [{"name": "payments"}]}
    monkeypatch.setattr(cloud_app, "query", query)
    rec = {"resource_id": "i-0abc", "resource_arn": "arn:aws:ec2:us-east-1:1:instance/i-0abc"}
    assert cloud_app.owner_from_tags(rec) == {"tag": "Owner", "value": "Priya@Example.com", "email": "priya@example.com"}
    assert asked[0] == ("tag:Owner", {"resource": ["arn:aws:ec2:us-east-1:1:instance/i-0abc", "i-0abc"]})
    monkeypatch.setattr(cloud_app, "query", lambda raw: {"series": [{"name": "(untagged)"}]} if raw["group_by"] == "tag:Owner" else {"series": [{"name": "payments"}]})
    assert cloud_app.owner_from_tags(rec) == {"tag": "team", "value": "payments"}  # not an address: a hint, never filled in as the owner
    monkeypatch.setattr(cloud_app, "cached_dimensions", lambda: {"tags": {"env": ["prod"]}})
    assert cloud_app.owner_from_tags(rec) == {}


def test_the_owner_summary_comes_back_through_the_client(monkeypatch):
    """Seen live on 29 December 2026: the runtime answered without "result", so every summary was dropped."""
    from costlens import cloud_app
    from costlens.agent import cloud_runtime
    from costlens.agent.investigator import ModelTurn

    class Writer:
        def create(self, system, messages, tools):
            return ModelTurn("end_turn", [{"type": "text", "text": "Moving it to gp3 saves about $1.60 a month."}])
    from types import SimpleNamespace
    monkeypatch.setattr(cloud_app, "local_runtime", lambda: True)
    monkeypatch.setattr(cloud_app, "backend", lambda: SimpleNamespace(currency="USD"))
    monkeypatch.setattr(cloud_app, "LocalTools", lambda made: None)
    monkeypatch.setattr(cloud_runtime, "make_client", lambda: Writer())
    assert cloud_app.owner_brief("Change: Move to gp3\nExpected saving: About $1.60 a month") == "Moving it to gp3 saves about $1.60 a month."


def test_people_are_shown_by_email_never_by_their_sign_in_id(monkeypatch, tmp_path):
    """Seen live on 29 December 2026: "Decided by e4b80458-e011-…". The stored id stays; the page shows the email."""
    from costlens import server as web
    from costlens.workflow import users
    uid = "e4b80458-e011-7076-786e-d2cf2dc179e7"
    monkeypatch.setattr(users, "available", lambda: True)
    monkeypatch.setattr(users, "client", lambda: None)
    monkeypatch.setattr(users, "pool", lambda: "p")
    monkeypatch.setattr(users, "listing", lambda c, p: [{"id": "x", "sub": uid, "email": "eswanth@gradientm.com"}])
    httpd = web.serve(str(tmp_path / "s.sqlite"), "127.0.0.1", 0)
    try:
        named = httpd.RequestHandlerClass._named
        d = {"decided_by": uid, "approved_by": "eswanth@gradientm.com", "history": [{"what": "decided", "by": uid}, {"what": "asked", "by": "CostLens"}]}
        shown = named(d)
        assert shown["decided_by"] == "eswanth@gradientm.com" and shown["history"][0]["by"] == "eswanth@gradientm.com" and shown["history"][1]["by"] == "CostLens"
        assert d["decided_by"] == uid and named([d, None])[1] is None
        monkeypatch.setattr(users, "listing", lambda c, p: [])
        assert named(d)["decided_by"] == "a CostLens user"
    finally:
        httpd.server_close()
