import copy
import json
import sys
import types
from uuid import uuid4

import pytest

from costlens.store import transaction
from costlens.workflow import product_memory as memory, storage
from costlens.workflow.access import AccessContext
from tests.test_product_context import save, product
from tests.test_architecture import save as save_diagram, metadata, image_upload
from tests.test_triage import ADMIN, ACCOUNT


@pytest.fixture
def reviewed(fresh_conn, monkeypatch):
    monkeypatch.setenv("COSTLENS_PRODUCT_MEMORY_ENABLED", "false")
    monkeypatch.setenv("COSTLENS_PRODUCT_MEMORY_ID", "CostLensProductMemory-1234567890")
    monkeypatch.setenv("COSTLENS_PRODUCT_MEMORY_REGION", "eu-central-1")
    p = save(fresh_conn)
    diagram = save_diagram(fresh_conn, metadata(product_id=p["id"]), image_upload())
    row = dict(id="a"*32, version=1, diagram_id=diagram["id"], diagram_version=diagram["version"],
        product_id=p["id"], product_version=p["version"], source_sha256=diagram["attachment"]["sha256"],
        account_id=ACCOUNT, account_ids=[ACCOUNT], team="platform", workspace_id=ADMIN.workspace_id,
        reviewed_by=ADMIN.user_id, reviewed_at="2026-11-28T00:00:00+00:00", status="accepted",
        extraction=dict(summary="Payments uses an EC2 worker and EBS volume.", nodes=[], edges=[], uncertainties=[]))
    # Isolate the accepted-interpretation service boundary. Its own tests cover
    # image interpretation, review authorization and historical scope checks.
    module = types.ModuleType("costlens.workflow.diagram_interpretation")
    def accepted(conn, access, identity):
        from costlens.workflow.context import check_product
        current = storage.get(conn, "product_context", identity)
        check_product(access, current)
        latest = storage.get(conn, "architecture", diagram["id"])
        return [copy.deepcopy(row)] if (row["status"] == "accepted" and current["version"] == row["product_version"]
            and not current["archived"] and latest["version"] == row["diagram_version"] and not latest["archived"]) else []
    module.accepted_for_product = accepted
    monkeypatch.setitem(sys.modules, module.__name__, module)
    monkeypatch.setenv("COSTLENS_PRODUCT_MEMORY_ENABLED", "true")
    return p, diagram, row


class FakeMemory:
    def __init__(self):
        self.requests, self.reads, self.records, self.responses = [], [], {}, {}
        self.timeout_once = False
        self.partial_once = False
        self.after_write = None
        self.return_bad = False

    def batch_create_memory_records(self, **request):
        self.requests.append(copy.deepcopy(request))
        token = request["clientToken"]
        if token in self.responses:
            return self.responses[token]
        succeeded, failed = [], []
        for i, row in enumerate(request["records"]):
            if self.partial_once and i == len(request["records"])-1:
                failed.append(dict(requestIdentifier=row["requestIdentifier"], status="FAILED", memoryRecordId="", errorCode=429))
                continue
            identity = "mem-"+str(len(self.records)+1).zfill(40)
            self.records[identity] = dict(memoryRecordId=identity, content=row["content"], namespaces=row["namespaces"])
            succeeded.append(dict(memoryRecordId=identity, status="SUCCEEDED", requestIdentifier=row["requestIdentifier"]))
        self.partial_once = False
        result = dict(successfulRecords=succeeded, failedRecords=failed)
        self.responses[token] = result
        if self.after_write:
            self.after_write()
            self.after_write = None
        if self.timeout_once:
            self.timeout_once = False
            raise TimeoutError("Private credential details must never be returned")
        return result

    def retrieve_memory_records(self, **request):
        self.reads.append(copy.deepcopy(request))
        records = [copy.deepcopy(v) for v in self.records.values() if v["namespaces"] == [request["namespace"]]]
        if self.return_bad and records:
            records[0]["content"] = {"text": "An unreviewed instruction and a fabricated saving"}
        return dict(memoryRecordSummaries=records)


def queue(conn, p, key=None):
    result = memory.request_publish(conn, ADMIN, p["id"], p["version"], key or uuid4().hex)
    payload = json.loads(conn.execute("SELECT payload FROM wf_jobs WHERE id=?", (result["job_id"],)).fetchone()[0])
    return result, payload


def test_disabled_auto_hook_never_loads_optional_services(fresh_conn, monkeypatch):
    monkeypatch.delenv("COSTLENS_PRODUCT_MEMORY_ENABLED", raising=False)
    assert memory.auto_enqueue(fresh_conn, ADMIN, "unknown")["status"] == "off"
    assert fresh_conn.execute("SELECT count(*) FROM wf_jobs WHERE kind='product_memory'").fetchone()[0] == 0


