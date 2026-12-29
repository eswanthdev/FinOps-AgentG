"""Optimization rules in DynamoDB: reading, filling without overwriting edits, thresholds and enabled flags."""
import re
from datetime import date
from decimal import Decimal
from types import SimpleNamespace

from boto3.dynamodb.types import TypeDeserializer, TypeSerializer

from costlens.agent import cloud_tools
from costlens.query import optimization_rules as rules_mod
from costlens.query.optimization_rules import Rules, RulesTable
from costlens.query.optimize_lake import Report

SER, DES = TypeSerializer(), TypeDeserializer()


def typed(item):
    return {k: SER.serialize(rules_mod._dynamo(v)) for k, v in item.items()}


class FakeDynamo:
    """Enough of the DynamoDB client for scan (paged) and update_item (SET, if_not_exists, REMOVE)."""

    def __init__(self, items=(), page=2, fail=None):
        self.items = {(i["service"], i["rule_id"]): typed(i) for i in items}
        self.page, self.fail, self.updates = page, fail, []

    def scan(self, TableName, ExclusiveStartKey=None):
        if self.fail:
            raise self.fail
        keys = sorted(self.items)
        start = keys.index((ExclusiveStartKey["service"]["S"], ExclusiveStartKey["rule_id"]["S"])) + 1 if ExclusiveStartKey else 0
        chunk = keys[start:start + self.page]
        page = {"Items": [self.items[k] for k in chunk]}
        if start + self.page < len(keys):
            page["LastEvaluatedKey"] = {"service": {"S": chunk[-1][0]}, "rule_id": {"S": chunk[-1][1]}}
        return page

    def update_item(self, TableName, Key, UpdateExpression, ExpressionAttributeNames, ExpressionAttributeValues, ReturnValues=None):
        self.updates.append(UpdateExpression)
        key = (Key["service"]["S"], Key["rule_id"]["S"])
        item = self.items.setdefault(key, dict(Key))
        sets, _, removes = UpdateExpression.removeprefix("SET ").partition(" REMOVE ")
        for clause in re.split(r", (?=#)", sets):
            target, value = clause.split(" = ", 1)
            if value.startswith("if_not_exists("):
                placeholder = value[len("if_not_exists("):-1].split(", ")[1]
                if ExpressionAttributeNames[target] not in item:
                    item[ExpressionAttributeNames[target]] = ExpressionAttributeValues[placeholder]
            elif "." in target:
                parent, child = target.split(".")
                item[ExpressionAttributeNames[parent]]["M"][ExpressionAttributeNames[child]] = ExpressionAttributeValues[value]
            else:
                item[ExpressionAttributeNames[target]] = ExpressionAttributeValues[value]
        for name in filter(None, removes.split(", ")):
            item.pop(ExpressionAttributeNames[name], None)
        return {"Attributes": item}

    def plain(self, service, rule_id):
        return {k: rules_mod._plain(DES.deserialize(v)) for k, v in self.items[(service, rule_id)].items()}


SEED = [{"id": "ct-multiple-trails", "service": "cloudtrail", "action": "Avoid multiple trails.", "quality": "vague",
         "criteria": "Avoid multiple trails.", "pdf_thresholds": {}, "data_sources": [], "notes": "first trail free"},
        {"id": "dynamodb-on-demand-review", "service": "dynamodb", "action": "Review capacity mode", "quality": "precise",
         "criteria": "...", "pdf_thresholds": {"x": 1.5}, "data_sources": ["CloudWatch"], "notes": None}]


def test_fill_inserts_rules_with_defaults_and_keeps_edits_on_refill():
    db = FakeDynamo()
    counts = RulesTable(db, "t").fill(SEED, now="2026-11-25T00:00:00+00:00")
    assert counts == {"inserted": 2, "updated": 0, "parameters_added": 0}
    nat = db.plain("cloudtrail", "ct-multiple-trails")
    assert nat["enabled"] is True and nat["parameters"] == {"min_paid_events_cost_usd_30d": 0.5} and nat["check_status"] == "implemented"
    assert nat["source"] == "AWS_cost_Optimization.pdf" and "check_test" in nat
    other = db.plain("dynamodb", "dynamodb-on-demand-review")
    assert other["check_status"] == "not_implemented" and other["pdf_thresholds"] == {"x": 1.5} and "notes" not in other
    # A person edits the threshold, the flag and the wording; a refill keeps all three.
    item = db.items[("cloudtrail", "ct-multiple-trails")]
    item["parameters"], item["enabled"], item["action"] = SER.serialize({"min_paid_events_cost_usd_30d": Decimal(5)}), {"BOOL": False}, {"S": "Edited"}
    counts = RulesTable(db, "t").fill(SEED, now="2026-11-26T00:00:00+00:00")
    assert counts["updated"] == 2 and counts["inserted"] == 0
    nat = db.plain("cloudtrail", "ct-multiple-trails")
    assert nat["parameters"] == {"min_paid_events_cost_usd_30d": 5} and nat["enabled"] is False and nat["action"] == "Edited"
    assert nat["updated_at"] == "2026-11-26T00:00:00+00:00"


