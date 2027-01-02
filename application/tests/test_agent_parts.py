"""Every charge of an agent lands in one part of one agent, and nothing is lost or counted twice."""
import json

import pytest

from costlens.query import agent_parts as p
from costlens.query import aicost as a
from tests.ai_pages import open_ai_cloud
from tests.test_aicost import DAY, db  # noqa: F401
from tests.test_ui import app_url, browser, page, pytestmark as needs_browser  # noqa: F401

USD = 10**9


def row(part, who, usage, dollars, q=1, unit="", account="1", region="us-east-1"):
    return {"part": part, "who": who, "account": account, "region": region if part != "model" else "", "usage": usage, "unit": unit, "n": int(dollars * USD), "q": str(q)}


ROWS = [
    row("core", "runtime/shop_support-Ab12Cd34Ef", "Runtime:Consumption-based:Memory-v2", 70, 4000, "GB-Hours"),
    row("core", "runtime/shop_support-Ab12Cd34Ef", "Runtime:Consumption-based:vCPU-v2", 5, 40, "vCPU-Hours"),
    row("core", "runtime/shop_support-Ab12Cd34Ef", "DataTransfer-Regional-Bytes", 1, 3, "GB"),
    row("core", "gateway/shop-support-zz11yy22xx", "Gateway:Consumption-based:API-Invocations", 2, 400000, "Invocations"),
    row("core", "memory/shop_support-Mm11Nn22Oo", "Memory:Consumption-based:STM-Ingest", 3, 3, "GigaBytes"),
    row("core", "gateway/common-aa11bb22cc", "Gateway:Consumption-based:Search-API", 4, 10, "Invocations"),
    row("core", "browser/aws.browser.v1", "BrowserTool:Consumption-based:Memory", 1, 100, "GB-Hours"),
    row("core", "new-thing/x", "Teleport:Consumption-based:Jumps", 2, 5, "Jumps"),
    row("model", "shop-agent-support", "input", 6, 2000, "1K tokens"), row("model", "shop-agent-support", "output", 4, 100, "1K tokens"),
    row("model", "reports-WebRole-bRQzyllo0tpI", "input", 1, 1, "1K tokens"),
    row("logs", "/aws/bedrock-agentcore/runtimes/shop_support-Ab12Cd34Ef-DEFAULT", "DataProcessing-Bytes", 0.5, 1, "GB"),
    row("logs", "aws/spans", "Application-Signals-Bytes", 0.5, 1, "GB"),
]


def made(rows=ROWS):
    return p.report(rows, {"1": "Main"}, a.money, a.percent, a._level)


def test_every_charge_is_in_one_part_of_one_agent():
    r = made()
    assert r["total"] == "$100.00" and sum(float(x["cost"][1:]) for x in r["parts"]) == 100 == sum(float(x["cost"][1:]) for x in r["agents"])
    assert all(abs(sum(float(s["cost"][1:]) for s in x["subs"]) - float(x["cost"][1:])) < 0.001 for x in [*r["parts"], *(y for g in r["agents"] for y in g["parts"])])
    assert [(x["id"], x["cost"]) for x in r["parts"]] == [("runtime", "$76.00"), ("model", "$11.00"), ("gateway", "$6.00"), ("memory", "$3.00"), ("other", "$2.00"), ("browser", "$1.00"), ("observability", "$1.00")]
    assert r["lead"] == "AI agents and apps cost $100.00. 76% of it was Runtime, mostly memory." and r["logs"] == "$1.00"
    assert r["unused"] == ["Code interpreter", "Knowledge base", "Policy", "Identity", "Evaluations"]


def test_model_calls_tools_and_logs_are_tied_to_their_agent_by_name():
    agents = {x["name"]: x for x in made()["agents"]}
    support = agents["shop_support"]
    assert (support["cost"], support["where"]) == ("$91.50", "Main · us-east-1") and [x["id"] for x in support["parts"]] == ["runtime", "model", "memory", "gateway", "observability"]
    assert "runtime memory" in support["finding"] and support["parts"][0]["subs"][0] == {"name": "Memory", "cost": "$70.00", "share": "92%", "level": 921, "used": "4,000 GB-hours"}
    assert made()["texts"]["runtime"]["Memory"] == "Charged for as long as a session is open, also while it waits."
    assert support["parts"][1]["subs"][0]["used"] == "2,000,000 tokens"
    assert agents["reports-WebRole"]["kind"] == "app" and "Only its model cost is known" in agents["reports-WebRole"]["note"]
    assert agents["Not tied to one agent"]["cost"] == "$7.50"  # the common gateway, the shared browser, the unknown charge and the shared traces


