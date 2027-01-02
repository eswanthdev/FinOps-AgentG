"""AI costs: the parts add up to the bill, idle days are days without a model call, and caching is compared with the bill's own price."""
import json
import os
import re
from datetime import date
from types import SimpleNamespace

import pytest

from tests.ai_pages import open_ai_cloud
from costlens.agent.aicost import read
from costlens.query import aicost as a
from costlens.query import kpis
from costlens.query import virtual_tags as vt
from costlens.query.athena import AthenaBackend
from tests.test_ui import app_url, browser, page, pytestmark as needs_browser

USD, DAY = 10**9, date(2026, 12, 16)
ARN = "arn:aws:bedrock-agentcore:us-east-1:111111111111:runtime/support_bot-Ab12Cd34Ef"
# day, service, usage type, resource, dollars, amount, tags
LINES = [
    ("2026-12-10", "AmazonBedrockAgentCore", "USE1-Runtime:Consumption-based:Memory", ARN, 6, 10, {}),
    ("2026-12-10", "AmazonBedrockAgentCore", "USE1-Runtime:Consumption-based:vCPU", ARN, 1, 1, {}),
    ("2026-12-11", "AmazonBedrockAgentCore", "USE1-Runtime:Consumption-based:Memory", ARN, 5, 10, {"team": "Care"}),
    ("2026-12-11", "AmazonBedrock", "USE1-demo-1.0-mantle-input-tokens-standard", "", 1, 10, {}),
    ("2026-12-11", "AmazonBedrock", "USE1-demo-1.0-mantle-cache-write-tokens-30m-standard", "", 2, 16, {}),
    ("2026-12-11", "AmazonBedrock", "USE1-demo-1.0-mantle-cache-read-tokens-standard", "", 1, 100, {}),
    ("2026-12-11", "AmazonBedrock", "USE1-demo-1.0-mantle-output-tokens-standard", "", 3, 5, {}),
    ("2026-12-12", "AmazonBedrockAgentCore", "USE1-Runtime:Consumption-based:Memory", ARN, 4, 10, {}),
    ("2026-12-12", "AmazonBedrockAgentCore", "USE1-Gateway:Consumption-based:API-Invocations", "arn:aws:bedrock-agentcore:us-east-1:111111111111:gateway/tools-x", 1, 10, {}),
    ("2026-12-11", "AmazonEC2", "BoxUsage:t3.nano", "i-1", 7, 24, {"app": "support-bot"}),
    ("2026-12-11", "AmazonEC2", "BoxUsage:t3.nano", "i-2", 9, 24, {"app": "reports"}),
    ("2026-12-11", "AmazonQuickSight", "Users", "", 18, 1, {}),
]


@pytest.fixture
def db(fresh_conn):
    fresh_conn.execute("INSERT INTO deliveries (id, source_uri, export_name, billing_period, execution_id, export_timestamp, fingerprint, status, data_through, ingested_at) "
                       "VALUES (1, 'test', 'test', '2026-12', 'e1', '2026-12-13T00:00:00Z', 'f', 'active', '2026-12-12', '2026-12-13T00:00:00Z')")
    for n, (day, service, usage, resource, dollars, amount, tags) in enumerate(LINES):
        fresh_conn.execute("""INSERT INTO line_items (delivery_id, billing_period, line_item_id, payer_account_id, account_id, line_item_type, usage_date, service, usage_type, operation,
            resource_id, region, usage_amount, unblended_nanos, on_demand_nanos, amortized_nanos, resource_tags) VALUES (1,'2026-12',?,'1','111111111111','Usage',?,?,?,'',?,'us-east-1',?,?,0,?,?)""",
                           (str(n), day, service, usage, resource, str(amount), dollars * USD, dollars * USD, json.dumps(tags)))
    return fresh_conn


