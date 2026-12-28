"""AWS Cost Anomaly Detection adapter. AWS owns detection, findings and settings."""
from datetime import datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
from functools import lru_cache
import os
import re
from threading import Lock

_write_lock = Lock()


# Cost Explorer's service names, as Cost Anomaly Detection gives them, and the CUR product code of each
SERVICE_CODES = {
    "AWS Key Management Service": "awskms", "Amazon Elastic Compute Cloud - Compute": "AmazonEC2", "EC2 - Other": "AmazonEC2",
    "Amazon Elastic Block Store": "AmazonEC2", "Amazon Virtual Private Cloud": "AmazonVPC", "Amazon Simple Storage Service": "AmazonS3",
    "Amazon Relational Database Service": "AmazonRDS", "AWS Lambda": "AWSLambda", "AmazonCloudWatch": "AmazonCloudWatch",
    "Amazon CloudWatch": "AmazonCloudWatch", "Amazon Elastic Load Balancing": "AWSELB", "Elastic Load Balancing": "AWSELB",
    "Amazon Elastic Container Service for Kubernetes": "AmazonEKS", "Amazon Elastic Kubernetes Service": "AmazonEKS",
    "Amazon Elastic Container Service": "AmazonECS", "Amazon DynamoDB": "AmazonDynamoDB", "AWS Secrets Manager": "AWSSecretsManager",
    "Amazon Route 53": "AmazonRoute53", "Amazon Bedrock": "AmazonBedrock", "AWS Glue": "AWSGlue", "Amazon Athena": "AmazonAthena",
    "AWS CloudTrail": "AWSCloudTrail", "AWS Config": "AWSConfig", "Amazon API Gateway": "AmazonApiGateway", "AWS WAF": "awswaf",
    "Amazon Simple Queue Service": "AWSQueueService", "Amazon Simple Notification Service": "AmazonSNS",
    "Amazon EC2 Container Registry (ECR)": "AmazonECR", "Amazon Elastic Container Registry": "AmazonECR", "AWS Data Transfer": "AWSDataTransfer",
    "Amazon OpenSearch Service": "AmazonES", "AWS Cost Explorer": "AWSCostExplorer", "Amazon ElastiCache": "AmazonElastiCache",
    "Amazon Elastic File System": "AmazonEFS", "AWS Step Functions": "AWSStepFunctions", "Amazon Kinesis": "AmazonKinesis",
    "Amazon CloudFront": "AmazonCloudFront", "CodeBuild": "CodeBuild", "AWS CodeBuild": "CodeBuild", "Amazon SageMaker": "AmazonSageMaker",
    "Amazon QuickSight": "AmazonQuickSight", "AWS Systems Manager": "AWSSystemsManager", "Amazon GuardDuty": "AmazonGuardDuty",
    "AWS Security Hub": "AWSSecurityHub", "Amazon Inspector": "AmazonInspectorV2", "Amazon Bedrock AgentCore": "AmazonBedrockAgentCore",
    "AWS Backup": "AWSBackup", "Amazon EventBridge": "AWSEvents", "AWS Amplify": "AWSAmplify", "Amazon Cognito": "AmazonCognito",
}


class AnomalyError(ValueError):
    pass


def text(value, label, limit=1024):
    if not isinstance(value, str) or not 0 < len(value.strip()) <= limit:
        raise AnomalyError(f"Enter a valid {label}.")
    return value.strip()


