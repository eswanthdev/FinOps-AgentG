from uuid import uuid4

import pytest

from costlens.store import connect, transaction
from costlens.workflow import api, architecture, context as catalog, storage, triage
from costlens.workflow.access import AccessContext
from tests.test_architecture import metadata as diagram_metadata, save as save_diagram, image_upload
from tests.test_triage import ADMIN, ACCOUNT, resource, save as save_triage


def product(**changes):
    return dict(name="Payments", owner="Payments team", account_ids=[ACCOUNT], team="platform",
                availability_target="99.95%", recovery_requirements="Keep the recovery replica", **changes)


def save(conn, metadata=None, identity=None, version=0, context=ADMIN, key=None):
    return api.dispatch(conn, context, "POST", "/api/workflow/context/products" + ("/"+identity if identity else ""),
                        dict(metadata=metadata or product(), version=version, request_key=key or uuid4().hex))


def test_company_scope_versions_and_workspace(fresh_conn):
    body = dict(metadata=dict(name="Example company", description="Payments platform", business_priorities="Growth"),
                version=0, request_key=uuid4().hex)
    row = api.dispatch(fresh_conn, ADMIN, "POST", "/api/workflow/context/company", body)
    assert row["evidence_type"] == "documented"
    assert api.dispatch(fresh_conn, ADMIN, "POST", "/api/workflow/context/company", body) == row
    restricted = AccessContext("reader", accounts=(ACCOUNT,))
    assert catalog.company(fresh_conn, restricted)["record"] is None
    other = AccessContext("admin", "other-company", "administrator", unrestricted=True)
    assert catalog.company(fresh_conn, other)["record"] is None
    with pytest.raises(PermissionError):
        api.dispatch(fresh_conn, restricted, "POST", "/api/workflow/context/company", body)
    with pytest.raises(storage.Conflict):
        api.dispatch(fresh_conn, ADMIN, "POST", "/api/workflow/context/company", dict(body, request_key=uuid4().hex))


def test_product_idempotence_concurrent_edits_history_and_restart(fresh_conn):
    key = uuid4().hex
    row = save(fresh_conn, key=key)
    assert save(fresh_conn, key=key) == row
    changed = save(fresh_conn, product(description="Updated context"), row["id"], 1)
    assert changed["version"] == 2
    with pytest.raises(storage.Conflict):
        save(fresh_conn, identity=row["id"], version=1)
    reopened = connect(fresh_conn.execute("PRAGMA database_list").fetchone()[2])
    try:
        result = api.dispatch(reopened, ADMIN, "GET", "/api/workflow/context/products/"+row["id"])
        assert result["record"]["description"] == "Updated context"
        assert len(result["history"]) == 2
    finally:
        reopened.close()


def test_product_all_account_team_workspace_scope(fresh_conn):
    row = save(fresh_conn, {**product(), "account_ids": [ACCOUNT, "999999999999"]})
    reader = AccessContext("reader", accounts=(ACCOUNT,), teams=("platform",))
    assert catalog.products(fresh_conn, reader) == []
    with pytest.raises(PermissionError):
        catalog.product_evidence(fresh_conn, reader, row["id"])
    reader = AccessContext("reader", accounts=(ACCOUNT, "999999999999"), teams=("different",))
    assert catalog.products(fresh_conn, reader) == []
    foreign = AccessContext("admin", "other-company", "administrator", unrestricted=True)
    assert catalog.products(fresh_conn, foreign) == []
    with pytest.raises(PermissionError):
        save(fresh_conn, identity=row["id"], version=1, context=foreign)
    with pytest.raises(PermissionError):
        save(fresh_conn, context=AccessContext("viewer", accounts=(ACCOUNT,), teams=("platform",)))


@pytest.mark.parametrize("change", [
    {"repository_url": "https://user:secret@example.com/repo"}, {"repository_url": "https://example.com/repo?token=x"},
    {"repository_url": "javascript:alert(1)"}, {"iac_path": "../outside"}, {"iac_path": "C:\\private"},
    {"account_ids": ["*"]}, {"account_ids": []}, {"archived": "false"}, {"owner": ""},
    {"name": []}, {"unexpected": "x"},
])
def test_product_metadata_validation(fresh_conn, change):
    with pytest.raises(ValueError):
        save(fresh_conn, {**product(), **change})
    assert catalog.products(fresh_conn, ADMIN) == []


