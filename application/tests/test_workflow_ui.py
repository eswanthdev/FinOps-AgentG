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


def test_govern_has_no_continuous_policies_or_change_previews_buttons(page):
    """Removed on 29 December 2026: policies are written on Govern's Policies tab and code is checked on its Code tab."""
    page.locator('[data-view="govern"]').click()
    page.wait_for_function("document.getElementById('governPage') && document.getElementById('governPage').innerText.trim().length > 0")
    page.wait_for_timeout(800)
    for name in ("Continuous policies", "Change previews"):
        assert page.get_by_role("button", name=name, exact=True).count() == 0
    assert not page.errors
