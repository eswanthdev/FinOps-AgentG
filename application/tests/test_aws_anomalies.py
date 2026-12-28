import pytest

from costlens import aws_anomalies
from tests.test_server import server, call

ACCOUNT = "207423186978"
ARN = f"arn:aws:ce::{ACCOUNT}:anomalymonitor/example"
MONITOR = {"MonitorArn": ARN, "MonitorName": "AWS services", "MonitorType": "DIMENSIONAL", "MonitorDimension": "SERVICE"}


class AWS:
    def __init__(self):
        self.created = []

    def get_anomaly_monitors(self, **kwargs):
        return {"AnomalyMonitors": [MONITOR]}

    def get_anomaly_subscriptions(self, **kwargs):
        return {"AnomalySubscriptions": []}

    def get_anomalies(self, **kwargs):
        if "NextPageToken" not in kwargs:
            return {"Anomalies": [{"AnomalyId": "a", "RootCauses": [{"UsageType": "DataTransfer"}]}], "NextPageToken": "next"}
        return {"Anomalies": [{"AnomalyId": "b", "Feedback": "NO"}]}

    def create_anomaly_subscription(self, **kwargs):
        self.created.append(kwargs)
        return {"SubscriptionArn": f"arn:aws:ce::{ACCOUNT}:anomalysubscription/example"}


def test_aws_pagination_and_existing_service_monitor():
    backend = aws_anomalies.AWSAnomalies(AWS(), ACCOUNT)
    report = backend.summary()
    assert len(report["anomalies"]) == 2 and report["open_count"] == 1
    assert report["anomalies"][0]["RootCauses"][0]["UsageType"] == "DataTransfer"
    assert backend.monitor({"name": "A different name", "mode": "DIMENSIONAL", "dimension": "SERVICE"})["reused"]


def test_subscription_preserves_threshold_logic_and_scopes_arns():
    aws = AWS()
    backend = aws_anomalies.AWSAnomalies(aws, ACCOUNT)
    data = dict(name="Daily", monitors=[ARN], frequency="DAILY", channel="EMAIL", recipients=["test@example.com"],
                amount="10", percentage="30", join="And")
    backend.subscription(data)
    spec = aws.created[0]["AnomalySubscription"]
    assert len(spec["ThresholdExpression"]["And"]) == 2
    assert spec["Subscribers"] == [{"Type":"EMAIL", "Address":"test@example.com"}]
    for override in ({"amount": "NaN"}, {"frequency": "IMMEDIATE"}, {"monitors": [ARN.replace(ACCOUNT, "999999999999")]}):
        with pytest.raises(aws_anomalies.AnomalyError):
            backend.subscription(dict(data, **override))
    assert len(aws.created) == 1


def test_native_http_routes_use_aws_and_reject_invalid_period(server, monkeypatch):
    monkeypatch.setenv("COSTLENS_BACKEND", "cloud")
    monkeypatch.setenv("COSTLENS_AWS_WRITES", "true")
    monkeypatch.setattr(aws_anomalies, "backend", lambda: aws_anomalies.AWSAnomalies(AWS(), ACCOUNT))
    status, report, _ = call(server, "GET", "/api/anomalies?days=7")
    assert status == 200 and report["source"] == "aws_cost_anomaly_detection"
    assert call(server, "GET", "/api/anomalies?days=365")[0] == 400
    assert call(server, "POST", "/api/anomalies/monitors", {"name":"All services", "mode":"DIMENSIONAL", "dimension":"SERVICE"})[1]["reused"]


def test_network_failure_is_reported_as_unavailable():
    class Offline(AWS):
        def get_anomaly_monitors(self, **kwargs):
            error = RuntimeError("network timeout")
            error.response = None
            raise error
    with pytest.raises(aws_anomalies.AnomalyError, match="request failed"):
        aws_anomalies.AWSAnomalies(Offline(), ACCOUNT).summary()


def test_a_customer_managed_cost_category_monitor_watches_one_value():
    backend = aws_anomalies.AWSAnomalies(AWS(), ACCOUNT)
    with pytest.raises(aws_anomalies.AnomalyError, match="one cost category value"):
        backend.monitor({"name": "Products", "mode": "CUSTOM", "dimension": "COST_CATEGORY", "key": "Product", "values": ["Shop", "Blog"]})


