"""Anthropic and OpenAI spend: the report readers, what is kept, the workspace view and the routes. No real provider is called."""
from __future__ import annotations

import io
import json
import threading
import urllib.error
import urllib.parse
import urllib.request
from datetime import date, datetime, timedelta, timezone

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
        found = pages.get(url.path, 404)  # a path a test does not give answers 404, as a missing report would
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
        states = {p["provider"]: p["state"] for p in view.status(conn)}
        assert states["anthropic"] == "waiting" and set(states.values()) == {"waiting", "not_connected"} and len(states) == 5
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
    assert {p["provider"]: p["state"] for p in view.status(conn) if p["provider"] in ("anthropic", "openai")} == {"anthropic": "ok", "openai": "ok"}


def test_the_routes_show_the_workspace_and_only_an_administrator_reads_now(tmp_path):
    from costlens.server import serve
    httpd = serve(str(tmp_path / "r.sqlite"), "127.0.0.1", 0)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{httpd.server_address[1]}"
    try:
        with urllib.request.urlopen(base + "/api/ai-providers?days=7") as r:
            doc = json.loads(r.read())
        assert doc["view"]["days"] == 7 and doc["view"]["has_data"] is False and [p["state"] for p in doc["providers"]] == ["not_connected"] * 5 and doc["tools"] == []
        with urllib.request.urlopen(base + "/api/home") as r:
            assert json.loads(r.read())["workspaces"][-2] == {"workspace": "ai", "name": "AI providers", "state": "not_connected", "icon": "logos/ai.png"}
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


from costlens.ingest import ai_tools  # noqa: E402


def test_github_copilot_seats_and_charges_are_read_and_seat_price_comes_from_the_bill():
    seen = []
    seats = {"total_seats": 3, "seats": [
        {"assignee": {"login": "ana"}, "plan_type": "business", "created_at": "2026-01-02T00:00:00Z", "last_activity_at": "2026-12-20T10:00:00Z"},
        {"assignee": {"login": "ben"}, "plan_type": "business", "created_at": "2026-02-02T00:00:00Z", "last_activity_at": "2026-09-01T10:00:00Z"},
        {"assignee": {"login": "cy"}, "plan_type": "business", "created_at": "2026-12-20T00:00:00Z", "last_activity_at": None, "pending_cancellation_date": None}]}
    usage = {"usageItems": [{"product": "copilot", "sku": "Copilot Business", "netAmount": 1.9}, {"product": "actions", "sku": "Linux", "netAmount": 5},
                            {"product": "Copilot", "sku": "Copilot AI Credits", "netAmount": 99}]}
    credits = {"usageItems": [{"product": "copilot", "sku": "Copilot AI Credits", "model": "claude-sonnet-4.5", "grossQuantity": 120, "netAmount": 0.6}]}
    pages = {"/orgs/acme/copilot/billing": {"plan_type": "business", "seat_breakdown": {"total": 3}}, "/orgs/acme/copilot/billing/seats": seats,
             "/organizations/acme/settings/billing/usage": usage, "/organizations/acme/settings/billing/ai_credit/usage": credits}
    found = ai_tools.github_copilot({"org": "acme", "token": "ghp_test"}, date(2026, 11, 26), date(2026, 12, 26), opener_for(pages, seen))
    kinds = {}
    for c in found["costs"]:
        kinds[c["kind"]] = kinds.get(c["kind"], 0) + c["nanos"]
    assert kinds == {"seats": 30 * 1_900_000_000, "ai_credits": 30 * 600_000_000}  # Actions and the credit line of the usage report left out
    assert found["usage"][0] == {"day": "2026-11-26", "model": "claude-sonnet-4.5", "project": "acme", "kind": "ai_credits", "tokens": 120}
    assert [s["user"] for s in found["seats"]] == ["ana", "ben", "cy"] and found["summary"]["price_source"] == "bill"
    assert found["summary"]["seat_price_nanos"] == 30 * 1_900_000_000 // 3  # a month of seat charges shared by the seats held now
    assert seen[0][2]["Authorization"] == "Bearer ghp_test" and seen[2][1]["day"] == ["26"]


