"""Anthropic and OpenAI spend: the report readers, what is kept, the workspace view and the routes. No real provider is called."""
from __future__ import annotations

import io
import json
import threading
import urllib.error
import urllib.parse
import urllib.request
from datetime import date, datetime, timezone

import pytest

from costlens import clouds
from costlens.ingest import ai_providers as src
from costlens.query import ai_providers as view
from costlens.store import connect

NOW = datetime(2026, 12, 25, 10, 0, tzinfo=timezone.utc)


class Answer(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *_):
        return False


def opener_for(pages: dict, seen: list):
    """Answers by path; a path with a list of pages answers them in turn."""
    def opener(request, timeout=None):
        url = urllib.parse.urlsplit(request.full_url)
        seen.append((url.path, urllib.parse.parse_qs(url.query), dict(request.header_items())))
        found = pages[url.path]
        doc = found.pop(0) if isinstance(found, list) else found
        if isinstance(doc, int):
            raise urllib.error.HTTPError(request.full_url, doc, "no", {}, io.BytesIO(b"{}"))
        return Answer(json.dumps(doc).encode())
    return opener


ANTHROPIC_COST = [
    {"data": [{"starting_at": "2026-12-23T00:00:00Z", "ending_at": "2026-12-24T00:00:00Z", "results": [
        {"currency": "USD", "amount": "1234.5", "workspace_id": "wrkspc_1", "description": "Claude Sonnet Usage - Input Tokens", "cost_type": "tokens",
         "model": "claude-sonnet-4-5", "token_type": "uncached_input_tokens"},
        {"currency": "USD", "amount": "250", "workspace_id": None, "description": "Web Search", "cost_type": "web_search", "model": None, "token_type": None}]}],
     "has_more": True, "next_page": "p2"},
    {"data": [{"starting_at": "2026-12-24T00:00:00Z", "ending_at": "2026-12-25T00:00:00Z", "results": [
        {"currency": "USD", "amount": "500", "workspace_id": "wrkspc_1", "cost_type": "tokens", "model": "claude-sonnet-4-5", "token_type": "output_tokens"},
        {"currency": "USD", "amount": "10", "workspace_id": "wrkspc_1", "cost_type": "tokens", "model": "claude-sonnet-4-5", "token_type": "cache_read_input_tokens"}]}],
     "has_more": False, "next_page": None}]
ANTHROPIC_USAGE = {"data": [{"starting_at": "2026-12-24T00:00:00Z", "results": [
    {"model": "claude-sonnet-4-5", "workspace_id": "wrkspc_1", "uncached_input_tokens": 1500, "output_tokens": 500, "cache_read_input_tokens": 3000,
     "cache_creation": {"ephemeral_1h_input_tokens": 100, "ephemeral_5m_input_tokens": 50}, "server_tool_use": {"web_search_requests": 2}}]}], "has_more": False}
OPENAI_COST = {"data": [{"object": "bucket", "start_time": 1798070400, "end_time": 1798156800, "results": [
    {"amount": {"value": 0.42, "currency": "usd"}, "line_item": "gpt-5, input", "project_id": "proj_a"},
    {"amount": {"value": "0.08", "currency": "usd"}, "line_item": "gpt-5, cached input", "project_id": "proj_a"},
    {"amount": {"value": 1.5, "currency": "usd"}, "line_item": "gpt-5, output", "project_id": None}]}], "has_more": False}
OPENAI_USAGE = {"data": [{"start_time": 1798070400, "results": [
    {"model": "gpt-5", "project_id": "proj_a", "input_tokens": 9000, "input_cached_tokens": 4000, "output_tokens": 700, "num_model_requests": 12}]}], "has_more": False}


def test_anthropic_reports_are_read_page_by_page_in_cents_and_tokens():
    seen = []
    pages = {"/v1/organizations/cost_report": list(ANTHROPIC_COST), "/v1/organizations/usage_report/messages": ANTHROPIC_USAGE}
    found = src.anthropic("sk-ant-admin01-test", date(2026, 12, 23), date(2026, 12, 25), opener_for(pages, seen))
    costs = {(r["day"], r["kind"]): r for r in found["costs"]}
    assert costs[("2026-12-23", "input")]["nanos"] == 12_345_000_000 and costs[("2026-12-23", "input")]["project"] == "wrkspc_1"  # 1234.5 cents
    assert costs[("2026-12-23", "web_search")]["project"] == "default" and costs[("2026-12-24", "cache_read")]["nanos"] == 100_000_000
    tokens = {r["kind"]: r["tokens"] for r in found["usage"]}
    assert tokens == {"input": 1500, "output": 500, "cache_read": 3000, "cache_write": 150, "web_search": 2}
    assert seen[1][1]["page"] == ["p2"] and seen[0][1]["group_by[]"] == ["workspace_id", "description"]
    assert seen[0][2]["X-api-key"] == "sk-ant-admin01-test" and seen[0][2]["Anthropic-version"]


