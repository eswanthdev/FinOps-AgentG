"""What-if: exact arithmetic on what is still running, honest answers for the rest, and questions in plain words."""
import re
from datetime import date, datetime, timedelta

import pytest

from costlens.agent.interpreter import Vocabulary
from costlens.agent.whatif import read
from costlens.query import sections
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
    alone = run([disk])  # a disk cannot be paused, so stopping does not apply; deleting does
    assert alone["state"] == "misfit" and alone["totals"]["saving"] == "$0.00" and "Stored data cannot be stopped" in alone["lead"]
    assert alone["fit"] == {"stop": 0, "delete": 1, "hours": 0, "percent": 1, "type": 0, "region": 1, "of": 1} and alone["parts"] == ["storage"]


def test_only_changes_that_fit_are_offered():
    bucket = line("TimedStorage-ByteHrs", "AmazonS3", "logs-bucket", 30 * USD)
    nat = line("NatGateway-Hours", "AmazonEC2", "nat-1", 32 * USD)
    r = run([bucket], "hours", off={"night": True, "weekend": False, "start": 20, "end": 8})
    assert r["state"] == "misfit" and r["lead"] == "Switching off for some hours does not apply to EC2. Stored data costs the same, day and night."
    assert all(i["saving"] == "$0.00" for i in r["items"]) and r["fit"]["type"] == 1 and r["parts"] == ["storage"]
    assert run([nat], "stop")["lead"].endswith("It cannot be paused, only deleted.") and run([nat], "percent", percent=-30)["state"] == "misfit"
    assert run([nat], "delete")["totals"]["saving"] != "$0.00"
    mixed = run([line(), nat], "hours", off={"night": True, "weekend": False, "start": 20, "end": 8})
    assert mixed["state"] == "ok" and "This applies to 1 of 2 items. The others stay as they are." in mixed["notes"]
    assert run([line("x-input-tokens", "AmazonBedrock", "", 9 * USD)], "stop")["totals"]["after"] == "$0.00"  # stop using it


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
    card.locator(".whatif-talk").get_by_text("answered by the AI model", exact=False).wait_for()  # no model in tests
    page.locator("#question").fill("What if I delete EC2?")
    page.keyboard.press("Enter")
    card = page.locator(".msg .whatif").last
    card.get_by_text("You would save about $803.00 a month").wait_for()
    assert "off" not in sent[-1] and "Already stopped: 1" in card.inner_text()
    rows = [{"place": "storage/Disks", "items": 1, "now": 73 * USD}]
    page.route("**/api/whatif/sections", lambda route: route.fulfill(status=200, content_type="application/json", body=json.dumps(sections.overview(rows, "2026-12-15 23"))))
    page.evaluate("window.CostLensUI.showView('whatif')")  # What-if is part of Optimize, opened from its page
    page.locator('[data-section="storage"]').click()
    page.locator("#whatifPage").get_by_text("Choose one or more items below").wait_for()
    assert page.locator("#whatifPage .whatif-ask").count() == 0  # inside a section, only the card asks
    page.locator("#whatifPage").get_by_label("Include vol-1").check()
    page.locator("#whatifPage .whatif-check").first.wait_for()
    assert sent[-1]["items"] == ["1|AmazonEC2|vol-1"] and sent[-1]["action"] == "none"
    assert page.locator("#whatifPage .dash-lead").count() == 0  # no what-if heading for ticked items
    page.locator("#whatifPage").get_by_text("You cannot delete it now").wait_for()
    assert page.locator("#whatifPage .whatif-chain li").all_inner_texts()[1].startswith("Server")
    assert page.locator('#whatifPage tr[data-item="1|AmazonEC2|vol-1"] .status-pill').inner_text() == "In use or blocked"


