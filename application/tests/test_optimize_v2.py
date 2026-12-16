"""Optimize v2: Cost Explorer commitments (cache and call cap), merge/dedupe, bounded views, tool dispatch."""
from datetime import date

import pytest

from costlens.agent import cloud_tools
from costlens.agent.coordinator import CONTRACTS, ScopedTools
from costlens.query import commitments as ce
from costlens.query import optimization_rules
from costlens.query import optimize_lake


class FakeCE:
    def __init__(self):
        self.calls = []

    def _log(self, name, kwargs):
        self.calls.append((name, kwargs))

    def get_savings_plans_utilization(self, **kw):
        self._log("sp-util", kw)
        return {"Total": {"Utilization": {"UtilizationPercentage": "99.5", "TotalCommitment": "100", "UsedCommitment": "99.5", "UnusedCommitment": "0.5"},
                          "Savings": {"NetSavings": "20"}}, "ResponseMetadata": {}}

    def get_savings_plans_coverage(self, **kw):
        self._log("sp-cov", kw)
        return {"SavingsPlansCoverages": [{"Coverage": {"SpendCoveredBySavingsPlans": "40", "OnDemandCost": "60"}}]}

    def get_savings_plans_purchase_recommendation(self, **kw):
        self._log("sp-rec", kw)
        saving = "100" if kw["SavingsPlansType"] == "COMPUTE_SP" else "30"
        return {"SavingsPlansPurchaseRecommendation": {"SavingsPlansPurchaseRecommendationSummary": {
            "HourlyCommitmentToPurchase": "1.5", "EstimatedMonthlySavingsAmount": saving}, "SavingsPlansPurchaseRecommendationDetails": []}}

    def get_reservation_utilization(self, **kw):
        self._log("ri-util", kw)
        return {"Total": {}}

    def get_reservation_coverage(self, **kw):
        self._log("ri-cov", kw)
        return {"Total": {"CoverageHours": {"CoverageHoursPercentage": "10"}, "CoverageCost": {"OnDemandCost": "500"}}}

    def get_reservation_purchase_recommendation(self, **kw):
        self._log("ri-rec", kw)
        return {"Recommendations": [{"RecommendationSummary": {"TotalEstimatedMonthlySavingsAmount": "25"},
                                     "RecommendationDetails": [{"AccountId": "111111111111", "EstimatedMonthlySavingsAmount": "25",
                                                                "InstanceDetails": {"RDSInstanceDetails": {"InstanceType": "db.r6g.large", "Region": "eu-central-1"}}}]}]}


def test_commitments_come_from_cost_explorer_and_only_query_services_in_use():
    fake = FakeCE()
    result = ce.Commitments(fake, ce.MemoryStore()).build({"rds"}, date(2026, 11, 25))
    sp = result["savings_plans"]
    assert sp["current"]["utilization_pct"] == 99.5 and sp["current"]["coverage_pct"] == 40.0
    assert len(sp["purchase_options"]) == 4 and sp["policy"]["rule_id"] == "ec2-savings-plan-split"
    services = result["reservations"]["services"]
    assert [s["service_key"] for s in services] == ["rds"]
    assert services[0]["estimated_monthly_savings_usd"] == 25.0 and services[0]["recommendations"][0]["instance_type"] == "db.r6g.large"
    assert result["cost_explorer"]["calls_this_month"] == len(fake.calls) == 9


def test_commitments_cache_avoids_repeat_calls():
    fake, store = FakeCE(), ce.MemoryStore()
    ce.Commitments(fake, store).build({"ec2"}, date(2026, 11, 25))
    first = len(fake.calls)
    again = ce.Commitments(fake, store).build({"ec2"}, date(2026, 11, 25))
    assert len(fake.calls) == first
    assert again["cost_explorer"]["calls_this_month"] == first


def test_commitments_call_cap_returns_stale_cache_and_never_exceeds_cap():
    fake, store = FakeCE(), ce.MemoryStore()
    ce.Commitments(fake, store, ttl_hours=24).build(set(), date(2026, 11, 25))
    used = len(fake.calls)
    capped = ce.Commitments(fake, store, monthly_usd=used * ce.CALL_PRICE_USD, ttl_hours=0).build(set(), date(2026, 11, 25))
    assert len(fake.calls) == used
    assert any("call cap reached" in n and "cached data" in n for n in capped["notes"])
    assert capped["savings_plans"]["current"]["utilization_pct"] == 99.5


def rec(id, service, key, savings, source="aws_native", kind="resource"):
    return {"id": id, "service": service, "resource_key": key, "monthly_savings_usd": savings, "kind": kind,
            "source_type": source, "overlaps": [], "counted": False}


def test_merge_counts_each_resource_once_and_marks_alternatives():
    hub = [rec("coh-1", "ec2", "i-1", 100)]
    co = [rec("co-1", "ec2", "i-1", 150), rec("co-2", "ec2", "i-2", 40)]
    rules = [rec("rule-1", "ec2", "i-1", 300, "costlens_rule"), rec("rule-2", "vpc", "nat-1", 30, "costlens_rule"),
             rec("rule-3", "rds", "rds-reservations", 999, "costlens_rule", "commitment")]
    merged = {r["id"]: r for r in optimize_lake.Report.merge(hub, co, rules)}
    assert merged["coh-1"]["counted"] and not merged["co-1"]["counted"] and not merged["rule-1"]["counted"]
    assert merged["co-1"]["alternative_to"] == "coh-1" and merged["rule-1"]["alternative_to"] == "coh-1"
    assert set(merged["coh-1"]["overlaps"]) == {"co-1", "rule-1"}
    assert merged["co-2"]["counted"] and merged["rule-2"]["counted"]
    assert not merged["rule-3"]["counted"]


