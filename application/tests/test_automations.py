"""Actions: standing clean-up rules. This release only watches, so nothing here may ever call AWS to change something."""
import inspect
import sqlite3
from datetime import datetime, timedelta, timezone
from decimal import Decimal

import pytest

from costlens.store import SCHEMA
from costlens.workflow import automations as rules

NOW = datetime(2026, 12, 21, 9, 0, tzinfo=timezone.utc)
VOLUMES = {"kind": "unattached_volume", "name": "Unattached disks"}


def db():
    conn = sqlite3.connect(":memory:")
    conn.executescript(SCHEMA)
    return conn


def volume(i, state="available", **more):
    return {"service": "ebs", "account": "111111111111", "region": "us-east-1", "resource_id": f"vol-{i:08x}", "state": state, "volume_type": "gp2", "size_gib": 100, **more}


def account(*records, complete=True, kind="ebs"):
    return {kind: {"records": list(records), "errors": [], "complete": complete}}


def test_a_rule_holds_exactly_what_it_may_and_only_watches():
    spec = rules.clean({**VOLUMES, "accounts": ["222222222222", "111111111111"], "tags": {"environment": ["dev", "dev"]}})
    assert spec == {"kind": "unattached_volume", "name": "Unattached disks", "mode": "watch", "schedule": "daily", "accounts": ["111111111111", "222222222222"], "regions": [],
                    "tags": {"environment": ["dev"]}, "cap": 20, "wait_days": 7, "snapshot_days": 30}
    assert "wait_days" not in rules.clean({"kind": "old_volume_type", "name": "x"}) and "snapshot_days" not in rules.clean({"kind": "unused_address", "name": "x"})


@pytest.mark.parametrize("change", [{"mode": "act"}, {"mode": "delete"}, {"kind": "terminate_everything"}, {"name": ""}, {"cap": 0}, {"cap": 101}, {"cap": "5"}, {"wait_days": 0}, {"snapshot_days": 1},
                                    {"schedule": "hourly"}, {"accounts": ["12"]}, {"regions": ["everywhere"]}, {"tags": {"a": []}}, {"tags": {"a": "dev"}}, {"extra": 1}])
def test_anything_else_and_any_mode_but_watch_is_refused(change):
    with pytest.raises(ValueError):
        rules.clean({**VOLUMES, **change})


def test_a_rule_that_stops_servers_must_name_their_tags():
    office = next(c for c in rules.catalog() if c["kind"] == "office_hours")
    assert office["needs_tags"] is True and office["default_tags"] == {"nightly-shutdown": ["true"]}
    assert all(c["needs_tags"] is False for c in rules.catalog() if c["kind"] != "office_hours")
    with pytest.raises(ValueError, match="never applies to every server"):
        rules.clean({"kind": "office_hours", "name": "Nights"})
    spec = rules.clean({"kind": "office_hours", "name": "Nights", "tags": {"environment": ["dev"]}})
    assert (spec["stop_hour"], spec["start_hour"], spec["weekend_off"]) == (20, 8, True) and rules.off_share(spec) == Decimal(108) / Decimal(168)  # 12 hours on 5 nights and 48 at the weekend
    assert rules.off_share({**spec, "weekend_off": False}) == Decimal(84) / Decimal(168)
    with pytest.raises(ValueError):
        rules.clean({"kind": "office_hours", "name": "x", "tags": {"a": ["b"]}, "stop_hour": 8, "start_hour": 8})


