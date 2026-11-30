from datetime import datetime, timedelta, timezone
from uuid import uuid4

import pytest

from costlens.store import transaction, connect
from costlens.workflow import api, storage, resources, triage, governance, actions
from costlens.workflow.access import AccessContext

ADMIN = AccessContext("alice", role="administrator", unrestricted=True)
ACCOUNT = "123456789012"


def resource(conn, **changes):
    data = dict(account_id=ACCOUNT, region="eu-central-1", resource_id="vol-triage", service="ebs", team="platform",
                observed_at=datetime.now(timezone.utc).isoformat(), source="AWS configuration API", facts={"volume_type":"gp2"})
    data.update(changes)
    with transaction(conn):
        return resources.record(conn, ADMIN, data)


def opportunity(conn, res, **changes):
    row = dict(account_id=ACCOUNT, region="eu-central-1", resource_id=res["resource_id"], service="ebs", team="platform",
               observed_at=res["observed_at"], title="Review gp2", action="Migrate", recommended="gp3", counted=True,
               savings_nanos=1100_000_000_000, blockers=[], risks=[], resource_key=res["id"])
    row.update(changes)
    with transaction(conn):
        return storage.put(conn, "finding", uuid4().hex, row, "source")


def save(conn, source, source_id, version=0, context=ADMIN, key=None):
    return api.dispatch(conn, context, "POST", "/api/workflow/triage", dict(source=source, source_id=source_id,
                        version=version, request_key=key or uuid4().hex))


def test_quick_assessment_is_grounded_and_does_not_make_decisions(fresh_conn):
    res = resource(fresh_conn)
    finding = opportunity(fresh_conn, res)
    result = triage.assess(fresh_conn, ADMIN, "optimize", finding["id"])
    assert result["outcome"] == "review" and result["priority"] == "high"
    assert result["impact"] == dict(monthly_nanos=1100_000_000_000, currency="USD", kind="counted_estimate", verified=False)
    assert result["model_calls"] == result["infrastructure_changes"] == 0
    assert storage.objects(fresh_conn, "action", ADMIN) == []
    assert storage.objects(fresh_conn, "triage", ADMIN) == []


def test_configuration_only_and_provider_estimate_are_not_verified_savings(fresh_conn):
    res = resource(fresh_conn)
    finding = opportunity(fresh_conn, res, counted=False, savings_nanos=None)
    result = triage.assess(fresh_conn, ADMIN, "optimize", finding["id"])
    assert result["impact"]["monthly_nanos"] is None and result["priority"] == "unknown"
    claim = opportunity(fresh_conn, res, counted=False, source_claim_nanos=9_000_000_000)
    result = triage.assess(fresh_conn, ADMIN, "optimize", claim["id"])
    assert result["outcome"] == "investigate" and result["impact"]["kind"] == "provider_estimate"


@pytest.mark.parametrize("change", [dict(observed_at="2020-01-01T00:00:00Z"),
    dict(source_health={"AWS configuration API":False}), dict(observed_at="2099-01-01T00:00:00Z")])
def test_failed_stale_and_future_observations_need_evidence(fresh_conn, change):
    res = resource(fresh_conn, **change)
    result = triage.assess(fresh_conn, ADMIN, "resource", res["id"])
    assert result["outcome"] == "needs_evidence" and result["evidence_gaps"]


def test_missing_configuration_is_not_no_opportunity(fresh_conn):
    finding = opportunity(fresh_conn, dict(resource_id="vol-missing", id="missing", observed_at="2026-11-23"))
    result=triage.assess(fresh_conn, ADMIN, "optimize", finding["id"])
    assert result["outcome"] == "needs_evidence"
    assert any("configuration is unavailable" in gap for gap in result["evidence_gaps"])


def test_foreign_currency_is_not_mislabeled_usd(fresh_conn):
    res=resource(fresh_conn)
    finding=opportunity(fresh_conn,res,currency="EUR")
    result=triage.assess(fresh_conn,ADMIN,"optimize",finding["id"])
    assert result["impact"]["monthly_nanos"] is None and result["priority"] == "unknown"


def test_disappearing_finding_does_not_establish_resolution(fresh_conn):
    res=resource(fresh_conn)
    finding=opportunity(fresh_conn,res)
    saved=save(fresh_conn,"optimize",finding["id"])
    with transaction(fresh_conn):
        fresh_conn.execute("DELETE FROM wf_objects WHERE kind='finding' AND id=?",(finding["id"],))
    result=triage.current(fresh_conn,ADMIN,saved)
    assert result["outdated"] and "does not establish resolution" in result["current_reason"]


def test_synthetic_evidence_is_labeled_but_source_failure_still_blocks(fresh_conn):
    res = resource(fresh_conn, synthetic=True, observed_at="2020-01-01T00:00:00Z")
    assert triage.assess(fresh_conn, ADMIN, "resource", res["id"])["synthetic"]
    res = resource(fresh_conn, synthetic=True, source_health={"AWS configuration API":False})
    assert triage.assess(fresh_conn, ADMIN, "resource", res["id"])["outcome"] == "needs_evidence"


def test_existing_action_is_linked_without_duplication(fresh_conn):
    res = resource(fresh_conn)
    finding = opportunity(fresh_conn, res)
    with transaction(fresh_conn):
        action = actions.create(fresh_conn, ADMIN, finding)
        action = actions.update(fresh_conn, ADMIN, action["id"], action["version"], {"owner":"sam"})
    row = save(fresh_conn, "optimize", finding["id"])
    assert row["outcome"] == "tracked" and row["owner"] == "sam"
    assert row["related_actions"][0]["id"] == action["id"]
    assert len(storage.objects(fresh_conn, "action", ADMIN)) == 1


