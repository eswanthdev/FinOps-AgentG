"""The AWS / Azure switch: each cloud is its own workspace with the same menu, Azure showing only the pages that work on Azure data."""
import json
import os

from costlens.query import azure_costs as az
from costlens.query.virtual_tags import AZURE_FIELDS, OPERATORS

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
        if path == "api/azure":
            body = az.report(facts(), request.url.split("period=")[1], TODAY)
        if body is None:
            return route.fulfill(status=503, content_type="application/json", body=json.dumps({"error": "Not stubbed in this test"}))
        route.fulfill(status=200, content_type="application/json", body=json.dumps(body))
    page.route("**/api/**", answer)


def test_without_an_azure_export_the_azure_workspace_says_how_to_connect(page, app_url):  # noqa: F811
    page.goto(app_url)
    page.wait_for_load_state("networkidle")
    switch = page.locator("#cloudSwitch")
    assert switch.get_by_role("button", name="AWS").get_attribute("aria-pressed") == "true"
    switch.get_by_role("button", name="Azure").click()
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
    page.get_by_role("button", name="Back to AWS").click()
    page.locator("#view-chat").wait_for()
    page.wait_for_load_state("networkidle")
    assert page.locator(".nav-item[data-view='optimize']").is_visible()
    assert switch.get_by_role("button", name="AWS").get_attribute("aria-pressed") == "true"


def test_the_azure_workspace_has_the_aws_menu_with_the_pages_built_for_azure(page, app_url):  # noqa: F811
    seen = []
    serve_azure(page, seen)
    page.goto(app_url)
    page.wait_for_load_state("networkidle")
    page.locator("#cloudSwitch").get_by_role("button", name="Azure").click()
    page.wait_for_load_state("networkidle")
    assert page.locator("#question").get_attribute("placeholder") == "Ask about your Azure costs…"
    assert page.locator(".nav-item[data-view]:visible").all_inner_texts() == ["Visualize", "Conversations", "Reports", "Memory", "Saved dashboards", "Data & coverage"]
    assert page.locator("#visualizeTabs .section-tab:visible").all_inner_texts() == ["Ask", "Business groups", "Overview"]
    assert page.locator("#starterSuggestions").get_by_text("Cost by resource group this month").is_visible()  # the data starts this month
    assert {"Subscription", "Location", "Resource group", "Meter"} <= set(page.evaluate("window.CostLensUI.groupOptions(false).map(o => o[1])"))
    card = page.locator("#dataCard").inner_text()
    assert "Subscriptions" in card and "Cost export" in card and "Loaded" in card
    page.evaluate("window.CostLens.showView('optimize')")
    assert page.locator("#view-optimize").is_hidden() and page.locator("#view-chat").is_visible()

    page.locator("#visualizeTabs").get_by_role("button", name="Overview").click()
    page.locator("#azurePage").get_by_text("₹1,000.00").first.wait_for()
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
    assert {"/api/status", "/api/dimensions", "/api/azure"} <= set(azure_calls)
    assert not any(p.startswith(("/api/optimize", "/api/govern", "/api/anomalies", "/api/budgets")) for p in azure_calls)  # no AWS module is asked

    seen.clear()
    page.locator("#cloudSwitch").get_by_role("button", name="AWS").click()
    page.wait_for_load_state("networkidle")
    assert page.locator(".nav-item[data-view='optimize']").is_visible() and page.locator("#question").get_attribute("placeholder") == "Ask about your AWS costs…"
    assert seen and all(cloud == "aws" for _, cloud in seen)