def test_m365_copilot_reads_licences_and_last_use_and_prices_at_list_unless_set(monkeypatch):
    seen = []
    pages = {"/tenant-1/oauth2/v2.0/token": {"access_token": "t"},
             "/v1.0/subscribedSkus": {"value": [{"skuPartNumber": "Microsoft_365_Copilot", "prepaidUnits": {"enabled": 50}, "consumedUnits": 40},
                                                 {"skuPartNumber": "Microsoft_Copilot_Studio_Viral_Trial", "prepaidUnits": {"enabled": 1000}, "consumedUnits": 3},
                                                 {"skuPartNumber": "ENTERPRISEPACK", "prepaidUnits": {"enabled": 900}, "consumedUnits": 800}]},
             "/v1.0/copilot/reports/getMicrosoft365CopilotUsageUserDetail(period='D30')": 404,
             "/beta/reports/getMicrosoft365CopilotUsageUserDetail(period='D30')": {"value": [
                 {"userPrincipalName": "a@x.com", "lastActivityDate": "2026-12-22"}, {"userPrincipalName": "b@x.com", "lastActivityDate": ""}]}}
    found = ai_tools.m365_copilot({"tenant_id": "tenant-1", "client_id": "c", "client_secret": "s"}, date(2026, 12, 23), date(2026, 12, 26), opener_for(pages, seen))
    assert found["summary"]["bought"] == 50 and found["summary"]["seats"] == 40 and found["summary"]["price_source"] == "list"
    assert found["summary"]["seat_price_nanos"] == 30 * 10**9 and found["costs"] == []
    assert [(s["user"], s["last_active"]) for s in found["seats"]] == [("a@x.com", "2026-12-22"), ("b@x.com", None)]
    assert seen[0][0] == "/tenant-1/oauth2/v2.0/token" and seen[1][2]["Authorization"] == "Bearer t"
    monkeypatch.setenv("COSTLENS_M365_COPILOT_SEAT_USD", "25.5")
    found = ai_tools.m365_copilot({"tenant_id": "tenant-1", "client_id": "c", "client_secret": "s"}, date(2026, 12, 23), date(2026, 12, 26),
                                  opener_for({**pages, "/v1.0/copilot/reports/getMicrosoft365CopilotUsageUserDetail(period='D30')": {"value": []}}, []))
    assert found["summary"]["seat_price_nanos"] == 25_500_000_000 and found["summary"]["price_source"] == "set"


def test_cursor_reads_members_activity_and_charged_usage():
    seen = []
    pages = {"/teams/members": {"teamMembers": [{"email": "a@x.com", "role": "member"}, {"email": "b@x.com", "role": "owner"}, {"email": "gone@x.com", "isRemoved": True}]},
             "/teams/daily-usage-data": [{"data": [{"email": "a@x.com", "day": "2026-12-20", "isActive": True}, {"email": "b@x.com", "day": "2026-12-21", "isActive": False}],
                                          "pagination": {"hasNextPage": True}},
                                         {"data": [{"email": "a@x.com", "day": "2026-12-24", "isActive": True}], "pagination": {"hasNextPage": False}}],
             "/teams/filtered-usage-events": {"usageEvents": [
                 {"timestamp": "1798070400000", "model": "claude-4.5-sonnet", "chargedCents": 12.5, "tokenUsage": {"inputTokens": 1000, "outputTokens": 200}},
                 {"timestamp": "1798074000000", "model": "claude-4.5-sonnet", "chargedCents": 7.5, "tokenUsage": {"inputTokens": 500}},
                 {"timestamp": "1798074000000", "model": "auto", "chargedCents": 0}], "pagination": {"hasNextPage": False}}}
    found = ai_tools.cursor({"key": "key_test"}, date(2026, 12, 24), date(2026, 12, 26), opener_for(pages, seen))
    assert found["costs"] == [{"day": "2026-12-24", "model": "claude-4.5-sonnet", "project": "team", "kind": "usage", "nanos": 200_000_000}]
    assert {(u["kind"], u["tokens"]) for u in found["usage"]} == {("input", 1500), ("output", 200)}
    assert [(s["user"], s["last_active"]) for s in found["seats"]] == [("a@x.com", "2026-12-24"), ("b@x.com", None)]
    assert found["summary"]["seat_price_nanos"] is None and seen[0][2]["Authorization"].startswith("Basic ")


