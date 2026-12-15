from datetime import date

import pytest

from costlens.agent import session
from costlens.agent.dashboard_plan import from_query, plan
from costlens.agent.interpreter import Vocabulary
from costlens.agent.investigator import build_messages, model_error, to_converse_messages
from costlens.query.model import CostQuery, QueryError

TODAY = date(2026, 12, 14)
VOCAB = Vocabulary(["AmazonEC2", "AmazonRDS", "AmazonS3", "AmazonDynamoDB", "AmazonBedrock"],
                   {"111111111111": "prod-core", "222222222222": "data-platform"}, ["us-east-1", "eu-central-1"],
                   ["BoxUsage:m6i.large", "NatGateway-Bytes", "NatGateway-Hours", "EBS:VolumeUsage.gp3", "EBS:SnapshotUsage"],
                   {"user:team": ["web"], "user:env": ["prod"]})


def ask(question, previous=None, vocab=VOCAB):
    return plan(question, vocab, TODAY, previous)


@pytest.mark.parametrize("question, group, filters, start", [
    ("Give me the top 10 spending accounts list", "account", {}, "2026-11-14"),
    ("Show me the cost split based on charge type last month", "line_item_type", {}, "2026-11-01"),
    ("Show me the top 10 S3 buckets in terms of costs", "resource", {"service": ["AmazonS3"]}, "2026-11-14"),
    ("show me the natgateway costs mom/ per account per region", "account", {"usage_type": ["NatGateway-Bytes", "NatGateway-Hours"]}, "2026-09-01"),
    ("give me the total tax amount paid for last 3 months", "service", {"line_item_type": ["Tax"]}, "2026-09-01"),
    ("give me the Business owner wise cost last month", "tag:user:team", {}, "2026-11-01"),
    ("Show me the lambda cost", None, None, None),
])
def test_customer_questions_become_the_dashboard_they_ask_for(question, group, filters, start):
    result = ask(question)
    if group is None:
        assert result["status"] == "not_in_bill" and not result["widgets"]
        return
    assert result["status"] == "ok"
    q = result["query"]
    assert (q["group_by"], q["filters"], q["start"]) == (group, filters, start)
    for widget in result["widgets"]:
        assert ("query" in widget) != ("from" in widget)
        if "query" in widget:
            CostQuery.from_dict(widget["query"])
            assert widget["query"]["filters"] == filters


@pytest.mark.parametrize("question", ["give me the Carbon emissions per region", "Show me the unit economics for the product",
                                      "show me kubernetes cost per namespace", "what is our cost per customer",
                                      "Show me the top 10 ec2 running hours spending accounts"])
def test_missing_data_is_stated_and_never_replaced_by_another_view(question):
    result = ask(question)
    assert result["status"] == "unavailable" and result["widgets"] == [] and "not available" in result["message"]


@pytest.mark.parametrize("question, view", [("savings plans expiring next month", "commitments"), ("show idle rds instances", "optimize"),
                                            ("actual vs budget this month", "budgets"), ("cost anomalies over 100 usd", "anomalies")])
def test_questions_owned_by_other_modules_are_routed(question, view):
    assert ask(question)["view"] == view


def test_instance_type_is_a_split():
    assert ask("EC2 cost by instance type last month")["query"]["group_by"] == "instance_type"
    assert ask("Cost by operation last month")["query"]["group_by"] == "operation"


def test_spend_is_shown_before_credits_unless_the_question_is_about_them():
    assert ask("cost by service last month")["query"]["credits"] == "exclude"
    for question in ("total AWS invoice last month", "cost split by charge type last month", "cost by service this month after credits"):
        assert ask(question)["query"]["credits"] == "include", question
    received = ask("Credits received in the last 3 months")
    assert received["status"] == "ok" and received["query"]["filters"]["line_item_type"] == ["Credit"] and received["query"]["credits"] == "include"


def test_the_plan_carries_the_bill_check_and_what_was_asked():
    plan = ask("why did cost increase last month?")
    assert plan["asked"] == "change"
    assert plan["bill"]["credits"] == "include" and plan["bill"]["group_by"] == "line_item_type" and plan["bill"]["start"] == plan["query"]["start"]
    assert ask("total AWS invoice last month")["bill"] is None


def test_unknown_environment_is_not_answered_with_total_cost():
    assert ask("give me the UAT env cost")["status"] == "not_in_bill"


def test_follow_up_keeps_filters_and_period():
    first = CostQuery.from_dict(ask("bedrock cost last month")["query"])
    q = ask("now by account", first)["query"]
    assert q["filters"] == {"service": ["AmazonBedrock"]} and q["group_by"] == "account" and q["start"] == "2026-11-01"


def test_baseline_is_the_previous_calendar_month():
    change = next(w for w in ask("cost by service last month")["widgets"] if w["type"] == "change")["query"]
    assert (change["compare_start"], change["compare_end"]) == ("2026-10-01", "2026-11-01")


def test_adjusted_queries_are_validated():
    with pytest.raises(QueryError):
        from_query({"start": "2026-11-01", "end": "2026-12-01", "group_by": "line_items; DROP TABLE x"})


