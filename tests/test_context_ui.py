"""Context and discovery browser acceptance; AWS discovery responses are mocked."""
import json

from tests.test_ui import app_url, browser, page, expect, pytestmark
from costlens.store import connect


def enter(page, tab):
    page.get_by_role("button", name="Architecture", exact=True).click()
    page.get_by_role("tab", name=tab, exact=True).click()


def test_company_product_and_existing_diagram_link_persist(page, tmp_path):
    enter(page, "Company & products")
    page.get_by_role("button", name="Add company context", exact=True).click()
    page.get_by_label("Company name", exact=True).fill("Example company")
    page.get_by_label("Business priorities", exact=True).fill("Reliable payments; predictable cloud spend")
    page.get_by_role("button", name="Save company", exact=True).click()
    expect(page.get_by_role("heading", name="Example company", exact=True)).to_be_visible()
    page.get_by_role("button", name="Add product", exact=True).click()
    page.get_by_label("Product name", exact=True).fill("Payments")
    page.get_by_label("Product owner", exact=True).fill("Application team")
    page.get_by_label("Product AWS account IDs (comma separated)", exact=True).fill("123456789012")
    page.get_by_label("Availability target", exact=True).fill("99.95%")
    page.get_by_label("Product notes", exact=True).fill('<img src=x onerror="window.contextInjected=1">')
    page.get_by_role("button", name="Save product", exact=True).click()
    expect(page.get_by_role("heading", name="Payments", exact=True)).to_be_visible()
    page.get_by_text("Requirements & repository", exact=True).click()
    expect(page.locator("#context-panel")).to_contain_text("99.95%")
    assert page.evaluate("window.contextInjected") is None
    assert page.locator("#context-panel img").count() == 0
    page.get_by_role("button", name="Edit Payments", exact=True).click()
    page.get_by_label("Maintenance window", exact=True).fill("Sunday 02:00 UTC")
    page.get_by_role("button", name="Save product", exact=True).click()
    expect(page.get_by_role("button", name="Edit Payments", exact=True)).to_be_visible()
    records = page.request.get(page.url.rstrip("/") + "/api/workflow/context/products").json()["records"]
    assert records[0]["version"] == 2
    product_id = records[0]["id"]
    page.get_by_role("tab", name="Diagrams", exact=True).click()
    page.get_by_role("button", name="Add architecture", exact=True).click()
    page.get_by_label("Linked product (optional)", exact=True).select_option(product_id)
    expect(page.get_by_label("Product / application", exact=True)).to_have_value("Payments")
    page.get_by_label("Diagram title", exact=True).fill("Payments overview")
    page.get_by_label("Architecture owner", exact=True).fill("Application team")
    page.get_by_label("AWS account IDs (comma separated)", exact=True).fill("123456789012")
    page.get_by_label("Architecture document URL (HTTPS)", exact=True).fill("https://example.com/payments")
    page.get_by_role("button", name="Save architecture", exact=True).click()
    expect(page.get_by_role("heading", name="Payments overview", exact=True)).to_be_visible()
    diagrams = page.request.get(page.url.rstrip("/") + "/api/workflow/architecture").json()["records"]
    assert diagrams[0]["product_id"] == product_id
    page.get_by_role("tab", name="Company & products", exact=True).click()
    expect(page.get_by_role("heading", name="Payments", exact=True)).to_be_visible()
    page.screenshot(path=str(tmp_path / "context-desktop.png"), full_page=True)
    page.set_viewport_size({"width": 390, "height": 844})
    expect(page.locator(".sidebar")).not_to_be_in_viewport()
    page.screenshot(path=str(tmp_path / "context-mobile.png"), full_page=True, animations="disabled")
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth + 1")
    assert not page.errors


