"""The AWS / Azure switch: each cloud is its own workspace with the same menu, Azure showing only the pages that work on Azure data."""
import json
import os

from playwright.sync_api import expect

from costlens.query import azure_costs as az
from costlens.query.virtual_tags import AZURE_FIELDS, OPERATORS

from tests.ai_pages import open_ai_cloud
from tests.test_ui import app_url, browser, chrome, page, playwright  # noqa: F401 - fixtures

SUBSCRIPTION = "a54bc50d-aed4-4161-811c-f62db29603ad"
AZURE_STATUS = {
    "backend": "cloud", "data_mode": "cloud", "cloud": "azure", "currency": "INR", "reference_date": "2026-12-18",
    "data_from": "2026-12-01", "data_through": "2026-12-17", "lag_days": 1, "freshness": "snapshot",
    "accounts": [{"id": SUBSCRIPTION, "name": "Sponsorship"}],
    "coverage": {"periods": [{"period": "2026-12", "status": "observed", "revisions_applied": None, "execution_id": "q1", "export_timestamp": None,
                              "data_through": "2026-12-17"}], "has_data": True, "data_through": "2026-12-17", "notes": []},
    "sources": [{"key": "azure_cost", "name": "Azure cost export", "purpose": "Daily actual cost and usage", "state": "connected", "detail": "Registered Athena source: azure_cost"}],
    "deliveries": [], "delivery_issues": [], "permissions": {"azure_access": "scoped_read", "detail": "Nothing is written to Azure."},
    "model": {"mode": "deterministic", "label": "Deterministic mode", "detail": "Rules"}, "planned_modules": [], "active_modules": [],
    "email": {}, "workflow_enabled": False, "sign_out": False, "aws_writes": False, "workflow_stages": []}
AZURE_DIMENSIONS = {"service": [{"value": "Virtual Machines", "label": "Virtual Machines"}], "account": [{"value": SUBSCRIPTION, "label": "Sponsorship"}],
                    "region": [{"value": "centralindia", "label": "centralindia"}], "resource_group": [{"value": "costlens", "label": "costlens"}],
                    "usage_type": [], "line_item_type": [], "tags": {}}


WORKSPACES = {"AWS": "aws", "Azure": "azure", "GCP": "gcp", "Kubernetes": "kubernetes"}


def open_workspace(page, name):
    """Go back to the first page and open a workspace, as a person does: there is no switch between clouds inside one."""
    page.locator("#workspaceCrumb").click()
    page.locator(f"#homePage .ws-card[data-workspace='{WORKSPACES[name]}']").click()


def serve_azure(page, seen):
    """Answer the Azure workspace's calls as a connected Azure backend would; AWS calls go to the real local server."""
    from tests.test_azure import TODAY, facts

    def answer(route):
        request = route.request
        path = request.url.split("://", 1)[1].split("/", 1)[1].split("?")[0]
        seen.append(("/" + path, request.headers.get("x-costlens-cloud")))
        if request.headers.get("x-costlens-cloud") != "azure":
            return route.continue_()
        body = {"api/status": AZURE_STATUS, "api/dimensions": AZURE_DIMENSIONS, "api/dashboards": {"dashboards": [], "boards": []},
                "api/virtual-tags": {"tags": [], "fields": AZURE_FIELDS, "operators": OPERATORS, "can_edit": True},
                "api/conversations": {"conversations": []}, "api/reports": {"reports": []}}.get(path)
        if path == "api/query":  # the real Azure query code over made-up rows (tests.test_azure.AzureAthena)
            from costlens import clouds
            from costlens.query import cloud_dashboard
            from tests.test_azure import azure_backend
            query = json.loads(request.post_data)["query"]
            seen.append(("query", query))
            token = clouds.CLOUD.set("azure")
            try:
                body = {"result": cloud_dashboard.dashboard(azure_backend(), query)}
            finally:
                clouds.CLOUD.reset(token)
        if path in ("api/ai-costs", "api/kpis", "api/topology"):  # tests.test_azure_screens
            from tests import test_azure_screens
            body = test_azure_screens.page_answer(path)
        if path in ("api/whatif/sections", "api/whatif"):  # What-if over the Azure export (tests.test_azure_whatif)
            from tests import test_azure_whatif
            body = test_azure_whatif.answer(path, json.loads(request.post_data) if request.post_data else {})
        if path == "api/azure":
            body = az.report(facts(), request.url.split("period=")[1], TODAY)
        if path == "api/recommendations/reviews":
            body = {"reviews": {}, "outcomes": {}, "investigation_available": True}
        if path == "api/recommendations/investigate":  # the saved investigation, with the facts the Azure evidence gives for a stopped plan
            from tests.test_azure_investigation import PLAN, inventory
            from costlens.query import azure_evidence
            facts = {k: v for k, v in azure_evidence.facts(inventory(), PLAN).items() if k not in ("measured", "settings", "status")}
            body = {"id": 1, "recommendation_id": json.loads(request.post_data)["recommendation_id"], "status": "ok", "verdict": "Go ahead", "confidence": "high",
                    "created_at": "2026-12-23T10:00:00+00:00", "facts": {**facts, "billed_30_days": "₹3,397.25"}, "questions": [],
                    "answer": "Verdict: Go ahead\nConfidence: high\nSummary: The plan is billed ₹3,397.25 while its only app is stopped.\nEvidence:\n- Processor 1.5% on average.\nNot known:\n- Nothing\nNext steps:\n- Ask the owner, then delete the app and the plan."}
        if path == "api/recommendations/safety":  # the real Azure check over the sample report and a resource list
            from costlens.query import azure_safety, safety
            from tests.test_azure_optimize import TODAY, safe_doc, sample_report
            ids = json.loads(request.post_data)["ids"]
            recs = [r for r in sample_report()[1]["recommendations"] if r["id"] in ids and r.get("kind") == "resource"]
            body = {"verdicts": safety.verdicts([{"id": r["id"]} for r in recs], azure_safety.checks(recs, safe_doc(), TODAY), None, {}, True)}
        if path == "api/decisions/options":  # the real Azure choices for the recommendation the page sends
            from costlens.workflow import decisions
            body = {**decisions.options(json.loads(request.post_data)["recommendation"]), "decision": None, "can_approve": True, "owner_mail": False}
        if path == "api/optimize":
            from urllib.parse import parse_qs, urlsplit
            from costlens.query import optimize_lake
            from tests.test_azure_optimize import sample_report
            body = optimize_lake.view(sample_report()[1], parse_qs(urlsplit(request.url).query)["view"][0])
        if body is None:
            return route.fulfill(status=503, content_type="application/json", body=json.dumps({"error": "Not stubbed in this test"}))
        route.fulfill(status=200, content_type="application/json", body=json.dumps(body))
    page.route("**/api/**", answer)


def test_without_an_azure_export_the_azure_workspace_says_how_to_connect(page, app_url):  # noqa: F811
    page.goto(app_url)
    page.wait_for_load_state("networkidle")
    assert page.locator("#topbarKicker").inner_text() == "AWS"  # one workspace connected: no first page
    open_workspace(page, "Azure")
    page.locator("#azurePage", has_text="Not connected yet").wait_for()
    assert "needs the cloud backend" in page.locator("#azurePage").inner_text()  # the local server has no Azure data
    assert page.locator("#view-chat").is_hidden() and page.locator(".aws-nav").is_hidden() and page.locator("#dataCard").is_hidden()
    assert page.locator("#topbarKicker").inner_text() == "Azure"
    page.evaluate("window.CostLens.showView('optimize')")  # an AWS page cannot open in the Azure workspace
    assert page.locator("#view-optimize").is_hidden() and page.locator("#view-azure").is_visible()
    page.reload()
    page.locator("#azurePage", has_text="Not connected yet").wait_for()
    for name, width in (("wide", 1440), ("phone", 390)):
        page.set_viewport_size({"width": width, "height": 900})
        page.wait_for_timeout(600)
        assert page.evaluate("document.querySelector('.topbar').scrollWidth <= document.querySelector('.topbar').clientWidth + 1")
    page.set_viewport_size({"width": 1440, "height": 900})
    page.locator("#azurePage").get_by_role("button", name="All workspaces").click()
    page.locator("#homePage .ws-card[data-workspace='aws']").click()
    page.locator("#view-chat").wait_for()
    page.wait_for_load_state("networkidle")
    assert page.locator(".nav-item[data-view='optimize']").is_visible()
    assert page.locator("#topbarKicker").inner_text() == "AWS"


