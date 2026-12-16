"""Who did what: people and deployments read from trail records, and questions in plain words."""
import json
from datetime import date

import pytest

from costlens.agent.audit import read
from costlens.agent.cloud_runtime import WhatIfTools
from costlens.agent.interpreter import Vocabulary
from costlens.query import audit as a
from costlens.query.model import QueryError
from tests.test_scoped_athena import backend

DAY = date(2026, 12, 16)
VOCAB = Vocabulary(["AmazonEC2"], {"1" * 12: "Main"}, ["us-east-1", "eu-central-1"], [], {})


def row(name, time="2026-12-15T17:24:39Z", **more):
    r = {"eventid": name + time, "eventtime": time, "eventsource": "ec2.amazonaws.com", "eventname": name, "awsregion": "us-east-1", "recipientaccountid": "1" * 12, "errorcode": None, "useragent": "", "who_type": "Root",
         "who_arn": "arn:aws:iam::1:root", "who_name": None, "invoked": None, "issuer": None, "asked": None, "answered": None, "hit": "true", "hits": "1"}
    return {**r, **{k: json.dumps(v) if isinstance(v, (dict, list)) else v for k, v in more.items()}}


STACK = row("CreateStack", "2026-12-15T17:24:00Z", eventsource="cloudformation.amazonaws.com", useragent="aws-mcp.amazonaws.com", invoked="aws-mcp.amazonaws.com", hit="false", asked={"stackName": "costlens-testbed"})
SERVER = row("RunInstances", invoked="cloudformation.amazonaws.com", answered={"requestId": "x", "instancesSet": {"items": [{"instanceId": "i-0ee", "imageId": "ami-1", "subnetId": "subnet-1"}]}})


def test_a_server_is_traced_to_its_deployment():
    events = [a.event(r) for r in (STACK, SERVER)]
    assert events[1]["what"] == ["i-0ee"] and events[1]["who"] == "the root user" and events[1]["how"] == "CloudFormation"
    found = {"events": [e for e in events if e["hit"]], "stacks": [events[0]]}
    changes = a.group(found, {"i-0ee": "checkout-api"})
    assert len(changes) == 1 and changes[0]["parts"] == ["started a new server checkout-api (i-0ee)"]
    assert a.sentence(changes[0]) == "The root user created the stack costlens-testbed on 15 December at 17:24 UTC, through an AI assistant connected to AWS"

    assert a.answer(changes[0], ["i-0ee"], "created") == "checkout-api was created on 15 December at 17:24 UTC, when the root user created the stack costlens-testbed, through an AI assistant connected to AWS"


def test_the_state_of_a_server_is_not_its_name():
    full = {"instancesSet": {"items": [{"instanceId": "i-0ee", "instanceState": {"code": 0, "name": "pending"}, "stateReason": {"code": "pending", "message": "pending"}}]}}
    for answered in (full, json.dumps(full)[:-3]):  # a long record is cut
        events = [a.event(r) for r in (STACK, row("RunInstances", invoked="cloudformation.amazonaws.com", answered=answered))]
        assert events[1]["what"] == ["i-0ee"]
    change = {"parts": ["started a new server checkout-api (i-0ee), sg-1"], "time": "2026-12-15T17:24:00Z", "who": "the root user", "did": "deployed the stack", "what": "testbed", "how": "CloudFormation"}
    assert a.answer(change, ["i-0ee"], "created").startswith("checkout-api was created on")
    assert a.answer({**change, "parts": ["created the table orders, pending"]}, ["orders"], "created").startswith("orders was created on")


def test_people_and_programs():
    who = lambda **more: a.event(row("CreateVolume", **more))
    sso = who(who_type="AssumedRole", issuer="AWSReservedSSO_AdministratorAccess_1", who_arn="arn:aws:sts::1:assumed-role/AWSReservedSSO_AdministratorAccess_1/asha@example.com", useragent="Mozilla/5.0")
    assert (sso["who"], sso["how"], sso["person"]) == ("asha@example.com", "the AWS console", True)
    assert who(who_type="IAMUser", who_arn="arn:aws:iam::1:user/Finops-agent", useragent="aws-cli/2")["who"] == "user Finops-agent"
    assert who(who_type="AssumedRole", issuer="deploy", who_arn="x", useragent="Terraform/1.9")["how"] == "Terraform"
    assert who(who_type=None, who_arn=None, invoked="glue.amazonaws.com")["person"] is False
    assert who(who_type="Unknown", who_arn=None, invoked="cloudtrail.amazonaws.com")["who"] == "AWS (cloudtrail)"
    assert a.event(row("StartBuild", asked={"registryId": "1" * 12, "projectName": "site"}))["what"] == ["site"]
    assert a.words({"name": "CreateNatGateway"}) == "created nat gateway" and a.event(row("CreateFunction20150331"))["name"] == "CreateFunction"


