"""The Purchase Analyzer for Azure and Google Cloud, worked out by CostLens from the bill: the calculation, each cloud's bill and
prices, and both screens. No call reaches a cloud. All data is made up; the hand-worked figures are in the comments."""
import json
from datetime import date, timedelta
from decimal import Decimal

import pytest

from costlens import clouds
from costlens.query import commitment_sim as sim

N = 10**9


def test_the_largest_discount_is_used_first_and_what_is_not_spent_is_lost():
    days = [{"day": "d1", "hours": 1, "lines": [(Decimal("0.2"), 100 * N), (Decimal("0.5"), 100 * N)], "covered_now": 0}]
    found = sim.run(days, Decimal(60 * N))  # 50 buys the 50% line whole; the last 10 buy 12.5 of the 20% line
    assert (found["covered"], found["used"], found["paid"]) == (Decimal(112.5 * N), Decimal(60 * N), Decimal(60 * N))
    over = sim.run(days, Decimal(200 * N))  # 50 + 80 buys everything; 70 is paid and not used
    assert (over["covered"], over["used"]) == (Decimal(200 * N), Decimal(130 * N)) and over["covered"] - over["paid"] == 0
    p = sim.point(over, Decimal(200 * N))
    assert p["utilization_pct"] == 65.0 and p["coverage_pct"] == 100.0 and p["savings_month"] == 0.0


def test_the_best_amount_and_the_amount_for_a_coverage_target():
    # three days of 10, 20 and 30 at a 40% discount, 24 hours each: full cover costs 6, 12 and 18 a day, 0.25, 0.5 and 0.75 an hour
    days = [{"day": f"d{i}", "hours": 24, "lines": [(Decimal("0.4"), x * N)], "covered_now": 0} for i, x in enumerate((10, 20, 30))]
    assert sim.breakpoints(days) == [Decimal(N) / 4, Decimal(N) / 2, Decimal(N) * 3 / 4]
    assert sim.best(days) == Decimal(N) / 2  # 0.5 an hour: saves 4 + 8 + 8 - 0 = ... the most of the three
    for c in sim.breakpoints(days):
        assert sim.run(days, c)["covered"] - sim.run(days, c)["paid"] <= sim.run(days, sim.best(days))["covered"] - sim.run(days, sim.best(days))["paid"]
    at = sim.for_coverage(days, Decimal(80))
    found = sim.run(days, at)
    assert abs((found["covered"] * 100 / found["eligible"]) - 80) < Decimal("0.01")
    assert sim.best([{"day": "d", "hours": 24, "lines": [(Decimal(0), N)], "covered_now": 0}]) is None  # no discount: nothing saves


def test_googles_commitment_prices_are_kept_beside_the_on_demand_ones():
    from costlens.ingest import gcp_prices
    sku = lambda text, usage, unit, nanos: {"description": text, "category": {"usageType": usage}, "serviceRegions": ["us-east4"],  # noqa: E731
                                            "pricingInfo": [{"pricingExpression": {"usageUnit": unit, "tieredRates": [{"unitPrice": {"units": "0", "nanos": nanos}}]}}]}
    found = gcp_prices.pick([sku("E2 Instance Core running in Virginia", "OnDemand", "h", 24000000), sku("Commitment v1: E2 Cpu in Virginia for 1 Year", "Commit1Yr", "h", 15120000),
                             sku("Commitment v1: E2 Ram in Virginia for 3 Years", "Commit3Yr", "GiBy.h", 1450000), sku("Commitment v1: Cpu in Virginia for 1 Year", "Commit1Yr", "h", 20000000),
                             sku("Commitment v1: Local SSD In Virginia for 1 Year", "Commit1Yr", "GiBy.mo", 5)], {"us-east4"})
    assert found["us-east4"]["core"] == {"E2": "0.024"}
    assert found["us-east4"]["commit"] == {"1": {"core": {"E2": "0.01512", "N1": "0.02"}, "ram": {}}, "3": {"core": {}, "ram": {"E2": "0.00145"}}}
    assert gcp_prices.VERSION == 3  # read again at the next run


# ------------------------------------------------------------------ Google Cloud: the billing export in DuckDB
GCP_COLUMNS = ("day", "billing_period", "billing_account_id", "project_id", "project_name", "location", "service", "sku", "resource_id", "resource_name", "cost_type", "cost", "credits",
               "credit_commitment", "credit_sustained", "credit_promotion", "credit_other", "currency", "quantity", "unit", "labels", "list_cost", "pricing_model")
PRICES = {"read_at": "2026-12-24T06:00:00Z", "regions": {"us-east4": {"core": {"E2": "0.024"}, "ram": {"E2": "0.0032"},
          "commit": {"1": {"core": {"E2": "0.01512"}, "ram": {"E2": "0.002016"}}, "3": {"core": {"E2": "0.0108"}, "ram": {"E2": "0.00144"}}}}}}


