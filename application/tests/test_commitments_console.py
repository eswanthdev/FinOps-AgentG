"""Commitments console: validated pages over cached, capped Cost Explorer calls (no AWS access in tests)."""
from datetime import date

import pytest

from costlens.agent import cloud_tools
from costlens.query import commitments as ce
from costlens.query import commitments_console as console

TODAY = date(2026, 11, 27)
ARN = "arn:aws:savingsplans::111111111111:savingsplan/plan-1"


class FakeCE:
    def __init__(self, pages=1):
        self.calls = []
        self.pages = pages

    def _log(self, name, kw):
        self.calls.append((name, kw))

    def get_savings_plans_utilization(self, **kw):
        self._log("sp-util", kw)
        row = {"Utilization": {"TotalCommitment": "624.0", "UsedCommitment": "600.0", "UnusedCommitment": "24.0", "UtilizationPercentage": "96.15"},
               "Savings": {"NetSavings": "128.53", "OnDemandCostEquivalent": "752.53"}, "AmortizedCommitment": {"AmortizedRecurringCommitment": "624.0"}}
        starts = ["2026-10-01", "2026-11-01"] if kw["Granularity"] == "MONTHLY" else ["2026-11-25", "2026-11-26"]
        return {"SavingsPlansUtilizationsByTime": [{"TimePeriod": {"Start": s, "End": s}, **row} for s in starts], "Total": row}

    def get_savings_plans_utilization_details(self, **kw):
        self._log("sp-details", kw)
        page = 1 if "NextToken" in kw else 0
        detail = {"SavingsPlanArn": ARN + str(page), "Attributes": {
            "AccountId": "111111111111", "AccountName": "Payer", "EndDateTime": "2027-10-27T10:48:55.000Z", "HourlyCommitment": "26.0",
            "PaymentOption": "No Upfront", "PurchaseTerm": "1yr", "RecurringHourlyFee": "26.0", "Region": "Any",
            "SavingsPlansType": "ComputeSavingsPlans", "StartDateTime": "2026-10-27T10:48:56.000Z", "Status": "Active", "UpfrontFee": "0.0"},
            "Utilization": {"UtilizationPercentage": "100", "TotalCommitment": "18096.0"}, "Savings": {"NetSavings": "3690.53"}}
        return {"SavingsPlansUtilizationDetails": [detail], **({"NextToken": "t1"} if page + 1 < self.pages else {})}

    def get_savings_plans_coverage(self, **kw):
        self._log("sp-cov", kw)
        if kw.get("GroupBy"):
            return {"SavingsPlansCoverages": [
                {"Attributes": {"SERVICE": "Amazon EC2"}, "TimePeriod": {"Start": "2026-10-28"}, "Coverage": {"SpendCoveredBySavingsPlans": "30", "OnDemandCost": "10"}},
                {"Attributes": {"SERVICE": "Amazon EC2"}, "TimePeriod": {"Start": "2026-11-01"}, "Coverage": {"SpendCoveredBySavingsPlans": "10", "OnDemandCost": "10"}},
                {"Attributes": {"SERVICE": "AWS Lambda"}, "TimePeriod": {"Start": "2026-11-01"}, "Coverage": {"SpendCoveredBySavingsPlans": "0", "OnDemandCost": "4"}}]}
        return {"SavingsPlansCoverages": [{"TimePeriod": {"Start": "2026-11-01", "End": "2026-11-27"},
                                           "Coverage": {"SpendCoveredBySavingsPlans": "40", "OnDemandCost": "60"}}]}

    def get_savings_plans_purchase_recommendation(self, **kw):
        self._log("sp-rec", kw)
        return {"Metadata": {"RecommendationId": "rec-1", "GenerationTimestamp": "2026-11-22T18:34:31Z"},
                "SavingsPlansPurchaseRecommendation": {
                    "SavingsPlansPurchaseRecommendationSummary": {"HourlyCommitmentToPurchase": "33.612", "EstimatedMonthlySavingsAmount": "1961.1386",
                                                                  "EstimatedSavingsPercentage": "7.15", "EstimatedROI": "7.99", "CurrentOnDemandSpend": "30135.79"},
                    "SavingsPlansPurchaseRecommendationDetails": [
                        {"AccountId": "111111111111", "SavingsPlansDetails": {"Region": "", "InstanceFamily": ""}, "UpfrontCost": "0",
                         "HourlyCommitmentToPurchase": "33.612", "EstimatedMonthlySavingsAmount": "1961.1386", "EstimatedAverageUtilization": "99.55"}]}}

    def get_reservation_utilization(self, **kw):
        self._log("ri-util", kw)
        total = {"UtilizationPercentage": "80", "PurchasedHours": "720", "TotalActualHours": "576", "UnusedHours": "144", "NetRISavings": "50"}
        if kw.get("GroupBy"):
            return {"UtilizationsByTime": [{"TimePeriod": kw["TimePeriod"], "Groups": [
                {"Key": "SUBSCRIPTION_ID", "Value": "sub-1", "Attributes": {"accountId": "111111111111", "instanceType": "db.r6g.large",
                 "region": "eu-central-1", "numberOfInstances": "2", "endDateTime": "2027-01-01T00:00:00.000Z", "subscriptionStatus": "Active"},
                 "Utilization": total}], "Total": total}]}
        return {"UtilizationsByTime": [{"TimePeriod": {"Start": "2026-11-01", "End": "2026-11-27"}, "Total": total}], "Total": total}

    def get_reservation_coverage(self, **kw):
        self._log("ri-cov", kw)
        cov = {"CoverageHours": {"OnDemandHours": "300", "ReservedHours": "100", "TotalRunningHours": "400", "CoverageHoursPercentage": "25"},
               "CoverageCost": {"OnDemandCost": "120.5"}}
        if kw.get("GroupBy"):
            return {"CoveragesByTime": [{"TimePeriod": {"Start": "2026-11-01"}, "Groups": [
                {"Attributes": {"instanceType": "m5.4xlarge"}, "Coverage": cov}, {"Attributes": {"instanceType": "t3.large"}, "Coverage": cov}]}]}
        return {"CoveragesByTime": [{"TimePeriod": {"Start": "2026-11-01", "End": "2026-11-27"}, "Total": cov}], "Total": cov}

    def get_reservation_purchase_recommendation(self, **kw):
        self._log("ri-rec", kw)
        return {"Recommendations": [{"RecommendationSummary": {"TotalEstimatedMonthlySavingsAmount": "2600.05", "TotalEstimatedMonthlySavingsPercentage": "10"},
                                     "RecommendationDetails": [{"AccountId": "111111111111", "UpfrontCost": "0", "RecurringStandardMonthlyCost": "480.27",
                                                                "EstimatedMonthlySavingsAmount": "45.333", "RecommendedNumberOfInstancesToPurchase": "1",
                                                                "InstanceDetails": {"EC2InstanceDetails": {"Family": "t3", "InstanceType": "t3.xlarge",
                                                                                                           "Region": "US East (N. Virginia)", "Platform": "Windows"}}}]}]}


