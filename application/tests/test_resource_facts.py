"""Live facts of one resource, the size comparison, and questions about an investigation."""
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

from costlens import recommendation_reviews as reviews
from costlens.agent import cloud_runtime
from costlens.agent.investigator import ModelTurn
from costlens.agent.recommendation_playbooks import DISK, SERVER, parse, playbook, question
from costlens.query import resource_evidence, resource_facts as rf
from tests.test_dependencies import NOW, Refused, SERVERS, clients

ACCOUNT, REGION, NAME = "1" * 12, "eu-central-1", "i-0abc"
ARN = f"arn:aws:ec2:{REGION}:{ACCOUNT}:instance/{NAME}"


def size(name, arch, memory=2048, vcpus=2):
    return {"InstanceType": name, "VCpuInfo": {"DefaultVCpus": vcpus}, "MemoryInfo": {"SizeInMiB": memory}, "ProcessorInfo": {"SupportedArchitectures": [arch]}, "BurstablePerformanceSupported": True,
            "NetworkInfo": {"NetworkCards": [{"BaselineBandwidthInGbps": 0.128}]}, "EbsInfo": {"EbsOptimizedInfo": {"BaselineThroughputInMBps": 21.75}}}


SIZES = {"describe_instance_types": {"InstanceTypes": [size("t3.small", "x86_64"), size("t4g.small", "arm64"), size("t4g.nano", "arm64", 512)]}}
QUIET = {"CPUUtilization": 1.8, "CPUCreditBalance": 576, "CPUSurplusCreditsCharged": 0, "NetworkIn": 1e6, "NetworkOut": 4e6, "EBSReadBytes": 0, "EBSWriteBytes": 1e6, "StatusCheckFailed": 0}
read = lambda answers, usage=None, resource=ARN, **more: rf.read(clients({**SIZES, **answers}, usage), ACCOUNT, REGION, resource, now=NOW, **more)


def test_a_deleted_server_is_still_judged_from_its_recorded_load():
    f = read({"describe_instances": Refused("InvalidInstanceID.NotFound")}, QUIET, compare_to="t4g.small", billed=lambda: {"type": "t3.small", "until": "2026-12-15 13:00 UTC"})
    assert f["exists"] is False and f["state"] == "deleted" and f["type"] == "t3.small" and f["bill_ends"].startswith("2026-12-15")
    assert f["load"]["cpu_average"] == "1.8%" and "Not measured" in f["load"]["memory"] and len(f["load"]["daily_cpu"]) >= 2
    c = f["comparison"]
    assert c["result"] == "fits" and {x["what"] for x in c["checks"]} == {"Processor, all day", "Processor, busiest moment", "Memory", "Network", "Disk speed"}
    assert "20.0%" in c["checks"][0]["text"] and "ARM" in c["other_processor"]


def test_a_busy_server_does_not_fit_and_less_unmeasured_memory_is_checked():
    running = {"describe_instances": {"Reservations": [{"Instances": [{**SERVERS["Reservations"][0]["Instances"][0], "InstanceId": NAME, "InstanceType": "t3.small", "LaunchTime": NOW}]}]}}
    f = read(running, {**QUIET, "CPUUtilization": 45}, compare_to="t4g.small")
    assert f["exists"] and f["name"] == "checkout-api" and f["comparison"]["result"] == "too small" and "48 of 48 hours" in f["comparison"]["checks"][0]["text"]
    f = read(running, QUIET, compare_to="t4g.nano")
    assert {x["what"]: x["result"] for x in f["comparison"]["checks"]} == {"Processor, all day": "fits", "Processor, busiest moment": "fits", "Memory": "check", "Network": "fits", "Disk speed": "fits"}
    assert f["comparison"]["result"] == "check"
    assert read(running, {}, compare_to="t4g.small")["comparison"]["result"] == "check"  # without readings nothing is called safe
    with pytest.raises(ValueError):
        read(running, QUIET, compare_to="t4g.small; DROP")


def test_the_bill_is_searched_under_both_names_of_a_server():
    assert resource_evidence.billed_names(ACCOUNT, REGION, ARN) == [ARN, NAME]
    assert resource_evidence.billed_names(ACCOUNT, REGION, "i-0abc") == ["i-0abc", ARN]
    assert resource_evidence.billed_names(ACCOUNT, REGION, "arn:aws:s3:::logs") == ["arn:aws:s3:::logs", "logs"]
    lb = f"arn:aws:elasticloadbalancing:{REGION}:{ACCOUNT}:loadbalancer/app/x/1"
    assert resource_evidence.billed_names(ACCOUNT, REGION, lb) == [lb]


def event(name, time, who="user Ann", how="the AWS API", what=(NAME,)):
    return {"id": name + time, "time": time, "name": name, "service": "ec2", "account": ACCOUNT, "region": REGION, "who": who, "person": True, "how": how, "what": list(what), "ids": [w.lower() for w in what], "failed": "", "hit": True}


