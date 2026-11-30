from tests.test_ui import app_url, browser, page, expect, pytestmark
from costlens.store import connect, transaction
from costlens.workflow import resources
from costlens.workflow.access import AccessContext


def test_select_service_review_evidence_and_create_action(page, demo_db_path):
    conn=connect(demo_db_path)
    with transaction(conn):
        resources.record(conn,AccessContext("test",role="administrator",unrestricted=True),
                         dict(account_id="123456789012",region="eu-central-1",resource_id="fs-demo-review",
                              service="efs",source="Synthetic browser test",synthetic=True,observed_at="2026-11-23T10:00:00Z",
                              team="platform",facts={"lifecycle_policy_count":0}))
    conn.close()
    page.locator('[data-view="optimize"]').click()
    page.get_by_label("Optimization service",exact=True).select_option("AmazonEFS")
    finding=page.locator('[data-coverage-finding]')
    expect(finding).to_have_count(1)
    finding.locator("summary").first.click()
    expect(finding).to_contain_text("Synthetic evidence")
    expect(finding).to_contain_text("Savings not estimated")
    finding.get_by_role("button",name="Create action",exact=True).click()
    expect(page.locator("#toast")).to_have_text("Action saved in the work queue.")
    response=page.request.get(page.url.rstrip("/")+"/api/workflow/actions").json()
    assert any(r["resource_id"] == "fs-demo-review" and r["source"] == "optimization" and r["estimate_nanos"] is None for r in response["records"])
    page.get_by_label("Optimization service",exact=True).select_option("AmazonMSK")
    expect(page.locator('[data-service-coverage="AmazonMSK"]')).to_contain_text("No additional resource recommendations")
    assert not page.errors


def test_all_services_and_mobile_missing_evidence_are_usable(page, tmp_path):
    page.set_viewport_size({"width":390,"height":844})
    page.get_by_role("button",name="Open navigation",exact=True).click()
    page.locator('[data-view="optimize"]').click()
    picker=page.get_by_label("Optimization service",exact=True)
    expect(picker.locator("option")).to_have_count(37)
    picker.select_option("AmazonKinesisFirehose")
    coverage=page.locator('[data-service-coverage="AmazonKinesisFirehose"]')
    expect(coverage).to_contain_text("No additional resource recommendations")
    coverage.get_by_text("Checks and evidence coverage",exact=False).click()
    coverage.locator('[data-check="firehose.delivery"] > summary').click()
    expect(coverage).to_contain_text("Required evidence")
    assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
    page.screenshot(path=str(tmp_path/"optimization-mobile.png"),full_page=True)
    assert not page.errors