class DeniedSavingsPlans:
    def describe_savings_plans(self, **kw):
        error = RuntimeError("denied")
        error.response = {"Error": {"Code": "AccessDeniedException"}}
        raise error


def make(fake=None, store=None, **kw):
    return console.Console(fake or FakeCE(), store or ce.MemoryStore(), today=TODAY, **kw)


@pytest.mark.parametrize("page, params", [("nope", {}), ("sp_util", {"period": "1y"}), ("sp_util", {"granularity": "HOURLY"}),
                                          ("sp_overview", {"period": "30d"}), ("sp_recs", {"term": "TEN_YEARS"}), ("ri_recs", {"service": "lambda"}),
                                          ("sp_cov", {"group_by": "TAG"}), ("sp_cov", {"group_by": "LINKED_ACCOUNT"}), ("sp_util", "30d"), ("sp_util", {"period": 30})])
def test_only_fixed_pages_and_selector_values_are_accepted(page, params):
    with pytest.raises(ValueError):
        console.validate(page, params)


def test_validation_fills_defaults():
    assert console.validate("sp_recs", {"term": "THREE_YEARS"}) == {"plan_type": "COMPUTE_SP", "term": "THREE_YEARS", "payment": "NO_UPFRONT",
                                                                    "lookback": "THIRTY_DAYS", "scope": "PAYER"}
    assert console.validate("ri_cov", None)["service"] == "ec2"


def test_periods_have_an_exclusive_end_and_month_boundaries():
    assert console.period_for("30d", TODAY) == {"Start": "2026-10-28", "End": "2026-11-27"}
    assert console.period_for("mtd", TODAY) == {"Start": "2026-11-01", "End": "2026-11-27"}
    assert console.period_for("mtd", date(2026, 12, 1)) == {"Start": "2026-11-01", "End": "2026-12-01"}
    assert console.period_for("last_month", TODAY) == {"Start": "2026-10-01", "End": "2026-11-01"}
    assert console.period_for("6m", TODAY) == {"Start": "2026-06-01", "End": "2026-11-27"}
    assert console.period_for("12m", date(2026, 1, 15)) == {"Start": "2025-02-01", "End": "2026-01-15"}


