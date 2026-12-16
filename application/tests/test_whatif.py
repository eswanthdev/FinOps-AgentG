"""What-if: exact arithmetic on what is still running, honest answers for the rest, and questions in plain words."""
from datetime import date, datetime

import pytest

from costlens.agent.interpreter import Vocabulary
from costlens.agent.whatif import read
from costlens.query import whatif as w
from costlens.query.model import QueryError
from tests.test_scoped_athena import backend
from tests.test_ui import app_url, browser, page, pytestmark as needs_browser

USD, NOW = 10**9, datetime(2026, 12, 16)
VOCAB = Vocabulary(["AmazonEC2", "AWSELB", "AWSCostExplorer", "AmazonBedrock", "AmazonS3", "AmazonVPC"], {"1": "Main"}, ["us-east-1", "eu-central-1"], [], {"user:app": ["costlens"]})


def line(usage="BoxUsage:t3.small", service="AmazonEC2", resource="i-1", nanos=240 * USD, first="2026-12-06 00", last="2026-12-15 23", hours=240, week=None, covered=False, region="us-east-1"):
    return {"resource": resource, "service": service, "usage_type": usage, "operation": "Run", "region": region, "account": "1", "covered": covered, "nanos": nanos, "first": first, "last": last,
            "hours": hours, "week": week or [[0, nanos]]}


def run(lines, action="stop", prices=None, seen=None, **more):
    facts = {"lines": lines, "latest": "2026-12-15 23", "seen": len(lines) if seen is None else seen}
    return w.assess(facts, w.validate({"action": action, "label": "EC2", **more}), NOW, prices)


def test_stopping_a_server_keeps_its_disk():
    disk = line("EBS:VolumeUsage.gp3", resource="vol-1", nanos=24 * USD)
    r = run([line(), disk])
    assert r["totals"]["now"] == "$803.00" and r["totals"]["saving"] == "$730.00" and r["totals"]["after"] == "$73.00"  # $1 and $0.10 an hour, 730 hours
    assert r["totals"]["rest_of_month"] == "$384.00" and r["totals"]["year"] == "$8,760.00"  # 16 days left
    assert "$73.00 a month stays" in r["notes"][0] and r["checks"][0]["name"] == "Server"
    assert run([line(), disk], "delete")["totals"]["after"] == "$0.00"
    assert run([disk])["totals"]["after"] == "$0.00"  # a disk alone cannot be paused: stopping means deleting


def test_hours_off():
    off = {"night": True, "weekend": True, "start": 20, "end": 8}
    r = run([line(), line("LoadBalancerUsage", "AWSELB", "lb", 24 * USD)], "hours", off=off)
    assert r["totals"]["saving"] == "$469.29"  # 108 of 168 hours off
    assert [i["why"] for i in r["items"]] == ["", "Runs until it is deleted. It has no off switch."]
    assert sum(w.off_minutes({**off, "weekend": False}, 330)) == 7 * 12 * 60 and w.off_minutes({**off, "weekend": False}, 330)[2] == 30  # 08:00 in India is 02:30 UTC
    day = line(hours=80, first="2026-12-01 08", last="2026-12-15 19", week=[[8, 120 * USD], [9, 120 * USD]])  # it already runs only by day
    assert run([day], "hours", off={**off, "weekend": False})["totals"]["saving"] == "$0.00"


def test_what_has_stopped_is_not_a_saving():
    gone = line(resource="i-old", last="2026-12-15 10", hours=227)
    r = run([gone])
    assert r["state"] == "ended" and "15 December, 10:00 UTC" in r["lead"] and not r["items"]
    both = run([gone, line()])
    assert both["count"] == 1 and both["ended"][0]["name"] == "i-old" and "already stopped" in " ".join(both["notes"])


def test_no_charge_says_zero():
    r = run([], label="CloudTrail", topic="CloudTrail")
    assert r["state"] == "free" and "would save $0.00" in r["lead"] and "first copy" in r["notes"][0]
    assert "costs nothing" in run([], seen=4)["lead"]


def test_commitments_are_not_saved_and_percent_is_exact():
    assert run([line(covered=True)])["totals"]["saving"] == "$0.00"
    up = run([line()], "percent", percent=50)
    assert up["totals"]["more"] and up["totals"]["after"] == "$1,095.00" and "pay about $365.00 more" in up["lead"]


def test_switching_type_and_region_uses_list_prices():
    s = w.validate({"action": "type", "to": "smaller"})
    wanted = w.wanted_prices([line()], s)
    assert [p["usage_type"] for p in wanted] == ["BoxUsage:t3.small", "BoxUsage:t3.micro"]
    key = lambda usage, region="us-east-1": ("AmazonEC2", usage, "Run", region)
    prices = {key("BoxUsage:t3.small"): "0.0208", key("BoxUsage:t3.micro"): "0.0104", key("EUC1-BoxUsage:t3.small", "eu-central-1"): "0.0240"}
    assert run([line()], "type", prices, to="smaller")["totals"]["after"] == "$365.00"
    assert run([line()], "region", prices, to="eu-central-1")["totals"]["after"] == "$842.31"
    assert "Arm image" in run([line()], "type", {**prices, key("BoxUsage:t4g.small"): "0.0168"}, to="t4g.small")["checks"][0]["text"]
    missing = run([line()], "type", {}, to="graviton")
    assert missing["totals"]["saving"] == "$0.00" and "no single list price" in missing["lead"]
    assert w._with_type(line("InstanceUsage:db.m5.large", "AmazonRDS"), "graviton") == "InstanceUsage:db.m7g.large"
    assert w._with_type(line("EBS:VolumeUsage.gp2"), "gp3") == "EBS:VolumeUsage.gp3"