def test_idle_seats_are_counted_and_priced_and_new_seats_are_not_idle(tmp_path):
    conn = connect(tmp_path / "t.sqlite")
    found = {"costs": [], "usage": [], "seats": [
        {"user": "used", "last_active": "2026-12-20"}, {"user": "old", "last_active": "2026-08-01", "assigned_at": "2026-01-01"},
        {"user": "never", "last_active": None, "assigned_at": "2026-03-01"}, {"user": "new", "last_active": None, "assigned_at": "2026-12-20"}],
        "summary": {"plan": "Microsoft 365 Copilot", "seats": 4, "bought": 6, "seat_price_nanos": 30 * 10**9, "price_source": "list"}}
    src.save(conn, "m365_copilot", date(2026, 12, 23), date(2026, 12, 26), found, NOW)
    with clouds.bill("USD"):
        [t] = view.tools(conn, date(2026, 12, 25))
    assert (t["seats"], t["used"], t["new"], t["idle"], t["unassigned"]) == (4, 1, 1, 2, 2)
    assert t["idle_monthly"] == "$120.00" and [p["user"] for p in t["idle_people"]] == ["never", "old"]  # 2 idle + 2 never given out, at $30
    with clouds.bill("USD"):
        assert view.tools(conn, date(2026, 12, 25), "cursor") == []


def _row(day, model, kind, nanos, project=""):
    return {"day": day, "model": model, "project": project, "kind": kind, "nanos": nanos}


def _use(day, model, kind, tokens, project=""):
    return {"day": day, "model": model, "project": project, "kind": kind, "tokens": tokens}


def test_the_overview_splits_use_from_seats_forecasts_the_month_and_gathers_model_families(tmp_path):
    conn = connect(tmp_path / "i.sqlite")
    src.save(conn, "anthropic", date(2026, 12, 1), date(2026, 12, 26), {"costs": [
        _row("2026-12-10", "claude-opus-4-5", "input", 70 * 10**9, "app"), _row("2026-12-24", "claude-opus-4-5", "input", 14 * 10**9, "app"),
        _row("2026-12-24", "claude-haiku-4-5", "input", 1 * 10**9, "new-bot")], "usage": []}, NOW)
    src.save(conn, "openai", date(2026, 12, 1), date(2026, 12, 26), {"costs": [_row("2026-12-24", "gpt-5-mini", "output", 7 * 10**9)], "usage": []}, NOW)
    src.save(conn, "github_copilot", date(2026, 12, 1), date(2026, 12, 26), {"costs": [_row("2026-12-01", "", "seats", 38 * 10**9)], "usage": [],
             "seats": [{"user": "a@x.com", "last_active": "2026-12-24"}, {"user": "b@x.com", "last_active": "2026-12-01"}],
             "summary": {"seats": 2, "seat_price_nanos": 19 * 10**9, "price_source": "bill"}}, NOW)
    src.save(conn, "m365_copilot", date(2026, 12, 1), date(2026, 12, 26), {"costs": [], "usage": [],
             "seats": [{"user": "A@X.com", "last_active": "2026-12-23"}], "summary": {"seats": 1, "bought": 1, "seat_price_nanos": 30 * 10**9, "price_source": "list"}}, NOW)
    with clouds.bill("USD"):
        ins = view.insights(conn, 30, date(2026, 12, 25))
        ppl = view.people(conn)
    assert ins["per_use"] == "$92.00" and ins["per_seat"] == "$38.00"
    # 130 so far in December; the last 7 days had 22, so 6 days left add 22*6/7
    assert ins["so_far"] == "$130.00" and ins["forecast_nanos"] == 130 * 10**9 + 22 * 10**9 * 6 // 7
    assert [(f["family"], f["cost"]) for f in ins["families"]] == [("Claude", "$85.00"), ("GPT and o-series", "$7.00")]
    assert ins["top_tier"] == "$84.00"  # Opus; gpt-5-mini is not top tier
    gh, m365 = ins["adoption"]
    assert (gh["seats"], gh["used"], gh["used_week"], gh["per_active"]) == (2, 2, 1, "$19.00") and gh["billed_seats"] is True
    assert m365["per_active"] == "$30.00" and ins["seat_estimates"] == [{"provider": "m365_copilot", "name": "Microsoft 365 Copilot", "monthly": "$30.00", "price_source": "list"}]
    assert any(m["key"] == "new-bot" and "new this week" in m["text"] for m in ins["movers"])
    assert ppl[0]["person"] == "a@x.com" and [t["provider"] for t in ppl[0]["tools"]] == ["github_copilot", "m365_copilot"]


