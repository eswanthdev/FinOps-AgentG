"""Usage facts for written policies: how busy a resource was over the last N days, read from CloudWatch.

A usage fact is written <name>_<N>d for any N from 1 to 90: cpu_average_percent_14d, invocations_30d. Only the facts that a saved
policy compares are read, one figure per day, so a policy about 30 days and one about 7 days share one read.

What is not known is left out, and a comparison with a missing fact counts as unknown, never as compliant:
- a resource younger than the period asked about has no figure for that period;
- an average or a maximum with no measurement (a server that was stopped all the time) has no figure;
- a count (invocations, requests, bytes) with no measurement is zero, because AWS records these only when something happens.
"""
from __future__ import annotations

import re
from datetime import datetime, timedelta, timezone

MAX_DAYS, BATCH, MAX_PAGES, MB = 90, 500, 20, 1024 ** 2
_FIELD = re.compile(r"([a-z][a-z0-9_]*?)_(\d{1,2})d")


def _balancer(row: dict) -> str | None:
    """CloudWatch names an Application Load Balancer by the end of its ARN. Other kinds have no request count."""
    arn = str(row.get("resource_id") or "")
    return arn.split("loadbalancer/", 1)[1] if row.get("load_balancer_type") == "application" and "loadbalancer/" in arn else None


# kind -> where CloudWatch keeps its figures, the fact that tells its age, and each usage fact: (metric, how days are combined, divide by).
KINDS = {
    "ec2": dict(namespace="AWS/EC2", dimension="InstanceId", age="launch_time_age_days", facts={
        "cpu_average_percent": ("CPUUtilization", "Average", 1), "cpu_max_percent": ("CPUUtilization", "Maximum", 1),
        "network_in_mb": ("NetworkIn", "Sum", MB), "network_out_mb": ("NetworkOut", "Sum", MB)}),
    "rds": dict(namespace="AWS/RDS", dimension="DBInstanceIdentifier", age="instance_create_time_age_days", facts={
        "cpu_average_percent": ("CPUUtilization", "Average", 1), "cpu_max_percent": ("CPUUtilization", "Maximum", 1),
        "connections_average": ("DatabaseConnections", "Average", 1), "connections_max": ("DatabaseConnections", "Maximum", 1)}),
    "lambda": dict(namespace="AWS/Lambda", dimension="FunctionName", age="last_modified_age_days", facts={
        "invocations": ("Invocations", "Sum", 1), "errors": ("Errors", "Sum", 1)}),
    "nat_gateway": dict(namespace="AWS/NATGateway", dimension="NatGatewayId", age="create_time_age_days", facts={
        "data_out_mb": ("BytesOutToDestination", "Sum", MB), "connections_max": ("ActiveConnectionCount", "Maximum", 1)}),
    "dynamodb": dict(namespace="AWS/DynamoDB", dimension="TableName", age="creation_date_time_age_days", facts={
        "read_units": ("ConsumedReadCapacityUnits", "Sum", 1), "write_units": ("ConsumedWriteCapacityUnits", "Sum", 1)}),
    "ebs": dict(namespace="AWS/EBS", dimension="VolumeId", age="create_time_age_days", facts={
        "read_operations": ("VolumeReadOps", "Sum", 1), "write_operations": ("VolumeWriteOps", "Sum", 1)}),
    "elb": dict(namespace="AWS/ApplicationELB", dimension="LoadBalancer", age="created_time_age_days", value=_balancer, facts={
        "requests": ("RequestCount", "Sum", 1)}),
}
GUIDE = {
    "ec2": "cpu_average_percent, cpu_max_percent, network_in_mb, network_out_mb",
    "rds": "cpu_average_percent, cpu_max_percent, connections_average, connections_max (0 means nobody connected)",
    "lambda": "invocations (0 means it never ran), errors",
    "nat_gateway": "data_out_mb, connections_max",
    "dynamodb": "read_units, write_units (0 for both means the table was not used)",
    "ebs": "read_operations, write_operations (0 for both means the disk was not used)",
    "elb": "requests (Application Load Balancers only)",
}