def test_persistence_versions_idempotency_and_restart(fresh_conn):
    res = resource(fresh_conn)
    key = uuid4().hex
    first = save(fresh_conn, "resource", res["id"], key=key)
    assert save(fresh_conn, "resource", res["id"], key=key) == first
    with pytest.raises(storage.Conflict):
        save(fresh_conn, "resource", res["id"])
    second = save(fresh_conn, "resource", res["id"], version=first["version"])
    other = connect(fresh_conn.execute("PRAGMA database_list").fetchone()[2])
    try:
        assert storage.get(other, "triage", first["id"])["version"] == second["version"] == 2
    finally:
        other.close()


def test_account_team_authorization_and_saved_scope_changes(fresh_conn):
    res = resource(fresh_conn)
    viewer = AccessContext("reader", accounts=(ACCOUNT,), teams=("platform",))
    assert triage.assess(fresh_conn, viewer, "resource", res["id"])["can_save"] is False
    with pytest.raises(PermissionError):
        save(fresh_conn, "resource", res["id"], context=viewer)
    for user in (AccessContext("wrong", accounts=("999999999999",)), AccessContext("wrong", accounts=(ACCOUNT,), teams=("other",))):
        with pytest.raises(PermissionError):
            triage.assess(fresh_conn, user, "resource", res["id"])
    saved = save(fresh_conn, "resource", res["id"])
    resource(fresh_conn, team="other")
    with pytest.raises(PermissionError):
        triage.current(fresh_conn, viewer, saved)
    assert api.dispatch(fresh_conn, viewer, "GET", "/api/workflow/triage")["records"] == []


def test_evidence_change_invalidates_assessment_and_handoff(fresh_conn, monkeypatch):
    monkeypatch.setattr("costlens.agent.orchestrator.model_mode", lambda: {"mode":"model"})
    res = resource(fresh_conn)
    saved = save(fresh_conn, "resource", res["id"])
    assert not triage.current(fresh_conn, ADMIN, saved)["outdated"]
    resource(fresh_conn, facts={"volume_type":"gp3"})
    assert triage.current(fresh_conn, ADMIN, saved)["outdated"]
    with pytest.raises(storage.Conflict, match="Evidence changed"):
        api.dispatch(fresh_conn, ADMIN, "POST", f"/api/workflow/triage/{saved['id']}/handoff",
                     dict(version=saved["version"], request_key=uuid4().hex))


def test_handoff_is_explicit_scoped_and_idempotent(fresh_conn, monkeypatch):
    monkeypatch.setattr("costlens.agent.orchestrator.model_mode", lambda: {"mode":"model"})
    res = resource(fresh_conn)
    saved = save(fresh_conn, "resource", res["id"])
    body = dict(version=saved["version"], request_key=uuid4().hex)
    path = f"/api/workflow/triage/{saved['id']}/handoff"
    result = api.dispatch(fresh_conn, ADMIN, "POST", path, body)
    assert ACCOUNT in result["question"] and res["resource_id"] in result["question"]
    assert result["handoff"]["status"] == "requested"
    assert api.dispatch(fresh_conn, ADMIN, "POST", path, body) == result
    restricted = AccessContext("operator", role="operator", accounts=(ACCOUNT,), teams=("platform",))
    with pytest.raises(PermissionError):
        api.dispatch(fresh_conn, restricted, "POST", path, dict(version=result["version"],request_key=uuid4().hex))


def test_forged_assessment_and_disabled_stage_are_rejected(fresh_conn, monkeypatch):
    res = resource(fresh_conn)
    with pytest.raises(ValueError):
        api.dispatch(fresh_conn, ADMIN, "POST", "/api/workflow/triage", dict(source="resource", source_id=res["id"],
                     version=0, request_key=uuid4().hex, outcome="review"))
    monkeypatch.setenv("COSTLENS_WORKFLOW_STAGES", "foundations,resources")
    with pytest.raises(PermissionError):
        api.dispatch(fresh_conn, ADMIN, "GET", "/api/workflow/triage")


def test_policy_changes_and_expired_exceptions_require_reevaluation(fresh_conn):
    res = resource(fresh_conn)
    spec = governance.compile_instruction("mark all gp2 volumes as non-compliant")
    with transaction(fresh_conn):
        policy = governance.save(fresh_conn, ADMIN, "mark all gp2 volumes as non-compliant", spec, activate=True)
        violation = governance.evaluate(fresh_conn, ADMIN)[0]
    assert triage.assess(fresh_conn, ADMIN, "govern", violation["id"])["outcome"] == "review"
    resource(fresh_conn, facts={"volume_type":"gp3"})
    assert triage.assess(fresh_conn, ADMIN, "govern", violation["id"])["outcome"] == "needs_evidence"
    with transaction(fresh_conn):
        governance.evaluate(fresh_conn, ADMIN)
    assert triage.assess(fresh_conn, ADMIN, "govern", violation["id"])["outcome"] == "monitor"
    resource(fresh_conn, facts={"volume_type":"gp2"})
    with transaction(fresh_conn):
        violation = governance.evaluate(fresh_conn, ADMIN)[0]
        governance.exception(fresh_conn, ADMIN, violation["id"], "sam", "Migration scheduled", datetime.now().date().isoformat())
        governance.evaluate(fresh_conn, ADMIN)
    future = datetime.now(timezone.utc) + timedelta(days=1)
    assert any("exception expired" in g for g in triage.assess(fresh_conn, ADMIN, "govern", violation["id"], now=future)["evidence_gaps"])
