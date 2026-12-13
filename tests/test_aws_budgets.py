import copy
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

from costlens import aws_budgets
from tests.test_server import server, call

ACCOUNT = "207423186978"


class Budgets:
    def __init__(self):
        self.budgets = {"Existing": {"BudgetName":"Existing", "BudgetType":"COST", "TimeUnit":"MONTHLY",
            "BudgetLimit":{"Amount":"60", "Unit":"USD"}, "CostFilters":{"Service":["Amazon Simple Storage Service"]},
            "CostTypes":{"UseAmortized":True}, "CalculatedSpend":{"ActualSpend":{"Amount":"12","Unit":"USD"}}}}
        self.alerts = []

    def describe_budgets(self, **kwargs):
        assert kwargs["AccountId"] == ACCOUNT
        return {"Budgets":copy.deepcopy(list(self.budgets.values()))}

    def describe_budget(self, **kwargs):
        return {"Budget":copy.deepcopy(self.budgets[kwargs["BudgetName"]])}

    def create_budget(self, **kwargs):
        self.budgets[kwargs["Budget"]["BudgetName"]] = copy.deepcopy(kwargs["Budget"])
        return {}

    def update_budget(self, **kwargs):
        b = kwargs["NewBudget"]
        self.budgets[b["BudgetName"]] = copy.deepcopy(b)
        return {}

    def delete_budget(self, **kwargs):
        del self.budgets[kwargs["BudgetName"]]
        return {}

    def describe_notifications_for_budget(self, **kwargs):
        return {"Notifications": [a["Notification"] for a in self.alerts]}

    def describe_subscribers_for_notification(self, **kwargs):
        return {"Subscribers": self.alerts[0]["Subscribers"]}

    def create_notification(self, **kwargs):
        self.alerts.append(kwargs)
        return {}

    def update_notification(self, **kwargs):
        alert = next(a for a in self.alerts if a['Notification'] == kwargs['OldNotification'])
        alert['Notification'] = kwargs['NewNotification']
        return {}

    def delete_notification(self, **kwargs):
        self.alerts = [a for a in self.alerts if a['Notification'] != kwargs['Notification']]
        return {}


def api():
    ce = SimpleNamespace(get_cost_forecast=lambda **kwargs: {"Total":{"Amount":"20","Unit":"USD"},
        "ForecastResultsByTime":[{"TimePeriod":kwargs["TimePeriod"],"MeanValue":"20",
                                 "PredictionIntervalLowerBound":"10","PredictionIntervalUpperBound":"30"}]})
    return aws_budgets.AWSBudgets(Budgets(), ce, ACCOUNT)


def test_update_preserves_existing_filters_cost_basis_and_stale_revision():
    b = api()
    detail = b.detail("Existing")
    b.update({"name":"Existing", "amount":"70", "revision":detail["revision"]})
    updated = b.client.budgets["Existing"]
    assert updated["CostTypes"] == {"UseAmortized": True}
    assert updated["CostFilters"] == detail["budget"]["CostFilters"]
    assert "CalculatedSpend" not in updated
    with pytest.raises(aws_budgets.BudgetError, match="changed"):
        b.update({"name":"Existing", "amount":"80", "revision":detail["revision"]})
    with pytest.raises(aws_budgets.BudgetError, match="Confirm"):
        b.delete({"name":"Existing", "revision":detail["revision"], "confirmation":"wrong"})


def test_forecasts_are_native_and_usage_requires_specific_scope():
    b = api()
    args = {"end":(datetime.now(timezone.utc).date()+timedelta(days=20)).isoformat(),
            "metric":"UnblendedCost", "granularity":"DAILY", "confidence":80, "filters":{}}
    result = b.forecast(args)
    assert result["Total"] == {"Amount":"20", "Unit":"USD"}
    assert result["request"]["Metric"] == "UNBLENDED_COST"
    with pytest.raises(aws_budgets.BudgetError, match="one usage type"):
        b.forecast(dict(args, metric="UsageQuantity"))
    usage_calls = []
    def usage(**kwargs):
        usage_calls.append(kwargs)
        return {"Total":{"Amount":"120", "Unit":"Hrs"}, "ForecastResultsByTime":[]}
    b.ce.get_usage_forecast = usage
    usage_args = dict(args, metric="UsageQuantity", filters={"USAGE_TYPE":["BoxUsage:t3.micro"]})
    assert b.forecast(usage_args)["Total"]["Unit"] == "Hrs"
    assert usage_calls[0]["Metric"] == "USAGE_QUANTITY"
    assert usage_calls[0]["Filter"]["Dimensions"]["Values"] == ["BoxUsage:t3.micro"]
    class Unavailable(Exception):
        response = {"Error":{"Code":"DataUnavailableException", "Message":"Not enough AWS history"}}
    def fail(**kwargs): raise Unavailable()
    b.ce.get_cost_forecast = fail
    assert b.forecast(args)["status"] == "unavailable"


