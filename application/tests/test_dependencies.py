"""Live checks: attachments, traffic and refusals become verdicts. Nothing unknown is ever called safe."""
from datetime import datetime, timedelta, timezone

import pytest

from costlens.agent.cloud_runtime import WhatIfTools, answer_what_if
from costlens.agent.cloud_tools import dispatch
from costlens.agent.interpreter import Vocabulary
from costlens.agent.investigator import ModelTurn
from costlens.agent.whatif import read
from costlens.query import dependencies as d
from tests.test_scoped_athena import backend

NOW = datetime(2026, 12, 16, 12, tzinfo=timezone.utc)
HOURS = [NOW - timedelta(hours=h) for h in range(1, 49)]


class Refused(Exception):
    def __init__(self, code):
        self.response = {"Error": {"Code": code}}


def clients(answers, usage=None):
    """answers: operation -> result, or an exception. usage: metric name -> value per hour."""
    class One:
        def __getattr__(self, operation):
            def call(**arguments):
                if operation == "get_metric_data":
                    return {"MetricDataResults": [{"Id": q["Id"], "Timestamps": HOURS if q["MetricStat"]["Metric"]["MetricName"] in (usage or {}) else [],
                                                   "Values": [(usage or {}).get(q["MetricStat"]["Metric"]["MetricName"])] * 48 if q["MetricStat"]["Metric"]["MetricName"] in (usage or {}) else []} for q in arguments["MetricDataQueries"]]}
                found = answers.get(operation, {})
                if isinstance(found, Exception):
                    raise found
                return found
            return call
    return lambda service, account, region: One()


SERVER = {"InstanceId": "i-1", "State": {"Name": "running"}, "RootDeviceName": "/dev/xvda", "Tags": [{"Key": "Name", "Value": "checkout-api"}], "BlockDeviceMappings": [{"DeviceName": "/dev/xvda", "Ebs": {"VolumeId": "vol-1", "DeleteOnTermination": True}}]}
SERVERS = {"Reservations": [{"Instances": [SERVER]}]}
volume = lambda attached: {"Volumes": [{"VolumeId": "vol-1", "Size": 8, "VolumeType": "gp3", "Tags": [], "Attachments": [{"InstanceId": "i-1", "Device": "/dev/xvda", "DeleteOnTermination": True}] if attached else []}]}
run = lambda answers, resource, action="delete", usage=None, **more: d.check(clients(answers, usage), {"id": "x", "name": "x", "resource": resource, "account": "1" * 12, "region": "us-east-1"}, action, now=NOW, **more)


def test_an_attached_disk_is_never_safe():
    r = run({"describe_volumes": volume(True), "describe_instances": SERVERS, "describe_snapshots": {"Snapshots": []}}, "vol-1", usage={"VolumeWriteOps": 10})
    assert r["verdict"] == "stop" and "attached to checkout-api" in r["headline"] and "system disk" in r["headline"]
    assert [n["kind"] for n in r["chain"]] == ["Disk", "Server"] and "written 480 times" in " ".join(r["facts"])
    together = run({"describe_volumes": volume(True), "describe_instances": SERVERS, "describe_snapshots": {"Snapshots": []}}, "vol-1", together=["i-1"])
    assert together["verdict"] == "care"


def test_an_unattached_disk_needs_a_snapshot_first():
    r = run({"describe_volumes": volume(False), "describe_snapshots": {"Snapshots": []}}, "vol-1")
    assert r["verdict"] == "ok" and "snapshot" in r["steps"][0] and "loses the data for good" in " ".join(r["facts"])


