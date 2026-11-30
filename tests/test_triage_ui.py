from tests.test_ui import app_url, browser, page, expect, pytestmark
from tests.test_triage import resource
from tests.test_architecture import PNG, metadata
from costlens.store import connect
from costlens.workflow.access import AccessContext


def add_resource(path):
    conn=connect(path)
    try:
        return resource(conn, synthetic=True)
    finally:
        conn.close()


def open_finding(page):
    page.locator('[data-view="optimize"]').click()
    page.get_by_label("Optimization service",exact=True).select_option("AmazonEBS")
    finding=page.locator('[data-coverage-finding]',has_text="vol-triage").first
    finding.locator("summary").first.click()
    finding.get_by_role("button",name="Quick triage",exact=True).click()
    expect(page.locator("#workflowPage .triage-banner")).to_contain_text("Ready for review")


def test_finding_triage_saved_queue_and_action(page,demo_db_path):
    add_resource(demo_db_path)
    open_finding(page)
    expect(page.locator("#workflowPage")).to_contain_text("Synthetic evidence")
    expect(page.locator("#workflowPage")).to_contain_text("Not estimated")
    expect(page.locator("#workflowPage")).to_contain_text("No model calls")
    page.get_by_role("button",name="Back to Actions",exact=True).click()
    page.get_by_role("button",name="Triage",exact=True).click()
    case=page.locator(".triage-queue button").first
    expect(case).to_be_visible()
    case.click()
    page.get_by_role("button",name="Create action for review",exact=True).click()
    expect(page.get_by_label("Workflow status",exact=True)).to_have_value("identified")
    page.get_by_role("button",name="Quick triage",exact=True).click()
    expect(page.locator(".triage-banner")).to_contain_text("Already tracked")
    assert not page.errors


def test_architecture_upload_reference_version_and_mobile(page,demo_db_path,tmp_path):
    add_resource(demo_db_path)
    page.get_by_role("button",name="Architecture",exact=True).click()
    page.get_by_role("button",name="Add architecture",exact=True).click()
    page.get_by_label("Diagram title",exact=True).fill("Payments shared network")
    page.get_by_label("Architecture owner",exact=True).fill("Network team")
    page.get_by_label("AWS account IDs (comma separated)",exact=True).fill("123456789012")
    page.get_by_label("Services (optional, comma separated)",exact=True).fill("ebs")
    page.get_by_label("Diagram type",exact=True).select_option("shared_network")
    page.get_by_label("Dependencies, traffic paths and constraints",exact=True).fill("Review the shared VPC dependency. <script>window.injected=true</script>")
    page.get_by_label("Upload diagram (PNG, JPEG, WebP or PDF; 5 MiB)",exact=True).set_input_files({"name":"network.png","mimeType":"image/png","buffer":PNG})
    page.get_by_role("button",name="Save architecture",exact=True).click()
    expect(page.locator(".architecture-image")).to_be_visible()
    assert page.evaluate("window.injected") is None
    image_url=page.locator(".architecture-image").get_attribute("src")
    response=page.request.get(page.url.rstrip("/")+image_url)
    assert response.status==200 and response.body()==PNG
    page.get_by_role("button",name="Edit architecture",exact=True).click()
    page.get_by_label("Diagram title",exact=True).fill("Payments network v2")
    page.get_by_role("button",name="Save architecture",exact=True).click()
    page.get_by_text("Version history",exact=True).click()
    expect(page.locator(".triage-history")).to_contain_text("Revision 2")
    open_finding(page)
    expect(page.locator("#workflowPage")).to_contain_text("Payments network v2")
    page.screenshot(path=str(tmp_path/"triage-desktop.png"),full_page=True)
    page.set_viewport_size({"width":390,"height":844})
    expect(page.locator(".sidebar")).not_to_be_in_viewport()
    assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
    page.screenshot(path=str(tmp_path/"triage-mobile.png"),full_page=True)
    page.get_by_role("button",name="Payments network v2",exact=True).click()
    expect(page.locator(".architecture-image")).to_be_visible()
    assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
    page.screenshot(path=str(tmp_path/"architecture-mobile.png"),full_page=True)
    assert not page.errors


def test_handoff_opens_isolated_investigation_without_live_model(page,demo_db_path,monkeypatch):
    monkeypatch.setattr("costlens.agent.orchestrator.model_mode",lambda:{"mode":"model","label":"Test model","detail":"Mock only"})
    add_resource(demo_db_path)
    open_finding(page)
    requests=[]
    def stream(route):
        requests.append(route.request.post_data_json)
        import json
        response=dict(kind="investigation",message="Mock investigator completed without AWS calls",tokens=0,evidence_queries=[],trace=[])
        streaming=route.request.url.endswith("/stream")
        route.fulfill(status=200,content_type="application/x-ndjson" if streaming else "application/json",body=json.dumps(dict(type="done",response=response) if streaming else response)+"\n")
    page.route("**/api/ask/stream",stream)
    # The initial page was loaded before model mode was patched.
    page.route("**/api/ask",stream)
    page.get_by_role("button",name="Investigate further",exact=True).click()
    expect(page.locator("#view-chat")).to_be_visible()
    expect(page.locator(".inv-answer")).to_have_text("Mock investigator completed without AWS calls")
    assert requests and requests[0]["conversation_id"] is None and requests[0]["previous"] is None
    assert "123456789012" in requests[0]["question"] and "vol-triage" in requests[0]["question"]
    assert not page.errors


def test_architecture_file_route_rechecks_scope_and_pdf_download(page,monkeypatch):
    import base64
    from uuid import uuid4
    payload=dict(metadata=metadata(account_ids=["123456789012","999999999999"]),version=0,request_key=uuid4().hex,
                 attachment=dict(name="network.pdf",mime="application/pdf",data=base64.b64encode(b"%PDF-1.4\n%%EOF").decode()))
    base=page.url.rstrip("/")
    response=page.request.post(base+"/api/workflow/architecture",data=payload)
    assert response.status==200
    path=base+"/api/workflow/architecture/"+response.json()["id"]+"/file"
    response=page.request.get(path)
    assert response.status==200 and response.headers["content-disposition"].startswith("attachment;")
    assert response.headers["cache-control"]=="no-store" and response.headers["x-content-type-options"]=="nosniff"
    monkeypatch.setattr("costlens.workflow.access.resolve",lambda headers:AccessContext("limited",accounts=("123456789012",),teams=("platform",)))
    assert page.request.get(path).status==403
    assert page.request.get(base+"/api/workflow/architecture").json()["records"]==[]
