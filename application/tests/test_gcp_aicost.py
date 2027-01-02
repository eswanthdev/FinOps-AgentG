"""AI costs for Google Cloud: every AI service of the billing export, models, caching and the apps around. All data is made up."""
import dataclasses
import json
import os
import threading
from datetime import date, timedelta

import pytest

from costlens import clouds
from costlens.query import aicost, gcp_aicost
from tests.ai_pages import open_ai_cloud
from tests.test_azure_whatif import bind
from tests.test_cloud_switch_ui import app_url, browser, chrome, open_workspace, page, playwright  # noqa: F401 - fixtures
from tests.test_gcp_workspace import PROJECT, TODAY, backend

COLUMNS = ("day", "billing_period", "billing_account_id", "project_id", "project_name", "location", "service", "sku", "resource_id", "resource_name", "cost_type", "cost", "credits",
           "credit_commitment", "credit_sustained", "credit_promotion", "credit_other", "currency", "quantity", "unit", "labels", "list_cost", "pricing_model")
# (service, SKU, resource name, rupees a day, labels, quantity a day)
PLAN = [
    ("Vertex AI", "Gemini 3.8 Flash Global Text Input - Predictions", "shop-bot", "10", '{"app": "shop"}', "10"),
    ("Vertex AI", "Gemini 3.8 Flash Global Text Cached Input - Predictions", "shop-bot", "4", '{"app": "shop"}', "10"),
    ("Vertex AI", "Gemini 3.8 Flash Global Text Input Cache Storage", "shop-bot", "1", '{"app": "shop"}', "24"),
    ("Vertex AI", "Gemini 3.8 Flash Global Text Output - Predictions", "shop-bot", "20", '{"app": "shop"}', "5"),
    ("Vertex AI", "Generative AI Provisioned Throughput", "", "100", "{}", "24"),
    ("Vertex AI", "Agent Platform Compute", "helper", "6", "{}", "3"),
    ("Vertex AI", "Online Prediction Node Hours n1-standard-4", "my-endpoint", "40", "{}", "24"),
    ("Vertex AI", "Custom Training Core Hours", "", "8", "{}", "2"),
    ("Cloud Vision API", "Label Detection Operations", "", "7", "{}", "3"),
    ("Cloud Speech API", "Speech-to-Text Standard", "", "6", "{}", "2"),
    ("Cloud Document AI API", "Form Parser Pages", "", "3", "{}", "2"),
    ("Cloud SQL", "DB custom CORE running in Mumbai", "shopdb", "50", '{"app": "shop"}', "24"),  # not AI: the database of the shop app
]


def rows():
    for service, sku, name, rupees, labels, quantity in PLAN:
        for n in range(20):
            d = date(2026, 12, 1) + timedelta(days=n)
            yield {**dict.fromkeys(COLUMNS, ""), "day": d.isoformat(), "billing_period": d.isoformat()[:7], "project_id": PROJECT, "project_name": "My Shop", "location": "asia-south1", "service": service,
                   "sku": sku, "resource_name": name, "cost_type": "regular", "cost": rupees, "credits": "0", "currency": "INR", "quantity": quantity, "unit": "count", "labels": labels}


@pytest.fixture
def report():
    duckdb, sqlglot = pytest.importorskip("duckdb"), pytest.importorskip("sqlglot")
    token = clouds.CLOUD.set("gcp")
    try:
        b = backend()
        database, table = b._parts("gcp")
        db = duckdb.connect()
        db.execute(f'CREATE SCHEMA "{database}"')
        db.execute(f'CREATE TABLE "{database}"."{table}" (' + ", ".join(f"{c} VARCHAR" for c in COLUMNS) + ")")
        db.executemany(f'INSERT INTO "{database}"."{table}" VALUES (' + ", ".join("?" for _ in COLUMNS) + ")", [[r[c] for c in COLUMNS] for r in rows()])
        one = threading.Lock()

        def execute(source, sql, params):
            assert source == "gcp"
            with one:
                found = db.execute(sqlglot.transpile(bind(sql, params), read="athena", write="duckdb")[0])
                names = [d[0] for d in found.description]
                return [{n: None if v is None else str(v) for n, v in zip(names, row)} for row in found.fetchall()], {}
        b._execute = execute
        b.scope = dataclasses.replace(b.scope, tag_keys=("team", "app"))
        facts = gcp_aicost.athena_facts(b, 30, TODAY)
        with clouds.bill(facts["currency"]):
            yield facts, aicost.report(facts, 30, {PROJECT: "My Shop"})
    finally:
        clouds.CLOUD.reset(token)


