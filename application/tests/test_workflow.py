import io
import json
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal

import pytest

from costlens.store import transaction, connect
from costlens.workflow.access import AccessContext, verified_user
from costlens.workflow import actions, storage, economics, governance, commitments, plan_review, savings, worker, operations
from costlens.ingest.native import SourceRegistration, RegisteredS3Source, ingest_registered
from costlens.ingest.sources import DeliveryRef, FileAccessDenied

ADMIN = AccessContext("alice", role="administrator", unrestricted=True)
ACCOUNT = "123456789012"


def finding(**overrides):
    return dict(id="source-1", account_id=ACCOUNT, resource_id="vol-1", service="AmazonEC2", team="platform",
                region="eu-central-1", title="Migrate gp2 volume", action="Upgrade", recommended="gp3",
                counted=True, savings_nanos=50_000_000_000, action_plan="Review IOPS, migrate, validate.", risks=[], blockers=[], **overrides)


def create(conn):
    with transaction(conn):
        return actions.create(conn, ADMIN, finding())


def update(conn, row, **changes):
    with transaction(conn):
        return actions.update(conn, ADMIN, row["id"], row["version"], changes)


def test_action_lifecycle_keeps_closure_separate_from_verification(fresh_conn):
    row = create(fresh_conn)
    row = update(fresh_conn, row, status="in_review", owner="sam")
    row = update(fresh_conn, row, status="approved")
    row = update(fresh_conn, row, status="implemented", implemented_on="2026-01-10", reason="Engineer migrated volume")
    row = update(fresh_conn, row, status="measuring")
    row = update(fresh_conn, row, status="closed", reason="Measurement window reviewed")
    assert row["verification"] is None
    assert row["implementation"]["actor"] == "alice"
    assert fresh_conn.execute("SELECT COUNT(*) FROM wf_revisions WHERE kind='action'").fetchone()[0] == 6


def test_action_duplicate_and_concurrent_update(fresh_conn):
    row = create(fresh_conn)
    assert create(fresh_conn)["id"] == row["id"]
    update(fresh_conn, row, owner="sam")
    with pytest.raises(storage.Conflict):
        update(fresh_conn, row, owner="other")


def test_approval_is_revoked_when_evidence_changes(fresh_conn):
    row = update(fresh_conn, update(fresh_conn, create(fresh_conn), status="in_review"), status="approved")
    changed = finding(); changed["savings_nanos"] = 20_000_000_000
    with transaction(fresh_conn):
        row = actions.refresh(fresh_conn, row, changed)
    assert row["status"] == "in_review" and row["approval"] is None


def test_permission_cannot_be_upgraded_by_client_fields(fresh_conn):
    row = create(fresh_conn)
    viewer = AccessContext("bob", role="viewer", accounts=(ACCOUNT,), teams=("platform",))
    with pytest.raises(PermissionError):
        actions.update(fresh_conn, viewer, row["id"], row["version"], {"owner": "bob"})
    operator = AccessContext("bob", role="operator", accounts=(ACCOUNT,), teams=("platform",))
    row = update(fresh_conn, row, status="in_review")
    with pytest.raises(PermissionError):
        actions.update(fresh_conn, operator, row["id"], row["version"], {"status": "approved"})
    with pytest.raises(ValueError):
        update(fresh_conn, row, estimate_nanos=900000000)
    assert storage.objects(fresh_conn, "action", AccessContext("outsider", accounts=("999999999999",))) == []


def test_retry_keys_do_not_duplicate_mutations(fresh_conn):
    call = lambda: actions.create(fresh_conn, ADMIN, finding())
    first = storage.mutate(fresh_conn, ADMIN, "request-0001", {"finding": "source-1"}, call)
    assert storage.mutate(fresh_conn, ADMIN, "request-0001", {"finding": "source-1"}, call) == first
    with pytest.raises(storage.Conflict):
        storage.mutate(fresh_conn, ADMIN, "request-0001", {"finding": "other"}, call)


def test_checked_backup_preserves_workflow(fresh_conn, tmp_path):
    row = create(fresh_conn)
    path = storage.backup(fresh_conn, tmp_path/"backup.sqlite")
    restored = connect(path)
    assert storage.get(restored, "action", row["id"])["title"] == row["title"]
    restored.close()
    with pytest.raises(ValueError):
        storage.backup(fresh_conn, path)


