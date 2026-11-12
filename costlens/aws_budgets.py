"""Native AWS Budgets management and Cost Explorer forecasts."""
import copy
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
from functools import lru_cache
import hashlib
import json
import os
import re
from threading import Lock

from .aws_anomalies import backend as anomaly_backend, text
from .budget_settings import apply_settings, writable

_lock = Lock()
METRICS = {"UnblendedCost": "UNBLENDED_COST", "AmortizedCost": "AMORTIZED_COST",
           "NetUnblendedCost": "NET_UNBLENDED_COST", "NetAmortizedCost": "NET_AMORTIZED_COST",
           "BlendedCost": "BLENDED_COST", "UsageQuantity": "USAGE_QUANTITY"}
READONLY = {"CalculatedSpend", "LastUpdatedTime", "HealthStatus"}


class BudgetError(ValueError):
    pass


def amount(value):
    try:
        number = Decimal(str(value))
        if not number.is_finite() or number < 0 or number > Decimal("1000000000000"):
            raise InvalidOperation
        return str(number)
    except InvalidOperation:
        raise BudgetError("Enter a non-negative amount up to one trillion.")


def name(value):
    value = text(value, "budget name", 100)
    if ":" in value or "\\" in value or "/action/" in value:
        raise BudgetError("The budget name contains characters AWS does not allow.")
    return value


def editable(budget):
    return writable(budget)


def revision(budget):
    spec = editable(budget)
    if spec.get('AutoAdjustData'):
        spec.get('BudgetLimit', {}).pop('Amount', None)
    return digest(spec)


def digest(value):
    return hashlib.sha256(json.dumps(value, default=str, sort_keys=True).encode()).hexdigest()


def subscriber(data, account):
    if not isinstance(data, dict) or set(data) != {'Address', 'SubscriptionType'}:
        raise BudgetError('Invalid subscriber.')
    address = text(data['Address'], 'subscriber address', 320)
    typ = data['SubscriptionType']
    pattern = r'[^\s@]+@[^\s@]+\.[^\s@]+' if typ == 'EMAIL' else rf'arn:aws:sns:[a-z0-9-]+:{account}:[\w-]+' if typ == 'SNS' else r'(?!)'
    if not re.fullmatch(pattern, address):
        raise BudgetError('Enter a valid email or an SNS topic in this account.')
    return {'Address': address, 'SubscriptionType': typ}


def subscriber_revision(spec, subscribers):
    return digest({'notification': notification(spec), 'subscribers': sorted(subscribers, key=lambda s: (s['SubscriptionType'], s['Address']))})


def filters(data):
    if not isinstance(data, dict) or set(data) - {"SERVICE", "LINKED_ACCOUNT", "REGION", "USAGE_TYPE"}:
        raise BudgetError("Unsupported scope dimension.")
    parts = []
    for key, values in data.items():
        if not isinstance(values, list) or len(values) > 20:
            raise BudgetError("Use up to 20 values per scope dimension.")
        if values:
            cleaned = sorted(set(text(v, "scope value", 256) for v in values))
            parts.append({"Dimensions": {"Key": key, "Values": cleaned}})
    return {} if not parts else parts[0] if len(parts) == 1 else {"And": parts}


def notification(data):
    if not isinstance(data, dict) or set(data) != {"NotificationType", "ComparisonOperator", "Threshold", "ThresholdType"}:
        raise BudgetError("Specify the notification type, comparison, threshold and threshold unit.")
    if data["NotificationType"] not in ("ACTUAL", "FORECASTED") or data["ComparisonOperator"] not in ("GREATER_THAN", "LESS_THAN", "EQUAL_TO") or data["ThresholdType"] not in ("PERCENTAGE", "ABSOLUTE_VALUE"):
        raise BudgetError("Select valid AWS notification settings.")
    return {**data, "Threshold": float(amount(data["Threshold"]))}