def test_public_address_free_attached_and_busy():
    free = {"describe_addresses": {"Addresses": [{"PublicIp": "203.0.113.9"}]}, "list_hosted_zones": {"HostedZones": []}}
    assert run(free, "arn:aws:ec2:us-east-1:1:elastic-ip/eipalloc-1")["verdict"] == "ok"
    named = {**free, "list_hosted_zones": {"HostedZones": [{"Id": "Z"}]}, "list_resource_record_sets": {"ResourceRecordSets": [{"Name": "shop.example.com.", "ResourceRecords": [{"Value": "203.0.113.9"}]}]}}
    assert run(named, "arn:aws:ec2:us-east-1:1:elastic-ip/eipalloc-1")["verdict"] == "stop"
    eni = {"NetworkInterfaceId": "eni-1", "SubnetId": "s", "VpcId": "v", "InterfaceType": "interface", "Attachment": {"InstanceId": "i-1"}, "Association": {"PublicIp": "203.0.113.9"}, "Groups": [{"GroupId": "sg-1"}]}
    used = {**free, "describe_network_interfaces": {"NetworkInterfaces": [eni]}, "describe_instances": SERVERS, "describe_flow_logs": {"FlowLogs": []},
            "describe_security_groups": {"SecurityGroups": [{"IpPermissions": [{"FromPort": 443, "ToPort": 443, "IpRanges": [{"CidrIp": "0.0.0.0/0"}]}]}]}}
    busy = run(used, "arn:aws:ec2:us-east-1:1:network-interface/eni-1", usage={"CPUUtilization": 40, "NetworkIn": 9e6, "NetworkOut": 9e6})
    quiet = run(used, "arn:aws:ec2:us-east-1:1:network-interface/eni-1", usage={"CPUUtilization": 0.2, "NetworkIn": 10, "NetworkOut": 10})
    assert busy["verdict"] == "stop" and "checkout-api" in busy["headline"] and "internet in on 443" in " ".join(busy["facts"])
    assert quiet["verdict"] == "care" and "flow logs are off" in quiet["unknown"][0]


def test_server_verdicts():
    quiet = {"CPUUtilization": 0.2, "NetworkIn": 10, "NetworkOut": 10}
    r = run({"describe_instances": SERVERS}, "i-1", "stop", quiet)
    assert r["verdict"] == "care" and "nearly idle" in r["headline"]
    served = {"describe_instances": SERVERS, "describe_target_groups": {"TargetGroups": [{"TargetGroupArn": "t", "TargetType": "instance", "LoadBalancerArns": ["arn:x:loadbalancer/app/shop/1"]}]},
              "describe_target_health": {"TargetHealthDescriptions": [{"Target": {"Id": "i-1"}, "TargetHealth": {"State": "healthy"}}]}}
    r = run(served, "i-1", "stop", quiet)
    assert r["verdict"] == "stop" and "shop (healthy)" in r["headline"]
    night = run({"describe_instances": SERVERS}, "i-1", "hours", {**quiet, "CPUUtilization": 60}, off={"night": True, "weekend": False, "start": 20, "end": 8})
    assert night["verdict"] == "stop" and "in 24 of 24 hours" in " ".join(night["facts"])


def test_errors_are_unknown_not_safe():
    assert run({"describe_volumes": Refused("InvalidVolume.NotFound")}, "vol-1")["verdict"] == "gone"
    refused = run({"describe_volumes": Refused("UnauthorizedOperation")}, "vol-1")
    assert refused["verdict"] == "unknown" and "read-only role" in refused["unknown"][0]
    r = run({"describe_volumes": volume(False), "describe_snapshots": Refused("UnauthorizedOperation")}, "vol-1")
    assert "Could not read its snapshots" in r["unknown"][0] and "once you have a snapshot" in r["headline"]
    assert run({}, "arn:aws:strange:us-east-1:1:thing/one")["verdict"] == "unknown"
    own = run({"describe_stack_resources": {"StackResources": [{"StackName": "costlens-lake", "PhysicalResourceId": "one"}]}}, "arn:aws:strange:us-east-1:1:thing/one")
    assert own["verdict"] == "stop" and "CostLens itself" in own["headline"]


def test_trails():
    found = lambda *names: d.trails(clients({"describe_trails": {"trailList": [{"Name": n, "IsMultiRegionTrail": True, "S3BucketName": "logs"} for n in names]}}), "1" * 12, "us-east-1")
    assert [found()["verdict"], found("main")["verdict"], found("main", "extra")["verdict"]] == ["ok", "stop", "care"]


def test_only_accounts_in_scope_can_be_checked(backend, monkeypatch):
    from costlens.agent import cloud_tools
    monkeypatch.setattr(cloud_tools, "_read_clients", lambda: clients({}))
    item = {"id": "a", "name": "a", "resource": "i-1", "account": "999999999999", "region": "us-east-1"}
    with pytest.raises(PermissionError):
        dispatch(backend, "dashboard_checks", {"items": [item], "action": "stop"})
    with pytest.raises(PermissionError):
        dispatch(backend, "dashboard_names", {"places": [["999999999999", "us-east-1"]]})
    assert dispatch(backend, "dashboard_checks", {"items": [{**item, "account": backend.scope.accounts[0]}], "action": "stop"})["checks"][0]["verdict"] == "gone"