def report():
    recs = [{**rec("coh-1", "ec2", "i-1", 100), "counted": True}, {**rec("rule-1", "cloudtrail", "acct-1", None, "costlens_rule"), "rule_id": "ct-multiple-trails"}]
    services = [{"key": "ec2", "label": "EC2"}, {"key": "cloudtrail", "label": "CloudTrail"}, {"key": "dynamodb", "label": "DynamoDB"}]
    rules = optimization_rules.Rules([{"id": "ct-multiple-trails", "service": "cloudtrail", "action": "Delete", "quality": "precise"},
                                      {"id": "ct-example-advice", "service": "cloudtrail", "action": "Example advice", "quality": "advice_only"}],
                                     {"type": "dynamodb", "table": "costlens-optimization-rules"})
    listing = rules.listing()
    catalogue = {"implemented": [c["id"] for c in listing if c["evaluated"]], "source": rules.source, "by_service": {"cloudtrail": listing}}
    return {"state": "ok", "version": 2, "generated": "2026-11-25", "window": {}, "tabs": [], "totals": {"commitments": None}, "sources": {},
            "notes": [], "method": {}, "services": services, "recommendations": recs, "catalogue": catalogue,
            "commitments": {"savings_plans": {"current": {}}, "reservations": {"current": None}}, "hub_commitment_options": {}}


def test_recommendations_can_become_actions_with_exact_money(fresh_conn):
    from costlens.workflow import actions, storage
    from costlens.store import transaction
    from tests.test_workflow import ADMIN
    data = report()
    data["recommendations"][0]["monthly_savings_usd"] = 0.01
    data["recommendations"].append({**rec("co-9", "ec2", "i-1", 5), "alternative_to": "coh-1"})
    data["recommendations"] = [{"account_id": "111111111111", "title": r["id"], "action": "Rightsize", "resource_id": r["resource_key"], **r}
                               for r in data["recommendations"]]
    found = optimize_lake.view(data, "actions")["opportunities"]
    assert [f["id"] for f in found] == ["coh-1", "rule-1"]  # an alternative for the same resource is not a second action
    assert found[0]["savings_nanos"] == 10_000_000 and found[0]["counted"]
    assert found[1]["savings_nanos"] is None and not found[1]["counted"]
    with transaction(fresh_conn):
        rows = [actions.create(fresh_conn, ADMIN, f) for f in found]
    assert [r["estimate_nanos"] for r in rows] == [10_000_000, None] and len(storage.objects(fresh_conn, "action", ADMIN)) == 2


def test_views_are_bounded_slices_with_honest_empty_state():
    overview = optimize_lake.view(report(), "overview")
    assert [r["id"] for r in overview["top_recommendations"]] == ["coh-1"] and "recommendations" not in overview
    vpc = optimize_lake.view(report(), "service:cloudtrail")
    assert [r["id"] for r in vpc["recommendations"]] == ["rule-1"] and vpc["message"] is None
    assert [r["id"] for r in vpc["rules_evaluated"]] == ["ct-multiple-trails"]
    assert vpc["rules_evaluated"][0]["parameters"] == {"min_paid_events_cost_usd_30d": 0.5}
    assert vpc["rules_not_evaluated"][0]["reason"].startswith("General guidance")
    assert vpc["rules_source"]["type"] == "dynamodb"
    assert optimize_lake.view(report(), "service:dynamodb")["message"] == "No optimization opportunities currently identified."
    with pytest.raises(ValueError):
        optimize_lake.view(report(), "service:unknown")


def test_every_check_is_in_the_seed_under_its_service_tab_and_the_split_is_not_stored():
    seed = {r["id"]: r for r in optimization_rules.bundled()}
    assert set(optimization_rules.CHECKS) <= set(seed)
    assert all(seed[rule_id]["service"] == check["service"] for rule_id, check in optimization_rules.CHECKS.items())
    assert all(seed[rule_id].get("source_url", "").startswith("https://") for rule_id in optimize_lake.IDLE_CHECKS)
    assert "ec2-savings-plan-split" not in seed and len([r for r in seed.values() if r.get("source", "AWS_cost_Optimization.pdf") == "AWS_cost_Optimization.pdf"]) == 370
    assert seed["gov-eip-removal-ssm"]["service"] == "ec2_other" and not any(r["service"] == "ebs" for r in seed.values())


def test_dispatch_validates_view_and_returns_slice(monkeypatch):
    monkeypatch.setattr(cloud_tools, "_optimization_report", lambda backend: report())
    with pytest.raises(ValueError, match="view must be"):
        cloud_tools.dispatch(object(), "dashboard_optimization", {"view": "service:EC2; drop"})
    assert cloud_tools.dispatch(object(), "dashboard_optimization", {})["summary"]["view"] == "overview"
    assert cloud_tools.dispatch(object(), "dashboard_optimization", {"view": "commitments"})["summary"]["view"] == "commitments"


def test_operate_agent_receives_compact_candidates_from_v2_overview():
    class Backend:
        def call(self, name, **arguments):
            return {"status": "ok", "summary": {"window": {"start": "2026-10-26"}, "top_recommendations": [
                {"id": "coh-1", "service": "ec2", "title": "Rightsize", "monthly_savings_usd": 10, "logic": "AWS estimate", "extra": "x" * 5000},
                {"id": "rule-1", "service": "vpc", "title": "Unused NAT", "monthly_savings_usd": 5}]}}
    result = ScopedTools(Backend(), CONTRACTS["operate"], "Prepare EC2 plan").call("dashboard_optimization")
    assert [c["id"] for c in result["candidates"]] == ["coh-1"] and "extra" not in result["candidates"][0]
    assert result["workflow_read_only"] is True
