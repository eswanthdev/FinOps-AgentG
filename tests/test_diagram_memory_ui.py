"""Diagram review and product-memory UI; model/remote memory calls are never run."""
import json
from urllib.parse import urlsplit
from uuid import uuid4

import pytest

from tests.test_ui import app_url, expect, pytestmark, pw, CHROME
from tests.test_architecture import PNG, metadata
from costlens.store import connect


@pytest.fixture()
def demo_db_path(tmp_path):
    """These workflow screens need schema, not unrelated billing fixture ingestion."""
    path = tmp_path / "diagram-ui.sqlite"
    conn = connect(path)
    conn.close()
    return path


@pytest.fixture(scope="module")
def browser():
    with pw.sync_playwright() as playwright:
        instance = playwright.chromium.launch(executable_path=CHROME, args=["--no-sandbox"])
        yield instance
        instance.close()


@pytest.fixture()
def page(browser, app_url):
    # Close each context before its local server, rather than leaving pages alive
    # until browser teardown. No cookies, routes or storage carry between tests.
    context = browser.new_context(viewport={"width": 1300, "height": 900})
    pg = context.new_page()
    pg.errors = []
    pg.failed_requests = []
    pg.on("pageerror", lambda error: pg.errors.append(str(error)))
    pg.on("console", lambda message: pg.errors.append(message.text) if message.type == "error" else None)
    pg.on("requestfailed", lambda request: pg.failed_requests.append((request.url, request.failure)))
    pg.goto(app_url)
    pg.wait_for_selector(".data-card .dc-head")
    yield pg
    context.close()


def extraction():
    return dict(summary="The document shows a web service using a database.", nodes=[
        dict(id="web", label="Web service", service="EC2", account_id="123456789012", region="eu-central-1",
             resource_id="", evidence_text="Application box in 123456789012, eu-central-1.", page=1),
        dict(id="db", label="Database", service="RDS", account_id="", region="", resource_id="",
             evidence_text="Database icon below the application.", page=1)],
        edges=[dict(source="web", target="db", relationship="Database connection", evidence_text="An arrow joins the boxes.", page=1)],
        uncertainties=["The document does not specify database size."])


def mock_diagram(page, *, state="draft", stale=False, can_review=True, configured=True):
    diagram = dict(metadata(), id="diagram-1", version=7, review_status="reviewed",
                   attachment=dict(name="architecture.png", mime="image/png", sha256="source-sha"))
    record = dict(id="interpretation-1", version=2, status=state, effective_status="stale" if stale else state,
                  stale=stale, reason="Review the inferred architecture against the source.", extraction=extraction(),
                  diagram_id=diagram["id"], diagram_version=7, product_id="product-1", product_version=2,
                  reviewed_by="", reviewed_at="", created_at="2026-11-28T10:00:00Z")
    posts = []
    def route(request):
        path = urlsplit(request.request.url).path
        if path.endswith("/file"):
            request.fulfill(status=200, content_type="image/png", body=PNG)
            return
        if request.request.method == "POST":
            body = request.request.post_data_json
            posts.append((path, body))
            if path.endswith("/interpretation/review"):
                record.update(version=record["version"] + 1, status="accepted" if body["decision"] == "accept" else "rejected",
                              reviewed_by="Reviewer", reviewed_at="2026-11-28T11:00:00Z")
                record["effective_status"] = record["status"]
                if "extraction" in body:
                    record["extraction"] = body["extraction"]
                result = record
            else:
                record.update(status="queued", effective_status="queued", stale=False)
                result = dict(record=record, job_id="job-1", status="pending")
        elif path.endswith("/interpretation"):
            result = dict(record=record, history=[], configured=configured,
                          reason="Interpretation is not configured." if not configured else "",
                          can_interpret=configured, can_review=can_review)
        elif path.endswith("/diagram-1"):
            result = dict(record=diagram, history=[dict(version=7, actor="Author", created_at="2026-11-28")], can_edit=True)
        else:
            result = dict(records=[diagram], can_edit=True)
        request.fulfill(status=200, content_type="application/json", body=json.dumps(result))
    page.route("**/api/workflow/architecture**", route)
    return diagram, record, posts


def open_diagram(page):
    page.get_by_role("button", name="Architecture", exact=True).click()
    page.get_by_role("button", name="Payments network", exact=True).click()
    expect(page.get_by_role("heading", name="Diagram interpretation", exact=True)).to_be_visible()


