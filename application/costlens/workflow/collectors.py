"""Bounded read-only AWS collectors. Client/account selection is operator-owned."""
from datetime import datetime, timedelta, timezone
import re
from .. import customer


def configured(session=None):
    """No model-supplied roles, regions or credentials are accepted."""
    import json, os
    import boto3
    from botocore.config import Config
    configuration = json.loads(os.environ.get("COSTLENS_COLLECTOR_CONFIG", "{}"))
    if not configuration.get("accounts") or not configuration.get("regions"):
        raise ValueError("Read-only collector accounts and regions have not been registered.")
    session = session or boto3.Session()
    actual = session.client("sts").get_caller_identity()["Account"]
    clients = {}
    def factory(service, account, region):
        key = service, account, region
        if key not in clients:
            credentials = {}
            if account != actual:
                role = configuration.get("roles", {}).get(account)
                if not role or not re.fullmatch(r"arn:aws:iam::"+re.escape(account)+r":role/[A-Za-z0-9_+=,.@/-]+", role):
                    raise PermissionError("No read-only role is registered for this account.")
                raw = session.client("sts").assume_role(RoleArn=role, RoleSessionName="CostLensReadOnly", DurationSeconds=900, **customer.external_id())["Credentials"]
                credentials = dict(aws_access_key_id=raw["AccessKeyId"], aws_secret_access_key=raw["SecretAccessKey"], aws_session_token=raw["SessionToken"])
            clients[key] = session.client(service, region_name=region, config=Config(connect_timeout=4, read_timeout=20, retries={"max_attempts": 2}), **credentials)
        return clients[key]
    return Collectors(factory, configuration["accounts"], configuration["regions"])