# ------------------------------------------------------------------ sections
PLACES = [("AmazonEC2", "BoxUsage:t3.nano", "i-0ab", "compute", "Servers"), ("AmazonEC2", "USE1-AWS-Out-Bytes", "arn:aws:ec2:us-east-1:1:instance/i-0ab", "compute", "Servers"), ("AmazonEC2", "EBSOptimized:m5.large", "i-0ab", "compute", "Servers"),
          ("AmazonEC2", "EBS:VolumeUsage.gp3", "vol-1", "storage", "Disks"), ("AmazonEC2", "EUC1-EBS:SnapshotUsage", "arn:aws:ec2:eu-central-1:1:snapshot/snap-1", "storage", "Disk snapshots"),
          ("AmazonEC2", "NatGateway-Bytes", "arn:aws:ec2:us-east-1:1:natgateway/nat-1", "network", "NAT gateways"), ("AmazonEC2", "DataTransfer-Out-Bytes", "arn:aws:ec2:us-east-1:1:natgateway/nat-1", "network", "NAT gateways"),
          ("AmazonEC2", "DataTransfer-Regional-Bytes", "", "network", "Data transfer"), ("AWSELB", "LCUUsage", "arn:aws:elasticloadbalancing:us-east-1:1:loadbalancer/app/x/1", "network", "Load balancers"),
          ("AmazonVPC", "PublicIPv4:IdleAddress", "arn:aws:ec2:us-east-1:1:elastic-ip/eipalloc-1", "network", "Public IP addresses"), ("AmazonApiGateway", "ApiGatewayRequest", "", "network", "AmazonApiGateway"),
          ("AmazonS3", "DataTransfer-Out-Bytes", "bucket-vol-1", "storage", "S3 buckets"), ("AmazonECR", "TimedStorage-ByteHrs", "", "storage", "Container images"), ("AmazonECS", "Fargate-vCPU-Hours", "", "compute", "Containers"),
          ("AmazonBedrock", "x-input-tokens", "", "ai", "AI models"), ("AmazonBedrockAgentCore", "Runtime:Memory", "", "ai", "AI agents"), ("AmazonQ", "x", "", "ai", "AmazonQ"), ("AmazonQuickSight", "x", "", "analytics", "AmazonQuickSight"),
          ("AmazonCloudWatch", "CW:Requests", "", "monitoring", "AmazonCloudWatch"), ("awskms", "us-east-1-KMS-Keys", "", "security", "Encryption keys"), ("AmazonRDS", "RDS:GP3-Storage", "arn:aws:rds:us-east-1:1:db:shop", "databases", "Databases"),
          ("AmazonRDS", "RDS:ChargedBackupUsage", "arn:aws:rds:us-east-1:1:snapshot:old", "databases", "Database snapshots"), ("AWSCostExplorer", "APIRequest", "", "other", "AWSCostExplorer"), ("AmazonSNS", "Requests", "", "other", "AmazonSNS")]


@pytest.mark.parametrize("service, usage, resource, section, group", PLACES)
def test_every_line_has_one_place(service, usage, resource, section, group):
    assert sections.place(service, usage, resource) == (section, group)


def hours(usage, service, resource, cost, first, last, region="us-east-1", name=None):
    """One billing line for each hour."""
    at, out = datetime.fromisoformat(first), []
    while at <= datetime.fromisoformat(last):
        out.append({"code": service, "usage": usage, "resource": resource, "cost": cost, "at": at.isoformat(" "), "region": region, "name": name})
        at += timedelta(hours=1)
    return out