def test_the_azure_workspace_has_the_aws_menu_and_says_which_modules_are_coming(page, app_url):  # noqa: F811
    seen = []
    serve_azure(page, seen)
    page.goto(app_url)
    page.wait_for_load_state("networkidle")
    open_workspace(page, "Azure")
    page.wait_for_load_state("networkidle")
    assert page.locator("#question").get_attribute("placeholder") == "Ask about your Azure costs…"
    menu = page.locator(".nav-item[data-view]:visible").all_inner_texts()
    assert [m.split("\n")[0] for m in menu] == ["Visualize", "Optimize", "Commitments", "Govern", "Actions", "Anomalies", "Budgets & forecasting",
                                                "Conversations", "Reports", "Memory", "Agent runs", "Saved dashboards", "Data & coverage"]
    assert page.locator("#visualizeTabs .section-tab:visible").all_inner_texts() == ["Ask", "Cost explorer", "KPI dashboard", "Business groups",
                                                                                         "Show/chargeback"]  # no Overview tab: Ask has the month at a glance
    assert page.locator("#onboardingNav").is_hidden()  # AWS account setup
    assert page.locator("#starterSuggestions").get_by_text("Cost by resource group this month").is_visible()  # the data starts this month
    assert {"Subscription", "Location", "Resource group", "Meter"} <= set(page.evaluate("window.CostLensUI.groupOptions(false).map(o => o[1])"))
    card = page.locator("#dataCard").inner_text()
    assert "Subscriptions" in card and "Cost export" in card and "Loaded" in card
    page.evaluate("window.CostLensWorkflow.open('policies')")  # an AWS workflow tool is never opened over Azure
    page.locator("#workflowPage").get_by_text("This tool reads AWS sources").wait_for()
    assert page.locator("#soonPage").is_hidden()
    # Optimize works on Azure: Advisor's recommendations next to the cost export, in rupees
    page.locator(".nav-item[data-view='optimize']").click()
    opt = page.locator("#optimizePage")
    opt.get_by_text("You could save").wait_for()
    assert opt.locator(".opt-hero strong").first.inner_text() == "₹2,800" and "With a savings plan" in opt.inner_text()
    assert "changes nothing in Azure" in opt.inner_text() and "$" not in opt.locator(".opt-hero").inner_text()
    assert opt.locator(".opt-src").first.inner_text() == "Azure Advisor" and opt.locator(".opt-chat").count() == 0
    assert opt.locator("thead th").all_inner_texts() == ["Recommendation", "Source", "Monthly savings", "Rating", "Safe to do?"]
    opt.locator(".opt-row", has_text="Delete unattached disk").get_by_text("Go ahead").wait_for()  # from Azure's own records
    assert "checking in AWS" not in opt.inner_text()
    assert opt.get_by_role("button", name="Savings logbook").is_visible()
    opt.locator(".opt-section-card[data-section='storage'] .opt-service", has_text="Storage").click()
    opt.get_by_text("Checked by").wait_for()
    opt.locator(".opt-row", has_text="Use Standard SSD").click()
    detail = opt.locator(".opt-detail").inner_text()
    assert "12.00 USD a month. The bill is in INR, so it is not counted" in detail and "still exists in Azure" in detail
    assert "Check first" in detail and "Azure's resource list, Azure Monitor and the Activity Log" in detail
    assert opt.get_by_role("link", name="Azure Advisor documentation").get_attribute("href") == "https://aka.ms/aa_lowusagerec"
    opt.locator(".inv-fold summary", has_text="Record your decision").click()  # Azure choices, in rupees, kept in CostLens only
    opt.get_by_text("Choices for this managed disk").wait_for()
    form = opt.locator(".inv-outcome").inner_text()
    assert "Change the disk type" in form and "Snapshot, then delete" in form and "Nothing changes in Azure" in form and "EC2" not in form
    # the investigation: Azure's facts, its load per day and the questions to ask
    assert "still exists in Azure" in opt.locator(".inv-box").inner_text()
    opt.locator(".inv-box").get_by_role("button", name="Investigate").click()
    opt.locator(".inv-verdict", has_text="Go ahead").wait_for()
    box = opt.locator(".inv-box").inner_text()
    assert "App Service plan" in box and "agent2hirenew (stopped)" in box and "Busiest minute 6.0%" in box and "Last changed by" in box
    assert "eswanth@example.com" in box and "Not in the records" not in box
    assert "Billed in 30 days" in box and "₹3,397.25" in box and "AWS" not in box and "CloudWatch" not in box
    assert opt.locator(".inv-load figcaption").inner_text().startswith("Processor load per day") and "busiest minute" in opt.locator(".inv-load figcaption").inner_text()
    assert "Who changed this plan last?" in box and "Azure's resource list, Azure Monitor, the Activity Log" in box
    if os.environ.get("SHOTS"):
        page.screenshot(path=f"{os.environ['SHOTS']}/azure-investigation.png", full_page=True)
    assert page.locator("#optimizeCount").inner_text() == "6"
    if os.environ.get("SHOTS"):
        page.screenshot(path=f"{os.environ['SHOTS']}/azure-optimize-storage.png")
        opt.locator(".opt-pick", has_text="All").first.click()
        opt.get_by_text("Largest savings").wait_for()
        page.screenshot(path=f"{os.environ['SHOTS']}/azure-optimize.png", full_page=True)
    page.locator(".nav-item[data-view='chat']").click()
    page.evaluate("window.CostLens.showView('chat')")
    page.locator("#view-chat").wait_for()

    page.evaluate("window.CostLens.showView('azure')")  # the overview opens only while Azure is not connected
    assert page.locator("#view-chat").is_visible() and page.locator("#view-azure").is_hidden()
    page.locator("#visualizeTabs").get_by_role("button", name="Business groups").click()
    page.locator("#virtualPage").get_by_text("Nothing changes in Azure").wait_for()
    page.locator(".nav-item[data-view='data']").click()
    page.locator("#dataPage").get_by_text("Azure cost export").first.wait_for()
    if os.environ.get("SHOTS"):
        for view in ("chat", "data"):
            page.evaluate(f"window.CostLens.showView('{view}')")
            page.wait_for_timeout(500)
            page.screenshot(path=f"{os.environ['SHOTS']}/azure-workspace-{view}.png")
    page.evaluate("window.CostLens.showView('chat')")
    page.evaluate("window.CostLensUI.ask('Why did cost increase last month?')")  # the streamed answer names the workspace too
    page.wait_for_timeout(800)
    assert ("/api/ask/stream", "azure") in seen or ("/api/dashboard/plan", "azure") in seen
    azure_calls = [p for p, cloud in seen if cloud == "azure"]
    assert {"/api/status", "/api/dimensions", "/api/optimize"} <= set(azure_calls) and "/api/azure" not in azure_calls
    assert "/api/recommendations/safety" in azure_calls  # checked in Azure
    assert not any(p.startswith("/api/workflow") for p in azure_calls)  # the AWS workflow engine is not asked from Azure


def test_azure_sources_and_jobs_from_data_and_coverage(page, app_url, tmp_path):  # noqa: F811
    """Workspace tools in Azure: what is read from Azure and how each hourly step went, opened from Data & coverage."""
    from costlens import store
    from costlens.workflow import azure_sources
    seen, conn = [], store.connect(tmp_path / "src.sqlite")
    serve_azure(page, seen)
    azure_sources.remember_run(conn, {"azure": {"copied": [], "months": 1}, "azure_anomalies": {"findings": 0}}, {}, "2026-12-23T18:00:00+00:00")
    azure_sources.remember_run(conn, {"azure": {"copied": [], "months": 1}}, {"azure_anomalies": "KeyError"}, "2026-12-23T19:00:00+00:00")
    body = {"cloud": "azure", "checked_at": "2026-12-23T19:05:00+00:00", "steps": azure_sources.steps(conn), "sources": [
        {"source": "Cost export copy", "written_at": "2026-12-23T09:48:00+00:00", "problem": None, "holds": "2026-12: 1 file", "errors": []},
        {"source": "Azure Advisor", "written_at": None, "problem": "Not written yet. The jobs function writes it every hour.", "holds": "", "errors": []}]}
    page.route("**/api/azure/sources", lambda route: route.fulfill(status=200, content_type="application/json", body=json.dumps(body)))
    page.goto(app_url)
    page.wait_for_load_state("networkidle")
    open_workspace(page, "Azure")
    page.wait_for_load_state("networkidle")
    page.locator(".nav-item[data-view='data']").click()
    page.locator("#dataPage").get_by_role("button", name="Sources and jobs").click()
    box = page.locator("#workflowPage")
    box.get_by_text("Cost export copy").wait_for()
    text = box.inner_text()
    assert "Look for cost anomalies" in text and "Failing since" in text and "KeyError" in text and "Not written yet" in text and "Nothing in Azure is changed" in text
    assert page.locator("#soonPage").is_hidden()

    seen.clear()
    open_workspace(page, "AWS")
    page.wait_for_load_state("networkidle")
    assert page.locator(".nav-item[data-view='optimize']").is_visible() and page.locator("#question").get_attribute("placeholder") == "Ask about your AWS costs…"
    assert seen and all(cloud == "aws" for _, cloud in seen)