def test_savings_plans_overview_uses_cost_explorer_monthly_series_and_inventory():
    fake = FakeCE()
    result = make(fake).page("sp_overview")
    assert result["month_to_date"]["start"] == "2026-11-01" and result["month_to_date"]["net_savings_usd"] == 128.53
    assert result["last_month"]["start"] == "2026-10-01"
    assert result["active_plans"] == 1 and result["active_hourly_commitment_usd"] == 26.0
    assert result["read_only"] is True and "GetSavingsPlansUtilization" in result["apis"]
    assert [name for name, _ in fake.calls] == ["sp-util", "sp-cov", "sp-details"]
    assert result["cost_explorer"]["calls_this_month"] == 3


def test_inventory_reads_plan_attributes_and_notes_missing_describe_permission():
    result = make(savings_plans=DeniedSavingsPlans()).page("sp_inventory")
    plan = result["plans"][0]
    assert plan["type"] == "Compute" and plan["term"] == "1yr" and plan["payment_option"] == "No Upfront"
    assert plan["hourly_commitment_usd"] == 26.0 and plan["days_remaining"] == 334 and plan["status"] == "Active"
    assert any("DescribeSavingsPlans: AccessDeniedException" in n for n in result["notes"])


def test_pagination_is_bounded_and_each_page_is_a_counted_call():
    fake = FakeCE(pages=10)
    result = make(fake).page("sp_inventory")
    assert len(result["plans"]) == console.MAX_PAGES
    assert sum(1 for name, _ in fake.calls if name == "sp-details") == console.MAX_PAGES
    assert any("first 5 pages" in n for n in result["notes"])


def test_recommendations_pass_selectors_to_aws_and_keep_aws_figures():
    fake = FakeCE()
    result = make(fake).page("sp_recs", {"plan_type": "EC2_INSTANCE_SP", "term": "THREE_YEARS", "payment": "ALL_UPFRONT",
                                         "lookback": "SEVEN_DAYS", "scope": "LINKED"})
    kw = fake.calls[0][1]
    assert (kw["SavingsPlansType"], kw["TermInYears"], kw["PaymentOption"], kw["LookbackPeriodInDays"], kw["AccountScope"]) == \
        ("EC2_INSTANCE_SP", "THREE_YEARS", "ALL_UPFRONT", "SEVEN_DAYS", "LINKED")
    s = result["summary"]
    assert s["estimated_monthly_savings_usd"] == 1961.14 and s["hourly_commitment_usd"] == 33.612 and s["monthly_commitment_usd"] == 24536.76
    assert result["recommendations"][0]["estimated_utilization_pct"] == 99.55 and result["recommendation_id"] == "rec-1"


def test_coverage_groups_are_summed_over_months():
    result = make().page("sp_cov", {"group_by": "SERVICE"})
    ec2 = next(g for g in result["groups"] if g["group"] == "Amazon EC2")
    assert ec2["covered_spend_usd"] == 40.0 and ec2["on_demand_spend_usd"] == 20.0 and ec2["coverage_pct"] == 66.67
    assert result["total"]["coverage_pct"] == 40.0


def test_reservation_pages():
    fake = FakeCE()
    c = make(fake)
    inv = c.page("ri_inventory")
    assert inv["reservations"][0]["subscription_id"] == "sub-1" and inv["totals"]["instances"] == 2
    cov = c.page("ri_cov", {"service": "ec2", "group_by": "INSTANCE_TYPE"})
    assert cov["total"]["coverage_pct"] == 25.0 and {g["group"] for g in cov["groups"]} == {"m5.4xlarge", "t3.large"}
    recs = c.page("ri_recs", {"service": "ec2", "offering_class": "CONVERTIBLE"})
    rec_kw = next(kw for name, kw in fake.calls if name == "ri-rec")
    assert rec_kw["ServiceSpecification"] == {"EC2Specification": {"OfferingClass": "CONVERTIBLE"}}
    assert recs["summary"]["estimated_monthly_savings_usd"] == 2600.05 and recs["recommendations"][0]["instance_type"] == "t3.xlarge"
    util = c.page("ri_util", {"service": "rds"})
    assert util["total"]["utilization_pct"] == 80.0
    assert all(kw["Filter"]["Dimensions"]["Values"] == ["Amazon Relational Database Service"] for name, kw in fake.calls[-2:])


def test_responses_are_cached_and_the_call_cap_holds():
    store = ce.MemoryStore()
    fake = FakeCE()
    make(fake, store).page("sp_util")
    before = len(fake.calls)
    make(fake, store).page("sp_util")
    assert len(fake.calls) == before
    capped = FakeCE()
    result = make(capped, ce.MemoryStore(), monthly_usd=0.01).page("sp_util")
    assert len(capped.calls) == 1 and any("call cap reached" in n for n in result["notes"])


