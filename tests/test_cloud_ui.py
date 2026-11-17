"""Browser checks against a fake cloud transport; no paid AWS/model calls."""
import os
import threading

import pytest

from costlens.server import serve
from tests.test_cloud_app import cloud_client

pw=pytest.importorskip("playwright.sync_api")
CHROME=os.environ.get("COSTLENS_CHROME")
pytestmark=pytest.mark.skipif(not CHROME,reason="set COSTLENS_CHROME")


@pytest.fixture
def cloud_page(tmp_path,cloud_client):
    httpd=serve(str(tmp_path/"ui-state.sqlite"),"127.0.0.1",0)
    threading.Thread(target=httpd.serve_forever,daemon=True).start()
    with pw.sync_playwright() as runtime:
        browser=runtime.chromium.launch(executable_path=CHROME,args=["--no-sandbox"])
        page=browser.new_page(viewport={"width":1400,"height":950})
        errors=[]
        page.on("pageerror",lambda error:errors.append(str(error)))
        page.goto(f"http://127.0.0.1:{httpd.server_address[1]}")
        page.wait_for_selector(".data-card .dc-head")
        yield page,cloud_client,errors
        browser.close()
    httpd.shutdown();httpd.server_close()


def send(page):
    page.fill("#question","Show October cost")
    page.press("#question","Enter")
    page.get_by_text("Synthetic cost is $3.00.",exact=True).wait_for()
    page.locator(".card-title").filter(has_text="Unblended cost").wait_for()


def test_cloud_chat_renders_chart_and_pinned_dashboard(cloud_page,tmp_path):
    page,requests,errors=cloud_page
    assert page.locator("#modePill").inner_text()=="AI-assisted · Cloud"
    assert page.locator("#dataPill").is_visible()
    send(page)
    assert page.locator(".kpi-value").filter(has_text="$3.00").is_visible()
    page.get_by_role("button",name="Pin",exact=True).click()
    page.locator('[data-view="dashboards"]').click()
    page.locator("#pinGrid .card-title").filter(has_text="Unblended cost").wait_for()
    page.locator("#pinGrid .kpi-value").filter(has_text="$3.00").wait_for()
    assert len([operation for operation,_ in requests if operation=="query"])>=2
    page.screenshot(path=str(tmp_path/"cloud-dashboard.png"),full_page=True)
    assert not errors


def test_cloud_report_refreshes_against_cloud_data(cloud_page):
    page,requests,errors=cloud_page
    send(page)
    page.get_by_role("button",name="Save as report",exact=True).click()
    page.locator('[data-view="reports"]').click()
    page.locator('#reportsPage button').filter(has_text="Open").click()
    page.get_by_text("Saved answer, with current figures recalculated from CUR.",exact=True).wait_for()
    assert any(operation=="query" for operation,_ in requests)
    assert not errors


def test_cloud_sources_and_unsupported_modules_are_clear(cloud_page,tmp_path):
    page,requests,errors=cloud_page
    assert page.locator('[data-view="govern"]').is_enabled()
    assert page.locator('[data-view="budgets"]').is_enabled()
    page.locator('[data-view="optimize"]').click()
    page.get_by_role("heading",name="Optimize",exact=True).wait_for()
    page.get_by_text("Monthly savings estimate",exact=True).wait_for()
    assert page.locator(".opt-totals").get_by_text("$3,272.06",exact=True).is_visible()
    page.get_by_role("tab",name="Plan ready").click()
    page.locator("tr[data-opportunity]").first.click()
    assert page.locator(".opt-detail:visible").get_by_role("heading",name="Evidence",exact=True).is_visible()
    assert page.locator(".opt-detail:visible").get_by_role("heading",name="Calculation",exact=True).is_visible()
    assert page.get_by_role("button",name="Accept for planning",exact=True).count()==0
    page.screenshot(path=str(tmp_path/"optimize-restored.png"),full_page=True)
    page.locator('[data-view="data"]').click()
    page.get_by_text("The connection is live. Every account, resource and amount in the S3 datasets is synthetic.",exact=True).wait_for()
    assert "scope" in page.locator("#dataPage").inner_text().lower()
    assert not errors


def test_cloud_governance_page_has_evidence_and_no_write_controls(cloud_page, tmp_path):
    page, requests, errors = cloud_page
    page.locator('[data-view="govern"]').click()
    page.get_by_role("heading", name="Govern", exact=True).wait_for()
    page.get_by_role("tab", name="Resources", exact=True).wait_for()
    page.get_by_label("Service", exact=True).select_option("EBS")
    assert "vol-stg-pool" in page.locator(".gov-table").inner_text()
    page.screenshot(path=str(tmp_path/"govern-resources-desktop.png"), full_page=True)
    page.set_viewport_size({"width":390,"height":844})
    page.wait_for_function("() => document.querySelector('.sidebar').getBoundingClientRect().right <= 0")
    assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth + 1")
    page.screenshot(path=str(tmp_path/"govern-resources-mobile.png"), full_page=True)
    page.set_viewport_size({"width":1400,"height":950})
    page.get_by_role("tab", name="Violations", exact=False).click()
    assert page.locator('[data-violation]').count() > 0
    assert page.get_by_text("Add an exception", exact=True).count() == 0
    page.get_by_role("tab", name="Guardrail drafts", exact=False).click()
    page.locator(".gov-draft > summary").first.click()
    page.locator('[data-guardrail]').first.wait_for()
    assert page.locator('[data-guardrail]').count() > 0
    assert page.get_by_role("button", name="Copy JSON", exact=True).count() > 0
    assert page.get_by_role("button", name="Send for review", exact=True).count() == 0
    page.get_by_role("tab", name="Policies", exact=False).click()
    page.locator('[data-policy]').first.wait_for()
    assert page.locator('[data-policy]').count() == 3
    assert page.get_by_role("button", name="Turn off", exact=True).count() == 0
    page.screenshot(path=str(tmp_path/"cloud-governance.png"), full_page=True)
    assert not errors


