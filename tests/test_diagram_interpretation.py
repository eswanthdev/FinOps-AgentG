"""No AWS calls: real persistence and fake Converse exercise the review boundary."""
import copy
import hashlib
import json
import sqlite3
import sys

import pytest

from costlens.store import transaction, utc_now
from costlens.workflow import diagram_interpretation as diagrams, storage
from costlens.workflow.access import AccessContext
from costlens.workflow.context import PRODUCT_FIELDS

ACCOUNT = "111111111111"
OTHER = "222222222222"
CONFIG = dict(enabled=True, region="eu-central-1", model_id="test-vision-model", image_formats=["png", "jpeg", "webp"])
PNG = b"\x89PNG\r\n\x1a\n"+b"\x00\x00\x00\x0dIHDR"+(10).to_bytes(4, "big")+(10).to_bytes(4, "big")
EXTRACTION = dict(summary="Web service and database", nodes=[dict(id="web", label="Web service", service="EC2",
    account_id="", region="", resource_id="", evidence_text="Web service", page=1), dict(id="db", label="Database",
    service="RDS", account_id="", region="", resource_id="", evidence_text="Database", page=1)],
    edges=[dict(source="web", target="db", relationship="connects to", evidence_text="Web service -> Database", page=1)], uncertainties=["Resource identifiers are not shown."])


class Model:
    def __init__(self, extraction=None, callback=None, response=None):
        self.extraction = extraction if extraction is not None else EXTRACTION
        self.callback, self.response, self.calls = callback, response, []

    def converse(self, **request):
        self.calls.append(request)
        if self.callback:
            self.callback()
        if self.response is not None:
            return self.response
        return {"stopReason": "end_turn", "output": {"message": {"role": "assistant", "content": [{"text": json.dumps(self.extraction)}]}},
                "usage": {"inputTokens": 100, "outputTokens": 60, "totalTokens": 160}}


@pytest.fixture
def setup(monkeypatch):
    monkeypatch.delenv("COSTLENS_DIAGRAM_INTERPRETATION_CONFIG", raising=False)
    monkeypatch.delenv("COSTLENS_PRODUCT_MEMORY_ENABLED", raising=False)
    monkeypatch.delenv("COSTLENS_PRODUCT_MEMORY_ID", raising=False)
    monkeypatch.delenv("COSTLENS_PRODUCT_MEMORY_REGION", raising=False)
    conn = sqlite3.connect(":memory:", isolation_level=None)
    conn.row_factory = sqlite3.Row
    storage.migrate(conn)
    access = AccessContext("operator", "workspace", "operator", (ACCOUNT,), ("team",))
    scope = dict(account_id=ACCOUNT, account_ids=[ACCOUNT], team="team", workspace_id="workspace", archived=False)
    product = {field: "" for field in PRODUCT_FIELDS}
    product.update(scope, name="Store", owner="owner", evidence_type="documented")
    storage.put(conn, "product_context", "a"*32, product, "seed")
    sha = hashlib.sha256(PNG).hexdigest()
    conn.execute("INSERT INTO wf_files VALUES (?,?,?,?)", (sha, "image/png", PNG, utc_now()))
    storage.put(conn, "architecture", "b"*32, dict(scope, product_id="a"*32, title="Store architecture",
        reviewed_on="2026-11-01", review_after_days=30, category="product", product="Store",
        owner="owner", notes="Documented store architecture", services=[], resource_ids=[],
        attachment=dict(name="diagram.png", mime="image/png", size=len(PNG), sha256=sha)), "seed")
    yield conn, access
    conn.close()


def queue(setup, key="interpret-request", config=None):
    conn, access = setup
    return diagrams.request_interpretation(conn, access, "b"*32, expected_diagram_version=1,
                                          request_key=key, configuration=config or CONFIG)


def run(setup, queued, model=None, config=None):
    conn, _ = setup
    payload = json.loads(conn.execute("SELECT payload FROM wf_jobs WHERE id=?", (queued["job_id"],)).fetchone()[0])
    return diagrams.run_job(conn, payload, client=model or Model(), configuration=config or CONFIG)


def change(conn, kind, identity, **fields):
    row = storage.get(conn, kind, identity)
    with transaction(conn):
        return storage.put(conn, kind, identity, dict(row, **fields), "editor", row["version"])


def draft(setup, key="interpret-request"):
    queued = queue(setup, key)
    run(setup, queued)
    return storage.get(setup[0], diagrams.KIND, queued["record"]["id"])


def test_default_disabled_preserves_upload_and_never_enqueues(setup):
    conn, access = setup
    result = diagrams.auto_enqueue(conn, access, storage.get(conn, "architecture", "b"*32))
    assert result["status"] == "disabled"
    assert conn.execute("SELECT count(*) FROM wf_jobs").fetchone()[0] == 0
    assert diagrams.status(conn, access, "b"*32)["configured"] is False