def test_account_registration_discovery_and_partial_evidence(page, tmp_path):
    records, posts, topology_queries = [], [], []
    arn = "arn:aws:ec2:eu-central-1:123456789012:volume/vol-observed"
    topology = dict(registrations=[dict(account_id="123456789012")], resources=[dict(
        id=arn, arn=arn, resource_id="vol-observed", name="Payments volume", account_id="123456789012", owner_account_id="999999999999",
        region="eu-central-1", service="ebs", resource_type="volume", observed_at="2026-11-28T10:00:00Z",
        facts={"volume_type": "gp2"}, tags={"name": "<script>window.contextInjected=1</script>"},
        provenance=dict(source="AWS API", operation="DescribeVolumes"))], relationships=[dict(
            source=arn, target="aws-ref:eu-central-1:instance:i-unresolved", kind="attached_to", unresolved=True)],
        coverage=[dict(account_id="123456789012", region="eu-central-1", collector="ec2", status="access_denied",
                       reason="Read role could not refresh this region.", retained_previous=True,
                       last_success_at="2026-11-28T10:00:00Z", freshness="stale", age_hours=48.5)], last_runs=[])

    def route(request):
        if request.request.url.split("?")[0].endswith("/topology"):
            topology_queries.append(request.request.url)
            response = topology
        elif request.request.method == "POST":
            body = request.request.post_data_json
            posts.append((request.request.url, body))
            if request.request.url.endswith("/discover"):
                response = dict(job_id="job-1", status="pending")
            else:
                row = {**body["metadata"], "id": body["metadata"]["account_id"], "version": body["version"] + 1,
                       "external_id_configured": True}
                row.pop("external_id", None)
                records[:] = [row]
                response = row
        else:
            response = dict(records=records, can_edit=True, can_discover=True)
        request.fulfill(status=200, content_type="application/json", body=json.dumps(response))

    page.route("**/api/workflow/context/**", route)
    enter(page, "Linked accounts")
    page.get_by_role("button", name="Link account", exact=True).click()
    page.get_by_label("Account name", exact=True).fill("Production")
    page.get_by_label("AWS account ID", exact=True).fill("123456789012")
    page.get_by_label("Read-only role ARN", exact=True).fill("arn:aws:iam::123456789012:role/CostLensRead")
    page.get_by_label("AWS regions (comma separated)", exact=True).fill("eu-central-1, eu-west-1")
    page.get_by_label("External ID (leave blank to keep existing)", exact=True).fill("test-external-id")
    page.get_by_role("button", name="Save account", exact=True).click()
    expect(page.get_by_role("heading", name="Production", exact=True)).to_be_visible()
    assert posts[0][1]["metadata"]["regions"] == ["eu-central-1", "eu-west-1"]
    assert posts[0][1]["metadata"]["interval_hours"] == 0
    assert posts[0][1]["version"] == 0 and posts[0][1]["request_key"]
    assert "test-external-id" not in page.locator("#context-panel").inner_text()
    page.get_by_role("button", name="Edit Production", exact=True).click()
    expect(page.get_by_label("AWS account ID", exact=True)).to_have_attribute("readonly", "")
    expect(page.get_by_label("External ID (leave blank to keep existing)", exact=True)).to_have_value("")
    page.get_by_role("button", name="Save account", exact=True).click()
    expect(page.get_by_role("button", name="Discover Production", exact=True)).to_be_visible()
    assert posts[1][1]["version"] == 1 and posts[1][1]["metadata"]["external_id"] == ""
    page.get_by_role("button", name="Discover Production", exact=True).click()
    expect(page.locator(".context-job-status")).to_contain_text("Discovery queued")
    assert set(posts[-1][1]) == {"request_key"}
    page.get_by_role("button", name="View discovered resources", exact=True).click()
    expect(page.locator(".context-coverage")).to_contain_text("access denied")
    expect(page.locator(".context-coverage")).to_contain_text("Showing previously collected evidence")
    expect(page.locator(".context-coverage")).to_contain_text("stale")
    expect(page.locator(".context-coverage")).to_contain_text("48.5 hours")
    expect(page.get_by_role("heading", name="Payments volume", exact=True)).to_be_visible()
    page.get_by_label("Discovery account", exact=True).select_option("123456789012")
    expect(page.get_by_role("heading", name="Payments volume", exact=True)).to_be_visible()
    assert topology_queries[-1].endswith("/topology?account=123456789012")
    expect(page.get_by_label("Discovery account", exact=True)).to_have_value("123456789012")
    expect(page.locator("#context-panel")).to_contain_text("Owner account")
    expect(page.locator("#context-panel")).to_contain_text("999999999999")
    page.get_by_text("Observed relationships (1)", exact=True).click()
    expect(page.locator(".context-relationships")).to_contain_text("Unresolved resource reference")
    page.get_by_text("Configuration & tags", exact=True).click()
    assert page.evaluate("window.contextInjected") is None
    page.get_by_label("Search discovered resources", exact=True).fill("no-match")
    expect(page.get_by_role("heading", name="No resources in this view", exact=True)).to_be_visible()
    page.get_by_label("Search discovered resources", exact=True).fill("")
    page.set_viewport_size({"width": 390, "height": 844})
    expect(page.locator(".sidebar")).not_to_be_in_viewport()
    page.get_by_role("tab", name="Discovered resources", exact=True).scroll_into_view_if_needed()
    page.screenshot(path=str(tmp_path / "discovery-mobile.png"), full_page=True, animations="disabled")
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth + 1")
    assert not page.errors