def test_the_azure_cost_explorer_is_the_aws_screen_in_azure_words_and_rupees(page, app_url):  # noqa: F811
    seen = []
    serve_azure(page, seen)
    page.goto(app_url)
    page.wait_for_load_state("networkidle")
    page.evaluate("localStorage.setItem('costlens-explorer-azure', JSON.stringify({cost: 'amortized', group: 'line_item_type', filters: {}}))")  # not an Azure choice
    open_workspace(page, "Azure")
    page.wait_for_load_state("networkidle")
    page.locator("#visualizeTabs").get_by_role("button", name="Cost explorer").click()
    box = page.locator("#explorerPage .explorer")
    assert page.locator("#view-explorer").is_visible() and page.locator("#soonPage").is_hidden()
    box.locator("tbody tr").first.wait_for()
    pick = lambda name: box.locator(".explorer-field", has_text=name).locator("select")  # noqa: E731
    assert pick("Group by").locator("option").all_inner_texts() == ["Service", "Subscription", "Location", "Resource group", "Meter", "Charge type", "No grouping"]
    assert pick("Cost").locator("option").all_inner_texts() == ["Actual cost"] and pick("Cost").input_value() == "unblended"
    assert pick("Group by").input_value() == "line_item_type"  # Charge type is an Azure split too, so it is kept
    pick("Group by").select_option("resource_group")
    box.locator("tbody tr", has_text="web").wait_for()
    queries = [q for kind, q in seen if kind == "query"]
    assert queries[-1]["group_by"] == "resource_group" and queries[-1]["metric"] == "unblended" and queries[-1]["kind"] == "explore"
    assert [p for p, cloud in seen if p == "/api/query"] and all(cloud == "azure" for p, cloud in seen if p == "/api/query")
    text = box.inner_text()
    assert "₹1,200.00" in box.locator("tbody tr", has_text="web").inner_text() and "$" not in text and "null" not in text
    assert box.locator(".explorer-note").inner_text().startswith("Actual cost")
    assert box.locator("thead th").all_inner_texts()[0] == "Resource group" and box.locator(".explorer-sums").get_by_text("₹1,700.00").count() == 1
    if os.environ.get("SHOTS"):
        page.screenshot(path=f"{os.environ['SHOTS']}/azure-explorer.png", full_page=True)
    box.get_by_role("button", name="web").click()  # a row opens by service
    box.locator(".chip", has_text="Resource group: web").wait_for()
    assert pick("Group by").input_value() == "service"
    box.locator("tbody tr", has_text="Azure App Service").wait_for()
    saved = page.evaluate("JSON.parse(localStorage.getItem('costlens-explorer-azure'))")
    assert saved["filters"] == {"resource_group": ["web"]} and saved["cost"] == "unblended"
    assert page.evaluate("localStorage.getItem('costlens-explorer')") is None  # the AWS choices are kept apart
    page.locator(".nav-item[data-view='chat']").click()
    page.locator("#visualizeTabs").get_by_role("button", name="Cost explorer").click()
    box.locator(".chip", has_text="Resource group: web").wait_for()  # kept while the page is open


def test_the_azure_what_if_is_the_aws_screen_over_the_azure_export(page, app_url):  # noqa: F811
    seen = []
    serve_azure(page, seen)
    page.goto(app_url)
    page.wait_for_load_state("networkidle")
    open_workspace(page, "Azure")
    page.wait_for_load_state("networkidle")
    page.evaluate("window.CostLensUI.showView('optimize')")
    page.locator("#optimizePage .opt-queue").get_by_role("button", name="What-if").click()  # What-if is reached from Optimize
    view = page.locator("#whatifPage")
    assert page.locator("#view-whatif").is_visible() and page.locator("#soonPage").is_hidden()
    view.locator(".whatif-section").first.wait_for()
    assert "Nothing changes in Azure." in view.locator(".page-head").inner_text()
    tiles = {t.locator("b").inner_text(): t.locator("strong").inner_text() for t in view.locator(".whatif-section").all()}
    assert tiles["Compute"] == "₹4,562.50" and tiles["Storage"].startswith("₹") and tiles["AI"] == "₹608.33" and "$" not in view.inner_text()
    assert "things running" in view.locator(".whatif-all").inner_text()
    if os.environ.get("SHOTS"):
        page.screenshot(path=f"{os.environ['SHOTS']}/azure-whatif.png", full_page=True)
    view.locator(".whatif-section[data-section='compute']").click()
    card = view.locator(".whatif")
    card.locator("tbody tr").first.wait_for()
    rows = card.locator("tbody tr").all_inner_texts()
    assert any("web-1" in r and "Virtual machine" in r and "₹3,041.67" in r for r in rows) and any("ASP-costlens" in r and "App Service plan" in r for r in rows)
    assert "Already stopped: 1" in card.inner_text() and "old-1" in card.locator(".whatif-ended").text_content()
    assert card.locator(".dash-foot").inner_text() == "An estimate from the last 30 days of the Azure cost export (up to 19 Dec 2026), actual cost. Nothing changes in Azure."
    assert "What we found" not in card.inner_text() and "The figures above come from the Azure bill." in card.inner_text()  # no live check; the AI model is off here
    view.get_by_role("button", name="Virtual machines").click()
    expect(card.locator("tbody tr")).to_have_count(1)
    assert "web-1" in card.locator("tbody tr").inner_text()
    if os.environ.get("SHOTS"):
        page.screenshot(path=f"{os.environ['SHOTS']}/azure-whatif-compute.png", full_page=True)
    asked = [p for p, cloud in seen if cloud == "azure"]
    assert "/api/whatif/sections" in asked and "/api/whatif" in asked
    assert "/api/whatif/stopped" in asked and "/api/whatif/check" not in asked  # machines that are off come from Azure's records; nothing changed, so nothing to check


def test_ai_costs_kpis_business_groups_and_topology_open_in_azure(page, app_url):  # noqa: F811
    seen = []
    serve_azure(page, seen)
    page.goto(app_url)
    page.wait_for_load_state("networkidle")
    open_workspace(page, "Azure")
    page.wait_for_load_state("networkidle")
    tabs = page.locator("#visualizeTabs")
    # AI costs: the sections the Azure bill can answer, in rupees. A page of the AI providers workspace since 2 January 2027
    assert tabs.get_by_role("button", name="AI costs").count() == 0
    ai = open_ai_cloud(page, "azure")
    ai.locator(".ai-tile").first.wait_for()
    assert page.locator("#topbarTitle").inner_text() == "AI through Azure"
    assert ai.locator(".ai-tile strong").all_inner_texts() == ["₹640.00", "₹240.00", "—", "₹400.00"]
    assert ai.locator(".ai-topic").all_inner_texts() == ["What it pays for", "Models", "Services", "Reserved capacity", "Caching", "Owners"] and "From your Azure cost export" in ai.inner_text()
    ai.get_by_role("button", name="Owners").click()
    assert "Azure resource" in ai.locator("[data-section='owners'] thead").inner_text() and "costlens-ai" in ai.inner_text()
    if os.environ.get("SHOTS"):
        page.wait_for_timeout(300)  # buttons fade their colour over 0.15 s
        page.screenshot(path=f"{os.environ['SHOTS']}/azure-aicost.png", full_page=True)
    page.evaluate("window.CostLensWorkspaces.enter('azure')")  # back to the Azure workspace
    page.wait_for_load_state("networkidle")
    # KPI dashboard: the own KPIs and the Azure KPI list, in rupees
    tabs.get_by_role("button", name="KPI dashboard").click()
    kp = page.locator("#kpiPage")
    kp.locator(".kpi-card").first.wait_for()
    assert kp.locator(".kt-tab").all_inner_texts() == ["Scorecard", "Month by month", "Goals"]
    cards = {c.locator("h3").inner_text(): c.locator(".kc-value").inner_text() for c in kp.locator(".kpi-card").all()}
    assert cards == {"Cost so far": "₹1,640.00", "Month at this pace": "₹2,542.00", "Change on last month": "—", "AI spend": "₹640.00", "Cost with an owner": "75.6%"}
    assert "0 of 3 goals met in Nov" in kp.inner_text() and "VMs on an older series" in kp.inner_text() and "EC2" not in kp.inner_text()
    if os.environ.get("SHOTS"):
        page.screenshot(path=f"{os.environ['SHOTS']}/azure-kpis.png", full_page=True)
    kp.get_by_role("tab", name="Month by month").click()
    kp.locator("table.kt").first.wait_for()
    if os.environ.get("SHOTS"):
        page.screenshot(path=f"{os.environ['SHOTS']}/azure-kpi-months.png", full_page=True)
    assert "Commitments: share still at pay-as-you-go prices" in kp.inner_text() and "₹" in kp.locator(".kt-spend").first.inner_text() and "AWS" not in kp.inner_text()
    kp.get_by_role("tab", name="Goals").click()
    kp.locator(".kg-row").first.wait_for()
    assert "Back to the defaults" in kp.inner_text() and "Your goals" in kp.inner_text() and "AWS" not in kp.inner_text()
    assert "no Windows virtual machines" in kp.locator("#goalWords").get_attribute("placeholder")  # goals in your own words, in Azure's words
    kp.get_by_role("tab", name="Scorecard").click()
    # Business groups: open, with Azure fields
    tabs.get_by_role("button", name="Business groups").click()
    page.locator("#view-virtual").get_by_text("Find what belongs together").wait_for()
    # Topology: resource groups as applications
    page.evaluate("window.CostLensUI.showView('memory')")
    page.locator(".mem-tabs").get_by_role("button", name="Topology").click()  # Topology is part of Memory
    tp = page.locator("#topologyPage")
    tp.locator(".tp").first.wait_for()
    assert "one for each resource group, read from Azure" in tp.inner_text() and "costlens + network" in tp.inner_text() and "₹3,000.00 in 30 days" in tp.inner_text()
    assert tp.locator(".tp-box").count() >= 5 and tp.locator(".tp-lines path").count() >= 2 and "From your Terraform code" not in tp.inner_text()
    if os.environ.get("SHOTS"):
        page.screenshot(path=f"{os.environ['SHOTS']}/azure-topology.png", full_page=True)
    asked = [p for p, cloud in seen if cloud == "azure"]
    assert {"/api/ai-costs", "/api/kpis", "/api/topology"} <= set(asked) and "/api/repositories" not in asked