def test_the_parts_add_up_and_idle_days_have_no_model_call(db):
    facts = a.local_facts(db, 30, DAY)
    r = a.report(facts, 30)
    tiles = {t["id"]: t["value"] for t in r["tiles"]}
    assert tiles == {"total": "$24.00", "tokens": "$7.00", "idle": "$7.00", "unowned": "$19.00"}  # 10 December; the newest day is not judged; Care owns $5
    assert {x["id"]: x["cost"] for x in r["bill"]["rows"]} == {"tokens": "$7.00", "memory": "$15.00", "cpu": "$1.00", "tools": "$1.00"}
    assert sum(d["n"] for d in facts["days"]) == 24 * USD and not any("QuickSight" in w["name"] for w in facts["who"])
    agent = r["idle"]["agents"][0]
    assert (agent["name"], agent["cost"], agent["idle"], agent["days"], agent["idle_days"]) == ("support_bot", "$16.00", "$7.00", 3, 1)
    assert r["idle"]["days"] == 1 and r["idle"]["share"] == "44%" and "$7.00 was paid on 1 day when no model was called" in r["lead"]
    assert len(r["idle"]["chart"]) == 3 and r["idle"]["chart"][0]["idle"] == {"cost": "$7.00", "level": 583}


def test_resources_around_an_ai_app_are_kept_apart(db):
    r = a.report(a.local_facts(db, 30, DAY), 30)
    assert [(x["app"], x["cost"], x["callers"]) for x in r["bill"]["around"]] == [("support-bot", "$7.00", ["support_bot"])]  # the reports app calls no AI
    assert r["tiles"][0]["value"] == "$24.00" and (r["bill"]["app_tag"], r["owners"]["tag"]) == ("app tag", "team tag")


def test_caching_is_compared_with_the_price_in_the_bill(db):
    row = a.report(a.local_facts(db, 30, DAY), 30)["cache"]["rows"][0]
    assert (row["model"], row["state"], row["paid"], row["plain"], row["saved"], row["share"], row["reused"]) == ("demo-1.0", "saving", "$4.00", "$12.60", "$8.60", "68%", "79%")
    use = lambda kind, n, q: {"usage": f"USE1-demo-{kind}-tokens", "unit": "", "model": "", "n": n, "q": str(q), "series": [["2026-12-11", n, str(q)]]}
    lost = a.cache([use("input", 100, 100), use("cache-write", 125, 100)])[0]
    assert lost["state"] == "losing" and lost["saved_nanos"] == -25 and lost["reused"] == "0%"
    assert a.cache([use("cache-write", 125, 100)])[0]["state"] == "unknown"  # no normal price in the bill: nothing is guessed
    assert a.cache([use("input", 100, 100)]) == []


@pytest.mark.parametrize("usage,model,kind,tier", [
    ("USE1-amazon.ergo-1.0-mantle-cache-write-tokens-30m-global-standard", "amazon.ergo-1.0", "cachewrite", "global-standard"),
    ("EUC1-NovaLite-input-tokens", "NovaLite", "input", ""), ("USE1-Claude4Sonnet-cache-read-input-token-count", "Claude4Sonnet", "cacheread", ""),
    ("MP:USE1_CacheReadInputTokenCount-Units", "", "cacheread", ""), ("MP:USE1_InputTokenCount-Units", "", "input", ""), ("APS3-Nova2.0Lite-output-tokens-cross-region-global", "Nova2.0Lite", "output", "cross-region-global")])
def test_usage_types_are_read(usage, model, kind, tier):
    t = a.token_line(usage)
    assert (t["model"], t["kind"], t["group"][3]) == (model, kind, tier)


def test_small_amounts_and_empty_bills(fresh_conn):
    assert (a.money(3), a.money(-3), a.money(0), a.money(5_000_000)) == ("<$0.01", "-<$0.01", "$0.00", "<$0.01")
    assert a.report(a.local_facts(fresh_conn, 30, DAY), 30)["status"] == "no_data"
    for wrong in (31, 0, True, "30"):
        with pytest.raises(ValueError):
            a.check_days(wrong)