def test_every_ai_service_of_the_google_bill_is_counted_and_named(report):
    facts, r = report
    assert r["total"] == "₹4,100.00" and r["cloud"] == "gcp"  # 205 a day for 20 days; the database is not AI
    kinds = {x["id"]: x["cost"] for x in r["bill"]["rows"]}
    assert kinds == {"tokens": "₹700.00", "reserved": "₹2,000.00", "serving": "₹800.00", "training": "₹160.00", "agents": "₹120.00", "vision": "₹140.00", "speech": "₹120.00", "documents": "₹60.00"}
    found = {s["name"] + "/" + s["about"]: s["cost"] for s in r["services"]}
    assert found == {"Vertex AI/Reserved model capacity": "₹3,780.00", "Cloud Vision API/Vision": "₹140.00", "Cloud Speech API/Speech": "₹120.00", "Cloud Document AI API/Documents": "₹60.00"}
    assert r["bill"]["around"] == [{"app": "shop", "callers": ["shop-bot"], "services": [{"name": "Cloud SQL", "cost": "₹1,000.00"}], "cost": "₹1,000.00"}]


def test_gemini_models_and_what_caching_saved(report):
    _, r = report
    assert [(m["model"], m["input"], m["cached"], m["output"], m["cost"], m["where"]) for m in r["models"]["rows"]] == [("Gemini 3.8 Flash", "₹200.00", "₹100.00", "₹400.00", "₹700.00", "Global")]
    cache = r["cache"]["rows"]
    assert len(cache) == 1 and cache[0]["state"] == "saving"
    assert (cache[0]["paid"], cache[0]["plain"], cache[0]["saved"]) == ("₹300.00", "₹400.00", "₹100.00")  # reading from the cache and keeping it stored, against new text


def test_sku_names_of_vertex_ai_tokens():
    line = aicost.gcp_token_line
    assert line("Gemini 3.8 Flash Global Text Input - Predictions") == {"kind": "input", "model": "Gemini 3.8 Flash", "group": ("Global", "Gemini 3.8 Flash", "text", "")}
    assert line("Gemini 2.5 Pro Text Output - Predictions - Batch")["group"] == ("", "Gemini 2.5 Pro", "text", "batch") and line("Gemini 2.5 Pro Thinking Text Output")["kind"] == "output"
    assert line("Gemini 2.5 Flash Image Input Cached")["kind"] == "cacheread" and line("Agent Platform Compute") is None


def test_the_google_cloud_page_shows_models_services_and_caching(page, app_url, report):  # noqa: F811
    from tests.test_cloud_switch_ui import GCP_STATUS

    def answer(route):
        request = route.request
        path = request.url.split("://", 1)[1].split("/", 1)[1].split("?")[0]
        if request.headers.get("x-costlens-cloud") != "gcp":
            return route.continue_()
        body = {"api/status": GCP_STATUS, "api/dimensions": {"service": [], "account": [], "region": [], "usage_type": [], "line_item_type": [], "operation": [], "tags": {}},
                "api/dashboards": {"dashboards": [], "boards": []}, "api/conversations": {"conversations": []}, "api/ai-costs": report[1]}.get(path)
        if body is None:
            return route.fulfill(status=404, content_type="application/json", body=json.dumps({"error": "This is not available for Google Cloud yet."}))
        route.fulfill(status=200, content_type="application/json", body=json.dumps(body))
    page.route("**/api/**", answer)
    page.goto(app_url)
    page.wait_for_load_state("networkidle")
    open_workspace(page, "GCP")
    page.wait_for_load_state("networkidle")
    assert page.locator("#visualizeTabs").get_by_role("button", name="AI costs").count() == 0  # a page of the AI providers workspace now
    ai = open_ai_cloud(page, "gcp")
    ai.locator(".ai-tile").first.wait_for()
    assert ai.locator(".ai-topic").all_inner_texts() == ["What it pays for", "Break it down", "Models", "Services", "Caching", "Owners"]
    assert "Other Google Cloud cost around your AI apps" in ai.inner_text() and "AWS" not in ai.inner_text() and "Azure" not in ai.inner_text()
    ai.get_by_role("button", name="Models", exact=True).click()
    assert "Gemini 3.8 Flash" in ai.locator("[data-section='models'] tbody tr").first.inner_text()
    ai.get_by_role("button", name="Services", exact=True).click()
    assert "4 Google Cloud AI services" in ai.locator("[data-section='services']").inner_text()
    ai.get_by_role("button", name="Caching", exact=True).click()
    assert "Caching saved ₹100.00" in ai.locator("[data-section='cache']").inner_text()
    for width in (1440, 390):
        page.set_viewport_size({"width": width, "height": 900})
        assert page.evaluate("document.documentElement.scrollWidth <= document.documentElement.clientWidth")
        if os.environ.get("SHOTS"):
            ai.get_by_role("button", name="What it pays for", exact=True).click()
            page.wait_for_timeout(250)
            page.screenshot(path=f"{os.environ['SHOTS']}/gcp-ai-{width}.png")


def test_labels_on_gemini_calls_become_groupings_of_their_own(report):
    facts, r = report
    assert {(x["key"], x["value"]) for x in facts["labels"]} == {("app", "shop")}  # the database's label is not on an AI line
    dims = {d["id"]: d for d in r["breakdown"]}
    label = dims["label:app"]
    assert label["name"] == "Label app" and list(dims).index("label:app") == list(dims).index("account") + 1
    assert [x["name"] for x in label["rows"]][:1] == ["shop"] and "input" not in label["rows"][0]
    assert label["total"] == dims["model"]["total"]  # the same token cost, grouped by the label; what carries none is its own row