def test_file_store_persists_and_rejects_path_keys(tmp_path):
    store = ce.FileStore(tmp_path / "cache")
    store.put("usage-2026-11.json", {"calls": 3})
    assert ce.FileStore(tmp_path / "cache").get("usage-2026-11.json") == {"calls": 3}
    with pytest.raises(ValueError):
        store.put("../escape.json", {})
    shared = ce.MemoryStore()
    shared.put("old.json", {"v": 1})
    layered = ce.LayeredStore(store, shared)
    assert layered.get("old.json") == {"v": 1}
    layered.put("new.json", {"v": 2})
    assert store.get("new.json") == shared.get("new.json") == {"v": 2}


def test_local_runtime_uses_the_disk_cache(monkeypatch, tmp_path):
    monkeypatch.delenv("COSTLENS_CE_CACHE_DIR", raising=False)
    monkeypatch.delenv("COSTLENS_RUNTIME", raising=False)
    assert ce.local_cache_dir() == ""
    monkeypatch.setenv("COSTLENS_RUNTIME", "local")
    assert ce.local_cache_dir().endswith("ce-cache")
    monkeypatch.setenv("COSTLENS_CE_CACHE_DIR", str(tmp_path))
    assert ce.local_cache_dir() == str(tmp_path)


class FakeCur:
    """Scoped Athena backend stand-in: returns Savings Plans fee rows from CUR."""

    class scope:
        accounts = ("111111111111",)
        account_names = {"111111111111": "Payer"}

    def __init__(self):
        self.queries = []

    def _describe(self, source):
        return ({"savings_plan_start_time": "string", "savings_plan_end_time": "string", "savings_plan_purchase_term": "string",
                 "savings_plan_offering_type": "string", "savings_plan_payment_option": "string", "savings_plan_region": "string",
                 "savings_plan_total_commitment_to_date": "double"}, ["billing_period"])

    def _table(self, source):
        return '"cur20db"."data"'

    def _execute(self, source, sql, params):
        self.queries.append((sql, params))
        plan = {"account_id": "111111111111", "term": "1yr", "type": "ComputeSavingsPlans", "payment": "No Upfront", "region": "Any",
                "family": None, "upfront_fee": None}
        return [{**plan, "arn": ARN + "0", "start": "2026-10-27T10:48:56.000Z", "end_time": "2027-10-27T10:48:55.000Z",
                 "hourly_commitment": "26.0", "recurring_fee": "26.0"},
                {**plan, "arn": "arn:aws:savingsplans::111111111111:savingsplan/new-3yr", "term": "3yr", "start": "2026-11-26T10:15:57.000Z",
                 "end_time": "2029-11-25T10:15:56.000Z", "hourly_commitment": "21.5", "recurring_fee": "21.5"},
                {**plan, "arn": "arn:aws:savingsplans::111111111111:savingsplan/old", "start": "2025-10-21T10:11:49.000Z",
                 "end_time": "2026-10-21T10:11:48.000Z", "hourly_commitment": "54.0", "recurring_fee": "54.0"}], {}


def test_inventory_adds_plans_billed_in_cur_before_cost_explorer_reports_them():
    from datetime import datetime, timezone
    cur = FakeCur()
    store = ce.MemoryStore()
    now = datetime(2026, 11, 27, 13, 0, tzinfo=timezone.utc)
    result = make(store=store, cur=cur, now=now).page("sp_inventory")
    by_id = {p["id"]: p for p in result["plans"]}
    assert set(by_id) == {"plan-10", "new-3yr"}  # the CE plan once (deduplicated by ARN); the plan retired before the period is left out
    new = by_id["new-3yr"]
    assert new["source"] == "CUR" and new["status"] == "Active" and new["term"] == "3yr" and new["hourly_commitment_usd"] == 21.5
    assert new["account_name"] == "Payer" and new["utilization_pct"] is None and "Cost Explorer" in new["note"]
    assert new["upfront_fee_usd"] == 0.0
    assert result["totals"]["active"] == 2 and result["totals"]["hourly_commitment_usd"] == 47.5
    assert "CUR" in result["apis"]
    sql, params = cur.queries[0]
    assert "SavingsPlanRecurringFee" in sql and "billing_period BETWEEN ? AND ?" in sql and params[:2] == ["'2026-10'", "'2026-11'"]
    overview = make(store=store, cur=cur, now=now).page("sp_overview")
    assert overview["active_plans"] == 2 and overview["active_hourly_commitment_usd"] == 47.5
    assert len(cur.queries) == 1  # CUR lookup is cached
    assert make(store=store, cur=cur, now=now).page("sp_inventory", {"period": "90d"})["totals"]["plans"] == 3


