"""What breaking a written policy costs, and exceptions that end."""
from datetime import date, timedelta

import pytest

from costlens import store
from costlens.agent import authored_rules, cloud_tools, governance_inventory, policy_language
from costlens.query import policy_costs

from .test_group_clues import bill
from .test_kpi_tracker import line
from .test_server import call, server  # noqa: F401 - fixtures

DAY, ONE, TWO = date(2026, 11, 20), "111111111111", "222222222222"
ARN = "arn:aws:lambda:us-east-1:111111111111:function:"
LINES = [line("AmazonEC2", "BoxUsage:t3.small", 40, resource="i-0aa", team="shop", line_item_usage_account_id=ONE),
         line("AmazonEC2", "EBS:VolumeUsage.gp2", 6, resource="vol-0bb", team="shop", line_item_usage_account_id=ONE),
         line("AWSLambda", "Lambda-GB-Second", 2, resource=ARN + "search", team="search", line_item_usage_account_id=ONE),
         line("AmazonS3", "TimedStorage-ByteHrs", 9, resource="search", team="search", line_item_usage_account_id=ONE),
         line("AmazonS3", "Requests-Tier1", 1, resource="search", line_item_usage_account_id=ONE),
         line("AmazonEC2", "BoxUsage:t3.small", 70, resource="i-0aa", team="other", line_item_usage_account_id=TWO)]
GROUP = {"default": "Unallocated", "rules": [{"value": "Shop", "when": [{"field": "tag:user_team", "op": "is", "values": ["shop"]}]},
                                             {"value": "Search", "when": [{"field": "tag:user_team", "op": "is", "values": ["search"]}]}]}
ASKED = [{"kind": "ec2", "account": ONE, "id": "i-0aa"}, {"kind": "ebs", "account": ONE, "id": "vol-0bb"}, {"kind": "lambda", "account": ONE, "id": "Search"},
         {"kind": "s3", "account": ONE, "id": "search"}, {"kind": "ec2", "account": ONE, "id": "i-0new"}]


def rule(key, *resources):
    return {"rule_key": key, "resources": [dict(kind=k, id=i, account=ONE, region="us-east-1", outcome=o) for k, i, o in resources]}


def test_each_resource_is_priced_in_its_own_account_and_never_mixed_with_a_namesake():
    found = policy_costs.athena_costs(bill(LINES), ASKED, DAY - timedelta(days=30), DAY, GROUP)
    usd = [c and round(c["nanos"] / 1e9, 2) for c in found["costs"]]
    assert usd == [40.0, 6.0, 2.0, 10.0, None] and found["left_out"] == 0  # the other account's i-0aa is not counted; the function and the bucket called search stay apart
    assert found["costs"][3]["groups"] == {"Search": 9_000_000_000, "Unallocated": 1_000_000_000} and found["costs"][0]["groups"] == {"Shop": 40_000_000_000}
    plain = policy_costs.athena_costs(bill(LINES), ASKED[:1], DAY - timedelta(days=30), DAY)
    assert plain["costs"][0]["nanos"] == 40_000_000_000 and plain["costs"][0]["groups"] == {"": 40_000_000_000}


def test_a_resource_that_breaks_two_policies_counts_once_and_each_application_gets_a_line():
    rules = [rule("p1", ("ec2", "i-0aa", "non_compliant"), ("ebs", "vol-0bb", "compliant"), ("ec2", "i-0new", "non_compliant"), ("s3", "search", "unknown")),
             rule("p2", ("ec2", "i-0aa", "non_compliant"), ("s3", "search", "excepted"), ("lambda", "Search", "non_compliant"))]
    asked = policy_costs.wanted(rules)
    assert [a["id"] for a in asked] == ["i-0aa", "i-0new", "Search", "search", "vol-0bb"]  # non-compliant first, each resource once
    made = policy_costs.priced(rules, asked, policy_costs.athena_costs(bill(LINES), asked, DAY - timedelta(days=30), DAY, GROUP), True)
    assert (made["total"]["display"], made["total"]["resources"], made["total"]["unpriced"]) == ("$42.00", 2, 1)  # 40 once, plus 2; the new server is not on the bill
    assert (made["rules"]["p1"]["display"], made["rules"]["p1"]["unpriced"], made["rules"]["p2"]["display"]) == ("$40.00", 1, "$42.00")
    assert made["rules"]["p1"]["items"] == {f"{ONE}|us-east-1|i-0aa": {"display": "$40.00", "application": "Shop"}, f"{ONE}|us-east-1|i-0new": {"display": None, "application": None}}
    assert made["rules"]["p2"]["items"][f"{ONE}|us-east-1|search"] == {"display": "$10.00", "application": "Search"}  # where most of its cost is billed
    assert [(a["name"], a["checks"], a["compliant"], a["non_compliant"], a["excepted"], a["percent"], a["display"]) for a in made["applications"]] == [
        ("Shop", 3, 1, 2, 0, 33, "$40.00"), ("Search", 2, 0, 1, 1, 50, "$2.00"), (policy_costs.NOT_BILLED, 1, 0, 1, 0, 0, "$0.00")]
    ungrouped = policy_costs.priced(rules, asked, policy_costs.athena_costs(bill(LINES), asked, DAY - timedelta(days=30), DAY), False)
    assert ungrouped["applications"] == [] and ungrouped["total"]["display"] == "$42.00" and ungrouped["rules"]["p1"]["items"][f"{ONE}|us-east-1|i-0aa"]["application"] is None