def test_edit_reviewed_interpretation_citations_and_mobile(page, tmp_path):
    _, record, posts = mock_diagram(page)
    open_diagram(page)
    expect(page.locator(".interpretation-state")).to_have_text("Review needed")
    expect(page.get_by_role("link", name="Source page 1 · open original", exact=True).first).to_have_attribute("href", "/api/workflow/architecture/diagram-1/file#page=1")
    page.get_by_role("button", name="Edit interpretation", exact=True).click()
    page.get_by_label("Interpretation summary", exact=True).fill("Reviewed: web service connects to the application database.")
    page.get_by_label("Component 1 name", exact=True).fill('<img src=x onerror="window.diagramInjected=1"> Web')
    page.get_by_label("Connection 1 relationship", exact=True).fill("Application SQL connection")
    page.get_by_label("Interpretation review note (optional)", exact=True).fill("Checked against page one.")
    page.get_by_role("button", name="Accept reviewed interpretation", exact=True).click()
    expect(page.locator(".interpretation-state")).to_have_text("Reviewed interpretation")
    assert posts[-1][1]["version"] == 2 and posts[-1][1]["interpretation_id"] == "interpretation-1"
    assert posts[-1][1]["decision"] == "accept" and posts[-1][1]["request_key"]
    assert posts[-1][1]["extraction"]["edges"][0]["relationship"] == "Application SQL connection"
    assert set(posts[-1][1]["extraction"]) == {"summary", "nodes", "edges", "uncertainties"}
    assert record["extraction"]["nodes"][0]["id"] == "web"
    expect(page.get_by_text("Reviewed components (2)", exact=True)).to_be_visible()
    assert page.evaluate("window.diagramInjected") is None
    assert page.locator(".interpretation-evidence img").count() == 0
    page.screenshot(path=str(tmp_path / "diagram-review-desktop.png"), full_page=True, animations="disabled")
    page.set_viewport_size({"width": 390, "height": 844})
    expect(page.locator(".sidebar")).not_to_be_in_viewport()
    page.get_by_role("heading", name="Diagram interpretation", exact=True).scroll_into_view_if_needed()
    page.screenshot(path=str(tmp_path / "diagram-review-mobile.png"), full_page=True, animations="disabled")
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth + 1")
    assert not page.errors, dict(console=page.errors, failed_requests=page.failed_requests)


def test_stale_interpretation_cannot_be_accepted_and_reinterpret_queues(page):
    _, record, posts = mock_diagram(page, state="accepted", stale=True)
    open_diagram(page)
    expect(page.locator(".interpretation-state")).to_have_text("Interpretation is stale")
    assert page.get_by_role("button", name="Accept reviewed interpretation", exact=True).count() == 0
    assert page.locator(".interpretation-citation a").count() == 0
    expect(page.locator(".context-interpretation")).to_contain_text("earlier revision")
    page.get_by_role("button", name="Interpret again", exact=True).click()
    expect(page.locator(".interpretation-state")).to_have_text("Interpretation queued")
    assert posts[-1][1]["version"] == 7 and set(posts[-1][1]) == {"version", "request_key"}
    record.update(status="draft", effective_status="draft")
    page.get_by_role("button", name="Refresh interpretation", exact=True).click()
    page.get_by_label("Interpretation review note (optional)", exact=True).fill("Connection direction was not established.")
    page.get_by_role("button", name="Reject interpretation", exact=True).click()
    expect(page.locator(".interpretation-state")).to_have_text("Interpretation rejected")
    assert posts[-1][1]["decision"] == "reject" and posts[-1][1]["version"] == 2
    assert "extraction" not in posts[-1][1]
    assert not page.errors


def test_viewer_can_read_inferred_diagram_without_review_controls(page):
    mock_diagram(page, can_review=False, configured=False)
    open_diagram(page)
    expect(page.get_by_text("Inferred components (2)", exact=True)).to_be_visible()
    assert page.get_by_role("button", name="Accept reviewed interpretation", exact=True).count() == 0
    assert page.get_by_role("button", name="Reject interpretation", exact=True).count() == 0
    assert page.get_by_role("button", name="Interpret again", exact=True).count() == 0
    assert not page.errors