def test_a_virtual_tag_can_name_the_owner_by_caller(db):
    made = vt.validate({"default": "Nobody", "rules": [{"value": "Care", "when": [{"field": "resource", "op": "contains", "values": ["support_bot"]}]}, {"value": "Data", "when": [{"field": "caller", "op": "is", "values": ["x"]}]}]})
    token = vt.CURRENT.set({"team": made})
    try:
        r = a.report(a.local_facts(db, 30, DAY), 30)
    finally:
        vt.CURRENT.reset(token)
    assert r["owners"]["teams"] == [{"name": "Care", "cost": "$16.00", "share": "67%"}] and r["owners"]["unowned"] == "$8.00" and r["owners"]["tag"] == "business group Team"


def test_the_athena_query_is_scoped():
    backend = object.__new__(AthenaBackend)
    backend.scope = SimpleNamespace(accounts=("123456789012",), tag_keys=("user_team", "user_app"), tables={"cur": "db.cur"}, max_rows=500)
    backend._tables = {"cur": ({"resource_tags": "map<string,string>", "line_item_iam_principal": "string", "savings_plan_savings_plan_effective_cost": "double"}, ["billing_period"])}
    backend.virtual, sent = {}, []
    backend._table = lambda source: '"db"."cur"'
    rows = [{"part": "check", "n": "0"}, {"part": "day", "k1": "2026-12-10", "series": "memory|1|5,tokens|0|2"}, {"part": "agent", "k1": "bot-Ab12Cd34Ef", "k2": "1", "k3": "2026-12-10", "n": "5", "m": "5", "c": "1", "i": "1"},
            {"part": "who", "k1": "role", "k2": "1", "k3": "tokens", "k4": "", "n": "2", "series": "2026-12-10|2"}, {"part": "usage", "k1": "USE1-demo-input-tokens", "k2": "1K tokens", "k3": "", "n": "2", "m": "1.0", "series": "2026-12-10|2|1.0"}]
    pieces = [{"part": "lines", "lines": "core\truntime/bot-Ab12Cd34Ef\t1\tus-east-1\tRuntime:Consumption-based:Memory\t\t5\t2.0\nmodel\tbot-role\t1\t\tinput\t1K tokens\t2\t1.0"}, {"part": "rest", "lines": "0"}]
    backend._execute = lambda source, sql, params: (sent.append((sql, params)), (rows if sql.startswith("WITH a") else pieces if sql.startswith("WITH p") else [{"app": "bot", "service": "AmazonEC2", "n": "9"}], {}))[1]
    facts = a.athena_facts(backend, 90, DAY)
    assert all("'123456789012'" in p and "'2026-09-17'" in p and len(re.findall(r"(?<=[ (,])\?(?=[ ),])", s)) == len(p) for s, p in sent) and len(sent) == 3
    assert sum(d["n"] for d in facts["days"]) == 7 and facts["agents"][0]["idle"] == 5 and facts["apps"][0]["n"] == 9 and facts["app_key"] == "tag:user_app"
    assert a.report(facts, 90)["tiles"][2]["value"] == "<$0.01" and [(r["part"], r["n"]) for r in facts["parts"]] == [("core", 5), ("model", 2), ("rest", 0)]
    rows[0]["n"] = "1"
    sent.clear()
    with pytest.raises(ValueError, match="US dollars"):
        a.athena_facts(backend, 30, DAY)


@pytest.mark.parametrize("question,section,days", [
    ("What does AI really cost us?", "bill", 30), ("Show me the AI costs", "bill", 30), ("ai cost", "bill", 30), ("What is our full AI bill for the last 90 days?", "bill", 90),
    ("Which agents are running with nobody using them?", "idle", 30), ("What did we pay for idle agents in the last 3 months?", "idle", 90), ("Is prompt caching saving money?", "cache", 30),
    ("Is the Bedrock cache paying off?", "cache", 30), ("Who owns the AI cost?", "owners", 30), ("How much AI spend has no owner?", "owners", 30),
    ("How much does each agent cost?", "parts", 30), ("Agent runtime cost", "parts", 30), ("What does the harness cost for our agents?", "parts", 30), ("Cost of every part of the agent in the last 60 days", "parts", 60),
    ("What does one answer cost?", "answers", 30), ("cost per answer in the last 60 days", "answers", 60), ("How much do we pay for each question?", "answers", 30)])