@pytest.mark.parametrize("amount", [1, 2, 1000000001, -1000000001, 0])
def test_shared_allocation_conserves_every_nano(amount):
    result = economics.split(amount, {"a": "33.3", "b": "33.3", "c": "33.4"})
    assert sum(result.values()) == amount


def test_allocation_and_unit_costs(fresh_conn):
    with transaction(fresh_conn):
        storage.put(fresh_conn, "allocation", "current", {"rules": [{"account_id": ACCOUNT, "shares": {"a": "60", "b": "40"}, "application": "shop"}]}, "alice")
        economics.import_metrics(fresh_conn, ADMIN, "metric,team,start,end,value,unit\norders,a,2026-10-01,2026-11-01,100,orders\norders,b,2026-10-01,2026-11-01,0,orders\n")
    result = economics.allocate(fresh_conn, ADMIN, [{"account_id": ACCOUNT, "cost_nanos": 100_000_000_000}], "2026-10-01", "2026-11-01", "orders")
    assert result["total_nanos"] == 100_000_000_000
    assert result["unit_costs"][0]["cost_per_unit_usd"] == "0.6"
    assert result["unit_costs"][1]["cost_per_unit_usd"] is None


def test_metric_periods_must_match_and_not_overlap(fresh_conn):
    with transaction(fresh_conn):
        economics.import_metrics(fresh_conn, ADMIN, "metric,team,start,end,value,unit\norders,a,2026-10-01,2026-10-10,100,orders\n")
    assert economics.metrics_for(fresh_conn, ADMIN, "orders", "2026-10-01", "2026-11-01") == {}
    with pytest.raises(ValueError), transaction(fresh_conn):
        economics.import_metrics(fresh_conn, ADMIN, "metric,team,start,end,value,unit\norders,a,2026-10-05,2026-11-01,100,orders\n")


def test_policy_recurrence_and_unknown_evidence(fresh_conn):
    spec = governance.compile_instruction("mark all gp2 volumes as non-compliant")
    with transaction(fresh_conn):
        governance.save(fresh_conn, ADMIN, "mark all gp2 volumes as non-compliant", spec, activate=True)
        resource = storage.put(fresh_conn, "resource", "r1", dict(account_id=ACCOUNT, team="", service="ebs", resource_id="vol-1", observed_at=datetime.now(timezone.utc).isoformat(), facts={"volume_type": "gp2"}), "collector")
        first = governance.evaluate(fresh_conn, ADMIN)[0]
        storage.put(fresh_conn, "resource", "r1", dict(resource, facts={"volume_type": "gp3"}), "collector", 1)
        assert governance.evaluate(fresh_conn, ADMIN)[0]["result"] == "compliant"
        storage.put(fresh_conn, "resource", "r1", dict(resource, facts={"volume_type": "gp2"}), "collector", 2)
        recurrent = governance.evaluate(fresh_conn, ADMIN)[0]
    assert first["id"] == recurrent["id"] and recurrent["recurrence_count"] == 1
    assert governance.preview(spec, [dict(resource, facts={})])["results"][0]["result"] == "unknown"


def test_exception_expiry_returns_violation(fresh_conn):
    spec = governance.compile_instruction("mark all gp2 volumes as non-compliant")
    today = date.today()
    with transaction(fresh_conn):
        governance.save(fresh_conn, ADMIN, "mark all gp2 volumes as non-compliant", spec, activate=True)
        storage.put(fresh_conn, "resource", "r1", dict(account_id=ACCOUNT, service="ebs", resource_id="v", observed_at=datetime.now(timezone.utc).isoformat(), facts={"volume_type": "gp2"}), "collector")
        v = governance.evaluate(fresh_conn, ADMIN, today)[0]
        governance.exception(fresh_conn, ADMIN, v["id"], "sam", "Migration window", today.isoformat())
        assert governance.evaluate(fresh_conn, ADMIN, today)[0]["result"] == "excepted"
        assert governance.evaluate(fresh_conn, ADMIN, today+timedelta(days=1))[0]["result"] == "non_compliant"


