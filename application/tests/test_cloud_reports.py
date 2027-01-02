from datetime import date, timedelta
from types import SimpleNamespace

from costlens.optimization_view import for_service
from costlens.query import cloud_optimization
from costlens.query.cloud_governance_report import CloudGovernance

ACCOUNT = "210987654321"


def coh(rid, action, kind, savings, arn=""):
    return {"recommendation_id": rid, "account_id": ACCOUNT, "account_name": "Prod", "region": "eu-central-1",
            "resource_arn": arn, "action_type": action, "current_resource_type": kind, "current_resource_summary": "m5.large",
            "recommended_resource_type": kind, "recommended_resource_summary": "m6g.large", "recommendation_source": "ComputeOptimizer",
            "implementation_effort": "Medium", "restart_needed": "true", "rollback_possible": "true",
            "estimated_monthly_savings_after_discount": savings, "estimated_savings_percentage_after_discount": "20",
            "currency_code": "USD", "last_refresh_timestamp": "2026-11-22", "snapshot_date": "2026-11-23"}


class Backend:
    def __init__(self, coh_rows, co_rows):
        self.scope = SimpleNamespace(tables={"cost-optimization-hub": "coh", "compute-optimizer-ec2": "co_ec2"},
                                     accounts=(ACCOUNT,), account_names={ACCOUNT: "Prod"}, max_rows=1000,
                                     reference_date="2026-11-24", workspace_id="w")
        self.coh_rows, self.co_rows = coh_rows, co_rows

    def _account_scope(self, account):
        return (account,) if account else self.scope.accounts

    def _coh(self, accounts, limit):
        return self.coh_rows, {}

    def _compute_optimizer(self, accounts, limit):
        return self.co_rows, {}


def test_source_list_counts_nothing_and_never_adds_overlapping_commitments():
    arn = f"arn:aws:ec2:eu-central-1:{ACCOUNT}:instance/i-1"
    backend = Backend(
        [coh("r1", "Rightsize", "Ec2Instance", "40.5", arn), coh("c1", "PurchaseSavingsPlans", "ComputeSavingsPlans", "900"),
         coh("c2", "PurchaseSavingsPlans", "ComputeSavingsPlans", "700")],
        [{"resource_type": "ec2", "account_id": ACCOUNT, "resource_arn": arn, "finding": "OVER_PROVISIONED", "current_configuration": "m5.large",
          "recommended_configuration": "t3.large", "estimated_monthly_savings": "35", "currency_code": "USD", "last_refresh": "2026-11-24 06:00:00"},
         {"resource_type": "ec2", "account_id": ACCOUNT, "resource_arn": arn.replace("i-1", "i-2"), "finding": "OPTIMIZED",
          "current_configuration": "m5.large", "recommended_configuration": "m5.large", "estimated_monthly_savings": "0",
          "currency_code": "USD", "last_refresh": "2026-11-24 06:00:00"}])
    report = cloud_optimization.summary(backend)
    phases = {f["id"]: f["phase"] for f in report["opportunities"]}
    assert phases == {"coh-r1": "needs_evidence", "coh-c1": "proposal", "coh-c2": "proposal", "co-ec2-i-1": "alternative"}
    assert report["totals"]["counted_count"] == 0 and report["totals"]["counted_display"] == "$0.00"
    assert report["totals"]["proposal_display"] == "$900.00"  # largest single option, not 900 + 700
    co = next(f for f in report["opportunities"] if f["id"] == "co-ec2-i-1")
    assert co["overlaps"] == ["coh-r1"] and "coh-r1" in phases
    assert report["opportunities"][0]["evidence_query"]["filters"]["resource"] == ["i-1"]
    assert {s["label"]: s["count"] for s in for_service(report)["available_services"]}["Savings Plans"] == 2


def test_empty_sources_are_reported_as_no_data():
    assert cloud_optimization.summary(Backend([], []))["state"] == "no_data"


