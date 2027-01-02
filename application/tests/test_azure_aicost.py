"""AI costs for Azure: every AI service of the export, models, reserved capacity, caching and the apps around. All data is made up."""
import dataclasses
import json
import os
import threading
from datetime import date, timedelta

import pytest

from costlens import clouds
from costlens.query import aicost, azure_aicost
from tests.ai_pages import open_ai_cloud
from tests.test_azure import SUB
from tests.test_cloud_switch_ui import app_url, browser, chrome, open_workspace, page, playwright, serve_azure  # noqa: F401 - fixtures
from tests.test_azure_screens import TODAY, lake_of
from tests.test_azure_whatif import COLUMNS

RG = f"/subscriptions/{SUB}/resourceGroups/shop/providers"
AI, TUNED, PTU = f"{RG}/Microsoft.CognitiveServices/accounts/shop-ai", f"{RG}/Microsoft.CognitiveServices/accounts/tuned-ai", f"{RG}/Microsoft.CognitiveServices/accounts/steady-ai"
ML, SQL = f"{RG}/Microsoft.MachineLearningServices/workspaces/lab/computes/gpu1", f"{RG}/Microsoft.Sql/servers/shopdb"
CLAUDE = f"{RG}/Microsoft.SaaS/resources/claude"
# (service, sub-category, meter, resource, rupees a day, first day, last day, tags, quantity a day)
PLAN = [
    ("Foundry Models", "Azure OpenAI", "gpt 4o 1120 Inp regnl Tokens", AI, "10", "2026-12-01", "2026-12-20", '{"app": "shop"}', "10"),
    ("Foundry Models", "Azure OpenAI", "gpt 4o 1120 cached Inp regnl Tokens", AI, "5", "2026-12-01", "2026-12-20", '{"app": "shop"}', "10"),
    ("Foundry Models", "Azure OpenAI", "gpt 4o 1120 Outp regnl Tokens", AI, "20", "2026-12-01", "2026-12-20", '{"app": "shop"}', "5"),
    ("SaaS", "", "claude-sonnet Input Tokens", CLAUDE, "4", "2026-12-01", "2026-12-20", "{}", "1"),  # a model of another company, through Marketplace
    ("Foundry Models", "Azure OpenAI", "gpt 4o mini ft Hosting Unit", TUNED, "30", "2026-12-01", "2026-12-20", "{}", "24"),
    ("Foundry Models", "Azure OpenAI", "gpt 4o mini ft Inp regnl Tokens", TUNED, "1", "2026-12-01", "2026-12-10", "{}", "1"),  # not called from 11 December
    ("Foundry Models", "Azure OpenAI", "gpt 4o Provisioned Managed Regional Unit", PTU, "100", "2026-12-01", "2026-12-20", "{}", "24"),
    ("Cognitive Services", "Computer Vision", "S1 Transactions", f"{RG}/Microsoft.CognitiveServices/accounts/eyes", "7", "2026-12-01", "2026-12-20", "{}", "3"),
    ("Cognitive Services", "Speech", "Standard Speech To Text Audio Hours", f"{RG}/Microsoft.CognitiveServices/accounts/ears", "6", "2026-12-01", "2026-12-20", "{}", "2"),
    ("Azure Applied AI Services", "Form Recognizer", "S0 Read Pages", f"{RG}/Microsoft.CognitiveServices/accounts/forms", "3", "2026-12-01", "2026-12-20", "{}", "2"),
    ("Virtual Machines", "NCasT4 v3 Series", "NC4as T4 v3", ML, "40", "2026-12-01", "2026-12-20", "{}", "24"),  # compute of a Machine Learning workspace
    ("SQL Database", "", "vCore", SQL, "50", "2026-12-01", "2026-12-20", '{"app": "shop"}', "24"),  # not AI: the database of the shop app
]


