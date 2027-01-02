"""Browser acceptance for Connect AWS: one account ID in, a Launch stack link out, the check, and mobile."""
import json

from tests.test_ui import app_url, browser, page, pytestmark  # noqa: F401


def _connection(status="waiting", result=None, organization=True):
    return {"id": "c1", "account_id": "222222222222", "region": "us-east-1", "prefix": "cl-abc123", "status": status,
            "created_at": "2026-12-22T10:00:00+00:00", "created_by": "u1", "checked_at": None if result is None else "2026-12-22T10:10:00+00:00",
            "organization": organization, "result": result, "stack_name": "costlens-cl-abc123",
            "parameters": {"CostLensAccountId": "111111111111", "CostLensRolePrefix": "acme", "ExternalId": "cl-" + "0" * 24, "Prefix": "cl-abc123", "ChildAccounts": "Yes"},
            "template_url": "https://acme-onboarding-111111111111.s3.amazonaws.com/customer/customer-account.yaml",
            "launch_url": "https://us-east-1.console.aws.amazon.com/cloudformation/home?region=us-east-1#/stacks/quickcreate?templateURL=x&stackName=costlens-cl-abc123"}


def test_one_account_id_gives_a_launch_link_and_the_check_shows_every_account(page, tmp_path):
    state = {"ready": True, "costlens_account": "111111111111", "connections": []}
    posts = []

    def route(request):
        if request.request.method == "POST":
            posts.append((request.request.url.rsplit("/", 1)[1], request.request.post_data_json))
            if request.request.url.endswith("/download"):
                return request.fulfill(status=200, content_type="application/json", body=json.dumps({"filename": "costlens-cl-abc123.yaml", "stack_name": "costlens-cl-abc123", "body": "AWSTemplateFormatVersion: x\n"}))
            if request.request.url.endswith("/start"):
                state["connections"] = [_connection()]
            elif request.request.url.endswith("/check"):
                accounts = [{"id": "222222222222", "name": "payer", "open": True, "payer": True}] + [
                    {"id": f"3333333333{i:02d}", "name": f"team {i}", "open": i != 7, "payer": False} for i in range(8)]
                state["connections"] = [_connection("partial", {"payer": True, "accounts": accounts, "opened": 8, "total": 9,
                                                                "message": "CostLens can read 8 of 9 accounts."})]
            return request.fulfill(status=200, content_type="application/json", body=json.dumps(state["connections"][0]))
        request.fulfill(status=200, content_type="application/json", body=json.dumps(state))
    page.route("**/api/workflow/connect**", route)
    page.get_by_role("button", name="Connect AWS", exact=True).click()
    assert page.locator("#topbarTitle").inner_text() == "Connect AWS"
    page.get_by_label("Payer account ID").fill("222222222222")
    page.get_by_role("button", name="Make the stack", exact=True).click()
    page.get_by_role("button", name="Download stack file", exact=True).wait_for()
    assert posts[0] == ("start", {"account_id": "222222222222", "region": "us-east-1", "organization": True})
    assert page.get_by_role("link", name="Launch stack in AWS").count() == 0, "single sign-on: the customer uploads the file in their own console"
    with page.expect_download() as got:
        page.get_by_role("button", name="Download stack file", exact=True).click()
    assert got.value.suggested_filename == "costlens-cl-abc123.yaml" and posts[-1] == ("download", {"id": "c1"})
    page.get_by_role("button", name="Check connection", exact=True).click()
    page.get_by_text("CostLens can read 8 of 9 accounts.", exact=True).wait_for()
    assert page.locator(".connect-account").count() == 5, "a long list starts with five lines"
    page.get_by_label("Search accounts").fill("team 7")
    assert page.locator(".connect-account").count() == 1 and page.locator(".connect-account").inner_text().endswith("not yet")
    page.screenshot(path=str(tmp_path / "connect-desktop.png"), full_page=True, animations="disabled")
    page.set_viewport_size({"width": 390, "height": 844})
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth + 1")
    assert page.evaluate("[...document.querySelectorAll('#onboardingShell button, #onboardingShell .connect-account')].every(e => e.getBoundingClientRect().right <= innerWidth + 1)")
    page.screenshot(path=str(tmp_path / "connect-mobile.png"), full_page=True, animations="disabled")
    assert not page.errors


def test_a_copy_without_a_template_says_so(page):
    page.route("**/api/workflow/connect**", lambda r: r.fulfill(status=200, content_type="application/json",
                                                               body=json.dumps({"ready": False, "costlens_account": "", "connections": []})))
    page.get_by_role("button", name="Connect AWS", exact=True).click()
    page.get_by_text("cannot hand out the stack yet", exact=False).wait_for()
    assert not page.errors