def test_plan_status_from_dates():
    from datetime import datetime, timezone
    now = datetime(2026, 11, 27, tzinfo=timezone.utc)
    assert console._plan_status("2026-11-26T10:15:57.000Z", "2029-11-25T10:15:56.000Z", now) == "Active"
    assert console._plan_status("2025-10-21T10:11:49.000Z", "2026-10-21T10:11:48.000Z", now) == "Retired"
    assert console._plan_status("2026-12-01T00:00:00Z", "2027-12-01T00:00:00Z", now) == "Queued"


def test_tool_dispatch_validates_before_any_aws_client():
    with pytest.raises(ValueError):
        cloud_tools.dispatch(object(), "dashboard_commitments", {"page": "sp_buy"})
    with pytest.raises(ValueError):
        cloud_tools.dispatch(object(), "dashboard_commitments", {"page": "sp_util", "params": {"period": "'; drop"}})
    assert "dashboard_commitments" in cloud_tools.NAMES
    result = console.dashboard(object(), "sp_util", {}, console=make())
    assert result["status"] == "ok" and result["summary"]["page"] == "sp_util"


def test_runtime_routes_the_commitments_operation_to_the_fixed_tool(monkeypatch):
    from costlens.agent import cloud_runtime
    monkeypatch.setenv("COSTLENS_AGENT_ROLE", "combined")

    class Tools:
        def initialize(self):
            return {}

        def call(self, name, **arguments):
            self.seen = (name, arguments)
            return {"status": "ok", "summary": {"page": arguments["page"]}}

    tools = Tools()
    result = cloud_runtime._invoke({"operation": "commitments", "page": "ri_recs", "params": {"service": "rds"}}, tools=tools)
    assert tools.seen == ("dashboard_commitments", {"page": "ri_recs", "params": {"service": "rds"}})
    assert result["result"]["summary"]["page"] == "ri_recs"
    with pytest.raises(ValueError):
        cloud_runtime._invoke({"operation": "commitments", "page": "sp_util", "account": "1"}, tools=tools)


# ------------------------------------------------------------------ Purchase Analyzer
from costlens.query import purchase_analyzer as analyzer  # noqa: E402

PLAN = "0a1b2c3d-1111-2222-3333-444455556666"
RUN = "9f8e7d6c-aaaa-bbbb-cccc-ddddeeeeffff"


def test_the_choices_for_an_analysis_are_checked_before_aws_is_asked():
    made = analyzer.check({}, TODAY)
    assert (made["plan_type"], made["scope"], made["term"], made["payment"], made["mode"], made["start"], made["end"], made["exclude"]) == (
        "COMPUTE_SP", "PAYER", "ONE_YEAR", "NO_UPFRONT", "recommended", "2026-10-28", "2026-11-27", [])
    sent = analyzer.configuration(analyzer.check({"plan_type": "EC2_INSTANCE_SP", "region": "us-east-1", "instance_family": "m5", "scope": "LINKED", "account_id": "111111111111", "term": "THREE_YEARS",
                                                  "payment": "ALL_UPFRONT", "start": "2026-11-01", "end": "2026-11-20", "exclude": [PLAN], "mode": "custom", "hourly_commitment": "1.250"}, TODAY))
    assert sent == {"SavingsPlansPurchaseAnalysisConfiguration": {
        "AnalysisType": "CUSTOM_COMMITMENT", "AccountScope": "LINKED", "AccountId": "111111111111", "LookBackTimePeriod": {"Start": "2026-11-01T00:00:00Z", "End": "2026-11-20T00:00:00Z"},
        "SavingsPlansToAdd": [{"SavingsPlansType": "EC2_INSTANCE_SP", "TermInYears": "THREE_YEARS", "PaymentOption": "ALL_UPFRONT", "Region": "us-east-1", "InstanceFamily": "m5", "SavingsPlansCommitment": 1.25}],
        "SavingsPlansToExclude": [PLAN]}}
    target = analyzer.configuration(analyzer.check({"plan_type": "DATABASE_SP", "mode": "coverage", "target_coverage": 80}, TODAY), timed=False)["SavingsPlansPurchaseAnalysisConfiguration"]
    assert target["AnalysisType"] == "TARGET_AVERAGE_COVERAGE" and target["SavingsPlansTargetCoverage"] == 80 and target["LookBackTimePeriod"] == {"Start": "2026-10-28", "End": "2026-11-27"}
    for wrong in ({"plan_type": "EC2_INSTANCE_SP"}, {"plan_type": "EC2_INSTANCE_SP", "region": "us-east-1; DROP", "instance_family": "m5"}, {"region": "us-east-1"}, {"scope": "LINKED"}, {"account_id": "111111111111"},
                  {"start": "2026-09-01"}, {"start": "2026-11-20", "end": "2026-11-20"}, {"end": "2026-12-01"}, {"start": "yesterday"}, {"exclude": ["arn:aws:savingsplans::1:savingsplan/x"]},
                  {"mode": "coverage"}, {"mode": "coverage", "target_coverage": 5}, {"mode": "coverage", "target_coverage": True}, {"mode": "custom"}, {"mode": "custom", "hourly_commitment": "0"},
                  {"mode": "custom", "hourly_commitment": "1.2345"}, {"mode": "custom", "hourly_commitment": "6000"}, {"mode": "custom", "hourly_commitment": "NaN"}, {"term": "FIVE_YEARS"}, {"buy": True}, "x"):
        with pytest.raises(ValueError):
            analyzer.check(wrong, TODAY)


