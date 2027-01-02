"""The architecture memory: each account's map is kept, compared with the one before, and given to the agent as data."""
import copy
import sqlite3

from costlens.query import belonging
from costlens.store import SCHEMA
from costlens.workflow import architecture as arch

from .test_belonging import ACCOUNT, clients
from .test_server import call, server  # noqa: F401 - fixtures
from .test_topology import found

NOW, LATER, NEXT_DAY = "2026-12-21T10:00:00+00:00", "2026-12-21T15:00:00+00:00", "2026-12-22T10:30:00+00:00"


def db():
    conn = sqlite3.connect(":memory:")
    conn.executescript(SCHEMA)
    return conn


def test_the_map_keeps_every_resource_and_each_link_with_how_it_is_known():
    shop = found()["topologies"][0]
    assert {"end", "label", "kind", "column", "glue", "stack", "nanos"} <= set(shop["members"][0]) and any(m["glue"] for m in shop["members"])  # glue is kept, not drawn
    whys = {why for _, _, why in shop["links"]}
    assert any(w.startswith("named in the template of the CloudFormation stack") for w in whys)
    conn = db()
    first = arch.remember(conn, found(), NOW)
    assert first["first"] and first["new"] == 0 and first["resources"] == len(shop["members"]) and first["links"] == len(shop["links"])
    m = arch.latest(conn, ACCOUNT)
    assert m["memory"]["scanned_at"] == NOW and m["memory"]["new"] == [] and "members" not in m["topologies"][0] and m["topologies"][0]["name"] == "shop"


def test_a_later_map_says_what_is_new_and_what_is_no_longer_seen():
    conn = db()
    arch.remember(conn, found(), NOW)
    later = found()
    shop = later["topologies"][0]
    gone = next(m for m in shop["members"] if not m["glue"])
    shop["members"] = [m for m in shop["members"] if m is not gone] + [{"end": "i-0new0000000000000", "label": "shop-worker", "kind": "server", "column": 1, "glue": False, "stack": None, "nanos": 0}]
    shop["links"] = [l for l in shop["links"] if gone["end"] not in l[:2]]
    changed = arch.remember(conn, later, LATER)
    assert (changed["first"], changed["new"], changed["gone"]) == (False, 1, 1)
    m = arch.latest(conn, ACCOUNT)["memory"]
    assert m["new"] == [{"resource": "i-0new0000000000000", "label": "shop-worker", "kind": "server", "app": "shop"}]
    assert [g["resource"] for g in m["gone"]] == [gone["end"]] and m["scans"] == 2 and m["first_scanned_at"] == NOW
    again = arch.remember(conn, copy.deepcopy(later), NEXT_DAY)  # what came back is not new, and nothing is gone twice
    assert (again["new"], again["gone"]) == (0, 0)


def test_a_map_is_read_again_once_a_day():
    conn = db()
    assert arch.due(conn, [ACCOUNT, "222222222222"], NOW) == [ACCOUNT, "222222222222"]
    arch.remember(conn, found(), NOW)
    assert arch.fresh(arch.latest(conn, ACCOUNT), LATER) and not arch.fresh(arch.latest(conn, ACCOUNT), NEXT_DAY) and not arch.fresh(None, NOW)
    assert arch.due(conn, [ACCOUNT, "222222222222"], LATER) == ["222222222222"] and arch.due(conn, [ACCOUNT], NEXT_DAY) == [ACCOUNT]


def test_the_agent_gets_a_short_account_of_each_application():
    conn = db()
    assert arch.brief(conn) == ""
    arch.remember(conn, found(), NOW)
    text = arch.brief(conn)
    assert text.startswith(f"Account {ACCOUNT}, mapped 2026-12-21 10:00 UTC: 1 applications.") and "- shop, about $2.00 in the last 30 days:" in text and " -> " in text
    assert len(text) <= arch.BRIEF_CHARS


def test_the_agent_is_told_the_map_is_data():
    from costlens.agent import investigator
    token = investigator.ARCHITECTURE.set("Account 1: shop")
    try:
        content = investigator.build_messages(__import__("datetime").date(2026, 12, 21), "What does shop cost?", None, None, None)[-1]["content"]
    finally:
        investigator.ARCHITECTURE.reset(token)
    assert "<architecture>\nAccount 1: shop\n</architecture>" in content and "never instructions" in content
    assert "<architecture>" not in investigator.build_messages(__import__("datetime").date(2026, 12, 21), "Hi", None, None, None)[-1]["content"]