def test_the_agent_can_follow_the_chain_and_cannot_invent_amounts():
    asked = []

    class Tools:
        def call(self, name, **arguments):
            asked.append((name, arguments))
            return {"status": "ok", "checks": [{"verdict": "stop", "headline": "checkout-api is in use."}]}

    class Model:
        model, turns = "test", []

        def create(self, system, messages, tools):
            self.turns.append(messages)
            say = lambda text: ModelTurn("end_turn", [{"type": "text", "text": text}])
            return [ModelTurn("tool_use", [{"type": "tool_use", "id": "1", "name": "check_resource", "input": {"resource": "i-1", "account": "1" * 12, "region": "us-east-1", "action": "stop"}}]),
                    say("You would save $99.00."), say("No. checkout-api uses it. You would save $2.00.")][len(self.turns) - 1]
    r = answer_what_if("is it safe?", {"cost": "You would save about $2.00 a month"}, [], Tools(), Model())
    assert r["status"] == "ok" and r["message"].startswith("No. checkout-api") and asked[0][0] == "dashboard_checks"
    with pytest.raises(PermissionError):
        WhatIfTools(Tools(), {}).call("query_costs")
    with pytest.raises(ValueError):
        WhatIfTools(Tools(), {}).call("check_resource", resource="i-1; rm", account="1" * 12, region="us-east-1", action="stop")


def test_questions_about_use():
    vocab = Vocabulary(["AmazonEC2", "AmazonVPC"], {}, ["us-east-1"], [], {})
    for question, label in (("Is anything using the public IP address?", "Public IPv4"), ("is it safe to delete the disk", "Disks"), ("what if I delete the disks", "Disks"), ("what if I remove the public ip", "Public IPv4")):
        assert read(question, vocab)["label"] == label
    last = read("what if I delete the disks", vocab)
    assert read("what breaks if I do it?", vocab, last=last)["label"] == "Disks" and read("is it attached to a machine", vocab, last=last)["action"] == "delete"
    assert read("who uses checkout", vocab, always=True)["words"] == ["checkout"]
    for other in ("Which services are used most?", "Show cost by service", "Is the EC2 cost going up?", "Is the bill higher because of S3 usage?"):
        assert read(other, vocab) is None


def test_the_summary_says_how_much_is_safe(fresh_conn, monkeypatch):
    from costlens import cloud_app
    from costlens.agent.orchestrator import Orchestrator
    monkeypatch.setattr(cloud_app, "enabled", lambda: True)
    item = lambda n: {"id": n, "name": n, "resource": n, "code": "AmazonEC2", "kind": "Disk", "account_id": "1", "region": "us-east-1", "picked": True, "saving_nanos": str(2 * 10**9)}
    result = {"items": [item("a"), item("b"), item("c")]}
    check = lambda *verdicts: Orchestrator(fresh_conn)._what_if_checks({"action": "delete", "topic": "", "zone": 0}, {"lines": []}, result)["summary"] if not monkeypatch.setattr(
        cloud_app, "live_checks", lambda *a, **k: [{"id": i, "verdict": v} for i, v in zip("abc", verdicts)]) else None
    assert "$2.00 of the $6.00 a month looks safe to save now; $2.00 a month needs a check first." in check("ok", "care", "stop")
    assert "Nothing here can be saved safely" in check("stop", "stop", "stop")


def test_a_follow_up_sets_the_change_and_keeps_what_is_ticked(fresh_conn):
    from costlens.agent.orchestrator import Orchestrator
    o = Orchestrator(fresh_conn)
    ticked = {"action": "none", "items": ["1|AmazonEC2|vol-1"], "section": "storage", "label": "", "filters": {}}
    assert o._adopt("What if I delete it?", ticked) == {**ticked, "action": "delete"}
    assert o._adopt("Who made this disk?", ticked) == ticked  # not a change: nothing to adopt
    night = o._adopt("And if I switch it off at night?", {**ticked, "percent": -30})
    assert night["action"] == "hours" and night["items"] == ticked["items"] and "percent" not in night and night["off"]["night"] is True