def test_fill_respects_a_rule_moved_to_another_service_and_adds_new_parameter_keys():
    db = FakeDynamo([{"service": "networking", "rule_id": "ct-multiple-trails", "parameters": {}}])
    counts = RulesTable(db, "t").fill(SEED[:1])
    assert ("cloudtrail", "ct-multiple-trails") not in db.items
    assert db.plain("networking", "ct-multiple-trails")["parameters"] == {"min_paid_events_cost_usd_30d": 0.5}
    assert counts == {"inserted": 0, "updated": 1, "parameters_added": 1}


def test_load_reads_all_pages_and_converts_numbers():
    db = FakeDynamo([{**r, "rule_id": r["id"], "parameters": {"min_paid_events_cost_usd_30d": 2.5}} for r in SEED]
                    + [{"service": "s3", "rule_id": f"s3-extra-{i}", "action": "x"} for i in range(3)], page=2)
    rules = RulesTable(db, "t").load()
    assert rules.source["type"] == "dynamodb" and rules.source["items"] == 5
    assert rules.p("ct-multiple-trails", "min_paid_events_cost_usd_30d") == 2.5
    assert rules.by_id["dynamodb-on-demand-review"]["pdf_thresholds"] == {"x": 1.5}


def test_unreadable_or_empty_table_falls_back_to_bundled_rules_with_a_note():
    error = type("ClientError", (Exception,), {"response": {"Error": {"Code": "AccessDeniedException"}}})()
    denied = RulesTable(FakeDynamo(fail=error), "t").load()
    assert denied.source["type"] == "folder" and "AccessDeniedException" in denied.notes[0] and len(denied.rules) == len(rules_mod.bundled())
    empty = RulesTable(FakeDynamo(), "t").load()
    assert empty.source["type"] == "folder" and "is empty" in empty.notes[0]


def test_parameters_are_validated_and_rules_without_code_are_never_evaluated():
    rules = Rules([
        {"id": "ct-multiple-trails", "service": "cloudtrail", "parameters": {"min_paid_events_cost_usd_30d": "lots"}},
        {"id": "fsx-dev-uat-remove-multi-az", "service": "fsx", "parameters": {"non_prod_account_words": ["Sandbox", " QA "]}},
        {"id": "s3-noncurrent-versions", "service": "s3", "enabled": "false"},
        {"id": "made-up-rule", "service": "ec2", "quality": "precise", "data_sources": ["CloudWatch"], "check_status": "implemented"},
        {"id": "general-advice", "service": "ec2", "quality": "advice_only"},
        {"id": "ct-multiple-trails", "service": "cloudtrail"}], {"type": "dynamodb"})
    assert rules.p("ct-multiple-trails", "min_paid_events_cost_usd_30d") == 0.5
    assert any("min_paid_events_cost_usd_30d" in n and "not valid" in n for n in rules.notes)
    assert any("more than once" in n for n in rules.notes)
    assert rules.p("fsx-dev-uat-remove-multi-az", "non_prod_account_words") == ["sandbox", "qa"]
    assert not rules.on("s3-noncurrent-versions") and not rules.on("made-up-rule") and not rules.on("ec2-remove-idle-instances")
    listing = {c["id"]: c for c in rules.listing()}
    assert listing["s3-noncurrent-versions"]["reason"] == rules_mod.DISABLED
    assert not listing["made-up-rule"]["evaluated"] and listing["made-up-rule"]["reason"].startswith(rules_mod.NO_CHECK)
    assert "CloudWatch" in listing["made-up-rule"]["reason"]
    assert listing["general-advice"]["reason"] == rules_mod.ADVICE_ONLY
    assert listing["ct-multiple-trails"]["evaluated"] and listing["ct-multiple-trails"]["test"]


def test_digest_changes_when_a_threshold_or_flag_is_edited():
    base = [{"id": "ct-multiple-trails", "service": "cloudtrail"}]
    a = Rules(base, {}).digest
    assert Rules([{**base[0], "parameters": {"min_paid_events_cost_usd_30d": 5}}], {}).digest != a
    assert Rules([{**base[0], "enabled": False}], {}).digest != a
    assert Rules(base, {}).digest == a