def test_commitment_sensitivity_can_show_negative_savings():
    evidence = {"as_of": "2026-10-31", "existing_commitments_accounted": True, "residual_hourly_demand_usd": ["10", "0"]}
    result = commitments.simulate(evidence, 0, "8", "20")
    assert Decimal(result["commitment_savings_usd"]) == -6
    assert Decimal(result["unused_commitment_usd"]) == 8
    assert commitments.simulate({}, 0, "8", "20")["status"] == "insufficient_data"


def test_plan_scrubs_sensitive_and_unknown_values():
    plan = {"format_version": "1.2", "resource_changes": [{"type": "aws_instance", "address": "secret-map-key", "change": {
        "actions": ["create"], "before": None, "after": {"instance_type": "t3.small", "user_data": "SECRET", "tags": {"password": "SECRET", "team": "platform"}},
        "after_sensitive": {"user_data": True}, "after_unknown": {"instance_type": True}}}]}
    result = plan_review.review(plan, region="eu-central-1", hours="730", rates=[])
    assert "SECRET" not in json.dumps(result) and "secret-map-key" not in json.dumps(result)
    assert result["complete"] is False
    assert "instance_type" not in result["resources"][0]["after"]


def test_plan_uses_dated_unique_quotes_only():
    plan = {"format_version": "1.2", "resource_changes": [{"type": "aws_instance", "change": {"actions": ["create"], "before": None, "after": {"instance_type": "t3.small"}}}]}
    quote = dict(resource_type="aws_instance", region="eu-central-1", attributes={"instance_type": "t3.small"}, as_of="2026-01-01", source="AWS price evidence", complete_configuration=True, unit="hour", usd="0.02")
    assert plan_review.review(plan, region="eu-central-1", hours="730", rates=[quote])["priced_monthly_delta_usd"] == "14.60"
    assert not plan_review.review(plan, region="eu-central-1", hours="730", rates=[quote, quote])["complete"]


def test_job_leases_reject_late_completion(fresh_conn):
    now = datetime.now(timezone.utc)
    worker.enqueue(fresh_conn, "test", {}, "once")
    first = worker.claim(fresh_conn, now+timedelta(seconds=1))
    assert worker.claim(fresh_conn, now+timedelta(seconds=2)) is None
    second = worker.claim(fresh_conn, now+timedelta(minutes=16))
    with pytest.raises(storage.Conflict):
        worker.complete(fresh_conn, first)
    worker.complete(fresh_conn, second)


def test_budget_and_cache_scope(fresh_conn):
    budget = operations.RunBudget({"model_calls": 1, "tool_calls": 2, "tokens": 100})
    budget.consume(model_calls=1, tokens=50)
    with pytest.raises(ValueError):
        budget.consume(model_calls=1)
    assert budget.remaining()["tokens"] == 50
    a = AccessContext("alice", accounts=(ACCOUNT,))
    b = AccessContext("bob", accounts=("999999999999",))
    assert operations.cached(fresh_conn, a, "q", "g1", lambda: {"owner": "a"})["owner"] == "a"
    assert operations.cached(fresh_conn, b, "q", "g1", lambda: {"owner": "b"})["owner"] == "b"
    assert operations.cached(fresh_conn, a, "q", "g2", lambda: {"owner": "new"})["owner"] == "new"


def test_failed_refresh_cannot_establish_compliance(fresh_conn):
    from costlens.workflow import resources
    spec = governance.compile_instruction("mark all gp2 volumes as non-compliant")
    with transaction(fresh_conn):
        governance.save(fresh_conn, ADMIN, "mark all gp2 volumes as non-compliant", spec, activate=True)
        resources.record(fresh_conn, ADMIN, dict(account_id=ACCOUNT, service="ebs", resource_id="vol-2",
            source="co-export", observed_at=datetime.now(timezone.utc).isoformat(), facts={"volume_type": "gp3"}))
        assert governance.evaluate(fresh_conn, ADMIN)[0]["result"] == "compliant"
        resources.source_status(fresh_conn, ADMIN, "co-export", False)
        result = governance.evaluate(fresh_conn, ADMIN)[0]
        assert result["result"] == "unknown" and "incomplete" in result["missing_reason"]
        assert storage.objects(fresh_conn, "resource", ADMIN)[0]["facts"]["volume_type"] == "gp3"
        resources.source_status(fresh_conn, ADMIN, "co-export", True)
        assert governance.evaluate(fresh_conn, ADMIN)[0]["result"] == "compliant"