def test_azure_optimize_by_application_reads_the_azure_business_group(page, app_url):  # noqa: F811
    """The Azure workspace's own business group: what each application could save, from the real code over the sample report."""
    from costlens.query import optimize_apps, optimize_lake
    from tests.test_azure_optimize import DISK, VM, sample_report
    seen = []
    serve_azure(page, seen)
    definition = {"rules": [{"value": "Web", "when": [{"field": "resource_group", "op": "is", "values": ["web"]}]},
                            {"value": "Data", "when": [{"field": "resource_group", "op": "is", "values": ["data"]}]}], "default": "Unallocated"}
    report = sample_report()[1]
    preview = {"rules": [{"nanos": 3005 * 10**9}, {"nanos": 400 * 10**9}], "rest": 100 * 10**9}
    found = {"by_id": {VM.lower(): {"Web": 1}, DISK.lower(): {"Data": 1}}, "by_tail": {}, "left_out": 0}

    def groups(route):
        if route.request.headers.get("x-costlens-cloud") != "azure":
            return route.continue_()
        seen.append(("/api/virtual-tags", "azure"))
        route.fulfill(status=200, content_type="application/json",
                      body=json.dumps({"tags": [{"key": "applications", "name": "Applications", "definition": definition}], "fields": AZURE_FIELDS, "operators": OPERATORS, "can_edit": True}))

    def optimize(route):
        from urllib.parse import parse_qs, urlsplit
        query = parse_qs(urlsplit(route.request.url).query)
        view = query["view"][0]
        seen.append(("/api/optimize:" + view, "azure"))
        base = {**optimize_lake.common(report), "view": view, "group": "applications", "rest": "Unallocated"}
        if view == "applications":
            body = {**base, **optimize_apps.applications(report, definition, preview, found)}
        elif view in ("application", "unplaced"):
            made_of = {"resources": [{"resource": DISK, "service": "Storage", "nanos": 400 * 10**9}], "more": False} if view == "application" else None
            body = {**base, **optimize_apps.application(report, definition, preview, found, query.get("value", [""])[0] if view == "application" else None, made_of)}
        else:
            body = optimize_lake.view(report, view)
        route.fulfill(status=200, content_type="application/json", body=json.dumps(body))
    page.route("**/api/virtual-tags", groups)
    page.route("**/api/optimize?*", optimize)
    page.goto(app_url)
    page.wait_for_load_state("networkidle")
    open_workspace(page, "Azure")
    page.wait_for_load_state("networkidle")
    page.locator(".nav-item[data-view='optimize']").click()
    opt = page.locator("#optimizePage")
    opt.get_by_role("button", name="By application").click()
    opt.locator(".opt-app[data-app='Web']").wait_for()
    text = opt.inner_text()
    assert "₹" in opt.locator(".opt-hero").inner_text() and "$" not in text
    assert "about a subscription or a kind of usage" in text and "an account" not in text  # the reservation and savings plan advice
    opt.locator(".opt-app[data-app='Data']").click()
    opt.get_by_text("You could save in Data").wait_for()
    opt.locator(".opt-row", has_text="Delete unattached disk").wait_for()
    assert "What it is made of" in opt.inner_text() and ("/api/optimize:application", "azure") in seen
    if os.environ.get("SHOTS"):
        page.screenshot(path=f"{os.environ['SHOTS']}/azure-optimize-apps.png", full_page=True)


def test_azure_commitments_has_the_aws_pages_from_azures_records(page, app_url):  # noqa: F811
    """Savings plans and reservations in the Azure workspace: the real pages over made-up Azure records; buying is left to the Azure portal."""
    from datetime import date
    from urllib.parse import parse_qs, urlsplit
    from costlens.ingest import azure_commitments as ingest
    from costlens.query import azure_commitments as ac
    from tests.test_azure_commitments import NOW, SUBS, FakeArm
    seen = []
    serve_azure(page, seen)
    doc = {"commitments": ingest.collect(FakeArm(), SUBS, NOW)}

    class Export:  # the Sponsorship export: no pricing model, so coverage says why
        currency = "INR"
        def _describe(self, source):
            return ({"cost": "string"}, [])

    def commitments(route):
        if route.request.headers.get("x-costlens-cloud") != "azure":
            return route.continue_()
        query = {k: v[0] for k, v in parse_qs(urlsplit(route.request.url).query).items()}
        name = query.pop("page")
        seen.append(("/api/commitments:" + name, "azure"))
        try:
            body, status = ac.page(Export(), doc, name, ac.validate(name, query), date(2026, 12, 22)), 200
        except ValueError as exc:
            body, status = {"error": str(exc)}, 400
        route.fulfill(status=status, content_type="application/json", body=json.dumps(body))
    page.route("**/api/commitments?*", commitments)
    page.goto(app_url)
    page.wait_for_load_state("networkidle")
    open_workspace(page, "Azure")
    page.wait_for_load_state("networkidle")
    page.locator(".nav-item[data-view='commitments']").click()
    cm = page.locator("#commitmentsPage")
    cm.get_by_text("Savings plans overview").wait_for()
    text = cm.inner_text()
    assert "₹20.000/hr" in text and "₹3,500 a month" in text and "80.0%" in text and "$" not in text and "AWS" not in text
    assert page.locator("#view-commitments").is_visible() and page.locator("#soonPage").is_hidden()
    cm.get_by_role("button", name="Open Purchase Analyzer").click()
    cm.get_by_text("A commitment of ₹20.000/hr").wait_for()
    cm.get_by_label("Hourly commitment").fill("30")
    cm.get_by_role("button", name="Analyze", exact=True).click()
    cm.get_by_text("A commitment of ₹30.000/hr").wait_for()
    assert "Estimated between the amounts Azure simulated" in cm.inner_text() and "₹2,250" in cm.inner_text()
    if os.environ.get("SHOTS"):
        page.screenshot(path=f"{os.environ['SHOTS']}/azure-commitments-analyzer.png", full_page=True)
    page.route("**/api/commitments/purchases", lambda route: route.fulfill(status=200, content_type="application/json", body=json.dumps(
        {"enabled": True, "configured": False, "setup": "Buying is not set up for Azure.", "can_buy": True, "currency": "INR", "limit": "10", "purchases": []})))
    cm.get_by_role("button", name="Buy this commitment").click()
    cm.get_by_text("Buying is not set up for Azure.").wait_for()
    link = cm.get_by_role("link", name="Buy in the Azure portal instead")
    assert link.get_attribute("href").startswith("https://portal.azure.com/") and link.get_attribute("rel") == "noopener noreferrer"
    cm.locator(".cm-subnav").get_by_role("button", name="Coverage report", exact=True).click()
    cm.get_by_text("Coverage cannot be worked out from your cost export.").wait_for()
    cm.get_by_role("tab", name="Reservations").click()
    cm.get_by_text("Reservations overview").wait_for()
    cm.locator(".cm-subnav").get_by_role("button", name="Inventory", exact=True).click()
    cm.get_by_text("vm-d2s").wait_for()
    assert "Standard_D2s_v5" in cm.inner_text() and "3 years" in cm.inner_text()
    cm.locator(".cm-subnav").get_by_role("button", name="Recommendations", exact=True).click()
    cm.get_by_text("Standard_B2s").wait_for()
    if os.environ.get("SHOTS"):
        page.screenshot(path=f"{os.environ['SHOTS']}/azure-commitments-ri.png", full_page=True)