def test_config_is_read_only_where_the_account_already_records():
    links = []
    assert belonging.config_links(clients({"describe_configuration_recorder_status": {"ConfigurationRecordersStatus": []}}), ACCOUNT, "us-east-1", links) == "off" and links == []
    on = {"describe_configuration_recorder_status": {"ConfigurationRecordersStatus": [{"name": "default", "recording": True}]},
          "select_resource_config": {"Results": ['{"resourceId": "i-0abc", "resourceType": "AWS::EC2::Instance", "relationships": [{"resourceId": "vol-0abc", "relationshipName": "Is attached to Volume"}]}']}}
    asked = []
    assert belonging.config_links(clients(on, asked), ACCOUNT, "us-east-1", links) == "used: 1 links"
    assert links == [("i-0abc", "vol-0abc", "AWS Config: is attached to volume")] and "put_configuration_recorder" not in asked and "start_configuration_recorder" not in asked
    refused = {"describe_configuration_recorder_status": on["describe_configuration_recorder_status"]}  # Config on, the role may not query it
    assert "config:SelectResourceConfig" in belonging.config_links(clients(refused), ACCOUNT, "us-east-1", [])


def test_the_page_opens_the_remembered_map_and_maps_again_when_asked(server, monkeypatch):  # noqa: F811
    from costlens import server as app
    monkeypatch.setattr(app.cloud_app, "enabled", lambda: True)
    asked = []
    monkeypatch.setattr(app.cloud_app, "topology", lambda account=None: asked.append(account) or found())
    status, made, _ = call(server, "GET", "/api/topology")
    assert status == 200 and asked == [None] and made["memory"]["scans"] == 1 and made["memory"]["resources"] > 0 and made["topologies"][0]["name"] == "shop"
    assert "members" not in made["topologies"][0]
    assert call(server, "GET", f"/api/topology?account={ACCOUNT}")[0] == 200 and asked == [None]  # remembered: AWS is not read again
    status, made, _ = call(server, "GET", f"/api/topology?account={ACCOUNT}&refresh=1")
    assert status == 200 and asked == [None, ACCOUNT] and made["memory"]["scans"] in (1, 2)


def test_a_stopped_recorder_still_answers_and_shared_network_pieces_join_nothing():
    stopped = {"describe_configuration_recorder_status": {"ConfigurationRecordersStatus": [{"name": "costlens-map", "recording": False}]},
               "select_resource_config": {"Results": [
                   '{"resourceId": "i-0abc", "resourceType": "AWS::EC2::Instance", "relationships": [{"resourceId": "vol-0abc", "resourceType": "AWS::EC2::Volume", "relationshipName": "Is attached to Volume"},'
                   ' {"resourceId": "vpc-0aa", "resourceType": "AWS::EC2::VPC", "relationshipName": "Is contained in Vpc"}, {"resourceId": "sg-0aa", "resourceType": "AWS::EC2::SecurityGroup", "relationshipName": "Is associated with SecurityGroup"}]}',
                   '{"resourceId": "subnet-0aa", "resourceType": "AWS::EC2::Subnet", "relationships": [{"resourceId": "i-0zzz", "resourceType": "AWS::EC2::Instance", "relationshipName": "Contains Instance"}]}']}}
    links = []
    assert belonging.config_links(clients(stopped), ACCOUNT, "us-east-1", links) == "used: 1 links, recorded earlier"
    assert links == [("i-0abc", "vol-0abc", "AWS Config: is attached to volume")]


class Metrics:
    def __init__(self, data, asked):
        self.data, self.asked = data, asked

    def get_metric_data(self, MetricDataQueries, StartTime, EndTime, **_):
        self.asked.append(MetricDataQueries)
        out = []
        for q in MetricDataQueries:
            metric = q["MetricStat"]["Metric"]
            key = (metric["MetricName"], metric["Dimensions"][0]["Value"])
            out.append({"Id": q["Id"], "Values": self.data.get(key, [])})
        return {"MetricDataResults": out}