def test_a_failed_question_does_not_break_the_rest_of_the_conversation(fresh_conn):
    cid = session.ensure_conversation(fresh_conn, "u", None, "q1")
    for question, answer in (("q1", "a1"), ("q2", "a2"), ("q3", None), ("q4", None)):
        session.add_message(fresh_conn, cid, "user", question)
        if answer:
            session.add_message(fresh_conn, cid, "assistant", answer)
    sent = to_converse_messages(build_messages(TODAY, "q5", None, session.history(fresh_conn, "u", cid), None))
    assert [m["role"] for m in sent] == ["user", "assistant", "user", "assistant", "user"]


def test_model_errors_name_the_cause_without_the_raw_message():
    class Failed(Exception):
        response = {"Error": {"Code": "ThrottlingException", "Message": "secret request text"}}
    text = model_error(Failed())
    assert "limiting requests" in text and "secret" not in text
    assert model_error(TimeoutError()) == "TimeoutError"


def test_demo_stack_runs_ergo_and_allows_only_that_model():
    from pathlib import Path
    stack = (Path(__file__).parents[1] / "deploy/aws/costlens-demo.yaml").read_text(encoding="utf-8")
    assert "nova" not in stack.lower() and "haiku" not in stack.lower()
    assert "COSTLENS_BEDROCK_MODEL=global.amazon.ergo-1.0" in stack and "COSTLENS_MODEL_PROVIDER=bedrock-converse" in stack
    for arn in ("inference-profile/global.amazon.ergo-1.0", "arn:aws:bedrock:*::foundation-model/amazon.ergo-1.0",
                "arn:aws:bedrock:::foundation-model/amazon.ergo-1.0"):
        assert arn in stack


def test_ergo_requests_leave_out_fields_it_rejects():
    from costlens.agent.investigator import ConverseModelClient
    sent = {}

    class Bedrock:
        def converse(self, **kwargs):
            sent.update(kwargs)
            return {"stopReason": "end_turn", "output": {"message": {"content": [
                {"reasoningContent": {"reasoningText": {"text": "private"}}}, {"text": "done"}]}}, "usage": {}}
    client = ConverseModelClient("eu-central-1", "global.amazon.ergo-1.0")
    client.client = Bedrock()
    turn = client.create("system", [{"role": "user", "content": "q"}], [{"name": "t", "description": "d", "input_schema": {}}])
    assert sent["additionalModelRequestFields"] == {"reasoning_config": "low"}
    assert "temperature" not in sent["inferenceConfig"] and "cachePoint" not in str(sent) and sent["inferenceConfig"]["maxTokens"] >= 8192
    assert turn.content == [{"type": "text", "text": "done"}]


def test_visualize_uses_its_own_model_and_other_agents_keep_their_tiers(monkeypatch):
    from costlens.agent.model_gateway import ModelGateway
    monkeypatch.setenv("COSTLENS_VISUALIZE_MODEL", "global.amazon.ergo-1.0")
    gateway = ModelGateway({"summary": "a.small", "variance": "a.mid", "investigation": "a.big"}, None)
    assert gateway.route("visualize", "why did cost rise").model == "global.amazon.ergo-1.0"
    assert gateway.route("optimize", "list savings").model == "a.small"
    assert gateway.escalation(gateway.route("visualize", "cost by service")).model == "a.mid"


def test_an_answer_without_a_tool_call_is_sent_back_to_query_the_bill(fresh_conn):
    from costlens.agent.investigator import ModelTurn, investigate

    class Backend:
        def call(self, name, **args):
            return {"status": "ok", "total_display": "$12.34"}

    class Model:
        turns = [ModelTurn("end_turn", [{"type": "text", "text": "It cost $99.00."}]),
                 ModelTurn("tool_use", [{"type": "tool_use", "id": "1", "name": "query_costs", "input": {}}]),
                 ModelTurn("end_turn", [{"type": "text", "text": "It cost $12.34."}])]
        seen = []

        def create(self, system, messages, tools):
            self.seen.append(messages[-1]["content"])
            return self.turns.pop(0)
    model = Model()
    result = investigate(fresh_conn, model, "and again?", tool_backend=Backend(), tool_specs=[], reference_date=TODAY)
    assert result["status"] == "ok" and result["answer"] == "It cost $12.34."
    assert "without calling a tool" in model.seen[1]


def test_cloud_planning_reuses_cached_filter_values(monkeypatch, fresh_conn):
    from costlens import cloud_app
    from costlens.agent.orchestrator import Orchestrator
    calls = []
    values = {"service": [{"value": "AmazonEC2", "label": "AmazonEC2"}], "account": [{"value": "111111111111", "label": "prod-core"}],
              "region": [], "usage_type": [], "line_item_type": [], "tags": {}}
    monkeypatch.setattr(cloud_app, "enabled", lambda: True)
    monkeypatch.setattr(cloud_app, "dimensions", lambda: calls.append(1) or values)
    monkeypatch.setattr(cloud_app, "_DIMENSIONS", {})
    orchestrator = Orchestrator(fresh_conn)
    for _ in range(3):
        assert orchestrator.plan_dashboard({"question": "EC2 cost by account last month"})["query"]["filters"] == {"service": ["AmazonEC2"]}
    assert len(calls) == 1