def rows():
    for service, detail, meter, resource, rupees, first, last, tags, quantity in PLAN:
        d = date.fromisoformat(first)
        while d <= date.fromisoformat(last):
            yield {**dict.fromkeys(COLUMNS, ""), "day": d.isoformat(), "billing_period": d.isoformat()[:7], "subscription_id": SUB, "subscription_name": "Sponsorship", "resource_group": "shop",
                   "location": "centralindia", "service": service, "service_detail": detail, "meter": meter, "resource_id": resource, "resource_name": resource.rsplit("/", 1)[-1],
                   "charge_type": "Usage", "publisher_type": "Azure", "cost": rupees, "currency": "INR", "quantity": quantity, "unit": "1M", "tags": tags}
            d += timedelta(days=1)


@pytest.fixture
def report(monkeypatch):
    import tests.test_azure_screens as screens
    monkeypatch.setattr(screens, "rows", lambda plan: plan)
    token = clouds.CLOUD.set("azure")
    try:
        backend = lake_of(list(rows()))
        backend.scope = dataclasses.replace(backend.scope, tag_keys=("team", "app"))
        one, run = threading.Lock(), backend._execute  # the two queries run side by side; one DuckDB connection takes one at a time

        def execute(*args):
            with one:
                return run(*args)
        backend._execute = execute
        facts = azure_aicost.athena_facts(backend, 30, TODAY)
        with clouds.bill(facts["currency"]):
            yield facts, aicost.report(facts, 30, {SUB: "Sponsorship"})
    finally:
        clouds.CLOUD.reset(token)


def test_every_ai_service_of_the_bill_is_counted_and_named(report):
    _, r = report
    assert r["total"] == "₹4,510.00"  # 226 a day for 20 days, less the 10 days without fine-tuned tokens; the database is not AI
    kinds = {x["id"]: x["cost"] for x in r["bill"]["rows"]}
    assert kinds == {"tokens": "₹790.00", "reserved": "₹2,000.00", "hosting": "₹600.00", "vision": "₹140.00", "speech": "₹120.00", "documents": "₹60.00", "ml": "₹800.00"}
    found = {s["name"] + "/" + s["about"]: s["cost"] for s in r["services"]}
    assert found["Virtual Machines/NCasT4 v3 Series, Machine learning"] == "₹800.00" and found["Cognitive Services/Computer Vision, Vision"] == "₹140.00"
    assert found["SaaS/Model tokens"] == "₹80.00" and found["Azure Applied AI Services/Form Recognizer, Documents"] == "₹60.00"
    top = next(s for s in r["services"] if s["name"] == "Foundry Models")
    assert top["cost"] == "₹3,310.00" and top["subs"][0] == {"name": "gpt 4o Provisioned Managed Regional Unit", "cost": "₹2,000.00", "share": "60%"}


def test_models_split_their_tokens_and_caching_is_priced_from_the_same_bill(report):
    _, r = report
    by = {m["model"]: m for m in r["models"]["rows"]}
    assert r["models"]["total"] == "₹790.00" and list(by) == ["gpt 4o 1120", "claude-sonnet", "gpt 4o mini ft"]
    assert (by["gpt 4o 1120"]["input"], by["gpt 4o 1120"]["cached"], by["gpt 4o 1120"]["output"], by["gpt 4o 1120"]["where"]) == ("₹200.00", "₹100.00", "₹400.00", "Regional")
    cache = r["cache"]["rows"]
    assert len(cache) == 1 and cache[0]["model"] == "gpt 4o 1120" and cache[0]["state"] == "saving"
    assert (cache[0]["paid"], cache[0]["plain"], cache[0]["saved"], cache[0]["reused"]) == ("₹300.00", "₹400.00", "₹100.00", "50%")  # cached text at half the price of new text


def test_capacity_paid_by_the_hour_and_fine_tuned_models_that_nobody_called(report):
    _, r = report
    tile = next(t for t in r["tiles"] if t["id"] == "fixed")
    assert tile["value"] == "₹2,600.00" and tile["note"] == "₹270.00 of it while not called"  # 11 to 19 December; the newest day is never idle
    agents = {a["name"]: a for a in r["idle"]["agents"]}
    assert (agents["tuned-ai"]["idle"], agents["tuned-ai"]["idle_days"], agents["tuned-ai"]["what"]) == ("₹270.00", 9, "Fine-tuned models kept deployed")
    assert agents["steady-ai"]["idle_days"] == 0 and agents["steady-ai"]["what"] == "Reserved model capacity"  # the bill cannot show whether reserved capacity was used
    assert "₹2,600.00 paid for model capacity by the hour" in r["lead"] and "$" not in r["lead"]


