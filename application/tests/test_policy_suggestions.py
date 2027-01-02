"""Policies suggested from what almost every resource of a kind already does."""
from datetime import datetime, timezone

from costlens.agent import governance_inventory, policy_language, policy_suggestions

from .test_server import call, server  # noqa: F401 - fixtures

ONE = "111111111111"


def rows(kind, *facts):
    return {"records": [dict(service=kind, account=ONE, region="us-east-1", resource_id=f"{kind}-{n}", **f) for n, f in enumerate(facts)]}


def test_a_habit_of_eight_in_ten_is_offered_with_the_resources_that_break_it():
    buckets = rows("s3", *[{"versioning": "Enabled"}] * 8, {"versioning": "Off"}, {"versioning": "Suspended"})
    found = policy_suggestions.find({"s3": buckets})
    assert [(o["instruction"], o["evidence"], o["share"], [x["id"] for x in o["outliers"]]) for o in found] == [
        ("Mark buckets that do not keep old versions (versioning is not Enabled) as non-compliant", "8 of 10 buckets keep old versions of their objects. The other 2 are listed here.", 80, ["s3-8", "s3-9"])]
    spec = found[0]["policy"]
    assert found[0]["key"] == policy_language.key_for(spec) and [policy_language.matches(r, spec) for r in buckets["records"]] == [False] * 8 + [True, True]  # the same comparison that will check it
    assert policy_suggestions.find({"s3": buckets}, taken=[found[0]["key"]]) == []  # saved or turned down: not offered again
    assert policy_suggestions.find({"s3": buckets}, covered=[("s3", "versioning")]) == []  # a saved policy already compares this fact, in whatever words
    assert len(policy_suggestions.find({"s3": buckets}, covered=[("ec2", "versioning"), ("s3", "storage_gib")])) == 1


def test_two_of_three_is_not_a_habit_and_a_better_choice_is_never_flagged():
    assert policy_suggestions.find({"s3": rows("s3", {"versioning": "Enabled"}, {"versioning": "Enabled"}, {"versioning": "Off"})}) == []  # too few to call it a habit
    assert policy_suggestions.find({"s3": rows("s3", *[{"versioning": "Enabled"}] * 7, *[{"versioning": "Off"}] * 3)}) == []  # seven in ten is not enough
    assert policy_suggestions.find({"s3": rows("s3", *[{"versioning": "Off"}] * 9, {"versioning": "Enabled"})}) == []  # most buckets without versions is no reason to flag the one with
    disks = lambda old, new: rows("ebs", *[{"volume_type": "gp2", "tags_read": True}] * old, *[{"volume_type": "gp3", "tags_read": True}] * new)
    assert policy_suggestions.find({"ebs": disks(9, 1)}) == []  # the cheaper type is never the problem
    assert [o["instruction"] for o in policy_suggestions.find({"ebs": disks(1, 9)})] == ["Mark disks that are not of the type gp3 as non-compliant"]
    assert policy_suggestions.find({"ebs": rows("ebs", *[{"encrypted": False}] * 9, {"encrypted": True})}) == []
    assert policy_suggestions.find({"s3": rows("s3", *[{}] * 10), "glue": rows("glue", *[{"x": 1}] * 10)}) == []  # no fact, no habit; an unknown kind is left alone
    known = rows("rds", *[{"storage_encrypted": True}] * 4, {"storage_encrypted": False}, *[{}] * 5)
    assert [o["evidence"] for o in policy_suggestions.find({"rds": known})] == ["4 of 5 databases are encrypted. The other one is listed here."]  # counted only where the fact is known