def test_automatic_queue_is_idempotent_and_contains_no_file_bytes(setup):
    conn, access = setup
    row = storage.get(conn, "architecture", "b"*32)
    first = diagrams.auto_enqueue(conn, access, row, configuration=CONFIG)
    second = diagrams.auto_enqueue(conn, access, row, configuration=CONFIG)
    assert first == second and first["status"] == "queued"
    assert conn.execute("SELECT count(*) FROM wf_jobs").fetchone()[0] == 1
    assert set(json.loads(conn.execute("SELECT payload FROM wf_jobs").fetchone()[0])) == {"interpretation_id", "workspace_id"}
    assert "_access" not in first["record"]


def test_worker_calls_converse_once_then_requires_review(setup):
    conn, access = setup
    queued, model = queue(setup), Model()
    assert run(setup, queued, model)["status"] == "draft"
    assert run(setup, queued, model)["status"] == "draft"
    assert len(model.calls) == 1
    request = model.calls[0]
    assert "toolConfig" not in request and "system" in request
    assert request["messages"][0]["content"][1]["image"]["source"]["bytes"] == PNG
    view = diagrams.status(conn, access, "b"*32, configuration=CONFIG)
    assert view["can_review"] and view["record"]["live_evidence"] is False
    assert view["record"]["usage"]["inputTokens"] == 100
    assert diagrams.accepted_for_product(conn, access, "a"*32) == []


def test_human_acceptance_preserves_scope_and_versions_and_queues_memory(setup, monkeypatch):
    from costlens.workflow import product_memory
    sync = []
    monkeypatch.setattr(product_memory, "auto_enqueue", lambda conn, ctx, pid: sync.append(pid))
    conn, access = setup
    row = draft(setup)
    edited = copy.deepcopy(EXTRACTION)
    edited["summary"] = "Reviewed web service"
    kwargs = dict(expected=row["version"], decision="accept", request_key="review-accept", extraction=edited)
    accepted = diagrams.review(conn, access, "b"*32, row["id"], **kwargs)
    assert diagrams.review(conn, access, "b"*32, row["id"], **kwargs) == accepted
    assert sync == ["a"*32]
    evidence = diagrams.accepted_for_product(conn, access, "a"*32)[0]
    assert evidence["workspace_id"] == "workspace" and evidence["account_ids"] == [ACCOUNT]
    assert evidence["diagram_version"] == evidence["product_version"] == 1
    assert evidence["reviewed_by"] == access.user_id and evidence["extraction"] == edited
    assert evidence["source_sha256"] == hashlib.sha256(PNG).hexdigest()


def test_review_cas_and_request_key_fingerprint(setup):
    conn, access = setup
    row = draft(setup)
    with pytest.raises(storage.Conflict):
        diagrams.review(conn, access, "b"*32, row["id"], expected=1, decision="accept", request_key="wrong-version")
    diagrams.review(conn, access, "b"*32, row["id"], expected=row["version"], decision="reject", request_key="one-decision")
    with pytest.raises(storage.Conflict):
        diagrams.review(conn, access, "b"*32, row["id"], expected=row["version"], decision="accept", request_key="one-decision")


@pytest.mark.parametrize("kind,identity,fields", [("architecture", "b"*32, {"notes": "new"}),
    ("product_context", "a"*32, {"name": "Changed"}), ("architecture", "b"*32, {"archived": True}),
    ("product_context", "a"*32, {"archived": True})])
def test_queued_jobs_invalidate_on_source_changes(setup, kind, identity, fields):
    conn, access = setup
    queued, model = queue(setup), Model()
    change(conn, kind, identity, **fields)
    assert run(setup, queued, model)["status"] == "failed"
    assert model.calls == []
    assert diagrams.status(conn, access, "b"*32, configuration=CONFIG)["record"]["stale"]


def test_inflight_source_change_discards_model_result(setup):
    conn, access = setup
    model = Model(callback=lambda: change(conn, "architecture", "b"*32, archived=True))
    queued = queue(setup)
    assert run(setup, queued, model)["status"] == "failed"
    assert storage.get(conn, diagrams.KIND, queued["record"]["id"])["extraction"] is None
    assert diagrams.accepted_for_product(conn, access, "a"*32) == []


def test_accepted_draft_becomes_unavailable_after_product_edit(setup):
    conn, access = setup
    row = draft(setup)
    diagrams.review(conn, access, "b"*32, row["id"], expected=row["version"], decision="accept", request_key="accept-draft")
    change(conn, "product_context", "a"*32, name="New product name")
    assert diagrams.accepted_for_product(conn, access, "a"*32) == []


@pytest.mark.parametrize("access", [AccessContext("outsider", "other", "administrator", unrestricted=True),
    AccessContext("outsider", "workspace", "operator", (OTHER,), ("team",)),
    AccessContext("outsider", "workspace", "operator", (ACCOUNT,), ("other",))])