def test_budget_create_and_alert_retry():
    b = api()
    spec = {"name":"New", "amount":"10", "type":"COST", "period":"MONTHLY", "metric":"UnblendedCost", "unit":"USD", "filters":{}}
    b.create(spec)
    assert b.create(spec)["reused"]
    alert = {"name":"New", "action":"create",
             "notification":{"NotificationType":"ACTUAL", "ComparisonOperator":"GREATER_THAN", "Threshold":"80", "ThresholdType":"PERCENTAGE"},
             "subscribers":[{"Address":"test@example.com","SubscriptionType":"EMAIL"}]}
    b.alert(alert)
    assert b.alert(alert)["reused"] and len(b.client.alerts) == 1
    changed = dict(alert['notification'], Threshold="90")
    b.alert({'name':'New', 'action':'update', 'old':alert['notification'], 'notification':changed})
    detail = b.detail('New')
    assert detail['alerts'][0]['notification']['Threshold'] == 90
    assert detail['alerts'][0]['subscribers'] == alert['subscribers']
    b.alert({'name':'New', 'action':'delete', 'notification':changed})
    assert b.detail('New')['alerts'] == []
    with pytest.raises(aws_budgets.BudgetError, match="SNS topic in this account"):
        b.alert(dict(alert, subscribers=[{'Address':'arn:aws:sns:us-east-1:000000000000:alerts', 'SubscriptionType':'SNS'}]))
    assert b.detail('New')['alerts'] == []


def test_native_routes_manage_account_budget(server, monkeypatch):
    b = api()
    monkeypatch.setenv("COSTLENS_BACKEND", "cloud")
    monkeypatch.setenv("COSTLENS_AWS_WRITES", "true")
    monkeypatch.setattr(aws_budgets, "backend", lambda:b)
    assert call(server, "GET", "/api/budgets")[1]["source"] == "aws_budgets"
    detail = call(server, "GET", "/api/budgets/detail?name=Existing")[1]
    assert call(server, "POST", "/api/budgets/update", {"name":"Existing","amount":"65","revision":detail["revision"]})[0] == 200
    current = call(server, "GET", "/api/budgets/detail?name=Existing")[1]
    assert call(server, "DELETE", "/api/budgets/aws", {"name":"Existing","revision":current["revision"],"confirmation":"Existing"})[0] == 200
    assert b.summary()["budgets"] == []


def test_native_aws_writes_are_blocked_by_default(server, monkeypatch):
    from tests.test_aws_anomalies import AWS
    from costlens import aws_anomalies
    b = api()
    monkeypatch.setenv("COSTLENS_BACKEND", "cloud")
    monkeypatch.delenv("COSTLENS_AWS_WRITES", raising=False)
    monkeypatch.setattr(aws_budgets, "backend", lambda: b)
    monkeypatch.setattr(aws_anomalies, "backend", lambda: aws_anomalies.AWSAnomalies(AWS(), ACCOUNT))
    summary = call(server, "GET", "/api/budgets")[1]
    assert summary["read_only"] is True
    before = copy.deepcopy(b.client.budgets)
    detail = call(server, "GET", "/api/budgets/detail?name=Existing")[1]
    for method, path, body in [("POST", "/api/budgets/create", {"name": "x"}),
                               ("POST", "/api/budgets/update", {"name": "Existing", "amount": "65", "revision": detail["revision"]}),
                               ("POST", "/api/budgets/alerts", {"name": "Existing"}),
                               ("DELETE", "/api/budgets/aws", {"name": "Existing", "revision": detail["revision"], "confirmation": "Existing"}),
                               ("POST", "/api/anomalies/monitors", {"name": "m"}),
                               ("POST", "/api/anomalies/subscriptions", {"name": "s"}),
                               ("POST", "/api/anomalies/feedback", {"id": "a", "feedback": "NO"})]:
        status, result, _ = call(server, method, path, body)
        assert status == 403 and "Read-only" in result["error"], path
    assert b.client.budgets == before
    assert call(server, "GET", "/api/anomalies?days=7")[1]["read_only"] is True