def test_questions_only_this_page_can_answer(question, section, days):
    assert read(question) == {"section": section, "days": days}


@pytest.mark.parametrize("question", ["AI cost by model last month", "Why did AI cost change?", "What if Bedrock usage doubles?", "Who created the support agent?", "Which EC2 servers are idle?", "Show cost by service", "AI cost yesterday",
                                      "What are the total costs?", "Bedrock cost per day", "What is our real cost?", "ElastiCache cost", "I have a question about S3 cost", "Why did the cost per answer rise?", "unused public IP addresses",
                                      "NAT gateway cost", "API gateway cost", "Which agents were created?", "Why did agent cost rise?", "Cost per agent yesterday"])
def test_other_questions_are_left_alone(question):
    assert read(question) is None


def test_generated_endings_are_left_out_of_names():
    assert a.caller_name("costlens-WebRole-bRQzyllo0tpI") == "costlens-WebRole" and a.agent_name("support_bot-Ab12Cd34Ef") == "support_bot"
    assert a.caller_name("costlens-agent-visualize") == "costlens-agent-visualize" and a.caller_name("team-productionx") == "team-productionx"


def test_quicksight_is_not_ai():
    assert all(re.search(kpis.AI, s) for s in ("AmazonBedrock", "AmazonBedrockAgentCore", "AmazonSageMaker", "AmazonQ", "AmazonQDeveloper", "Kiro")) and not re.search(kpis.AI, "AmazonQuickSight")


@needs_browser
def test_the_page_the_ask_tab_and_the_periods(page, db):
    asked = []

    def answer(route):
        asked.append(route.request.url.split("days=")[1])
        route.fulfill(status=200, content_type="application/json", body=json.dumps(a.report(a.local_facts(db, 30, DAY), 30)))
    page.route("**/api/ai-costs?*", answer)
    assert [t.strip() for t in page.locator("#visualizeTabs .section-tab:visible").all_inner_texts()] == ["Ask", "Cost explorer", "KPI dashboard", "Business groups", "Show/chargeback"]  # AI costs are in the AI providers workspace
    root = open_ai_cloud(page)
    root.locator('[data-tile="idle"]').get_by_text("$7.00").wait_for()
    assert page.locator("#topbarKicker").inner_text() == "AI providers" and page.locator("#topbarTitle").inner_text() == "AI through AWS"
    assert [t.split("\n")[0] for t in page.locator("#k8sNav [data-ai]").all_inner_texts()][:5] == ["Overview", "People", "Workloads", "Budgets", "AWS"]
    assert root.locator(".ai-section").count() == 7 and root.locator(".ai-col").count() == 3 and root.locator(".followup").count() == 0  # questions are asked in the cloud's own Ask
    assert root.locator(".ai-section:visible").count() == 1 and root.locator('[data-section="bill"]').is_visible()  # one topic at a time
    root.locator('[data-topic="cache"]').click()
    assert root.locator(".ai-section:visible").count() == 1
    assert "Saving money" in root.locator('[data-section="cache"]').inner_text()
    root.get_by_role("button", name="90 days").click()
    root.locator(".ai-period.active").get_by_text("90 days").wait_for()
    assert asked == ["30", "90"] and root.locator('[data-section="cache"]').is_visible()  # the topic stays when the period changes
    page.set_viewport_size({"width": 390, "height": 844})
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth + 1")
    page.set_viewport_size({"width": 1300, "height": 900})
    page.evaluate("window.CostLensWorkspaces.enter('aws')")  # back in the AWS workspace: Ask still answers about the AI on its bill
    page.locator("#question").wait_for()
    page.locator("#question").fill("Which agents are idle?")
    page.keyboard.press("Enter")
    page.locator('.msg [data-section="idle"]').wait_for()
    assert page.locator(".msg .ai-section").count() == 1 and not page.errors
    page.locator(".msg").get_by_role("button", name="Open AI costs").click()  # the page itself is in the AI providers workspace
    page.locator('#k8sNav [data-ai="aws"].active').wait_for()
    page.locator('#aiWorkspacePage .ai-cloud-body [data-tile="idle"]').get_by_text("$7.00").wait_for()
    assert page.locator("#view-aiws").is_visible() and not page.errors


