"""Today's AI spend on Azure and Google Cloud: the tokens each cloud counted, priced at the bill's own recent rate. No call leaves; all data is made up."""
from datetime import datetime, timezone

from costlens import clouds, store
from costlens.ingest import ai_cloud_tokens as tokens
from costlens.query import ai_live

NOW = datetime(2026, 12, 26, 9, 40, tzinfo=timezone.utc)
USD = 10**9


class Arm:
    """Azure Resource Manager as the reader sees it: one subscription, an OpenAI account, a Foundry account and a speech account."""
    def __init__(self):
        self.asked = []

    def pages(self, url, what):
        self.asked.append(url)
        if "/subscriptions?" in url:
            return iter([{"subscriptionId": "11111111-1111-1111-1111-111111111111", "displayName": "Prod"}])
        sub = "/subscriptions/11111111-1111-1111-1111-111111111111/resourceGroups/ai/providers/Microsoft.CognitiveServices/accounts/"
        return iter([{"id": sub + "chat", "kind": "OpenAI"}, {"id": sub + "foundry", "kind": "AIServices"}, {"id": sub + "speech", "kind": "SpeechServices"}])

    def get(self, url, what):
        self.asked.append(url)
        if "/foundry/" in url:
            from costlens.ingest.azure_advisor import AdvisorError
            raise AdvisorError("the token metrics of an Azure AI account could not be read: HTTP 400")
        point = lambda at, n: {"timeStamp": at, "total": n}  # noqa: E731
        return {"value": [{"name": {"value": "ProcessedPromptTokens"}, "timeseries": [{"data": [point("2026-12-25T08:00:00Z", 1000.0), point("2026-12-26T08:00:00Z", 3000.0), point("2026-12-26T09:00:00Z", 0.0)]}]},
                          {"name": {"value": "GeneratedTokens"}, "timeseries": [{"data": [point("2026-12-26T08:00:00Z", 500.0)]}, {"data": [point("2026-12-26T08:00:00Z", 100.0)]}]},
                          {"name": {"value": "SomethingElse"}, "timeseries": [{"data": [point("2026-12-26T08:00:00Z", 9.0)]}]}]}


def test_azure_monitor_counts_are_read_for_each_ai_account_and_one_that_fails_is_said():
    arm = Arm()
    read = tokens.azure_read(arm, NOW)
    assert read["counts"] == {("2026-12-25T08:00:00Z", "input"): 1000, ("2026-12-26T08:00:00Z", "input"): 3000, ("2026-12-26T08:00:00Z", "output"): 600}
    assert read["accounts"] == 2 and len(read["errors"]) == 1  # the speech account is not asked; the Foundry account did not answer
    asked = [u for u in arm.asked if "Microsoft.Insights/metrics" in u][0]
    assert "metricnames=ProcessedPromptTokens%2CGeneratedTokens" in asked and "interval=PT1H" in asked and "timespan=2026-12-24T10%3A00%3A00Z%2F2026-12-26T10%3A00%3A00Z" in asked


class Google:
    def __init__(self):
        self.asked = []

    def call(self, url):
        self.asked.append(url)
        point = lambda end, n: {"interval": {"startTime": end, "endTime": end}, "value": {"int64Value": str(n)}}  # noqa: E731
        return {"timeSeries": [{"metric": {"labels": {"type": "input"}}, "points": [point("2026-12-26T09:00:00Z", 4000), point("2026-12-25T09:00:00Z", 2000)]},
                               {"metric": {"labels": {"type": "output"}}, "points": [point("2026-12-26T09:00:00Z", 700)]},
                               {"metric": {"labels": {"type": "thinking"}}, "points": [point("2026-12-26T09:00:00Z", 50)]}]}