DONE = {"AnalysisId": RUN, "AnalysisStatus": "SUCCEEDED", "AnalysisStartedTime": "2026-11-27T10:00:00Z", "AnalysisCompletionTime": "2026-11-27T10:00:40Z",
        "CommitmentPurchaseAnalysisConfiguration": {"SavingsPlansPurchaseAnalysisConfiguration": {"AnalysisType": "MAX_SAVINGS", "AccountScope": "PAYER", "LookBackTimePeriod": {"Start": "2026-10-28T00:00:00Z", "End": "2026-11-27T00:00:00Z"},
                                                                                                 "SavingsPlansToAdd": [{"SavingsPlansType": "COMPUTE_SP", "TermInYears": "ONE_YEAR", "PaymentOption": "NO_UPFRONT"}], "SavingsPlansToExclude": [PLAN]}},
        "AnalysisDetails": {"SavingsPlansPurchaseAnalysisDetails": {
            "CurrencyCode": "USD", "HourlyCommitmentToPurchase": "0.0123", "ExistingHourlyCommitment": "0", "EstimatedMonthlySavingsAmount": "3.4567", "EstimatedSavingsPercentage": "27.5", "EstimatedROI": "38.01",
            "CurrentAverageCoverage": "0", "EstimatedAverageCoverage": "71.25", "EstimatedAverageUtilization": "96.4", "UpfrontCost": "0", "LookbackPeriodInHours": "720",
            "MetricsOverLookbackPeriod": [{"StartTime": "2026-10-28T01:00:00Z", "EstimatedOnDemandCost": "0.004", "CurrentCoverage": "0", "EstimatedCoverage": "75", "EstimatedNewCommitmentUtilization": "100"},
                                          {"StartTime": "2026-10-28T00:00:00Z", "EstimatedOnDemandCost": "0.0051", "CurrentCoverage": "0", "EstimatedCoverage": "70.5", "EstimatedNewCommitmentUtilization": "92.8"}]}}}


class FakeAnalyzer(FakeCE):
    def __init__(self, refuse_times=False, answers=None):
        super().__init__()
        self.refuse_times, self.answers = refuse_times, list(answers or [DONE])

    def start_commitment_purchase_analysis(self, **kw):
        self._log("start", kw)
        period = kw["CommitmentPurchaseAnalysisConfiguration"]["SavingsPlansPurchaseAnalysisConfiguration"]["LookBackTimePeriod"]
        if self.refuse_times and "T" in period["Start"]:
            error = type("ClientError", (Exception,), {})("bad period")
            error.response = {"Error": {"Code": "ValidationException", "Message": "LookBackTimePeriod must be yyyy-MM-dd"}}
            raise error
        return {"AnalysisId": RUN, "AnalysisStartedTime": "2026-11-27T10:00:00Z", "EstimatedCompletionTime": "2026-11-27T10:01:00Z"}

    def get_commitment_purchase_analysis(self, **kw):
        self._log("get", kw)
        return dict(self.answers.pop(0) if len(self.answers) > 1 else self.answers[0])


