"""One AI bill under FOCUS 1.5 names: AWS, Azure, Google Cloud and the providers bought directly in one shape. All data is made up."""
import csv as csv_reader
from datetime import date, datetime, timezone
import io
import json

from costlens import clouds, store
from costlens.ingest import ai_providers as src
from costlens.query import ai_focus

USD = 10**9
use = lambda usage, unit, series: {"usage": usage, "unit": unit, "model": "", "n": sum(s[1] for s in series), "q": "0", "series": series}  # noqa: E731


def _clouds():
    aws = {"cloud": "aws", "usage": [use("USE1-anthropic.claude-sonnet-4-input-tokens", "1K tokens", [["2026-12-20", 3 * USD, "1000"], ["2026-12-21", 6 * USD, "2000"]]),
                                     use("USE1-anthropic.claude-sonnet-4-cache-read-tokens", "1K tokens", [["2026-12-20", USD, "4000"]]),
                                     use("EUC1-amazon.nova-lite-output-tokens", "1M tokens", [["2026-12-20", 2 * USD, "3"]]),
                                     use("USE1-AgentCore-Runtime-Memory", "", [["2026-12-20", 9 * USD, "5"]])]}
    azure = {"cloud": "azure", "currency": "INR", "usage": [use("gpt 4o 1120 Inp regnl Tokens", "1K", [["2026-12-20", 500 * USD, "100"]]),
                                                             use("gpt 4o 1120 cached Inp regnl Tokens", "1K", [["2026-12-20", 50 * USD, "40"]])]}
    gcp = {"cloud": "gcp", "currency": "INR", "usage": [use("Gemini 3.8 Flash Global Text Output - Predictions", "", [["2026-12-20", 70 * USD, "250000"]])]}
    return aws, azure, gcp


def test_each_clouds_token_lines_take_the_focus_names():
    aws, azure, gcp = (ai_focus.cloud_rows(f) for f in _clouds())
    assert len(aws) == 4  # the agent runtime is not priced by the token
    first = aws[0]
    assert {k: first[k] for k in ("BillingCurrency", "ChargeCategory", "ChargePeriodStart", "ChargePeriodEnd", "ServiceProviderName", "HostProviderName", "ServiceCategory", "ServiceName", "RegionId", "ConsumedQuantity", "ConsumedUnit", "nanos")} == {
        "BillingCurrency": "USD", "ChargeCategory": "Usage", "ChargePeriodStart": "2026-12-20T00:00:00Z", "ChargePeriodEnd": "2026-12-21T00:00:00Z", "ServiceProviderName": "Amazon Web Services",
        "HostProviderName": "Amazon Web Services", "ServiceCategory": "AI and Machine Learning", "ServiceName": "Amazon Bedrock", "RegionId": "us-east-1", "ConsumedQuantity": 1_000_000, "ConsumedUnit": "Tokens", "nanos": 3 * USD}
    assert first["SkuPriceDetails"] == {"ModelId": "anthropic.claude-sonnet-4", "ModelDeveloper": "Anthropic", "ModelFamily": "Claude", "TokenDirection": "Input", "TokenCacheAction": "Uncached"}
    assert aws[2]["SkuPriceDetails"]["TokenCacheAction"] == "Read" and aws[2]["ConsumedQuantity"] == 4_000_000
    assert aws[3]["SkuPriceDetails"] == {"ModelId": "amazon.nova-lite", "ModelDeveloper": "Amazon", "TokenDirection": "Output"} and aws[3]["RegionId"] == "eu-central-1" and aws[3]["ConsumedQuantity"] == 3_000_000
    assert [(r["ServiceProviderName"], r["BillingCurrency"], r["SkuPriceDetails"]["TokenDirection"], r["SkuPriceDetails"].get("TokenCacheAction"), r["ConsumedQuantity"]) for r in azure] == [
        ("Microsoft", "INR", "Input", "Uncached", 100_000), ("Microsoft", "INR", "Input", "Read", 40_000)]
    assert azure[0]["SkuPriceDetails"]["ModelFamily"] == "GPT and o-series" and azure[0]["RegionId"] == ""
    assert (gcp[0]["ServiceProviderName"], gcp[0]["ServiceName"], gcp[0]["SkuPriceDetails"]["ModelFamily"], gcp[0]["SkuPriceDetails"]["TokenDirection"]) == ("Google Cloud", "Vertex AI", "Gemini", "Output")


def _direct(tmp_path):
    conn = store.connect(tmp_path / "t.sqlite")
    cost = lambda day, model, kind, usd, project="default": {"day": day, "model": model, "project": project, "kind": kind, "nanos": usd * USD}  # noqa: E731
    tok = lambda day, model, kind, n, project="default": {"day": day, "model": model, "project": project, "kind": kind, "tokens": n}  # noqa: E731
    src.save(conn, "anthropic", date(2026, 12, 1), date(2026, 12, 27), {
        "costs": [cost("2026-12-20", "claude-sonnet-4-5", "input", 12, "wrkspc_support"), cost("2026-12-20", "claude-sonnet-4-5", "cache_write", 2, "wrkspc_support"), cost("2026-12-20", "", "web_search", 1)],
        "usage": [tok("2026-12-20", "claude-sonnet-4-5", "input", 4_000_000, "wrkspc_support"), tok("2026-12-20", "claude-sonnet-4-5", "cache_write", 500_000, "wrkspc_support")]}, datetime(2026, 12, 26, 12, tzinfo=timezone.utc))
    return conn