WINDOW = {"start": date(2026, 10, 26), "end": date(2026, 11, 25), "through": date(2026, 11, 24)}


def report(rules, names=None):
    scope = SimpleNamespace(reference_date="2026-11-25", account_names=names or {}, account_id="111111111111", accounts=("111111111111",))
    return Report(SimpleNamespace(scope=scope), rules=rules)


def trail_families(cost):
    sub = {"cost": cost, "usage": 1000, "recent_usage": 0, "recent_cost": 0, "days": 30}
    return {"cloudtrail": {("111111111111", "111111111111"): {"account_id": "111111111111", "region": "eu-central-1", "resource": "111111111111",
                                                              "subs": {"paid": sub}}}}


def evaluate(rules, families, names=None):
    return report(rules, names).rules(WINDOW, families, {"cloudtrail": {"resources": 1, "accounts": 1}, "rds": {"resources": 1, "accounts": 1}},
                                      [], [], [], None, None)


def test_rule_thresholds_and_enabled_flag_come_from_the_table():
    rule = {"id": "ct-multiple-trails", "service": "cloudtrail"}
    recs, evaluated = evaluate(Rules([rule], {}), trail_families(3))
    assert len(recs) == 1 and evaluated["cloudtrail:count"] == {1}
    recs, _ = evaluate(Rules([{**rule, "parameters": {"min_paid_events_cost_usd_30d": 5}}], {}), trail_families(3))
    assert recs == []
    recs, evaluated = evaluate(Rules([{**rule, "enabled": False}], {}), trail_families(3))
    assert recs == [] and "cloudtrail:count" not in evaluated


def test_non_production_words_come_from_the_table():
    sub = {"cost": 100.0, "usage": 720, "recent_usage": 0, "recent_cost": 0, "days": 30}
    families = {"fsx": {("111111111111", "fs-1"): {"account_id": "111111111111", "region": "eu-central-1", "resource": "fs-1",
                                                   "subs": {"multiaz": sub}}}}
    names = {"111111111111": "Team Sandbox"}
    rule = {"id": "fsx-dev-uat-remove-multi-az", "service": "fsx"}
    assert len(evaluate(Rules([rule], {}), families, names)[0]) == 1
    assert evaluate(Rules([{**rule, "parameters": {"non_prod_account_words": ["dev"]}}], {}), families, names)[0] == []


def test_rules_come_from_the_rules_store_never_from_the_code(monkeypatch):
    """Owner's decision, 29 December 2026: the rules live in the rules table; the tests read the same documents from files."""
    rules = cloud_tools._optimization_rules("eu-central-1")
    assert rules.source["type"] == "folder" and not rules.notes and len(rules.rules) > 600
    import pathlib
    assert not list(pathlib.Path(rules_mod.__file__).parent.glob("*catalogue.json"))  # no rule list ships with the code

def test_unused_resource_checks_use_billing_and_the_table_threshold():
    rule = {"id": "kms-delete-unused-customer-keys", "service": "kms", "source": "AWS documentation", "source_url": "https://aws.amazon.com/kms/pricing/"}
    arn = "arn:aws:kms:eu-west-1:111111111111:key/abc"
    idle = ([{"chk": rule["id"], "account_id": "111111111111", "region": "eu-west-1", "resource": arn, "cost_usd": "1.0", "used_total": "0"}],
            {rule["id"]: 40})
    eip = {"eip": {("111111111111", "eip-1"): {"account_id": "111111111111", "region": "eu-west-1", "resource": "eip-1",
                  "subs": {"idle": {"cost": 3.6, "usage": 720, "recent_usage": 0, "recent_cost": 0, "days": 30}}}}}
    recs, evaluated = report(Rules([rule], {})).rules(WINDOW, eip, {}, [], [], [], None, None, idle)
    assert len(recs) == 1 and recs[0]["resource_id"] == "abc" and recs[0]["monthly_savings_usd"] == 1.0
    assert "(AWS documentation)" in recs[0]["recommendation_source"] and recs[0]["rule_source_url"] == rule["source_url"]
    assert "at most 0" in recs[0]["logic"] and evaluated["kms:count"] == {40}
    assert report(Rules([{**rule, "enabled": False}], {})).rules(WINDOW, {}, {}, [], [], [], None, None, idle)[0] == []