def test_recommendations_count_idle_seats_once_and_keep_caching_and_smaller_models_as_estimates(tmp_path):
    conn = connect(tmp_path / "o.sqlite")
    src.save(conn, "anthropic", date(2026, 12, 1), date(2026, 12, 26), {"costs": [
        _row("2026-12-20", "claude-opus-4-5", "input", 60 * 10**9), _row("2026-12-20", "claude-opus-4-5", "output", 20 * 10**9),
        _row("2026-12-20", "claude-haiku-4-5", "input", 2 * 10**9), _row("2026-12-20", "claude-sonnet-4-5", "input", 30 * 10**9),
        _row("2026-12-20", "claude-sonnet-4-5", "cache_read", 3 * 10**9)],
        "usage": [_use("2026-12-20", "claude-opus-4-5", "input", 4_000_000), _use("2026-12-20", "claude-opus-4-5", "output", 200_000),
                  _use("2026-12-20", "claude-haiku-4-5", "input", 2_000_000), _use("2026-12-20", "claude-sonnet-4-5", "input", 10_000_000),
                  _use("2026-12-20", "claude-sonnet-4-5", "cache_read", 10_000_000)]}, NOW)
    src.save(conn, "github_copilot", date(2026, 12, 1), date(2026, 12, 26), {"costs": [], "usage": [],
             "seats": [{"user": "dev@x.com", "last_active": "2026-09-01"}], "summary": {"seats": 1, "seat_price_nanos": 19 * 10**9, "price_source": "bill"}}, NOW)
    src.save(conn, "cursor", date(2026, 12, 1), date(2026, 12, 26), {"costs": [], "usage": [],
             "seats": [{"user": "Dev@x.com", "last_active": "2026-12-22"}], "summary": {"seats": 1}}, NOW)
    with clouds.bill("USD"):
        r = view.recommendations(conn, date(2026, 12, 25))
    kinds = {c["kind"]: c for c in r["cards"]}
    assert r["counted"] == "$19.00" and kinds["idle_seats"]["counted"] is True  # the GitHub seat only; Cursor has no price
    assert kinds["two_tools"]["pairs"] == [{"person": "dev@x.com", "keep": "Cursor", "drop": "GitHub Copilot"}] and kinds["two_tools"]["monthly"] is None
    cache = [c for c in r["cards"] if c["kind"] == "caching"]
    assert [c["model"] for c in cache] == ["claude-opus-4-5"]  # Sonnet already reads half its input from the cache; Haiku spends under $10
    assert cache[0]["monthly"] is None  # no cache reads on the bill for Opus to price from
    [model] = [c for c in r["cards"] if c["kind"] == "cheaper_model"]
    # Sonnet is the most used smaller Claude: $3 per million input tokens against Opus's $15, so 20% of Opus's $80: $64 less
    assert model["model"] == "claude-opus-4-5" and model["monthly"] == "$64.00" and model["counted"] is False and "20%" in model["basis"]
    assert r["possible_top"] == "$64.00"


def test_the_overview_and_optimize_routes_answer_when_nothing_is_connected(tmp_path):
    from costlens.server import serve
    httpd = serve(str(tmp_path / "q.sqlite"), "127.0.0.1", 0)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{httpd.server_address[1]}"
    try:
        with urllib.request.urlopen(base + "/api/ai-providers?days=30") as r:
            doc = json.loads(r.read())
        assert doc["insights"]["families"] == [] and doc["insights"]["forecast"] is None
        with urllib.request.urlopen(base + "/api/ai-providers?days=30&provider=cursor") as r:
            assert json.loads(r.read())["insights"] is None
        with urllib.request.urlopen(base + "/api/ai-providers/optimize") as r:
            assert json.loads(r.read()) == {"cards": [], "counted_nanos": 0, "counted": None, "possible_top": None}
        with urllib.request.urlopen(base + "/api/ai-providers/people") as r:
            assert json.loads(r.read()) == {"people": []}
    finally:
        httpd.shutdown()