class Collectors:
    def __init__(self, client_factory, accounts, regions):
        self.factory = client_factory
        self.accounts, self.regions = frozenset(accounts), frozenset(regions)

    def client(self, service, account, region):
        if account not in self.accounts or region not in self.regions:
            raise PermissionError("Collector request exceeds registered scope.")
        return self.factory(service, account, region)

    def configuration(self, service, account, region, resource):
        if not isinstance(resource, str) or not re.fullmatch(r"[A-Za-z0-9._:/-]{1,256}", resource):
            raise ValueError("Invalid resource identifier.")
        now = datetime.now(timezone.utc).isoformat()
        row = dict(account_id=account, region=region, resource_id=resource, service=service,
                   observed_at=now, source="AWS configuration API", facts={}, relationships=[], opportunities=[], team="")
        facts = row["facts"]
        if service in ("ec2", "ebs", "public_ip", "nat"):
            client = self.client("ec2", account, region)
            if service == "ec2":
                response = client.describe_instances(InstanceIds=[resource])
                items = [i for r in response.get("Reservations", []) for i in r.get("Instances", [])]
                if len(items) != 1:
                    raise ValueError("Instance configuration was not returned.")
                item = items[0]
                facts.update(instance_type=item["InstanceType"], state=item["State"]["Name"], subnet_id=item.get("SubnetId"), vpc_id=item.get("VpcId"))
                row["relationships"] = [dict(kind="attached_volume", resource_id=d["Ebs"]["VolumeId"], observed_at=now)
                                        for d in item.get("BlockDeviceMappings", []) if "Ebs" in d]
            elif service == "ebs":
                items = client.describe_volumes(VolumeIds=[resource]).get("Volumes", [])
                if len(items) != 1:
                    raise ValueError("Volume configuration was not returned.")
                item = items[0]
                facts.update(volume_type=item["VolumeType"], state=item["State"], attached=bool(item.get("Attachments")),
                             size_gib=item["Size"], iops=item.get("Iops"), throughput_mibps=item.get("Throughput"))
                row["relationships"] = [dict(kind="attached_instance", resource_id=a["InstanceId"], observed_at=now) for a in item.get("Attachments", [])]
            elif service == "public_ip":
                items = client.describe_addresses(AllocationIds=[resource]).get("Addresses", [])
                if len(items) != 1:
                    raise ValueError("Address configuration was not returned.")
                item = items[0]
                facts.update(associated=bool(item.get("AssociationId")), network_interface_id=item.get("NetworkInterfaceId"))
            else:
                items = client.describe_nat_gateways(NatGatewayIds=[resource], MaxResults=5).get("NatGateways", [])
                if len(items) != 1:
                    raise ValueError("NAT gateway configuration was not returned.")
                item = items[0]
                facts.update(state=item["State"], subnet_id=item.get("SubnetId"), vpc_id=item.get("VpcId"))
            tags = {t["Key"]: t["Value"] for t in item.get("Tags", [])}
            row["team"] = tags.get("user:team", tags.get("team", ""))
            facts["tags"] = tags
        elif service == "rds":
            items = self.client("rds", account, region).describe_db_instances(DBInstanceIdentifier=resource).get("DBInstances", [])
            if len(items) != 1:
                raise ValueError("Database configuration was not returned.")
            item = items[0]
            facts.update(instance_class=item["DBInstanceClass"], state=item["DBInstanceStatus"], engine=item["Engine"],
                         multi_az=item["MultiAZ"], storage_type=item.get("StorageType"), allocated_storage_gib=item.get("AllocatedStorage"))
            row["relationships"] = [dict(kind="subnet", resource_id=s["SubnetIdentifier"], observed_at=now) for s in item.get("DBSubnetGroup", {}).get("Subnets", [])]
        elif service == "s3":
            client = self.client("s3", account, region)
            result = client.get_bucket_location(Bucket=resource, ExpectedBucketOwner=account)
            facts.update(bucket_region=result.get("LocationConstraint") or "us-east-1")
        else:
            raise ValueError("Unsupported configuration service.")
        facts.update(account=account, region=region, resource_id=resource)
        for field, kind in (("subnet_id", "subnet"), ("vpc_id", "vpc"), ("network_interface_id", "network_interface")):
            if facts.get(field):
                row["relationships"].append(dict(kind=kind, resource_id=facts[field], observed_at=now))
        for edge in row["relationships"]:
            edge["source"] = row["source"]
            edge["account_id"], edge["region"] = account, region
        return row

    def metrics(self, service, account, region, resource, days=14):
        if type(days) is not int or not 1 <= days <= 31:
            raise ValueError("Metric windows are limited to 31 days.")
        definitions = {"ec2": ("AWS/EC2", "InstanceId", ["CPUUtilization", "NetworkIn", "NetworkOut"]),
                       "ebs": ("AWS/EBS", "VolumeId", ["VolumeReadOps", "VolumeWriteOps"]),
                       "rds": ("AWS/RDS", "DBInstanceIdentifier", ["CPUUtilization", "DatabaseConnections"]),
                       "nat": ("AWS/NATGateway", "NatGatewayId", ["BytesInFromSource", "BytesOutToDestination"])}
        if service not in definitions:
            raise ValueError("Unsupported metric service.")
        namespace, dimension, names = definitions[service]
        end = datetime.now(timezone.utc).replace(hour=0, minute=0, second=0, microsecond=0)
        start = end-timedelta(days=days)
        client = self.client("cloudwatch", account, region)
        results = {}
        for name in names:
            statistic = "Maximum" if name in ("CPUUtilization", "DatabaseConnections") else "Sum"
            response = client.get_metric_statistics(Namespace=namespace, MetricName=name,
                Dimensions=[{"Name": dimension, "Value": resource}], StartTime=start, EndTime=end,
                Period=86400, Statistics=[statistic])
            points = sorted(response.get("Datapoints", []), key=lambda p: p["Timestamp"])
            results[name] = dict(statistic=statistic, complete=len({p["Timestamp"].date() for p in points}) == days,
                                 points=[dict(at=p["Timestamp"].isoformat(), value=p[statistic], unit=p["Unit"]) for p in points])
        return dict(account_id=account, resource_id=resource, observed_start=start.isoformat(), observed_end=end.isoformat(),
                    metrics=results, source="CloudWatch", note="Missing datapoints are unknown, never zero. Memory and traffic attribution require additional telemetry.")

    def storage_lens(self, account, region, bucket, metric_definitions):
        if not metric_definitions:
            return {"status": "unavailable", "account_id": account, "resource_id": bucket,
                    "reason": "No registered CloudWatch-published Storage Lens metrics. Publishing was not enabled by CostLens."}
        if len(metric_definitions) > 20:
            raise ValueError("At most 20 registered storage metrics can be read.")
        client = self.client("cloudwatch", account, region)
        now = datetime.now(timezone.utc)
        result = []
        for metric in metric_definitions:
            if metric["namespace"] != "AWS/S3/Storage-Lens" or bucket not in {d["Value"] for d in metric["dimensions"]}:
                raise PermissionError("Storage metric does not match the registered bucket.")
            response = client.get_metric_statistics(Namespace=metric["namespace"], MetricName=metric["name"],
                 Dimensions=metric["dimensions"], StartTime=now-timedelta(days=3), EndTime=now, Period=86400, Statistics=["Average"])
            points = response.get("Datapoints", [])
            if points:
                point = max(points, key=lambda p: p["Timestamp"])
                result.append(dict(metric=metric["name"], value=point["Average"], unit=point["Unit"], observed_at=point["Timestamp"].isoformat()))
        return {"status": "ok" if result else "unavailable", "metrics": result, "account_id": account, "bucket": bucket, "resource_id": bucket,
                "reason": None if result else "CloudWatch returned no published observations."}

    def commitments(self, account, region, start, end):
        from .values import period
        period(start, end)
        ce = self.client("ce", account, region)
        scope = {"Dimensions": {"Key": "LINKED_ACCOUNT", "Values": [account]}}
        window = dict(Start=start, End=end)
        results = {}
        for name, method, args in [
            ("sp_coverage", ce.get_savings_plans_coverage, {"TimePeriod": window, "Filter": scope, "MaxResults": 100}),
            ("sp_utilization", ce.get_savings_plans_utilization, {"TimePeriod": window, "Filter": scope}),
            ("ri_coverage", ce.get_reservation_coverage, {"TimePeriod": window, "Filter": scope}),
            ("ri_utilization", ce.get_reservation_utilization, {"TimePeriod": window, "Filter": scope}),
            ("sp_recommendations", ce.get_savings_plans_purchase_recommendation, {"SavingsPlansType": "COMPUTE_SP", "TermInYears": "ONE_YEAR", "PaymentOption": "NO_UPFRONT", "LookbackPeriodInDays": "THIRTY_DAYS", "AccountScope": "LINKED", "Filter": scope, "PageSize": 100}),
            ("ri_recommendations", ce.get_reservation_purchase_recommendation, {"AccountId": account, "Service": "Amazon Elastic Compute Cloud - Compute", "AccountScope": "LINKED", "TermInYears": "ONE_YEAR", "PaymentOption": "NO_UPFRONT", "LookbackPeriodInDays": "THIRTY_DAYS", "PageSize": 100}),
        ]:
            try:
                pages, token = [], None
                for _ in range(10):
                    response = method(**args, **({"NextPageToken": token} if token else {}))
                    pages.append({k: v for k, v in response.items() if k != "ResponseMetadata"})
                    token = response.get("NextPageToken")
                    if not token:
                        break
                if token:
                    raise ValueError("Commitment pagination limit exceeded.")
                results[name] = {"status": "ok", "pages": pages}
            except Exception as exc:
                results[name] = {"status": "unavailable", "reason": type(exc).__name__}
        try:
            sp = self.client("savingsplans", account, region)
            plans, token = [], None
            for _ in range(10):
                response = sp.describe_savings_plans(states=["active", "queued"], maxResults=100, **({"nextToken": token} if token else {}))
                plans.extend({k: p.get(k) for k in ("savingsPlanArn", "start", "end", "state", "commitment", "savingsPlanType")} for p in response.get("savingsPlans", []))
                token = response.get("nextToken")
                if not token:
                    break
            results["expiries"] = {"status": "incomplete" if token else "ok", "plans": plans}
        except Exception as exc:
            results["expiries"] = {"status": "unavailable", "reason": type(exc).__name__}
        for key, service, method, result_key, fields in (
            ("ec2_ri_expiries", "ec2", "describe_reserved_instances", "ReservedInstances", ("ReservedInstancesId", "Start", "End", "State", "InstanceType", "InstanceCount")),
            ("rds_ri_expiries", "rds", "describe_reserved_db_instances", "ReservedDBInstances", ("ReservedDBInstanceId", "StartTime", "Duration", "State", "DBInstanceClass", "DBInstanceCount"))):
            try:
                response = getattr(self.client(service, account, region), method)()
                results[key] = {"status": "incomplete" if response.get("Marker") or response.get("NextToken") else "ok",
                                "records": [{k: v.isoformat() if isinstance(v, datetime) else v for k,v in item.items() if k in fields} for item in response.get(result_key, [])[:1000]]}
            except Exception as exc:
                results[key] = {"status": "unavailable", "reason": type(exc).__name__}
        return dict(account_id=account, source="AWS commitment APIs", collected_at=datetime.now(timezone.utc).isoformat(), results=results)