def wanted(kind: str, fields) -> dict[str, set[int]]:
    """The usage facts of this kind among the fields a policy compares: {fact: the periods asked about, in days}."""
    asked: dict[str, set[int]] = {}
    for field in fields or ():
        found = _FIELD.fullmatch(field)
        if found and kind in KINDS and found[1] in KINDS[kind]["facts"] and 1 <= int(found[2]) <= MAX_DAYS:
            asked.setdefault(found[1], set()).add(int(found[2]))
    return asked


def _aware(moment: datetime) -> datetime:
    return moment if moment.tzinfo else moment.replace(tzinfo=timezone.utc)


def attach(client, kind: str, rows: list[dict], fields, now: datetime | None = None) -> list[str]:
    """Adds to each row the usage facts the policies ask for. `client` gives the CloudWatch client. Returns what could not be read."""
    asked = wanted(kind, fields)
    if not asked or not rows:
        return []
    spec = KINDS[kind]
    end = (now or datetime.now(timezone.utc)).replace(minute=0, second=0, microsecond=0)
    start = end - timedelta(days=max(n for days in asked.values() for n in days))
    queries, owner = [], {}
    for row in rows:
        name = spec["value"](row) if "value" in spec else row.get("resource_id")
        if not name:
            continue
        for fact in sorted(asked):
            metric, statistic, _ = spec["facts"][fact]
            owner[f"q{len(queries)}"] = (row, fact)
            queries.append({"Id": f"q{len(queries)}", "ReturnData": True, "MetricStat": {"Period": 86400, "Stat": statistic, "Metric": {
                "Namespace": spec["namespace"], "MetricName": metric, "Dimensions": [{"Name": spec["dimension"], "Value": str(name)}]}}})
    if not queries:
        return []
    points, failed = {}, set()
    try:
        cloudwatch = client()
        for at in range(0, len(queries), BATCH):
            token = None
            for _ in range(MAX_PAGES):
                page = cloudwatch.get_metric_data(MetricDataQueries=queries[at:at + BATCH], StartTime=start, EndTime=end, **({"NextToken": token} if token else {}))
                for result in page.get("MetricDataResults") or []:
                    if result.get("StatusCode") in ("InternalError", "Forbidden"):
                        failed.add(result["Id"])
                    points.setdefault(result["Id"], []).extend(zip(result.get("Timestamps") or [], result.get("Values") or []))
                token = page.get("NextToken")
                if not token:
                    break
            else:
                failed.update(q["Id"] for q in queries[at:at + BATCH])
    except Exception as exc:  # noqa: BLE001 - without the figures the facts are left out, which a policy counts as unknown
        return [f"Usage figures from CloudWatch could not be read ({type(exc).__name__})."]
    for query, (row, fact) in owner.items():
        if query in failed:
            continue
        _, statistic, divide = spec["facts"][fact]
        age = row.get(spec["age"])
        for days in asked[fact]:
            if isinstance(age, (int, float)) and not isinstance(age, bool) and age < days:
                continue
            values = [value for at, value in points.get(query, []) if _aware(at) >= end - timedelta(days=days)]
            if statistic == "Sum":
                row[f"{fact}_{days}d"] = round(sum(values) / divide, 3)
            elif values:
                row[f"{fact}_{days}d"] = round(max(values) if statistic == "Maximum" else sum(values) / len(values), 3)
    return ["Usage figures of some resources could not be read from CloudWatch."] if failed else []


def guide() -> str:
    """For the model: the usage facts, and how a period is written."""
    return ("\nUsage over the last N days is written <name>_<N>d, for any N from 1 to 90: cpu_max_percent_14d, invocations_30d. "
            "Use the period the user gives; when the user gives none, use 14 days. The usage facts are:\n"
            + "\n".join(f"{kind}: {facts}" for kind, facts in GUIDE.items())
            + "\nebs (disks) and elb (load balancers) are read live too, with every attribute AWS returns and <name>_age_days for dates.")