def test_buying_an_azure_savings_plan_takes_azures_check_a_review_and_a_typed_amount(page, app_url, tmp_path):  # noqa: F811
    from datetime import date
    from urllib.parse import parse_qs, urlsplit
    from costlens import store
    from costlens.ingest import azure_commitments as ingest
    from costlens.query import azure_commitments as ac
    from costlens.workflow import azure_purchases as ap
    from tests.test_azure_commitments import NOW, SUBS, FakeArm
    from tests.test_azure_purchases import CREDS, FakeAzure
    seen, azure, conn = [], FakeAzure(), store.connect(tmp_path / "buy.sqlite")
    serve_azure(page, seen)
    doc = {"commitments": ingest.collect(FakeArm(), SUBS, NOW)}

    class Export:
        currency = "INR"
        def _describe(self, source):
            return ({"cost": "string"}, [])

    def answer(route):
        request = route.request
        if request.headers.get("x-costlens-cloud") != "azure":
            return route.continue_()
        path = urlsplit(request.url).path
        status, body = 200, None
        try:
            if path == "/api/commitments":
                query = {k: v[0] for k, v in parse_qs(urlsplit(request.url).query).items()}
                name = query.pop("page")
                body = ac.page(Export(), doc, name, ac.validate(name, query), date(2026, 12, 22))
            elif path == "/api/commitments/purchases":
                body = {"enabled": True, "configured": True, "setup": ap.SETUP, "can_buy": True, "currency": "INR", "limit": "10", "purchases": ap.listing(conn)}
            elif path == "/api/commitments/quote":
                body = ap.quote(ap.Buyer(CREDS, azure), json.loads(request.post_data)["order"], [SUBSCRIPTION], "INR")
            elif path == "/api/commitments/buy":
                sent = json.loads(request.post_data)
                body = ap.buy(conn, ap.Buyer(CREDS, azure), "eswanth", sent["order"], sent["token"], sent["confirm"], [SUBSCRIPTION], "INR", "2026-12-23T13:00:00+00:00")
        except ValueError as exc:
            status, body = 400, {"error": str(exc)}
        route.fulfill(status=status, content_type="application/json", body=json.dumps(body))
    page.route("**/api/commitments*", answer)
    page.route("**/api/commitments/*", answer)
    page.goto(app_url)
    page.wait_for_load_state("networkidle")
    open_workspace(page, "Azure")
    page.wait_for_load_state("networkidle")
    page.locator(".nav-item[data-view='commitments']").click()
    cm = page.locator("#commitmentsPage")
    cm.locator(".cm-subnav").get_by_role("button", name="Purchase savings plans").click()
    cm.get_by_text("Largest purchase here: ₹10.000/hr").wait_for()
    cm.get_by_label("Hourly commitment (INR)").fill("2.5")
    cm.get_by_role("button", name="Review the order").click()
    cm.get_by_text("Azure checked it and accepts it").wait_for()
    review = cm.inner_text()
    assert "₹21,900 for 8,760 hours" in review and "Every subscription of the billing account" in review and "cannot be cancelled" in review
    buy = cm.get_by_role("button", name="Buy savings plan")
    assert buy.is_disabled() and not [c for c in azure.calls if c[0] == "PUT"]
    cm.get_by_label("Type the hourly commitment to confirm").fill("2.50")
    assert buy.is_disabled()  # it must match exactly
    cm.get_by_label("Type the hourly commitment to confirm").fill("2.500")
    buy.click()
    cm.get_by_text("The savings plan is bought").wait_for()
    assert len([c for c in azure.calls if c[0] == "PUT"]) == 1 and "Bought" in cm.inner_text()
    if os.environ.get("SHOTS"):
        page.screenshot(path=f"{os.environ['SHOTS']}/azure-buy.png", full_page=True)


def test_azure_govern_shows_written_policies_over_azure_facts(page, app_url, tmp_path):  # noqa: F811
    """Govern in the Azure workspace: the real policy code over made-up Azure facts; no AWS violations, drafts or catalogue."""
    from costlens import store
    from costlens.agent import authored_rules, azure_policy, policy_ledger
    from costlens.query import azure_policy_costs, policy_costs
    from tests.test_azure_govern import facts_doc
    seen, conn, doc = [], store.connect(tmp_path / "gov.sqlite"), facts_doc()
    serve_azure(page, seen)
    key = azure_policy.key_for({"service": "storage_account", "any_of": [[{"field": "minimum_tls_version", "op": "ne", "value": "TLS1_2"}]]})
    authored_rules.save(conn, "Storage accounts must require TLS 1.2", key)
    money = lambda n: azure_policy_costs.money(n, "INR")  # noqa: E731

    def answer(route):
        request = route.request
        if request.headers.get("x-costlens-cloud") != "azure":
            return route.continue_()
        path = request.url.split("?")[0].split("//", 1)[1].split("/", 1)[1]
        seen.append(("/" + path, "azure"))
        rules = azure_policy.results(conn, doc, detail=True)
        if path == "api/govern":
            body = {"state": "ok", "cloud": "azure", "authored_rules": [{k: v for k, v in r.items() if k != "resources"} for r in rules], "policies": [], "violations": [],
                    "guardrails": [], "window": None, "totals": {"open_count": 0, "excepted_count": 0, "spend_display": "₹0.00"}, "policy_origin": "Azure", "method": {}}
        elif path == "api/govern/costs":
            asked = azure_policy_costs.wanted(rules)
            found = {"costs": [{"nanos": 250 * 10**9, "groups": {"": 250 * 10**9}} if a["id"].endswith("store0") else None for a in asked], "left_out": 0}
            priced = policy_costs.priced(rules, asked, found, False, money=money)
            for r in priced["rules"].values():
                r.pop("item_nanos", None)
            body = {"state": "ok", "window": {"start": "2026-11-23", "end": "2026-12-22"}, "group": "", "groups": [], **priced}
        elif path == "api/govern/ask":
            body = azure_policy.ask(json.loads(request.post_data)["question"], conn, doc, money)
        elif path == "api/govern/ledger":
            body = policy_ledger.view(conn, {}, None, money, cloud="azure")
        elif path == "api/govern/suggestions":
            body = azure_policy.suggestions(conn, doc)
        else:
            body = {"state": "none"}
        route.fulfill(status=200, content_type="application/json", body=json.dumps(body))
    page.route("**/api/govern*", answer)
    page.route("**/api/govern/**", answer)
    page.goto(app_url)
    page.wait_for_load_state("networkidle")
    open_workspace(page, "Azure")
    page.wait_for_load_state("networkidle")
    page.locator(".nav-item[data-view='govern']").click()
    gov = page.locator("#governPage")
    gov.get_by_text("Storage accounts must require TLS 1.2").first.wait_for()
    assert gov.get_by_role("tab").all_inner_texts() == ["Policies", "Non-compliant (1)", "Compliant (5)", "Ledger", "Code"]
    assert "Built-in policies" not in gov.inner_text() and page.locator("#soonPage").is_hidden()
    gov.get_by_text("₹250.00").first.wait_for()  # the non-compliant storage account's cost, in rupees
    gov.get_by_text("Storage accounts must require TLS 1.2").first.click()
    gov.get_by_text("store0 (app, centralindia)").first.wait_for()
    assert "$" not in gov.locator(".gov-overview").inner_text()
    assert gov.get_by_label("Guardrail in plain English").get_attribute("placeholder") == "Mark storage accounts without a lifecycle policy as non-compliant"
    gov.locator(".gov-assistant summary").click()
    gov.get_by_role("button", name="Which resources break a policy?").click()
    gov.get_by_text("1 resource breaks at least one of the 1 written policy.").wait_for()
    if os.environ.get("SHOTS"):
        page.screenshot(path=f"{os.environ['SHOTS']}/azure-govern.png", full_page=True)
    # every resource once, under its service: the non-compliant storage account with what it breaks and costs, the compliant one apart
    gov.get_by_role("tab", name="Non-compliant (1)").click()
    nc = gov.locator("#gov-panel-noncompliant")
    nc.get_by_text("store0 (app, centralindia)").wait_for()
    assert "Storage accounts" in nc.locator(".gov-by-service summary").inner_text() and "1 non-compliant" in nc.inner_text()
    assert "Breaks: Storage accounts must require TLS 1.2" in nc.inner_text() and "₹250.00 in 30 days" in nc.inner_text()
    if os.environ.get("SHOTS"):
        page.screenshot(path=f"{os.environ['SHOTS']}/azure-govern-noncompliant.png", full_page=True)
    gov.get_by_role("tab", name="Compliant (5)").click()
    ok = gov.locator("#gov-panel-compliant")
    ok.get_by_text("Passes: Storage accounts must require TLS 1.2").first.wait_for()
    assert "store0" not in ok.inner_text() and "Storage accounts" in ok.inner_text()
    gov.get_by_role("tab", name="Ledger").click()
    page.wait_for_timeout(300)
    assert ("/api/govern/ledger", "azure") in seen