def duck(lines):
    """A backend that runs the Athena queries on a small table."""
    from tests.test_kpi_tracker import COLUMNS, backend as small, line as bill_line
    duckdb, sqlglot = pytest.importorskip("duckdb"), pytest.importorskip("sqlglot")
    columns, kinds = {**COLUMNS, "product_region_code": "string"}, {"string": "VARCHAR", "double": "DOUBLE", "timestamp": "TIMESTAMP", "map<string,string>": "MAP(VARCHAR, VARCHAR)"}
    db = duckdb.connect()
    db.execute("CREATE TABLE cur (" + ", ".join(f"{c} {kinds[k]}" for c, k in columns.items()) + ", billing_period VARCHAR)")
    for x in lines:
        row = {**bill_line(x["code"], x["usage"], x["cost"], resource=x["resource"]), "line_item_usage_start_date": x["at"], "product_region_code": x["region"], "resource_tags": {"user_name": x["name"]} if x["name"] else {}}
        values = [v2 for c in columns for v2 in ((list(row[c]), list(row[c].values())) if isinstance(row[c], dict) else (row[c],))]
        db.execute("INSERT INTO cur SELECT " + ", ".join("map(?, ?)" if k.startswith("map") else "?" for k in columns.values()) + ", ?", [*values, x["at"][:7]])

    def execute(source, sql, params):
        literals = iter(params)
        sql = re.sub(r"'(?:[^']|'')*'|\?", lambda m: next(literals) if m[0] == "?" else m[0], sql)  # a ? in quotes is not a parameter
        sql = re.sub(r"date_parse\((.+?), '%Y-%m-%d %H'\)", r"strptime(\1, '%Y-%m-%d %H')", sql)
        found = db.execute(sqlglot.transpile(sql, read="athena", write="duckdb")[0])
        names = [d[0] for d in found.description]
        return [{n: None if v is None else str(v).lower() if isinstance(v, bool) else str(v) for n, v in zip(names, r)} for r in found.fetchall()], {}
    made = small(execute)
    made._tables = {"cur": (columns, ["billing_period"])}
    made.scope.tag_keys = ("user_name",)
    return made


DAY = date(2026, 12, 16)
BILL = [*hours("BoxUsage:t3.nano", "AmazonEC2", "i-0aa", .01, "2026-12-10T00:00", "2026-12-15T23:00", name="shop-web"), *hours("USE1-AWS-Out-Bytes", "AmazonEC2", "i-0aa", .001, "2026-12-15T20:00", "2026-12-15T23:00"),
        *hours("BoxUsage:t3.nano", "AmazonEC2", "i-0bb", .02, "2026-12-01T00:00", "2026-12-10T00:00"), *hours("EBS:VolumeUsage.gp3", "AmazonEC2", "vol-0aa", .001, "2026-12-10T00:00", "2026-12-15T23:00"),
        *hours("Requests-Tier1", "AmazonS3", "bucket", .05, "2026-12-14T05:00", "2026-12-14T05:00"), *hours("CW:Requests", "AmazonCloudWatch", "", .003, "2026-12-15T05:00", "2026-12-15T05:00")]


def test_the_sections_add_up_to_their_items():
    b = duck(BILL)
    facts = w.athena_sections(b, DAY)
    made = sections.overview(facts["rows"], facts["latest"])
    found = {s["id"]: s for s in made["sections"]}
    assert facts["latest"] == "2026-12-15 23" and [k for k, s in found.items() if s["items"]] == ["compute", "storage", "monitoring"]
    assert found["compute"]["items"] == 1 and found["compute"]["kinds"][0]["name"] == "Servers"  # i-0bb has stopped, and the traffic belongs to its server
    for section in ("compute", "storage", "monitoring"):
        r = w.assess(w.athena_facts(b, {}, [], "", DAY, section), w.validate({"action": "stop", "section": section}), NOW)
        assert (r["totals"]["now"], r["count"]) == (found[section]["now"], found[section]["items"]), section
    disks = w.athena_facts(b, {}, [], "", DAY, "storage", "Disks")
    assert {x["resource"] for x in disks["lines"]} == {"vol-0aa"}
    assert {x["resource"] for x in w.athena_facts(b, {}, [], "", DAY, "compute", "", "shop")["lines"]} == {"i-0aa"} and not w.athena_facts(b, {}, [], "", DAY, "storage", "", "shop")["lines"]


def test_a_section_is_checked():
    for raw in ({"section": "moon"}, {"kind": "Servers"}, {"section": "compute", "kind": "x' OR 1"}, {"section": "compute", "find": "x' OR 1"}, {"section": 1}):
        with pytest.raises(QueryError):
            w.validate(raw)
    empty = w.assess({"lines": [], "latest": "2026-12-15 23", "seen": 0}, w.validate({"section": "compute", "find": "Shop", "items": []}), NOW)
    assert empty["lead"] == 'Nothing named "shop" in Compute in the last 30 days.'
    with pytest.raises(ValueError):
        w._narrow_section(None, "compute", "", "x' OR 1")