# ---------------------------------------------------------------- use over time, who spends, hours, and the advice built on them

def test_the_readers_bring_hours_daily_counts_active_days_and_spend_per_person():
    hourly = {"data": [{"starting_at": "2026-12-24T03:00:00Z", "results": [
        {"model": "claude-sonnet-4-5", "workspace_id": "wrkspc_1", "service_tier": "batch", "uncached_input_tokens": 10, "output_tokens": 5},
        {"model": "claude-sonnet-4-5", "workspace_id": "wrkspc_1", "service_tier": "standard", "uncached_input_tokens": 7}]}], "has_more": False}
    seen = []
    found = src.anthropic("k", date(2026, 12, 23), date(2026, 12, 25),
                          opener_for({"/v1/organizations/cost_report": list(ANTHROPIC_COST), "/v1/organizations/usage_report/messages": [ANTHROPIC_USAGE, hourly]}, seen))
    assert found["hours"] == [{"hour": "2026-12-24T03", "model": "claude-sonnet-4-5", "project": "wrkspc_1", "batch": True, "tokens": 15},
                              {"hour": "2026-12-24T03", "model": "claude-sonnet-4-5", "project": "wrkspc_1", "batch": False, "tokens": 7}]
    assert seen[-1][1]["bucket_width"] == ["1h"] and "service_tier" in seen[-1][1]["group_by[]"]
    # an organisation that may not read hours still gets its days
    days_only = src.openai("k", date(2026, 12, 24), date(2026, 12, 25),
                           opener_for({"/v1/organization/costs": OPENAI_COST, "/v1/organization/usage/completions": [OPENAI_USAGE, 403]}, []))
    assert "hours" not in days_only and days_only["costs"]

    gh = {"/orgs/acme/copilot/billing": {"plan_type": "business", "seat_breakdown": {"total": 1}}, "/orgs/acme/copilot/billing/seats": {"seats": [], "total_seats": 0},
          "/organizations/acme/settings/billing/usage": {"usageItems": []}, "/orgs/acme/copilot/metrics": [[{"date": "2026-12-23", "total_active_users": 4}, {"date": "2026-12-24", "total_active_users": 6}]]}
    found = ai_tools.github_copilot({"org": "acme", "token": "t"}, date(2026, 12, 24), date(2026, 12, 25), opener_for(gh, []))
    assert found["daily"] == [{"day": "2026-12-23", "active": 4}, {"day": "2026-12-24", "active": 6}]

    m365 = {"/tenant-1/oauth2/v2.0/token": {"access_token": "t"}, "/v1.0/subscribedSkus": {"value": []},
            "/v1.0/copilot/reports/getMicrosoft365CopilotUsageUserDetail(period='D30')": {"value": []},
            "/beta/reports/getMicrosoft365CopilotUserCountTrend(period='D30')": {"value": [{"adoptionByDate": [
                {"reportDate": "2026-12-23", "anyAppEnabledUsers": 30, "anyAppActiveUsers": 12}]}]}}
    found = ai_tools.m365_copilot({"tenant_id": "tenant-1", "client_id": "c", "client_secret": "s"}, date(2026, 12, 24), date(2026, 12, 25), opener_for(m365, []))
    assert found["daily"] == [{"day": "2026-12-23", "active": 12}]

    cursor = {"/teams/members": {"teamMembers": [{"email": "A@x.com"}]},
              "/teams/daily-usage-data": {"data": [{"email": "A@x.com", "day": "2026-12-20", "isActive": True}], "pagination": {}},
              "/teams/filtered-usage-events": {"usageEvents": [{"timestamp": "1798070400000", "model": "m", "chargedCents": 250, "userEmail": "A@x.com"}], "pagination": {}}}
    found = ai_tools.cursor({"key": "k"}, date(2026, 12, 24), date(2026, 12, 26), opener_for(cursor, []))
    assert found["activity"] == [{"day": "2026-12-20", "user": "a@x.com"}]
    assert found["user_spend"] == [{"day": "2026-12-24", "user": "a@x.com", "nanos": 2_500_000_000}]