def test_two_agents_with_one_name_are_never_guessed():
    twins = [row("core", "runtime/bot_a-Ab12Cd34Ef", "Runtime:Consumption-based:Memory", 1, region="us-east-1"), row("core", "runtime/bot_a-Zz99Yy88Xx", "Runtime:Consumption-based:Memory", 1, region="us-west-2"),
             row("core", "gateway/bot-a-aa11bb22cc", "Gateway:Consumption-based:API-Invocations", 1, region="us-west-2"), row("model", "bot-a-role", "input", 1)]
    found = {(x["kind"], x["where"]): x["cost"] for x in made(twins)["agents"]}
    assert found == {("agent", "Main · us-east-1"): "$1.00", ("agent", "Main · us-west-2"): "$2.00", ("app", "Main"): "$1.00"}  # the Region decides for the gateway; a role has none
    again = [twins[0], row("core", "runtime/bot_a-Zz99Yy88Xx", "Runtime:Consumption-based:Memory", 1), twins[3]]
    assert [x["cost"] for x in made(again)["agents"]] == ["$3.00"]  # deployed twice: still one agent
    generic = [row("core", "runtime/agent-Ab12Cd34Ef", "Runtime:Consumption-based:Memory", 1), row("model", "my-agent-role", "input", 1)]
    assert {x["kind"] for x in made(generic)["agents"]} == {"agent", "app"}


@pytest.mark.parametrize("usage,part,name", [
    ("Runtime:Consumption-based:Memory-v2-x86", "runtime", "Memory"), ("Runtime:Committed-baseline:vCPU-v2", "runtime", "Processor"), ("Runtime:Instance-based:c5.large:Management-Hours", "runtime", "Instance management fee"),
    ("Gateway:Consumption-based:Tool-Indexing", "gateway", "Tool indexing"), ("Gateway:Consumption-based:TargetVpc-DataProcessing-Bytes", "gateway", "Data to a private network"), ("WebSearchTool:Consumption-based:Queries", "gateway", "Web search"),
    ("Memory:Consumption-based:STM-Read", "memory", "Short-term: reading"), ("Memory:Consumption-based:STM-Storage", "memory", "Short-term: keeping"), ("Memory:Consumption-based:LTM-Storage:Built-in-memory", "memory", "Long-term: keeping"),
    ("Memory:Consumption-based:Long-Term-Memory-Storage:Custom-memory", "memory", "Long-term: keeping"), ("Memory:Consumption-based:Long-Term-Memory-Retrieval", "memory", "Long-term: looking up"),
    ("BrowserTool:Consumption-based:vCPU", "browser", "Processor"), ("CodeInterpreter:Consumption-based:Memory", "code", "Memory"), ("Knowledge-Base:Consumption-based:AgenticRetrieval", "knowledge", "Searches by an agent"),
    ("Policy:Consumption-based:Authorization-API-Invocations", "policy", "Checks"), ("Policy:Consumption-based:Generation-Input-Tokens", "policy", "Writing policies"),
    ("Evaluations:Consumption-based:BuiltIn-Input:Tier1", "evaluations", "Built-in checks: text read"), ("Evaluations:Consumption-based:CustomEvaluators:Tier1", "evaluations", "Own checks"), ("Later:Thing", "other", "Later:Thing")])
def test_the_names_aws_uses_are_sorted_into_parts(usage, part, name):
    assert p.place(row("core", "x/y", usage, 1))[:2] == (part, name)


def test_small_charges_outside_the_list_stay_in_the_total():
    r = made([*ROWS, {"part": "rest", "who": "", "account": "", "region": "", "usage": "", "unit": "", "n": 5 * USD, "q": "0"}])
    assert r["total"] == "$105.00" and r["rest"] == "$5.00"
    assert made([]) is None


def test_the_local_bill_gives_the_same_parts(db):
    r = a.report(a.local_facts(db, 30, DAY), 30)["parts"]
    assert r["total"] == "$24.00" == a.report(a.local_facts(db, 30, DAY), 30)["tiles"][0]["value"]  # no logs in this bill, so it equals the AI cost
    assert {x["id"]: x["cost"] for x in r["parts"]} == {"runtime": "$16.00", "model": "$7.00", "gateway": "$1.00"}


def fleet(count):
    """count agents, the first the dearest, each with a runtime, a gateway and a model role."""
    rows = []
    for n in range(count):
        mark, dollars = f"{n:04d}", count - n
        rows += [row("core", f"runtime/shop_bot{mark}-Ab12Cd34Ef", "Runtime:Consumption-based:Memory", dollars, 10, "GB-Hours"), row("core", f"gateway/shop-bot{mark}-aa11bb22cc", "Gateway:Consumption-based:API-Invocations", 1, 5, "Invocations"),
                 row("model", f"shop-agent-bot{mark}", "output", 1, 5, "1K tokens")]
    return rows