def test_optimize_service_tabs_filter_recommendations_and_phases(cloud_page,tmp_path):
    page,requests,errors=cloud_page
    page.locator('[data-view="optimize"]').click()
    services=page.get_by_role("tablist",name="Services",exact=True)
    services.get_by_role("tab",name="RDS").click()
    page.get_by_text("Monthly savings estimate · RDS",exact=True).wait_for()
    assert page.locator("tr[data-opportunity]").count()==1
    assert "RDS" in page.locator("tr[data-opportunity]").inner_text() or "db-checkout-prod" in page.locator("tr[data-opportunity]").inner_text()
    services.get_by_role("tab",name="S3",exact=False).click()
    page.get_by_text("No S3 recommendations in this snapshot.",exact=True).wait_for()
    assert page.locator("tr[data-opportunity]").count()==0
    services.get_by_role("tab",name="EC2").click()
    page.get_by_text("Monthly savings estimate · EC2",exact=True).wait_for()
    page.get_by_role("tablist",name="Recommendation phases").get_by_role("tab",name="Plan ready").click()
    page.get_by_text("Monthly savings estimate · EC2",exact=True).wait_for()
    assert page.locator("tr[data-opportunity]").count()>0
    services.get_by_role("tab",name="All services").click()
    page.get_by_text("Monthly savings estimate",exact=True).wait_for()
    assert page.locator("tr[data-opportunity]").count()==26
    page.screenshot(path=str(tmp_path/"service-tabs.png"),full_page=True)
    assert not errors


def test_author_gp2_rule_in_govern(cloud_page):
    page, _, errors = cloud_page
    page.locator('[data-view="govern"]').click()
    page.get_by_role("button", name="New guardrail").click()
    page.get_by_label("Guardrail in plain English").fill("mark all gp2 volumes as non-compliant")
    page.get_by_role("button", name="Save guardrail").click()
    page.get_by_text("vol-stg-pool · Non-compliant", exact=True).wait_for()
    page.reload()
    page.locator('[data-view="govern"]').click()
    page.get_by_role("tab", name="Policies", exact=True).click()
    page.locator(".gov-rule > summary").filter(has_text="mark all gp2 volumes").click()
    page.get_by_text("vol-stg-pool · Non-compliant", exact=True).wait_for()
    assert not errors


def test_native_anomalies_setup_and_usage_breakdown(cloud_page, monkeypatch, tmp_path):
    from costlens import aws_anomalies
    from tests.test_aws_anomalies import AWS, ACCOUNT
    monkeypatch.setattr(aws_anomalies, "backend", lambda: aws_anomalies.AWSAnomalies(AWS(), ACCOUNT))
    page, _, errors = cloud_page
    page.locator('[data-view="anomalies"]').click()
    page.get_by_text("AWS Cost Anomaly Detection · Account " + ACCOUNT, exact=True).wait_for()
    page.get_by_text("DataTransfer", exact=True).wait_for()
    page.get_by_role("tab", name="Cost monitors", exact=True).click()
    page.get_by_text("Create cost monitor", exact=True).click()
    page.get_by_label("Monitor name", exact=True).first.fill("Service monitor")
    page.get_by_role("button", name="Save in AWS", exact=True).first.click()
    page.get_by_text("This configuration already exists in AWS.", exact=True).wait_for()
    page.get_by_role("tab", name="Alert subscriptions", exact=True).click()
    page.get_by_text("Create alert subscription", exact=True).click()
    page.get_by_label("Subscription name", exact=True).fill("Daily")
    page.get_by_label("Recipients", exact=True).fill("test@example.com")
    page.get_by_label("Absolute impact in USD", exact=True).fill("10")
    page.get_by_label("AWS services", exact=True).check()
    page.get_by_role("button", name="Save in AWS", exact=True).click()
    page.get_by_text("Saved in AWS.", exact=True).wait_for()
    page.screenshot(path=str(tmp_path/"aws-anomalies.png"), full_page=True)
    assert not errors