def test_unpublished_snapshot_is_unavailable(monkeypatch):
    from types import SimpleNamespace
    from botocore.exceptions import ClientError
    from costlens.workflow.tools import read_snapshot
    import boto3
    class S3:
        def get_object(self, **kw):
            raise ClientError({"Error": {"Code": "AccessDenied"}}, "GetObject")
    monkeypatch.setenv("COSTLENS_WORKFLOW_SNAPSHOT_URI", "s3://app-results/workflow/current.json")
    monkeypatch.setattr(boto3, "client", lambda *a, **kw: S3())
    assert read_snapshot(SimpleNamespace(scope=SimpleNamespace(region="eu-central-1", account_id=ACCOUNT))) is None


def test_worker_initializes_tracing_before_scheduled_calls(monkeypatch, tmp_path):
    from costlens.workflow import cli
    from costlens.agent import telemetry
    called = []
    monkeypatch.setattr(telemetry, "configure_aws_export", lambda: called.append("initialized"))
    monkeypatch.setattr(cli.api, "synchronize", lambda *args: called.append("synchronized"))
    monkeypatch.setenv("COSTLENS_BACKEND", "local")
    config = tmp_path/"worker.json"
    config.write_text('{"sources":[]}')
    cli.run(str(tmp_path/"worker.sqlite"), config, once=True)
    assert called == ["initialized", "synchronized"]


def test_efficiency_counts_tools_not_handoffs_and_deduplicates_scans(fresh_conn):
    from costlens.agent import session
    scan = {"query_execution_id": "query-1", "bytes_scanned": 12000}
    session.record_run(fresh_conn, "alice", None, "test-model", "Evidence check", {
        "status": "ok", "trace": [{"event": "handoff"}, {"tool": "query_costs", "athena_queries": [scan]},
                                  {"tool": "data_coverage", "athena_queries": [scan]}]}, 10)
    session.record_run(fresh_conn, "alice", None, "test-model", "Failed source check", {
        "status": "failed", "usage_complete": False}, 20)
    report = operations.efficiency(fresh_conn, ADMIN)
    assert report["tool_calls"] == 2 and report["known_athena_bytes_scanned"] == 12000
    assert report["runs_with_incomplete_usage"] == 1 and report["estimated_model_usd"] is None
    assert session.runs_summary(fresh_conn)["runs"][1]["tools"] == ["query_costs", "data_coverage"]


def test_run_cost_estimate_uses_configured_prices(fresh_conn, monkeypatch):
    from costlens.agent import session
    monkeypatch.delenv("COSTLENS_MODEL_PRICE", raising=False)
    assert session.estimate(1000, 1000, []) is None
    assert "no model price is configured" in session.runs_summary(fresh_conn)["cost_note"]
    monkeypatch.setenv("COSTLENS_MODEL_PRICE", "4.40,22")
    monkeypatch.setenv("COSTLENS_ATHENA_PRICE_PER_TB", "5")
    trace = [{"event": "handoff", "agent": "visualize"},
             {"tool": "query_costs", "athena_queries": [{"query_execution_id": "q1", "bytes_scanned": 1000}]},
             {"tool": "data_coverage", "athena_queries": [{"query_execution_id": "q1", "bytes_scanned": 1000},
                                                          {"query_execution_id": "q2", "bytes_scanned": 1024**4}]}]
    cost = session.estimate(1_000_000, 100_000, trace)
    assert cost["model_usd"] == 6.6 and cost["athena_queries"] == 2  # q1 counted once
    assert cost["athena_usd"] == round((session.ATHENA_MIN_BYTES + 1024**4) / 1024**4 * 5, 5)
    session.record_run(fresh_conn, "alice", None, "m", "q", {"status": "ok", "input_tokens": 1_000_000,
                                                             "output_tokens": 100_000, "trace": trace}, 10)
    summary = session.runs_summary(fresh_conn)
    assert summary["runs"][0]["cost"]["total_usd"] == cost["total_usd"] and summary["runs"][0]["agents"] == ["visualize"]
    assert summary["cost_this_month_usd"] == round(cost["total_usd"], 2) and "list prices" in summary["cost_note"]
    monkeypatch.setenv("COSTLENS_MODEL_PRICE", "abc")
    assert session.prices() is None


