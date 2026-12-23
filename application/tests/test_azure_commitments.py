"""Azure Commitments: reading reservations, savings plans and Azure's recommendations, and the pages made from them. All data is made up."""
import urllib.parse
from datetime import date, datetime, timedelta, timezone

import pytest

from costlens import clouds
from costlens.ingest import azure_commitments as ingest
from costlens.ingest import azure_export as ax
from costlens.ingest.azure_advisor import ARM, AdvisorError
from costlens.query import azure_commitments as ac
from tests.test_azure import SUB, azure_backend
from tests.test_azure_whatif import bind

TODAY = date(2026, 12, 22)
NOW = datetime(2026, 12, 23, 9, 0, tzinfo=timezone.utc)
SP_ORDER, RI_ORDER = "11111111-1111-1111-1111-111111111111", "22222222-2222-2222-2222-222222222222"
SP_ID = f"/providers/Microsoft.BillingBenefits/savingsPlanOrders/{SP_ORDER}/savingsPlans/33333333-3333-3333-3333-333333333333"
RI_ID = f"/providers/Microsoft.Capacity/reservationOrders/{RI_ORDER}/reservations/44444444-4444-4444-4444-444444444444"


def aggregates(one, seven, thirty):
    return {"trend": "UP", "aggregates": [{"grain": 1, "grainUnit": "days", "value": one}, {"grain": 7, "grainUnit": "days", "value": seven},
                                          {"grain": 30, "grainUnit": "days", "value": thirty}]}


def detail(hourly, savings, wastage, coverage, utilization):
    return {"commitmentAmount": hourly, "savingsAmount": savings, "wastageCost": wastage, "coveragePercentage": coverage, "averageUtilizationPercentage": utilization,
            "benefitCost": hourly * 720, "overageCost": 100, "totalCost": 1000, "savingsPercentage": savings / 10}


class FakeArm:
    """Answers each Resource Manager listing the reader makes; refuses what the test says it may not see."""
    def __init__(self, refuse=()):
        self.urls, self.refuse = [], refuse

    def pages(self, url, what):
        self.urls.append(url)
        if any(r in url for r in self.refuse):
            raise AdvisorError(f"{what} could not be read: HTTP 403 (the CostLens reader identity needs the Reader role on the subscription)")
        query = dict(urllib.parse.parse_qsl(urllib.parse.urlsplit(url).query))
        if "BillingBenefits/savingsPlans?" in url:
            yield {"id": SP_ID, "name": "x", "sku": {"name": "Compute_Savings_Plan"}, "properties": {
                "displayName": "compute-1y", "displayProvisioningState": "Succeeded", "term": "P1Y", "billingPlan": "P1M", "userFriendlyAppliedScopeType": "Shared",
                "commitment": {"grain": "Hourly", "currencyCode": "INR", "amount": 50}, "benefitStartTime": "2026-03-01T00:00:00Z",
                "expiryDateTime": "2027-02-28T00:00:00Z", "renew": False, "utilization": aggregates(90, 85, 80)}}
        elif "Capacity/reservations?" in url:
            yield {"id": RI_ID, "location": "centralindia", "sku": {"name": "Standard_D2s_v5"}, "properties": {
                "displayName": "vm-d2s", "reservedResourceType": "VirtualMachines", "quantity": 2, "term": "P3Y", "billingPlan": "Upfront",
                "displayProvisioningState": "Succeeded", "appliedScopeType": "Single", "appliedScopeProperties": {"displayName": "Sponsorship"},
                "expiryDateTime": "2027-01-15T00:00:00Z", "renew": True, "utilization": aggregates(100, 70, 60)}}
        elif "benefitUtilizationSummaries" in url:
            benefit = SP_ID if SP_ORDER in url else RI_ID
            for n in range(3):
                yield {"properties": {"benefitId": benefit, "benefitOrderId": "x", "usageDate": (TODAY - timedelta(days=n)).isoformat() + "T00:00:00Z",
                                      "avgUtilizationPercentage": 80 - n * 10, "minUtilizationPercentage": 10, "maxUtilizationPercentage": 100}}
        elif "benefitRecommendations" in url:
            assert query["$expand"] == "properties/allRecommendationDetails" and "lookBackPeriod eq" in query["$filter"]
            if "P1Y" in query["$filter"] and "Last30Days" in query["$filter"]:
                every = [detail(10, 2000, 0, 40, 100), detail(20, 3500, 50, 70, 98), detail(40, 1000, 2000, 95, 60)]
                yield {"properties": {"scope": "Single", "term": "P1Y", "lookBackPeriod": "Last30Days", "armSkuName": "Compute_Savings_Plan", "currencyCode": "INR",
                                      "costWithoutBenefit": 20000, "totalHours": 730, "firstConsumptionDate": "2026-11-22T00:00:00Z", "lastConsumptionDate": "2026-12-21T23:00:00Z",
                                      "recommendationDetails": detail(20, 3500, 50, 70, 98), "allRecommendationDetails": {"value": every}}}
        elif "reservationRecommendations" in url:
            yield {"kind": "modern", "properties": {"lookBackPeriod": 30, "term": "P1Y", "scope": "Single", "resourceType": "virtualmachines", "skuName": "Standard_B2s",
                                                    "location": "centralindia", "recommendedQuantity": 3, "costWithNoReservedInstances": {"currency": "INR", "value": 9000},
                                                    "totalCostWithReservedInstances": {"currency": "INR", "value": 6000}, "netSavings": {"currency": "INR", "value": 3000},
                                                    "firstUsageDate": "2026-10-01T00:00:00Z"}}


