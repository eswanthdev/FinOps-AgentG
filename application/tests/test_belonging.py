"""What may belong together: links read in AWS, what was created together, tags. Candidates with evidence; a person decides."""
import json

import pytest

from costlens.agent import cloud_runtime
from costlens.query import belonging, virtual_tags

from .test_server import call, server  # noqa: F401 - fixtures

USD, ACCOUNT, REGION = 10**9, "111111111111", "us-east-1"
ARN = f"arn:aws:{{}}:{REGION}:{ACCOUNT}:{{}}"
ENI, EIP = ARN.format("ec2", "network-interface/eni-0aaa"), ARN.format("ec2", "elastic-ip/eipalloc-0aaa")
FUNCTION, LOG, MODEL = ARN.format("lambda", "function:reports-nightly"), ARN.format("logs", "log-group:/aws/lambda/reports-nightly"), ARN.format("bedrock", "inference-profile/us.amazon.ergo-1.0")


def one(resource, usd, service="AmazonEC2", **tags):
    return {"resource": resource, "account": ACCOUNT, "region": REGION, "service": service, "nanos": usd * USD, "tags": tags}


BILL = {"total": 41 * USD, "tag_keys": ["user_app", "user_name", "aws_cloudformation_stack_name"], "resources": [
    one("i-0aaa", 10, user_app="checkout", user_name="checkout-api", aws_cloudformation_stack_name="shop-stack"), one("vol-0aaa", 2), one("snap-0aaa", 1), one(ENI, 3), one(EIP, 1),
    one(FUNCTION, 4, "AWSLambda"), one(LOG, 1, "AmazonCloudWatch"), one("reports-files-bucket", 2, "AmazonS3"), one(MODEL, 5, "AmazonBedrock"),
    one("i-0bbb", 6), one("i-0ccc", 3), one("vol-0zzz", 1)]}
AWS = {  # what the read-only calls answer, by operation
    "describe_instances": {"Reservations": [{"Instances": [{"InstanceId": "i-0aaa", "Tags": [{"Key": "Name", "Value": "checkout-api"}, {"Key": "aws:cloudformation:stack-name", "Value": "shop-stack"}]},
                                                             {"InstanceId": "i-0bbb", "Tags": [{"Key": "Name", "Value": "batch-worker"}]}]}]},
    "describe_volumes": {"Volumes": [{"VolumeId": "vol-0aaa", "Attachments": [{"InstanceId": "i-0aaa"}]}, {"VolumeId": "vol-0zzz", "Attachments": []}]},
    "describe_snapshots": {"Snapshots": [{"SnapshotId": "snap-0aaa", "VolumeId": "vol-0aaa", "Description": ""}]},
    "describe_network_interfaces": {"NetworkInterfaces": [{"NetworkInterfaceId": "eni-0aaa", "Description": "", "Attachment": {"InstanceId": "i-0aaa"}, "Association": {"AllocationId": "eipalloc-0aaa"}}]},
    "describe_addresses": {"Addresses": [{"AllocationId": "eipalloc-0aaa", "NetworkInterfaceId": "eni-0aaa"}]},
    "describe_nat_gateways": {"NatGateways": []}, "describe_load_balancers": {"LoadBalancers": []},
    "list_functions": {"Functions": [{"FunctionName": "reports-nightly", "Role": f"arn:aws:iam::{ACCOUNT}:role/reports-role"}]},
    "list_event_source_mappings": {"EventSourceMappings": []},
    "describe_stacks": {"Stacks": [{"StackName": "reports"}, {"StackName": "shop-stack"}]},
    "list_stack_resources": {"reports": [{"ResourceType": "AWS::Lambda::Function", "PhysicalResourceId": "reports-nightly", "ResourceStatus": "CREATE_COMPLETE"},
                                         {"ResourceType": "AWS::S3::Bucket", "PhysicalResourceId": "reports-files-bucket", "ResourceStatus": "CREATE_COMPLETE"}],
                             "shop-stack": [{"ResourceType": "AWS::EC2::Instance", "PhysicalResourceId": "i-0aaa", "ResourceStatus": "CREATE_COMPLETE"}]}}


