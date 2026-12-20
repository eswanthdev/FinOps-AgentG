"""What a written policy can check: one row of facts per resource, read live and read-only from AWS.

Each kind of resource is one AWS list call. Every plain value AWS returns for a resource becomes a fact under its AWS name in
snake_case (InstanceType -> instance_type), so a policy can use what AWS itself says about the resource without a line of code per
field. A few facts are worked out here because people ask for them and AWS does not give them directly, such as how long a server has
been stopped. A fact that cannot be read is left out: a comparison with a missing fact counts as unknown, never as compliant.
"""
from __future__ import annotations

import re
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone

MAX_ROWS, MAX_PAGES, MAX_BUCKETS = 5000, 50, 200
# kind -> the AWS client, the list call, where the resources are in the answer, and the field that names one resource.
KINDS = {
    "ec2": dict(api="ec2", call="describe_instances", key="Reservations", inside="Instances", id="InstanceId", what="servers (EC2 instances)"),
    "snapshot": dict(api="ec2", call="describe_snapshots", key="Snapshots", id="SnapshotId", arguments={"OwnerIds": ["self"]}, what="disk snapshots"),
    "public_ip": dict(api="ec2", call="describe_addresses", key="Addresses", id="AllocationId", paged=False, what="fixed public IP addresses"),
    "nat_gateway": dict(api="ec2", call="describe_nat_gateways", key="NatGateways", id="NatGatewayId", what="NAT gateways"),
    "rds": dict(api="rds", call="describe_db_instances", key="DBInstances", id="DBInstanceIdentifier", tokens=("Marker", "Marker"), what="databases (RDS instances)"),
    "lambda": dict(api="lambda", call="list_functions", key="Functions", id="FunctionName", tokens=("Marker", "NextMarker"), what="Lambda functions"),
    "s3": dict(api="s3", call="list_buckets", key="Buckets", id="Name", paged=False, once=True, what="S3 buckets"),
    "dynamodb": dict(api="dynamodb", call="list_tables", key="TableNames", id="TableName", tokens=("ExclusiveStartTableName", "LastEvaluatedTableName"), what="DynamoDB tables"),
}
# The facts worked out here, and the AWS facts people ask for most. The model is told these; any other AWS attribute works too.
GUIDE = {
    "ec2": "state (running, stopped), stopped_days (days since it was stopped; missing while it runs), instance_type, instance_family (t3, m5), instance_size (large), launch_time_age_days, architecture, platform_details, public_ip_address, monitoring_state",
    "snapshot": "start_time_age_days (its age in days), volume_size (GiB), storage_tier, encrypted, volume_id, state",
    "public_ip": "associated (true when it is attached to something), public_ip, domain",
    "nat_gateway": "state, create_time_age_days, connectivity_type, subnet_id",
    "rds": "engine, engine_version, db_instance_class, instance_family (t3, m5), instance_size, db_instance_status, multi_az, storage_type, allocated_storage (GiB), storage_encrypted, publicly_accessible, backup_retention_period, deletion_protection, instance_create_time_age_days",
    "lambda": "runtime, memory_size (MB), timeout (seconds), architecture (x86_64 or arm64), code_size, package_type, last_modified_age_days",
    "dynamodb": "billing_mode (PAY_PER_REQUEST or PROVISIONED), table_class (STANDARD or STANDARD_INFREQUENT_ACCESS), point_in_time_recovery (Enabled or Disabled), deletion_protection_enabled, item_count, table_size_bytes, provisioned_throughput_read_capacity_units, provisioned_throughput_write_capacity_units, creation_date_time_age_days",
    "s3": "versioning (Enabled, Suspended or Off), lifecycle_rule_count, noncurrent_version_storage_percent (share of the stored bytes held by old versions), storage_gib, creation_date_age_days",
}
INLINE_TAGS = {"ec2", "ebs", "snapshot", "public_ip", "nat_gateway", "rds"}  # their list call gives the tags, so a tag that is not there is known to be missing
TAGGED = INLINE_TAGS | {"dynamodb"}  # a table's tags are read with one more call
_SNAKE = re.compile(r"(?<=[a-z0-9])(?=[A-Z])|(?<=[A-Z])(?=[A-Z][a-z])")
_STOPPED = re.compile(r"\((\d{4}-\d\d-\d\d \d\d:\d\d:\d\d) GMT\)")