SUBS = [{"id": SUB, "name": "Sponsorship"}]


def test_the_reader_keeps_what_the_commitments_page_needs_with_only_get_requests():
    arm = FakeArm()
    doc = ingest.collect(arm, SUBS, NOW)
    assert doc["errors"] == [] and all(u.startswith(ARM + "/") for u in arm.urls)
    sp, ri = doc["savings_plans"][0], doc["reservations"][0]
    assert (sp["name"], sp["plan"], sp["hourly"], sp["order"], sp["utilization"]) == ("compute-1y", "Compute_Savings_Plan", {"amount": "50", "currency": "INR"}, SP_ORDER,
                                                                                       {"1d": "90", "7d": "85", "30d": "80"})
    assert (ri["sku"], ri["quantity"], ri["resource_type"], ri["scope_name"], ri["order"]) == ("Standard_D2s_v5", 2, "VirtualMachines", "Sponsorship", RI_ORDER)
    assert {(d["kind"], d["day"][:10], d["average"]) for d in doc["daily"]} >= {("savings_plan", "2026-12-22", "80"), ("reservation", "2026-12-20", "60")}
    assert len([u for u in arm.urls if "benefitRecommendations" in u]) == 6 and len([u for u in arm.urls if "reservationRecommendations" in u]) == 3
    rec = doc["savings_plan_recommendations"][0]
    assert (rec["term"], rec["lookback"], rec["recommended"]["hourly"], [d["hourly"] for d in rec["all"]]) == ("P1Y", "Last30Days", "20", ["10", "20", "40"])
    assert {(r["sku"], r["savings"], r["currency"], r["lookback"]) for r in doc["reservation_recommendations"]} == {("Standard_B2s", "3000", "INR", lb) for lb in ingest.LOOKBACKS}


def test_what_the_identity_may_not_see_is_said_and_the_rest_is_still_read():
    doc = ingest.collect(FakeArm(refuse=("Capacity/reservations?", "BillingBenefits/savingsPlans?")), SUBS, NOW)
    assert doc["savings_plans"] is None and doc["reservations"] is None and doc["savings_plan_recommendations"]
    held, why = ac._held(doc, "reservations")
    assert held is None and "Reservations Reader" in why