def test_workspace_accounts_and_team_boundaries(setup, access):
    conn, _ = setup
    with pytest.raises(PermissionError):
        diagrams.status(conn, access, "b"*32, configuration=CONFIG)
    with pytest.raises(PermissionError):
        diagrams.request_interpretation(conn, access, "b"*32, expected_diagram_version=1, request_key="blocked-request", configuration=CONFIG)


def test_viewer_cannot_interpret_or_review(setup):
    conn, _ = setup
    viewer = AccessContext("viewer", "workspace", "viewer", (ACCOUNT,), ("team",))
    assert not diagrams.status(conn, viewer, "b"*32, configuration=CONFIG)["can_interpret"]
    with pytest.raises(PermissionError):
        queue((conn, viewer))


def test_product_wider_than_viewer_diagram_scope_is_not_leaked(setup):
    conn, access = setup
    change(conn, "product_context", "a"*32, account_ids=[ACCOUNT, OTHER])
    with pytest.raises(PermissionError):
        queue(setup)


@pytest.mark.parametrize("mutate", [lambda x: x.update(observed=True),
    lambda x: x["nodes"][0].update(account_id=OTHER, evidence_text=OTHER),
    lambda x: x["nodes"][0].update(resource_id="i-invented"),
    lambda x: x["nodes"][0].update(page=2),
    lambda x: x["nodes"][0].update(page=True),
    lambda x: x["nodes"][1].update(id="web"),
    lambda x: x["edges"][0].update(target="missing"),
    lambda x: x.update(uncertainties=["x"]*21)])
def test_strict_schema_rejects_unsupported_or_ungrounded_output(mutate):
    value = copy.deepcopy(EXTRACTION)
    mutate(value)
    with pytest.raises(ValueError):
        diagrams.validate_extraction(value, [ACCOUNT])


def test_truncated_model_output_never_becomes_a_draft(setup):
    counts = {"inputTokens": 123, "outputTokens": 40, "totalTokens": 163}
    model = Model(response={"stopReason": "max_tokens", "usage": counts,
                            "output": {"message": {"role": "assistant", "content": [{"text": "secret incomplete"}]}}})
    queued = queue(setup)
    assert run(setup, queued, model)["status"] == "failed"
    row = storage.get(setup[0], diagrams.KIND, queued["record"]["id"])
    assert row["extraction"] is None and "secret" not in storage.encode(row)
    assert row["usage"] == counts  # Rejected output was still a billable model response.


def test_config_changes_cancel_before_call(setup):
    queued, model = queue(setup), Model()
    assert run(setup, queued, model, dict(CONFIG, model_id="changed-model"))["status"] == "failed"
    assert model.calls == []


def test_daily_budget_counts_failed_calls_and_retries_do_not_spend_again(setup):
    config = dict(CONFIG, max_daily_calls=1)
    def fail():
        raise RuntimeError("provider detail should never be stored")
    failed_model = Model(callback=fail)
    first = queue(setup, "first-model-call", config)
    assert run(setup, first, failed_model, config)["status"] == "failed"
    run(setup, first, failed_model, config)
    assert len(failed_model.calls) == 1
    second, model = queue(setup, "second-model-call", config), Model()
    assert run(setup, second, model, config)["status"] == "failed"
    assert not model.calls
    assert "daily" in storage.get(setup[0], diagrams.KIND, second["record"]["id"])["reason"]


def test_attachment_integrity_and_oversize_dimensions_fail_before_enqueue(setup):
    conn, access = setup
    conn.execute("UPDATE wf_files SET data=?", (b"tampered",))
    result = diagrams.auto_enqueue(conn, access, storage.get(conn, "architecture", "b"*32), configuration=CONFIG)
    assert result["status"] == "unavailable" and "integrity" in result["reason"]
    assert conn.execute("SELECT count(*) FROM wf_jobs").fetchone()[0] == 0
    assert diagrams._image_dimensions(PNG, "png") == (10, 10)


def test_pdf_requires_optional_parser_and_rejects_encryption(monkeypatch):
    monkeypatch.setitem(sys.modules, "pypdf", None)
    with pytest.raises(ValueError, match="optional pypdf"):
        diagrams._pdf_pages(b"%PDF-1.4", 20)
    class Parser:
        @staticmethod
        def PdfReader(*args, **kwargs):
            return type("Encrypted", (), {"is_encrypted": True})()
    monkeypatch.setitem(sys.modules, "pypdf", Parser)
    with pytest.raises(ValueError, match="unencrypted"):
        diagrams._pdf_pages(b"%PDF-1.4", 20)