def test_hundreds_of_agents_have_a_top_five_and_one_sum_for_the_others():
    r = made([*fleet(700), row("logs", "aws/spans", "Application-Signals-Bytes", 5000)])
    assert len(r["agents"]) == 701 and r["agents"][-1]["kind"] == "shared" and [x["name"] for x in r["agents"][:2]] == ["shop_bot0000", "shop_bot0001"]  # shared cost is dearer, and still no agent
    assert (r["top"], r["others"]["count"], r["more"]) == (5, 695, 0)
    whole = lambda text: int(text.replace("$", "").replace(",", "").split(".")[0])
    assert sum(whole(x["cost"]) for x in r["agents"][:5]) + whole(r["others"]["cost"]) + 5000 == whole(r["total"]) == 700 * 701 // 2 + 1400 + 5000
    assert all([x["id"] for x in g["parts"]][0] in ("runtime", "model", "gateway") and len(g["parts"]) == 3 for g in r["agents"][:-1])
    assert len(json.dumps(r)) < 700_000 and made()["others"] is None


def test_thousands_of_charges_fit_in_one_result():
    rows = fleet(1500)
    text = lambda r: "\t".join(str(r[k]) for k in ("part", "who", "account", "region", "usage", "unit", "n", "q"))
    packed = [{"part": "lines", "lines": "\n".join(text(r) for r in rows[i:i + p.PACK])} for i in range(0, len(rows), p.PACK)] + [{"part": "rest", "lines": "7"}]
    assert p.unpack(packed)[:-1] == rows and p.unpack(packed)[-1]["n"] == 7 and p.LISTED / p.PACK + 1 <= 500


def open_page(page, db, parts):
    whole = a.report(a.local_facts(db, 30, DAY), 30)
    page.route("**/api/ai-costs?*", lambda route: route.fulfill(status=200, content_type="application/json", body=json.dumps({**whole, "parts": parts})))
    root = open_ai_cloud(page)
    root.locator('[data-topic="parts"]').click()
    box = root.locator('[data-section="parts"]')
    box.wait_for()
    return box


@needs_browser
def test_parts_and_agents_open_on_the_page(page, db):
    box = open_page(page, db, made())
    assert "76% of it was Runtime" in box.inner_text() and "AWS does not charge for it" not in box.inner_text()
    box.get_by_text("How this is worked out").click()
    assert "AWS does not charge for it" in box.inner_text()
    assert box.locator(".ai-search").count() == 0 and box.locator("button.ai-line").count() == 3  # two agents and what is shared: no search needed
    assert not box.get_by_text("4,000 GB-hours").first.is_visible() and not box.locator(".ai-picked").is_visible()
    box.locator(".ai-part summary").first.click()
    assert box.locator(".ai-part").first.get_by_text("4,000 GB-hours").is_visible()
    line = box.locator("button.ai-line").first
    line.click()
    assert "runtime memory" in box.locator(".ai-picked .ai-finding").inner_text() and "null" not in box.inner_text()
    line.click()
    assert not box.locator(".ai-picked").is_visible() and not page.errors


@needs_browser
def test_any_of_hundreds_of_agents_can_be_found(page, db):
    box = open_page(page, db, made(fleet(300)))
    assert "Top 5 of 300 agents" in box.inner_text() and box.locator("button.ai-line").count() == 5 and "295 other agents" in box.locator(".ai-rest").inner_text()
    find = box.locator(".ai-search")
    find.fill("bot0123")
    assert box.locator(".ai-found [role=option]").count() == 1
    find.press("Enter")
    assert "shop_bot0123" in box.locator(".ai-picked h4").inner_text() and box.locator(".ai-picked .ai-inner").count() == 3 and not box.locator(".ai-found").is_visible()
    find.fill("bot02")
    find.press("ArrowDown")
    find.press("ArrowDown")
    find.press("Enter")
    assert box.locator(".ai-picked h4").inner_text() == "shop_bot0201"
    find.fill("nothing like this")
    assert "No agent has this name" in box.locator(".ai-found").inner_text()
    find.press("Escape")
    page.locator("#aiWorkspacePage .ai-cloud-body").get_by_role("button", name="90 days").click()
    page.locator(".ai-period.active").get_by_text("90 days").wait_for()
    assert page.locator(".ai-picked h4").inner_text() == "shop_bot0201"  # still open after another period
    for width in (390, 820, 1300):
        page.set_viewport_size({"width": width, "height": 900})
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth + 1")
    page.locator(".ai-picked").get_by_role("button", name="Close details").click()
    assert not page.locator(".ai-picked").is_visible() and not page.errors