def test_the_providers_bought_directly_take_the_same_names_and_one_bill_is_by_model(tmp_path):
    direct = ai_focus.provider_rows(_direct(tmp_path), 30, date(2026, 12, 26))
    assert len(direct) == 2  # the web search is not priced by the token
    assert (direct[1]["ServiceProviderName"], direct[1]["ServiceName"], direct[1]["SubAccountId"], direct[1]["ConsumedQuantity"]) == ("Anthropic", "Anthropic API", "wrkspc_support", 4_000_000)
    assert direct[0]["SkuPriceDetails"] == {"ModelId": "claude-sonnet-4-5", "ModelDeveloper": "Anthropic", "ModelFamily": "Claude", "TokenDirection": "Input", "TokenCacheAction": "Write"}
    rows = direct + [r for f in _clouds() for r in ai_focus.cloud_rows(f)]
    found = ai_focus.summary(rows)
    by = {f["family"]: f for f in found["families"]}
    # Claude was bought directly and through AWS: one line, in one currency, with the tokens of both
    assert by["Claude"]["through"] == ["Amazon Web Services", "Anthropic"] and by["Claude"]["cost"] == [{"currency": "USD", "nanos": 24 * USD, "cost": "$24.00"}]
    assert (by["Claude"]["input"], by["Claude"]["cached"], by["Claude"]["output"]) == (7_500_000, 4_000_000, 0)
    assert by["GPT and o-series"]["cost"] == [{"currency": "INR", "nanos": 550 * USD, "cost": "₹550.00"}] and by["amazon.nova-lite"]["developer"] == "Amazon"
    # two currencies stand side by side, dollars first, and are never one number
    assert [(t["currency"], t["cost"]) for t in found["totals"]] == [("USD", "$26.00"), ("INR", "₹620.00")] and found["rows"] == 9 and found["version"] == "1.5"
    assert clouds.CURRENCY.get() == "USD"  # writing another currency's amount leaves the request's own as it was


def test_the_download_is_one_row_a_day_with_the_ai_columns_as_json(tmp_path):
    rows = ai_focus.provider_rows(_direct(tmp_path), 30, date(2026, 12, 26)) + ai_focus.cloud_rows(_clouds()[0])
    text = ai_focus.csv(rows)
    read = list(csv_reader.DictReader(io.StringIO(text)))
    assert list(read[0]) == list(ai_focus.COLUMNS) and len(read) == 6 and "nanos" not in read[0]
    first = read[0]
    assert (first["ChargePeriodStart"], first["ServiceProviderName"], first["EffectiveCost"], first["ConsumedQuantity"], first["ConsumedUnit"], first["BillingCurrency"]) == (
        "2026-12-20T00:00:00Z", "Amazon Web Services", "2", "3000000", "Tokens", "USD")
    assert json.loads(read[1]["SkuPriceDetails"]) == {"ModelDeveloper": "Anthropic", "ModelFamily": "Claude", "ModelId": "anthropic.claude-sonnet-4", "TokenCacheAction": "Read", "TokenDirection": "Input"}
    assert all(r["ServiceCategory"] == "AI and Machine Learning" and r["ChargeCategory"] == "Usage" for r in read)


from tests.test_ui import app_url, browser, page, pytestmark as needs_browser  # noqa: E402,F401


@needs_browser
def test_one_ai_bill_is_on_the_overview(page):  # noqa: F811
    page.evaluate("window.CostLensWorkspaces.enter('ai')")
    page.wait_for_load_state("networkidle")
    page.evaluate("window.CostLensWorkspaces.aiTab('overview')")
    page.get_by_role("button", name="Look at sample data").first.click()
    box = page.locator('[data-section="focus"]')
    box.locator("tbody tr").first.wait_for()
    assert box.locator("thead th").all_inner_texts() == ["Model", "Made by", "Bought through", "Input tokens", "Output tokens", "From cache", "Cost"]
    assert box.locator("tbody tr").first.locator("td").all_inner_texts()[:3] == ["Claude", "Anthropic", "Anthropic"] and "Token charges in the last 30 days: $" in box.inner_text()
    link = box.locator("a.aif-csv")
    assert link.inner_text() == "Download as FOCUS 1.5 (CSV)" and link.get_attribute("href") == "/api/ai-providers/focus.csv?days=30&sample=1"
    for width in (390, 1440):
        page.set_viewport_size({"width": width, "height": 900})
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth + 1")
    assert not page.errors


def test_every_connected_cloud_is_read_as_itself_and_one_that_fails_is_said(tmp_path, monkeypatch):
    from costlens import cloud_app, server
    aws, azure, _ = _clouds()

    def facts(days):
        if clouds.current() == "azure":
            raise cloud_app.CloudUnavailable("down")
        assert clouds.current() == "aws" and days == 30  # each read runs as its own cloud, also side by side
        return aws
    monkeypatch.setattr(cloud_app, "enabled", lambda: True)
    monkeypatch.setattr(cloud_app, "azure_currency", lambda: "INR")
    monkeypatch.setattr(cloud_app, "gcp_currency", lambda: None)  # Google Cloud is not connected
    monkeypatch.setattr(cloud_app, "ai_cost_facts", facts)
    empty = store.connect(tmp_path / "empty.sqlite")  # no provider is connected: the day this test runs cannot matter
    rows, sources = server.ai_focus_rows(empty, 30, False)
    assert [(s["source"], s["state"], s["rows"]) for s in sources] == [("direct", "no_data", 0), ("aws", "ok", 4), ("azure", "unavailable", 0)]
    assert {r["ServiceProviderName"] for r in rows} == {"Amazon Web Services"} and clouds.current() == "aws"
    only, listed = server.ai_focus_rows(empty, 30, True)  # the sample never reads a cloud
    assert [s["source"] for s in listed] == ["direct"] and only == []