class Refused(Exception):
    response = {"Error": {"Code": "AccessDenied"}}


class Client:
    def __init__(self, data, asked):
        self.data, self.asked = data, asked

    def answer(self, operation, **arguments):
        self.asked.append(operation)
        if operation not in self.data:
            raise Refused()
        found = self.data[operation]
        return {"StackResourceSummaries": found[arguments["StackName"]]} if operation == "list_stack_resources" else found

    def get_paginator(self, operation):
        client = self

        class Pages:
            def paginate(self, **arguments):
                return [client.answer(operation, **arguments)]
        return Pages()

    def __getattr__(self, operation):
        return lambda **arguments: self.answer(operation, **arguments)


def clients(data, asked=None):
    asked = [] if asked is None else asked
    return lambda service, account, region: Client(data, asked)


def event(who, how, time, *ids, person=True, failed=""):
    return {"who": who, "how": how, "time": time, "ids": list(ids), "person": person, "failed": failed}


EVENTS = [event("role deploy", "Terraform", "2026-12-01T10:00:00Z", "i-0aaa", person=False), event("role deploy", "Terraform", "2026-12-01T10:20:00Z", "vol-0aaa", person=False),
          event("priya", "the AWS console", "2026-12-05T09:00:00Z", "i-0bbb"), event("priya", "the AWS console", "2026-12-05T09:40:00Z", "i-0ccc"),
          event("priya", "the AWS console", "2026-12-07T09:00:00Z", "vol-0zzz"),  # two days later: not together
          event("role stack", "CloudFormation", "2026-12-05T09:10:00Z", "i-0ccc", "vol-0zzz", person=False), event("AWS (autoscaling)", "autoscaling", "2026-12-05T09:11:00Z", "i-0ccc", "vol-0zzz", person=False),
          event("priya", "the AWS console", "2026-12-05T09:50:00Z", "vol-0zzz", failed="AccessDenied")]


def test_links_are_read_from_aws_and_a_refusal_is_named():
    asked = []
    found = belonging.aws_links(clients(AWS, asked), ACCOUNT, [REGION])
    assert ("vol-0aaa", "i-0aaa", "disk attached to a server") in found["links"] and ("snap-0aaa", "vol-0aaa", "snapshot of a disk") in found["links"]
    assert ("eni-0aaa", "i-0aaa", "network card of a server") in found["links"] and ("eipalloc-0aaa", "eni-0aaa", "public address on a network card") in found["links"]
    assert ("log-group:/aws/lambda/reports-nightly", "function:reports-nightly", "function and its log") in found["links"]
    assert found["stacks"] == {"shop-stack": ["i-0aaa", "i-0aaa"], "reports": ["function:reports-nightly", "reports-files-bucket"]}
    assert found["names"] == {"i-0aaa": "checkout-api", "i-0bbb": "batch-worker"} and found["roles"] == {"reports-role": "function:reports-nightly"} and found["unknown"] == []
    assert all(op.startswith(("describe_", "list_")) for op in asked)  # nothing but reading
    partial = belonging.aws_links(clients({k: v for k, v in AWS.items() if k != "describe_volumes"}), ACCOUNT, [REGION])
    assert partial["unknown"] == ["Could not read disks in us-east-1 (AccessDenied)."] and ("snap-0aaa", "vol-0aaa", "snapshot of a disk") in partial["links"]


def test_created_together_is_the_same_person_and_tool_within_the_hour():
    made = belonging.sessions(EVENTS)
    assert [(s["who"], s["how"], s["ids"]) for s in made] == [("priya", "the AWS console", ["i-0bbb", "i-0ccc"]), ("priya", "the AWS console", ["vol-0zzz"]), ("role deploy", "Terraform", ["i-0aaa", "vol-0aaa"]), ("role stack", "CloudFormation", ["i-0ccc", "vol-0zzz"])]  # not what AWS services make, nor a failed call