def test_a_tag_most_resources_carry_is_offered_and_a_missing_tag_is_only_decided_where_tags_were_read():
    servers = rows("ec2", *[{"tag_owner": "shop", "tags_read": True, "tag_aws_cloudformation_stack_name": "x"}] * 9, {"tags_read": True, "tag_name": "old box"})
    found = policy_suggestions.find({"ec2": servers})
    assert [(o["instruction"], o["evidence"], [x["id"] for x in o["outliers"]]) for o in found] == [
        ("Mark servers without the tag owner as non-compliant", "9 of 10 servers have the tag owner. The other one is listed here.", ["ec2-9"])]  # tags that AWS sets, and rare tags, are not offered
    missing, there = {"field": "tag_owner", "op": "missing", "value": "true"}, {"field": "tag_owner", "op": "missing", "value": "false"}
    assert policy_language.compare({"tags_read": True}, missing) is True and policy_language.compare({"tags_read": True, "tag_owner": ""}, missing) is True
    assert policy_language.compare({"tags_read": True, "tag_owner": "shop"}, missing) is False and policy_language.compare({"tags_read": True, "tag_owner": "shop"}, there) is True
    assert policy_language.compare({}, missing) is None  # a kind whose tags were not read: not known, never non-compliant
    assert policy_language.compare({"tags_read": True}, {"field": "runtime", "op": "missing", "value": "true"}) is None  # only tags can be missing
    assert policy_language.validate({"service": "ec2", "any_of": [[missing]]}) and "op missing" in policy_language._guide()
    functions = rows("lambda", *[{"tag_owner": "shop"}] * 9, {})
    assert policy_suggestions.find({"lambda": functions}) == []  # the list of functions does not give their tags


class Aws:
    def __init__(self, api):
        self.api = api

    def describe_regions(self, **kw):
        return {"Regions": [{"RegionName": "us-east-1"}]}

    def list_buckets(self, **kw):
        return {"Buckets": [{"Name": f"b{n}", "CreationDate": datetime(2026, 1, 1, tzinfo=timezone.utc)} for n in range(10)]}

    def get_bucket_versioning(self, Bucket):
        return {"Status": "Enabled"} if Bucket not in ("b8", "b9") else {}

    def get_bucket_lifecycle_configuration(self, Bucket):
        return {"Rules": []}

    def describe_instances(self, **kw):
        return {"Reservations": [{"Instances": [{"InstanceId": f"i-{n}", "InstanceType": "t3.small", "State": {"Name": "running"}, "Tags": [{"Key": "Owner", "Value": "shop"}] if n else []} for n in range(6)]}]}

    def __getattr__(self, name):  # every other kind: nothing there
        return lambda **kw: {key: [] for key in ("Volumes", "Snapshots", "Addresses", "NatGateways", "DBInstances", "Functions", "LoadBalancers", "TargetGroups")}


def test_the_whole_account_is_read_and_the_routes_add_or_turn_down_a_suggestion(server, monkeypatch):  # noqa: F811
    from costlens import server as app
    found = governance_inventory.survey({"registered_accounts": [ONE]}, None, lambda api, account, region: Aws(api))
    assert set(found) == governance_inventory.SUPPORTED and len(found["s3"]["records"]) == 10 and len(found["ec2"]["records"]) == 6 and all(r["tags_read"] for r in found["ec2"]["records"])
    assert call(server, "GET", "/api/govern/suggestions")[1]["state"] == "unavailable"  # no account to read here
    monkeypatch.setattr(app.cloud_app, "enabled", lambda: True)
    monkeypatch.setattr(app.cloud_app, "governance", lambda: {"state": "ok", "registered_accounts": [ONE], "violations": [], "guardrails": [], "policies": [], "totals": {}})
    monkeypatch.setattr(governance_inventory, "_read_role", lambda: (lambda api, account, region: Aws(api)))
    monkeypatch.setattr(app.cloud_app, "resource_costs", lambda resources, group="": {"status": "ok", "costs": [{"nanos": 2_000_000_000, "groups": {}} if r["id"] == "b8" else None for r in resources]})
    status, made, _ = call(server, "GET", "/api/govern/suggestions?costs=1")
    assert status == 200 and made["state"] == "ok" and made["read"] == ["6 servers", "10 buckets"] and "at least 5" in made["rule"]
    offers = {o["instruction"]: o for o in made["suggestions"]}
    assert set(offers) == {"Mark buckets that do not keep old versions (versioning is not Enabled) as non-compliant", "Mark servers without the tag owner as non-compliant"}
    buckets, servers = offers["Mark buckets that do not keep old versions (versioning is not Enabled) as non-compliant"], offers["Mark servers without the tag owner as non-compliant"]
    assert (buckets["cost_display"], buckets["unpriced"], servers["evidence"]) == ("$2.00", 1, "5 of 6 servers have the tag owner. The other one is listed here.")
    assert call(server, "POST", "/api/govern/suggestions/accept", {"key": "v1:nobody"})[0] == 400  # only what is offered can be added
    status, added, _ = call(server, "POST", "/api/govern/suggestions/accept", {"key": servers["key"]})
    rule = added["authored_rules"][0]
    assert status == 200 and rule["instruction"] == servers["instruction"] and rule["failed"] == [f"i-0 ({ONE}, us-east-1)"] and rule["passed"] == 5  # the saved policy decides as the suggestion said
    assert call(server, "POST", "/api/govern/suggestions/dismiss", {"key": buckets["key"]})[0] == 200
    assert call(server, "GET", "/api/govern/suggestions")[1]["suggestions"] == []  # one is saved and one was turned down: neither comes back