@needs_browser
def test_why_it_changed_is_a_topic_where_the_bill_reaches_back(page, db):
    from costlens.query import ai_change
    line = lambda model, kind, usd, tokens=None: {"model": model, "kind": kind, "nanos": usd * 10**9, "tokens": tokens}  # noqa: E731
    change = ai_change.explain([line("sonnet", "input", 30, 10_000_000), line("", "other", 5)], [line("sonnet", "input", 60, 20_000_000), line("", "other", 9)])
    with_change = [True]
    page.route("**/api/ai-costs?*", lambda route: route.fulfill(status=200, content_type="application/json", body=json.dumps(
        {**a.report(a.local_facts(db, 30, DAY), 30), **({"change": change} if with_change[0] else {})})))
    root = open_ai_cloud(page)
    root.locator('[data-topic="change"]').click()
    box = root.locator('[data-section="change"]')
    assert "$69.00 in the last 30 days, against $35.00 in the 30 days before: +$34.00 (97%). Most of it is volume." in box.inner_text()
    assert [(r.get_attribute("data-part"), r.locator(".aic-amount").inner_text()) for r in box.locator(".aic-row").all()] == [("volume", "+$30.00"), ("price", "No change"), ("other", "+$4.00")]
    assert root.locator('[data-section="bill"]').is_hidden()  # one topic at a time
    for width in (390, 1440):
        page.set_viewport_size({"width": width, "height": 900})
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth + 1")
    with_change[0] = False  # a bill that does not reach back 60 days has no such topic
    root.get_by_role("button", name="60 days").click()
    root.locator('[data-topic="bill"][aria-pressed="true"]').wait_for()
    assert root.locator('[data-topic="change"]').count() == 0 and not page.errors


def _token_facts():
    """A made-up AWS bill of model tokens: two models in two Regions, a cache, two callers in two accounts, over three days."""
    usd, days = 10**9, ["2026-12-10", "2026-12-11", "2026-12-12"]
    lines = [("USE1-anthropic.claude-sonnet-4-input-tokens", 3, "1000"), ("USE1-anthropic.claude-sonnet-4-output-tokens", 6, "400"), ("USE1-anthropic.claude-sonnet-4-cache-read-tokens", 1, "2000"),
             ("EUC1-amazon.nova-lite-input-tokens", 2, "9000")]
    usage = [{"usage": u, "unit": "1K tokens", "model": "", "n": 3 * c * usd, "q": "0", "series": [[d, c * usd, q] for d in days]} for u, c, q in lines]
    who = [{"name": "role/support-bot", "account": "111111111111", "kind": "tokens", "owner": "", "n": 30 * usd, "series": [[d, 10 * usd] for d in days]},
           {"name": "role/search", "account": "222222222222", "kind": "tokens", "owner": "", "n": 6 * usd, "series": [[d, 2 * usd] for d in days]}]
    return {"cloud": "aws", "days": [{"day": d, "kind": "tokens", "idle": False, "n": 12 * usd} for d in days] + [{"day": days[0], "kind": "memory", "idle": False, "n": 4 * usd}],
            "agents": [], "who": who, "usage": usage, "apps": [], "owner_key": None, "app_key": None, "parts": []}