def found():
    return belonging.candidates(BILL, belonging.aws_links(clients(AWS), ACCOUNT, [REGION]), belonging.sessions(EVENTS), [{"role": "reports-role", "model": "us.amazon.ergo-1.0", "calls": 40}])


def test_candidates_carry_their_evidence_and_how_sure_it_is():
    made = found()
    parts = {p["name"]: p for p in made["parts"]}
    assert [(p["name"], p["nanos"] // USD, p["count"], p["sure"]) for p in made["parts"]] == [("shop-stack", 17, 5, "very likely"), ("reports", 12, 4, "likely"), ("batch-worker", 10, 3, "likely")]
    assert parts["shop-stack"]["evidence"] == ["in the CloudFormation stack shop-stack: 1", "disk attached to a server: 1", "network card of a server: 1", "public address in use: 1", "public address on a network card: 1", "snapshot of a disk: 1", "tag app = checkout: 1",
                                               "created together by role deploy through Terraform on 2026-12-01: 2"]
    assert "AI model called by the role reports-role: 1" in parts["reports"]["evidence"] and "in the CloudFormation stack reports: 2" in parts["reports"]["evidence"]
    assert parts["batch-worker"]["evidence"] == ["created together by priya through the AWS console on 2026-12-05: 2", "deployed together by role stack through CloudFormation on 2026-12-05: 2"]  # a deployment makes it likely
    # saved as: the stack tag where the bill has it, and a list of IDs for what only the links show
    assert parts["shop-stack"]["when"] == [{"field": "tag:aws_cloudformation_stack_name", "op": "is", "values": ["shop-stack"]}, {"field": "resource", "op": "is", "values": [ENI, "vol-0aaa", "snap-0aaa", EIP]}]
    assert parts["reports"]["when"] == [{"field": "resource", "op": "is", "values": [MODEL, FUNCTION, "reports-files-bucket", LOG]}]
    assert made["alone"] == {"nanos": 0, "count": 0} and made["looked"] == {"resources": 12, "links": 6, "stacks": 2, "sessions": 4}
    assert [e["name"] for e in parts["shop-stack"]["examples"]][:2] == ["checkout-api", "network-interface/eni-0aaa"]


def test_without_aws_or_the_trail_the_bill_tags_still_group_and_the_gap_is_said():
    made = belonging.candidates(BILL, {"links": [], "stacks": {}, "names": {}, "roles": {}, "unknown": ["No read-only role is set."]}, [])
    assert [(p["name"], p["count"], p["sure"], p["evidence"]) for p in made["parts"]] == [("shop-stack", 1, "likely", ["in the CloudFormation stack shop-stack: 1", "tag app = checkout: 1"]),
                                                                                         ("reports (by name)", 3, "possibly", ["name starts with reports: 3"])]  # the name is the last vote
    assert made["unknown"] == ["No read-only role is set."] and made["alone"]["count"] == 8


def test_parts_with_the_same_leading_word_are_one_family():
    parts = [{"name": n, "nanos": c * USD} for n, c in (("costle (by name)", 6), ("costlens-lake", 5), ("shop-stack", 4), ("costlens", 3), ("costlens-testbed", 1))]
    assert [(f["name"], f["nanos"] // USD, [p["name"] for p in f["parts"]]) for f in belonging.families(parts)] == [("Costlens", 15, ["costle (by name)", "costlens-lake", "costlens", "costlens-testbed"]), ("shop-stack", 4, ["shop-stack"])]


def test_a_deleted_stack_is_known_from_its_deployment_and_its_roles():
    bill = {"total": 30 * USD, "tag_keys": [], "resources": [one("i-0old", 15), one("vol-0old", 2), one("snap-0old", 1), one(ARN.format("bedrock-agentcore", "runtime/shop_api-AbCdEf1234"), 9), one("shop-uploads", 2, "AmazonS3")]}
    none = {"links": [], "stacks": {}, "names": {}, "roles": {}, "unknown": []}
    trail = belonging.sessions([event("role shop-demo-SnapshotRole-I9mQt64TL4Ae", "dlm", "2026-11-07T01:00:00Z", "vol-0old", "snap-0old", person=False),
                                event("role shop-demo-SnapshotRole-I9mQt64TL4Ae", "dlm", "2026-11-07T01:05:00Z", "i-0old", person=False)])
    made = belonging.candidates(bill, none, trail)
    assert [(p["name"], p["nanos"] // USD, p["count"], p["sure"]) for p in made["parts"]] == [("shop-demo", 18, 3, "possibly"), ("shop (by name)", 11, 2, "possibly")]  # named after the stack in the role's name
    assert [f["name"] for f in belonging.families(made["parts"])] == ["Shop"] and made["alone"]["count"] == 0


class Tools:
    def __init__(self, made):
        self.made, self.asked = made, []

    def call(self, name, **arguments):
        self.asked.append(name)
        if name == "dashboard_belonging":
            return {"status": "ok", "found": self.made}
        rules = arguments["definition"]["rules"]  # the bill prices each rule; first match wins
        cost = {"tag:aws_cloudformation_stack_name": 10, "resource": None}
        priced = [{"value": r["value"], "nanos": (10 if r["when"][0]["field"].startswith("tag:") else {"shop-stack": 7, "reports": 12, "batch-worker": 9, "tiny": 0}[r["value"]]) * USD} for r in rules]
        return {"status": "ok", "preview": {"rules": priced, "total": 41 * USD, "rest": 3 * USD}}


def test_candidates_are_priced_on_the_bill_and_saved_as_ordinary_rules():
    tools = Tools(found())
    made = cloud_runtime.belong_together(tools)
    assert tools.asked == ["dashboard_belonging", "dashboard_virtual"] and made["total"] == 41 * USD and made["rest"] == 3 * USD
    assert [(f["name"], f["nanos"] // USD) for f in made["families"]] == [("shop-stack", 17), ("reports", 12), ("batch-worker", 9)]
    rules = [r for f in made["families"] for p in f["parts"] for r in p["rules"]]
    assert virtual_tags.validate({"rules": rules})["rules"] == rules and all("when" not in p for f in made["families"] for p in f["parts"])
    assert "clarification" in cloud_runtime.belong_together(Tools({**found(), "parts": []}))
    many = [f"arn:aws:s3:::bucket-{n}" for n in range(300)]
    assert virtual_tags.validate({"rules": [{"value": "A", "when": [{"field": "resource", "op": "is", "values": many}]}]})  # a list of resource IDs may be long
    for field, op in (("resource", "contains"), ("service", "is")):
        with pytest.raises(Exception):
            virtual_tags.validate({"rules": [{"value": "A", "when": [{"field": field, "op": op, "values": many}]}]})


def test_the_route_shows_candidates_with_money_as_text(server, monkeypatch):  # noqa: F811
    from costlens import server as app
    assert call(server, "POST", "/api/virtual-tags/together", {})[0] == 400  # no bill in the cloud here
    monkeypatch.setattr(app.cloud_app, "enabled", lambda: True)
    monkeypatch.setattr(app.cloud_app, "belonging", lambda: cloud_runtime.belong_together(Tools(found())))
    status, made, _ = call(server, "POST", "/api/virtual-tags/together", {})
    assert status == 200 and made["covered"] == {"display": "$38.00", "share": "92.7"} and made["alone"] == {"display": "$0.00", "count": 0} and made["by"] == "links"
    first = made["groups"][0]
    assert (first["name"], first["display"], first["share"]) == ("shop-stack", "$17.00", "41.5") and first["parts"][0]["sure"] == "very likely" and first["parts"][0]["examples"][0] == {"name": "checkout-api", "display": "$10.00"}
    monkeypatch.setattr(app.cloud_app, "belonging", lambda: {"clarification": "Nothing linked.", "unknown": ["Could not read disks."]})
    assert call(server, "POST", "/api/virtual-tags/together", {})[1] == {"clarification": "Nothing linked.", "unknown": ["Could not read disks."]}


def test_the_bill_lists_resources_with_their_tags_and_the_whole_total():
    from datetime import timedelta
    from .test_group_clues import DAY, LINES, bill
    made = belonging.athena_resources(bill(LINES), DAY - timedelta(days=30), DAY)
    by = {r["resource"]: r for r in made["resources"]}
    assert made["total"] == 100 * USD and len(by) == 5 and by["i-0abc123def456"]["nanos"] == 40 * USD and by["i-0abc123def456"]["tags"] == {"user_team": "Payments-Team"}
    assert by["pay-invoices-bucket"]["service"] == "AmazonS3" and by["vol-0aa11bb22cc33"]["account"] == "222222222222" and made["tag_keys"][0] == "user_team"


def test_model_callers_are_read_from_the_trail_with_typed_text_only():
    from datetime import date
    asked = []

    class Records:
        accounts = (ACCOUNT,)
        _check = lambda self, source: asked.append(source)
        _table = lambda self, source: "lake.audit_trail"

        def _execute(self, sources, sql, params):
            asked.append(sql)
            return [{"role": "reports-role", "model": "us.amazon.ergo-1.0", "calls": "40"}, {"role": None, "model": "x", "calls": "1"}], {}
    assert belonging.model_callers(Records(), date(2026, 11, 20), date(2026, 12, 20)) == [{"role": "reports-role", "model": "us.amazon.ergo-1.0", "calls": 40}]
    assert asked[0] == "audit-trail" and "day BETWEEN '2026/11/20' AND '2026/12/19'" in asked[1] and "eventname IN ('InvokeModel', 'InvokeModelWithResponseStream', 'Converse', 'ConverseStream')" in asked[1]


from .test_kpi_tracker import needs_browser  # noqa: E402
from .test_ui import app_url, browser, page  # noqa: E402,F401 - shared fixtures


@needs_browser
def test_candidates_are_shown_with_evidence_split_and_saved(page):  # noqa: F811
    import os
    rule = lambda value, *ids: {"value": value, "when": [{"field": "resource", "op": "is", "values": list(ids)}]}
    part = lambda name, usd, sure, count, evidence, *ids: {"name": name, "display": f"${usd:,}.00", "share": str(float(usd)), "sure": sure, "count": count, "evidence": evidence,
                                                         "examples": [{"name": ids[0], "display": "$1.00"}], "rules": [rule(name, *ids)]}
    lake, site, bed = (part("costlens-lake", 20, "likely", 15, ["in the CloudFormation stack costlens-lake: 15"], "costlens-lake-cur"), part("costlens", 30, "very likely", 9, ["in the CloudFormation stack costlens: 9", "AI model called by the role costlens-web: 1"], "costlens-web"),
                       part("costlens-testbed", 6, "likely", 14, ["in the CloudFormation stack costlens-testbed: 14", "disk attached to a server: 3"], "i-0aaa"))
    shop = part("shop-stack", 17, "very likely", 5, ["in the CloudFormation stack shop-stack: 1", "disk attached to a server: 1", "created together by role deploy through Terraform on 2026-12-01: 2"], "i-0bbb", "vol-0bbb")
    batch = part("batch-worker", 9, "possibly", 2, ["created together by priya through the AWS console on 2026-12-05: 2"], "i-0ccc", "i-0ddd")
    groups = [{"name": "Costlens", "display": "$56.00", "share": "56.0", "parts": [site, lake, bed]}, {"name": "shop-stack", "display": "$17.00", "share": "17.0", "parts": [shop]}, {"name": "batch-worker", "display": "$9.00", "share": "9.0", "parts": [batch]}]
    page.route("**/api/virtual-tags/together", lambda route: route.fulfill(status=200, content_type="application/json", body=json.dumps({"title": "Application", "default": "Unallocated", "by": "links", "total": "$100.00",
        "covered": {"display": "$82.00", "share": "82.0"}, "alone": {"display": "$4.00", "count": 3}, "unknown": ["Could not read snapshots in eu-central-1 (AccessDenied)."],
        "looked": {"resources": 48, "links": 31, "stacks": 4, "sessions": 6}, "groups": groups})))
    page.locator('[data-tab="virtual"]').click()
    page.get_by_role("button", name="Find what belongs together").click()
    page.get_by_text("of the last 30 days fits 3 candidate groups: $82.00 of $100.00").wait_for()
    assert "Candidates, not conclusions: you decide. Looked at 48 resources on the bill, 31 links in AWS, 4 stacks and 6 times things were created together. $4.00 in 3 resources is linked to nothing." in page.locator("#vsNote").inner_text()
    family, sure, maybe = page.locator('[data-suggested="Costlens"]'), page.locator('[data-suggested="shop-stack"]'), page.locator('[data-suggested="batch-worker"]')
    assert "3 parts whose names start with the same word" in family.inner_text() and "costlens-lake: $20.00, likely (15 resources)" in family.inner_text()
    assert "very likely" in sure.inner_text() and "AWS and the audit trail agree. 5 resources." in sure.inner_text() and "created together by role deploy through Terraform on 2026-12-01: 2" in sure.inner_text()
    assert "possibly" in maybe.inner_text() and "only a shared name or being created together" in maybe.inner_text() and "For example: i-0ccc $1.00" in maybe.inner_text()
    if os.environ.get("SHOTS"):
        for scheme in ("light", "dark"):
            page.emulate_media(color_scheme=scheme)
            for width in (1440, 390):
                page.set_viewport_size({"width": width, "height": 1000})
                page.locator(".vs").scroll_into_view_if_needed()
                page.wait_for_timeout(300)
                page.screenshot(path=f"{os.environ['SHOTS']}/together-{width}-{scheme}.png")
        page.emulate_media(color_scheme="light")
        page.set_viewport_size({"width": 1280, "height": 900})
    family.get_by_role("button", name="Split into parts").click()
    assert page.locator("[data-suggested]").count() == 5 and "AI model called by the role costlens-web: 1" in page.locator('[data-suggested="costlens"]').inner_text()
    page.get_by_label("Name of the group costlens-testbed").fill("Test bed")
    page.get_by_label("Name of the group shop-stack").fill("Shop")
    with page.expect_response(lambda r: r.url.endswith("/api/virtual-tags") and r.request.method == "POST") as saved:
        page.get_by_role("button", name="Create business group").click()
    sent = json.loads(saved.value.request.post_data)
    assert saved.value.status == 201 and [(r["value"], r["when"][0]["values"]) for r in sent["definition"]["rules"]] == [
        ("costlens", ["costlens-web"]), ("costlens-lake", ["costlens-lake-cur"]), ("Test bed", ["i-0aaa"]), ("Shop", ["i-0bbb", "vol-0bbb"]), ("batch-worker", ["i-0ccc", "i-0ddd"])]
    page.locator('[data-tag="application"]').wait_for()
    assert not page.errors


def test_stacks_joined_in_one_group_are_named_by_the_word_they_share():
    tagged = lambda rid, usd, stack, app: one(rid, usd, user_app=app, aws_cloudformation_stack_name=stack)
    bill = {"total": 10 * USD, "tag_keys": ["user_app", "aws_cloudformation_stack_name"], "resources": [tagged("i-0e", 5, "shop-testbed", "etl"), tagged("shop-lake-data", 2, "shop-lake", "shop"), tagged("shop-audit-logs", 1, "shop-audit", "shop")]}
    joined = {"links": [("i-0e", "shop-lake-data", "queue, stream or table that starts a function")], "stacks": {}, "names": {}, "roles": {}, "unknown": []}
    assert [(p["name"], p["count"]) for p in belonging.candidates(bill, joined, [])["parts"]] == [("shop", 3)]  # not "etl", the costliest tag