class GovernanceBackend:
    def __init__(self):
        self.scope = SimpleNamespace(accounts=(ACCOUNT,), account_names={ACCOUNT: "Prod"}, reference_date="2026-11-24",
                                     tables={"cur": "data"}, workspace_id="w", max_rows=1000, account_id="123456789012")

    def _describe(self, source):
        return {"resource_tags": "map<string,string>"}, ["billing_period"]

    def coverage(self, start, end):
        return {"periods": [{"data_through": "2026-11-23"}]}


def governance(config, budgets=None):
    pipeline = CloudGovernance(GovernanceBackend(), config, budgets=budgets)
    row = {"account_id": ACCOUNT, "resources": "12", "total": "5000000000", "bad": "0", "resource_id": "i-1",
           "spend": "4000000000", "usage_type": "BoxUsage:m5.large", "regions": "us-east-1"}
    pipeline._violations_query = lambda window, condition, extra="": {ACCOUNT: [row]}
    pipeline._account_totals = lambda window: {ACCOUNT: (5_000_000_000, False)}
    pipeline.service_checks = lambda: []
    return pipeline.run()


POLICIES = [{"id": "tag-team", "name": "Required tag: team", "kind": "required_tag", "params": {"key": "user:team"}, "enabled": True},
            {"id": "allowed-regions", "name": "Allowed regions", "kind": "allowed_regions", "params": {"regions": ["eu-central-1"]}, "enabled": True},
            {"id": "budget-coverage", "name": "Budget", "kind": "budget_coverage", "params": {}, "enabled": True}]


def test_governance_without_drafts_and_unknown_budget_is_not_compliant():
    report = governance({"policies": POLICIES, "organization": False, "budget_coverage": True})
    assert report["state"] == "ok" and report["guardrails"] == []
    results = {p["id"]: p["result"] for p in report["policies"]}
    assert results == {"tag-team": "violations", "allowed-regions": "violations", "budget-coverage": "unknown"}
    tag = next(v for v in report["violations"] if v["policy_id"] == "tag-team")
    assert tag["resource_count"] == 12 and tag["spend_display"] == "$5.00"
    assert any("largest of 12" in limitation for limitation in tag["limitations"])
    region = next(v for v in report["violations"] if v["policy_id"] == "allowed-regions")
    assert region["evidence_query"]["filters"]["region"] == ["us-east-1"]
    assert report["volume_checks"] is None
    assert any("EBS billing evidence could not be read" in note for note in report["window"]["notes"])


def test_budget_coverage_uses_linked_account_filters():
    class Budgets:
        def __init__(self, budgets):
            self.budgets = budgets
        def describe_budgets(self, **kwargs):
            return {"Budgets": self.budgets}
    covered = governance({"policies": POLICIES[2:], "organization": False},
                         Budgets([{"CostFilters": {"LinkedAccount": [ACCOUNT]}}]))
    assert covered["policies"][0]["result"] == "compliant"
    missing = governance({"policies": POLICIES[2:], "organization": False}, Budgets([]))
    assert missing["policies"][0]["result"] == "violations"


def test_governance_without_policies_still_reports_other_checks_and_claims_nothing():
    from costlens.agent.cloud_governance import reply
    for config in (None, {"policies": [], "organization": False}):
        report = governance(config)
        assert report["state"] == "ok" and report["policies"] == [] and report["violations"] == []
        assert "no policy was checked" in report["policy_origin"]
        message = reply({"status": "ok", "summary": report}, "Show policy violations")["message"]
        assert "nothing was checked" in message and "No policy violations" not in message


def test_unreadable_service_checks_do_not_hide_the_report():
    pipeline = CloudGovernance(GovernanceBackend(), None)
    pipeline.service_checks = lambda: 1 / 0
    report = pipeline.run()
    assert report["state"] == "ok" and report["service_checks"] == []
    assert any("EC2 and S3 checks could not be read" in note for note in report["window"]["notes"])
