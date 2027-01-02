"""Browser acceptance for the internal action workflow and supporting views."""
from costlens.store import connect, transaction
from costlens.workflow import storage
from tests.test_ui import app_url, browser, page, pytestmark


def add_recommendation(db):
    conn = connect(db)
    with transaction(conn):
        storage.put(conn, "finding", "finding-1", dict(account_id="111111111111", team="", title="Rightsize i-1", service="ec2", region="us-east-1",
                    resource_id="i-1", savings_nanos=None, counted=False, action="Rightsize", action_plan="Review and resize."), "test")
    conn.close()


def test_choosing_opportunities_without_any_says_where_they_come_from(page):
    page.evaluate("window.CostLensUI.showView('workqueue')")
    page.get_by_role("button", name="Browse opportunities", exact=True).click()
    page.get_by_role("heading", name="No opportunities yet", exact=True).wait_for()
    assert not page.errors


def test_choosing_opportunities_shows_why_it_failed(page):
    page.route("**/api/workflow/findings", lambda route: route.fulfill(status=503, content_type="application/json", body='{"error":"Evidence is unavailable"}'))
    page.evaluate("window.CostLensUI.showView('workqueue')")
    page.get_by_role("button", name="Browse opportunities", exact=True).click()
    page.locator("#workPage .notice.error", has_text="Evidence is unavailable").wait_for()


def test_actions_create_assign_review_and_mobile(page, tmp_path):
    add_recommendation(str(tmp_path / "ui.sqlite"))
    page.evaluate("window.CostLensUI.showView('workqueue')")
    page.get_by_role("button", name="Browse opportunities", exact=True).wait_for()
    page.get_by_role("button", name="Browse opportunities", exact=True).click()
    page.get_by_role("button", name="Create action", exact=True).first.wait_for()
    page.get_by_role("button", name="Create action", exact=True).first.click()
    page.get_by_text("Action created", exact=True).wait_for()
    page.evaluate("window.CostLensUI.showView('workqueue')")
    page.locator("#workPage .wf-link").first.wait_for()
    page.locator("#workPage .wf-link").first.click()
    page.get_by_label("Owner", exact=True).fill("platform-owner")
    page.get_by_label("Workflow status", exact=True).select_option("in_review")
    page.get_by_role("button", name="Save changes", exact=True).click()
    page.get_by_role("button", name="Work queue", exact=True).wait_for()
    page.get_by_role("button", name="Work queue", exact=True).click()
    page.get_by_text("platform-owner / Unallocated", exact=True).wait_for()
    page.screenshot(path=str(tmp_path/"actions-desktop.png"), full_page=True)
    page.set_viewport_size({"width": 390, "height": 844})
    page.screenshot(path=str(tmp_path/"actions-mobile.png"), full_page=True)
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth + 1")
    assert not page.errors


def test_continuous_policy_preview_and_activation(page):
    page.evaluate("window.CostLensUI.showView('workqueue')")
    page.get_by_role("button", name="Refresh evidence", exact=True).click()
    page.locator('[data-view="govern"]').click()
    page.get_by_role("button", name="Continuous policies", exact=True).wait_for()
    page.get_by_role("button", name="Continuous policies", exact=True).click()
    page.get_by_label("Describe the guardrail", exact=True).fill("mark all gp2 volumes as non-compliant")
    page.get_by_role("button", name="Preview affected resources", exact=True).click()
    page.get_by_text("Required evidence: volume_type", exact=True).wait_for()
    page.get_by_role("button", name="Activate policy", exact=True).click()
    page.get_by_role("heading", name="Resource results", exact=True).wait_for()
    assert not page.errors


def test_change_preview_rejects_unknown_prices_without_fabricating(page):
    page.locator('[data-view="govern"]').click()
    page.get_by_role("button", name="Change previews", exact=True).wait_for()
    page.get_by_role("button", name="Change previews", exact=True).click()
    page.get_by_label("AWS account", exact=True).fill("111111111111")
    page.get_by_label("Terraform plan JSON", exact=True).set_input_files({"name": "plan.json", "mimeType": "application/json", "buffer":
        b'{"format_version":"1.2","resource_changes":[{"type":"aws_instance","change":{"actions":["create"],"before":null,"after":{"instance_type":"t3.small","user_data":"DO_NOT_RETAIN"}}}]}'} )
    page.get_by_role("button", name="Review plan", exact=True).click()
    page.get_by_role("heading", name="Review result", exact=True).wait_for()
    assert "DO_NOT_RETAIN" not in page.locator("#workflowPage").inner_text()
    assert "No unique dated quote" in page.locator("#workflowPage").inner_text()
    assert not page.errors