class FakeS3:
    def __init__(self, objects):
        self.objects = objects
    def head_object(self, Bucket, Key):
        return {"ContentLength": len(self.objects[Key]), "ETag": storage.digest(self.objects[Key].hex()), "LastModified": datetime(2026, 1, 1, tzinfo=timezone.utc)}
    def get_object(self, Bucket, Key, **kwargs):
        return {"Body": io.BytesIO(self.objects[Key])}


def test_native_manifest_restricts_prefix():
    source = RegisteredS3Source(SourceRegistration("test", "cur", "test-bucket", "exports/", (ACCOUNT,)), FakeS3({
        "exports/Manifest.json": json.dumps({"reportKeys": ["other/cost.csv"]}).encode()}))
    with pytest.raises(FileAccessDenied):
        source.snapshot(DeliveryRef("exports/Manifest.json"))


def test_native_recommendation_generation_is_idempotent(fresh_conn):
    s3 = FakeS3({"exports/Manifest.json": json.dumps({"executionId": "one", "reportKeys": ["exports/rows.csv"]}).encode(),
                 "exports/rows.csv": f"account_id,recommendation_id\n{ACCOUNT},rec1\n".encode()})
    source = RegisteredS3Source(SourceRegistration("coh", "cost-optimization-hub", "test-bucket", "exports/", (ACCOUNT,)), s3)
    assert ingest_registered(fresh_conn, source, DeliveryRef("exports/Manifest.json"))["status"] == "active"
    assert ingest_registered(fresh_conn, source, DeliveryRef("exports/Manifest.json"))["status"] == "duplicate"
    s3.objects["exports/rows.csv"] += f"{ACCOUNT},rec2\n".encode()
    with pytest.raises(ValueError, match="conflicting"):
        ingest_registered(fresh_conn, source, DeliveryRef("exports/Manifest.json"))
    assert len(storage.objects(fresh_conn, "source_recommendation", ADMIN)) == 1


@pytest.mark.parametrize("invoice,expected", [("invoice-example", "final"), ("", "unknown")])
def test_native_finality_requires_invoiced_rows(invoice, expected):
    s3 = FakeS3({"exports/Manifest.json": json.dumps({"executionId": "one", "billingPeriod": "2026-01", "reportKeys": ["exports/rows.csv"]}).encode(),
                 "exports/rows.csv": f"bill_invoice_id,line_item_usage_account_id\n{invoice},{ACCOUNT}\n".encode()})
    source = RegisteredS3Source(SourceRegistration("cur", "cur", "test-bucket", "exports/", (ACCOUNT,)), s3)
    assert source.snapshot(DeliveryRef("exports/Manifest.json"))["finality"] == expected


def test_alb_signature_signer_and_expiry(monkeypatch):
    jwt = pytest.importorskip("jwt")
    from cryptography.hazmat.primitives.asymmetric import ec
    key = ec.generate_private_key(ec.SECP256R1())
    arn = "arn:aws:elasticloadbalancing:eu-central-1:123456789012:loadbalancer/app/test/abc"
    for name, value in {"COSTLENS_ALB_ARN": arn, "COSTLENS_OIDC_ISSUER": "https://issuer", "COSTLENS_OIDC_CLIENT": "client"}.items():
        monkeypatch.setenv(name, value)
    header = {"kid": "key", "signer": arn, "iss": "https://issuer", "client": "client", "exp": 2000}
    token = jwt.encode({"sub": "alice"}, key, algorithm="ES256", headers=header)
    assert verified_user({"x-amzn-oidc-data": token}, lambda *args: key.public_key(), now=1000) == "alice"
    with pytest.raises(PermissionError):
        verified_user({"x-amzn-oidc-data": token}, lambda *args: key.public_key(), now=3000)
    other = ec.generate_private_key(ec.SECP256R1())
    with pytest.raises(PermissionError):
        verified_user({"x-amzn-oidc-data": token}, lambda *args: other.public_key(), now=1000)