class AWSAnomalies:
    def __init__(self, client, account):
        self.client, self.account = client, account

    def call(self, operation, **kwargs):
        try:
            return getattr(self.client, operation)(**kwargs)
        except Exception as exc:
            error = (getattr(exc, "response", None) or {}).get("Error", {})
            raise AnomalyError("AWS Cost Anomaly Detection: " + error.get("Message", "The request failed. Try refreshing.")) from exc

    def pages(self, operation, key, **kwargs):
        rows = []
        for _ in range(20):
            result = self.call(operation, MaxResults=100, **kwargs)
            rows.extend(result.get(key, []))
            token = result.get("NextPageToken")
            if not token:
                return rows
            kwargs["NextPageToken"] = token
        raise AnomalyError("AWS returned more than 2,000 records. Narrow the date range.")

    def arn(self, value, kind):
        if not isinstance(value, str) or not re.fullmatch(
            rf"arn:aws:ce::{self.account}:{kind}/[a-zA-Z0-9-]+", value):
            raise AnomalyError("Select a resource in this AWS account.")
        return value

    def summary(self, days=30):
        if type(days) is not int or days not in (7, 30, 90):
            raise AnomalyError("Select 7, 30 or 90 days.")
        today = datetime.now(timezone.utc).date()
        interval = {"StartDate": (today-timedelta(days=days-1)).isoformat(), "EndDate": today.isoformat()}
        monitors = self.pages("get_anomaly_monitors", "AnomalyMonitors")
        findings = self.pages("get_anomalies", "Anomalies", DateInterval=interval)
        subscriptions = self.pages("get_anomaly_subscriptions", "AnomalySubscriptions")
        return dict(source="aws_cost_anomaly_detection", account=self.account, interval=interval,
                    monitors=monitors, anomalies=findings, subscriptions=subscriptions,
                    open_count=sum(a.get("Feedback") not in ("NO", "PLANNED_ACTIVITY") for a in findings))

    def monitor(self, data):
        if set(data) - {"name", "mode", "dimension", "key", "values", "arn"}:
            raise AnomalyError("Unsupported monitor fields.")
        name = text(data.get("name"), "monitor name")
        if data.get("arn"):
            arn = self.arn(data["arn"], "anomalymonitor")
            return self.call("update_anomaly_monitor", MonitorArn=arn, MonitorName=name)
        mode, dimension = data.get("mode"), data.get("dimension")
        if mode not in ("DIMENSIONAL", "CUSTOM") or dimension not in ("SERVICE", "LINKED_ACCOUNT", "TAG", "COST_CATEGORY"):
            raise AnomalyError("Select an AWS monitor type and dimension.")
        spec = {"MonitorName": name, "MonitorType": mode}
        if mode == "DIMENSIONAL":
            spec["MonitorDimension"] = dimension
        elif dimension == "SERVICE":
            raise AnomalyError("AWS services use an AWS managed monitor.")
        if dimension in ("TAG", "COST_CATEGORY") or mode == "CUSTOM":
            key = text(data.get("key"), "tag or cost category key") if dimension in ("TAG", "COST_CATEGORY") else "LINKED_ACCOUNT"
            operand = {"Key": key}
            if mode == "CUSTOM":
                values = data.get("values")
                most = 1 if dimension == "COST_CATEGORY" else 10  # AWS: a customer managed cost category monitor watches one value
                if not isinstance(values, list) or not 1 <= len(values) <= most:
                    raise AnomalyError("Select one cost category value." if most == 1 else "Select one to ten monitor values.")
                operand["Values"] = sorted(set(text(v, "monitor value") for v in values))
                if dimension == "LINKED_ACCOUNT" and any(not re.fullmatch(r"\d{12}", v) for v in operand["Values"]):
                    raise AnomalyError("Linked accounts must be 12-digit account IDs.")
            field = {"TAG": "Tags", "COST_CATEGORY": "CostCategories", "LINKED_ACCOUNT": "Dimensions"}[dimension]
            spec["MonitorSpecification"] = {field: operand}
        with _write_lock:
            existing = self.pages("get_anomaly_monitors", "AnomalyMonitors")
            for monitor in existing:
                keys = ("MonitorType", "MonitorDimension", "MonitorSpecification")
                if all(monitor.get(k) == spec.get(k) for k in keys):
                    return {"MonitorArn": monitor["MonitorArn"], "reused": True}
            return self.call("create_anomaly_monitor", AnomalyMonitor=spec)

    def subscription(self, data):
        if set(data) - {"name", "monitors", "frequency", "channel", "recipients", "amount", "percentage", "join", "arn"}:
            raise AnomalyError("Unsupported subscription fields.")
        monitors = data.get("monitors")
        if not isinstance(monitors, list) or not 1 <= len(monitors) <= 100:
            raise AnomalyError("Select at least one monitor.")
        monitors = sorted(set(self.arn(m, "anomalymonitor") for m in monitors))
        available = {m["MonitorArn"] for m in self.pages("get_anomaly_monitors", "AnomalyMonitors")}
        if not set(monitors) <= available:
            raise AnomalyError("A selected monitor no longer exists. Refresh the page.")
        frequency, channel = data.get("frequency"), data.get("channel")
        if frequency not in ("DAILY", "WEEKLY", "IMMEDIATE") or channel not in ("EMAIL", "SNS"):
            raise AnomalyError("Select an AWS alert frequency and delivery channel.")
        if frequency == "IMMEDIATE" and channel != "SNS":
            raise AnomalyError("Immediate alerts require an SNS topic.")
        recipients = data.get("recipients")
        if not isinstance(recipients, list) or not 1 <= len(recipients) <= 10:
            raise AnomalyError("Enter one to ten recipients.")
        addresses = sorted(set(text(r, "recipient", 320) for r in recipients))
        pattern = r"[^\s@]+@[^\s@]+\.[^\s@]+" if channel == "EMAIL" else rf"arn:aws:sns:[a-z0-9-]+:{self.account}:[A-Za-z0-9_-]+"
        if any(not re.fullmatch(pattern, r) for r in addresses):
            raise AnomalyError("Enter valid email addresses or an SNS topic in this account.")
        conditions = []
        for field, dimension in (("amount", "ANOMALY_TOTAL_IMPACT_ABSOLUTE"), ("percentage", "ANOMALY_TOTAL_IMPACT_PERCENTAGE")):
            value = data.get(field, "")
            if value in ("", None):
                continue
            try:
                number = Decimal(str(value))
                if not number.is_finite() or number < 0:
                    raise InvalidOperation
            except InvalidOperation:
                raise AnomalyError("Alert thresholds must be non-negative numbers.")
            conditions.append({"Dimensions": {"Key": dimension, "MatchOptions": ["GREATER_THAN_OR_EQUAL"], "Values": [str(number)]}})
        if not conditions or data.get("join", "Or") not in ("And", "Or"):
            raise AnomalyError("Enter an impact threshold and select AND or OR.")
        spec = dict(SubscriptionName=text(data.get("name"), "subscription name"), MonitorArnList=monitors,
                    Frequency=frequency, Subscribers=[{"Type": channel, "Address": r} for r in addresses],
                    ThresholdExpression=conditions[0] if len(conditions) == 1 else {data.get("join", "Or"): conditions})
        with _write_lock:
            if data.get("arn"):
                return self.call("update_anomaly_subscription", SubscriptionArn=self.arn(data["arn"], "anomalysubscription"), **spec)
            for prior in self.pages("get_anomaly_subscriptions", "AnomalySubscriptions"):
                comparable = {k: prior.get(k) for k in spec}
                comparable["Subscribers"] = sorted([{"Type": r["Type"], "Address": r["Address"]} for r in prior.get("Subscribers", [])], key=lambda r: r["Address"])
                comparable["MonitorArnList"] = sorted(prior.get("MonitorArnList", []))
                if comparable == spec:
                    return {"SubscriptionArn": prior["SubscriptionArn"], "reused": True}
            return self.call("create_anomaly_subscription", AnomalySubscription=spec)

    def detail(self, anomaly_id):
        """One finding of the last 90 days, with its monitor and AWS's root causes, as text for the agent's root-cause analysis, and the
        bill query that starts it (the anomaly's days against the days before, by usage type). Amounts are AWS's own, in US dollars."""
        anomaly_id = text(anomaly_id, "anomaly ID", 200)
        today = datetime.now(timezone.utc).date()
        interval = {"StartDate": (today-timedelta(days=89)).isoformat(), "EndDate": today.isoformat()}
        found = next((a for a in self.pages("get_anomalies", "Anomalies", DateInterval=interval) if a.get("AnomalyId") == anomaly_id), None)
        if not found:
            raise AnomalyError("That anomaly is not among the last 90 days' findings. Refresh the page.")
        monitor = next((m for m in self.pages("get_anomaly_monitors", "AnomalyMonitors") if m.get("MonitorArn") == found.get("MonitorArn")), {})
        usd = lambda value: f"${Decimal(str(value)):,.2f}" if value not in (None, "") else "unknown"  # noqa: E731
        impact = found.get("Impact") or {}
        spec = monitor.get("MonitorSpecification")
        lines = [f"Cloud: AWS. Anomaly id {anomaly_id}, found by AWS Cost Anomaly Detection.",
                 f"Monitor: {monitor.get('MonitorName', 'unknown')} ({'AWS managed' if monitor.get('MonitorType') == 'DIMENSIONAL' else 'customer managed'}"
                 + (f", by {monitor['MonitorDimension'].lower().replace('_', ' ')}" if monitor.get("MonitorDimension") else "") + ")"
                 + (f"; it watches {spec}" if spec else "") + ".",
                 f"What rose: {found.get('DimensionValue') or 'the monitored spend'}.",
                 f"Dates: {str(found.get('AnomalyStartDate', ''))[:10]} to {str(found.get('AnomalyEndDate', ''))[:10] or 'still going'}.",
                 f"Impact: {usd(impact.get('TotalImpact'))} above expected"
                 + (f" ({impact['TotalImpactPercentage']}% more)" if impact.get("TotalImpactPercentage") is not None else "")
                 + f"; actual {usd(impact.get('TotalActualSpend'))} against expected {usd(impact.get('TotalExpectedSpend'))}; largest day {usd(impact.get('MaxImpact'))} above.",
                 f"Anomaly score: current {((found.get('AnomalyScore') or {}).get('CurrentScore'))}, highest {((found.get('AnomalyScore') or {}).get('MaxScore'))}.",
                 "AWS's root causes, largest first:"]
        causes = sorted(found.get("RootCauses") or [], key=lambda c: -float((c.get("Impact") or {}).get("Contribution") or 0))
        for c in causes[:10]:
            parts = [f"{k} {c[key]}" for k, key in (("service", "Service"), ("account", "LinkedAccount"), ("account name", "LinkedAccountName"),
                                                     ("region", "Region"), ("usage type", "UsageType")) if c.get(key)]
            lines.append("- " + ", ".join(parts) + (f": {usd(c['Impact']['Contribution'])} of the rise" if (c.get("Impact") or {}).get("Contribution") is not None else ""))
        if not causes:
            lines.append("- AWS gave none.")
        lines.append(f"Feedback given: {found.get('Feedback') or 'none'}.")
        # Cost Anomaly Detection names services as Cost Explorer does; the bill's service dimension holds the product code
        named = [found.get("DimensionValue"), *(c.get("Service") for c in causes)]
        codes = sorted({SERVICE_CODES[n] for n in named if n in SERVICE_CODES})
        accounts = sorted({c["LinkedAccount"] for c in causes if c.get("LinkedAccount")})
        first = str(found.get("AnomalyStartDate", ""))[:10]
        last = str(found.get("AnomalyEndDate") or "")[:10] or today.isoformat()
        from .azure_anomalies import breakdown
        query = breakdown(first, last, {"service": codes, "account": accounts}, "usage_type" if codes else "service")
        lines.append("In the bill, the service dimension holds AWS product codes"
                     + (f": here {', '.join(codes)}." if codes else "; find the code with query_costs grouped by service."))
        return "\n".join(lines)[:6000], query

    def feedback(self, data):
        if set(data) != {"id", "feedback"} or data["feedback"] not in ("YES", "NO", "PLANNED_ACTIVITY"):
            raise AnomalyError("Select an AWS feedback option.")
        return self.call("provide_anomaly_feedback", AnomalyId=text(data["id"], "anomaly ID"), Feedback=data["feedback"])