def test_the_cost_tool_takes_only_plain_resources():
    made = bill(LINES)
    made.scope.workspace_id, made.scope.reference_date = "w", DAY.isoformat()
    found = cloud_tools.dispatch(made, "dashboard_resource_costs", {"resources": ASKED[:2], "virtual": {"App": GROUP}})
    assert found["status"] == "ok" and [c["nanos"] for c in found["costs"]] == [40_000_000_000, 6_000_000_000] and set(found["window"]) == {"start", "end"}
    for wrong in ([], [{"kind": "ec2", "account": ONE}], [{"kind": "table", "account": ONE, "id": "x"}], [{"kind": "ec2", "account": "1", "id": "i-0aa"}],
                  [{"kind": "ec2", "account": ONE, "id": "i-0aa' OR 1=1 --"}], [{"kind": "ec2", "account": ONE, "id": "i-0aa", "sql": "x"}]):
        with pytest.raises(ValueError):
            cloud_tools.dispatch(made, "dashboard_resource_costs", {"resources": wrong})
    with pytest.raises(ValueError):
        cloud_tools.dispatch(made, "dashboard_resource_costs", {"resources": ASKED[:1], "virtual": {"A": GROUP, "B": GROUP}})


class Aws:
    def describe_regions(self, **kw):
        return {"Regions": [{"RegionName": "us-east-1"}]}

    def list_functions(self, **kw):
        return {"Functions": [{"FunctionName": "old", "Runtime": "python3.9"}, {"FunctionName": "older", "Runtime": "python3.9"}, {"FunctionName": "new", "Runtime": "python3.12"}]}


def checked(conn, today):
    report = {"registered_accounts": [ONE]}
    governance_inventory.augment(conn, report, None, lambda: None, lambda api, account, region: Aws())
    return authored_rules.results(conn, report, detail=True, today=today)[0]


def test_an_exception_has_an_owner_a_reason_and_an_end(tmp_path):
    conn = store.connect(tmp_path / "t.sqlite")
    key = policy_language.key_for({"service": "lambda", "any_of": [[{"field": "runtime", "op": "eq", "value": "python3.9"}]]})
    authored_rules.save(conn, "old python", key)
    today, old = date(2026, 12, 20), {"id": "old", "account": ONE, "region": "us-east-1"}
    for owner, reason, until in (("", "moving in January", "2027-01-31"), ("Asha", "", "2027-01-31"), ("Asha", "x", "2026-12-20"), ("Asha", "x", "2028-01-01"), ("Asha", "x", "soon")):
        with pytest.raises(ValueError):
            authored_rules.add_exception(conn, key, old, owner, reason, until, "me", today)
    assert authored_rules.add_exception(conn, key, old, "Asha", "moving in January", "2027-01-31", "me", today) == "2027-01-31"
    found = checked(conn, today)
    assert found["failed"] == [f"older ({ONE}, us-east-1)"] and found["passed"] == 1 and found["checked"] == 3
    assert [(x["id"], x["owner"], x["reason"], x["expires_on"]) for x in found["excepted"]] == [("old", "Asha", "moving in January", "2027-01-31")]
    assert {r["id"]: r["outcome"] for r in found["resources"]} == {"old": "excepted", "older": "non_compliant", "new": "compliant"}
    later = checked(conn, date(2027, 2, 1))  # the day after it ends, the resource is non-compliant again, and the page can say why
    assert later["failed"] == [f"old ({ONE}, us-east-1)", f"older ({ONE}, us-east-1)"] and later["excepted"] == [] and later["failed_items"][0]["ended"] == {"owner": "Asha", "expires_on": "2027-01-31"}
    assert authored_rules.add_exception(conn, key, old, "Ravi", "a longer move", "2027-03-31", "me", today) == "2027-03-31"  # a newer one replaces the older one
    again = checked(conn, today)
    assert [(x["owner"], x["expires_on"]) for x in again["excepted"]] == [("Ravi", "2027-03-31")]
    number = again["excepted"][0]["exception_id"]
    assert authored_rules.end_exception(conn, number) and not authored_rules.end_exception(conn, number) and checked(conn, today)["excepted"] == []
    authored_rules.add_exception(conn, key, old, "Ravi", "again", "2027-03-31", "me", today)
    assert authored_rules.remove(conn, key) and conn.execute("SELECT COUNT(*) FROM gov_rule_exceptions").fetchone()[0] == 0  # a removed policy takes its exceptions with it


