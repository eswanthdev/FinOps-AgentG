"""Browser acceptance for the internal action workflow and supporting views."""
from tests.test_ui import app_url, browser, page, pytestmark


def test_actions_create_assign_review_and_mobile(page, tmp_path):
    page.locator("#actionsNav").click()
    page.get_by_role("button", name="Browse opportunities", exact=True).wait_for()
    page.get_by_role("button", name="Browse opportunities", exact=True).click()
    page.get_by_role("button", name="Create action", exact=True).first.wait_for()
    page.get_by_role("button", name="Create action", exact=True).first.click()
    page.get_by_text("Action created", exact=True).wait_for()
    page.locator("#actionsNav").click()
    page.locator("#actionsPage .wf-link").first.wait_for()
    page.locator("#actionsPage .wf-link").first.click()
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
    page.locator("#actionsNav").click()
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


def test_commitments_show_aws_reports_with_selected_filters(page):
    import json
    from tests.test_ui import expect
    requests = []
    def aws_report(route):
        from urllib.parse import parse_qs, urlparse
        query = parse_qs(urlparse(route.request.url).query)
        if not query:
            body = dict(accounts=["123456789012"], regions=["eu-central-1"], payer=True,
                        start="2026-10-01", through="2026-10-31",
                        plan_types={"COMPUTE_SP": "Compute Savings Plans", "EC2_INSTANCE_SP": "EC2 Instance Savings Plans"},
                        reservation_services={"Amazon Elastic Compute Cloud - Compute": "EC2"})
        else:
            requests.append(query)
            body = dict(status="ok", account_id="123456789012", collected_at="2026-11-22T12:00:00Z",
                        pages=[{"SavingsPlansPurchaseRecommendation": {
                            "SavingsPlansPurchaseRecommendationDetails": [{
                                "AccountId": "123456789012", "HourlyCommitmentToPurchase": "2.5",
                                "CurrencyCode": "USD", "EstimatedMonthlySavingsAmount": "100",
                                "EstimatedAverageUtilization": "98",
                                "SavingsPlansDetails": {"Region": "eu-central-1", "InstanceFamily": "m7i"}
                            }]}}])
        route.fulfill(status=200, content_type="application/json", body=json.dumps(body))
    page.route("**/api/workflow/commitment-reports*", aws_report)
    page.locator('[data-view="optimize"]').click()
    page.get_by_role("button", name="Commitments", exact=True).click()
    page.get_by_role("cell", name="m7i", exact=True).wait_for()
    assert page.locator("#topbarTitle").inner_text() == "Commitment planning"
    assert page.locator('[data-view="optimize"]').get_attribute("class").find("active") >= 0
    page.get_by_label("Term", exact=True).select_option("THREE_YEARS")
    page.get_by_role("button", name="Load from AWS", exact=True).click()
    expect(page.locator("#workflowPage button:disabled")).to_have_count(0)
    assert requests[-1]["term"] == ["THREE_YEARS"]
    assert requests[-1]["scope"] == ["PAYER"]
    assert not page.errors
