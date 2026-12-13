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