def test_an_analysis_is_asked_once_and_a_finished_one_is_kept():
    aws, store = FakeAnalyzer(answers=[{"AnalysisId": RUN, "AnalysisStatus": "PROCESSING", "EstimatedCompletionTime": "2026-11-27T10:01:00Z"}, DONE]), ce.MemoryStore()
    made = console.Console(aws, store, today=TODAY)
    started = made.analyze({"exclude": [PLAN]})
    assert (started["analysis_id"], started["estimated_completion"], started["params"]["exclude"], started["read_only"]) == (RUN, "2026-11-27T10:01:00Z", [PLAN], True)
    assert console.Console(aws, store, today=TODAY).analyze({"exclude": [PLAN]})["analysis_id"] == RUN and [c[0] for c in aws.calls] == ["start"]  # the same choices reuse the analysis
    assert made.analysis(RUN)["status"] == "PROCESSING"
    done = made.analysis(RUN)
    s = done["summary"]
    assert (done["status"], s["estimated_monthly_savings_usd"], s["hourly_commitment_usd"], s["estimated_coverage_pct"], s["estimated_utilization_pct"], s["lookback_hours"]) == ("SUCCEEDED", 3.46, 0.012, 71.25, 96.4, 720.0)
    assert [m["start"] for m in done["series"]] == ["2026-10-28T00:00:00Z", "2026-10-28T01:00:00Z"] and done["series"][0]["on_demand_usd"] == 0.0051  # in the order of the hours
    assert (done["chosen"]["plan_type"], done["chosen"]["mode"], done["chosen"]["start"], done["chosen"]["excluded"]) == ("COMPUTE_SP", "recommended", "2026-10-28", 1)
    assert made.analysis(RUN)["status"] == "SUCCEEDED" and [c[0] for c in aws.calls] == ["start", "get", "get"]  # read from AWS until it is done, then kept
    assert made.c.budget.calls == 3
    with pytest.raises(ValueError):
        made.analysis("not-an-id")


def test_the_look_back_period_is_sent_as_days_when_aws_asks_for_days_and_refusals_are_told():
    aws = FakeAnalyzer(refuse_times=True)
    assert console.Console(aws, ce.MemoryStore(), today=TODAY).analyze({})["analysis_id"] == RUN and len(aws.calls) == 2
    failed = analyzer.shape({"AnalysisId": RUN, "AnalysisStatus": "FAILED", "ErrorCode": "NO_USAGE_FOUND"})
    assert failed["status"] == "FAILED" and failed["error"].startswith("AWS found no usage") and "summary" not in failed
    with pytest.raises(PermissionError):
        console.Console(FakeAnalyzer(), ce.MemoryStore(), today=TODAY).analyze({"scope": "LINKED", "account_id": "999999999999"}, accounts=("111111111111",))
    capped = console.Console(FakeAnalyzer(), ce.MemoryStore(), monthly_usd=0, today=TODAY)
    with pytest.raises(ValueError, match="monthly limit"):
        capped.analyze({})


def test_the_analyzer_goes_through_the_fixed_tool_and_the_routes(monkeypatch):
    from costlens import server as app
    from tests.test_server import call, serve
    import threading
    aws, backend = FakeAnalyzer(), type("Backend", (), {"scope": type("Scope", (), {"accounts": ("111111111111",)})()})()
    made = console.Console(aws, ce.MemoryStore(), today=TODAY)
    started = console.dashboard(backend, "sp_analyze", {"mode": "custom", "hourly_commitment": "0.5"}, made)["summary"]
    assert started["analysis_id"] == RUN and console.dashboard(backend, "sp_analysis", {"id": RUN}, made)["summary"]["status"] == "SUCCEEDED"
    with pytest.raises(ValueError):
        console.dashboard(backend, "sp_analyze", "x", made)
    asked = []
    monkeypatch.setattr(app.cloud_app, "enabled", lambda: True)
    monkeypatch.setattr(app.cloud_app, "commitments", lambda page, params: asked.append((page, params)) or {"analysis_id": RUN, "params": params, "status": "PROCESSING"})
    import tempfile
    httpd = serve(tempfile.mkdtemp() + "/t.sqlite", "127.0.0.1", 0)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    try:
        port = httpd.server_address[1]
        assert call(port, "POST", "/api/commitments/analysis", {"mode": "recommended"})[0] == 200 and call(port, "GET", f"/api/commitments/analysis?id={RUN}")[0] == 200
        assert asked == [("sp_analyze", {"mode": "recommended"}), ("sp_analysis", {"id": RUN})]
    finally:
        httpd.shutdown()
        httpd.server_close()


from tests.test_kpi_tracker import needs_browser  # noqa: E402
from tests.test_ui import app_url, browser, page, playwright  # noqa: E402,F401 - fixtures