def test_root_cause_detail_carries_aws_root_causes_and_amounts():
    class Found(AWS):
        def get_anomalies(self, **kwargs):
            return {"Anomalies": [{"AnomalyId": "abc-1", "MonitorArn": ARN, "AnomalyStartDate": "2026-11-04", "AnomalyEndDate": "2026-11-04",
                                   "DimensionValue": "Amazon Elastic Compute Cloud - Compute", "AnomalyScore": {"CurrentScore": 0, "MaxScore": 0.8},
                                   "Impact": {"MaxImpact": 4.39, "TotalImpact": 4.39, "TotalActualSpend": 9.12, "TotalExpectedSpend": 4.73, "TotalImpactPercentage": 92.81},
                                   "RootCauses": [{"Service": "Amazon Elastic Compute Cloud - Compute", "Region": "us-east-1", "LinkedAccount": ACCOUNT,
                                                   "UsageType": "BoxUsage:t3.large", "Impact": {"Contribution": 4.1}}]}]}
    backend = aws_anomalies.AWSAnomalies(Found(), ACCOUNT)
    said, opening = backend.detail("abc-1")
    assert opening["filters"] == [{"dimension": "service", "values": ["AmazonEC2"]}, {"dimension": "account", "values": [ACCOUNT]}]
    assert (opening["start"], opening["end"], opening["compare_start"], opening["group_by"]) == ("2026-11-04", "2026-11-05", "2026-11-03", "usage_type")
    assert "here AmazonEC2." in said
    assert "Monitor: AWS services (AWS managed, by service)." in said and "Dates: 2026-11-04 to 2026-11-04." in said
    assert "Impact: $4.39 above expected (92.81% more); actual $9.12 against expected $4.73" in said
    assert "- service Amazon Elastic Compute Cloud - Compute, account 207423186978, region us-east-1, usage type BoxUsage:t3.large: $4.10 of the rise" in said
    with pytest.raises(aws_anomalies.AnomalyError, match="not among the last 90 days"):
        backend.detail("other")


def test_root_cause_breakdown_runs_although_the_question_names_the_dates():
    """Seen live on 28 December 2026: the question's dates pinned query_costs to them, so the breakdown against the days before was refused."""
    from costlens.agent import cloud_runtime
    from costlens.agent.investigator import ModelTurn
    from costlens.azure_anomalies import breakdown
    calls = []

    class Tools:
        def initialize(self):
            return {}

        def call(self, name, **arguments):
            calls.append((name, arguments))
            return {"status": "ok", "total_display": "$1.00"}

    class Client:
        model = "m"

        def create(self, system, messages, tools):
            return ModelTurn("end_turn", [{"type": "text", "text": "KMS rose with more requests."}])
    opening = breakdown("2026-12-14", "2026-12-22", {"service": ["awskms"]}, "usage_type")
    result = cloud_runtime.invoke({"operation": "ask", "question": "Why did AWS Key Management Service rise from 2026-12-14 to 2026-12-22? Find the root cause of this anomaly.",
                                   "anomaly": "Impact: $4.39 above expected.", "anomaly_query": opening}, tools=Tools(), client=Client())
    assert result["status"] == "ok" and calls[0] == ("query_costs", opening)
    assert (opening["compare_start"], opening["compare_end"], opening["end"]) == ("2026-12-05", "2026-12-14", "2026-12-23")


def test_root_cause_has_a_larger_budget_than_a_plain_question():
    from costlens.agent import cloud_runtime
    from costlens.agent.investigator import ModelTurn
    from costlens.azure_anomalies import breakdown
    from costlens.workflow.operations import CURRENT_BUDGET
    seen = []

    class Tools:
        def initialize(self):
            return {}

        def call(self, name, **arguments):
            return {"status": "ok"}

    class Client:
        model = "m"

        def create(self, system, messages, tools):
            seen.append(CURRENT_BUDGET.get().limits["tokens"])
            return ModelTurn("end_turn", [{"type": "text", "text": "It rose with more requests."}])
    opening = breakdown("2026-12-14", "2026-12-22", {"service": ["awskms"]}, "usage_type")
    cloud_runtime.invoke({"operation": "ask", "question": "Why did KMS rise?", "anomaly": "x", "anomaly_query": opening}, tools=Tools(), client=Client())
    cloud_runtime.invoke({"operation": "ask", "question": "Why did KMS rise?"}, tools=Tools(), client=Client())
    assert seen == [120000, 60000]