def snake(name: str) -> str:
    return re.sub(r"[^a-z0-9]+", "_", _SNAKE.sub("_", name).lower()).strip("_")


def flatten(item: dict, now: datetime) -> dict:
    """The plain facts of one resource. Dates also give their age in days; lists give their count; tags give tag_<key>."""
    row = {}
    for key, value in item.items():
        name = snake(key)
        if key in ("Tags", "TagSet", "TagList") and isinstance(value, list):
            for tag in value:
                if isinstance(tag, dict) and isinstance(tag.get("Key"), str):
                    row["tag_" + snake(tag["Key"])] = str(tag.get("Value") or "")
        elif isinstance(value, bool) or isinstance(value, (int, float, str)):
            row[name] = value
        elif isinstance(value, datetime):
            row[name] = value.isoformat()
            row[name + "_age_days"] = round((now - (value if value.tzinfo else value.replace(tzinfo=timezone.utc))).total_seconds() / 86400, 1)
        elif isinstance(value, list):
            row[name + "_count"] = len(value)
            if value and all(isinstance(v, str) for v in value) and len(value) == 1:
                row[name] = value[0]
        elif isinstance(value, dict):
            for inner, v in value.items():
                if isinstance(v, bool) or isinstance(v, (int, float, str)):
                    row[f"{name}_{snake(inner)}"] = v
    return row


def derive(kind: str, item: dict, row: dict, now: datetime) -> None:
    """The facts people ask for that AWS does not give under one name."""
    size = str(item.get("InstanceType") or item.get("DBInstanceClass") or "").removeprefix("db.")
    if kind in ("ec2", "rds") and "." in size:
        row["instance_family"], row["instance_size"] = size.split(".", 1)
    if kind == "ec2":
        row["state"] = (item.get("State") or {}).get("Name")
        found = _STOPPED.search(item.get("StateTransitionReason") or "")
        if row["state"] == "stopped" and found:
            since = datetime.strptime(found[1], "%Y-%m-%d %H:%M:%S").replace(tzinfo=timezone.utc)
            row["stopped_days"] = round((now - since).total_seconds() / 86400, 1)
    if kind == "public_ip":
        row["associated"] = bool(item.get("AssociationId"))
    if kind == "lambda":
        row["architecture"] = (item.get("Architectures") or ["x86_64"])[0]
        try:
            changed = datetime.fromisoformat(str(item.get("LastModified")).replace("+0000", "+00:00"))
            row["last_modified_age_days"] = round((now - changed).total_seconds() / 86400, 1)
        except ValueError:
            pass


def _bucket(client, name: str, row: dict, errors: list) -> None:
    """What only a call per bucket tells: whether old versions are kept, and how many lifecycle rules it has."""
    try:
        row["versioning"] = client.get_bucket_versioning(Bucket=name).get("Status") or "Off"
    except Exception as exc:  # noqa: BLE001 - a fact that cannot be read is left out
        errors.append(f"Versioning of some buckets could not be read ({type(exc).__name__}).")
    try:
        row["lifecycle_rule_count"] = len(client.get_bucket_lifecycle_configuration(Bucket=name).get("Rules") or [])
    except Exception as exc:  # noqa: BLE001
        code = (getattr(exc, "response", None) or {}).get("Error", {}).get("Code", "")
        if code == "NoSuchLifecycleConfiguration":
            row["lifecycle_rule_count"] = 0
        else:
            errors.append(f"Lifecycle rules of some buckets could not be read ({type(exc).__name__}).")


