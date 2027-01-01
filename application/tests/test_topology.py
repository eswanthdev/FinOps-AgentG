"""Topology: the shape of each application in one account, from stacks, template references and what is attached in AWS."""
import json

import pytest

from costlens.query import topology

from .test_belonging import ACCOUNT, ARN, REGION, USD, Client, one
from .test_server import call, server  # noqa: F401 - fixtures

TEMPLATE = """
AWSTemplateFormatVersion: "2010-09-09"
Parameters:
  Web: {Type: String}          # a parameter with a resource's name is not a resource
Resources:
  Api:
    Type: AWS::ApiGateway::RestApi
    Properties: {Name: shop}
  ApiPermission:
    Type: AWS::Lambda::Permission
    Properties:
      FunctionName: !GetAtt Web.Arn
      SourceArn: !Sub "arn:aws:execute-api:${AWS::Region}:${AWS::AccountId}:${Api}/*"
  Web:
    Type: AWS::Lambda::Function
    DependsOn: WebRole
    Properties:
      Role: !GetAtt WebRole.Arn
      Environment: {Variables: {TABLE: !Ref Orders, PASSWORD: "never shown"}}
  WebRole:
    Type: AWS::IAM::Role
    Properties:
      Policies:
        - PolicyDocument: {Statement: [{Action: "s3:GetObject", Resource: !Sub "${Uploads.Arn}/*"}]}
  Orders:
    Type: AWS::DynamoDB::Table
  Uploads:
    Type: AWS::S3::Bucket
  Nightly:
    Type: AWS::Scheduler::Schedule
    Properties:
      Target: {Arn: !GetAtt Web.Arn}
  Key:
    Type: AWS::KMS::Key
"""
LOGICALS = ["Api", "ApiPermission", "Web", "WebRole", "Orders", "Uploads", "Nightly", "Key"]
TYPES = {"Api": "AWS::ApiGateway::RestApi", "ApiPermission": "AWS::Lambda::Permission", "Web": "AWS::Lambda::Function", "WebRole": "AWS::IAM::Role", "Orders": "AWS::DynamoDB::Table", "Uploads": "AWS::S3::Bucket",
         "Nightly": "AWS::Scheduler::Schedule", "Key": "AWS::KMS::Key"}
ENDS = {"Api": "a1b2c3", "ApiPermission": "perm-1", "Web": "function:shop-web", "WebRole": "shop-WebRole-ABCDEFGH1234", "Orders": "table/shop-orders", "Uploads": "shop-uploads", "Nightly": "shop-nightly", "Key": "1111-2222"}
LAID = {"shop": {"region": REGION, "resources": [{"logical": name, "type": TYPES[name], "end": ENDS[name]} for name in LOGICALS]}}


def test_references_come_from_the_template_and_nothing_else_of_it():
    found = topology.references(TEMPLATE, LOGICALS)
    assert sorted(found) == [("ApiPermission", "Api"), ("ApiPermission", "Web"), ("Nightly", "Web"), ("Web", "Orders"), ("Web", "WebRole"), ("WebRole", "Uploads")]
    assert "never shown" not in json.dumps(found)
    as_json = {"Resources": {"Web": {"Type": "AWS::Lambda::Function", "Properties": {"Role": {"Fn::GetAtt": ["WebRole", "Arn"]}, "Environment": {"Variables": {"T": {"Ref": "Orders"}, "U": {"Fn::Sub": "${Uploads}-x"}}}}}, "WebRole": {"Type": "AWS::IAM::Role"}}}
    assert sorted(topology.references(as_json, LOGICALS)) == [("Web", "Orders"), ("Web", "Uploads"), ("Web", "WebRole")]
    assert topology.references(None, LOGICALS) == [] and topology.references("x" * 2_000_000, LOGICALS) == []


def aws(**more):
    return {"laid": LAID, "links": [], "names": {}, "stacks": {}, "roles": {}, "unknown": [], **more}