def gcp_lake(monkeypatch):
    duckdb, sqlglot = pytest.importorskip("duckdb"), pytest.importorskip("sqlglot")
    from costlens.ingest import gcp_prices
    from tests.test_azure_whatif import bind
    from tests.test_gcp_workspace import PROJECT, backend
    b = backend()
    database, table = b._parts("gcp")
    db = duckdb.connect()
    db.execute(f'CREATE SCHEMA "{database}"')
    db.execute(f'CREATE TABLE "{database}"."{table}" (' + ", ".join(f"{c} VARCHAR" for c in GCP_COLUMNS) + ")")
    lines = []
    for n in range(4):  # 1 to 4 December; the 4th is the newest day, still being added to, so it is left out
        day = (date(2026, 12, 1) + timedelta(days=n)).isoformat()
        for location, sku, quantity, cost, cud in (("us-east4", "E2 Instance Core running in Virginia", "48", "120", "0"),  # 2 vCPUs all day, 2.5 a vCPU-hour
                                                   ("us-east4", "E2 Instance Ram running in Virginia", "192", "64", "0"),  # 8 GiB all day
                                                   ("us-central1", "E2 Instance Core running in Americas", "6", "12", "0"),  # the free tier: paid nothing
                                                   ("us-central1", "E2 Instance Core running free tier discount", "6", "-12", "0"),
                                                   ("asia-south1", "N2 Instance Core running in Mumbai", "96", "300", "-150")):  # half paid for by a commitment held
            lines.append({**dict.fromkeys(GCP_COLUMNS, "0"), "day": day, "billing_period": day[:7], "project_id": PROJECT, "location": location, "service": "Compute Engine",
                          "sku": sku, "cost": cost, "credit_commitment": cud, "currency": "INR", "quantity": quantity, "labels": "{}", "pricing_model": "OnDemand"})
    db.executemany(f'INSERT INTO "{database}"."{table}" VALUES (' + ", ".join("?" for _ in GCP_COLUMNS) + ")", [[r[c] for c in GCP_COLUMNS] for r in lines])

    def execute(source, sql, params):
        assert source == "gcp"
        found = db.execute(sqlglot.transpile(bind(sql, params), read="athena", write="duckdb")[0])
        names = [d[0] for d in found.description]
        return [{k: None if v is None else str(v) for k, v in zip(names, row)} for row in found.fetchall()], {}
    b._execute = execute
    monkeypatch.setattr(gcp_prices, "load", lambda s3=None: PRICES)
    return b


@pytest.fixture
def gcp():
    token = clouds.CLOUD.set("gcp")
    with clouds.bill("INR"):
        yield
    clouds.CLOUD.reset(token)


def test_google_cloud_commitment_worked_out_from_the_bill(gcp, monkeypatch):
    from costlens.query import gcp_commitments as gc
    b = gcp_lake(monkeypatch)
    r = gc.page(b, None, None, "cud_analyzer", gc.validate("cud_analyzer", {"lookback": "7d"}), date(2026, 12, 27))
    assert r["state"] == "ok" and (r["first_day"], r["last_day"]) == ("2026-11-27", "2026-12-03") and r["prices_read"] == "2026-12-24T06:00:00Z"
    assert [(o["region"], o["series"], o["on_demand"], o["priced"]) for o in r["options"]] == [("us-east4", "E2", 552.0, True), ("asia-south1", "N2", 450.0, False)]  # the free tier is no option
    core, ram = r["parts"]["core"], r["parts"]["ram"]
    # E2 vCPU: 2.5 an hour, Google's 1-year price is 63% of on demand. 2 vCPUs all day: 2 × 2.5 × 0.63 = 3.15 an hour paid, 5 an hour covered
    assert (core["amount"], core["recommended"], core["discount_pct"], core["price"], core["on_demand_price"]) == (2.0, 2.0, 37.0, 1.575, 2.5)
    assert core["result"]["savings_month"] == 1350.5 and core["result"]["utilization_pct"] == 100.0  # (5 - 3.15) × 730
    assert ram["amount"] == 8.0 and ram["result"]["coverage_pct"] == 100.0 and r["type"] == "GENERAL_PURPOSE_E2" and r["buyable"]
    assert r["summary"]["savings_month"] == round(1350.5 + ram["result"]["savings_month"], 2) and r["days"][0]["coverage_now_pct"] == 0.0
    three = gc.page(b, None, None, "cud_analyzer", gc.validate("cud_analyzer", {"lookback": "7d", "term": "3", "vcpu": "3", "memory_gb": "8"}), date(2026, 12, 27))
    assert three["parts"]["core"]["amount"] == 3.0 and three["parts"]["core"]["result"]["utilization_pct"] == 66.7 and three["parts"]["core"]["discount_pct"] == 55.0  # one vCPU paid for, never used
    n2 = gc.page(b, None, None, "cud_analyzer", gc.validate("cud_analyzer", {"region": "asia-south1", "series": "N2"}), date(2026, 12, 27))
    assert n2["state"] == "none" and "no 1-year commitment price for N2 vCPU in asia-south1" in n2["reason"]  # never a guessed discount
    with pytest.raises(ValueError):
        gc.validate("cud_analyzer", {"vcpu": "2.5"})
    with pytest.raises(ValueError):
        gc.validate("cud_analyzer", {"memory_gb": "7.3"})