def test_waiting_is_counted_from_the_first_time_a_resource_was_seen_and_forgotten_when_it_is_attached_again():
    conn, spec = db(), rules.clean(VOLUMES)
    rules.note_seen(conn, account(volume(1), volume(2), volume(3, "in-use")), NOW - timedelta(days=8))
    rules.note_seen(conn, account(volume(1), volume(2, "in-use"), volume(4)), NOW - timedelta(days=3))  # 2 was attached again, 4 is new
    rules.note_seen(conn, account(volume(1), volume(2), volume(4)), NOW)  # 2 is free again: its clock starts over
    found = rules.evaluate(spec, account(volume(1), volume(2), volume(4), volume(3, "in-use")), rules.first_seen(conn), NOW)
    assert [(i["id"], i["days"]) for i in found["would_act"]] == [("vol-00000001", 8)] and found["would_act"][0]["since"] == "2026-12-13"
    assert [(i["id"], i["days"]) for i in found["waiting"]] == [("vol-00000004", 3), ("vol-00000002", 0)] and found["complete"] is True


def test_a_part_of_the_account_that_could_not_be_read_forgets_nothing():
    conn = db()
    rules.note_seen(conn, account(volume(1)), NOW - timedelta(days=9))
    rules.note_seen(conn, account(complete=False), NOW)  # the read failed half way: the disk is not known to be attached
    assert rules.first_seen(conn)[("unattached_volume", "111111111111", "vol-00000001")] == NOW - timedelta(days=9)


def test_scope_the_keep_tag_and_the_cap_hold_a_rule_back():
    conn = db()
    disks = [volume(1), volume(2, region="eu-west-1"), volume(3, account="222222222222"), volume(4, tag_environment="prod"), volume(5, tag_environment="dev"),
             volume(6, tag_environment="dev", tag_costlens_keep=""), volume(7, tag_environment="dev"), volume(8, tag_environment="dev", tag_name="old data")]
    rules.note_seen(conn, account(*disks), NOW - timedelta(days=30))
    seen = rules.first_seen(conn)
    everywhere = rules.evaluate(rules.clean(VOLUMES), account(*disks), seen, NOW)
    assert len(everywhere["would_act"]) == 7 and everywhere["kept"] == 1  # the keep tag wins even with an empty value
    narrow = rules.evaluate(rules.clean({**VOLUMES, "accounts": ["111111111111"], "regions": ["us-east-1"], "tags": {"environment": ["dev"]}, "cap": 2}), account(*disks), seen, NOW)
    assert [i["id"] for i in narrow["would_act"]] == ["vol-00000005", "vol-00000007", "vol-00000008"] and narrow["over_cap"] == 1 and narrow["kept"] == 1
    assert narrow["would_act"][2]["name"] == "old data" and narrow["would_act"][0]["what"] == "100 GiB gp2"


def test_each_kind_looks_for_its_own_state():
    addresses = account({"account": "111111111111", "region": "us-east-1", "resource_id": "eipalloc-1", "associated": False, "public_ip": "198.51.100.7"},
                        {"account": "111111111111", "region": "us-east-1", "resource_id": "eipalloc-2", "associated": True}, kind="public_ip")
    conn = db()
    rules.note_seen(conn, addresses, NOW - timedelta(days=7))
    found = rules.evaluate(rules.clean({"kind": "unused_address", "name": "x"}), addresses, rules.first_seen(conn), NOW)
    assert [(i["id"], i["what"]) for i in found["would_act"]] == [("eipalloc-1", "198.51.100.7")]
    gp3 = rules.evaluate(rules.clean({"kind": "old_volume_type", "name": "x"}), account(volume(1, "in-use"), volume(2, "in-use", volume_type="gp3"), volume(3, "deleting")), {}, NOW)
    assert [i["id"] for i in gp3["would_act"]] == ["vol-00000001"] and "days" not in gp3["would_act"][0]  # no waiting for a change without loss
    servers = account({"account": "111111111111", "region": "us-east-1", "resource_id": "i-1", "state": "running", "instance_type": "t3.large", "tag_environment": "dev"},
                      {"account": "111111111111", "region": "us-east-1", "resource_id": "i-2", "state": "stopped", "tag_environment": "dev"},
                      {"account": "111111111111", "region": "us-east-1", "resource_id": "i-3", "state": "running", "tag_environment": "prod"}, kind="ec2")
    nights = rules.evaluate(rules.clean({"kind": "office_hours", "name": "x", "tags": {"environment": ["dev"]}}), servers, {}, NOW)
    assert [(i["id"], i["what"]) for i in nights["would_act"]] == [("i-1", "t3.large")]
    assert rules.evaluate(rules.clean(VOLUMES), {}, {}, NOW)["notes"] == ["These resources could not be read."]
    tagged = account({"account": "111111111111", "region": "us-east-1", "resource_id": "i-4", "state": "running", "tag_nightly_shutdown": "true"},
                     {"account": "111111111111", "region": "us-east-1", "resource_id": "i-5", "state": "running", "tag_nightly_shutdown": "false"},
                     {"account": "111111111111", "region": "us-east-1", "resource_id": "i-6", "state": "running"}, kind="ec2")
    only = rules.evaluate(rules.clean({"kind": "office_hours", "name": "x", "tags": {"nightly-shutdown": ["true"]}}), tagged, {}, NOW)
    assert [i["id"] for i in only["would_act"]] == ["i-4"]  # only servers tagged nightly-shutdown: true