def test_the_bill_breaks_down_by_what_the_aws_dashboard_groups_by():
    found = {b["id"]: b for b in a.breakdown(_token_facts(), {"111111111111": "Production"})}
    assert list(found) == ["model", "provider", "token", "region", "account", "caller"]
    rows = lambda key: [(r["name"], r["cost"], r["share"]) for r in found[key]["rows"]]  # noqa: E731
    assert rows("model") == [("anthropic.claude-sonnet-4", "$30.00", "83%"), ("amazon.nova-lite", "$6.00", "17%")]
    assert rows("provider") == [("Anthropic", "$30.00", "83%"), ("Amazon", "$6.00", "17%")] and rows("region") == [("us-east-1", "$30.00", "83%"), ("eu-central-1", "$6.00", "17%")]
    assert {r["name"]: r["cost"] for r in found["token"]["rows"]} == {"Output": "$18.00", "Input": "$15.00", "Read from cache": "$3.00"}
    sonnet = found["model"]["rows"][0]
    assert (sonnet["input"], sonnet["output"], sonnet["cached"]) == ("3000000", "1200000", "6000000")  # the bill counts by the thousand
    assert found["model"]["tokens_by_day"] == ["12400000"] * 3 and (found["model"]["total"], found["model"]["of"], found["model"]["share"]) == ("$36.00", "$40.00", "90%")
    # an account is charged all AI cost, a caller the model calls; what the listed lines do not reach is said, never spread
    assert rows("account") == [("Production", "$30.00", "75%"), ("222222222222", "$6.00", "15%"), ("Not in the listed lines", "$4.00", "10%")]
    assert rows("caller") == [("role/support-bot", "$30.00", "83%"), ("role/search", "$6.00", "17%")] and "input" not in found["caller"]["rows"][0]
    chart = found["model"]["chart"]
    assert chart["buckets"] == ["2026-12-10", "2026-12-11", "2026-12-12"] and chart["bucket_totals_cents"] == [1200] * 3 and [s["name"] for s in chart["series"]] == ["anthropic.claude-sonnet-4", "amazon.nova-lite"]
    assert a.provider_of("meta.llama4") == "Meta" and a.provider_of("some-new-model") == "Other providers" and a.region_of("MP:USE1_") == "Marketplace" and a.region_of("XYZ9-") == "XYZ9"


def test_azure_and_google_bills_break_down_by_what_their_bills_name():
    usd, days = 10**9, ["2026-12-10", "2026-12-11"]
    def facts(cloud, lines, who, account):
        usage = [{"usage": u, "unit": "1K" if cloud == "azure" else "count", "model": "", "series": [[d, n * usd, q] for d in days]} for u, n, q in lines]
        return {"cloud": cloud, "days": [{"day": d, "kind": "tokens", "idle": False, "n": sum(n for _, n, _ in lines) * usd} for d in days],
                "who": [{"name": who, "account": account, "kind": "tokens", "owner": "", "n": 0, "series": [[d, sum(n for _, n, _ in lines) * usd] for d in days]}], "usage": usage}
    az = {b["id"]: b for b in a.breakdown(facts("azure", [("gpt 4o 1120 Inp glbl Tokens", 5, 1000), ("gpt 4o 1120 Outp dzone Tokens", 3, 100)], "chat-prod", "sub-1"), {"sub-1": "Prod"})}
    assert [(b["id"], b["name"]) for b in az.values()] == [("model", "Model"), ("provider", "Model provider"), ("token", "Kind of token"), ("region", "Deployment type"),
                                                          ("account", "Subscription"), ("caller", "AI resource")]
    assert [r["name"] for r in az["region"]["rows"]] == ["Global", "Data zone"] and az["provider"]["rows"][0]["name"] == "OpenAI"
    assert az["caller"]["rows"][0]["name"] == "chat-prod" and az["account"]["rows"][0]["name"] == "Prod" and az["model"]["rows"][0]["input"] == "2000000"
    g = {b["id"]: b for b in a.breakdown(facts("gcp", [("Gemini 2.5 Pro Text Input - Predictions", 4, 10), ("Gemini 2.5 Pro Global Text Output - Predictions", 2, 5)],
                                              "Vertex AI in proj-a", "proj-a"))}
    assert (g["region"]["name"], g["account"]["name"], g["caller"]["name"]) == ("Endpoint", "Project", "Resource")
    assert {r["name"] for r in g["region"]["rows"]} == {"Regional", "Global"} and g["provider"]["rows"][0]["name"] == "Google"


