"""Topology: the shape of each application in one account, from stacks, template references and what is attached in AWS."""
import json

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
        asked.append(route.request.url.split("/api/topology")[1])
        t = first["topologies"][0]
        route.fulfill(status=200, content_type="application/json", body=json.dumps({"account": ACCOUNT, "accounts": [{"id": ACCOUNT, "name": "shop-prod"}, {"id": "222222222222", "name": "shop-staging"}], "others": 2, "unknown": first["unknown"],
            "topologies": [{**t, "display": "$9.00"}, {**lake, "display": None}]}))
    page.route("**/api/topology**", answer)
    page.get_by_role("button", name="Topology", exact=True).click()
    page.get_by_text("applications found in shop-prod").wait_for()
    assert page.locator("#topbarTitle").inner_text() == "Topology" and asked == [""]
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
    page.get_by_text("applications found in shop-prod").wait_for()
    assert asked[-1] == "?account=222222222222" and not page.errors