def test_the_rest_of_an_app_is_set_beside_its_ai_resource(report):
    facts, r = report
    assert facts["app_key"] == "tag:app" and r["bill"]["around"] == [{"app": "shop", "callers": ["shop-ai"], "services": [{"name": "SQL Database", "cost": "₹1,000.00"}], "cost": "₹1,000.00"}]


def test_meter_names_of_azure_tokens():
    line = aicost.azure_token_line
    assert line("gpt 4o 1120 cached Inp regnl Tokens") == {"kind": "cacheread", "model": "gpt 4o 1120", "group": ("Regional", "gpt 4o 1120", "", "")}
    assert line("gpt-4o-0513 Outp Global 1M Tokens")["kind"] == "output" and line("gpt-4o-0513 Outp Global 1M Tokens")["group"][0] == "Global"
    assert line("o1 Reasoning Regional 1M Tokens")["kind"] == "output" and line("text-embedding-3-small glbl Tokens")["kind"] == "input"
    assert line("gpt 4o mini Batch Inp DZ Tokens")["group"] == ("Data zone", "gpt 4o mini", "", "batch") and line("Basic Unit") is None


def test_the_azure_page_shows_models_services_capacity_and_caching(page, app_url, report):  # noqa: F811
    seen = []
    serve_azure(page, seen)
    page.route("**/api/ai-costs?*", lambda route: route.fulfill(status=200, content_type="application/json", body=json.dumps(report[1])))
    page.goto(app_url)
    page.wait_for_load_state("networkidle")
    open_workspace(page, "Azure")
    page.wait_for_load_state("networkidle")
    assert page.locator("#visualizeTabs").get_by_role("button", name="AI costs").count() == 0  # a page of the AI providers workspace now
    ai = open_ai_cloud(page, "azure")
    ai.locator(".ai-tile").first.wait_for()
    assert ai.locator(".ai-tile strong").all_inner_texts() == ["₹4,510.00", "₹790.00", "₹2,600.00", "₹4,510.00"]
    assert "Other Azure cost around your AI apps" in ai.inner_text() and "AWS" not in ai.inner_text()
    ai.get_by_role("button", name="Models", exact=True).click()
    box = ai.locator("[data-section='models']")
    assert "Model tokens cost ₹790.00" in box.inner_text() and "gpt 4o 1120" in box.locator("tbody tr").first.inner_text()
    ai.get_by_role("button", name="Services", exact=True).click()
    box = ai.locator("[data-section='services']")
    assert "6 Azure AI services" in box.inner_text() and "Computer Vision, Vision" in box.inner_text()
    box.locator("summary").first.click()
    assert "gpt 4o Provisioned Managed Regional Unit" in box.inner_text()
    ai.get_by_role("button", name="Reserved capacity", exact=True).click()
    box = ai.locator("[data-section='idle']")
    assert "kept fine-tuned models deployed on 9 days" in box.inner_text() and "tuned-ai" in box.inner_text() and "agents" not in box.inner_text().lower()
    ai.get_by_role("button", name="Caching", exact=True).click()
    assert "Caching saved ₹100.00" in ai.locator("[data-section='cache']").inner_text()
    shots = os.environ.get("SHOTS")
    for width, scheme in ((1440, "light"), (390, "light"), (1440, "dark"), (390, "dark")):
        page.emulate_media(color_scheme=scheme)
        page.set_viewport_size({"width": width, "height": 900})
        assert page.evaluate("document.documentElement.scrollWidth <= document.documentElement.clientWidth")  # nothing wider than the screen
        for topic in ("Models", "Services", "Reserved capacity", "Caching", "What it pays for") if shots else ():
            ai.get_by_role("button", name=topic, exact=True).click()
            page.wait_for_timeout(250)
            page.screenshot(path=f"{shots}/azure-ai-{topic.split()[0].lower()}-{width}-{scheme}.png", full_page=True)