def test_diagram_product_association_and_triage_freshness(fresh_conn):
    res = resource(fresh_conn)
    row = save(fresh_conn)
    diagram = save_diagram(fresh_conn, diagram_metadata(product_id=row["id"]), image_upload())
    assessment = save_triage(fresh_conn, "resource", res["id"])
    note = assessment["architecture"]["records"][0]["product_context"]
    assert note["recovery_requirements"] == "Keep the recovery replica"
    assert note["evidence_type"] == "documented"
    save(fresh_conn, product(description="Updated requirements"), row["id"], 1)
    assert triage.current(fresh_conn, ADMIN, assessment)["outdated"]
    with pytest.raises(ValueError, match="Unlink"):
        save(fresh_conn, {**product(), "account_ids": [ACCOUNT, "999999999999"]}, row["id"], 2)
    # Older diagram clients preserve an existing product association.
    edited = save_diagram(fresh_conn, diagram_metadata(title="Revised diagram"), identity=diagram["id"], version=1)
    assert edited["product_id"] == row["id"]


def test_saved_triage_does_not_leak_broader_product_context(fresh_conn):
    res = resource(fresh_conn)
    row = save(fresh_conn, {**product(), "account_ids": [ACCOUNT, "999999999999"]})
    save_diagram(fresh_conn, diagram_metadata(product_id=row["id"]))
    saved = save_triage(fresh_conn, "resource", res["id"])
    reader = AccessContext("reader", accounts=(ACCOUNT,), teams=("platform",))
    assert "product_context" not in architecture.related(fresh_conn, reader, ACCOUNT, "ebs", res["resource_id"])["records"][0]
    with pytest.raises(PermissionError):
        triage.current(fresh_conn, reader, saved)


def test_diagram_cannot_link_mismatched_or_archived_product(fresh_conn):
    row = save(fresh_conn)
    with pytest.raises(ValueError):
        save_diagram(fresh_conn, diagram_metadata(product_id=row["id"], team="other"))
    with pytest.raises(ValueError):
        save_diagram(fresh_conn, diagram_metadata(product_id=row["id"], account_ids=["999999999999"]))
    save(fresh_conn, product(archived=True), row["id"], 1)
    with pytest.raises(ValueError, match="active product"):
        save_diagram(fresh_conn, diagram_metadata(product_id=row["id"]))


def test_saved_product_context_keeps_original_scope_after_narrowing(fresh_conn):
    res = resource(fresh_conn)
    row = save(fresh_conn, {**product(), "account_ids": [ACCOUNT, "999999999999"], "notes": "Private shared context"})
    diagram = save_diagram(fresh_conn, diagram_metadata(product_id=row["id"]))
    saved = save_triage(fresh_conn, "resource", res["id"])
    save_diagram(fresh_conn, diagram_metadata(product_id=""), identity=diagram["id"], version=1)
    save(fresh_conn, product(), row["id"], 1)
    reader = AccessContext("reader", accounts=(ACCOUNT,), teams=("platform",))
    with pytest.raises(PermissionError):
        triage.current(fresh_conn, reader, saved)


def test_archived_product_is_not_current_triage_context(fresh_conn):
    res = resource(fresh_conn)
    row = save(fresh_conn)
    save_diagram(fresh_conn, diagram_metadata(product_id=row["id"]))
    saved = save_triage(fresh_conn, "resource", res["id"])
    save(fresh_conn, product(archived=True), row["id"], 1)
    assert triage.current(fresh_conn, ADMIN, saved)["outdated"]
    current = architecture.related(fresh_conn, ADMIN, ACCOUNT, "ebs", res["resource_id"])
    assert "product_context" not in current["records"][0]


def test_saved_diagram_notes_keep_original_scope_after_narrowing(fresh_conn):
    res = resource(fresh_conn)
    diagram = save_diagram(fresh_conn, diagram_metadata(account_ids=[ACCOUNT, "999999999999"]))
    saved = save_triage(fresh_conn, "resource", res["id"])
    save_diagram(fresh_conn, diagram_metadata(), identity=diagram["id"], version=1)
    reader = AccessContext("reader", accounts=(ACCOUNT,), teams=("platform",))
    with pytest.raises(PermissionError):
        triage.current(fresh_conn, reader, saved)


def test_context_is_behind_architecture_release_flag(fresh_conn, monkeypatch):
    monkeypatch.setenv("COSTLENS_WORKFLOW_STAGES", "foundations,actions")
    with pytest.raises(PermissionError):
        api.dispatch(fresh_conn, ADMIN, "GET", "/api/workflow/context/products")


def test_backup_preserves_company_products_and_linked_diagrams(fresh_conn, tmp_path):
    row = save(fresh_conn)
    diagram = save_diagram(fresh_conn, diagram_metadata(product_id=row["id"]), image_upload())
    path = tmp_path / "context-backup.sqlite"
    storage.backup(fresh_conn, path)
    restored = connect(path)
    try:
        assert catalog.products(restored, ADMIN)[0]["id"] == row["id"]
        assert architecture.file_content(restored, ADMIN, diagram["id"])[0] == "image/png"
    finally:
        restored.close()