def test_money_comes_from_the_bill_and_a_resource_the_bill_does_not_name_has_none():
    conn, spec = db(), rules.clean({**VOLUMES, "cap": 2})
    disks = [volume(1), volume(2), volume(3)]
    rules.note_seen(conn, account(*disks), NOW - timedelta(days=10))
    found = rules.evaluate(spec, account(*disks), rules.first_seen(conn), NOW)
    asked = []
    def bill(resources):
        asked.extend(resources)
        return {"costs": [{"nanos": 8_000_000_000}, None, {"nanos": 5_000_000_000}]}
    rules.price(spec, found, bill)
    assert asked[0] == {"kind": "ebs", "account": "111111111111", "id": "vol-00000001"}
    assert [(i.get("cost_cents"), i.get("saving_cents")) for i in found["would_act"]] == [(800, 800), (None, None), (500, 500)]
    assert (found["saving_cents"], found["priced"], found["unpriced"]) == (800, 1, 1)  # only the two inside the cap count, and one of them is not on the bill
    gp3 = rules.clean({"kind": "old_volume_type", "name": "x"})
    moved = rules.evaluate(gp3, account(volume(1, "in-use")), {}, NOW)
    rules.price(gp3, moved, lambda r: {"costs": [{"nanos": 10_000_000_000}]})
    assert moved["would_act"][0]["saving_cents"] == 200 and moved["saving_cents"] == 200  # a fifth of what the disk costs now
    unknown = rules.evaluate(spec, account(*disks), rules.first_seen(conn), NOW)
    rules.price(spec, unknown, lambda r: 1 / 0)
    assert unknown["saving_cents"] is None  # the bill could not be read: no figure, and the rule is still shown
    rules.price(spec, unknown, None)
    assert unknown["saving_cents"] is None