@lru_cache(maxsize=1)
def backend():
    import boto3
    from botocore.config import Config
    arn = os.environ.get("COSTLENS_AGENTCORE_RUNTIME_ARN", "")
    match = re.fullmatch(r"arn:aws:bedrock-agentcore:[a-z0-9-]+:(\d{12}):runtime/[\w-]+", arn)
    from . import cloud_app
    if not match and cloud_app.local_runtime():
        try:
            scope = cloud_app.local_backend().scope
        except Exception as exc:
            raise AnomalyError("The AWS account is not configured.") from exc
        arn = f"arn:aws:bedrock-agentcore:{scope.region}:{scope.account_id}:runtime/local"
        match = re.fullmatch(r"arn:aws:bedrock-agentcore:[a-z0-9-]+:(\d{12}):runtime/[\w-]+", arn)
    if not match:
        raise AnomalyError("The AWS account is not configured.")
    config = Config(connect_timeout=10, read_timeout=30, retries={"total_max_attempts": 1})
    session = boto3.Session(profile_name=os.environ.get("COSTLENS_AWS_PROFILE") or None)
    from . import customer
    try:
        account = customer.client("sts", arn.split(":")[3], config, session).get_caller_identity()["Account"]
    except Exception as exc:
        raise AnomalyError("AWS account verification failed. Refresh to retry.") from exc
    expected = customer.billed(match[1])
    if account != expected:
        raise AnomalyError("The AWS credentials do not match the configured account.")
    return AWSAnomalies(customer.Fresh("ce", "us-east-1", config, session), expected)