# ------------------------------------------------------------------ the pages
@pytest.fixture
def lake():
    """A month of made-up Azure usage: virtual machines partly under a savings plan and a reservation, and App Service pay-as-you-go."""
    duckdb, sqlglot = pytest.importorskip("duckdb"), pytest.importorskip("sqlglot")
    lines = [("Virtual Machines", "SavingsPlan", "0", "30"), ("Virtual Machines", "Reservation", "0", "20"), ("Virtual Machines", "OnDemand", "50", "50"),
             ("Azure App Service", "OnDemand", "10", "10"), ("Storage", "OnDemand", "5", "5")]
    raw, d = [], TODAY - timedelta(days=29)
    while d <= TODAY:
        for service, model, cost, payg in lines:
            raw.append({"Date": d.isoformat(), "CostInBillingCurrency": cost, "paygCostInBillingCurrency": payg, "PricingModel": model, "BillingCurrencyCode": "INR",
                        "SubscriptionId": SUB, "SubscriptionName": "Sponsorship", "ResourceGroup": "app", "MeterCategory": service, "ChargeType": "Usage",
                        "ResourceId": f"/subscriptions/{SUB}/resourceGroups/app/providers/x/y/{service[:3]}"})
        d += timedelta(days=1)
    made = ax.normalise(raw, list(raw[0]), "test")
    db = duckdb.connect()
    db.execute("CREATE SCHEMA costlens_pilot")
    db.execute("CREATE TABLE costlens_pilot.azure_cost (" + ", ".join(f"{c} VARCHAR" for c in ax.COLUMNS) + ")")
    db.executemany("INSERT INTO costlens_pilot.azure_cost VALUES (" + ", ".join("?" for _ in ax.COLUMNS) + ")", [[r[c] for c in ax.COLUMNS] for r in made])
    backend = azure_backend()
    backend._describe = lambda source: ({c: "string" for c in ax.COLUMNS}, [])

    def execute(source, sql, params):
        found = db.execute(sqlglot.transpile(bind(sql, params), read="athena", write="duckdb")[0])
        names = [x[0] for x in found.description]
        return [{n: None if v is None else str(v) for n, v in zip(names, row)} for row in found.fetchall()], {}
    backend._execute = execute
    token = clouds.CLOUD.set("azure")
    yield backend
    clouds.CLOUD.reset(token)


def page(lake, name, **params):
    return ac.page(lake, {"commitments": ingest.collect(FakeArm(), SUBS, NOW)}, name, ac.validate(name, params), TODAY)


def test_coverage_comes_from_the_cost_export_at_pay_as_you_go_prices(lake):
    sp = page(lake, "sp_cov", period="30d", granularity="MONTHLY")
    # savings plans can pay for VMs and App Service: 30 covered of 30 + 50 + 10 a day; storage is not eligible
    assert sp["state"] == "ok" and sp["total"] == {"key": "total", "covered": 900.0, "on_demand": 1800.0, "coverage_pct": 33.3}
    assert [s["key"] for s in sp["services"]] == ["Virtual Machines", "Azure App Service"]
    ri = page(lake, "ri_cov", period="7d", granularity="DAILY")
    assert len(ri["periods"]) == 7 and ri["periods"][0]["covered"] == 20.0 and "Storage" in [s["key"] for s in ri["services"]]


def test_the_overviews_inventory_utilization_and_recommendations(lake):
    o = page(lake, "sp_overview")
    assert (o["active"], o["hourly"], o["utilization_30d"]) == (1, [{"currency": "INR", "hourly": 50.0}], 80.0)
    assert o["recommendation"]["recommended"]["hourly"] == 20.0 and o["recommendation"]["recommended"]["savings_month"] == 3500.0  # 730 hours looked at
    assert o["coverage"]["total"]["coverage_pct"] == 33.3
    inv = page(lake, "ri_inventory")["items"][0]
    assert (inv["name"], inv["days_left"], inv["utilization_30d"], inv["active"]) == ("vm-d2s", 24, 60.0, True)
    assert page(lake, "ri_overview")["expiring"][0]["name"] == "vm-d2s"
    u = page(lake, "sp_util", period="7d")
    assert [x["utilization_pct"] for x in u["days"]] == [60.0, 70.0, 80.0] and u["each"] == [{"name": "compute-1y", "utilization_pct": 70.0, "days": 3}]
    assert u["unused"] == pytest.approx(50 * 24 * (0.4 + 0.3 + 0.2))  # the hourly commitment not used each day
    recs = page(lake, "ri_recs", term="P1Y", lookback="Last60Days")
    assert recs["resource_types"] == ["virtualmachines"] and recs["recommendations"][0]["savings_month"] == 1500.0  # 3,000 over 60 days