EC2_ROW = dict(account_id="111111111111", region="eu-west-1", instance="i-1", instance_type="m5.large", processor="Intel Xeon",
               hours="700", recent_hours="230", cost_usd="70", on_demand_usd="70", spot_hours="0", tags="0", last_day="2026-11-24")


def ec2_rules(rules, rows, co=(), names=None):
    rep = report(Rules(rules, {}), names or {"111111111111": "Team Dev"})
    rep.resource_costs = lambda window, ids, like_s3=False: {}
    return rep.rules(WINDOW, {}, {}, [], list(co), [], None, None, None, (rows, 720))[0]


def test_ec2_nightly_shutdown_spot_and_coverage_from_hourly_cur():
    ids = ["ec2-nightly-shutdown", "ec2-dev-spot", "ec2-enable-compute-optimizer", "ec2-terminate-stopped-instances"]
    recs = {r["rule_id"]: r for r in ec2_rules([{"id": i, "service": "ec2"} for i in ids], [EC2_ROW])}
    assert recs["ec2-nightly-shutdown"]["monthly_savings_usd"] == round(70 * (1 - 50 / 168), 2)
    assert recs["ec2-dev-spot"]["monthly_savings_usd"] is None
    assert recs["ec2-enable-compute-optimizer"]["kind"] == "coverage" and "ec2-terminate-stopped-instances" not in recs
    stopped = ec2_rules([{"id": "ec2-terminate-stopped-instances", "service": "ec2"}], [{**EC2_ROW, "recent_hours": "0"}])
    assert len(stopped) == 1 and stopped[0]["confidence"] == "low" and stopped[0]["monthly_savings_usd"] is None
    assert ec2_rules([{"id": "ec2-nightly-shutdown", "service": "ec2"}], [EC2_ROW], names={"111111111111": "Production"}) == []
    covered = [{"account_id": "111111111111", "arn": "arn:aws:ec2:eu-west-1:111111111111:instance/i-9", "cpu": "50"}]
    assert ec2_rules([{"id": "ec2-enable-compute-optimizer", "service": "ec2"}], [EC2_ROW], co=covered) == []


def test_ec2_idle_uses_aws_network_limit_and_tolerates_missing_memory():
    rule = [{"id": "ec2-remove-idle-instances", "service": "ec2"}]
    co = dict(account_id="111111111111", arn="arn:aws:ec2:eu-west-1:111111111111:instance/i-1", name="x", instance_type="m5.large",
              cpu="0.5", memory=None, net_in="10", net_out="10", state="running", lookback="14", refreshed="2026-11-20")
    rep = report(Rules(rule, {}))
    rep.resource_costs = lambda window, ids, like_s3=False: {"i-1": 70.0}
    recs = rep.rules(WINDOW, {}, {}, [], [co], [], None, None)[0]
    assert len(recs) == 1 and "idle score 100" in recs[0]["title"] and recs[0]["confidence"] == "medium"
    assert rep.rules(WINDOW, {}, {}, [], [{**co, "net_out": "1000"}], [], None, None)[0] == []


def test_graviton_policy_labels_and_optionally_uncounts_aws_recommendations():
    aws = {"id": "coh-1", "service": "ec2", "source_type": "aws_native", "resource_id": "i-1", "resource_key": "i-1", "kind": "resource",
           "recommended": "r6g.large", "monthly_savings_usd": 50, "counted": True, "overlaps": []}
    alt = {**aws, "id": "co-1", "recommended": "r6i.large", "monthly_savings_usd": 30, "counted": False}
    rep = report(Rules([{"id": "ec2-graviton-fit", "service": "ec2"}], {}))
    recs = [dict(aws), dict(alt)]
    rep.apply_ec2_policies(recs, None)
    assert recs[0]["policy"][0]["label"] == "Graviton target" and recs[0]["counted"]
    rep = report(Rules([{"id": "ec2-graviton-fit", "service": "ec2", "parameters": {"allow_graviton_targets": False}}], {}))
    recs = [dict(aws), dict(alt)]
    rep.apply_ec2_policies(recs, None)
    assert not recs[0]["counted"] and recs[0]["excluded_by_policy"] == "ec2-graviton-fit" and recs[1]["counted"]


def test_cur_check_specs_reject_unsafe_patterns():
    assert rules_mod._cur_check({"type": "waste_present", "usage_like": ["%EarlyDelete%'; DROP"]}) is None
    assert rules_mod._cur_check({"type": "nope", "usage_like": ["%X%"]}) is None
    ok = rules_mod._cur_check({"type": "billed_unused", "billed_like": ["%HostedZone"], "used_like": "%Queries"})
    assert ok["group_by"] == "resource" and ok["used"] == "%Queries"
    assert all(rules_mod._cur_check(rules_mod.DEFINITIONS[r]["cur_check"]) == c["cur_check"] for r, c in rules_mod.CHECKS.items() if c.get("cur_check"))