def test_a_stack_is_drawn_without_its_glue_and_described_by_rules():
    bill = {"resources": [one(ARN.format("lambda", "function:shop-web"), 4, "AWSLambda"), one(ARN.format("dynamodb", "table/shop-orders"), 3, "AmazonDynamoDB"), one("shop-uploads", 2, "AmazonS3"), {**one("shop-uploads-x", 50), "account": "999999999999"}]}
    made = topology.build(ACCOUNT, aws(), {"shop": topology.references(TEMPLATE, LOGICALS)}, bill)
    assert len(made) == 1
    t = made[0]
    assert (t["name"], t["resources"], t["nanos"] // USD) == ("shop", 8, 9)
    assert t["description"] == "A function behind an API and a schedule, using a bucket and a table. 8 resources in the CloudFormation stack shop, 2 of them permissions and other glue that is not drawn."
    assert [(b["label"], b["kind"], b["column"]) for b in t["boxes"]] == [("Api", "API", 0), ("Nightly", "schedule", 0), ("Web", "function", 1), ("Uploads", "bucket", 2), ("Orders", "table", 2), ("Key", "key", 3)]
    names = {b["id"]: b["label"] for b in t["boxes"]}
    assert sorted(tuple(sorted(names[x] for x in e)) for e in t["edges"]) == [("Api", "Web"), ("Nightly", "Web"), ("Orders", "Web"), ("Uploads", "Web")]  # the API and the bucket reach the function through a permission and a role


def test_what_is_attached_joins_its_stack_and_many_of_a_kind_are_one_box():
    links = [("vol-1", "i-1", "disk attached to a server"), ("eni-1", "i-1", "network card of a server"), *[(f"snap-{n}", "vol-1", "snapshot of a disk") for n in range(5)],
             ("vol-9", "i-9", "disk attached to a server")]
    laid = {"bed": {"region": REGION, "resources": [{"logical": "Checkout", "type": "AWS::EC2::Instance", "end": "i-1"}]}}
    made = topology.build(ACCOUNT, aws(laid=laid, links=links, names={"i-9": "old-worker"}), {})
    assert [(t["name"], t["resources"]) for t in made] == [("bed", 8), ("old-worker", 2)]
    assert [(b["label"], b["count"]) for b in made[0]["boxes"]] == [("Checkout", 1), ("5 snapshots", 5), ("vol-1", 1), ("eni-1", 1)]
    assert made[0]["description"].startswith("A server, using 5 snapshots and a disk. 8 resources in the CloudFormation stack bed.")
    assert made[1]["description"] == "A server, using a disk. 2 resources, in no CloudFormation stack."
    assert sorted(map(sorted, made[0]["edges"])) == [["i-1", "vol-1"], ["snapshot:2", "vol-1"]]  # no line to the network card: it only supports
    one_thing = topology.build(ACCOUNT, aws(laid={"solo": {"region": REGION, "resources": [{"logical": "Files", "type": "AWS::S3::Bucket", "end": "files"}]}}), {})
    assert one_thing[0]["description"] == "A bucket. 1 resource in the CloudFormation stack solo."


def test_templates_are_read_per_stack_and_a_refusal_is_named():
    asked = []
    clients = lambda service, account, region: Client({"get_template": {"TemplateBody": TEMPLATE}}, asked)
    refs, unknown = topology.read(clients, ACCOUNT, LAID)
    assert ("Web", "Orders") in refs["shop"] and unknown == [] and asked == ["get_template"]
    refs, unknown = topology.read(lambda service, account, region: Client({}, []), ACCOUNT, LAID)
    assert refs == {} and unknown == ["Could not read how the resources of the stack shop refer to each other (AccessDenied)."]


def found():
    return {"account": ACCOUNT, "accounts": [{"id": ACCOUNT, "name": "shop-prod"}], "others": 4, "unknown": ["Could not read snapshots in us-east-1 (AccessDenied)."],
            "topologies": topology.build(ACCOUNT, aws(), {"shop": topology.references(TEMPLATE, LOGICALS)}, {"resources": [one("shop-uploads", 2, "AmazonS3")]})}


def test_the_route_gives_boxes_lines_and_money_as_text(server, monkeypatch):  # noqa: F811
    from costlens import server as app
    assert call(server, "GET", "/api/topology")[0] == 400  # AWS is not connected here
    monkeypatch.setattr(app.cloud_app, "enabled", lambda: True)
    asked = []
    monkeypatch.setattr(app.cloud_app, "topology", lambda account=None: asked.append(account) or found())
    status, made, _ = call(server, "GET", f"/api/topology?account={ACCOUNT}")
    assert status == 200 and asked == [ACCOUNT] and made["accounts"] == [{"id": ACCOUNT, "name": "shop-prod"}] and made["others"] == 4
    assert (made["topologies"][0]["name"], made["topologies"][0]["display"], len(made["topologies"][0]["boxes"]), len(made["topologies"][0]["edges"])) == ("shop", "$2.00", 6, 4)
    assert call(server, "GET", "/api/topology?account=abc")[0] == 400


from .test_kpi_tracker import needs_browser  # noqa: E402
from .test_ui import app_url, browser, page  # noqa: E402,F401 - shared fixtures


@needs_browser
def test_the_topology_tab_lists_applications_and_draws_the_open_one(page):  # noqa: F811
    import os
    first = found()
    lake = {"name": "shop-lake", "description": "5 buckets, a data catalog and a query workgroup. 31 resources in the CloudFormation stack shop-lake, 9 of them permissions and other glue that is not drawn.", "resources": 31, "nanos": 0,
            "boxes": [{"id": "bucket:2", "label": "5 buckets", "kind": "bucket", "column": 2, "count": 5}, {"id": "c", "label": "Catalog", "kind": "data catalog", "column": 2, "count": 1}], "edges": []}
    asked = []

    def answer(route):
        if "/suggestions" in route.request.url:  # what the documentation suggests is asked beside the map; its own tests are in test_documentation.py
            return route.fulfill(status=200, content_type="application/json", body="{}")
        asked.append(route.request.url.split("/api/topology")[1])
        t = first["topologies"][0]
        route.fulfill(status=200, content_type="application/json", body=json.dumps({"account": ACCOUNT, "accounts": [{"id": ACCOUNT, "name": "shop-prod"}, {"id": "222222222222", "name": "shop-staging"}], "others": 2, "unknown": first["unknown"],
            "topologies": [{**t, "display": "$9.00"}, {**lake, "display": None}]}))
    page.route("**/api/topology**", answer)
    page.evaluate("window.CostLensUI.showView('memory')")
    page.locator(".mem-tabs").get_by_role("button", name="Topology").click()  # Topology is part of Memory
    page.get_by_text("applications in shop-prod").wait_for()
    assert page.locator("#topbarTitle").inner_text() == "Memory" and asked == [""] and page.locator("#topologyPage .mem-tab.active").inner_text() == "Topology"
    assert "null" not in page.locator("#topologyPage").inner_text()
    shop = page.locator('[data-topology="shop"]')
    assert "A function behind an API and a schedule, using a bucket and a table." in shop.inner_text() and "$9.00 in 30 days" in shop.inner_text()
    assert shop.locator("svg .tp-box").count() == 6 and shop.locator("svg .tp-lines path").count() == 4
    assert shop.locator("svg .tp-icon").evaluate_all("els => els.map(e => e.dataset.icon)") == ["API", "schedule", "function", "bucket", "table", "key"]  # every box has the drawing of its kind
    assert shop.locator("svg .tp-head").evaluate_all("els => els.map(e => e.textContent)") == ["Comes in", "Runs", "Keeps data", "Supports"]
    assert page.locator('[data-topology="shop-lake"] svg').count() == 0  # one picture at a time
    assert "2 more accounts are in the organisation but not connected to CostLens yet." in page.locator(".tp-accounts").inner_text()
    if os.environ.get("SHOTS"):
        for scheme in ("light", "dark"):
            page.emulate_media(color_scheme=scheme)
            for width in (1440, 390):
                page.set_viewport_size({"width": width, "height": 900})
                page.wait_for_timeout(300)
                page.screenshot(path=f"{os.environ['SHOTS']}/topology-{width}-{scheme}.png")
        page.emulate_media(color_scheme="light")
        page.set_viewport_size({"width": 1280, "height": 900})
    page.locator('[data-topology="shop-lake"] .tp-row').click()
    assert page.locator('[data-topology="shop-lake"] svg .tp-box').count() == 2 and shop.locator("svg").count() == 0
    assert "No connections between these could be read" in page.locator('[data-topology="shop-lake"]').inner_text()
    page.get_by_role("button", name="shop-staging (222222222222)").click()
    page.get_by_text("applications in shop-prod").wait_for()
    assert asked[-1] == "?account=222222222222" and not page.errors


# ------------------------------------------------------------------ corrections, made in Memory
def two():
    base = found()
    shop = base["topologies"][0]
    lake = {"name": "shop-lake", "description": "5 buckets and a data catalog.", "resources": 31, "nanos": 4_000_000_000, "members": [], "links": [],
            "boxes": [{"id": "bucket:2", "label": "5 buckets", "kind": "bucket", "column": 2, "count": 5}], "edges": []}
    return {**base, "topologies": [shop, lake]}


def test_an_administrator_names_describes_and_joins_applications_and_the_map_as_read_stays(tmp_path):
    from costlens import store
    from costlens.workflow import architecture
    conn = store.connect(tmp_path / "t.sqlite")
    now = "2027-01-01T10:00:00+00:00"
    with pytest.raises(architecture.CorrectionError, match="no map yet"):
        architecture.correct(conn, "me", ACCOUNT, {"app": "shop", "name": "Checkout"}, now)
    architecture.remember(conn, two(), now)
    for bad, word in (({"app": "nope", "name": "x"}, "from the map"), ({"app": "shop", "name": "x" * 81}, "at most 80"), ({"app": "shop", "description": "costs $500 a month"}, "amounts"),
                      ({"app": "shop", "part_of": "shop"}, "another application"), ({"app": "shop", "part_of": "gone"}, "another application"), ("x", "from the map")):
        with pytest.raises(architecture.CorrectionError, match=word):
            architecture.correct(conn, "me", ACCOUNT, bad, now)
    assert architecture.correct(conn, "me", ACCOUNT, {"app": "shop", "name": " Checkout ", "description": "The checkout API and its data"}, now) == {"app": "shop", "name": "Checkout", "description": "The checkout API and its data", "part_of": ""}
    architecture.correct(conn, "me", ACCOUNT, {"app": "shop-lake", "part_of": "shop"}, now)
    with pytest.raises(architecture.CorrectionError, match="cannot be put in another"):
        architecture.correct(conn, "me", ACCOUNT, {"app": "shop", "part_of": "shop-lake"}, now)
    read = architecture.latest(conn, ACCOUNT)["topologies"]
    assert [t["name"] for t in read] == ["shop", "shop-lake"]  # what was read is kept as read
    made = architecture.corrected(read, architecture.corrections(conn, ACCOUNT))
    assert len(made) == 1 and (made[0]["key"], made[0]["name"], made[0]["description"], made[0]["parts"]) == ("shop", "Checkout", "The checkout API and its data", ["shop-lake"])
    assert made[0]["mapped_as"]["name"] == "shop" and made[0]["resources"] == read[0]["resources"] + 31 and made[0]["nanos"] == read[0]["nanos"] + 4_000_000_000
    assert len(made[0]["boxes"]) == len(read[0]["boxes"]) + 1 and len(made[0]["edges"]) == len(read[0]["edges"])
    told = architecture.brief(conn)
    assert "- Checkout, about $6.00 in the last 30 days: The checkout API and its data (named and described by an administrator) It includes what the cloud calls shop-lake." in told
    architecture.remember(conn, two(), "2027-01-02T10:00:00+00:00")  # the next day's map keeps the correction
    assert architecture.corrected(architecture.latest(conn, ACCOUNT)["topologies"], architecture.corrections(conn, ACCOUNT))[0]["name"] == "Checkout"
    architecture.correct(conn, "me", ACCOUNT, {"app": "shop-lake"}, now)
    architecture.correct(conn, "me", ACCOUNT, {"app": "shop"}, now)
    assert architecture.corrections(conn, ACCOUNT) == {} and [t["name"] for t in architecture.corrected(read, {})] == ["shop", "shop-lake"]
    assert architecture.corrected(read, {"shop-lake": {"part_of": "deleted-stack"}})[1]["name"] == "shop-lake"  # a home that is gone: it stands by itself again


def test_the_route_serves_the_corrected_map_and_only_an_administrator_corrects(server, monkeypatch):  # noqa: F811
    from costlens import server as app
    monkeypatch.setattr(app.cloud_app, "enabled", lambda: True)
    monkeypatch.setattr(app.cloud_app, "topology", lambda account=None: two())
    made = call(server, "GET", f"/api/topology?account={ACCOUNT}")[1]
    assert [(t["key"], t["name"], t["parts"], t["correction"], t["mapped_as"]) for t in made["topologies"]] == [("shop", "shop", [], None, None), ("shop-lake", "shop-lake", [], None, None)]
    fix = {"account": ACCOUNT, "correction": {"app": "shop", "name": "Checkout", "description": "The checkout API"}}
    monkeypatch.setattr(app, "may_buy", lambda: False)
    assert call(server, "POST", "/api/topology/correct", fix)[0] == 403 and call(server, "GET", f"/api/topology?account={ACCOUNT}")[1]["can_edit"] is False
    monkeypatch.setattr(app, "may_buy", lambda: True)
    assert call(server, "POST", "/api/topology/correct", fix)[1] == {"app": "shop", "name": "Checkout", "description": "The checkout API", "part_of": ""}
    assert call(server, "POST", "/api/topology/correct", {"account": "abc", "correction": fix["correction"]})[0] == 400
    assert call(server, "POST", "/api/topology/correct", {"account": ACCOUNT, "correction": {"app": "nope", "name": "x"}})[0] == 400
    assert call(server, "POST", "/api/topology/correct", {"account": ACCOUNT, "correction": {"app": "shop-lake", "part_of": "shop"}})[0] == 200
    made = call(server, "GET", f"/api/topology?account={ACCOUNT}")[1]
    only = made["topologies"][0]
    assert len(made["topologies"]) == 1 and made["can_edit"] is True and (only["key"], only["name"], only["parts"], only["display"]) == ("shop", "Checkout", ["shop-lake"], "$6.00")
    assert only["mapped_as"] == {"name": "shop", "description": found()["topologies"][0]["description"]} and only["correction"]["name"] == "Checkout" and only["correction"]["at"]


@needs_browser
def test_an_administrator_corrects_an_application_on_the_topology_part_of_memory(page):  # noqa: F811
    import os
    shop = {**{k: v for k, v in found()["topologies"][0].items() if k not in ("members", "links")}, "display": "$2.00"}
    lake = {"name": "shop-lake", "description": "5 buckets and a data catalog.", "resources": 31, "display": "$4.00", "boxes": [{"id": "bucket:2", "label": "5 buckets", "kind": "bucket", "column": 2, "count": 5}], "edges": []}
    state, posted = {"fixed": False}, []

    def answer(route):
        if route.request.method == "POST":
            posted.append(json.loads(route.request.post_data))
            state["fixed"] = True
            return route.fulfill(status=200, content_type="application/json", body="{}")
        apps = ([{**shop, "key": "shop", "name": "Checkout", "description": "The checkout API and its data", "parts": ["shop-lake"], "display": "$6.00", "boxes": shop["boxes"] + lake["boxes"],
                  "mapped_as": {"name": "shop", "description": shop["description"]}, "correction": {"name": "Checkout", "description": "The checkout API and its data", "by": "me", "at": "now"}}] if state["fixed"]
                else [{**shop, "key": "shop", "parts": [], "mapped_as": None, "correction": None}, {**lake, "key": "shop-lake", "parts": [], "mapped_as": None, "correction": None}])
        route.fulfill(status=200, content_type="application/json", body=json.dumps({"account": ACCOUNT, "accounts": [{"id": ACCOUNT, "name": "shop-prod"}], "others": 0, "unknown": [], "can_edit": True, "topologies": apps}))
    page.route("**/api/topology**", answer)
    page.evaluate("window.CostLensUI.showView('memory')")
    page.locator(".mem-tabs").get_by_role("button", name="Topology").click()
    tp = page.locator("#topologyPage")
    tp.get_by_text("applications in shop-prod").wait_for()
    assert tp.locator(".mem-tab.active").inner_text() == "Topology" and not page.locator("#visualizeTabs").get_by_role("button", name="Topology").count()
    card = tp.locator('[data-topology="shop"]')
    card.get_by_role("button", name="Correct this").click()
    card.get_by_label("Name of shop").fill("Checkout")
    card.get_by_label("What shop is").fill("The checkout API and its data")
    assert card.get_by_label("shop is part of").locator("option").all_inner_texts() == ["Its own application", "Part of shop-lake"]
    if os.environ.get("SHOTS"):
        page.set_viewport_size({"width": 1440, "height": 1000})
        page.locator("#view-topology").screenshot(path=f"{os.environ['SHOTS']}/topology-correct-1440.png")
    card.get_by_role("button", name="Save correction").click()
    fixed = tp.locator('[data-topology="Checkout"]')
    fixed.wait_for()
    assert posted == [{"account": ACCOUNT, "correction": {"app": "shop", "name": "Checkout", "description": "The checkout API and its data", "part_of": ""}}]
    text = fixed.inner_text()
    assert "Corrected by an administrator. Mapped as shop. Includes shop-lake." in text and "$6.00 in 30 days" in text and tp.locator("[data-topology]").count() == 1
    fixed.get_by_role("button", name="Correct this").click()  # the corrected application is open after the save
    assert fixed.get_by_role("button", name="Remove correction").count() == 1 and fixed.get_by_role("button", name="Take shop-lake out").count() == 1 and fixed.get_by_label("Checkout is part of").count() == 0
    for width in (1440, 390):
        page.set_viewport_size({"width": width, "height": 1000})
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth + 1")
    page.locator(".mem-tabs").get_by_role("button", name="Environment").click()
    page.locator("#memoryPage .mem-tab.active").wait_for()
    assert page.locator("#memoryPage .mem-tab.active").inner_text() == "Environment" and not page.errors