def test_azure_anomalies_show_the_bill_findings_answers_and_alerts(page, app_url, tmp_path):  # noqa: F811
    """Anomalies in the Azure workspace: the real summary over made-up findings, in rupees; answers and alerts post to the Azure routes."""
    from costlens import azure_anomalies as az
    from costlens import store
    from tests.test_azure_anomalies import SUB, TODAY, rows
    seen, conn = [], store.connect(tmp_path / "anom.sqlite")
    serve_azure(page, seen)
    found, judged = az.find(rows(spikes={25: 1500, 26: 1400, 27: 1500}), TODAY, "INR", {SUB: "Sponsorship"})
    found[0].update(az.explain(found[0], [{"meter": "P1 v3", "resource": "/subscriptions/x/resourcegroups/app/providers/microsoft.web/serverfarms/plan",
                                          "group": "app", "tags": '{"owner": "amy@example.com"}', "first": 1700 * 10**9, "base": 14 * 200 * 10**9}], []))
    az.keep(conn, found, judged, "2026-12-23T10:00:00+00:00")
    posted = []

    def answer(route):
        request = route.request
        if request.headers.get("x-costlens-cloud") != "azure":
            return route.continue_()
        path = "/" + request.url.split("?")[0].split("//", 1)[1].split("/", 1)[1]
        seen.append((path, "azure"))
        if request.method == "POST":
            body = json.loads(request.post_data)
            posted.append((path, body))
            try:
                if path == "/api/anomalies/feedback":
                    az.set_feedback(conn, body["id"], body["feedback"], "amy", "2026-12-23T11:00:00+00:00")
                elif path == "/api/anomalies/alerts":
                    az.save_alert(conn, body, "amy", "now")
                elif path == "/api/anomalies/monitors":
                    az.save_monitor(conn, body, ["team"], [], [SUB], "amy", "2026-12-28T10:00:00+00:00")
            except az.AlertError as exc:
                return route.fulfill(status=400, content_type="application/json", body=json.dumps({"error": str(exc)}))
        options = {"accounts": [{"id": SUB, "name": "Sponsorship"}], "tag_keys": ["team"], "groups": {}}
        route.fulfill(status=200, content_type="application/json", body=json.dumps({**az.summary(conn, "INR", True, options), "read_only": False}))
    page.route("**/api/anomalies*", answer)
    page.route("**/api/anomalies/**", answer)
    page.goto(app_url)
    page.wait_for_load_state("networkidle")
    open_workspace(page, "Azure")
    page.wait_for_load_state("networkidle")
    page.locator(".nav-item[data-view='anomalies']").click()
    box = page.locator("#anomalyPage")
    box.get_by_text("Azure App Service · Sponsorship").wait_for()
    text = box.inner_text()
    assert "checked through 21 Dec" in text.replace(",", "") or "checked through Dec 21" in text.replace(",", "")
    assert "still arriving" in text and "₹850.00 a day or more above expected" in text and "$" not in text
    assert page.locator("#soonPage").is_hidden() and "Anomalous days:" in text
    assert "amy@example.com" in text and "1 new cost line" not in text and "Higher P1 v3 cost on plan." in text
    card = box.locator("[data-anomaly]").first
    assert card.locator("table").count() == 1  # the only finding opens with its chart and drivers
    if os.environ.get("SHOTS"):
        box.screenshot(path=f"{os.environ['SHOTS']}/azure-anomalies.png")
        card.scroll_into_view_if_needed()
        card.screenshot(path=f"{os.environ['SHOTS']}/azure-anomaly-card.png")
        page.emulate_media(color_scheme="dark")
        page.set_viewport_size({"width": 390, "height": 844})
        page.wait_for_timeout(300)
        box.screenshot(path=f"{os.environ['SHOTS']}/azure-anomalies-390-dark.png")
        page.emulate_media(color_scheme="light")
        page.set_viewport_size({"width": 1440, "height": 900})
    card.get_by_label("Answer for Azure App Service", exact=False).select_option("planned")
    box.get_by_text("No open anomalies").wait_for()
    assert posted[-1] == ("/api/anomalies/feedback", {"id": found[0]["id"], "feedback": "planned"})
    box.get_by_role("tab", name="Email alerts (0)").click()
    box.get_by_text("New alert", exact=True).click()
    box.get_by_label("Alert name").fill("Team")
    box.get_by_label("Email addresses").first.fill("amy@example.com")
    box.get_by_role("button", name="Create alert").click()
    box.get_by_text("Enter an amount, a percentage, or both.").wait_for()  # the form says why
    box.get_by_label("Amount above expected in INR").fill("1000")
    box.get_by_role("button", name="Create alert").click()
    box.get_by_role("tab", name="Email alerts (1)").wait_for()
    alert = box.locator("article.card", has_text="Team")
    assert "Right away · ₹1,000.00 or more above expected" in alert.inner_text() and "Nothing emailed yet" in alert.inner_text()
    assert posted[-1][1]["amount"] == "1000" and posted[-1][1]["recipients"] == "amy@example.com" and posted[-1][1]["monitors"] == []
    # Cost monitors: the built-in one, and one by tag made here, as AWS has them
    box.get_by_role("tab", name="Cost monitors (1)").click()
    box.get_by_text("Every service in every subscription, each on its own").wait_for()
    box.get_by_text("New monitor", exact=True).click()
    box.get_by_label("Monitor name").fill("By team")
    box.get_by_label("Monitor dimension").select_option("tag")
    box.get_by_label("Monitor type").select_option("custom")
    box.get_by_label("Tag values").fill("web, data")
    box.get_by_role("button", name="Create monitor").click()
    box.get_by_role("tab", name="Cost monitors (2)").wait_for()
    assert posted[-1] == ("/api/anomalies/monitors", {"name": "By team", "dimension": "tag", "mode": "custom", "key": "team", "values": ["web", "data"]})
    assert "Tag team: data, web, added up" in box.locator("[data-monitor='m1']").inner_text()
    # Root cause: Ask opens with the question, and the AI analysis is asked for that finding
    asks = []

    def ask(route):
        asks.append(json.loads(route.request.post_data))
        done = {"type": "done", "response": {"kind": "investigation", "message": "P1 v3 on plan rose after a scale-up.", "trace": [], "evidence_queries": [], "suggestions": []}}
        route.fulfill(status=200, content_type="application/x-ndjson", body=json.dumps(done) + "\n")
    page.route("**/api/ask/stream", ask)
    box.get_by_role("tab", name="Anomalies").click()
    box.get_by_label("Which anomalies").select_option("all")
    box.locator("[data-anomaly]").first.get_by_role("button", name="Root cause").click()
    page.get_by_text("P1 v3 on plan rose after a scale-up.").wait_for()
    assert asks[-1]["anomaly_id"] == found[0]["id"] and asks[-1]["question"].startswith("Why did Azure App Service in Sponsorship rise from")
    assert "Find the root cause of this anomaly." in page.locator("#thread").inner_text()
    if os.environ.get("SHOTS"):
        box.screenshot(path=f"{os.environ['SHOTS']}/azure-anomalies-alerts.png")


def test_azure_actions_watch_azure_resources_in_azure_words(page, app_url, tmp_path):  # noqa: F811
    """Actions in the Azure workspace: the Azure catalogue, subscriptions and locations, rupees from the export, and nothing changed in Azure."""
    from costlens import store
    from costlens.workflow import automations as auto
    from tests.test_azure_actions import NOW, costs, survey
    seen, conn = [], store.connect(tmp_path / "act.sqlite")
    serve_azure(page, seen)
    auto.save(conn, "amy", {"kind": "azure_unattached_disk", "name": "Remove unattached disks"}, NOW.isoformat(), "azure")
    auto.check_all(conn, survey, costs, NOW, cloud="azure")

    def answer(route):
        request = route.request
        if request.headers.get("x-costlens-cloud") != "azure":
            return route.continue_()
        path = "/" + request.url.split("?")[0].split("//", 1)[1].split("/", 1)[1]
        seen.append((path, "azure"))
        if path == "/api/automations/preview":
            import json as j
            body = auto.preview(conn, j.loads(request.post_data), survey, costs, NOW, cloud="azure")
        else:
            body = {"can_edit": True, "acting": False, "keep_tag": auto.KEEP_TAG, "catalog": auto.catalog("azure"), "cloud": "azure",
                    "rules": [{**r, "latest": auto.latest(conn, r["id"]), "runs": auto.runs(conn, r["id"]), "next_run": "2026-12-24"} for r in auto.stored(conn, "azure")]}
        route.fulfill(status=200, content_type="application/json", body=json.dumps(body))
    page.route("**/api/automations*", answer)
    page.route("**/api/automations/**", answer)
    page.goto(app_url)
    page.wait_for_load_state("networkidle")
    open_workspace(page, "Azure")
    page.wait_for_load_state("networkidle")
    page.locator(".nav-item[data-view='actions']").click()
    act = page.locator("#actionsPage")
    act.get_by_text("Remove unattached disks").first.wait_for()
    text = act.inner_text()
    assert "change nothing in Azure" in text and "Every subscription and location" in text and "₹900" in text and "$" not in text
    assert page.locator("#soonPage").is_hidden()
    act.get_by_role("button", name="Add a rule").click()
    assert act.locator(".act-card b").all_inner_texts() == ["Remove unattached disks", "Remove unused public IP addresses", "Scale down App Service plans with no running app"]
    act.locator(".act-card", has_text="Scale down App Service plans").click()
    assert act.get_by_label("Subscriptions").count() >= 1 and act.get_by_label("Locations").count() >= 1 and act.get_by_label("Accounts").count() == 0
    act.get_by_role("button", name="See what it would do").click()
    act.get_by_text("Waiting: not long enough yet").wait_for()
    assert "voiceagentnew" in act.inner_text() and "P0v3 · 1 stopped app" in act.inner_text()
    if os.environ.get("SHOTS"):
        act.screenshot(path=f"{os.environ['SHOTS']}/azure-actions.png")