def test_cloud_monitoring_counts_are_summed_by_the_hour_that_ends():
    google = Google()
    read = tokens.gcp_read(google, "demo-project", NOW)
    assert read["counts"] == {("2026-12-26T08:00:00Z", "input"): 4000, ("2026-12-25T08:00:00Z", "input"): 2000, ("2026-12-26T08:00:00Z", "output"): 700}
    assert "projects/demo-project/timeSeries" in google.asked[0] and "publisher%2Fonline_serving%2Ftoken_count" in google.asked[0] and "ALIGN_SUM" in google.asked[0] and "3600s" in google.asked[0]


def _facts(cloud):
    use = lambda usage, unit, cost, amount: {"usage": usage, "unit": unit, "model": "", "n": cost, "q": "0", "series": [["2026-12-10", cost, amount]]}  # noqa: E731
    if cloud == "azure":  # 1,000,000 input tokens for 2,000 rupees and 100,000 output tokens for 800: 0.002 and 0.008 a token
        return {"cloud": "azure", "currency": "INR", "usage": [use("gpt 4o 1120 Inp regnl Tokens", "1K", 1500 * USD, "600"), use("gpt 4o 1120 cached Inp regnl Tokens", "1K", 500 * USD, "400"),
                                                                use("gpt 4o 1120 Outp regnl Tokens", "1K", 800 * USD, "100")]}
    return {"cloud": "gcp", "currency": "INR", "usage": [use("Gemini 3.8 Flash Global Text Input - Predictions", "", 100 * USD, "1000000")]}


def test_todays_tokens_are_priced_at_the_bills_own_rate_and_said_to_be_an_estimate(tmp_path):
    conn = store.connect(tmp_path / "t.sqlite")
    with clouds.bill("INR"):
        assert ai_live.cloud_now(conn, "azure", _facts("azure"), NOW)["status"] == "unavailable"  # nothing has been read yet
        kept = tokens.keep(conn, "azure", tokens.azure_read(Arm(), NOW), NOW)
        assert kept["hours"] == 2 and kept["tokens"] == 4600 and kept["accounts"] == 2
        found = ai_live.cloud_now(conn, "azure", _facts("azure"), NOW)
        # today: 3,000 input at 0.002 and 600 output at 0.008; yesterday's same hours: 1,000 input
        assert (found["today"], found["yesterday"], found["change"], found["change_pct"], found["tokens_today"], found["estimate"]) == ("₹10.80", "₹2.00", "+₹8.80", "440%", 3600, True)
        assert len(found["hours"]) == 24 and found["hours"][-2] == {"start": "2026-12-26T08:00:00Z", "nanos": 10_800_000_000, "cost": "₹10.80", "level": 100} and found["hours"][-1]["nanos"] == 0
        assert "CostLens's estimate, not Azure's figure" in found["about"] and "1 account could not be read" in found["about"] and found["as_of"] == "2026-12-26T09:40:00Z"
        # a second read replaces the hours it covers
        tokens.keep(conn, "azure", {"counts": {("2026-12-26T08:00:00Z", "input"): 1000}, "accounts": 1, "errors": []}, NOW)
        assert ai_live.cloud_now(conn, "azure", _facts("azure"), NOW)["today"] == "₹2.00"
        # Google Cloud: the bill prices input only, so output tokens are counted and not priced, and that is said
        tokens.keep(conn, "gcp", tokens.gcp_read(Google(), "demo-project", NOW), NOW)
        google = ai_live.cloud_now(conn, "gcp", _facts("gcp"), NOW)
        assert (google["today"], google["tokens_today"]) == ("₹0.40", 4700) and "no output token charge" in google["about"]
        assert ai_live.cloud_now(conn, "gcp", {"cloud": "gcp", "usage": []}, NOW)["status"] == "unavailable"  # no token charge to price with


def test_the_steps_run_with_each_clouds_own_group():
    from costlens import jobs
    assert jobs.group_of("azure_ai_tokens") == "azure" and jobs.group_of("gcp_ai_tokens") == "gcp"