def test_questions_inside_a_section():
    last = w.validate({"action": "stop", "section": "compute", "items": []})
    ask = lambda q, last=last: w.validate(read(q, VOCAB, last=last, always=True))
    s = ask("what if I switch everything off at night?")
    assert (s["section"], s["kind"], s["items"], s["label"], s["action"]) == ("compute", "", None, "everything in Compute", "hours")
    s = ask("what if I move the servers to graviton")
    assert (s["kind"], s["label"], s["to"], s["topic"]) == ("Servers", "all servers", "graviton", "")
    s = ask("which ones look unused?")
    assert s["section"] == "compute" and s["items"] == []  # no change: the agent answers from the section
    ticked = w.validate({"action": "stop", "section": "compute", "items": ["1|AmazonEC2|i-1"]})
    assert ask("what if I switch them off at weekends?", ticked)["items"] == ["1|AmazonEC2|i-1"] and ask("what if I stop all of them?", ticked)["items"] is None
    assert ask("what if I delete the load balancers")["section"] == "" and ask("what if I stop shop-web-1")["words"] == ["shop-web-1"]  # it names something else
    assert ask("what if I stop everything in us-east-1")["label"] == "everything in Compute in us-east-1"


@needs_browser
def test_sections_on_the_page(page):
    import json
    posted, planned = [], []
    rows = [{"place": "compute/Servers", "items": 2, "now": 30 * USD}, {"place": "compute/Functions", "items": 4, "now": 1 * USD}, {"place": "storage/Disks", "items": 1, "now": 5 * USD}]
    page.route("**/api/whatif/sections", lambda route: route.fulfill(status=200, content_type="application/json", body=json.dumps(sections.overview(rows, "2026-12-15 23"))))

    def answer(route):
        posted.append(json.loads(route.request.post_data)["scenario"])
        route.fulfill(status=200, content_type="application/json", body=json.dumps(w.assess({"lines": [line(), line(resource="i-2")], "latest": "2026-12-15 23", "seen": 2}, w.validate(posted[-1]), NOW)))
    page.route("**/api/whatif", answer)
    page.on("request", lambda r: planned.append(json.loads(r.post_data)) if r.url.endswith("/api/dashboard/plan") else None)
    page.evaluate("window.CostLensUI.showView('whatif')")  # What-if is part of Optimize, opened from its page
    page.locator(".whatif-section").first.wait_for()
    assert page.locator(".whatif-section").count() == 2 and "Servers 2, Functions 4" in page.locator('[data-section="compute"]').get_attribute("title")
    assert page.locator(".whatif-small .whatif-section").count() == 2  # every section the same small chip: colour, name, monthly cost
    if __import__("os").environ.get("SHOTS"):
        for width in (1440, 390):
            page.set_viewport_size({"width": width, "height": 700})
            for scheme in ("light", "dark"):
                page.emulate_media(color_scheme=scheme)
                page.wait_for_timeout(500)
                page.screenshot(path=f"{__import__('os').environ['SHOTS']}/whatif-home-{width}-{scheme}.png")
        page.set_viewport_size({"width": 1280, "height": 900})
        page.emulate_media(color_scheme="light")
    assert page.locator("#whatifPage .whatif-ask").count() == 0 and page.locator("#whatifPage .followup").count() == 0  # no question box on the home page
    assert "null" not in page.locator("#whatifPage").inner_text()
    page.get_by_text("What is not shown here").click()
    assert "Nothing running in: Network" in page.locator("#whatifPage").inner_text()
    page.locator('[data-section="compute"]').click()
    page.get_by_text("Compute: running now").wait_for()
    page.locator(".whatif-chip", has_text="Servers").click()
    page.get_by_text("Servers: running now").wait_for()
    assert (posted[-1]["section"], posted[-1]["kind"], posted[-1]["items"]) == ("compute", "Servers", [])
    page.get_by_label("Find in Compute").fill("shop")
    page.keyboard.press("Enter")
    page.wait_for_function("() => document.querySelector('.whatif-find input').value === 'shop'")
    page.get_by_role("button", name="All 6").click()
    page.get_by_text("Compute: running now").wait_for()
    assert page.locator("#whatifPage .whatif-talk h4").inner_text() == "Ask about it"  # the chat is there before anything is ticked
    page.set_viewport_size({"width": 390, "height": 844})
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth + 1")
    page.get_by_role("button", name="← All sections").click()
    page.locator(".whatif-section").first.wait_for()
    assert not page.errors