def test_generic_checks_cover_each_type():
    ids = {"waste_present": "mgn-90-day-free-period", "non_prod_present": "backup-remove-dev-account",
           "non_prod_always_on": "ecs-task-schedule", "multi_region": "accessanalyzer-single-unused-analyzer",
           "billed_unused": "route53-delete-unused-hosted-zones"}
    assert all(rules_mod.CHECKS[r]["cur_check"]["type"] == t for t, r in ids.items())
    row = lambda rule, **kw: {"rule": rule, "account_id": "111111111111", "gkey": kw.pop("gkey", "res-1"), "region": "eu-west-1",
                              "regions": "1", "billed_usd": "100", "used_total": "0", "on_demand_usd": "100", "hours": "720", **kw}
    rows = [row(ids["waste_present"]), row(ids["non_prod_present"], gkey="111111111111"), row(ids["non_prod_always_on"]),
            row(ids["multi_region"], gkey="111111111111", regions="3"), row(ids["billed_unused"]),
            row(ids["billed_unused"], gkey="res-2", used_total="5"), row(ids["multi_region"], gkey="222222222222", regions="1")]
    rep = report(Rules([{"id": r, "service": rules_mod.CHECKS[r]["service"]} for r in ids.values()], {}), {"111111111111": "Data Lake Development"})
    recs = []
    rep.generic_recs(rows, 720, WINDOW, lambda rule, service, **f: recs.append({"rule_id": rule, **f}), rep.catalogue.p)
    got = {r["rule_id"]: r for r in recs}
    assert set(got) == set(ids.values()) and len(recs) == 5
    assert got[ids["non_prod_always_on"]]["monthly_savings_usd"] == round(100 * (1 - 50 / 168), 2)
    assert got[ids["billed_unused"]]["monthly_savings_usd"] == 100 and got[ids["waste_present"]]["monthly_savings_usd"] is None
    prod = report(Rules([{"id": ids["non_prod_present"], "service": "backup"}], {}), {"111111111111": "Production"})
    recs.clear(); prod.generic_recs([rows[1]], 720, WINDOW, lambda rule, service, **f: recs.append(f), prod.catalogue.p)
    assert recs == []


def test_categories_send_governance_rules_out_of_optimize():
    assert rules_mod.category("ec2-untagged-instances") == "governance" and rules_mod.category("ec2-enable-compute-optimizer") == "governance"
    listing = Rules.bundled().listing()
    assert {c["category"] for c in listing} == {"cost", "governance", "guidance"}
    assert all(c.get("title") for c in listing)


def test_service_checks_for_fargate_and_superseded_aurora():
    assert "rds-aurora-io-optimized" not in rules_mod.CHECKS and "Superseded" in rules_mod.NOT_EVALUATED["rds-aurora-io-optimized"]
    ids = ["ecs-fargate-graviton"]
    rep = report(Rules([{"id": i, "service": rules_mod.CHECKS[i]["service"]} for i in ids] + [{"id": "rds-aurora-io-optimized", "service": "rds"}], {}))
    rep._price_ratio = lambda kind, region: 0.8
    facts = {"gp2": [{"account_id": "1", "region": "eu-west-1", "resource": "vol-1", "gb_months": "100", "cost_usd": "10"},
                     {"account_id": "1", "region": "eu-west-1", "resource": "vol-2", "gb_months": "2000", "cost_usd": "200"}],
             "snapshots": [{"account_id": "1", "region": "eu-west-1", "snapshots": "10", "old_snapshots": "4", "cost_usd": "50", "old_usd": "20", "history_from": "2026-05"}],
             "snapshot_cutoff": "2026-08",
             "aurora": [{"account_id": "1", "region": "eu-west-1", "total_usd": "100", "io_usd": "30"}, {"account_id": "2", "region": "eu-west-1", "total_usd": "100", "io_usd": "10"}],
             "fargate": [{"account_id": "1", "region": "eu-west-1", "x86_usd": "50"}]}
    recs = []
    rep.service_recs(facts, WINDOW, lambda rule, service, **f: recs.append({"rule_id": rule, **f}), rep.catalogue.p, {})
    got = {}
    for r in recs: got.setdefault(r["rule_id"], []).append(r)
    assert "rds-aurora-io-optimized" not in got and len(got["ecs-fargate-graviton"]) == 1
