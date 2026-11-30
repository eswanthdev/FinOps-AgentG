import base64
from datetime import date, timedelta
from uuid import uuid4

import pytest

from costlens.store import transaction, connect
from costlens.workflow import api, architecture, storage, triage
from costlens.workflow.access import AccessContext
from tests.test_triage import ADMIN, ACCOUNT, resource, save as triage_save

PNG = base64.b64decode("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+j5N8AAAAASUVORK5CYII=")


def metadata(**changes):
    row = dict(title="Payments network",category="shared_network",product="Payments",owner="Network team",
               account_ids=[ACCOUNT],team="platform",services=["ebs"],resource_ids=[],notes="Review the shared VPC dependency.",
               url="https://example.com/architecture",reviewed_on=date.today().isoformat(),review_after_days=90,archived=False)
    return {**row,**changes}


def save(conn, meta=None, attachment=None, identity=None, version=0, context=ADMIN, key=None):
    body = dict(metadata=meta or metadata(),version=version,request_key=key or uuid4().hex)
    if attachment is not None:
        body["attachment"] = attachment
    return api.dispatch(conn,context,"POST","/api/workflow/architecture"+("/"+identity if identity else ""),body)


def image_upload():
    return dict(name="payments.png",mime="image/png",data=base64.b64encode(PNG).decode())


def test_upload_retrieve_versions_idempotency_and_restart(fresh_conn):
    key=uuid4().hex
    row=save(fresh_conn,attachment=image_upload(),key=key)
    assert save(fresh_conn,attachment=image_upload(),key=key) == row
    assert architecture.file_content(fresh_conn,ADMIN,row["id"]) == ("image/png",PNG)
    assert "data" not in row["attachment"]
    assert "iVBOR" not in fresh_conn.execute("SELECT result FROM wf_requests WHERE request_key=?",(key,)).fetchone()[0]
    changed=save(fresh_conn,metadata(title="Payments overview"),identity=row["id"],version=row["version"])
    assert changed["attachment"] == row["attachment"]
    with pytest.raises(storage.Conflict):
        save(fresh_conn,identity=row["id"],version=1)
    other=connect(fresh_conn.execute("PRAGMA database_list").fetchone()[2])
    try:
        assert architecture.file_content(other,ADMIN,row["id"])[1] == PNG
        detail=api.dispatch(other,ADMIN,"GET","/api/workflow/architecture/"+row["id"])
        assert len(detail["history"]) == 2
    finally:
        other.close()


def test_multi_account_diagrams_require_every_account_and_team(fresh_conn):
    row=save(fresh_conn,metadata(account_ids=[ACCOUNT,"999999999999"]),image_upload())
    viewer=AccessContext("reader",accounts=(ACCOUNT,),teams=("platform",))
    assert architecture.visible(fresh_conn,viewer) == []
    with pytest.raises(PermissionError):
        architecture.file_content(fresh_conn,viewer,row["id"])
    reader=AccessContext("reader",accounts=(ACCOUNT,"999999999999"),teams=("platform",))
    assert len(architecture.visible(fresh_conn,reader)) == 1
    with pytest.raises(PermissionError):
        save(fresh_conn,context=reader)
    operator=AccessContext("writer",role="operator",accounts=(ACCOUNT,),teams=("platform",))
    with pytest.raises(PermissionError):
        save(fresh_conn,metadata(account_ids=[ACCOUNT,"999999999999"]),context=operator)


def test_saved_triage_cannot_leak_multi_account_architecture(fresh_conn):
    res=resource(fresh_conn)
    save(fresh_conn,metadata(account_ids=[ACCOUNT,"999999999999"],notes="Shared organization topology"))
    case=triage_save(fresh_conn,"resource",res["id"])
    viewer=AccessContext("reader",accounts=(ACCOUNT,),teams=("platform",))
    with pytest.raises(PermissionError):
        triage.current(fresh_conn,viewer,case)
    assert api.dispatch(fresh_conn,viewer,"GET","/api/workflow/triage")["records"] == []
    preview=triage.assess(fresh_conn,viewer,"resource",res["id"])
    assert preview["architecture"]["records"] == []


def test_transactional_backup_retains_diagram_files(fresh_conn,tmp_path):
    row=save(fresh_conn,attachment=image_upload())
    destination=tmp_path/"architecture-backup.sqlite"
    storage.backup(fresh_conn,destination)
    restored=connect(destination)
    try:
        assert architecture.file_content(restored,ADMIN,row["id"]) == ("image/png",PNG)
        assert restored.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
    finally:
        restored.close()


@pytest.mark.parametrize("change",[dict(url="javascript:alert(1)"),dict(url="https://user:secret@example.com/x"),
    dict(account_ids=["*"]),dict(reviewed_on=(date.today()+timedelta(days=1)).isoformat()),dict(category=[]),dict(review_after_days=0)])
def test_invalid_metadata(fresh_conn,change):
    with pytest.raises(ValueError):
        save(fresh_conn,metadata(**change))


@pytest.mark.parametrize("attachment",[
    dict(name="x.svg",mime="image/svg+xml",data=base64.b64encode(b"<svg/>").decode()),
    dict(name="x.png",mime="image/png",data=base64.b64encode(b"<script>alert(1)</script>").decode()),
    dict(name="../x.png",mime="image/png",data=base64.b64encode(PNG).decode()),
    dict(name="x.png",mime="image/png",data="not base64"),
])
def test_active_content_and_invalid_uploads_rejected(fresh_conn,attachment):
    with pytest.raises(ValueError):
        save(fresh_conn,attachment=attachment)
    assert fresh_conn.execute("SELECT COUNT(*) FROM wf_files").fetchone()[0] == 0


def test_references_are_scoped_matched_and_invalidate_triage(fresh_conn):
    res=resource(fresh_conn)
    old=triage_save(fresh_conn,"resource",res["id"])
    diagram=save(fresh_conn,metadata(reviewed_on=(date.today()-timedelta(days=100)).isoformat()))
    row=triage.assess(fresh_conn,ADMIN,"resource",res["id"])
    assert row["architecture"]["records"][0]["id"] == diagram["id"]
    assert any("outdated diagrams" in q for q in row["questions"])
    assert triage.current(fresh_conn,ADMIN,old)["outdated"]
    assert architecture.related(fresh_conn,ADMIN,ACCOUNT,"rds","db-1")["records"] == []
    save(fresh_conn,metadata(archived=True),identity=diagram["id"],version=diagram["version"])
    assert architecture.related(fresh_conn,ADMIN,ACCOUNT,"ebs",res["resource_id"])["records"] == []


def test_deep_handoff_includes_notes_not_file_data(fresh_conn,monkeypatch):
    monkeypatch.setattr("costlens.agent.orchestrator.model_mode",lambda:{"mode":"model"})
    res=resource(fresh_conn)
    save(fresh_conn,attachment=image_upload())
    saved=triage_save(fresh_conn,"resource",res["id"])
    result=api.dispatch(fresh_conn,ADMIN,"POST",f"/api/workflow/triage/{saved['id']}/handoff",dict(version=saved["version"],request_key=uuid4().hex))
    assert "shared VPC dependency" in result["question"]
    assert "unverified reference data" in result["question"] and "iVBOR" not in result["question"]
