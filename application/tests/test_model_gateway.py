import json

import pytest

from costlens.agent import model_gateway, session
from costlens.agent.investigator import ModelTurn, from_converse
from costlens.agent.model_gateway import ModelGateway, Route, classify

TIERS = {"summary": "eu.anthropic.claude-haiku-5-5", "variance": "eu.anthropic.claude-sonnet-5-5",
         "investigation": "eu.anthropic.claude-opus-5-5"}


@pytest.mark.parametrize("agent,task,tier", [
    ("visualize", "Show cost by service for last month", "summary"),
    ("optimize", "what are the top 3 savings opportunities right now?", "summary"),
    ("visualize", "Why did costs increase in October compared to September?", "variance"),
    ("visualize", "Daily EC2 trend for the last 30 days", "variance"),
    ("visualize", "Investigate the root cause of the EC2 growth in MCG Aras PLM", "investigation"),
    ("operate", "Prepare a short proposed action plan", "investigation"),
    ("optimize", "Give me a step-by-step plan to cut RDS cost", "investigation"),
])
def test_routing_rules(agent, task, tier):
    assert classify(agent, task)[0] == tier


def test_many_specialists_or_long_tasks_go_to_investigation():
    assert classify("visualize", "Show cost", ("visualize", "optimize", "operate"))[0] == "investigation"
    assert classify("visualize", "show cost " * 100)[0] == "investigation"


def test_tiers_fall_back_to_single_model(monkeypatch):
    monkeypatch.delenv("COSTLENS_MODEL_TIERS", raising=False)
    monkeypatch.setenv("COSTLENS_BEDROCK_MODEL", "eu.anthropic.claude-opus-5-5")
    assert set(model_gateway.tiers_from_env().values()) == {"eu.anthropic.claude-opus-5-5"}
    monkeypatch.setenv("COSTLENS_MODEL_TIERS", json.dumps({"summary": "bad model id!"}))
    with pytest.raises(ValueError):
        model_gateway.tiers_from_env()


class Client:
    def __init__(self, model):
        self.model = model


def gateway():
    return ModelGateway(TIERS, Client)


def test_quality_failure_escalates_once_and_keeps_all_usage():
    calls = []
    def attempt(client):
        calls.append(client.model)
        if len(calls) == 1:
            return {"status": "failed", "reason": "rejected", "input_tokens": 100, "output_tokens": 10, "tokens": 110, "turns": 2}
        return {"status": "ok", "answer": "ok", "input_tokens": 200, "output_tokens": 20, "cache_read_tokens": 50, "tokens": 270, "turns": 1}
    g = gateway()
    result = model_gateway.run(g, g.route("visualize", "Show cost by service"), attempt)
    assert calls == [TIERS["summary"], TIERS["variance"]]
    assert result["model"] == TIERS["variance"] and result["tier"] == "variance"
    assert result["escalated_from"] == {"tier": "summary", "model": TIERS["summary"], "reason": "rejected"}
    assert result["input_tokens"] == 300 and result["tokens"] == 380 and result["turns"] == 3
    assert [u["model"] for u in result["model_usage"]] == [TIERS["summary"], TIERS["variance"]]


@pytest.mark.parametrize("reason", ["refused", "budget_exhausted"])
def test_refusals_and_budget_limits_never_escalate(reason):
    calls = []
    def attempt(client):
        calls.append(client.model)
        return {"status": "failed", "reason": reason}
    g = gateway()
    result = model_gateway.run(g, g.route("visualize", "Show cost"), attempt)
    assert calls == [TIERS["summary"]] and "escalated_from" not in result


def test_top_tier_has_nowhere_to_escalate():
    g = gateway()
    assert g.escalation(Route("investigation", TIERS["investigation"], "")) is None
    calls = []
    model_gateway.run(g, g.route("operate", "plan"), lambda c: calls.append(c.model) or {"status": "failed", "reason": "rejected"})
    assert calls == [TIERS["investigation"]]


def test_unavailable_model_falls_back_to_the_most_capable_tier():
    calls = []
    def attempt(client):
        calls.append(client.model)
        if client.model != TIERS["investigation"]:
            return {"status": "failed", "reason": "model_error"}
        return {"status": "ok", "answer": "ok"}
    g = gateway()
    result = model_gateway.run(g, g.route("visualize", "Show cost by service"), attempt)
    assert calls == [TIERS["summary"], TIERS["investigation"]] and result["status"] == "ok"
    assert result["route_reason"].startswith("fallback") and result["escalated_from"]["reason"] == "model_error"


def test_converse_cache_usage_is_parsed():
    turn = from_converse({"stopReason": "end_turn", "output": {"message": {"content": [{"text": "ok"}]}},
                          "usage": {"inputTokens": 40, "outputTokens": 5, "cacheReadInputTokens": 3000, "cacheWriteInputTokens": 0}})
    assert (turn.input_tokens, turn.cache_read_tokens, turn.cache_write_tokens) == (40, 3000, 0)


