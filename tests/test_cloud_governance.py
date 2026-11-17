import json
from types import SimpleNamespace

import pytest

from costlens.agent import cloud_governance, cloud_runtime
from costlens.agent.cloud_tools import dispatch
from costlens.agent.coordinator import CONTRACTS, ScopedTools, plan
from costlens.ingest.governance_report import evaluate


@pytest.fixture
def report(demo_conn):
    result = evaluate(demo_conn)
    result.update(workflow_read_only=True, synthetic_data=True, source_snapshot_as_of="2026-11-03")
    return result


def test_report_excludes_unconnected_budgets_and_labels_example_policies(report):
    assert len(report["policies"]) == 3
    assert all(v["kind"] != "budget_coverage" for v in report["violations"])
    assert "Synthetic example" in report["policy_origin"]
    assert len(report["policy_sha256"]) == 64
    assert all(g["next_statuses"] == [] for g in report["guardrails"])


def test_reply_uses_report_and_correct_gpu_account_scope(report):
    reply = cloud_governance.reply({"status": "ok", "summary": report}, "Draft a guardrail for GPUs in sandbox")
    assert reply["kind"] == "govern" and reply["worker"] == "operate"
    assert [g["policy_id"] for g in reply["guardrails"]] == ["no-gpu-sandbox"]
    assert "synthetic" in reply["message"] and reply["tokens"] == 0
    with pytest.raises(PermissionError):
        cloud_governance.reply({"status": "ok", "summary": report}, "Show violations for account 999999999999")


def test_governance_is_operate_only_and_never_calls_model(report, monkeypatch):
    monkeypatch.setenv("COSTLENS_AGENT_ROLE", "operate")
    monkeypatch.setattr(cloud_runtime, "make_client", lambda: pytest.fail("Governance needs no model"))
    class Tools:
        def initialize(self): pass
        def call(self, name, **arguments):
            assert name == "dashboard_governance" and arguments == {}
            return {"status": "ok", "summary": report}
    result = cloud_runtime.invoke({"question": "Show policy violations"}, tools=Tools())
    assert result["kind"] == "govern" and result["violations"]
    assert plan("Which spend has no owner?") == ("operate",)
    with pytest.raises(PermissionError):
        ScopedTools(Tools(), CONTRACTS["visualize"]).call("dashboard_governance")


def test_governance_dispatch_rejects_mismatched_report_scope(report, monkeypatch, tmp_path):
    import costlens.agent.cloud_tools as module
    root = tmp_path/"package"/"costlens"/"agent"
    root.mkdir(parents=True)
    monkeypatch.setattr(module, "__file__", str(root/"cloud_tools.py"))
    report["source_provenance"] = [{"source": "cur", "raw_location": "s3://approved/data/"},
                                   {"source": "compute-optimizer", "raw_location": "s3://approved/recommendations/"}]
    path = root.parents[1]/"governance_summary.json"
    path.write_text(json.dumps(report))
    backend = SimpleNamespace(scope=SimpleNamespace(synthetic=True, accounts=tuple(report["registered_accounts"]),
        locations={"cur": "s3://approved/data/", "compute-optimizer": "s3://approved/recommendations/snapshot_date=2026-11-02/"}))
    assert dispatch(backend, "dashboard_governance", {})["status"] == "ok"
    report["source_provenance"][0]["raw_location"] = "s3://other/data/"
    path.write_text(json.dumps(report))
    with pytest.raises(PermissionError):
        dispatch(backend, "dashboard_governance", {})


def test_governance_builder_has_verified_source_hashes(tmp_path):
    pytest.importorskip("pyarrow")
    from costlens.parquet_fixtures import generate
    from costlens.ingest.governance_report import build
    generate(tmp_path)
    report = build(tmp_path)
    assert report["state"] == "ok" and report["workflow_read_only"] is True
    assert len(report["source_provenance"]) == 5
    assert all(origin["sha256"] for origin in report["source_provenance"])
