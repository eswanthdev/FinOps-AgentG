"""Anomalies in the AWS workspace: each finding has Root cause, which opens Ask with that finding for an AI analysis.
Made-up AWS Cost Anomaly Detection data; nothing reaches AWS."""
import json

from tests.test_ui import app_url, browser, page, pytestmark  # noqa: F401

ARN = "arn:aws:ce::207423186978:anomalymonitor/example"
SUMMARY = {"source": "aws_cost_anomaly_detection", "account": "207423186978", "interval": {"StartDate": "2026-11-29", "EndDate": "2026-12-28"},
           "monitors": [{"MonitorArn": ARN, "MonitorName": "Default-Services-Monitor", "MonitorType": "DIMENSIONAL", "MonitorDimension": "SERVICE"}],
           "anomalies": [{"AnomalyId": "abc-1", "MonitorArn": ARN, "AnomalyStartDate": "2026-12-04T00:00:00Z", "AnomalyEndDate": "2026-12-05T00:00:00Z",
                          "DimensionValue": "Amazon Elastic Compute Cloud - Compute",
                          "Impact": {"TotalImpact": 4.39, "TotalActualSpend": 9.12, "TotalExpectedSpend": 4.73},
                          "RootCauses": [{"Service": "Amazon Elastic Compute Cloud - Compute", "UsageType": "BoxUsage:t3.large", "Region": "us-east-1",
                                          "LinkedAccount": "207423186978", "Impact": {"Contribution": 4.1}}]}],
           "subscriptions": [], "open_count": 1, "read_only": True}


def test_aws_root_cause_opens_ask_with_the_finding(page):  # noqa: F811
    asks = []
    page.route("**/api/anomalies*", lambda route: route.fulfill(status=200, content_type="application/json", body=json.dumps(SUMMARY)))

    def ask(route):
        asks.append(json.loads(route.request.post_data))
        done = {"type": "done", "response": {"kind": "investigation", "message": "A t3.large ran for two days.", "trace": [], "evidence_queries": [], "suggestions": []}}
        route.fulfill(status=200, content_type="application/x-ndjson", body=json.dumps(done) + "\n")
    page.route("**/api/ask/stream", ask)
    page.locator('[data-view="anomalies"]').click()
    box = page.locator("#anomalyPage")
    box.get_by_text("Amazon Elastic Compute Cloud - Compute").first.wait_for()
    box.get_by_role("button", name="Root cause").click()
    page.get_by_text("A t3.large ran for two days.").wait_for()
    assert asks[-1]["anomaly_id"] == "abc-1"
    assert asks[-1]["question"] == "Why did Amazon Elastic Compute Cloud - Compute rise from 2026-12-04 to 2026-12-05? Find the root cause of this anomaly."
    page.locator('[data-view="anomalies"]').click()
    box.get_by_role("tab", name="Cost monitors").click()
    box.get_by_text("AWS offers monitors by AWS services, linked accounts, cost allocation tags and cost categories", exact=False).wait_for()
    assert not page.errors