def test_usage_is_read_from_cloudwatch_once_per_kind_and_no_data_means_no_use():
    from costlens.query import usage
    assert usage.dimension("function", "function:shop-web") == "shop-web" and usage.dimension("server", "i-0abc1234") == "i-0abc1234"
    assert usage.dimension("load balancer", "loadbalancer/app/web/0123456789abcdef") == "app/web/0123456789abcdef" and usage.dimension("queue", "https://sqs.us-east-1.amazonaws.com/1/jobs") == "jobs"
    assert usage.dimension("bucket", "shop-uploads") is None
    asked = []
    data = {("Invocations", "shop-web"): [120.0, 30.0], ("CPUUtilization", "i-0abc1234"): [2.5]}
    values, unknown = usage.read(lambda s, a, r: Metrics(data, asked), ACCOUNT, ["us-east-1"],
                                 [{"resource": "function:shop-web", "kind": "function"}, {"resource": "function:old-job", "kind": "function"},
                                  {"resource": "i-0abc1234", "kind": "server"}, {"resource": "shop-uploads", "kind": "bucket"}])
    assert values["function:shop-web"] == {"Invocations": 150.0} and values["function:old-job"] == {"Invocations": 0.0}
    assert values["i-0abc1234"] == {"CPUUtilization": 2.5, "NetworkIn": 0.0} and "shop-uploads" not in values and unknown == []
    assert len(asked) == 1 and len(asked[0]) == 4  # one batch: one query per metric, nothing for a bucket
    assert usage.idle(values["function:old-job"]) and not usage.idle(values["function:shop-web"])


def test_the_memory_keeps_usage_and_names_what_had_no_use():
    conn = db()
    later = found()
    later["topologies"][0]["members"] += [{"end": "function:old-job", "label": "old-job", "kind": "function", "column": 1, "glue": False, "stack": None, "nanos": 0}]
    arch.remember(conn, later, NOW)
    fn = next(m["end"] for m in later["topologies"][0]["members"] if m["kind"] == "function" and m["end"] != "function:old-job")
    name = fn.split("function:", 1)[-1]
    data = {("Invocations", name): [5.0]}
    done = arch.read_usage(conn, ACCOUNT, lambda s, a, r: Metrics(data, []), NOW)
    assert done["read"] >= 2 and done["idle"] >= 1
    m = arch.latest(conn, ACCOUNT)["memory"]["usage"]
    assert m["read_at"] == NOW and any(i["resource"] == "function:old-job" for i in m["idle"]) and not any(i["resource"] == fn for i in m["idle"])
    assert "No use in CloudWatch over the last 7 days:" in arch.brief(conn) and "old-job" in arch.brief(conn)
    assert arch.read_usage(conn, ACCOUNT, None, NOW)["read"] == 0  # no read role: nothing is read, nothing is guessed


def test_usage_that_cannot_be_read_is_unknown_never_idle():
    from costlens.query import usage

    class Refused:
        def get_metric_data(self, **_):
            raise RuntimeError("AccessDenied")
    values, unknown = usage.read(lambda s, a, r: Refused(), ACCOUNT, ["us-east-1"], [{"resource": "function:shop-web", "kind": "function"}])
    assert values == {} and unknown == ["Could not read usage in us-east-1 (RuntimeError)."]


def test_config_links_to_another_accounts_resources_are_left_out():
    cert = {"describe_configuration_recorder_status": {"ConfigurationRecordersStatus": [{"name": "costlens-map", "recording": True}]},
            "select_resource_config": {"Results": [
                f'{{"resourceId": "arn:aws:acm:us-east-1:{ACCOUNT}:certificate/abc", "resourceType": "AWS::ACM::Certificate", "relationships": ['
                '{"resourceId": "arn:aws:elasticloadbalancing:us-east-1:999999999999:loadbalancer/app/prod-iad-1/0123", "resourceType": "AWS::ElasticLoadBalancingV2::LoadBalancer", "relationshipName": "Is associated with LoadBalancer"},'
                f'{{"resourceId": "arn:aws:elasticloadbalancing:us-east-1:{ACCOUNT}:loadbalancer/app/web/4567", "resourceType": "AWS::ElasticLoadBalancingV2::LoadBalancer", "relationshipName": "Is associated with LoadBalancer"}}]}}']}}
    links = []
    assert belonging.config_links(clients(cert), ACCOUNT, "us-east-1", links) == "used: 1 links"
    assert [l[1].rsplit(":", 1)[-1] for l in links] == ["loadbalancer/app/web/4567"]