# ------------------------------------------------------------------ Azure: the cost export in DuckDB, Microsoft's rates faked
def azure_rates(asks):
    return [{"P1Y": Decimal("0.15"), "P3Y": Decimal("0.27")} if a.get("size") == "P0v3" else {} if a.get("size") == "B1" else None for a in asks]


def test_azure_savings_plan_worked_out_when_azure_has_no_simulation(monkeypatch):
    from costlens.query import azure_commitments as ac
    from costlens.query import azure_prices
    from tests.test_azure_kpi_tracker import RG, lake_of
    monkeypatch.setattr(azure_prices, "savings_plan_rates", lambda asks, get=None: azure_rates(asks))
    export = [("Azure App Service", "Premium v3 Plan - Linux", "P0v3 App", f"{RG}/Microsoft.Web/serverFarms/shop", "163.727", "OnDemand", "163.727"),
              ("Azure App Service", "Basic Plan - Linux", "B1", f"{RG}/Microsoft.Web/serverFarms/test", "35.94", "OnDemand", "35.94"),  # no savings plan price
              ("Virtual Machines", "Dsv5 Series", "D2s v5", f"{RG}/Microsoft.Compute/virtualMachines/vm1", "0", "SavingsPlan", "100"),  # covered by a plan held
              ("Virtual Machines", "Dsv5 Series", "D2s v5 Spot", f"{RG}/Microsoft.Compute/virtualMachines/vm2", "10", "Spot", "10")]  # Spot: never covered
    token = clouds.CLOUD.set("azure")
    try:
        b = lake_of(export)
        with clouds.bill("INR"):
            r = ac.page(b, None, "sp_analyzer", ac.validate("sp_analyzer", {}), date(2026, 12, 21))
            chosen = ac.page(b, None, "sp_analyzer", ac.validate("sp_analyzer", {"hourly": "5"}), date(2026, 12, 21))
    finally:
        clouds.CLOUD.reset(token)
    assert r["engine"] == "costlens" and r["engines"] == ["costlens"] and r["state"] == "ok" and (r["first_day"], r["last_day"]) == ("2026-11-20", "2026-12-19")
    # P0v3: 163.727 a day is 6.822 an hour; at 15% off, 5.799 an hour covers it. 5.798 covers all but 0.001 and saves the most
    assert r["chosen"]["hourly"] == 5.798 and r["chosen"]["savings_month"] == 746.92 and r["recommended"]["hourly"] == 5.798
    assert r["days"][0]["coverage_now_pct"] == 37.9  # 100 of 263.727 was already paid for by the plan held
    assert r["not_covered"] == [{"meter": "Azure App Service B1", "on_demand": 1078.2}] and r["not_priced"] == [] and r["currency"] == "INR"
    assert chosen["chosen"]["hourly"] == 5.0 and chosen["chosen"]["how"] == "chosen" and chosen["chosen"]["utilization_pct"] == 100.0
    assert any("Enterprise Agreement" in n for n in r["notes"]) and any("one total a day" in n for n in r["notes"])


# ------------------------------------------------------------------ both screens
from tests.test_cloud_switch_ui import GCP_STATUS, app_url, browser, chrome, open_workspace, page, playwright, serve_azure  # noqa: E402,F401 - fixtures