class AWSBudgets:
    def __init__(self, client, ce, account):
        self.client, self.ce, self.account = client, ce, account

    def call(self, operation, **kwargs):
        try:
            return getattr(self.client, operation)(AccountId=self.account, **kwargs)
        except Exception as exc:
            message = (getattr(exc, "response", None) or {}).get("Error", {}).get("Message", "AWS Budgets could not complete the request. Refresh to retry.")
            raise BudgetError(message) from exc

    def pages(self, operation, key, **kwargs):
        rows = []
        for _ in range(20):
            result = self.call(operation, MaxResults=100, **kwargs)
            rows.extend(result.get(key, []))
            if not result.get("NextToken"):
                return rows
            kwargs["NextToken"] = result["NextToken"]
        raise BudgetError("More than 2,000 records returned. Use the AWS console for this account.")

    def summary(self):
        budgets = self.pages("describe_budgets", "Budgets")
        return {"source": "aws_budgets", "synthetic": False, "account": self.account,
                "today": datetime.now(timezone.utc).date().isoformat(),
                "budgets": [{"budget": b, "revision": revision(b)} for b in budgets]}

    def detail(self, budget_name):
        budget_name = name(budget_name)
        b = self.call("describe_budget", BudgetName=budget_name)["Budget"]
        alerts = []
        for n in self.pages("describe_notifications_for_budget", "Notifications", BudgetName=budget_name):
            spec = {k: n[k] for k in ("NotificationType", "ComparisonOperator", "Threshold", "ThresholdType")}
            subscribers = self.pages("describe_subscribers_for_notification", "Subscribers", BudgetName=budget_name, Notification=spec)
            alerts.append({"notification": spec, "state": n.get("NotificationState"), "subscribers": subscribers,
                           "revision": subscriber_revision(spec, subscribers)})
        return {"budget": b, "revision": revision(b), "alerts": alerts}

    def create(self, data):
        if set(data) == {'name', 'settings'}:
            b = apply_settings({'BudgetName': name(data['name'])}, data['settings'], self.account, creating=True)
            return self.create_spec(b)
        if set(data) != {"name", "type", "period", "amount", "unit", "metric", "filters"}:
            raise BudgetError("Invalid budget fields.")
        kind, metric = data["type"], data["metric"]
        if kind not in ("COST", "USAGE") or data["period"] not in ("DAILY", "MONTHLY", "QUARTERLY", "ANNUALLY") or metric not in METRICS:
            raise BudgetError("Select a supported budget type, period and metric.")
        if (kind == "USAGE") != (metric == "UsageQuantity"):
            raise BudgetError("Select a matching cost or usage metric.")
        scope = filters(data["filters"])
        if kind == "USAGE" and len(data["filters"].get("USAGE_TYPE", [])) != 1:
            raise BudgetError("Choose one usage type so the usage budget has a consistent unit.")
        b = {"BudgetName": name(data["name"]), "BudgetType": kind, "TimeUnit": data["period"],
             "BudgetLimit": {"Amount": amount(data["amount"]), "Unit": "USD" if kind == "COST" else text(data["unit"], "usage unit", 30)},
             "Metrics": [metric]}
        if scope:
            b["FilterExpression"] = scope
        return self.create_spec(b)

    def create_spec(self, b):
        with _lock:
            for existing in self.pages("describe_budgets", "Budgets"):
                if existing["BudgetName"] == b["BudgetName"]:
                    if all(existing.get(k) == v for k, v in b.items()):
                        return {"saved": b["BudgetName"], "reused": True}
                    raise BudgetError("That budget name already exists. Open it to edit its settings.")
            self.call("create_budget", Budget=b)
        return {"saved": b["BudgetName"]}

    def update(self, data):
        if set(data) != {"name", "amount", "revision"}:
            raise BudgetError("Supply the budget name, amount and current revision.")
        with _lock:
            b = self.call("describe_budget", BudgetName=name(data["name"]))["Budget"]
            if revision(b) != data["revision"]:
                raise BudgetError("The budget changed in AWS. Refresh before saving.")
            if b.get("AutoAdjustData") or b.get("PlannedBudgetLimits") or b["BudgetType"] not in ("COST", "USAGE"):
                raise BudgetError("Use Advanced settings to change this budget's limit method.")
            spec = copy.deepcopy(editable(b))
            spec["BudgetLimit"]["Amount"] = amount(data["amount"])
            self.call("update_budget", NewBudget=spec)
        return {"saved": b["BudgetName"]}

    def settings(self, data):
        if set(data) != {'name', 'revision', 'settings'}:
            raise BudgetError('Supply the budget name, current revision and settings.')
        with _lock:
            b = self.call('describe_budget', BudgetName=name(data['name']))['Budget']
            if revision(b) != data['revision']:
                raise BudgetError('The budget changed in AWS. Refresh before saving.')
            spec = apply_settings(b, data['settings'], self.account)
            self.call('update_budget', NewBudget=spec)
        return {'saved': b['BudgetName']}

    def subscribers(self, data):
        required = {'name', 'action', 'notification', 'revision', 'subscriber'}
        if not required <= set(data) or set(data) - required - {'old'}:
            raise BudgetError('Supply the alert, current revision and recipient.')
        budget_name, n = name(data['name']), notification(data['notification'])
        value = subscriber(data['subscriber'], self.account)
        action = data['action']
        with _lock:
            current = next((a for a in self.detail(budget_name)['alerts'] if a['notification'] == n), None)
            if not current or current['revision'] != data['revision']:
                raise BudgetError('The alert or recipients changed in AWS. Refresh before saving.')
            recipients = current['subscribers']
            args = {'BudgetName': budget_name, 'Notification': n}
            if action == 'create':
                if value in recipients:
                    return {'saved': budget_name, 'reused': True}
                remaining = recipients + [value]
            elif action in ('update', 'delete'):
                old = subscriber(data.get('old'), self.account) if action == 'update' else value
                if old not in recipients:
                    raise BudgetError('That recipient is no longer subscribed. Refresh the alert.')
                remaining = [s for s in recipients if s != old] + ([value] if action == 'update' else [])
                if len(remaining) != len({(s['SubscriptionType'], s['Address']) for s in remaining}):
                    raise BudgetError('That recipient already exists.')
            else:
                raise BudgetError('Select a valid recipient action.')
            if not remaining:
                raise BudgetError('Keep at least one recipient, or remove the alert instead.')
            if sum(s['SubscriptionType'] == 'EMAIL' for s in remaining) > 10 or sum(s['SubscriptionType'] == 'SNS' for s in remaining) > 1:
                raise BudgetError('AWS supports 10 emails and one SNS topic per alert.')
            if action == 'update':
                self.call('update_subscriber', OldSubscriber=old, NewSubscriber=value, **args)
            else:
                self.call('create_subscriber' if action == 'create' else 'delete_subscriber', Subscriber=value, **args)
        return {'saved': budget_name}

    def delete(self, data):
        if set(data) != {"name", "revision", "confirmation"} or data["confirmation"] != data["name"]:
            raise BudgetError("Confirm deletion by entering the budget name.")
        with _lock:
            b = self.call("describe_budget", BudgetName=name(data["name"]))["Budget"]
            if revision(b) != data["revision"]:
                raise BudgetError("The budget changed in AWS. Refresh before deleting.")
            self.call("delete_budget", BudgetName=b["BudgetName"])
        return {"deleted": b["BudgetName"]}

    def alert(self, data):
        if set(data) - {"name", "action", "notification", "old", "subscribers"}:
            raise BudgetError("Invalid alert fields.")
        budget_name, action = name(data.get("name")), data.get("action")
        n = notification(data.get("notification"))
        args = {"BudgetName": budget_name}
        with _lock:
            if action == "create":
                subscribers = data.get("subscribers")
                if not isinstance(subscribers, list) or not 1 <= len(subscribers) <= 11:
                    raise BudgetError("Enter up to 10 email addresses and one SNS topic.")
                clean = []
                for s in subscribers:
                    entry = subscriber(s, self.account)
                    if entry not in clean:
                        clean.append(entry)
                if sum(s["SubscriptionType"] == "EMAIL" for s in clean) > 10 or sum(s["SubscriptionType"] == "SNS" for s in clean) > 1:
                    raise BudgetError("AWS supports 10 emails and one SNS topic per alert.")
                for a in self.detail(budget_name)["alerts"]:
                    if a["notification"] == n:
                        if sorted(a["subscribers"], key=lambda s: s["Address"]) == sorted(clean, key=lambda s: s["Address"]):
                            return {"saved": budget_name, "reused": True}
                        raise BudgetError("This alert already exists with different recipients. Review it before replacing.")
                self.call("create_notification", Notification=n, Subscribers=clean, **args)
            elif action == "update":
                self.call("update_notification", OldNotification=notification(data.get("old")), NewNotification=n, **args)
            elif action == "delete":
                self.call("delete_notification", Notification=n, **args)
            else:
                raise BudgetError("Select a valid alert action.")
        return {"saved": budget_name}

    def forecast(self, data):
        if set(data) != {"end", "metric", "granularity", "confidence", "filters"}:
            raise BudgetError("Invalid forecast fields.")
        metric = data["metric"]
        if metric not in METRICS or data["granularity"] not in ("DAILY", "MONTHLY") or type(data["confidence"]) is not int or not 51 <= data["confidence"] <= 99:
            raise BudgetError("Select a metric, granularity and confidence between 51 and 99.")
        today = datetime.now(timezone.utc).date()
        try:
            end = date.fromisoformat(data["end"])
        except (ValueError, TypeError):
            raise BudgetError("Select a forecast end date.")
        if not today < end <= today + timedelta(days=365):
            raise BudgetError("Choose an end date within the next year.")
        if data["granularity"] == "DAILY" and end > today + timedelta(days=90):
            raise BudgetError("Daily forecasts support up to 90 days.")
        scope = filters(data["filters"])
        if metric == "UsageQuantity" and len(data["filters"].get("USAGE_TYPE", [])) != 1:
            raise BudgetError("Choose one usage type for a consistent forecast unit.")
        args = {"TimePeriod": {"Start": today.isoformat(), "End": end.isoformat()}, "Metric": METRICS[metric],
                "Granularity": data["granularity"], "PredictionIntervalLevel": data["confidence"]}
        if scope:
            args["Filter"] = scope
        try:
            operation = self.ce.get_usage_forecast if metric == "UsageQuantity" else self.ce.get_cost_forecast
            result = operation(**args)
        except Exception as exc:
            error = (getattr(exc, "response", None) or {}).get("Error", {})
            if error.get("Code") == "DataUnavailableException":
                return {"status": "unavailable", "reason": error.get("Message", "AWS has insufficient history for this forecast."), "request": args}
            raise BudgetError(error.get("Message", "AWS Cost Explorer forecast request failed.")) from exc
        result.pop("ResponseMetadata", None)
        return {"status": "ok", "source": "aws_cost_explorer", "request": args, **result}


@lru_cache(maxsize=1)
def backend():
    import boto3
    from botocore.config import Config
    verified = anomaly_backend()
    session = boto3.Session(profile_name=os.environ.get("COSTLENS_AWS_PROFILE") or None)
    return AWSBudgets(session.client("budgets", region_name="us-east-1",
                     config=Config(connect_timeout=10, read_timeout=30, retries={"total_max_attempts": 1})),
                     verified.client, verified.account)