@needs_browser
def test_break_it_down_is_a_topic_with_a_dimension_at_a_time(page, db):
    page.route("**/api/ai-costs?*", lambda route: route.fulfill(status=200, content_type="application/json", body=json.dumps(a.report(_token_facts(), 30, {"111111111111": "Production"}))))
    root = open_ai_cloud(page)
    root.locator('[data-topic="split"]').click()
    box = root.locator('[data-section="split"]')
    assert box.locator("[data-by]").all_inner_texts() == ["Model", "Model provider", "Kind of token", "Region", "Account", "IAM principal"]
    assert "Model tokens cost $36.00, 90% of the $40.00 AI cost." in box.inner_text() and box.locator(".aip-chart svg").count() == 1 and box.locator(".ai-tokbars i").count() == 3
    assert box.locator("tbody tr").first.inner_text().split() == ["anthropic.claude-sonnet-4", "3M", "1.2M", "6M", "$30.00", "83%"] and "null" not in box.inner_text()
    box.locator('[data-by="account"]').click()
    assert "All AI cost, $40.00." in box.inner_text() and box.locator("thead th").all_inner_texts() == ["Account", "Cost", "Share"] and box.locator(".ai-tokbars").count() == 0
    assert box.locator("tbody tr").first.inner_text().split() == ["Production", "$30.00", "75%"]
    for width in (390, 1440):
        page.set_viewport_size({"width": width, "height": 900})
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth + 1")
    assert not page.errors


@needs_browser
def test_todays_spend_fills_in_above_the_bill_and_stays_away_when_it_cannot_be_read(page, db):
    from datetime import datetime, timezone
    from costlens.query import ai_live
    from tests.test_ai_live import Ce
    live = [ai_live.read(Ce(), datetime(2026, 12, 26, 9, 40, tzinfo=timezone.utc))]
    page.route("**/api/ai-costs/now", lambda route: route.fulfill(status=200, content_type="application/json", body=json.dumps(live[0])))
    page.route("**/api/ai-costs?*", lambda route: route.fulfill(status=200, content_type="application/json", body=json.dumps(a.report(_token_facts(), 30))))
    root = open_ai_cloud(page)
    strip = root.locator(".ai-now")
    strip.locator("strong").get_by_text("$22.50").wait_for()
    assert "+$7.50 (50%) on the same hours yesterday" in strip.inner_text() and strip.locator(".ai-now-hours i").count() == 24 and "can differ from the bill" in strip.inner_text()
    if os.environ.get("SHOTS"):
        page.set_viewport_size({"width": 1440, "height": 900}); page.screenshot(path=f"{os.environ['SHOTS']}/now_1440.png")
        page.emulate_media(color_scheme="dark"); page.set_viewport_size({"width": 390, "height": 844}); page.wait_for_timeout(300); page.screenshot(path=f"{os.environ['SHOTS']}/now_390_dark.png")
    for width in (390, 1440):
        page.set_viewport_size({"width": width, "height": 900})
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth + 1")
    live[0] = {"status": "unavailable", "reason": "CostLens may not read Cost Explorer in this account."}
    root.get_by_role("button", name="60 days").click()
    root.locator('.ai-period.active', has_text="60 days").wait_for()
    page.wait_for_timeout(300)
    assert root.locator(".ai-now").is_hidden() and not page.errors