def _seed_tool(conn, provider, seats, days=(), daily=(), spend=(), price=None, plan=""):
    src.save(conn, provider, date(2026, 11, 26), date(2026, 12, 26), {"costs": [], "usage": [], "seats": seats,
             "summary": {"seats": len(seats), "seat_price_nanos": price, "price_source": "set" if price else None, "plan": plan},
             **({"activity": [{"day": d, "user": u} for u, d in days]} if days else {}),
             **({"daily": [{"day": d, "active": n} for d, n in daily]} if daily else {}),
             **({"user_spend": [{"day": d, "user": u, "nanos": n} for u, d, n in spend]} if spend else {})}, NOW)


def test_regular_users_heatmap_and_concentration(tmp_path):
    conn = connect(tmp_path / "h.sqlite")
    weekdays = [d for d in (date(2026, 11, 28) + timedelta(days=i) for i in range(28)) if d.weekday() < 5]
    days = [("reg@x.com", d.isoformat()) for d in weekdays[:12]] + [("some@x.com", d.isoformat()) for d in weekdays[:4]]
    _seed_tool(conn, "cursor", [{"user": "reg@x.com", "last_active": "2026-12-24"}, {"user": "some@x.com", "last_active": "2026-12-10"}], days=days,
               spend=[(f"p{i}@x.com", "2026-12-20", n * 10**9) for i, n in enumerate([50, 5, 4, 3, 2, 1])])
    _seed_tool(conn, "github_copilot", [{"user": f"u{i}", "last_active": "2026-12-24"} for i in range(10)],
               daily=[((date(2026, 11, 2) + timedelta(days=i)).isoformat(), 2 if i < 14 else 8) for i in range(53)])
    with clouds.bill("USD"):
        assert view.regular_users(conn, "cursor", date(2026, 12, 25)) == 1 and view.regular_users(conn, "github_copilot", date(2026, 12, 25)) is None
        maps = {m["provider"]: m for m in view.heatmap(conn, date(2026, 12, 25))}
        conc = view.concentration(conn, 30, date(2026, 12, 25))
    gh = maps["github_copilot"]
    assert len(gh["weeks"]) == 8 and gh["weeks"][-1]["start"] == "2026-12-21" and gh["weeks"][-1]["days"][3]["active"] == 8 and gh["weeks"][-1]["days"][4] is None
    assert gh["weeks"][-1]["days"][5] is None  # Saturday 26 December has not happened yet
    assert gh["trend"] == "Weekday use rose from about 2 to 8 people a day."
    assert conc["people"] == {"count": 6, "top": 1, "share": "76.9", "spend": "$50.00", "names": [{"name": "p0@x.com", "cost": "$50.00"}]}
    assert conc["projects"] is None  # fewer than five projects


def test_light_users_plan_down_and_spend_caps(tmp_path, monkeypatch):
    conn = connect(tmp_path / "l.sqlite")
    _seed_tool(conn, "cursor", [{"user": "light@x.com", "last_active": "2026-12-20"}, {"user": "busy@x.com", "last_active": "2026-12-24"}],
               days=[("light@x.com", "2026-12-20"), ("light@x.com", "2026-12-10")] + [("busy@x.com", f"2026-12-{d:02d}") for d in range(1, 25)],
               spend=[(u, "2026-12-20", n * 10**9) for u, n in (("a@x.com", 10), ("b@x.com", 12), ("c@x.com", 8), ("d@x.com", 11), ("big@x.com", 90))],
               price=40 * 10**9)
    _seed_tool(conn, "github_copilot", [{"user": "ent", "last_active": "2026-12-24"}, {"user": "gone", "last_active": "2026-06-01"}], plan="enterprise")
    conn.execute("UPDATE ai_tool_seats SET plan = 'enterprise' WHERE provider = 'github_copilot'")
    with clouds.bill("USD"):
        cards = {c["kind"]: c for c in view.recommendations(conn, date(2026, 12, 25))["cards"]}
    assert cards["light_users"]["people"] == ["light@x.com (2 days)"] and cards["light_users"]["monthly"] == "$40.00" and not cards["light_users"]["counted"]
    assert cards["plan_down"]["people"] == ["ent"] and cards["plan_down"]["monthly"] == "$20.00"  # the idle Enterprise seat is in idle seats already
    cap = cards["spend_cap"]  # middle person $11, so a limit of $33; the one above it spent $57 more
    assert cap["people"] == ["big@x.com ($90.00)"] and cap["monthly"] == "$57.00" and "$33.00" in cap["title"]
    monkeypatch.setenv("COSTLENS_GITHUB_COPILOT_ENTERPRISE_USD", "29")
    with clouds.bill("USD"):
        assert {c["kind"]: c for c in view.recommendations(conn, date(2026, 12, 25))["cards"]}["plan_down"]["monthly"] == "$10.00"