def test_native_budget_management_and_forecast(cloud_page, monkeypatch, tmp_path):
    from costlens import aws_budgets
    from tests.test_aws_budgets import api
    backend = api()
    monkeypatch.setattr(aws_budgets, "backend", lambda:backend)
    page, _, errors = cloud_page
    page.locator('[data-view="budgets"]').click()
    page.get_by_text("Existing", exact=True).wait_for()
    page.get_by_role("button", name="Manage budget", exact=True).click()
    page.get_by_label("New limit for Existing", exact=True).fill("70")
    page.get_by_role("button", name="Update limit", exact=True).click()
    page.get_by_text("70 USD", exact=True).wait_for()
    assert backend.client.budgets["Existing"]["BudgetLimit"]["Amount"] == "70"
    page.get_by_role("tab", name="Forecasting", exact=True).click()
    page.get_by_role("button", name="Get AWS forecast", exact=True).click()
    page.get_by_text("AWS forecast · 20 USD", exact=True).wait_for()
    assert page.get_by_role("columnheader", name="80% lower bound").is_visible()
    page.screenshot(path=str(tmp_path/"native-budget-forecast.png"), full_page=True)
    assert not errors


def test_advanced_budget_plan_scope_and_recipients(cloud_page, monkeypatch, tmp_path):
    from tests.test_aws_budgets import api
    backend = api()
    monkeypatch.setattr('costlens.aws_budgets.backend', lambda: backend)
    page, _, errors = cloud_page
    page.locator('[data-view="budgets"]').click()
    page.get_by_role('button', name='Manage budget', exact=True).click()
    page.get_by_text('Advanced settings', exact=True).click()
    editor = page.locator('.aws-budget-detail .aws-advanced-budget')
    editor.get_by_label('Change limit settings', exact=True).check()
    editor.get_by_label('Budget limit method', exact=True).select_option('PLANNED')
    fields = editor.locator('.aws-plan-grid input')
    assert fields.count() == 12
    fields.first.fill('125')
    editor.get_by_role('button', name='Save advanced settings', exact=True).click()
    page.get_by_role('button', name='Manage budget', exact=True).wait_for()
    page.get_by_text('Advanced settings', exact=True).wait_for(state='hidden')
    saved = backend.client.budgets['Existing']
    assert len(saved['PlannedBudgetLimits']) == 12 and 'BudgetLimit' not in saved
    assert saved['CostFilters'] == {'Service': ['Amazon Simple Storage Service']}
    assert saved['CostTypes'] == {'UseAmortized': True}
    page.get_by_role('button', name='Manage budget', exact=True).click()
    page.get_by_text('Advanced settings', exact=True).click()
    editor.get_by_label('Change scope filters', exact=True).check()
    assert editor.get_by_label('Filter values', exact=True).input_value() == 'Amazon Simple Storage Service'
    page.screenshot(path=str(tmp_path/'advanced-budget-desktop.png'), full_page=True)
    page.set_viewport_size({'width': 390, 'height': 844})
    page.locator('.sidebar').evaluate("node => Promise.all(node.getAnimations().map(a => a.finished))")
    editor.get_by_label('Budget limit method', exact=True).scroll_into_view_if_needed()
    page.screenshot(path=str(tmp_path/'advanced-budget-mobile.png'), full_page=True)
    assert page.evaluate('document.documentElement.scrollWidth <= window.innerWidth')
    assert not errors


def test_create_advanced_commitment_and_edit_recipient(cloud_page, monkeypatch):
    from tests.test_aws_budgets import api
    backend = api()
    monkeypatch.setattr('costlens.aws_budgets.backend', lambda: backend)
    n = {'NotificationType':'ACTUAL', 'ComparisonOperator':'LESS_THAN', 'Threshold':90, 'ThresholdType':'PERCENTAGE'}
    backend.alert({'name':'Existing', 'action':'create', 'notification':n, 'subscribers':[{'Address':'old@example.com', 'SubscriptionType':'EMAIL'}]})
    def update(**kwargs):
        backend.client.alerts[0]['Subscribers'] = [kwargs['NewSubscriber']]
        return {}
    backend.client.update_subscriber = update
    page, _, errors = cloud_page
    page.locator('[data-view="budgets"]').click()
    page.get_by_text('Create advanced budget', exact=True).click()
    editor = page.locator('.aws-advanced-budget').first
    editor.get_by_label('Advanced budget name', exact=True).fill('Coverage')
    editor.get_by_label('Advanced budget type', exact=True).select_option('SAVINGS_PLANS_COVERAGE')
    editor.get_by_role('button', name='Create advanced budget in AWS').click()
    page.get_by_text('Coverage', exact=True).wait_for()
    assert backend.client.budgets['Coverage']['BudgetLimit'] == {'Amount':'100', 'Unit':'PERCENTAGE'}
    page.get_by_role('button', name='Manage budget', exact=True).first.click()
    page.get_by_text('Manage recipients', exact=True).click()
    recipients = page.locator('.aws-recipient-list')
    recipients.get_by_label('Recipient address', exact=True).first.fill('new@example.com')
    recipients.get_by_role('button', name='Update recipient', exact=True).click()
    page.get_by_text('new@example.com', exact=True).wait_for()
    assert backend.detail('Existing')['alerts'][0]['subscribers'][0]['Address'] == 'new@example.com'
    assert not errors