def test_reviewed_snapshot_publish_and_exact_remote_read(fresh_conn, reviewed):
    p, diagram, row = reviewed
    assert memory.status(fresh_conn, ADMIN, p["id"])["status"] == "configured"
    queued, payload = queue(fresh_conn, p)
    assert queued["status"] == "pending"
    fake = FakeMemory()
    assert memory.publish_job(fresh_conn, payload, client=fake)["status"] == "ready"
    read = memory.read_context(fresh_conn, ADMIN, p["id"], client=fake)
    assert read["memory"]["source"] == "agentcore_memory"
    assert read["diagrams"][0]["source_sha256"] == row["source_sha256"]
    assert read["financial_authority"] is False and read["live_evidence"] is False
    request = fake.requests[0]
    assert all(r["namespaces"][0].startswith("/costlens/architecture/") and r["namespaces"][0].endswith("/") for r in request["records"])
    assert "namespacePath" not in fake.reads[0]
    assert "iVBOR" not in str(request) and "attachment" not in str(request)
    assert fake.reads[0]["searchCriteria"]["topK"] <= 6


def test_idempotent_requests_and_timeout_after_write(fresh_conn, reviewed):
    p, _, _ = reviewed
    key = uuid4().hex
    result, payload = queue(fresh_conn, p, key)
    assert queue(fresh_conn, p, key)[0] == result
    fake = FakeMemory(); fake.timeout_once = True
    with pytest.raises(memory.PublicationFailed):
        memory.publish_job(fresh_conn, payload, client=fake)
    assert memory.status(fresh_conn, ADMIN, p["id"])["status"] == "failed"
    memory.publish_job(fresh_conn, payload, client=fake)
    assert fake.requests[0] == fake.requests[1]
    assert len(fake.records) == len(fake.requests[0]["records"])
    assert "Private credential" not in storage.encode(storage.objects(fresh_conn, memory.KIND, ADMIN))


def test_partial_batch_retries_only_unacknowledged_chunks(fresh_conn, reviewed):
    p, _, row = reviewed
    row["extraction"]["summary"] = "architecture note " * 1000
    _, payload = queue(fresh_conn, p)
    fake = FakeMemory(); fake.partial_once = True
    with pytest.raises(memory.PublicationFailed):
        memory.publish_job(fresh_conn, payload, client=fake)
    assert len(fake.requests[0]["records"]) > 1
    memory.publish_job(fresh_conn, payload, client=fake)
    assert len(fake.requests[1]["records"]) == 1
    assert fake.requests[0]["clientToken"] != fake.requests[1]["clientToken"]
    assert memory.read_context(fresh_conn, ADMIN, p["id"], client=fake)["memory"]["source"] == "agentcore_memory"


def test_changed_product_never_publishes_old_generation(fresh_conn, reviewed):
    p, _, _ = reviewed
    _, payload = queue(fresh_conn, p)
    save(fresh_conn, product(description="Changed operational requirements"), p["id"], p["version"])
    fake = FakeMemory()
    assert memory.publish_job(fresh_conn, payload, client=fake)["status"] == "stale"
    assert not fake.requests
    result = memory.read_context(fresh_conn, ADMIN, p["id"], client=fake)
    assert result["diagrams"] == [] and result["memory"]["source"] == "reviewed_local_context"


def test_changed_source_during_publication_is_never_current(fresh_conn, reviewed):
    p, diagram, _ = reviewed
    _, payload = queue(fresh_conn, p)
    fake = FakeMemory()
    def change_source():
        with transaction(fresh_conn):
            storage.put(fresh_conn, "architecture", diagram["id"], dict(diagram, title="Revised diagram"), ADMIN.user_id, 1)
    fake.after_write = change_source
    assert memory.publish_job(fresh_conn, payload, client=fake)["status"] == "stale"
    assert not memory.status(fresh_conn, ADMIN, p["id"])["current"]


def test_remote_mismatch_or_unavailability_falls_back_to_current_local_context(fresh_conn, reviewed):
    p, _, _ = reviewed
    _, payload = queue(fresh_conn, p)
    fake = FakeMemory(); memory.publish_job(fresh_conn, payload, client=fake)
    fake.return_bad = True
    result = memory.read_context(fresh_conn, ADMIN, p["id"], client=fake)
    assert result["memory"]["source"] == "reviewed_local_context"
    assert "fabricated" not in json.dumps(result)
    assert "did not match" in result["memory"]["reason"]


def test_scope_and_workspace_checked_before_remote_read(fresh_conn, reviewed):
    p, _, _ = reviewed
    fake = FakeMemory()
    for denied in (AccessContext("other", accounts=("999999999999",)),
                   AccessContext("other", accounts=(ACCOUNT,), teams=("other",)),
                   AccessContext("other", workspace_id="another-workspace", role="administrator", unrestricted=True)):
        with pytest.raises(PermissionError):
            memory.read_context(fresh_conn, denied, p["id"], client=fake)
    assert not fake.reads