@needs_browser
def test_the_sections_endpoint_answers(page):
    found = page.evaluate("fetch('/api/whatif/sections').then(async r => [r.status, await r.json()])")
    assert found[0] == 200 and len(found[1]["sections"]) == len(sections.SECTIONS)


def test_every_item_is_on_one_page():
    lines = [x for n in range(170) for x in hours("BoxUsage:t3.nano", "AmazonEC2", f"i-{n:04x}", .001 * (200 - n), "2026-12-15T20:00", "2026-12-15T23:00")]
    lines += [x for n in range(30) for x in hours("BoxUsage:t3.nano", "AmazonEC2", f"i-f{n:04x}", 5, "2026-12-01T00:00", "2026-12-01T03:00")] + hours("USE1-AWS-Out-Bytes", "AmazonEC2", "i-00a9", .0001, "2026-12-15T22:00", "2026-12-15T23:00")
    b, seen = duck(lines), []
    for page in (1, 2, 3):
        facts = w.athena_facts(b, {}, [], "", DAY, "compute", page=page)
        r = w.assess(facts, w.validate({"action": "stop", "section": "compute", "items": [], "page": page}), NOW)
        assert (r["running_items"], r["pages"], r["from"]) == (170, 3, 80 * (page - 1) + 1)
        seen += [i["resource"] for i in r["items"]]
        if page == 1:
            assert r["ended_count"] == 30 and len(r["ended"]) == 20 and len(r["items"]) == 80  # expensive items that stopped take no place on the page
    assert len(seen) == len(set(seen)) == 170 and seen[0] == "i-0000" and seen[-1] == "i-00a9"
    everything = w.assess(w.athena_facts(b, {}, [], "", DAY, "compute"), w.validate({"action": "stop", "section": "compute"}), NOW)
    assert everything["totals"]["now"] == sections.overview(w.athena_sections(b, DAY)["rows"], "x")["sections"][0]["now"]


def test_stopped_servers_show_what_stays(monkeypatch):
    from costlens import cloud_app
    from costlens.agent.orchestrator import Orchestrator
    from costlens.query import dependencies

    class Pages:
        def paginate(self, **wanted):
            assert wanted["Filters"][0]["Values"] == ["stopping", "stopped"]
            return [{"Reservations": [{"Instances": [{"InstanceId": "i-0a", "InstanceType": "m5.large", "Tags": [{"Key": "Name", "Value": "old-shop"}], "StateTransitionReason": "User initiated (2026-11-14 10:00:00 GMT)",
                                                       "BlockDeviceMappings": [{"Ebs": {"VolumeId": "vol-0aa"}}]}]}]}]

    class Ec2:
        def get_paginator(self, name):
            return Pages()

        def describe_addresses(self):
            return {"Addresses": [{"InstanceId": "i-0a", "AllocationId": "eipalloc-0a"}, {"AllocationId": "eipalloc-0b"}]}

    def clients(service, account, region):
        if account == "2":
            raise PermissionError
        return Ec2()
    servers, missed = dependencies.stopped(clients, [["1", "us-east-1"], ["2", "us-east-1"]])
    assert missed == [["2", "us-east-1"]] and servers[0]["since"] == "2026-11-14" and servers[0]["addresses"] == ["eipalloc-0a"]
    costs = w.athena_costs(duck([*BILL, *hours("PublicIPv4:IdleAddress", "AmazonVPC", "arn:aws:ec2:us-east-1:1:elastic-ip/eipalloc-0a", .005, "2026-12-10T00:00", "2026-12-15T23:00")]), ["vol-0aa", "eipalloc-0a", "x' OR 1"], DAY)
    assert {k: v["now"] for k, v in costs.items()} == {"vol-0aa": 730_000_000, "eipalloc-0a": 3_650_000_000} and costs["vol-0aa"]["item"] == "1|AmazonEC2|vol-0aa"
    monkeypatch.setattr(cloud_app, "enabled", lambda: True)
    monkeypatch.setattr(cloud_app, "cached_dimensions", lambda: {"account": [{"value": "1", "label": "Main"}]})
    monkeypatch.setattr(cloud_app, "stopped_servers", lambda: {"servers": servers, "costs": costs, "missed": missed})
    found = Orchestrator.stopped_servers(None)
    assert found["total"] == "$4.38" and found["servers"][0]["name"] == "old-shop" and [p["now"] for p in found["servers"][0]["parts"]] == ["$0.73", "$3.65"]