def test_openai_reports_split_line_items_into_model_and_kind():
    seen = []
    found = src.openai("sk-admin-test", date(2026, 12, 24), date(2026, 12, 25),
                       opener_for({"/v1/organization/costs": OPENAI_COST, "/v1/organization/usage/completions": OPENAI_USAGE}, seen))
    costs = {r["kind"]: r for r in found["costs"]}
    assert costs["input"]["nanos"] == 420_000_000 and costs["cache_read"]["nanos"] == 80_000_000 and costs["output"]["project"] == "default"
    assert {r["model"] for r in found["costs"]} == {"gpt-5"} and found["costs"][0]["day"] == "2026-12-24"
    assert {r["kind"]: r["tokens"] for r in found["usage"]} == {"input": 5000, "cache_read": 4000, "output": 700, "requests": 12}
    assert seen[0][2]["Authorization"] == "Bearer sk-admin-test"


def test_a_refused_key_is_noted_without_the_key_and_kept_rows_stay(tmp_path):
    conn = connect(tmp_path / "a.sqlite")
    ok = lambda key, start, end: {"costs": [{"day": "2026-12-24", "model": "m", "project": "default", "kind": "input", "nanos": 5}], "usage": []}
    src.refresh(conn, NOW, providers=["openai"], readers={"openai": ok}, keys={"openai": "sk-admin-secret"})

    def refused(key, start, end):
        raise src.ProviderError("the admin key was refused")
    done = src.refresh(conn, NOW, providers=["openai"], readers={"openai": refused}, keys={"openai": "sk-admin-secret"})
    assert done == {"openai": {"provider": "openai", "error": "the admin key was refused"}}
    row = conn.execute("SELECT * FROM ai_provider_status WHERE provider = 'openai'").fetchone()
    assert row["error"] == "the admin key was refused" and "sk-admin" not in json.dumps(dict(row))
    assert conn.execute("SELECT SUM(nanos) FROM ai_provider_costs").fetchone()[0] == 5


def test_the_view_adds_both_providers_in_dollars_and_says_no_data_rather_than_zero(tmp_path, monkeypatch):
    monkeypatch.setenv("COSTLENS_ANTHROPIC_ADMIN_KEY", "x")
    conn = connect(tmp_path / "v.sqlite")
    with clouds.bill("USD"):
        empty = view.view(conn, 30, date(2026, 12, 25))
        assert empty["has_data"] is False and empty["total"] is None
        assert {p["provider"]: p["state"] for p in view.status(conn)} == {"anthropic": "waiting", "openai": "not_connected"}
        src.save(conn, "anthropic", date(2026, 11, 26), date(2026, 12, 26),
                 src.anthropic("k", date(2026, 12, 23), date(2026, 12, 25), opener_for({"/v1/organizations/cost_report": list(ANTHROPIC_COST),
                                                                                       "/v1/organizations/usage_report/messages": ANTHROPIC_USAGE}, [])), NOW)
        src.save(conn, "openai", date(2026, 11, 26), date(2026, 12, 26),
                 src.openai("k", date(2026, 12, 24), date(2026, 12, 25), opener_for({"/v1/organization/costs": OPENAI_COST,
                                                                                    "/v1/organization/usage/completions": OPENAI_USAGE}, [])), NOW)
        v = view.view(conn, 30, date(2026, 12, 25))
    assert v["total_nanos"] == 12_345_000_000 + 2_500_000_000 + 5_000_000_000 + 100_000_000 + 2_000_000_000 and v["total"] == "$21.94"  # half to even
    assert [p["provider"] for p in v["by_provider"]] == ["anthropic", "openai"] and v["by_provider"][1]["cost"] == "$2.00"
    assert v["by_model"][0]["model"] == "claude-sonnet-4-5" and v["by_model"][0]["cache_read"] == 3000
    assert v["chart"]["buckets"][-1] == "2026-12-25" and sum(v["chart"]["bucket_totals_cents"]) == 2194
    assert v["tokens"]["cached_share"] == "51.9" and v["tokens"]["requests"] == 12  # 7,000 cache reads of 13,500 input tokens
    only = view.view(conn, 30, date(2026, 12, 25), "openai")
    assert [s["key"] for s in only["chart"]["series"]] == ["openai"] and only["total_nanos"] == 2_000_000_000
    assert {p["provider"]: p["state"] for p in view.status(conn)} == {"anthropic": "ok", "openai": "ok"}


def test_the_routes_show_the_workspace_and_only_an_administrator_reads_now(tmp_path):
    from costlens.server import serve
    httpd = serve(str(tmp_path / "r.sqlite"), "127.0.0.1", 0)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{httpd.server_address[1]}"
    try:
        with urllib.request.urlopen(base + "/api/ai-providers?days=7") as r:
            doc = json.loads(r.read())
        assert doc["view"]["days"] == 7 and doc["view"]["has_data"] is False and [p["state"] for p in doc["providers"]] == ["not_connected"] * 2
        with urllib.request.urlopen(base + "/api/home") as r:
            assert json.loads(r.read())["workspaces"][-1] == {"workspace": "ai", "name": "AI providers", "state": "not_connected", "icon": None}
        with pytest.raises(urllib.error.HTTPError) as e:
            urllib.request.urlopen(urllib.request.Request(base + "/api/ai-providers/refresh", data=b"{}", headers={"Content-Type": "application/json"}))
        assert e.value.code == 400  # no key set up
        with pytest.raises(urllib.error.HTTPError) as e:
            urllib.request.urlopen(base + "/api/ai-providers?provider=other")
        assert e.value.code == 400
        with urllib.request.urlopen(base + "/static/ai-providers.js") as r:
            assert b"CostLensAIProviders" in r.read()
    finally:
        httpd.shutdown()