def test_product_memory_sync_status_and_fresh_question_handoff(page):
    product = dict(id="product-1", version=1, name="Payments", owner="Application team", account_ids=["123456789012"])
    memory = dict(configured=True, status="configured", current=False, can_sync=True, product_version=3,
                  accepted_diagrams=1, reason="Current reviewed architecture is ready to sync.")
    posts, questions = [], []
    def route(request):
        path = urlsplit(request.request.url).path
        if path.endswith("/memory"):
            if request.request.method == "POST":
                posts.append(request.request.post_data_json)
                memory.update(status="pending", reason="Publication queued.")
            result = memory
        elif path.endswith("/company"):
            result = dict(record=None, can_edit=False)
        else:
            result = dict(records=[product], can_edit=False)
        request.fulfill(status=200, content_type="application/json", body=json.dumps(result))
    def ask(request):
        questions.append(request.request.post_data_json)
        response = dict(kind="investigation", message="Mock product answer", tokens=0, evidence_queries=[], trace=[])
        streaming = request.request.url.endswith("/stream")
        request.fulfill(status=200, content_type="application/x-ndjson" if streaming else "application/json",
                        body=json.dumps(dict(type="done", response=response) if streaming else response) + "\n")
    page.route("**/api/workflow/context/**", route)
    page.route("**/api/ask", ask)
    page.route("**/api/ask/stream", ask)
    page.get_by_role("button", name="Architecture", exact=True).click()
    page.get_by_role("tab", name="Company & products", exact=True).click()
    page.get_by_text("Agent memory", exact=True).click()
    expect(page.locator(".context-memory")).to_contain_text("Ready to sync")
    page.get_by_role("button", name="Sync reviewed context", exact=True).click()
    expect(page.locator(".context-memory")).to_contain_text("Sync queued")
    assert posts == [dict(version=3, request_key=posts[0]["request_key"])]
    assert page.get_by_role("button", name="Sync reviewed context", exact=True).count() == 0
    memory.update(status="ready", current=True, can_sync=False, reason="Current context was synced.")
    page.get_by_role("button", name="Refresh memory status", exact=True).click()
    expect(page.locator(".context-memory")).to_contain_text("Current context synced")
    memory.update(status="stale", current=False, can_sync=False, reason="Review the updated diagram before syncing.")
    page.get_by_role("button", name="Refresh memory status", exact=True).click()
    expect(page.locator(".context-memory")).to_contain_text("Saved context is stale")
    assert page.get_by_role("button", name="Sync reviewed context", exact=True).count() == 0
    page.get_by_role("button", name="Ask about this product", exact=True).click()
    expect(page.locator(".inv-answer")).to_have_text("Mock product answer")
    assert questions[0]["question"] == "Explain the architecture of product Payments. [product:product-1]"
    assert questions[0]["previous"] is None and questions[0]["conversation_id"] is None
    assert not page.errors


def test_real_upload_queues_interpretation_without_model_worker(page, demo_db_path, monkeypatch):
    # The HTTP fixture starts no worker. A deliberately fake model ID cannot be invoked here.
    monkeypatch.setenv("COSTLENS_DIAGRAM_INTERPRETATION_CONFIG", json.dumps(dict(
        enabled=True, region="eu-central-1", model_id="local-test-no-invocation",
        image_formats=["png", "jpeg", "webp"], pdf_enabled=False, max_output_tokens=4096)))
    base = page.url.rstrip("/")
    response = page.request.post(base + "/api/workflow/context/products", data=dict(
        metadata=dict(name="Local product", owner="Application team", account_ids=["123456789012"]),
        version=0, request_key=uuid4().hex))
    assert response.status == 200
    product_id = response.json()["id"]
    page.get_by_role("button", name="Architecture", exact=True).click()
    page.get_by_role("button", name="Add architecture", exact=True).click()
    page.get_by_label("Diagram title", exact=True).fill("Queued local diagram")
    page.get_by_label("Architecture owner", exact=True).fill("Application team")
    page.get_by_label("AWS account IDs (comma separated)", exact=True).fill("123456789012")
    page.get_by_label("Linked product (optional)", exact=True).select_option(product_id)
    page.get_by_label("Upload diagram (PNG, JPEG, WebP or PDF; 5 MiB)", exact=True).set_input_files(
        {"name": "architecture.png", "mimeType": "image/png", "buffer": PNG})
    page.get_by_role("button", name="Save architecture", exact=True).click()
    expect(page.locator(".architecture-image")).to_be_visible()
    expect(page.locator(".interpretation-state")).to_have_text("Interpretation queued")
    assert page.get_by_role("button", name="Accept reviewed interpretation", exact=True).count() == 0
    conn = connect(demo_db_path)
    try:
        rows = list(conn.execute("SELECT status,attempts,payload FROM wf_jobs WHERE kind='diagram_interpretation'"))
        assert len(rows) == 1 and rows[0]["status"] == "pending" and rows[0]["attempts"] == 0
        assert json.loads(rows[0]["payload"])["interpretation_id"]
    finally:
        conn.close()
    page.get_by_role("button", name="Edit architecture", exact=True).click()
    page.get_by_label("Diagram title", exact=True).fill("Queued local diagram revised")
    page.get_by_role("button", name="Save architecture", exact=True).click()
    expect(page.get_by_role("heading", name="Queued local diagram revised", exact=True)).to_be_visible()
    expect(page.locator(".architecture-image")).to_be_visible()
    page.get_by_text("Version history", exact=True).click()
    expect(page.locator(".triage-history")).to_contain_text("Revision 2")
    assert not page.errors