def test_viewer_context_is_independent_and_tabs_support_keyboard(page):
    def route(request):
        path = request.request.url.rsplit("/", 1)[-1]
        responses = {
            "company": dict(record=None, can_edit=False, reason="Company context is outside your account scope."),
            "products": dict(records=[dict(id="visible", name="Scoped product", owner="Team", account_ids=["123456789012"])], can_edit=False),
            "accounts": dict(records=[], can_edit=False, can_discover=False),
            "topology": dict(registrations=[], resources=[], relationships=[], coverage=[], last_runs=[], truncated=True),
        }
        assert request.request.method == "GET"
        request.fulfill(status=200, content_type="application/json", body=json.dumps(responses[path]))
    page.route("**/api/workflow/context/**", route)
    enter(page, "Company & products")
    expect(page.locator("#context-panel")).to_contain_text("Company context is outside your account scope.")
    expect(page.get_by_role("heading", name="Scoped product", exact=True)).to_be_visible()
    assert page.get_by_role("button", name="Add product", exact=True).count() == 0
    assert page.get_by_role("button", name="Edit Scoped product", exact=True).count() == 0
    page.get_by_role("tab", name="Company & products", exact=True).focus()
    page.keyboard.press("End")
    expect(page.get_by_role("tab", name="Discovered resources", exact=True)).to_be_focused()
    expect(page.get_by_role("tab", name="Discovered resources", exact=True)).to_have_attribute("aria-selected", "true")
    expect(page.get_by_role("heading", name="No resources in this view", exact=True)).to_be_visible()
    expect(page.locator("#context-panel")).to_contain_text("Discovery results are truncated")
    page.get_by_role("tab", name="Linked accounts", exact=True).click()
    expect(page.locator("#context-panel")).to_contain_text("Account registration is read-only for your role.")
    assert page.get_by_role("button", name="Link account", exact=True).count() == 0
    assert not page.errors


def test_context_save_retry_reuses_idempotency_key_without_losing_form(page):
    posts = []
    def route(request):
        if request.request.method == "POST":
            posts.append(request.request.post_data_json)
            if len(posts) == 1:
                request.abort("failed")
                return
            response = dict(id="company", version=1, **posts[-1]["metadata"])
        elif request.request.url.endswith("/products"):
            response = dict(records=[], can_edit=True)
        else:
            response = dict(record=None if not posts else dict(id="company", version=1, **posts[-1]["metadata"]), can_edit=True)
        request.fulfill(status=200, content_type="application/json", body=json.dumps(response))
    page.route("**/api/workflow/context/**", route)
    enter(page, "Company & products")
    page.get_by_role("button", name="Add company context", exact=True).click()
    page.get_by_label("Company name", exact=True).fill("Retry company")
    page.get_by_role("button", name="Save company", exact=True).click()
    expect(page.get_by_role("alert")).to_contain_text("Cannot reach the CostLens server")
    expect(page.get_by_label("Company name", exact=True)).to_have_value("Retry company")
    page.get_by_role("button", name="Save company", exact=True).click()
    expect(page.get_by_role("heading", name="Retry company", exact=True)).to_be_visible()
    assert len(posts) == 2 and posts[0] == posts[1]


def test_real_account_registration_only_queues_discovery(page, demo_db_path):
    # This fixture starts only the HTTP server, never the discovery worker.
    enter(page, "Linked accounts")
    page.get_by_role("button", name="Link account", exact=True).click()
    page.get_by_label("Account name", exact=True).fill("Local acceptance account")
    page.get_by_label("AWS account ID", exact=True).fill("123456789012")
    page.get_by_label("Read-only role ARN", exact=True).fill("arn:aws:iam::123456789012:role/CostLensRead")
    page.get_by_label("AWS regions (comma separated)", exact=True).fill("eu-central-1")
    page.get_by_label("External ID (leave blank to keep existing)", exact=True).fill("local-acceptance")
    page.get_by_role("button", name="Save account", exact=True).click()
    expect(page.get_by_role("heading", name="Local acceptance account", exact=True)).to_be_visible()
    base = page.url.rstrip("/")
    registered = page.request.get(base + "/api/workflow/context/accounts").json()["records"][0]
    assert registered["id"] == "123456789012" and registered["version"] == 1
    assert registered["external_id_configured"] and "external_id" not in registered
    page.get_by_role("button", name="Discover Local acceptance account", exact=True).click()
    expect(page.locator(".context-job-status")).to_contain_text("Discovery queued")
    conn = connect(demo_db_path)
    try:
        jobs = list(conn.execute("SELECT kind,status,attempts,payload FROM wf_jobs WHERE kind='account_discovery'"))
        assert len(jobs) == 1 and jobs[0]["status"] == "pending" and jobs[0]["attempts"] == 0
        payload = json.loads(jobs[0]["payload"])
        assert payload["registration_id"] == "123456789012" and payload["configuration_version"] == 1
    finally:
        conn.close()
    page.get_by_role("button", name="View discovered resources", exact=True).click()
    expect(page.locator(".context-coverage")).to_have_count(4)
    expect(page.locator(".context-coverage").first).to_contain_text("not scanned")
    expect(page.get_by_role("heading", name="No resources in this view", exact=True)).to_be_visible()
    topology = page.request.get(base + "/api/workflow/context/topology").json()
    assert topology["resources"] == [] and topology["relationships"] == []
    assert all(row["status"] == "not_scanned" for row in topology["coverage"])
    assert not page.errors
