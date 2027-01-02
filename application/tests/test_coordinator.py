import pytest
import io
import json

from costlens.agent import cloud_runtime
from costlens.agent.coordinator import CONTRACTS, ScopedTools, assigned_question, coordinate, plan, requested_window
from costlens import cloud_app


@pytest.mark.parametrize("question,expected", [
    ("What was our October bill?", ("visualize",)),
    ("Optimize EC2", ("optimize",)),
    ("Prepare an action plan", ("operate",)),
    ("Why did EC2 increase, optimize it and prepare an action plan", ("visualize", "optimize", "operate")),
    ("Verify realised savings", ("operate",)),
    ("Show our October total unblended bill. Optimize EC2 and prepare an action plan", ("visualize", "optimize", "operate")),
])
def test_bounded_routing(question, expected):
    assert plan(question) == expected


@pytest.mark.parametrize("name", CONTRACTS)
def test_specialist_cannot_escape_tool_permissions(name):
    class Backend:
        def call(self, *args, **kwargs):
            pytest.fail("unauthorized call reached gateway")
    with pytest.raises(PermissionError):
        ScopedTools(Backend(), CONTRACTS[name]).call("delete_bucket")
    if name == "visualize":
        with pytest.raises(PermissionError):
            ScopedTools(Backend(), CONTRACTS[name]).call("list_recommendations")


def test_visualize_cannot_widen_explicit_date_window_during_repair():
    class Backend:
        def call(self, *args, **kwargs):
            pytest.fail("Incorrect requested window reached backend")
    tools = ScopedTools(Backend(), CONTRACTS["visualize"], "Show October 2026 total bill")
    with pytest.raises(ValueError, match="Preserve the requested date window"):
        tools.call("query_costs", kind="explore", start="2026-01-01", end="2026-11-01")
    assert requested_window("Show December 2026 bill") == ("2026-12-01", "2027-01-01")
    assert requested_window("Compare October 2026 costs") is None


def test_module_projection_does_not_assign_bill_question_to_operate():
    question = "Show October 2026 total bill. Optimize EC2; list one example. Prepare an action plan."
    assert "total bill" in assigned_question(question, "visualize")
    assert "Optimize" not in assigned_question(question, "visualize")
    assert "EC2" not in assigned_question(question, "visualize")
    assert "total bill" not in assigned_question(question, "operate")
    assert "list one example" in assigned_question(question, "optimize")


def test_compound_question_keeps_period_for_each_specialist():
    question = "What was our total AWS cost in October 2026, and what are the top 3 savings opportunities right now?"
    assert plan(question) == ("visualize", "optimize")
    assert assigned_question(question, "visualize") == "What was our total AWS cost in October 2026"
    assert "savings opportunities" in assigned_question(question, "optimize")
    assert "October" not in assigned_question(question, "optimize")


def test_split_assignment_preserves_account_context():
    question = "Why did spend rise in account 123456789012 in September 2026 and what can we save"
    for agent in plan(question):
        assert "123456789012" in assigned_question(question, agent)


def test_explicit_no_filters_cannot_be_narrowed_by_model():
    class Backend:
        def call(self, *args, **kwargs):
            pytest.fail("Unrequested filter reached backend")
    tools = ScopedTools(Backend(), CONTRACTS["visualize"], "Show bill with no filters")
    with pytest.raises(ValueError, match="explicitly requires no filters"):
        tools.call("query_costs", filters=[{"dimension": "service", "values": ["AmazonEC2"]}])


def test_operate_receives_published_plan_details_without_unrelated_report_totals():
    from costlens.agent.investigator import compact
    class Backend:
        def call(self, name, **arguments):
            return {"status": "ok", "summary": {"totals": {"counted_display": "$999.00"},
                "opportunities": [{"id": "test-item", "service": "AmazonEC2", "title": "Stop idle instance",
                    "action_plan": {"prerequisites": ["Confirm owner"], "rollback": ["Start instance again"]}}]}}
    result = compact(ScopedTools(Backend(), CONTRACTS["operate"], "Prepare EC2 plan").call("dashboard_optimization"))
    assert result["published_plans"][0]["plan"]["prerequisites"] == ["Confirm owner"]
    assert "$999.00" not in str(result)