def test_the_routes_price_the_policies_and_save_an_exception_only_for_a_non_compliant_resource(server, monkeypatch):  # noqa: F811
    from costlens import server as app
    assert call(server, "GET", "/api/govern/costs")[1] == {"state": "unavailable"}  # no bill here
    key = policy_language.key_for({"service": "lambda", "any_of": [[{"field": "runtime", "op": "eq", "value": "python3.9"}]]})
    report = lambda: {"state": "ok", "registered_accounts": [ONE], "violations": [], "guardrails": [], "policies": [], "totals": {}}
    monkeypatch.setattr(app.cloud_app, "enabled", lambda: True)
    monkeypatch.setattr(app.cloud_app, "governance", report)
    monkeypatch.setattr(app.cloud_app, "compile_policy", lambda text: {"service": "lambda", "any_of": [[{"field": "runtime", "op": "eq", "value": "python3.9"}]]})
    monkeypatch.setattr(governance_inventory, "_read_role", lambda: (lambda api, account, region: Aws()))
    assert call(server, "POST", "/api/govern/rules", {"instruction": "old python"})[0] == 200
    asked = []
    monkeypatch.setattr(app.cloud_app, "resource_costs", lambda resources, group="": asked.append((resources, group)) or {
        "status": "ok", "window": {"start": "2026-11-20", "end": "2026-12-20"}, "left_out": 0, "costs": [{"nanos": 3_100_000_000, "groups": {"": 3_100_000_000}} if r["id"] == "old" else None for r in resources]})
    status, made, _ = call(server, "GET", "/api/govern/costs")
    assert status == 200 and made["state"] == "ok" and (made["total"]["display"], made["total"]["resources"], made["total"]["unpriced"]) == ("$3.10", 1, 1) and made["applications"] == []
    assert [r["id"] for r in asked[0][0]] == ["old", "older", "new"] and asked[0][1] == "" and made["rules"][key]["items"][f"{ONE}|us-east-1|old"]["display"] == "$3.10"
    assert call(server, "GET", "/api/govern/costs?group=nobody")[0] == 400
    body = {"rule_key": key, "id": "old", "account": ONE, "region": "us-east-1", "owner": "Asha", "reason": "moving in January", "expires_on": (date.today() + timedelta(days=30)).isoformat()}
    assert call(server, "POST", "/api/govern/rules/exception", {**body, "id": "new"})[0] == 400  # a compliant resource needs no exception
    assert call(server, "POST", "/api/govern/rules/exception", {**body, "rule_key": "v1:nobody"})[0] == 400 and call(server, "POST", "/api/govern/rules/exception", {**body, "owner": ""})[0] == 400
    status, saved, _ = call(server, "POST", "/api/govern/rules/exception", body)
    rules = saved["authored_rules"][0]
    assert status == 200 and rules["failed"] == [f"older ({ONE}, us-east-1)"] and rules["excepted"][0]["owner"] == "Asha"
    assert call(server, "GET", "/api/govern/costs")[1]["total"]["display"] == "$0.00"  # an excepted resource is no longer money outside policy
    number = rules["excepted"][0]["exception_id"]
    status, ended, _ = call(server, "POST", "/api/govern/rules/exception/end", {"id": number})
    assert status == 200 and ended["authored_rules"][0]["excepted"] == [] and call(server, "POST", "/api/govern/rules/exception/end", {"id": number})[0] == 400