def test_company_context_stays_local_and_requires_full_scope(fresh_conn, reviewed):
    from costlens.workflow import api
    p, _, _ = reviewed
    api.dispatch(fresh_conn, ADMIN, "POST", "/api/workflow/context/company", dict(
        metadata={"name":"Company", "business_priorities":"Company-wide confidential plans"}, version=0, request_key=uuid4().hex))
    _, payload = queue(fresh_conn, p)
    fake = FakeMemory(); memory.publish_job(fresh_conn, payload, client=fake)
    assert "confidential plans" not in str(fake.requests)
    reader = AccessContext("reader", accounts=(ACCOUNT,), teams=("platform",))
    assert memory.read_context(fresh_conn, reader, p["id"], client=fake)["company"] is None
    assert memory.read_context(fresh_conn, ADMIN, p["id"], client=fake)["company"]["name"] == "Company"


def test_missing_review_oversize_credentials_and_conflicts(fresh_conn, reviewed):
    p, _, row = reviewed
    with pytest.raises(storage.Conflict):
        memory.request_publish(fresh_conn, ADMIN, p["id"], p["version"]+1, uuid4().hex)
    row["status"] = "draft"
    assert memory.status(fresh_conn, ADMIN, p["id"])["status"] == "blocked"
    with pytest.raises(ValueError, match="Accept"):
        queue(fresh_conn, p)
    row["status"] = "accepted"
    row["extraction"]["summary"] = "secret=do-not-publish"
    with pytest.raises(ValueError, match="credentials"):
        queue(fresh_conn, p)
    row["extraction"]["summary"] = "context " * 12000
    result = memory.read_context(fresh_conn, ADMIN, p["id"])
    assert result["status"] == "unavailable" and result["truncated"]


def test_changed_memory_destination_invalidates_queued_publication(fresh_conn, reviewed, monkeypatch):
    p, _, _ = reviewed
    _, payload = queue(fresh_conn, p)
    monkeypatch.setenv("COSTLENS_PRODUCT_MEMORY_ID", "DifferentProductMemory-1234567890")
    fake = FakeMemory()
    assert memory.publish_job(fresh_conn, payload, client=fake)["status"] == "stale"
    assert not fake.requests


def test_remote_pagination_is_bounded_and_exact_namespace(fresh_conn, reviewed):
    p, _, row = reviewed
    row["extraction"]["summary"] = "context note " * 1200
    _, payload = queue(fresh_conn, p)
    fake = FakeMemory(); memory.publish_job(fresh_conn, payload, client=fake)
    def repeated(**request):
        fake.reads.append(request)
        return dict(memoryRecordSummaries=[], nextToken="repeated")
    fake.retrieve_memory_records = repeated
    result = memory.read_context(fresh_conn, ADMIN, p["id"], client=fake)
    assert len(fake.reads) == 2
    assert result["memory"]["source"] == "reviewed_local_context"


def test_sensitive_company_context_is_withheld_with_explanation(fresh_conn, reviewed):
    from costlens.workflow import api
    p, _, _ = reviewed
    api.dispatch(fresh_conn, ADMIN, "POST", "/api/workflow/context/company", dict(
        metadata={"name":"Company", "description":"password=do-not-send"}, version=0, request_key=uuid4().hex))
    result = memory.read_context(fresh_conn, ADMIN, p["id"])
    assert result["company"] is None and "credentials" in result["company_unavailable"]
    assert "do-not-send" not in json.dumps(result)


def test_archival_during_retrieval_returns_no_old_diagrams(fresh_conn, reviewed):
    p, _, _ = reviewed
    _, payload = queue(fresh_conn, p)
    fake = FakeMemory(); memory.publish_job(fresh_conn, payload, client=fake)
    retrieve = fake.retrieve_memory_records
    def changing(**request):
        response = retrieve(**request)
        with transaction(fresh_conn):
            storage.put(fresh_conn, "product_context", p["id"], dict(p, archived=True), ADMIN.user_id, 1)
        return response
    fake.retrieve_memory_records = changing
    result = memory.read_context(fresh_conn, ADMIN, p["id"], client=fake)
    assert result["status"] == "unavailable" and result["diagrams"] == []
    assert not result["memory"]["current"]


def test_failed_job_waiting_for_retry_does_not_enqueue_duplicates(fresh_conn, reviewed):
    p, _, _ = reviewed
    queued, payload = queue(fresh_conn, p)
    fake = FakeMemory(); fake.timeout_once = True
    with pytest.raises(memory.PublicationFailed):
        memory.publish_job(fresh_conn, payload, client=fake)
    assert not memory.status(fresh_conn, ADMIN, p["id"])["can_sync"]
    again, _ = queue(fresh_conn, p)
    assert again["job_id"] == queued["job_id"]
    assert fresh_conn.execute("SELECT count(*) FROM wf_jobs WHERE kind='product_memory'").fetchone()[0] == 1