def test_batch_needs_round_the_clock_use_and_commitments_need_cloud_credits(tmp_path):
    conn = connect(tmp_path / "b.sqlite")
    start = datetime(2026, 12, 22, 0, tzinfo=timezone.utc)
    hours = [{"hour": (start + timedelta(hours=h)).strftime("%Y-%m-%dT%H"), "model": "claude-sonnet-4-5", "project": "jobs", "batch": False, "tokens": 1000}
             for h in range(72)]
    hours += [{"hour": (start + timedelta(hours=h)).strftime("%Y-%m-%dT%H"), "model": "claude-opus-4-5", "project": "chat", "batch": False, "tokens": 500}
              for h in range(72) if 9 <= (h % 24) <= 18]  # office hours: people wait for these
    src.save(conn, "anthropic", date(2026, 12, 1), date(2026, 12, 26), {"costs": [
        _row("2026-12-20", "claude-sonnet-4-5", "input", 40 * 10**9, "jobs"), _row("2026-12-20", "claude-opus-4-5", "input", 30 * 10**9, "chat")],
        "usage": [], "hours": hours}, NOW)
    with clouds.bill("USD"):
        r = view.recommendations(conn, date(2026, 12, 25), lambda: {"aws": {"credits_nanos": 25 * 10**9}, "azure": {"connected": True}})
        none = view.recommendations(conn, date(2026, 12, 25), lambda: {"aws": {"credits_nanos": 0}, "azure": None})
    [batch] = [c for c in r["cards"] if c["kind"] == "batch"]
    assert batch["model"] == "claude-sonnet-4-5" and batch["monthly"] == "$20.00"
    [aws] = [c for c in r["cards"] if c["kind"] == "buy_through"]  # no OpenAI spend, so no Azure card
    assert aws["monthly"] == "$25.00" and "Bedrock" in aws["action"]
    assert not [c for c in none["cards"] if c["kind"] == "buy_through"]
    # hours older than two weeks are let go
    src.save(conn, "anthropic", date(2026, 12, 25), date(2026, 12, 26), {"costs": [], "usage": [], "hours": []}, NOW + timedelta(days=20))
    assert conn.execute("SELECT COUNT(*) FROM ai_provider_hours").fetchone()[0] == 0


def test_a_tool_read_without_charges_counts_as_read_and_quiet_days_count_as_nobody(tmp_path):
    conn = connect(tmp_path / "q.sqlite")
    _seed_tool(conn, "cursor", [{"user": "a@x.com", "last_active": "2026-12-24"}], days=[("a@x.com", "2026-12-21"), ("a@x.com", "2026-12-24")])
    with clouds.bill("USD"):
        assert {p["provider"]: p["state"] for p in view.status(conn)}["cursor"] == "ok"
        [h] = view.heatmap(conn, date(2026, 12, 25))
    week = h["weeks"][-1]["days"]
    assert [c and c["active"] for c in week] == [1, 0, 0, 1, None, None, None]  # Tuesday and Wednesday had nobody; Friday is today


