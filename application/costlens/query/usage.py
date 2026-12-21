"""How much each remembered resource is used, read from CloudWatch with the read-only role. Nothing is exported or switched on: these are
the metrics AWS records by default. One value per metric over the last days, read in batches of 500, which costs about $0.01 per
1,000 metrics. No data for a count (calls, messages, requests) means it was not used; no data for an average means nothing ran."""
from __future__ import annotations

import logging
import re
from datetime import datetime, timedelta, timezone

log = logging.getLogger("costlens.usage")
DAYS, BATCH, MAX_RESOURCES = 7, 500, 3000
# kind of resource -> (namespace, metric, dimension, statistic, what it means)
METRICS = {
    "server": [("AWS/EC2", "CPUUtilization", "InstanceId", "Average", "average processor use, %"), ("AWS/EC2", "NetworkIn", "InstanceId", "Sum", "bytes received")],
    "function": [("AWS/Lambda", "Invocations", "FunctionName", "Sum", "calls")],
    "table": [("AWS/DynamoDB", "ConsumedReadCapacityUnits", "TableName", "Sum", "reads"), ("AWS/DynamoDB", "ConsumedWriteCapacityUnits", "TableName", "Sum", "writes")],
    "queue": [("AWS/SQS", "NumberOfMessagesReceived", "QueueName", "Sum", "messages received")],
    "topic": [("AWS/SNS", "NumberOfMessagesPublished", "TopicName", "Sum", "messages published")],
    "load balancer": [("AWS/ApplicationELB", "RequestCount", "LoadBalancer", "Sum", "requests")],
    "NAT gateway": [("AWS/NATGateway", "BytesOutToDestination", "NatGatewayId", "Sum", "bytes sent")],
    "database": [("AWS/RDS", "DatabaseConnections", "DBInstanceIdentifier", "Average", "average connections")],
    "API": [("AWS/ApiGateway", "Count", "ApiId", "Sum", "requests")],
}
COUNTS = {"Sum"}


def dimension(kind: str, end: str) -> str | None:
    """The value CloudWatch names a resource by, from the ID the map keeps; None when it cannot be told."""
    last = re.split(r"[:/]", end)[-1]
    if kind == "server":
        return end if re.fullmatch(r"i-[0-9a-f]{8,17}", end) else None
    if kind == "function":
        return end.split("function:", 1)[1].split(":")[0] if "function:" in end else (end if re.fullmatch(r"[\w-]{1,64}", end) else None)
    if kind == "load balancer":
        m = re.search(r"(app/[\w-]+/[0-9a-f]+)", end)
        return m[1] if m else None
    if kind == "NAT gateway":
        return end if end.startswith("nat-") else None
    if kind == "table":
        return end.split("table/", 1)[1].split("/")[0] if "table/" in end else (end if re.fullmatch(r"[\w.-]{3,255}", end) else None)
    if kind in ("queue", "topic"):
        return last if re.fullmatch(r"[\w.-]{1,256}", last) else None
    if kind == "database":
        return end if re.fullmatch(r"[a-z][a-z0-9-]{0,62}", end) else None
    if kind == "API":
        return end if re.fullmatch(r"[a-z0-9]{10}", end) else None
    return None


def read(clients, account: str, regions: list[str], resources: list[dict], now: datetime | None = None) -> tuple[dict, list[str]]:
    """{resource: {metric: value or None}} over the last DAYS days, and what could not be read. Each resource is asked in every
    mapped Region: the map does not keep a Region per resource, and a Region without it returns no data at no extra cost."""
    now = now or datetime.now(timezone.utc)
    asks = []
    for r in resources[:MAX_RESOURCES]:
        name = dimension(r["kind"], r["resource"])
        for namespace, metric, dim, stat, _ in METRICS.get(r["kind"], []) if name else []:
            asks.append((r["resource"], metric, stat, {"Namespace": namespace, "MetricName": metric, "Dimensions": [{"Name": dim, "Value": name}]}))
    found, unknown = {}, []
    for region in regions:
        try:
            client = clients("cloudwatch", account, region)
        except Exception as exc:  # noqa: BLE001
            unknown.append(f"Could not read usage in {region} ({type(exc).__name__}).")
            continue
        for start in range(0, len(asks), BATCH):
            part = asks[start:start + BATCH]
            queries = [{"Id": f"m{n}", "ReturnData": True, "MetricStat": {"Metric": metric, "Period": DAYS * 86400, "Stat": stat}} for n, (_, _, stat, metric) in enumerate(part)]
            token = None
            try:
                while True:
                    page = client.get_metric_data(MetricDataQueries=queries, StartTime=now - timedelta(days=DAYS), EndTime=now, **({"NextToken": token} if token else {}))
                    for result in page.get("MetricDataResults", []):
                        resource, metric, _, _ = part[int(result["Id"][1:])]
                        values = result.get("Values") or []
                        if values:
                            found.setdefault(resource, {})[metric] = max(found.get(resource, {}).get(metric) or 0, float(sum(values)))
                    token = page.get("NextToken")
                    if not token:
                        break
            except Exception as exc:  # noqa: BLE001 - one Region that cannot be read does not hide the rest
                code = getattr(exc, "response", {}).get("Error", {}).get("Code", "") if isinstance(getattr(exc, "response", None), dict) else type(exc).__name__
                log.warning("usage in %s: %s", region, code)
                unknown.append(f"Could not read usage in {region} ({code}).")
                break
    if unknown or not regions:  # what could not be read is unknown, never "not used"
        return {}, unknown or ["No Region to read usage in."]
    out = {}
    for resource, metric, stat, _ in asks:
        out.setdefault(resource, {})[metric] = found.get(resource, {}).get(metric, 0.0 if stat in COUNTS else None)
    return out, list(dict.fromkeys(unknown))


def idle(values: dict) -> bool:
    """No calls, messages, requests or bytes, and nothing ran, in the whole period."""
    return bool(values) and all(not v for v in values.values())