def test_the_purchase_analyzer_reads_azures_curve_and_says_when_it_estimates(lake):
    a = page(lake, "sp_analyzer")
    assert a["state"] == "ok" and a["chosen"]["hourly"] == 20.0 and a["chosen"]["how"] == "simulated by Azure" and len(a["curve"]) == 3
    between = page(lake, "sp_analyzer", hourly="30")
    assert between["chosen"]["savings_month"] == 2250.0 and between["chosen"]["coverage_pct"] == 82.5 and "between" in between["chosen"]["how"]
    beyond = page(lake, "sp_analyzer", hourly="100")
    assert beyond["chosen"]["how"] == "outside the amounts Azure simulated" and beyond["chosen"]["savings_month"] == 1000.0
    assert page(lake, "sp_analyzer", term="P3Y")["state"] == "none"


@pytest.mark.parametrize("name, params", [("sp_util", {"period": "1y"}), ("sp_analyzer", {"hourly": "-1"}), ("sp_analyzer", {"hourly": "abc"}),
                                          ("sp_recs", {"payment": "NO_UPFRONT"}), ("ri_buy", {})])
def test_only_known_pages_and_values_are_accepted(name, params):
    with pytest.raises(ValueError):
        ac.validate(name, params)


def test_without_a_pricing_model_coverage_says_why(lake):
    lake._describe = lambda source: ({c: "string" for c in ax.COLUMNS if c != "pricing_model"}, [])
    assert page(lake, "sp_cov")["state"] == "unpriced"


def test_the_commitments_tool_answers_for_azure(monkeypatch, lake):
    from costlens.agent import cloud_tools
    from costlens.query import azure_topology
    monkeypatch.setattr(azure_topology, "load", lambda s3=None: ({"commitments": ingest.collect(FakeArm(), SUBS, NOW)}, None))
    out = cloud_tools.dispatch(lake, "dashboard_commitments", {"page": "sp_recs", "params": {"term": "P1Y"}})
    assert out["status"] == "ok" and out["summary"]["recommendations"][0]["recommended"]["hourly"] == 20.0


def test_azures_reason_is_kept_and_said_once_in_plain_words():
    import io
    import json
    import urllib.error
    from costlens.ingest.azure_advisor import Arm

    def http(url, data, headers):
        if "login" in url:
            return json.dumps({"access_token": "t"}).encode()
        raise urllib.error.HTTPError(url, 422, "no", {}, io.BytesIO(json.dumps({"error": {"code": "UnprocessableEntity", "message": "Not supported for offer MS-AZR-0036P.\nSee docs."}}).encode()))
    arm = Arm({"tenant_id": "11111111-2222-3333-4444-555555555555", "client_id": "a", "client_secret": "s"}, http)
    with pytest.raises(AdvisorError, match=r"HTTP 422 \(UnprocessableEntity: Not supported for offer MS-AZR-0036P. See docs.\)"):
        list(arm.pages(f"{ARM}/subscriptions/x/providers/Microsoft.CostManagement/benefitRecommendations?api-version=2023-11-01", "Azure savings plan recommendations (P1Y, Last7Days) of subscription x"))
    said = [f"Azure savings plan recommendations ({t}, {lb}) of subscription x could not be read: HTTP 422 (UnprocessableEntity: Not supported for offer MS-AZR-0036P.)"
            for t in ingest.TERMS for lb in ingest.LOOKBACKS]
    assert ac.plain_errors(said + ["Azure reservations could not be read: HTTP 403 (role)"]) == [
        "Azure gives no savings plan recommendations for this subscription. Azure says: UnprocessableEntity: Not supported for offer MS-AZR-0036P."]


def test_the_reservation_api_is_asked_for_each_period_as_azure_names_it():
    arm = FakeArm()
    ingest.collect(arm, SUBS, NOW)
    asked = [urllib.parse.parse_qs(urllib.parse.urlsplit(u).query)["$filter"][0] for u in arm.urls if "reservationRecommendations" in u]
    assert [a.rsplit("eq ", 1)[1] for a in asked] == ["'Last7Days'", "'Last30Days'", "'Last60Days'"]  # Azure refuses 'Last07Days'