def test_a_report_shorter_than_the_read_keeps_the_days_before_it(tmp_path):
    conn = connect(tmp_path / "k.sqlite")
    seats = [{"user": "a@x.com", "last_active": "2026-12-24"}]
    src.save(conn, "cursor", date(2026, 11, 20), date(2026, 12, 21), {"costs": [], "usage": [], "seats": seats,
             "activity": [{"day": "2026-11-20", "user": "a@x.com"}, {"day": "2026-11-21", "user": "a@x.com"}], "covers": {"activity": "2026-11-20"}}, NOW)
    # the next read spans from 20 November too, but its activity report starts on the 22nd
    src.save(conn, "cursor", date(2026, 11, 20), date(2026, 12, 21), {"costs": [], "usage": [], "seats": seats,
             "activity": [{"day": "2026-11-22", "user": "a@x.com"}], "covers": {"activity": "2026-11-22"}}, NOW)
    assert [r[0] for r in conn.execute("SELECT day FROM ai_tool_days ORDER BY day")] == ["2026-11-20", "2026-11-21", "2026-11-22"]


def test_hours_from_an_earlier_read_stay_until_two_weeks_old(tmp_path):
    conn = connect(tmp_path / "hh.sqlite")
    one = lambda day: [{"hour": f"{day}T{h:02d}", "model": "m", "project": "p", "batch": False, "tokens": 1} for h in range(24)]
    src.save(conn, "openai", date(2026, 11, 18), date(2026, 12, 19), {"costs": [], "usage": [], "hours": one("2026-12-18"), "covers": {"hours": "2026-12-18T00"}},
             datetime(2026, 12, 18, 20, tzinfo=timezone.utc))
    src.save(conn, "openai", date(2026, 11, 25), date(2026, 12, 26), {"costs": [], "usage": [], "hours": one("2026-12-25"), "covers": {"hours": "2026-12-23T00"}}, NOW)
    assert conn.execute("SELECT COUNT(DISTINCT hour) FROM ai_provider_hours").fetchone()[0] == 48


def test_sample_data_comes_from_its_own_database_and_never_from_the_operators(tmp_path, monkeypatch):
    monkeypatch.setattr("tempfile.tempdir", str(tmp_path))
    from costlens.server import serve
    httpd = serve(str(tmp_path / "real.sqlite"), "127.0.0.1", 0)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{httpd.server_address[1]}"
    try:
        with urllib.request.urlopen(base + "/api/ai-providers?days=30&sample=1") as r:
            doc = json.loads(r.read())
        assert doc["sample"] is True and doc["view"]["has_data"] and {p["state"] for p in doc["providers"]} == {"ok"}
        assert doc["change"]["change_nanos"] == sum(p["nanos"] for p in doc["change"]["parts"]) == doc["change"]["now_nanos"] - doc["change"]["before_nanos"]  # why it changed adds up
        assert [f["family"] for f in doc["insights"]["families"]][:2] == ["Claude", "GPT and o-series"] and doc["insights"]["heatmap"]
        with urllib.request.urlopen(base + "/api/ai-providers/focus?days=30&sample=1") as r:  # one AI bill under FOCUS 1.5 names
            focus = json.loads(r.read())
        assert focus["sample"] is True and focus["version"] == "1.5" and focus["families"] and [s["source"] for s in focus["sources"]] == ["direct"]
        assert [t["currency"] for t in focus["totals"]] == ["USD"] and "Claude" in {f["family"] for f in focus["families"]}
        with urllib.request.urlopen(base + "/api/ai-providers/focus.csv?days=30&sample=1") as r:
            head = r.read().decode().split("\r\n")[0]
            assert r.headers["Content-Type"].startswith("text/csv") and head.startswith("BillingCurrency,ChargeCategory,ChargePeriodStart") and head.endswith("EffectiveCost,SkuPriceDetails")
        with urllib.request.urlopen(base + "/api/ai-providers/optimize?sample=1") as r:
            kinds = {c["kind"] for c in json.loads(r.read())["cards"]}
        assert {"idle_seats", "two_tools", "light_users", "plan_down", "spend_cap", "caching", "cheaper_model", "batch", "buy_through"} <= kinds
        with urllib.request.urlopen(base + "/api/ai-providers/people?sample=1") as r:
            assert len(json.loads(r.read())["people"]) > 100
        with urllib.request.urlopen(base + "/api/ai-providers?days=30") as r:
            assert not json.loads(r.read())["view"]["has_data"]  # the operator's database is untouched
        real = connect(tmp_path / "real.sqlite")
        assert real.execute("SELECT COUNT(*) FROM ai_provider_costs").fetchone()[0] == 0
    finally:
        httpd.shutdown()