@pytest.mark.parametrize("raw", [{"action": "run"}, {"action": "percent", "percent": 1.5}, {"action": "type", "to": "t3.micro' OR 1=1"}, {"action": "region", "to": "moon"}, {"words": ["x' OR '1"]},
                                 {"topic": "made up"}, {"action": "hours", "off": {}}, {"filters": {"nope": ["1"]}}, {"items": [1]}])
def test_a_scenario_is_checked(raw):
    with pytest.raises(QueryError):
        w.validate(raw)


@pytest.mark.parametrize("question, action, subject", [
    ("What if I stop this cloud trial, additional trail?", "stop", "CloudTrail"), ("what if we turn the servers off at night", "hours", "EC2"), ("what if I delete the load balancer", "delete", "Load balancers"),
    ("what if I stop cost explorer", "stop", "Cost Explorer"), ("how much would we save by switching off everything in eu-central-1", "stop", "everything in eu-central-1"),
    ("what if we move gp2 to gp3", "type", "gp2 storage"), ("what if bedrock usage doubles", "percent", "Bedrock"), ("what if I move everything to Mumbai", "region", "everything")])
def test_questions(question, action, subject):
    s = read(question, VOCAB)
    assert (s["action"], s["label"]) == (action, subject)
    w.validate(s)


def test_names_hours_and_follow_ups():
    assert read("what if i stop the costlens_coordinator", VOCAB)["words"] == ["costlens_coordinator"]
    assert read("what if I only run EC2 from 9am to 6pm", VOCAB)["off"] == {"night": True, "weekend": False, "start": 18, "end": 9}
    last = read("what if I stop EC2", VOCAB)
    assert read("and only at weekends?", VOCAB, last=last)["topic"] == "EC2"
    for other in ("Show EC2 cost last month", "Why did cost increase last month?", "How can I reduce EC2 cost?", "Cost by account"):
        assert read(other, VOCAB) is None and read(other, VOCAB, last=last) is None
    picked, matched = w.choose({"lines": [line(resource="arn:x/costlens_coordinator-1"), line()]}, {"words": ["costlens_coordinator"]})
    assert len(picked) == 1 and matched


def test_athena_text_is_always_quoted(backend):
    backend._execute = lambda source, sql, params: (sent.update(sql=sql, params=params), ([{"latest": "2026-12-15 23", "seen": "0", "foreign_rows": "0", "nanos": None}], {}))[1]
    sent = {}
    facts = w.athena_facts(backend, {"region": ["it's"]}, ["i-123"], "Load balancers", date(2026, 12, 16))
    assert facts["lines"] == [] and "'it''s'" in sent["params"] and "it's" not in sent["sql"] and "'(?i)LoadBalancerUsage|LCUUsage'" in sent["sql"]
    with pytest.raises(ValueError):
        w.athena_facts(backend, {}, ["a' OR 1"], "", date(2026, 12, 16))


@needs_browser
def test_ask_change_and_choose(page):
    """The test database is empty, so the answers come from the same calculation over the lines above."""
    import json
    sent = []

    def answer(route):
        scenario = json.loads(route.request.post_data)["scenario"]
        sent.append(scenario)
        lines = [line(), line("EBS:VolumeUsage.gp3", resource="vol-1", nanos=24 * USD), line(resource="i-old", last="2026-12-15 10", hours=227)]
        route.fulfill(status=200, content_type="application/json", body=json.dumps(w.assess({"lines": lines, "latest": "2026-12-15 23", "seen": 3}, w.validate(scenario), NOW)))
    page.route("**/api/whatif", answer)
    checks = {"status": "ok", "total": 1, "summary": "Checked 1 of 1 item in AWS: 1 in use or blocked.", "checks": [{"id": "1|AmazonEC2|vol-1", "name": "vol-1", "verdict": "stop", "saving": "$73.00",
              "headline": "You cannot delete it now: it is attached to checkout-api.", "facts": ["It was written 480 times."], "steps": [], "unknown": [], "chain": [{"kind": "Disk", "name": "vol-1", "state": "attached"}, {"kind": "Server", "name": "checkout-api", "state": "running"}]}]}
    page.route("**/api/whatif/check", lambda route: route.fulfill(status=200, content_type="application/json", body=json.dumps(checks)))
    page.locator("#question").fill("What if I stop EC2 at night?")
    page.keyboard.press("Enter")
    card = page.locator(".msg .whatif")
    card.locator(".whatif-bars").wait_for()
    assert "You would save about $365.00 a month" in card.inner_text() and sent[0]["off"]["night"] is True
    card.locator(".controls select").first.select_option("delete")
    card.get_by_text("You would save about $803.00 a month").wait_for()
    assert "off" not in sent[-1] and "Already stopped: 1" in card.inner_text()
    page.locator('[data-tab="whatif"]').click()
    page.locator("#whatifPage").get_by_text("Choose one or more items below").wait_for()
    page.locator("#whatifPage").get_by_label("Include vol-1").check()
    page.locator("#whatifPage").get_by_text("You would save about $73.00 a month").wait_for()
    assert sent[-1]["items"] == ["1|AmazonEC2|vol-1"]
    page.locator("#whatifPage").get_by_text("You cannot delete it now").wait_for()
    assert page.locator("#whatifPage .whatif-chain li").all_inner_texts()[1].startswith("Server")
    assert page.locator('#whatifPage tr[data-item="1|AmazonEC2|vol-1"] .status-pill').inner_text() == "In use or blocked"