def test_a_check_reads_the_account_once_and_keeps_one_run_a_day_a_week_or_a_month():
    conn, asked = db(), []
    daily = rules.save(conn, "amy", VOLUMES, "2026-12-01T00:00:00+00:00")
    weekly = rules.save(conn, "amy", {"kind": "old_volume_type", "name": "To gp3", "schedule": "weekly"}, "2026-12-01T00:00:01+00:00")
    def survey(kinds):
        asked.append(set(kinds))
        return {**account(volume(1), volume(2, "in-use")), **account(kind="public_ip")}
    bill = lambda resources: {"costs": [{"nanos": 3_000_000_000} for _ in resources]}
    rules.check_all(conn, survey, bill, NOW - timedelta(days=9))
    assert asked == [{"ebs", "public_ip"}] and rules.latest(conn, daily["id"])["would_act"] == [] and rules.latest(conn, daily["id"])["waiting_count"] == 1
    rules.check_all(conn, survey, bill, NOW - timedelta(hours=2))
    done = rules.check_all(conn, survey, bill, NOW)
    assert done == {"rules": 2, "would_act": 3}  # the unattached disk, and both disks for gp3
    first = rules.latest(conn, daily["id"])
    assert first["would_act_count"] == 1 and first["saving_cents"] == 300 and first["would_act"][0]["days"] == 9
    assert [r["period"] for r in rules.runs(conn, daily["id"])] == ["2026-12-21", "2026-12-12"] and [r["period"] for r in rules.runs(conn, weekly["id"])] == ["2026-W52", "2026-W50"]
    rules.check_all(conn, survey, bill, NOW, only=weekly["id"])
    assert len(asked) == 4 and rules.period("monthly", NOW) == "2026-12"
    assert (rules.next_run("daily", NOW), rules.next_run("weekly", NOW), rules.next_run("monthly", NOW)) == ("2026-12-22", "2026-12-28", "2027-01-01")


def test_the_clock_for_waiting_starts_before_the_first_rule_exists():
    conn = db()
    assert rules.check_all(conn, lambda kinds: {**account(volume(1)), **account(kind="public_ip")}, None, NOW) == {"rules": 0, "would_act": 0}
    assert ("unattached_volume", "111111111111", "vol-00000001") in rules.first_seen(conn)


def test_saving_changing_and_removing_a_rule():
    conn = db()
    saved = rules.save(conn, "amy", VOLUMES, "2026-12-01T00:00:00+00:00")
    changed = rules.save(conn, "ben", {**VOLUMES, "id": saved["id"], "wait_days": 14}, "2026-12-02T00:00:00+00:00")
    assert changed["id"] == saved["id"] and [(r["wait_days"], r["updated_by"]) for r in rules.stored(conn)] == [(14, "ben")]
    with pytest.raises(ValueError):
        rules.save(conn, "amy", {**VOLUMES, "id": "nope"}, "x")
    rules.remove(conn, saved["id"], "amy", "2026-12-03T00:00:00+00:00")
    assert rules.stored(conn) == []
    with pytest.raises(ValueError):
        rules.remove(conn, saved["id"], "amy", "x")


def test_nothing_in_this_release_can_change_aws_and_nothing_is_offered_to_the_agent():
    source = inspect.getsource(rules)
    for word in ("boto3", "delete_volume", "create_snapshot", "release_address", "modify_volume", "stop_instances", "start_instances", ".client("):
        assert word not in source, word
    assert rules.MODES == ("watch",)
    from costlens.agent import cloud_tools
    assert "automation" not in inspect.getsource(cloud_tools)
    assert {c["kind"] for c in rules.catalog()} == {"unattached_volume", "unused_address", "old_volume_type", "office_hours"} and all("share" not in c for c in rules.catalog())


from .test_server import call, server  # noqa: E402,F401 - fixtures


def test_the_routes_list_save_refuse_acting_and_remove(server):  # noqa: F811
    status, found, _ = call(server, "GET", "/api/automations")
    assert status == 200 and found["rules"] == [] and found["acting"] is False and found["keep_tag"] == "costlens:keep" and len(found["catalog"]) == 4
    assert call(server, "POST", "/api/automations", {**VOLUMES, "mode": "act"})[0] == 400
    status, saved, _ = call(server, "POST", "/api/automations", VOLUMES)
    assert status == 200 and saved["id"]
    status, found, _ = call(server, "GET", "/api/automations")
    assert [(r["name"], r["mode"], r["next_run"] > "2026") for r in found["rules"]] == [("Unattached disks", "watch", True)]
    assert call(server, "POST", "/api/automations/check", {"id": "nope"})[0] == 400
    assert call(server, "POST", "/api/automations/delete", {"id": saved["id"]})[0] == 200 and call(server, "GET", "/api/automations")[1]["rules"] == []