def test_azure_budgets_and_forecast_in_rupees_without_aws_budgets(page, app_url, tmp_path):  # noqa: F811
    """Budgets & forecasting in the Azure workspace: CostLens budgets and the forecast on the Azure export, actual cost only, in rupees."""
    from datetime import date
    from costlens import store
    from costlens.query import forecast
    from costlens.workflow import cost_budgets as cb
    from tests.test_azure_budgets import TODAY, daily
    seen, conn = [], store.connect(tmp_path / "bud.sqlite")
    serve_azure(page, seen)
    made = cb.save(conn, "amy", {"name": "Azure bill", "period": "monthly", "limit": "6000", "alerts": [{"percent": 80, "on": "actual"}]}, "now", "azure")
    cb.keep(conn, made["id"], cb.measure(made, daily(230), TODAY), "2026-12-23T10:00:00+00:00")
    posted = []

    def answer(route):
        request = route.request
        if request.headers.get("x-costlens-cloud") != "azure":
            return route.continue_()
        path = "/" + request.url.split("?")[0].split("//", 1)[1].split("/", 1)[1]
        seen.append((path, "azure"))
        if request.method == "POST":
            posted.append((path, json.loads(request.post_data)))
        if path == "/api/budgets":
            body = {"source": "costlens_azure", "cloud": "azure", "budgets": [], "read_only": True, "today": TODAY.isoformat(), "currency": "INR"}
        elif path == "/api/cost-budgets":
            body = {"can_edit": True, "alerts_ready": True, "today": TODAY.isoformat(), "cloud": "azure",
                    "budgets": [{**b, "emails": [], "told": [], "limit": b["limit_nanos"] // cb.NANOS_PER_CENT} for b in cb.stored(conn, "azure")]}
        elif path == "/api/forecast":
            body = forecast.report(daily(230)({}), 0, TODAY)
        else:
            body = {}
        route.fulfill(status=200, content_type="application/json", body=json.dumps(body))
    for pattern in ("**/api/budgets*", "**/api/cost-budgets*", "**/api/cost-budgets/**", "**/api/forecast*"):
        page.route(pattern, answer)
    page.goto(app_url)
    page.wait_for_load_state("networkidle")
    open_workspace(page, "Azure")
    page.wait_for_load_state("networkidle")
    page.locator(".nav-item[data-view='budgets']").click()
    box = page.locator("#budgetPage")
    box.get_by_text("Azure bill").first.wait_for()
    text = box.inner_text()
    assert "checked against your Azure cost export" in text and "Nothing is written to Azure" in text and "AWS Budgets" not in text
    assert "₹6,000" in text and "$" not in text and page.locator("#soonPage").is_hidden()
    box.get_by_role("button", name="Create budget").first.click()
    form = box.locator("form.bg-form")
    assert form.get_by_label("Limit in INR").count() == 1 and "Cost type" not in form.inner_text() and "Credits" not in form.inner_text()
    form.get_by_label("Budget name").fill("Rupees")
    form.get_by_label("Limit in INR").fill("5000")
    form.get_by_role("button", name="Create budget").click()
    page.wait_for_timeout(500)
    assert posted[-1][0] == "/api/cost-budgets" and posted[-1][1]["metric"] == "unblended" and posted[-1][1]["credits"] == "exclude"
    box.get_by_role("tab", name="Forecasting").click()
    box.get_by_text("Billed so far this month").wait_for()
    forecast_text = box.inner_text()
    assert "₹" in forecast_text and "$" not in forecast_text and "Amortized" not in forecast_text and "After credits" not in forecast_text
    assert any(p == "/api/forecast" and b["metric"] == "unblended" for p, b in posted)
    if os.environ.get("SHOTS"):
        box.screenshot(path=f"{os.environ['SHOTS']}/azure-forecast.png")


def test_without_a_billing_export_the_gcp_workspace_says_how_to_connect_and_opens_no_aws_page(page, app_url):  # noqa: F811
    page.goto(app_url)
    page.wait_for_load_state("networkidle")
    open_workspace(page, "GCP")
    page.locator("#gcpPage", has_text="Not connected yet").wait_for()
    assert "needs the cloud backend" in page.locator("#gcpPage").inner_text()
    assert page.locator("#view-chat").is_hidden() and page.locator(".aws-nav").is_hidden() and page.locator("#dataCard").is_hidden()
    assert page.locator("#topbarKicker").inner_text() == "Google Cloud"
    for view in ("optimize", "chat", "kpis"):  # no AWS page opens in the GCP workspace
        page.evaluate(f"window.CostLens.showView('{view}')")
        assert page.locator(f"#view-{view}").is_hidden() and page.locator("#view-gcp").is_visible()
    for width in (1440, 390):
        page.set_viewport_size({"width": width, "height": 900})
        page.wait_for_timeout(400)
        assert page.evaluate("document.querySelector('.topbar').scrollWidth <= document.querySelector('.topbar').clientWidth + 1")
    page.set_viewport_size({"width": 1440, "height": 900})
    page.locator("#gcpPage").get_by_role("button", name="All workspaces").click()
    page.locator("#homePage .ws-card[data-workspace='aws']").click()
    page.locator("#view-chat").wait_for()


GCP_STATUS = {**AZURE_STATUS, "cloud": "gcp", "currency": "INR", "accounts": [{"id": "my-shop-123", "name": "My Shop"}],
              "sources": [{"key": "gcp_cost", "name": "Google Cloud billing export", "purpose": "Daily cost and credits", "state": "connected", "detail": "Registered Athena source: gcp_cost"}],
              "permissions": {"gcp_access": "scoped_read", "detail": "Nothing is written to Google Cloud."}}


def test_the_gcp_workspace_shows_its_bill_after_credits_and_says_which_pages_are_coming(page, app_url):  # noqa: F811
    from costlens.query import gcp_costs
    from tests.test_gcp_workspace import TODAY, FakeBackend
    facts = gcp_costs.athena_facts(FakeBackend({"gcp": "gcp_cost"}), "mtd", TODAY)
    seen = []

    def answer(route):
        request = route.request
        path = request.url.split("://", 1)[1].split("/", 1)[1].split("?")[0]
        seen.append((path, request.headers.get("x-costlens-cloud")))
        if request.headers.get("x-costlens-cloud") != "gcp":
            return route.continue_()
        body = {"api/status": GCP_STATUS, "api/dimensions": {"service": [], "account": [], "region": [], "usage_type": [], "line_item_type": [], "operation": [], "tags": {}},
                "api/dashboards": {"dashboards": [], "boards": []}, "api/conversations": {"conversations": []}}.get(path)
        if path == "api/gcp":
            body = gcp_costs.report(facts, "mtd", TODAY)
        if body is None:
            return route.fulfill(status=404, content_type="application/json", body=json.dumps({"error": "This is not available for Google Cloud yet."}))
        route.fulfill(status=200, content_type="application/json", body=json.dumps(body))
    page.route("**/api/**", answer)
    page.goto(app_url)
    page.wait_for_load_state("networkidle")
    open_workspace(page, "GCP")
    page.wait_for_load_state("networkidle")
    assert page.locator("#view-chat").is_visible() and page.locator("#question").get_attribute("placeholder") == "Ask about your Google Cloud costs…"
    assert page.locator("#starterSuggestions").get_by_text("Cost by project this month").is_visible()  # the data starts this month
    assert {"Project", "Location", "SKU"} <= set(page.evaluate("window.CostLensUI.groupOptions(false).map(o => o[1])"))
    page.evaluate("window.CostLens.showView('gcp')")
    gcp = page.locator("#gcpPage")
    gcp.get_by_text("Credits", exact=True).first.wait_for()
    text = gcp.inner_text()
    assert "₹800.00" in text and "₹200.00" in text and "Free trial and free tier" in text and "after credits" in text
    assert "web-1" in text and "My Shop" in text
    assert "Projects" in page.locator("#dataCard").inner_text() and "Billing export" in page.locator("#dataCard").inner_text()
    page.evaluate("window.CostLens.showView('workqueue')")  # every Azure page is built for Google Cloud; this AWS one is not
    page.locator("#soonPage", has_text="Coming for Google Cloud").wait_for()
    assert page.locator("#view-workqueue").is_hidden()
    called = {p for p, cloud in seen if cloud == "gcp"}
    from costlens.server import gcp_path
    assert all(gcp_path("/" + p) for p in called), called  # only the pages built for GCP are asked for
    for width in (1440, 390):
        page.set_viewport_size({"width": width, "height": 900})
        page.evaluate("window.CostLens.showView('gcp')")
        gcp.get_by_text("Credits", exact=True).first.wait_for()
        page.screenshot(path=f"/tmp/gcp-{width}.png", full_page=False)


def test_gcp_optimize_shows_google_findings_in_the_bill_currency(page, app_url):  # noqa: F811
    from costlens.query import gcp_optimize, optimize_lake
    from tests.test_gcp_optimize import BILLED, TODAY, Bill
    from tests.test_gcp_visualize import inventory
    from tests.test_gcp_workspace import PROJECT
    doc = {**inventory(), "project": PROJECT}
    report = gcp_optimize.Report(Bill(BILLED).b, None, "Google's recommendations have not been read yet.", today=TODAY, inventory=doc).build()

    def answer(route):
        request = route.request
        path = request.url.split("://", 1)[1].split("/", 1)[1].split("?")[0]
        if request.headers.get("x-costlens-cloud") != "gcp":
            return route.continue_()
        body = {"api/status": GCP_STATUS, "api/dimensions": {"service": [], "account": [], "region": [], "usage_type": [], "line_item_type": [], "operation": [], "tags": {}},
                "api/dashboards": {"dashboards": [], "boards": []}, "api/conversations": {"conversations": []}, "api/virtual-tags": {"tags": [], "fields": [], "operators": []},
                "api/recommendations/reviews": {"reviews": {}, "outcomes": {}, "investigation_available": False},
                "api/recommendations/safety": {"verdicts": {}}}.get(path)
        if path == "api/optimize":
            body = optimize_lake.view(report, "overview")
        if body is None:
            return route.fulfill(status=404, content_type="application/json", body=json.dumps({"error": "This is not available for Google Cloud yet."}))
        route.fulfill(status=200, content_type="application/json", body=json.dumps(body))
    page.route("**/api/**", answer)
    page.goto(app_url)
    page.wait_for_load_state("networkidle")
    open_workspace(page, "GCP")
    page.wait_for_load_state("networkidle")
    page.evaluate("window.CostLens.showView('optimize')")
    opt = page.locator("#optimizePage")
    opt.get_by_text("You could save").first.wait_for()
    text = opt.inner_text()
    assert "₹64.00" in text and "Google Cloud" in text and "Persistent disk attached to no VM" in text
    assert "AWS" not in text.replace("AWS-native", "") and "Azure" not in text and "Savings Plan" not in text
    for width in (1440, 390):
        page.set_viewport_size({"width": width, "height": 900})
        assert page.evaluate("document.documentElement.scrollWidth") <= width


def test_gcp_commitments_show_what_is_held_and_the_purchase_form(page, app_url):  # noqa: F811
    from costlens.query import gcp_commitments as gc
    from tests.test_gcp_commitments import TODAY, bill, held_doc
    b, _ = bill()
    pages = {name: gc.page(b, held_doc(), None, name, gc.validate(name, {}), TODAY) for name in gc.PAGES if name != "cud_analyzer"}  # tests/test_commitment_analyzer.py
    purchases = {"enabled": True, "configured": True, "can_buy": True, "limit_vcpu": None, "projects": ["central-diode-518611-f5"],
                 "plans": {"TWELVE_MONTH": "1 year", "THIRTY_SIX_MONTH": "3 years"}, "types": {"GENERAL_PURPOSE_E2": "E2"}, "purchases": [], "setup": ""}

    def answer(route):
        request = route.request
        path = request.url.split("://", 1)[1].split("/", 1)[1].split("?")[0]
        if request.headers.get("x-costlens-cloud") != "gcp":
            return route.continue_()
        body = {"api/status": GCP_STATUS, "api/dimensions": {"service": [], "account": [], "region": [], "usage_type": [], "line_item_type": [], "operation": [], "tags": {}},
                "api/dashboards": {"dashboards": [], "boards": []}, "api/conversations": {"conversations": []}, "api/commitments/purchases": purchases}.get(path)
        if path == "api/commitments":
            body = pages[request.url.split("page=", 1)[1].split("&")[0]]
        if body is None:
            return route.fulfill(status=404, content_type="application/json", body=json.dumps({"error": "This is not available for Google Cloud yet."}))
        route.fulfill(status=200, content_type="application/json", body=json.dumps(body))
    page.route("**/api/**", answer)
    page.goto(app_url)
    page.wait_for_load_state("networkidle")
    open_workspace(page, "GCP")
    page.wait_for_load_state("networkidle")
    page.evaluate("window.CostLens.showView('commitments')")
    cm = page.locator("#commitmentsPage")
    cm.get_by_text("Committed use discounts", exact=True).wait_for()
    text = cm.inner_text()
    assert "40.0%" in text and "₹250.00" in text and "Savings plan" not in text and "Azure" not in text
    cm.get_by_role("button", name="Purchase commitments").click()
    cm.get_by_role("button", name="Review the order").wait_for()
    assert "Buy in the Google Cloud console instead" in cm.inner_text()
    for width in (1440, 390):
        page.set_viewport_size({"width": width, "height": 900})
        assert page.evaluate("document.documentElement.scrollWidth") <= width


def test_the_ai_workspace_shows_sample_data_behind_its_switch_and_leaves_it(page, app_url):  # noqa: F811
    page.goto(app_url)
    page.wait_for_load_state("networkidle")
    page.locator("#workspaceCrumb").click()
    page.locator("#homePage .ws-card[data-workspace='ai']").click()
    page.locator("#aiWorkspacePage", has_text="No AI provider is connected yet").wait_for()
    assert page.locator(".aip-sample").count() == 0
    page.get_by_role("button", name="Look at sample data").click()
    page.locator(".aip-sample", has_text="Sample data").wait_for()
    page.locator("#aiWorkspacePage", has_text="Every source").wait_for()
    assert "Use over eight weeks" in page.locator("#aiWorkspacePage").inner_text()
    page.evaluate("window.CostLensWorkspaces.aiTab('optimize')")
    page.locator("#aiWorkspacePage", has_text="seats nobody used in 30 days").wait_for()
    assert page.locator(".aip-sample").is_visible()
    page.evaluate("window.CostLensWorkspaces.aiTab('connect')")  # connecting is about the real organisation: no sample bar there
    page.locator("#aiWorkspacePage", has_text="Not ready to connect?").wait_for()
    assert page.locator(".aip-sample").count() == 0
    page.evaluate("window.CostLensWorkspaces.aiTab('overview')")
    page.get_by_role("button", name="Leave sample data").click()
    page.locator("#aiWorkspacePage", has_text="No AI provider is connected yet").wait_for()
    assert page.locator(".aip-sample").count() == 0


def test_the_saas_workspace_shows_sample_data_by_meter_and_leaves_it(page, app_url):  # noqa: F811
    page.goto(app_url)
    page.wait_for_load_state("networkidle")
    page.locator("#workspaceCrumb").click()
    page.locator("#homePage .ws-card[data-workspace='saas']").click()
    page.locator("#saasWorkspacePage", has_text="No SaaS vendor is connected yet").wait_for()
    page.get_by_role("button", name="Look at sample data").click()
    page.locator("#saasSampleBar .aip-sample", has_text="Sample data").wait_for()
    page.locator("#saasWorkspacePage", has_text="Meters across vendors").wait_for()
    page.evaluate("window.CostLensWorkspaces.saasTab('meters')")
    page.locator("#saasWorkspacePage", has_text="Data transfer in every vendor").wait_for()
    page.evaluate("window.CostLensWorkspaces.saasTab('elastic')")
    page.locator("#saasWorkspacePage", has_text="Data inter-node").wait_for()
    page.evaluate("window.CostLensWorkspaces.saasTab('connect')")
    page.locator("#saasWorkspacePage", has_text="costlens/saas/snowflake").wait_for()
    assert page.locator("#saasSampleBar .aip-sample").count() == 0
    page.evaluate("window.CostLensWorkspaces.saasTab('overview')")
    page.get_by_role("button", name="Leave sample data").click()
    page.locator("#saasWorkspacePage", has_text="No SaaS vendor is connected yet").wait_for()