def test_partial_results_preserve_evidence_and_do_not_invent_synthesis():
    called = []
    def execute(contract):
        called.append(contract.name)
        if contract.name == "optimize":
            raise RuntimeError("secret diagnostic")
        return {"status": "ok", "answer": "Evidence says $3.00.", "evidence_queries": [{"query": {"start": "2026-10-01"}}],
                "trace": [{"tool": "query_costs", "status": "ok"}], "tokens": 12}
    result = coordinate("Why did cost rise and optimize it?", execute)
    assert called == ["visualize", "optimize"]
    assert result["status"] == "partial" and result["tokens"] == 12
    assert "$3.00" in result["message"] and "secret" not in str(result)
    assert len(result["evidence_queries"]) == 1
    assert all(step["task_id"] == result["task_id"] for step in result["trace"])


def test_coordinator_reports_each_specialist_for_the_ui():
    def execute(contract):
        return {"status": "ok", "answer": "ok", "input_tokens": 10, "output_tokens": 5, "turns": 2,
                "trace": [{"tool": "query_costs", "status": "ok", "athena_queries": [{"query_execution_id": "q", "bytes_scanned": 2_000_000}]}]}
    result = coordinate("What was our total AWS cost in October 2026, and what are the top 3 savings opportunities right now?", execute)
    assert result["coordinator"] == {"planned": ["visualize", "optimize"], "available": ["visualize", "optimize", "operate"]}
    visualize, optimize = result["agents"]
    assert visualize["agent"] == "visualize" and visualize["task"] == "What was our total AWS cost in October 2026"
    assert visualize["tools"] == ["query_costs"] and visualize["athena_bytes"] == 2_000_000
    assert visualize["input_tokens"] == 10 and visualize["turns"] == 2 and "seconds" in visualize
    assert "savings opportunities" in optimize["task"]
    handoffs = [step["agent"] for step in result["trace"] if step.get("event") == "handoff"]
    assert handoffs == ["visualize", "optimize"]


def test_deadline_stops_new_handoffs():
    ticks = iter([0, 151, 152])
    result = coordinate("Why did cost rise and optimize it?", lambda _: pytest.fail("deadline"), clock=lambda: next(ticks))
    assert result["status"] == "failed"
    assert all(item["status"] == "not_started" for item in result["agents"])


def test_cloud_client_preserves_partial_chat_but_rejects_partial_data(monkeypatch):
    monkeypatch.setenv("COSTLENS_AGENTCORE_RUNTIME_ARN", "arn:aws:bedrock-agentcore:eu-central-1:123456789012:runtime/pilot-123")
    class SDK:
        def invoke_agent_runtime(self, **kwargs):
            return {"response": io.BytesIO(json.dumps({"status": "partial", "message": "Visualize completed; Optimize unavailable."}).encode())}
    client = cloud_app.Client(SDK())
    assert client.invoke("ask")["status"] == "partial"
    with pytest.raises(cloud_app.CloudUnavailable):
        client.invoke("query")


def test_runtime_connects_all_specialists_without_sharing_answers_as_evidence(monkeypatch):
    monkeypatch.setenv("COSTLENS_REFERENCE_DATE", "2026-11-03")
    calls = []
    class Tools:
        def initialize(self): pass
        def call(self, name, **arguments): return {"status": "ok"}
    def investigate(conn, client, question, previous, **kwargs):
        names = {spec["name"] for spec in kwargs["tool_specs"]}
        contract = kwargs["tool_backend"].contract
        assert names == contract.tools
        assert kwargs["history"] == [] and kwargs["notes"] == []
        assert 0 < kwargs["max_seconds"] <= 150
        calls.append(contract.name)
        return {"status": "ok", "answer": "Read-only evidence reviewed.", "trace": [], "tokens": 5,
                "input_tokens": 3, "output_tokens": 2}
    monkeypatch.setattr(cloud_runtime, "investigate", investigate)
    result = cloud_runtime.invoke({"question": "Why did EC2 increase, optimize it and prepare an action plan"}, tools=Tools(), client=object())
    assert result["worker"] == "coordinator" and result["status"] == "ok"
    assert calls == ["visualize", "optimize", "operate"]
    assert result["tokens"] == 15