def test_claude_converse_client_adds_cache_points(monkeypatch):
    from costlens.agent.investigator import ConverseModelClient
    sent = {}
    class SDK:
        def converse(self, **kwargs):
            sent.update(kwargs)
            return {"stopReason": "end_turn", "output": {"message": {"content": [{"text": "ok"}]}}, "usage": {}}
    client = ConverseModelClient("eu-central-1", "eu.anthropic.claude-haiku-5-5")
    client.client = SDK()
    client.create("system", [{"role": "user", "content": "hi"}], [{"name": "t", "description": "d", "input_schema": {"type": "object"}}])
    assert sent["system"][-1] == {"cachePoint": {"type": "default"}} and sent["toolConfig"]["tools"][-1] == {"cachePoint": {"type": "default"}}
    assert "temperature" not in sent["inferenceConfig"]


def test_cost_uses_each_model_price_and_cache_rates(monkeypatch, fresh_conn):
    monkeypatch.setenv("COSTLENS_MODEL_PRICES", json.dumps({
        TIERS["summary"]: {"label": "Haiku", "input": 0.11, "output": 0.55, "cache_read": 0.011, "cache_write": 0.1375},
        TIERS["investigation"]: {"label": "Opus", "input": 4.4, "output": 22, "cache_read": 0.22, "cache_write": 5.5}}))
    monkeypatch.setenv("COSTLENS_DEFAULT_PRICE_MODEL", TIERS["investigation"])
    trace = [{"event": "handoff", "agent": "visualize", "model_usage": [
                 {"model": TIERS["summary"], "input_tokens": 1_000_000, "output_tokens": 0, "cache_read_tokens": 1_000_000}]},
             {"event": "handoff", "agent": "operate", "model_usage": [
                 {"model": TIERS["investigation"], "input_tokens": 0, "output_tokens": 1_000_000}]}]
    cost = session.estimate(0, 0, trace)
    assert cost["by_agent"] == {"visualize": 0.121, "operate": 22.0}
    assert cost["by_model"] == {"Haiku": 0.121, "Opus": 22.0} and cost["model_usd"] == 22.121
    old = session.estimate(1_000_000, 0, [])  # runs recorded before the gateway use the default model price
    assert old["model_usd"] == 4.4
    session.record_run(fresh_conn, "u", None, "m", "q", {"status": "ok", "input_tokens": 10, "cache_read_tokens": 90,
                                                          "output_tokens": 5, "trace": trace}, 1)
    assert session.tokens_this_month(fresh_conn) == 105  # cached input still counts toward the monthly cap


def test_repair_preamble_is_removed_but_figures_are_kept():
    from costlens.agent.investigator import _strip_repair_preamble
    text = ("You're absolutely right \u2014 I calculated those figures myself rather than copying them. Here is the corrected answer.\n\n---\n\n"
            "## October vs. September\n- **October total:** $142,732.38")
    assert _strip_repair_preamble(text).startswith("## October vs. September")
    kept = "Sorry, only $142,732.38 is available for October."
    assert _strip_repair_preamble(kept) == kept
    plain = "October cost $142,732.38."
    assert _strip_repair_preamble(plain) == plain


def test_with_nothing_configured_the_models_own_list_price_is_used(monkeypatch):
    for name in ("COSTLENS_MODEL_PRICES", "COSTLENS_MODEL_PRICE", "COSTLENS_DEFAULT_PRICE_MODEL"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("COSTLENS_BEDROCK_MODEL", "us.amazon.ergo-1.0")
    cost = session.estimate(0, 0, [{"event": "handoff", "agent": "visualize", "model_usage": [
        {"model": "us.amazon.ergo-1.0", "input_tokens": 1_000_000, "output_tokens": 1_000_000, "cache_read_tokens": 1_000_000, "cache_write_tokens": 1_000_000}]}])
    assert cost["model_usd"] == 5.808 and cost["by_model"] == {"Amazon Ergo 1.0": 5.808}  # 1.10 + 3.30 + 0.033 + 1.375
    assert session.estimate(8_000, 2_314, [])["model_usd"] == 0.0164  # a run recorded without a breakdown: the site's model
    monkeypatch.setenv("COSTLENS_BEDROCK_MODEL", "some.model-nobody-priced")
    assert session.prices() is None  # a model CostLens has no price for is never priced as another one
    monkeypatch.setenv("COSTLENS_MODEL_PRICE", "2,4")
    assert session.prices()["models"]["default"]["input"] == 2.0  # what an operator sets still wins


def test_a_converse_call_without_tools_sends_no_tool_list():
    """Converse refuses an empty tool list; the owner's summary is written without tools."""
    from costlens.agent.investigator import ConverseModelClient
    sent = {}

    class SDK:
        def converse(self, **kwargs):
            sent.update(kwargs)
            return {"stopReason": "end_turn", "output": {"message": {"content": [{"text": "ok"}]}}, "usage": {}}
    client = ConverseModelClient("eu-central-1", "eu.anthropic.claude-haiku-5-5")
    client.client = SDK()
    client.create("system", [{"role": "user", "content": "hi"}], [])
    assert "toolConfig" not in sent and sent["system"][-1] == {"cachePoint": {"type": "default"}}
