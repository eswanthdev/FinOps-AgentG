"""Release boundaries and the complete gp2 remediation workflow."""
import json
from datetime import datetime, timezone, timedelta, date
from fractions import Fraction
import pytest
from costlens.store import transaction
from costlens.workflow import actions, storage, governance, resources, savings, operations, plan_review, normalization
from costlens.workflow.access import AccessContext
from costlens.workflow.tools import from_wire
from tests.test_workflow import ADMIN, ACCOUNT, finding, create, update


def test_idempotency_reply_does_not_survive_access_change(fresh_conn):
    storage.mutate(fresh_conn, ADMIN, "request-one", {}, lambda: actions.create(fresh_conn, ADMIN, finding()))
    limited = AccessContext("alice", role="operator", accounts=("999999999999",))
    with pytest.raises(storage.Conflict):
        storage.mutate(fresh_conn, limited, "request-one", {}, lambda: None)


@pytest.mark.parametrize("bad", [{"unrestricted": "false"}, {"accounts": ACCOUNT}, {"teams": "platform"}, {"role": "root"}])
def test_wire_scope_cannot_coerce_privileges(bad):
    with pytest.raises(PermissionError):
        from_wire({**ADMIN.to_dict(), **bad})


def test_stale_configuration_cannot_resolve_a_violation():
    spec = governance.compile_instruction("mark all gp2 volumes as non-compliant")
    row = dict(id="v", account_id=ACCOUNT, resource_id="v", service="ebs", facts={"volume_type": "gp3"}, observed_at="2020-01-01")
    result = governance.preview(spec, [row])["results"][0]
    assert result["result"] == "unknown" and "stale" in result["missing_reason"]


def test_report_refresh_cannot_overwrite_new_live_configuration(fresh_conn):
    current = datetime.now(timezone.utc).isoformat()
    with transaction(fresh_conn):
        row = resources.record(fresh_conn, ADMIN, dict(account_id=ACCOUNT, resource_id="vol-1", service="ebs", region="eu-central-1", facts={"volume_type": "gp3"}, observed_at=current, source="AWS", relationships=[{"kind": "attached", "resource_id": "i-1"}]))
    old = dict(row, facts={"volume_type": "gp2", "size_gib": 100}, source="old-report", observed_at="2020-01-01", relationships=[])
    merged = resources.merge(row, old)
    assert merged["facts"]["volume_type"] == "gp3" and merged["relationships"] == row["relationships"]
    assert merged["fact_observed_at"]["size_gib"] == "2020-01-01"


def test_editing_active_rule_keeps_previous_effective_rule(fresh_conn):
    spec = governance.compile_instruction("mark all gp2 volumes as non-compliant")
    with transaction(fresh_conn):
        p = governance.save(fresh_conn, ADMIN, "mark all gp2 volumes as non-compliant", spec, activate=True)
        draft_spec = {"service": "ebs", "any_of": [[{"field": "volume_type", "op": "eq", "value": "gp3"}]]}
        p = governance.save(fresh_conn, ADMIN, "mark gp3 volumes", draft_spec, identity=p["id"], expected=p["version"])
        assert p["has_draft"] and p["effective"]["spec"] == spec
        p = governance.save(fresh_conn, ADMIN, "mark gp3 volumes", draft_spec, identity=p["id"], expected=p["version"], activate=True)
        assert not p["has_draft"] and p["effective"]["spec"] == draft_spec


def test_whole_unknown_and_sensitive_terraform_objects_are_not_zero_cost():
    for flag in ("after_unknown", "after_sensitive"):
        plan = {"format_version": "1.2", "resource_changes": [{"type": "aws_instance", "change": {"actions": ["create"], "after": {"instance_type": "secret"}, flag: True}}]}
        result = plan_review.review(plan, region="eu-central-1", hours="730", rates=[])
        assert not result["complete"] and "secret" not in json.dumps(result)


def test_actual_token_overrun_is_still_recorded():
    budget = operations.RunBudget({"tokens": 5, "tool_calls": 1, "model_calls": 1})
    with pytest.raises(operations.BudgetExceeded):
        budget.record(tokens=10)
    assert budget.used["tokens"] == 10 and budget.remaining()["tokens"] == 0