@needs_browser
def test_purchase_analyzer_on_the_page(page):  # noqa: F811
    import json
    import os
    hours = [{"start": f"2026-11-{d:02d}T{h:02d}:00:00Z", "on_demand_usd": 0.004 + (h % 6) / 1000, "current_coverage_pct": 0, "estimated_coverage_pct": 60 + h, "utilization_pct": 100 - (h % 5) * 3} for d in range(1, 15) for h in range(24)]
    result = {**analyzer.shape(DONE), "series": hours}
    sent, looks = [], []
    plans = [{"id": PLAN, "type": "Compute", "hourly_commitment_usd": 0.02, "end": "2027-01-20T00:00:00Z", "days_remaining": 30, "status": "Active"},
             {"id": RUN, "type": "Compute", "hourly_commitment_usd": 0.05, "end": "2027-10-20T00:00:00Z", "days_remaining": 300, "status": "Active"}]
    page.route("**/api/commitments?*", lambda route: route.fulfill(status=200, content_type="application/json", body=json.dumps({"page": "sp_inventory", "params": {"period": "30d"}, "plans": plans, "totals": {}, "apis": [], "notes": []})))

    def analysis(route):
        if route.request.method == "POST":
            sent.append(json.loads(route.request.post_data))
            return route.fulfill(status=200, content_type="application/json", body=json.dumps({"analysis_id": RUN, "estimated_completion": None}))
        looks.append(route.request.url)
        route.fulfill(status=200, content_type="application/json", body=json.dumps(result))
    page.route("**/api/commitments/analysis*", analysis)
    page.evaluate("window.CostLensUI.showView('commitments')")
    root = page.locator("#commitmentsPage")
    root.get_by_role("button", name="Purchase Analyzer").click()
    root.get_by_text("Choose a Savings Plan and run the analysis.").wait_for()
    assert root.locator(".cm-check").count() == 1 and "ends" in root.locator(".cm-check").inner_text()  # only the plan that ends within 90 days
    assert root.locator('select[aria-label="Savings Plans type"] option').all_inner_texts() == ["Compute Savings Plans", "EC2 Instance Savings Plans", "SageMaker AI Savings Plans", "Database Savings Plans"]
    root.locator(".cm-check input").check()
    root.get_by_text("Custom", exact=True).click()
    root.locator('input[aria-label="Hourly commitment ($)"]').fill("0.012")
    root.get_by_role("button", name="Run analysis").click()
    root.get_by_text("Estimated monthly savings").wait_for(timeout=15000)
    assert sent[0]["mode"] == "custom" and sent[0]["hourly_commitment"] == "0.012" and sent[0]["exclude"] == [PLAN] and "region" not in sent[0] and len(looks) == 1
    text = root.inner_text()
    assert "$3.46" in text and "+71.3 points" in text and "96.4%" in text and "Nothing was bought" in text and root.locator(".cm-lines path").count() == 2
    root.get_by_role("tab", name="Coverage").click()
    assert root.locator(".cm-lines path").count() == 2 and "Coverage with this plan" in root.inner_text()
    root.get_by_role("tab", name="Utilization").click()
    assert root.locator(".cm-lines path").count() == 1 and root.locator("#cmAnalysis table tbody tr").count() >= 5
    for name, width in (("phone", 390), ("wide", 1440)):
        page.set_viewport_size({"width": width, "height": 1000})
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth + 1"), name
        if os.environ.get("SHOTS"):
            for scheme in ("light", "dark"):
                page.emulate_media(color_scheme=scheme)
                page.wait_for_timeout(200)
                page.screenshot(path=f"{os.environ['SHOTS']}/analyzer-{name}-{scheme}.png", full_page=True)
            page.emulate_media(color_scheme="light")
    assert "undefined" not in root.inner_text() and "NaN" not in root.inner_text() and not page.errors


def test_chosen_dates_are_accepted_beside_the_presets_and_checked():
    from datetime import date
    from costlens.query import commitments_console as console
    today = date(2026, 12, 21)
    assert console.validate("sp_util", {"period": "2026-11-01..2026-11-30"})["period"] == "2026-11-01..2026-11-30"
    assert console.period_for("2026-11-01..2026-11-30", today) == {"Start": "2026-11-01", "End": "2026-12-01"}
    assert console.period_for("2026-12-10..2026-12-21", today) == {"Start": "2026-12-10", "End": "2026-12-21"}, "today itself has no figures yet"
    for bad in ("2026-11-30..2026-11-01", "2026-13-01..2026-13-02", "2024-01-01..2026-11-01", "x..y", "2026-11-01..", "2026-11-01..2026-11-30; DROP"):
        with pytest.raises(ValueError):
            console.validate("sp_util", {"period": bad})
    for late in ("2026-12-21..2026-12-25", "2027-01-01..2027-01-05", "2025-10-01..2026-10-20"):
        with pytest.raises(ValueError):
            console.period_for(late, today)