def test_pdf_citation_response_is_validated_like_text():
    response = {"stopReason": "end_turn", "output": {"message": {"role": "assistant", "content": [
        {"citationsContent": {"content": [{"text": json.dumps(EXTRACTION)}], "citations": []}}]}}}
    assert diagrams._parse_response(response, [ACCOUNT], 1) == EXTRACTION


def test_duplicate_json_keys_and_tool_output_rejected():
    for block in ({"text": '{"summary":"a","summary":"b"}'}, {"toolUse": {"name": "anything"}}):
        with pytest.raises(ValueError):
            diagrams._parse_response({"stopReason": "end_turn", "output": {"message": {"role": "assistant", "content": [block]}}}, [ACCOUNT], 1)


def test_review_to_real_memory_publication_and_source_invalidation(setup, monkeypatch):
    from costlens.workflow import product_memory
    conn, access = setup
    row = draft(setup)
    monkeypatch.setenv("COSTLENS_PRODUCT_MEMORY_ENABLED", "true")
    monkeypatch.setenv("COSTLENS_PRODUCT_MEMORY_ID", "TestArchitecture-1234567890")
    monkeypatch.setenv("COSTLENS_PRODUCT_MEMORY_REGION", "eu-central-1")
    accepted = diagrams.review(conn, access, "b"*32, row["id"], expected=row["version"],
                               decision="accept", request_key="accept-publish-memory")
    assert accepted["source_title"] == "Store architecture"
    assert accepted["source_reviewed_on"] == "2026-11-01"
    job = conn.execute("SELECT payload FROM wf_jobs WHERE kind='product_memory'").fetchone()
    assert job is not None

    class Memory:
        def __init__(self):
            self.records = []
            self.reads = 0

        def batch_create_memory_records(self, **request):
            self.records = [{"memoryRecordId": f"record-{i}", "namespaces": r["namespaces"], "content": r["content"]}
                            for i, r in enumerate(request["records"])]
            return {"successfulRecords": [{"requestIdentifier": r["requestIdentifier"], "memoryRecordId": f"record-{i}",
                                           "status": "SUCCEEDED"} for i, r in enumerate(request["records"])], "failedRecords": []}

        def retrieve_memory_records(self, **request):
            self.reads += 1
            return {"memoryRecordSummaries": self.records}

    remote = Memory()
    assert product_memory.publish_job(conn, json.loads(job["payload"]), client=remote)["status"] == "ready"
    result = product_memory.read_context(conn, access, "a"*32, client=remote)
    assert result["memory"]["current"] is True and result["memory"]["source"] == "agentcore_memory"
    assert result["diagrams"][0]["extraction"] == EXTRACTION
    assert result["diagrams"][0]["source_sha256"] == hashlib.sha256(PNG).hexdigest()
    change(conn, "architecture", "b"*32, title="Revised architecture")
    stale = product_memory.read_context(conn, access, "a"*32, client=remote)
    assert stale["memory"]["current"] is False and stale["diagrams"] == []
    assert remote.reads == 1  # Old namespaces are never fetched after a source change.


def test_saved_triage_uses_review_reference_and_rechecks_changes_and_scope(setup, monkeypatch):
    from costlens.workflow import triage
    conn, access = setup
    monkeypatch.setenv("COSTLENS_WORKFLOW_STAGES", "foundations,resources,triage,architecture")
    interpreted = draft(setup)
    accepted = diagrams.review(conn, access, "b"*32, interpreted["id"], expected=interpreted["version"],
                               decision="accept", request_key="accept-for-resource-triage")
    resource = storage.put(conn, "resource", "c"*32, dict(account_id=ACCOUNT, team="team", region="eu-central-1",
        resource_id="vol-diagram-triage", service="ebs", facts={"volume_type": "gp2"},
        source="fixture configuration", observed_at=utc_now()), access.user_id)
    saved = triage.dispatch(conn, access, "POST", [], dict(source="resource", source_id=resource["id"],
                            version=0, request_key="save-reviewed-resource-triage"), {})
    reference = saved["architecture"]["records"][0]["interpretation"]
    assert reference == {key: accepted[key] for key in ("id", "version", "source_sha256", "reviewed_at", "evidence_type")}
    assert "extraction" not in storage.encode(saved["architecture"])
    assert not triage.current(conn, access, saved)["outdated"]

    latest = draft(setup, "request-new-review-for-triage")
    diagrams.review(conn, access, "b"*32, latest["id"], expected=latest["version"], decision="reject",
                    request_key="reject-latest-triage-diagram", reason="This interpretation needs correction.")
    assert diagrams.accepted_for_product(conn, access, "a"*32) == []
    assert triage.current(conn, access, saved)["outdated"]

    # Even historical saved references require the original and current scope.
    change(conn, "architecture", "b"*32, account_ids=[ACCOUNT, OTHER])
    with pytest.raises(PermissionError):
        triage.check_saved_scope(conn, access, saved)