def test_filters_are_checked_and_text_is_quoted(backend):
    for raw in ({"kind": "x"}, {"names": ["a' OR 1"]}, {"who": "a b"}, {"accounts": ["1"]}, {"regions": ["moon"]}, {"start": "soon"}, {"sql": "x"}, {"start": "2026-12-16", "end": "2026-12-01"}):
        with pytest.raises(QueryError):
            a.validate(raw, DAY)
    records = a.AuditBackend(backend, "s3://costlens-lake-trail-1/")
    sent = {}
    records._check = lambda source: setattr(records, "accounts", ("1" * 12,))
    records._execute = lambda source, sql, params: (sent.update(sql=sql), ([], {}))[1]
    assert a.search(records, a.validate({"kind": "created", "names": ["checkout-api"]}, DAY))["events"] == []
    assert "'checkout-api'" in sent["sql"] and "'StartQueryExecution'" in sent["sql"] and "sourceipaddress" not in sent["sql"] and "accesskeyid" not in sent["sql"]
    with pytest.raises(PermissionError):
        a.search(records, a.validate({"accounts": ["9" * 12]}, DAY))


def test_the_tables_must_be_where_the_operator_put_them(backend):
    records, table = a.AuditBackend(backend, "s3://trail-1-bucket/"), {"TableType": "EXTERNAL_TABLE", "StorageDescriptor": {"Location": "s3://trail-1-bucket/AWSLogs/o/"},
              "Parameters": {"projection.enabled": "true", "projection.account.values": "1" * 12, "storage.location.template": "s3://trail-1-bucket/AWSLogs/o/${account}"}}
    first = backend.glue.get_table
    records.glue = type("Glue", (), {"get_table": staticmethod(lambda **k: {"Table": table} if k["Name"].startswith("audit") else first(**k)), "get_partitions": staticmethod(lambda **k: {"Partitions": []})})()
    records._check("audit-trail")
    assert records.accounts == ("1" * 12,)
    table["Parameters"]["storage.location.template"] = "s3://elsewhere/${account}"
    with pytest.raises(PermissionError):
        records._check("audit-trail")


@pytest.mark.parametrize("question, kind, thing, names", [
    ("who created checkout-api?", "created", "", ["checkout-api"]), ("Who deployed the costlens stack", "deployed", "stack", ["costlens"]), ("who deleted the Europe load balancer?", "deleted", "load balancer", []),
    ("Who logged in to the console today", "logins", "", []), ("who opened a port in the firewall", "changed", "firewall rule", []), ("Who created the arc trial", "created", "trail", []), ("what was deployed this week", "deployed", "", [])])
def test_questions(question, kind, thing, names):
    f = read(question, VOCAB, DAY)["filters"]
    assert (f["kind"], f["thing"], f["names"]) == (kind, thing, names)
    a.validate(f, DAY)


def test_periods_accounts_and_other_questions():
    f = read("show changes in production-1 yesterday", VOCAB, DAY, {"2" * 12: "production-1"})["filters"]
    assert (f["start"], f["end"], f["accounts"]) == ("2026-12-15", "2026-12-16", ["2" * 12])
    last = read("who created checkout-api?", VOCAB, DAY)
    assert read("and who deleted it?", VOCAB, DAY, last=last)["filters"]["names"] == ["checkout-api"]
    for other in ("What changed in cost last month", "Why did cost increase last month?", "Which services changed the most compared to last month", "Show cost by service", "what if I stop EC2", "who uses the public ip", "Cost by team month over month",
                  "Which services went up compared to last month?", "Show the same change by account"):
        assert read(other, VOCAB, DAY) is None, other


def test_the_agent_searches_by_name_and_id():
    asked = []

    class Tools:
        def call(self, name, **arguments):
            asked.append(arguments["filters"])
            return {"status": "ok", "names": {"1" * 12: "main"}, "found": {"events": [a.event(SERVER)], "stacks": [], "hits": 1}}
    tools = WhatIfTools(Tools(), {"titles": {"i-0ee": "checkout-api"}}, "activity_result")
    empty = dict.fromkeys(("who", "start", "end", "account", "region"), "")
    r = tools.call("audit_events", kind="created", resource="checkout-api", **empty)
    assert asked == [{"kind": "created", "names": ["checkout-api", "i-0ee"]}] and "checkout-api (i-0ee) on 15 December" in r["changes"][0] and "titles" not in tools.call("activity_result")
    with pytest.raises(ValueError):
        tools.call("audit_events", kind="created")
