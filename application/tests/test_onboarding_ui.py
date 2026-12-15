"""Browser acceptance: saved setup, actionable failures, readiness and mobile."""
import json

from tests.test_ui import app_url, browser, page, pytestmark
from tests.test_onboarding import config


def test_wizard_saves_real_configuration_and_queues_validation(page):
    page.get_by_role("button",name="AWS onboarding",exact=True).click()
    assert page.locator("#topbarTitle").inner_text()=="AWS onboarding"
    page.get_by_label("Deployment AWS account ID",exact=True).fill("123456789012")
    page.get_by_label("Expected billing account IDs",exact=True).fill("123456789012")
    page.get_by_label("Athena workgroup",exact=True).fill("costlens")
    page.get_by_label("Athena database",exact=True).fill("billing")
    page.get_by_label("CUR table",exact=True).fill("cur")
    page.get_by_label("CUR table S3 location",exact=True).fill("s3://customer-exports/cur/data/")
    page.get_by_label("Athena results S3 prefix",exact=True).fill("s3://app-results/queries/")
    page.get_by_role("button",name="Continue to exports",exact=True).click()
    page.get_by_label("S3 bucket 1",exact=True).fill("customer-exports")
    page.get_by_role("button",name="Save connection",exact=True).click()
    page.get_by_role("heading",name="Validate AWS access and exports",exact=True).wait_for()
    assert page.get_by_role("button",name="Finish onboarding",exact=True).is_disabled()
    assert page.locator(".ob-modules span").count()==6
    assert page.locator("#onboardingShell input[type=checkbox]").count()==0
    page.get_by_role("button",name="Run validation",exact=True).click()
    page.get_by_text("Validating",exact=True).wait_for()
    page.reload()
    page.get_by_role("button",name="AWS onboarding",exact=True).click()
    page.get_by_text("Validating",exact=True).wait_for()
    assert not page.errors


def test_validation_failures_ready_gate_and_mobile(page,tmp_path):
    row=dict(version=2,status="needs_attention",config=config(),checks=[dict(name="Export: customer-cur",status="failed",message="Access denied.",remedy="Check the export bucket policy and KMS key.")])
    posts=[]
    def route(request):
        nonlocal row
        if request.request.method=="POST":
            posts.append(request.request.post_data_json)
            if request.request.url.endswith("/validate"):
                row={**row,"version":3,"status":"validated","checks":[dict(name="AWS identity",status="passed",message="Account verified.")]}
            elif request.request.url.endswith("/finish"):
                row={**row,"version":4,"status":"ready"}
        request.fulfill(status=200,content_type="application/json",body=json.dumps(row))
    page.route("**/api/workflow/onboarding**",route)
    page.get_by_role("button",name="AWS onboarding",exact=True).click()
    page.get_by_text("Check the export bucket policy and KMS key.",exact=True).wait_for()
    assert page.get_by_role("button",name="Finish onboarding",exact=True).is_disabled()
    page.get_by_role("button",name="Run validation",exact=True).click()
    page.get_by_text("Checks passed",exact=True).wait_for()
    page.screenshot(path=str(tmp_path/"onboarding-desktop.png"),full_page=True,animations="disabled")
    page.get_by_role("button",name="Finish onboarding",exact=True).click()
    page.get_by_role("heading",name="Connection ready",exact=True).wait_for()
    assert posts[-1]["version"]==3
    assert all("request_key" in p for p in posts)
    page.set_viewport_size({"width":390,"height":844})
    page.screenshot(path=str(tmp_path/"onboarding-mobile.png"),full_page=True,animations="disabled")
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth + 1")
    assert page.evaluate("[...document.querySelectorAll('#onboardingShell, #onboardingShell p, #onboardingShell button')].every(e => e.scrollWidth <= e.clientWidth + 1 && e.getBoundingClientRect().right <= innerWidth + 1)")
    assert not page.errors


def test_unauthorized_wizard_shows_permission_explanation(page):
    page.route("**/api/workflow/onboarding",lambda route:route.fulfill(status=403,content_type="application/json",body='{"error":"AWS onboarding requires an installation administrator with all-account access."}'))
    page.get_by_role("button",name="AWS onboarding",exact=True).click()
    page.get_by_role("alert").filter(has_text="installation administrator").wait_for()
    assert page.get_by_role("button",name="Finish onboarding",exact=True).count()==0