class Tables:
    NAMES = [f"shop-{n}" for n in range(8)] + ["old-orders"]

    def list_tables(self, **kw):
        return {"TableNames": self.NAMES[4:]} if "ExclusiveStartTableName" in kw else {"TableNames": self.NAMES[:4], "LastEvaluatedTableName": "shop-3"}

    def describe_table(self, TableName):
        return {"Table": {"TableName": TableName, "TableArn": "arn:aws:dynamodb:us-east-1:111111111111:table/" + TableName, "ItemCount": 3, "CreationDateTime": datetime(2026, 1, 1, tzinfo=timezone.utc),
                          **({} if TableName == "shop-7" else {"BillingModeSummary": {"BillingMode": "PAY_PER_REQUEST"}}), "ProvisionedThroughput": {"ReadCapacityUnits": 1 if TableName == "shop-7" else 0}}}

    def describe_continuous_backups(self, TableName):
        return {"ContinuousBackupsDescription": {"PointInTimeRecoveryDescription": {"PointInTimeRecoveryStatus": "DISABLED" if TableName == "old-orders" else "ENABLED"}}}

    def list_tags_of_resource(self, ResourceArn):
        return {"Tags": [] if ResourceArn.endswith("shop-2") else [{"Key": "owner", "Value": "shop-team"}]}


def test_tables_are_read_with_how_they_are_billed_whether_they_can_be_restored_and_their_tags():
    from costlens.agent import policy_facts
    from costlens.query import policy_costs
    found, errors = policy_facts.rows(Tables(), "dynamodb", ONE, "us-east-1", datetime(2026, 12, 20, tzinfo=timezone.utc))
    by = {r["resource_id"]: r for r in found}
    assert errors == [] and len(found) == 9 and (by["shop-7"]["billing_mode"], by["shop-0"]["billing_mode"], by["old-orders"]["point_in_time_recovery"], by["shop-0"]["table_class"]) == ("PROVISIONED", "PAY_PER_REQUEST", "Disabled", "STANDARD")
    assert by["shop-0"]["tag_owner"] == "shop-team" and by["shop-2"]["tags_read"] is True and "tag_owner" not in by["shop-2"] and by["shop-0"]["item_count"] == 3 and by["shop-0"]["region"] == "us-east-1"
    offers = {o["instruction"]: [x["id"] for x in o["outliers"]] for o in policy_suggestions.find({"dynamodb": {"records": found}})}
    assert offers == {"Mark tables that are not billed in the mode PAY_PER_REQUEST as non-compliant": ["shop-7"], "Mark tables without point-in-time recovery as non-compliant": ["old-orders"],
                      "Mark tables without the tag owner as non-compliant": ["shop-2"]}
    assert "dynamodb" in policy_costs.MARKS and "billing_mode" in policy_facts.guide() and "read_units" in policy_language._guide()