@needs_browser
def test_stopped_servers_accounts_and_pages(page):
    import json
    posted, asked = [], []
    rows = [{"place": "compute/Servers", "items": 170, "now": 30 * USD}]
    made = {**sections.overview(rows, "2026-12-15 23"), "live": True, "account": "", "accounts": [{"id": "1" * 12, "name": "Main", "billed": True}, {"id": "2" * 12, "name": "Shop", "billed": True}, {"id": "3" * 12, "name": "staging", "billed": False}]}

    def overview(route):
        asked.append(route.request.url)
        route.fulfill(status=200, content_type="application/json", body=json.dumps(made))
    page.route("**/api/whatif/sections*", overview)
    off = {"status": "ok", "total": "$4.38", "missed": 0, "servers": [{"id": "i-0a", "name": "old-shop", "type": "m5.large", "region": "us-east-1", "since": "2026-11-14", "account": "Main", "account_id": "1" * 12, "disks": 1, "addresses": 1, "now": "$4.38",
           "parts": [{"id": "vol-0aa", "kind": "Disk", "item": "1|AmazonEC2|vol-0aa", "now": "$0.73"}]}]}
    page.route("**/api/whatif/stopped", lambda route: route.fulfill(status=200, content_type="application/json", body=json.dumps(off)))

    def answer(route):
        posted.append(json.loads(route.request.post_data)["scenario"])
        facts = {"lines": [line(resource="vol-0aa", usage="EBS:VolumeUsage.gp3"), line(resource="i-2")], "latest": "2026-12-15 23", "seen": 2, "running_items": 170}
        route.fulfill(status=200, content_type="application/json", body=json.dumps(w.assess(facts, w.validate(posted[-1]), NOW)))
    page.route("**/api/whatif", answer)
    page.evaluate("window.CostLensUI.showView('whatif')")  # What-if is part of Optimize, opened from its page
    page.get_by_text("1 stopped server still costs money").wait_for()
    page.get_by_text("What is not shown here").click()
    assert "No costs on the bill yet for staging" in page.locator("#whatifPage").inner_text()
    page.get_by_label("What if I delete old-shop?").click()
    page.get_by_text("What if you delete what is left of old-shop?").wait_for()
    assert posted[-1]["items"] == ["1|AmazonEC2|vol-0aa"] and posted[-1]["words"] == ["vol-0aa"]
    page.get_by_role("button", name="← All sections").click()
    page.get_by_label("Account", exact=True).select_option("2" * 12)
    page.wait_for_function("() => !document.querySelector('#whatifPage .whatif-off')")
    page.locator('[data-section="compute"]').click()
    page.get_by_text("1–80 of 170").wait_for()
    assert asked[-1].endswith("account=" + "2" * 12) and posted[-1]["filters"] == {"account": ["2" * 12]}
    page.get_by_role("button", name="Next →").click()
    page.get_by_text("81–160 of 170").wait_for()
    assert posted[-1]["page"] == 2 and not page.errors
    page.set_viewport_size({"width": 390, "height": 844})
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth + 1")