class Evidence:
    def __init__(self, *, final=True, credit=-500, growth=False, covered=False):
        self.final, self.credit, self.growth, self.covered = final, credit, growth, covered
    def window(self, start, end):
        finish = min(end, start+timedelta(days=7))
        return dict(end=finish, days=(finish-start).days, final=self.final)
    def coverage(self, start, end):
        return {"periods": [dict(period="2026-10", data_through="2026-10-31", status="final" if self.final else "in_progress", execution_id="delivery-1")]}
    def measure(self, account, resource, start, end):
        before = end <= date(2026,10,15)
        days = (end-start).days
        usage = days*(2 if self.growth and not before else 1)
        return dict(cost_nanos=(100 if before else 60)*usage*1_000_000_000, usage=Fraction(usage), days_with_usage=days,
                    usage_types=["EUC1-EBS:VolumeUsage."+("gp2" if before else "gp3")], covered=self.covered, unsupported=False, credit_nanos=0 if before else self.credit)
    def unused(self, account, start, end):
        return 20*(end-start).days*1_000_000_000 if start >= date(2026,10,15) else 0


def implemented(conn):
    row = update(conn, create(conn), owner="sam", status="in_review")
    row = update(conn, row, status="approved")
    return update(conn, row, status="implemented", implemented_on="2026-10-15", reason="Engineer converted gp2 to gp3")


def test_end_to_end_gp2_review_configuration_compliance_and_savings(fresh_conn):
    row = implemented(fresh_conn)
    with transaction(fresh_conn):
        governance.save(fresh_conn, ADMIN, "mark all gp2 volumes as non-compliant", governance.compile_instruction("mark all gp2 volumes as non-compliant"), activate=True)
        evidence = dict(account_id=ACCOUNT, resource_id="vol-1", service="ebs", region="eu-central-1",
                        observed_at=datetime.now(timezone.utc).isoformat(), source="acceptance test", facts={"volume_type": "gp2"})
        resource = resources.record(fresh_conn, ADMIN, evidence)
        assert governance.evaluate(fresh_conn, ADMIN)[0]["result"] == "non_compliant"
        refreshed_at = datetime.now(timezone.utc).isoformat()
        resources.record(fresh_conn, ADMIN, dict(evidence, observed_at=refreshed_at, facts={"volume_type": "gp3"}))
        assert governance.evaluate(fresh_conn, ADMIN)[0]["result"] == "compliant"
    first = savings.refresh(fresh_conn, ADMIN, Evidence(growth=True))[0]
    assert first["state"] == "verified" and first["realised_nanos"] == 560_000_000_000
    assert first["usage_effect_nanos"] == -700_000_000_000 and first["credits_refunds_nanos"] == -500
    current = storage.get(fresh_conn, "action", row["id"])
    assert current["status"] == "measuring" and current["owner"] == "sam"
    update(fresh_conn, current, status="closed", reason="Reviewed measured evidence")
    assert savings.refresh(fresh_conn, ADMIN, Evidence(final=False))[0]["state"] == "provisional"
    assert len(storage.objects(fresh_conn, "assessment", ADMIN)) == 2


def test_commitment_growth_is_claimed_once_for_overlapping_windows(fresh_conn):
    row = implemented(fresh_conn)
    config = dict(observed_at="2026-10-16", facts={"volume_type": "gp3"})
    first = savings.assess(row, Evidence(covered=True), config)
    second = savings.assess(row, Evidence(covered=True), config, already_claimed_daily=first["commitment_claims"])
    assert first["commitment_effect_nanos"] == -140_000_000_000 and second["commitment_effect_nanos"] == 0


def test_different_usage_dimensions_cannot_be_added():
    assert savings.compatible_usage(["EBS:VolumeUsage.gp2"], ["EBS:VolumeUsage.gp3"])
    assert not savings.compatible_usage(["EBS:VolumeUsage.gp2", "EBS:VolumeIOUsage"], ["EBS:VolumeUsage.gp3"])


def test_native_sources_deduplicate_claims_without_adding_savings(fresh_conn):
    with transaction(fresh_conn):
        for source in ("cost-optimization-hub", "compute-optimizer"):
            storage.put(fresh_conn, "source_recommendation", source, dict(account_id=ACCOUNT, source_id=source, source_kind=source, delivery_id="delivery", observed_at=datetime.now(timezone.utc).isoformat(), evidence={"account_id": ACCOUNT, "resourceArn": f"arn:aws:ec2:eu-central-1:{ACCOUNT}:instance/i-1", "actionType": "Rightsize", "recommendedResourceSummary": "t3.small", "currencyCode": "USD", "estimatedMonthlySavings": "100"}), "ingestion")
        rows = normalization.synchronize(fresh_conn, ADMIN)
    assert len(rows) == 1 and not rows[0]["counted"] and len(rows[0]["source_claims"]) == 2