def test_the_google_cloud_purchase_analyzer_page(page, app_url, gcp, monkeypatch):  # noqa: F811
    import os
    from costlens.query import gcp_commitments as gc
    b = gcp_lake(monkeypatch)
    made = {}

    def answer(route):
        request = route.request
        path = request.url.split("://", 1)[1].split("/", 1)[1].split("?")[0]
        if request.headers.get("x-costlens-cloud") != "gcp":
            return route.continue_()
        body = {"api/status": GCP_STATUS, "api/dimensions": {"service": [], "account": [], "region": [], "usage_type": [], "line_item_type": [], "operation": [], "tags": {}},
                "api/dashboards": {"dashboards": [], "boards": []}, "api/conversations": {"conversations": []}}.get(path)
        if path == "api/commitments":
            from urllib.parse import parse_qs, urlsplit
            asked = {k: v[0] for k, v in parse_qs(urlsplit(request.url).query).items()}
            name = asked.pop("page")
            made[name] = asked
            with clouds.bill("INR"):
                body = gc.page(b, None, None, name, gc.validate(name, asked), date(2026, 12, 27)) if name == "cud_analyzer" else {"page": name, "currency": "INR", "source": "", "console": {}}
        if body is None:
            return route.fulfill(status=404, content_type="application/json", body=json.dumps({"error": "not here"}))
        route.fulfill(status=200, content_type="application/json", body=json.dumps(body))
    page.route("**/api/**", answer)
    page.goto(app_url)
    page.wait_for_load_state("networkidle")
    open_workspace(page, "GCP")
    page.wait_for_load_state("networkidle")
    page.evaluate("window.CostLens.showView('commitments')")
    cm = page.locator("#commitmentsPage")
    cm.get_by_role("button", name="Purchase Analyzer", exact=True).click()
    cm.get_by_text("Saving a month").first.wait_for()
    text = cm.inner_text()
    assert "E2 in us-east4, 1 year" in text and "2 vCPUs and 8 GB" in text and "37.0%" in text and "Buy this commitment" in text
    cm.get_by_label("vCPUs", exact=True).fill("3")
    cm.get_by_role("button", name="Analyze", exact=True).click()
    cm.get_by_text("3 vCPUs and 8 GB").wait_for()
    assert made["cud_analyzer"]["vcpu"] == "3" and "66.7%" in cm.inner_text()
    for width in (1440, 390):
        page.set_viewport_size({"width": width, "height": 900})
        assert page.evaluate("document.documentElement.scrollWidth <= document.documentElement.clientWidth")
        if os.environ.get("SHOTS"):
            page.screenshot(path=f"{os.environ['SHOTS']}/gcp-analyzer-{width}.png", full_page=True)


def test_the_azure_purchase_analyzer_page_works_it_out_when_azure_has_no_simulation(page, app_url, monkeypatch):  # noqa: F811
    import os
    from costlens.query import azure_commitments as ac
    from costlens.query import azure_prices
    from tests.test_azure_kpi_tracker import RG, lake_of
    monkeypatch.setattr(azure_prices, "savings_plan_rates", lambda asks, get=None: azure_rates(asks))
    export = [("Azure App Service", "Premium v3 Plan - Linux", "P0v3 App", f"{RG}/Microsoft.Web/serverFarms/shop", "163.727", "OnDemand", "163.727"),
              ("Azure App Service", "Basic Plan - Linux", "B1", f"{RG}/Microsoft.Web/serverFarms/test", "35.94", "OnDemand", "35.94")]
    b = lake_of(export)
    seen = []
    serve_azure(page, seen)

    def commitments(route):
        if route.request.headers.get("x-costlens-cloud") != "azure":
            return route.continue_()
        from urllib.parse import parse_qs, urlsplit
        asked = {k: v[0] for k, v in parse_qs(urlsplit(route.request.url).query).items()}
        name = asked.pop("page")
        token = clouds.CLOUD.set("azure")
        try:
            with clouds.bill("INR"):
                body = ac.page(b, None, name, ac.validate(name, asked), date(2026, 12, 21)) if name == "sp_analyzer" else {"page": name, "currency": "INR", "source": "", "portal": ac.PORTAL, "errors": []}
        finally:
            clouds.CLOUD.reset(token)
        route.fulfill(status=200, content_type="application/json", body=json.dumps(body))
    page.route("**/api/commitments?*", commitments)
    page.goto(app_url)
    page.wait_for_load_state("networkidle")
    open_workspace(page, "Azure")
    page.wait_for_load_state("networkidle")
    page.evaluate("window.CostLens.showView('commitments')")
    cm = page.locator("#commitmentsPage")
    cm.get_by_role("button", name="Purchase Analyzer", exact=True).click()
    cm.get_by_text("Day by day").wait_for()
    text = cm.inner_text()
    assert "Azure made no simulation for this period" in text and "₹5.798/hr" in text and "₹746.92" in text and "Recommended by CostLens" in text
    assert "A savings plan does not cover: Azure App Service B1" in text and "Simulated by Azure" not in text
    for width in (1440, 390):
        page.set_viewport_size({"width": width, "height": 900})
        assert page.evaluate("document.documentElement.scrollWidth <= document.documentElement.clientWidth")
        if os.environ.get("SHOTS"):
            page.screenshot(path=f"{os.environ['SHOTS']}/azure-analyzer-{width}.png", full_page=True)