def test_the_records_name_who_made_and_deleted_it():
    h = rf.history({"events": [event("RunInstances", "2026-11-04T10:19:30Z", how="CloudFormation"), event("CreateSnapshots", "2026-11-05T20:00:00Z"), event("TerminateInstances", "2026-12-15T14:13:05Z", who="the root user")],
                    "stacks": [event("CreateStack", "2026-11-04T10:19:00Z", what=("shop",))]}, NAME)
    assert h["created_by"] == "user Ann on 4 November at 10:19 UTC, as part of the CloudFormation stack shop"
    assert h["deleted_by"].startswith("the root user on 15 December at 14:13 UTC") and "shared login" in h["note"] and len(h["changes"]) == 1
    lb = rf.record_name(f"arn:aws:elasticloadbalancing:{REGION}:{ACCOUNT}:loadbalancer/app/Shop/1a")
    assert lb == "app/Shop/1a" and rf.history({"events": [event("DeleteLoadBalancer", "2026-12-15T12:59:00Z", what=(lb,))], "stacks": []}, lb)["deleted_by"].startswith("user Ann")
    assert rf.history({"events": [], "stacks": []}, NAME)["created_by"].startswith("Not in the records")


REC = {"id": "coh-1", "service": "ec2", "title": "MigrateToGraviton: t3.small → t4g.small", "recommended": "t4g.small", "account_id": ACCOUNT, "region": REGION, "resource_id": NAME, "resource_arn": ARN}
FACTS = {"status": "ok", "resource": NAME, "kind": "server", "exists": False, "created_by": "user Ann on 4 November at 10:19 UTC", "load": {"cpu_average": "1.8%"}}


class Tools:
    def __init__(self):
        self.calls = []

    def initialize(self):
        return {}

    def call(self, name, **arguments):
        self.calls.append((name, arguments))
        return {"recommendation_detail": {"status": "ok", "recommendation": REC}, "resource_facts": FACTS, "resource_usage": {"status": "ok", "total_cost_display": "$16.46", "tags": {"Team": "web"}}}[name]


def client(*texts):
    turns = iter(ModelTurn("end_turn", [{"type": "text", "text": t}]) for t in texts)
    seen = []
    return SimpleNamespace(model="test", seen=seen, create=lambda system, messages, tools: (seen.append((system, messages, tools)), next(turns))[1])


def test_an_investigation_of_a_deleted_server_says_so_and_returns_its_facts(monkeypatch):
    monkeypatch.delenv("COSTLENS_MODEL_TIERS", raising=False)
    tools = Tools()
    r = cloud_runtime.invoke({"operation": "investigate_recommendation", "recommendation_id": "coh-1"}, tools=tools, client=client("Verdict: Not enough evidence\nConfidence: low\nSummary: It used 1.8%."))
    assert r["status"] == "ok" and (r["verdict"], r["confidence"]) == ("Already gone", "high") and r["facts"]["owner"] == "web" and r["facts"]["billed_30_days"] == "$16.46"
    assert ("resource_facts", {"account": ACCOUNT, "region": REGION, "resource": ARN, "compare_to": "t4g.small"}) in tools.calls
    assert [n for n, _ in tools.calls].count("recommendation_detail") == 1


def test_a_question_is_answered_from_live_facts_and_kept(monkeypatch, fresh_conn):
    monkeypatch.delenv("COSTLENS_MODEL_TIERS", raising=False)
    asked = client("No. It ran at 1.8% on average.")
    r = cloud_runtime.invoke({"operation": "recommendation_ask", "recommendation_id": "coh-1", "question": "Will it get slower?", "investigation": "Verdict: Already gone", "history": []}, tools=Tools(), client=asked)
    assert r["status"] == "ok" and r["message"].startswith("No.") and [s["tool"] for s in r["trace"]] == ["recommendation", "resource_facts"]
    assert {t["name"] for t in asked.seen[0][2]} == {"resource_facts", "resource_usage", "check_resource", "audit_events", "recommendation"}
    made_up = cloud_runtime.invoke({"operation": "recommendation_ask", "recommendation_id": "coh-1", "question": "Will it get slower?", "investigation": "", "history": []}, tools=Tools(), client=client("It ran at 77%.", "It ran at 77%."))
    assert made_up["status"] == "failed"
    reviews.save_investigation(fresh_conn, "ann", "coh-1", {"status": "ok", "verdict": "Already gone", "message": "x", "facts": FACTS, "recommendation": REC}, None)
    reviews.save_question(fresh_conn, "ann", "coh-1", "Will it get slower?", r, None)
    kept = reviews.reviews(fresh_conn, "ec2")["reviews"]["coh-1"]
    assert kept["investigation"]["facts"]["kind"] == "server" and kept["questions"][0]["answer"].startswith("No.")
    with pytest.raises(PermissionError):
        cloud_runtime.FollowUpTools(Tools(), {}, "recommendation").call("query_costs", start="x")


def test_playbooks_follow_the_kind_of_resource():
    assert playbook("ec2", NAME) is SERVER and playbook("ec2_other", "vol-0abc") is DISK
    text = question(REC, SERVER)
    assert "Go ahead | Check first" in text and text.count("How to decide.") == 1 and "Likely waste" not in text
    assert parse("Verdict: Keep as it is\nConfidence: medium") == {"verdict": "Keep as it is", "confidence": "medium"}
    assert cloud_runtime._wanted_size({"resource_id": "vol-0abc", "title": "Upgrade: gp2 → gp3"}) == "gp3" and cloud_runtime._wanted_size({"resource_id": "logs"}) == ""
