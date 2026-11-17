import io
import json

import pytest

from costlens.agent import cloud_runtime
from costlens.agent.module_eval import ReplayModel, ReplayTools
from costlens.agent.online_eval import lambda_handler
from costlens.agent.remote_agents import RemoteAgents


def test_online_contract_evaluator_does_not_pass_missing_evidence():
    def evaluate(tool, status="ok"):
        return lambda_handler({"evaluationInput": {"sessionSpans": [{"name": "tool.execute", "attributes": {
            "costlens.agent": "visualize", "costlens.tool": tool, "costlens.status": status}}]}}, None)
    assert evaluate("query_costs")["label"] == "PASS"
    assert evaluate("delete_bucket")["label"] == "FAIL"
    assert evaluate("delete_bucket", "error")["label"] == "PASS"
    assert lambda_handler({}, None)["label"] == "NOT_APPLICABLE"


def test_remote_agents_use_operator_arns_and_no_sdk_retry(monkeypatch):
    arns = {name: f"arn:aws:bedrock-agentcore:eu-central-1:123456789012:runtime/{name}-123" for name in ("visualize", "optimize", "operate")}
    monkeypatch.setenv("COSTLENS_SPECIALIST_ARNS", json.dumps(arns))
    monkeypatch.setenv("AWS_REGION", "eu-central-1")
    calls = []
    class SDK:
        def invoke_agent_runtime(self, **kwargs):
            calls.append(kwargs)
            return {"response": io.BytesIO(b'{"status":"ok","result":{}}')}
    RemoteAgents(SDK()).direct("query", {"operation": "query", "query": {}})
    assert calls[0]["agentRuntimeArn"] == arns["visualize"]
    monkeypatch.setenv("COSTLENS_SPECIALIST_ARNS", json.dumps({**arns, "operate": "https://untrusted.invalid"}))
    with pytest.raises(ValueError):
        RemoteAgents(SDK())


def test_specialist_timeout_forfeits_unknown_remaining_budget(monkeypatch):
    from costlens.workflow.operations import CURRENT_BUDGET, RunBudget, BudgetExceeded
    monkeypatch.setenv("COSTLENS_SPECIALIST_ARNS", json.dumps({name: f"arn:aws:bedrock-agentcore:eu-central-1:123456789012:runtime/{name}-123" for name in ("visualize", "optimize", "operate")}))
    monkeypatch.setenv("AWS_REGION", "eu-central-1")
    class SDK:
        def invoke_agent_runtime(self, **kw):
            raise TimeoutError("The remote request may have incurred usage")
    budget = RunBudget()
    token = CURRENT_BUDGET.set(budget)
    try:
        with pytest.raises(TimeoutError):
            RemoteAgents(SDK()).invoke("optimize", {"operation": "health"})
        assert all(v == 0 for v in budget.remaining().values())
        assert all(v == 0 for v in budget.used.values())  # Do not invent consumed tokens.
        with pytest.raises(BudgetExceeded):
            budget.consume(model_calls=1)
    finally:
        CURRENT_BUDGET.reset(token)


def test_specialist_cannot_run_another_modules_dashboard(monkeypatch):
    monkeypatch.setenv("COSTLENS_AGENT_ROLE", "operate")
    with pytest.raises(PermissionError):
        cloud_runtime.invoke({"operation": "query", "query": {}})


def test_specialist_returns_checked_raw_contract_for_coordinator(monkeypatch):
    monkeypatch.setenv("COSTLENS_AGENT_ROLE", "visualize")
    monkeypatch.setenv("COSTLENS_REFERENCE_DATE", "2026-11-03")
    result = cloud_runtime.invoke({"question": "Optimize EC2"}, tools=ReplayTools("normal"), client=ReplayModel("normal"))
    # The runtime role, not user intent, fixes the specialist's tool authority.
    assert result["status"] == "ok" and "$3.00" in result["answer"]


def test_explicit_bill_uses_typed_query_without_model_parameter_repair(monkeypatch):
    monkeypatch.setenv("COSTLENS_AGENT_ROLE", "visualize")
    class Tools:
        def initialize(self): pass
        def call(self, name, **arguments):
            assert name == "query_costs"
            assert arguments["start"] == "2026-10-01" and arguments["end"] == "2026-11-01"
            assert arguments["filters"] == [] and arguments["top_n"] == 8
            return {"status": "ok", "total_display": "$18,561.93", "synthetic_data": True}
    class Model:
        def create(self, *args): pytest.fail("An explicit total needs no model-generated query")
    result = cloud_runtime.invoke({"question": "What was our total unblended AWS cost in October 2026? Use query_costs for start 2026-10-01, exclusive end 2026-11-01, total granularity, service grouping, and top_n 8."}, tools=Tools(), client=Model())
    assert result["status"] == "ok" and "$18,561.93" in result["answer"]
    assert result["tokens"] == 0 and result["evidence_queries"][0]["query"]["filters"] == {}


def test_explicit_bill_shortcut_does_not_drop_a_requested_scope():
    from costlens.agent.coordinator import explicit_bill_query
    for scope in ("EC2", "account 123456789012", "team marketing", "region us-east-1"):
        assert explicit_bill_query("Show total AWS bill for October 2026 for "+scope) is None