def _table(client, row: dict, errors: list, now: datetime) -> None:
    """A table's facts need a call per table: how it is billed, whether it can be restored to a moment, and its tags."""
    name = row["resource_id"]
    try:
        table = client.describe_table(TableName=name)["Table"]
    except Exception as exc:  # noqa: BLE001 - the table stays in the list with no facts, which a policy counts as unknown
        errors.append(f"Some tables could not be read ({type(exc).__name__}).")
        return
    row.update({**flatten(table, now), **{k: row[k] for k in ("service", "account", "region", "resource_id")}})
    row["billing_mode"] = (table.get("BillingModeSummary") or {}).get("BillingMode") or "PROVISIONED"
    row["table_class"] = (table.get("TableClassSummary") or {}).get("TableClass") or "STANDARD"
    try:
        found = client.describe_continuous_backups(TableName=name)["ContinuousBackupsDescription"]
        row["point_in_time_recovery"] = "Enabled" if (found.get("PointInTimeRecoveryDescription") or {}).get("PointInTimeRecoveryStatus") == "ENABLED" else "Disabled"
    except Exception as exc:  # noqa: BLE001
        errors.append(f"Point-in-time recovery of some tables could not be read ({type(exc).__name__}).")
    try:
        if table.get("TableArn"):
            row.update(flatten({"Tags": client.list_tags_of_resource(ResourceArn=table["TableArn"]).get("Tags") or []}, now), tags_read=True)
    except Exception as exc:  # noqa: BLE001
        errors.append(f"Tags of some tables could not be read ({type(exc).__name__}).")


def rows(client, kind: str, account: str, region: str, now: datetime | None = None) -> tuple[list[dict], list[str]]:
    """Every resource of one kind in one account and Region, as rows of facts, and what could not be read."""
    spec, now, out, errors, token = KINDS[kind], now or datetime.now(timezone.utc), [], [], None
    ask, answer = spec.get("tokens", ("NextToken", "NextToken"))
    for _ in range(MAX_PAGES):
        page = getattr(client, spec["call"])(**spec.get("arguments", {}), **({ask: token} if token else {}))
        items = page.get(spec["key"]) or []
        if spec.get("inside"):
            items = [i for group in items for i in group.get(spec["inside"]) or []]
        if kind == "dynamodb":
            items = [{"TableName": name} for name in items]
        for item in items[:MAX_BUCKETS] if kind == "s3" else items:
            if len(out) >= MAX_ROWS:
                errors.append(f"Only the first {MAX_ROWS} are checked.")
                return out, errors
            row = flatten(item, now)
            derive(kind, item, row, now)
            row.update(service=kind, account=account, region="global" if spec.get("once") else region, resource_id=str(item.get(spec["id"]) or item.get("PublicIp") or ""))
            if kind in INLINE_TAGS:
                row["tags_read"] = True
            out.append(row)
        if kind == "s3" and len(items) > MAX_BUCKETS:
            errors.append(f"Only the first {MAX_BUCKETS} buckets are checked.")
        token = page.get(answer) if spec.get("paged", True) else None
        if not token:
            break
    if kind == "dynamodb" and out:  # three calls per table, several tables at a time
        with ThreadPoolExecutor(max_workers=8) as pool:
            list(pool.map(lambda row: _table(client, row, errors, now), out))
    if kind == "s3" and out:  # two calls per bucket, several buckets at a time
        with ThreadPoolExecutor(max_workers=8) as pool:
            list(pool.map(lambda row: _bucket(client, row["resource_id"], row, errors), out))
    return out, list(dict.fromkeys(errors))


def guide() -> str:
    """For the model: the kinds of resource a policy can be about, and their facts."""
    return "\n".join(f"{kind} ({spec['what']}): {GUIDE[kind]}" for kind, spec in KINDS.items())