def test_ask_about_it_after_the_live_check(page):
    """Under the live check, a conversation with the agent: suggestions for what is ticked, the first question asked by itself, follow-ups."""
    import json
    import os
    asked = []

    def answer(route):
        scenario = json.loads(route.request.post_data)["scenario"]
        lines = [line("TimedStorage-ByteHrs", "AmazonS3", "logs-bucket", 30 * USD)]
        route.fulfill(status=200, content_type="application/json", body=json.dumps(w.assess({"lines": lines, "latest": "2026-12-15 23", "seen": 1}, w.validate(scenario), NOW)))

    def reply(route):
        body = json.loads(route.request.post_data)
        asked.append(body)
        route.fulfill(status=200, content_type="application/json", body=json.dumps({"status": "ok", "message": f"Answer {len(asked)}: nothing reads it.\n- Turn on a lifecycle rule first.", "conversation_id": 7}))
    page.route("**/api/whatif", answer)
    page.route("**/api/whatif/ask", reply)
    page.route("**/api/whatif/check", lambda route: route.fulfill(status=200, content_type="application/json", body=json.dumps({"status": "ok", "total": 0, "summary": "", "checks": []})))
    page.goto(page.url)
    page.wait_for_function("() => !!(window.CostLensUI && window.CostLensUI.state.status)")
    page.evaluate("window.CostLensUI.state.status.model = { mode: 'model' }")
    page.locator("#question").fill("What if I switch S3 off at night?")
    page.keyboard.press("Enter")
    card = page.locator(".msg .whatif")
    talk = card.locator(".whatif-talk")
    talk.get_by_text("Answer 1: nothing reads it.").wait_for()
    assert asked[0]["question"] == "What if I switch S3 off at night?" and asked[0]["first"] is True
    assert card.locator(".whatif-safety").count() == 0 and talk.locator("h4").inner_text() == "Ask about it"
    chips = talk.locator(".followup").all_inner_texts()
    assert chips == ["Is it safe to move the objects in logs-bucket to Intelligent-Tiering?", "Is it safe to move objects in logs-bucket older than 90 days to Glacier?",
                     "Is it safe to delete old object versions in logs-bucket?", "What breaks if I remove logs-bucket?", "What if I keep logs-bucket as it is?"]
    talk.get_by_role("button", name="What breaks if I remove logs-bucket?").click()
    talk.get_by_text("Answer 2: nothing reads it.").wait_for()
    talk.get_by_label("Ask about it").fill("And if I do not delete it?")
    talk.get_by_label("Ask about it").press("Enter")
    talk.get_by_text("Answer 3: nothing reads it.").wait_for()
    assert [a["question"] for a in asked] == ["What if I switch S3 off at night?", "What breaks if I remove logs-bucket?", "And if I do not delete it?"]
    assert asked[2]["first"] is False and asked[2]["conversation_id"] == 7 and talk.locator(".whatif-q").count() == 3
    red = talk.locator(".whatif-q").first.evaluate("e => getComputedStyle(e).color")
    assert red == "rgb(200, 54, 27)" and red != talk.locator(".whatif-text p").first.evaluate("e => getComputedStyle(e).color")  # questions in red
    assert "What breaks if I remove logs-bucket?" not in talk.locator(".followup").all_inner_texts()  # asked ones go away
    if os.environ.get("SHOTS"):
        for width in (1440, 390):
            page.set_viewport_size({"width": width, "height": 900})
            for scheme in ("light", "dark"):
                page.emulate_media(color_scheme=scheme)
                talk.scroll_into_view_if_needed()
                page.wait_for_timeout(300)
                page.screenshot(path=f"{os.environ['SHOTS']}/whatif-chat-{width}-{scheme}.png")
