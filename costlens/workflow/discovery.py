"""Bounded configuration discovery using registered read-only assumed roles.

Complete generations are retained per account/region/collector. Topology is not
traffic attribution, utilization, compliance or evidence of deletion.
"""
from __future__ import annotations
import copy
import json
import os
import re
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from . import storage
from ..store import transaction

COLLECTORS = ("ec2", "network", "rds", "elb", "s3")
DEFAULT_COLLECTORS = ("ec2", "network", "rds", "elb")
ACTIONS = {
    "ec2": ["ec2:DescribeInstances", "ec2:DescribeVolumes"],
    "network": ["ec2:DescribeVpcs", "ec2:DescribeSubnets", "ec2:DescribeRouteTables", "ec2:DescribeNatGateways", "ec2:DescribeAddresses", "ec2:DescribeNetworkInterfaces", "ec2:DescribeSecurityGroups", "ec2:DescribeInternetGateways"],
    "rds": ["rds:DescribeDBInstances", "rds:DescribeDBClusters"],
    "elb": ["elasticloadbalancing:DescribeLoadBalancers", "elasticloadbalancing:DescribeTargetGroups", "elasticloadbalancing:DescribeTargetHealth"],
    "s3": ["s3:ListAllMyBuckets"],
}
FIELDS = {"id", "account_id", "name", "role_arn", "external_id", "regions", "collectors", "enabled", "interval_hours"}
_REGION = re.compile(r"(?:af|ap|ca|eu|il|me|mx|sa|us)-(?:central|east|west|north|south|northeast|northwest|southeast|southwest)-[1-9]")
_TAGS = {"Name", "name", "team", "user:team", "owner", "environment", "Environment", "env", "user:env", "app", "user:app", "application", "product", "cost-center", "cost_center"}
MAX_PAGES, MAX_RESOURCES, MAX_EDGES = 20, 2000, 10000
MAX_CALLS, MAX_SECONDS, MAX_RESPONSE_BYTES = 250, 240, 4 * 1024 * 1024
MAX_VISIBLE_RESOURCES, MAX_VISIBLE_EDGES = 5000, 10000
REGISTRATION, GENERATION, SCOPE, RUN = "discovery_account", "discovery_generation", "discovery_scope", "discovery_run"

class IncompleteDiscovery(ValueError):
    """The bounded observation cannot establish a complete snapshot."""

class RetryableDiscoveryError(RuntimeError):
    """Recorded transient failure; the worker owns bounded retries."""

def _now(now=None):
    value = now or datetime.now(timezone.utc)
    if not isinstance(value, datetime) or value.tzinfo is None:
        raise ValueError("Discovery timestamps require a timezone-aware datetime.")
    return value.astimezone(timezone.utc)

def _text(value, label, limit=200):
    if not isinstance(value, str) or not 1 <= len(value.strip()) <= limit or any(ord(c) < 32 for c in value):
        raise ValueError(f"Invalid {label}.")
    return value.strip()

def validate_registration(raw):
    if not isinstance(raw, dict) or set(raw) - FIELDS:
        raise ValueError("Provide only registered account discovery settings.")
    account = raw.get("account_id")
    if not isinstance(account, str) or not re.fullmatch(r"\d{12}", account):
        raise ValueError("A 12-digit account ID is required.")
    if raw.get("id", account) != account:
        raise ValueError("Registration ID must match its account ID.")
    role = raw.get("role_arn")
    if not isinstance(role, str) or not re.fullmatch(r"arn:aws:iam::" + account + r":role/(?:[A-Za-z0-9_+=,.@-]+/)*[A-Za-z0-9_+=,.@-]{1,64}", role) or len(role) > 2048:
        raise ValueError("An exact role ARN in the registered account is required.")
    regions = raw.get("regions")
    if not isinstance(regions, list) or not 1 <= len(regions) <= 16 or any(not isinstance(r, str) or not _REGION.fullmatch(r) for r in regions) or len(set(regions)) != len(regions):
        raise ValueError("Select 1-16 distinct commercial AWS regions explicitly.")
    collectors = raw.get("collectors", list(DEFAULT_COLLECTORS))
    if not isinstance(collectors, list) or not collectors or len(collectors) > len(COLLECTORS) or any(not isinstance(v, str) or v not in COLLECTORS for v in collectors) or len(set(collectors)) != len(collectors):
        raise ValueError("Select supported discovery collectors without duplicates.")
    external = raw.get("external_id", "")
    if not isinstance(external, str) or (external and not re.fullmatch(r"[A-Za-z0-9_+=,.@:/-]{2,1224}", external)):
        raise ValueError("Invalid registered ExternalId.")
    enabled, interval = raw.get("enabled", True), raw.get("interval_hours", 0)
    if type(enabled) is not bool or type(interval) is not int or not 0 <= interval <= 168:
        raise ValueError("Use an enabled boolean and a schedule of 0-168 hours; 0 is manual.")
    return dict(account_id=account, name=_text(raw.get("name", account), "account name", 128), role_arn=role,
                external_id=external, regions=sorted(regions), collectors=[v for v in COLLECTORS if v in collectors], enabled=enabled, interval_hours=interval)

def _identity(workspace, account):
    return storage.digest([workspace, account])[:40]

def _authorize(context, account=None, capability="read"):
    context.require(capability)
    if context.teams:
        raise PermissionError("Account discovery requires full account scope; team attribution is not yet established.")
    if account is not None and not context.permits(account):
        raise PermissionError("This discovery account is outside your authorized scope.")

def _registration(conn, workspace, account):
    row = storage.get(conn, REGISTRATION, _identity(workspace, account))
    if row is None or row.get("workspace_id") != workspace or row["account_id"] != account:
        raise ValueError("The account has not been registered in this workspace.")
    return row

def _present(row, context):
    result = {key: row[key] for key in ("account_id", "name", "regions", "collectors", "enabled", "interval_hours", "version", "created_at", "updated_at")}
    result.update(id=row["account_id"], external_id_configured=bool(row.get("external_id")))
    if context.role == "administrator":
        result["role_arn"] = row["role_arn"]
    return result

def register(conn, context, raw, *, expected=0):
    """Caller owns transaction/idempotency. ExternalId is never echoed."""
    context.require("admin")
    c = validate_registration(raw)
    _authorize(context, c["account_id"], "admin")
    if type(expected) is not int or expected < 0:
        raise ValueError("A valid registration version is required.")
    identity = _identity(context.workspace_id, c["account_id"])
    previous = storage.get(conn, REGISTRATION, identity)
    if previous and not c["external_id"]:
        c["external_id"] = previous.get("external_id", "")
    c.update(workspace_id=context.workspace_id, team="")
    return _present(storage.put(conn, REGISTRATION, identity, c, context.user_id, expected=expected), context)

def registrations(conn, context):
    _authorize(context)
    return [_present(row, context) for row in storage.objects(conn, REGISTRATION, context) if row.get("workspace_id") == context.workspace_id]

def _enqueue(conn, row, regions, scan_key):
    from .worker import enqueue
    scan_id = storage.digest([row["workspace_id"], row["account_id"], row["version"], regions, scan_key])[:40]
    payload = dict(registration_id=row["account_id"], configuration_version=row["version"], workspace_id=row["workspace_id"], regions=regions, scan_id=scan_id)
    job_id = enqueue(conn, "account_discovery", payload, scan_id)
    return dict(job_id=job_id, registration_id=row["account_id"], status="pending", scan_id=scan_id)

def request_scan(conn, context, registration_id, *, regions=None, request_key):
    _authorize(context, registration_id, "write")
    if not isinstance(request_key, str) or not 8 <= len(request_key) <= 128:
        raise ValueError("A discovery request key of 8-128 characters is required.")
    row = _registration(conn, context.workspace_id, registration_id)
    if not row["enabled"]:
        raise ValueError("Discovery is disabled for this account.")
    selected = row["regions"] if regions is None else regions
    if not isinstance(selected, list) or not selected or any(not isinstance(r, str) or r not in row["regions"] for r in selected) or len(set(selected)) != len(selected):
        raise PermissionError("Requested discovery regions exceed the registered allowlist.")
    request = dict(operation="account_discovery", account_id=registration_id, configuration_version=row["version"], regions=sorted(selected))
    return storage.mutate(conn, context, request_key, request,
                          lambda: _enqueue(conn, row, sorted(selected), [context.user_id, request_key]))

def schedule(conn, now=None, *, workspace_id=None):
    """Worker hook: missing workspace disables scheduling; manual is the default."""
    instant = _now(now)
    if not isinstance(workspace_id, str) or not workspace_id:
        return []
    queued = []
    for record in conn.execute("SELECT id FROM wf_objects WHERE kind=? ORDER BY id", (REGISTRATION,)):
        row = storage.get(conn, REGISTRATION, record["id"])
        if row["workspace_id"] == workspace_id and row["enabled"] and row["interval_hours"]:
            slot = int(instant.timestamp()) // (row["interval_hours"] * 3600)
            queued.append(_enqueue(conn, row, row["regions"], ["schedule", slot]))
    return queued

def session_policy(configuration, region=None):
    """Read-only session ceiling, with explicit denies for unlisted actions/regions."""
    c = validate_registration({k: v for k, v in configuration.items() if k in FIELDS and k != "id"})
    regions = [region] if region is not None else c["regions"]
    if any(r not in c["regions"] for r in regions):
        raise PermissionError("Session region exceeds the registration.")
    actions = sorted({action for kind in c["collectors"] for action in ACTIONS[kind]})
    policy = {"Version": "2012-10-17", "Statement": [
        {"Effect": "Allow", "Action": actions, "Resource": "*", "Condition": {"StringEquals": {"aws:RequestedRegion": regions}}},
        {"Effect": "Allow", "Action": "sts:GetCallerIdentity", "Resource": "*"},
        {"Effect": "Deny", "NotAction": actions + ["sts:GetCallerIdentity"], "Resource": "*"},
        {"Effect": "Deny", "NotAction": "sts:GetCallerIdentity", "Resource": "*", "Condition": {"StringNotEquals": {"aws:RequestedRegion": regions}}},
    ]}
    if len(storage.encode(policy)) > 2048:
        raise ValueError("Session policy exceeds STS limit; use one scan region per session.")
    return policy

def client_factory(configuration, session=None):
    """Short-lived assumed-role session per region; never falls back to host credentials."""
    import boto3
    from botocore.config import Config
    c = validate_registration({k: v for k, v in configuration.items() if k in FIELDS and k != "id"})
    session = session or boto3.Session(profile_name=os.environ.get("COSTLENS_AWS_PROFILE") or None)
    sdk = Config(connect_timeout=3, read_timeout=12, retries={"total_max_attempts": 2})
    regional_sessions, clients = {}, {}
    permitted = {a.split(":")[0] for kind in c["collectors"] for a in ACTIONS[kind]}
    def factory(service, account, region):
        iam_service = "elasticloadbalancing" if service == "elbv2" else service
        if account != c["account_id"] or region not in c["regions"] or iam_service not in permitted:
            raise PermissionError("Discovery client exceeds its registered scope.")
        if region not in regional_sessions:
            request = dict(RoleArn=c["role_arn"], RoleSessionName="CostLensDiscovery", DurationSeconds=900, Policy=storage.encode(session_policy(c, region)))
            if c["external_id"]:
                request["ExternalId"] = c["external_id"]
            credentials = session.client("sts", region_name=region, config=sdk).assume_role(**request)["Credentials"]
            kwargs = dict(aws_access_key_id=credentials["AccessKeyId"], aws_secret_access_key=credentials["SecretAccessKey"], aws_session_token=credentials["SessionToken"])
            identity = session.client("sts", region_name=region, config=sdk, **kwargs).get_caller_identity()
            role_name = c["role_arn"].rsplit("/", 1)[1]
            if identity.get("Account") != account or not identity.get("Arn", "").startswith(f"arn:aws:sts::{account}:assumed-role/{role_name}/"):
                raise PermissionError("Assumed discovery identity does not match the registered account and role.")
            regional_sessions[region] = kwargs
        key = service, region
        if key not in clients:
            clients[key] = session.client(service, region_name=region, config=sdk, **regional_sessions[region])
        return clients[key]
    return factory

@dataclass
class Budget:
    calls: int = 0
    started: float = 0
    def __post_init__(self):
        self.started = time.monotonic()
    def consume(self):
        if self.calls >= MAX_CALLS or time.monotonic() - self.started > MAX_SECONDS:
            raise IncompleteDiscovery("The bounded scan limit was reached; scan fewer regions at a time.")
        self.calls += 1

class Observation:
    def __init__(self, factory, account, region, now, budget):
        self.factory, self.account, self.region, self.now, self.budget = factory, account, region, now, budget
        self.resources, self.edges = {}, {}
        self.operation, self.request_id = "", ""
    def call(self, service, operation, **kwargs):
        action = "".join({"db":"DB", "vpcs":"Vpcs", "vpc":"Vpc"}.get(word, word.title()) for word in operation.split("_"))
        action = ("elasticloadbalancing" if service == "elbv2" else service) + ":" + action
        authorization_action = "s3:ListAllMyBuckets" if action == "s3:ListBuckets" else action
        if authorization_action not in {a for group in ACTIONS.values() for a in group}:
            raise PermissionError("Operation is outside the fixed read-only discovery catalog.")
        self.budget.consume()
        result = getattr(self.factory(service, self.account, self.region), operation)(**kwargs)
        if not isinstance(result, dict) or len(json.dumps(result, default=str).encode()) > MAX_RESPONSE_BYTES:
            raise IncompleteDiscovery("A discovery response exceeded its safe bound or format.")
        self.operation = action
        self.request_id = str(result.get("ResponseMetadata", {}).get("RequestId", ""))[:128]
        return result
    def pages(self, service, operation, field, *, size="MaxResults", token="NextToken", response_token=None, **kwargs):
        seen, current = set(), None
        for _ in range(MAX_PAGES):
            request = dict(kwargs)
            if size:
                request[size] = 100
            if current:
                request[token] = current
            result = self.call(service, operation, **request)
            page_provenance = self.operation, self.request_id
            if field not in result or not isinstance(result[field], list):
                raise IncompleteDiscovery("A collector did not return its required resource list.")
            for item in result[field]:
                if not isinstance(item, dict):
                    raise IncompleteDiscovery("A collector returned an invalid resource.")
                # A caller may perform nested reads while processing one item.
                # Restore the page provenance before yielding the next item.
                self.operation, self.request_id = page_provenance
                yield item
            current = result.get(response_token or token)
            if not current:
                return
            if not isinstance(current, str) or current in seen or len(current) > 8192:
                raise IncompleteDiscovery("A discovery pagination token repeated or was invalid.")
            seen.add(current)
        raise IncompleteDiscovery("The collector page limit was reached; previous complete evidence was retained.")
    def arn(self, kind, value, *, service="ec2", owner=None):
        account = self.account if owner is None else owner
        if not isinstance(account, str) or not re.fullmatch(r"\d{12}", account):
            raise IncompleteDiscovery("A returned owner account was invalid.")
        if not isinstance(value, str) or not re.fullmatch(r"[A-Za-z0-9._:/-]{1,512}", value):
            raise IncompleteDiscovery("A resource identifier was missing or invalid.")
        if value.startswith("arn:"):
            parts = value.split(":", 5)
            if len(parts) != 6 or parts[:5] != ["arn", "aws", service, self.region, account]:
                raise IncompleteDiscovery("A returned resource ARN was outside the registered scope.")
            return value
        return f"arn:aws:{service}:{self.region}:{account}:{kind}/{value}" if service == "ec2" else f"arn:aws:{service}:{self.region}:{account}:{kind}:{value}"
    def reference(self, kind, value):
        if not isinstance(value, str) or not re.fullmatch(r"[A-Za-z0-9._-]{1,256}", value):
            raise IncompleteDiscovery("A configuration reference was invalid.")
        return f"aws-ref:{self.region}:{kind}:{value}"
    def network_identity(self, kind, item, resource_id):
        # Shared VPC/subnet/security-group observations can be returned to a
        # participant account. Observer account is not necessarily owner account.
        native = item.get("SubnetArn") if kind == "subnet" else None
        owner = item.get("OwnerId")
        if native:
            parts = native.split(":", 5) if isinstance(native, str) else []
            if len(parts) != 6 or parts[5] != f"{kind}/{resource_id}" or (owner and owner != parts[4]):
                raise IncompleteDiscovery("Native network identity disagreed with its owner or resource ID.")
            owner = parts[4]
        if owner:
            return self.arn(kind, native or resource_id, owner=owner), owner
        return self.reference(kind, resource_id), None
    def provenance(self):
        return dict(source="AWS API", operation=self.operation, observed_at=self.now, account_id=self.account, region=self.region, request_id=self.request_id)
    def add(self, kind, resource_id, facts, tags=(), *, arn=None, service=None, owner_account_id="default"):
        identity = arn or self.arn(kind, resource_id)
        if identity in self.resources:
            raise IncompleteDiscovery("A resource was returned more than once during pagination.")
        if len(self.resources) >= MAX_RESOURCES:
            raise IncompleteDiscovery("The collector resource limit was reached.")
        labels = {}
        for tag in tags or []:
            if isinstance(tag, dict) and tag.get("Key") in _TAGS and isinstance(tag.get("Value"), str):
                labels[tag["Key"]] = tag["Value"][:256]
        self.resources[identity] = dict(id=identity, arn=identity if identity.startswith("arn:") else None, resource_id=resource_id, name=labels.get("Name", labels.get("name", resource_id)),
            account_id=self.account, region=self.region, service=service or kind, resource_type=kind, facts=facts, tags=labels,
            owner_account_id=self.account if owner_account_id == "default" else owner_account_id,
            observed_at=self.now, provenance=self.provenance(), observation_status="observed")
        return identity
    def edge(self, source, target, kind, **details):
        if not target:
            return
        identity = storage.digest([source, target, kind, details])[:40]
        if len(self.edges) >= MAX_EDGES and identity not in self.edges:
            raise IncompleteDiscovery("The collector relationship limit was reached.")
        self.edges[identity] = dict(id=identity, source=source, target=target, kind=kind, account_id=self.account, region=self.region,
            observed_at=self.now, confidence="observed", provenance=self.provenance(), details=details)
        self.edges[identity]["unresolved"] = False
        for endpoint, value in (("source", source), ("target", target)):
            if value.startswith("aws-ref:"):
                _, region, resource_type, resource_id = value.split(":", 3)
                self.edges[identity][endpoint + "_reference"] = dict(region=region, resource_type=resource_type, resource_id=resource_id)
                self.edges[identity]["unresolved"] = True
    def location_edges(self, source, item):
        for key, kind, relation in (("VpcId", "vpc", "in_vpc"), ("SubnetId", "subnet", "in_subnet")):
            if item.get(key):
                self.edge(source, self.reference(kind, item[key]), relation)
        for sg in item.get("SecurityGroups", item.get("Groups", [])):
            value = sg.get("GroupId") if isinstance(sg, dict) else sg
            if value:
                self.edge(source, self.reference("security-group", value), "uses_security_group")

def _ec2(o):
    for reservation in o.pages("ec2", "describe_instances", "Reservations"):
        if not isinstance(reservation.get("Instances"), list):
            raise IncompleteDiscovery("An instance reservation omitted its instance list.")
        for item in reservation["Instances"]:
            source = o.add("instance", item["InstanceId"], {"instance_type": item.get("InstanceType"), "state": item.get("State", {}).get("Name"), "availability_zone": item.get("Placement", {}).get("AvailabilityZone")}, item.get("Tags"), service="ec2")
            o.location_edges(source, item)
            for device in item.get("BlockDeviceMappings", []):
                if device.get("Ebs", {}).get("VolumeId"):
                    o.edge(source, o.arn("volume", device["Ebs"]["VolumeId"]), "attached_volume")
    for item in o.pages("ec2", "describe_volumes", "Volumes"):
        attachments = item.get("Attachments", [])
        source = o.add("volume", item["VolumeId"], {"volume_type": item.get("VolumeType"), "size_gib": item.get("Size"), "iops": item.get("Iops"), "throughput_mibps": item.get("Throughput"), "encrypted": item.get("Encrypted"), "state": item.get("State"), "attachment_count": len(attachments), "availability_zone": item.get("AvailabilityZone")}, item.get("Tags"), service="ebs")
        for attachment in attachments:
            if attachment.get("InstanceId"):
                o.edge(source, o.arn("instance", attachment["InstanceId"]), "attached_to", state=attachment.get("State"))

def _network(o):
    definitions = [("describe_vpcs", "Vpcs", "VpcId", "vpc", {"CidrBlock":"cidr", "State":"state", "IsDefault":"is_default"}),
        ("describe_subnets", "Subnets", "SubnetId", "subnet", {"CidrBlock":"cidr", "AvailabilityZone":"availability_zone", "MapPublicIpOnLaunch":"map_public_ip_on_launch", "State":"state"}),
        ("describe_security_groups", "SecurityGroups", "GroupId", "security-group", {"GroupName":"group_name"}),
        ("describe_network_interfaces", "NetworkInterfaces", "NetworkInterfaceId", "network-interface", {"Status":"state", "InterfaceType":"interface_type", "RequesterManaged":"requester_managed"}),
        ("describe_internet_gateways", "InternetGateways", "InternetGatewayId", "internet-gateway", {})]
    for operation, field, key, kind, mapping in definitions:
        for item in o.pages("ec2", operation, field):
            identity, owner = o.network_identity(kind, item, item[key])
            source = o.add(kind, item[key], {v: item.get(k) for k, v in mapping.items()}, item.get("Tags", item.get("TagSet")), arn=identity, owner_account_id=owner)
            if kind != "vpc":
                o.location_edges(source, item)
            if kind == "network-interface" and item.get("Attachment", {}).get("InstanceId"):
                o.edge(source, o.reference("instance", item["Attachment"]["InstanceId"]), "attached_to")
            if kind == "internet-gateway":
                for attachment in item.get("Attachments", []):
                    if attachment.get("VpcId"):
                        o.edge(source, o.reference("vpc", attachment["VpcId"]), "attached_to", state=attachment.get("State"))
    for item in o.pages("ec2", "describe_nat_gateways", "NatGateways"):
        source = o.add("natgateway", item["NatGatewayId"], {"state": item.get("State"), "connectivity_type": item.get("ConnectivityType")}, item.get("Tags"), service="nat")
        o.location_edges(source, item)
        for address in item.get("NatGatewayAddresses", []):
            if address.get("AllocationId"):
                o.edge(source, o.reference("elastic-ip", address["AllocationId"]), "uses_address")
            if address.get("NetworkInterfaceId"):
                o.edge(source, o.reference("network-interface", address["NetworkInterfaceId"]), "uses_interface")
    for item in o.pages("ec2", "describe_addresses", "Addresses", size=None):
        if not item.get("AllocationId"):
            raise IncompleteDiscovery("A public IP lacks a supported VPC allocation identifier.")
        source = o.add("elastic-ip", item["AllocationId"], {"public_ip": item.get("PublicIp"), "associated": bool(item.get("AssociationId")), "network_border_group": item.get("NetworkBorderGroup")}, item.get("Tags"), service="public_ip")
        for key, kind in (("InstanceId", "instance"), ("NetworkInterfaceId", "network-interface")):
            if item.get(key):
                o.edge(source, o.reference(kind, item[key]), "associated_with")
    destinations = ("DestinationCidrBlock", "DestinationIpv6CidrBlock", "DestinationPrefixListId")
    targets = {"NatGatewayId":"natgateway", "NetworkInterfaceId":"network-interface", "InstanceId":"instance", "TransitGatewayId":"transit-gateway", "VpcPeeringConnectionId":"vpc-peering-connection", "EgressOnlyInternetGatewayId":"egress-only-internet-gateway"}
    for item in o.pages("ec2", "describe_route_tables", "RouteTables"):
        identity, owner = o.network_identity("route-table", item, item["RouteTableId"])
        source = o.add("route-table", item["RouteTableId"], {"route_count": len(item.get("Routes", []))}, item.get("Tags"), arn=identity, owner_account_id=owner)
        o.location_edges(source, item)
        for association in item.get("Associations", []):
            if association.get("SubnetId"):
                o.edge(o.reference("subnet", association["SubnetId"]), source, "uses_route_table")
            elif association.get("Main") and item.get("VpcId"):
                o.edge(source, o.reference("vpc", item["VpcId"]), "main_for_vpc")
        for route in item.get("Routes", []):
            details = dict(destination=next((route[k] for k in destinations if route.get(k)), None), state=route.get("State"))
            for key, kind in targets.items():
                if route.get(key):
                    o.edge(source, o.reference(kind, route[key]), "route_to", **details)
            gateway = route.get("GatewayId", "")
            if gateway.startswith(("igw-", "vgw-")):
                o.edge(source, o.reference("internet-gateway" if gateway.startswith("igw-") else "vpn-gateway", gateway), "route_to", **details)

def _rds(o):
    for item in o.pages("rds", "describe_db_instances", "DBInstances", size="MaxRecords", token="Marker"):
        native = item["DBInstanceIdentifier"]
        source = o.add("db", native, {"instance_class": item.get("DBInstanceClass"), "engine": item.get("Engine"), "state": item.get("DBInstanceStatus"), "multi_az": item.get("MultiAZ"), "storage_type": item.get("StorageType"), "allocated_storage_gib": item.get("AllocatedStorage"), "publicly_accessible": item.get("PubliclyAccessible")}, item.get("TagList"), arn=o.arn("db", item.get("DBInstanceArn", native), service="rds"), service="rds")
        group = item.get("DBSubnetGroup", {})
        o.location_edges(source, group)
        for subnet in group.get("Subnets", []):
            if subnet.get("SubnetIdentifier"):
                o.edge(source, o.reference("subnet", subnet["SubnetIdentifier"]), "uses_subnet")
        if item.get("DBClusterIdentifier"):
            o.edge(source, o.arn("cluster", item["DBClusterIdentifier"], service="rds"), "member_of")
    for item in o.pages("rds", "describe_db_clusters", "DBClusters", size="MaxRecords", token="Marker"):
        native = item["DBClusterIdentifier"]
        source = o.add("cluster", native, {"engine": item.get("Engine"), "state": item.get("Status"), "engine_mode": item.get("EngineMode"), "multi_az": item.get("MultiAZ")}, item.get("TagList"), arn=o.arn("cluster", item.get("DBClusterArn", native), service="rds"), service="rds")
        for member in item.get("DBClusterMembers", []):
            if member.get("DBInstanceIdentifier"):
                o.edge(source, o.arn("db", member["DBInstanceIdentifier"], service="rds"), "has_member", writer=member.get("IsClusterWriter"))

def _elb(o):
    for item in o.pages("elbv2", "describe_load_balancers", "LoadBalancers", size="PageSize", token="Marker", response_token="NextMarker"):
        source = o.arn("loadbalancer", item["LoadBalancerArn"], service="elasticloadbalancing")
        source = o.add("load_balancer", item["LoadBalancerName"], {"type": item.get("Type"), "scheme": item.get("Scheme"), "state": item.get("State", {}).get("Code")}, arn=source, service="elb")
        o.location_edges(source, item)
        for zone in item.get("AvailabilityZones", []):
            if zone.get("SubnetId"):
                o.edge(source, o.reference("subnet", zone["SubnetId"]), "uses_subnet")
    for item in o.pages("elbv2", "describe_target_groups", "TargetGroups", size="PageSize", token="Marker", response_token="NextMarker"):
        source = o.arn("targetgroup", item["TargetGroupArn"], service="elasticloadbalancing")
        source = o.add("target_group", item["TargetGroupName"], {"protocol": item.get("Protocol"), "port": item.get("Port"), "target_type": item.get("TargetType")}, arn=source, service="elb")
        o.location_edges(source, item)
        for lb in item.get("LoadBalancerArns", []):
            o.edge(o.arn("loadbalancer", lb, service="elasticloadbalancing"), source, "uses_target_group")
        response = o.call("elbv2", "describe_target_health", TargetGroupArn=source)
        if not isinstance(response.get("TargetHealthDescriptions"), list):
            raise IncompleteDiscovery("Target health did not return its required target list.")
        for target in response["TargetHealthDescriptions"]:
            identity = target.get("Target", {}).get("Id")
            if item.get("TargetType") == "instance" and identity:
                o.edge(source, o.reference("instance", identity), "registered_target", health=target.get("TargetHealth", {}).get("State"))
            elif item.get("TargetType") == "alb" and identity:
                o.edge(source, o.arn("loadbalancer", identity, service="elasticloadbalancing"), "registered_target", health=target.get("TargetHealth", {}).get("State"))
        o.resources[source]["facts"]["registered_target_count"] = len(response["TargetHealthDescriptions"])

def _s3(o):
    for item in o.pages("s3", "list_buckets", "Buckets", size="MaxBuckets", token="ContinuationToken", BucketRegion=o.region):
        name = item.get("Name")
        if not isinstance(name, str) or not re.fullmatch(r"[a-z0-9][a-z0-9.-]{1,61}[a-z0-9]", name) or item.get("BucketRegion", o.region) != o.region:
            raise IncompleteDiscovery("Bucket inventory did not match the registered regional scope.")
        o.add("bucket", name, {"bucket_region": o.region, "bucket_type": "general_purpose", "created_at": str(item.get("CreationDate", ""))}, arn=f"arn:aws:s3:::{name}", service="s3")

_COLLECT = dict(ec2=_ec2, network=_network, rds=_rds, elb=_elb, s3=_s3)

def _failure(exc):
    if isinstance(exc, IncompleteDiscovery):
        return "partial", str(exc), False
    response = getattr(exc, "response", {})
    code = response.get("Error", {}).get("Code", "") if isinstance(response, dict) else ""
    if isinstance(exc, PermissionError) or code in {"AccessDenied", "AccessDeniedException", "UnauthorizedOperation", "AuthFailure", "InvalidClientTokenId", "UnrecognizedClientException", "OptInRequired"}:
        return "access_denied", "Read-only discovery access is unavailable for this scope.", False
    transient = code in {"Throttling", "ThrottlingException", "RequestLimitExceeded", "RequestTimeout", "ServiceUnavailable", "ServiceUnavailableException", "InternalError", "InternalFailure", "ExpiredToken", "ExpiredTokenException"} or type(exc).__name__ in {"ReadTimeoutError", "ConnectTimeoutError", "EndpointConnectionError", "ConnectionClosedError", "TimeoutError", "ConnectionError"}
    return "failed", "The collector could not complete; previous complete evidence was retained.", transient

def run_scan(conn, payload, *, session=None, client_factory=None, now=None):
    """Internal worker only. External calls occur outside short DB transactions."""
    required = {"registration_id", "configuration_version", "workspace_id", "regions", "scan_id"}
    if not isinstance(payload, dict) or set(payload) != required or not isinstance(payload["scan_id"], str) or not re.fullmatch(r"[a-f0-9]{40}", payload["scan_id"]):
        raise ValueError("Invalid registered discovery job.")
    row = _registration(conn, payload["workspace_id"], payload["registration_id"])
    if not row["enabled"] or payload["configuration_version"] != row["version"]:
        return {"id": payload["scan_id"], "status": "obsolete", "reason": "Account configuration changed before discovery."}
    regions = payload["regions"]
    if not isinstance(regions, list) or not regions or any(r not in row["regions"] for r in regions) or len(regions) != len(set(regions)):
        raise PermissionError("Discovery job regions exceed registered scope.")
    old_run = storage.get(conn, RUN, payload["scan_id"])
    if old_run and not old_run.get("retryable"):
        return _public_run(old_run)
    started = _now(now).isoformat()
    factory = client_factory
    if factory is None:
        initialized = None
        def factory(service, account, region):
            nonlocal initialized
            if initialized is None:
                # Import/profile/SDK failures are observations too. Initialize
                # inside each collector's error boundary, never silently fall back.
                initialized = globals()["client_factory"](row, session=session)
            return initialized(service, account, region)
    outcomes, budget = [], Budget()
    for region in regions:
        for collector in row["collectors"]:
            scope_id = storage.digest([row["workspace_id"], row["account_id"], region, collector])[:40]
            observation = Observation(factory, row["account_id"], region, started, budget)
            outcome = dict(scope_id=scope_id, account_id=row["account_id"], region=region, collector=collector, last_attempt_at=started)
            try:
                _COLLECT[collector](observation)
                outcome.update(status="complete", reason="Configuration inventory observed; no utilization, traffic or compliance assessment.", retryable=False, resources=list(observation.resources.values()), relationships=list(observation.edges.values()))
            except Exception as exc:
                status, reason, retryable = _failure(exc)
                outcome.update(status=status, reason=reason, retryable=retryable)
            outcomes.append(outcome)
    finished = _now(now).isoformat()
    retryable = any(o["retryable"] for o in outcomes)
    successes = sum(o["status"] == "complete" for o in outcomes)
    run_status = "complete" if successes == len(outcomes) else "partial" if successes else "failed"
    with transaction(conn):
        latest = _registration(conn, payload["workspace_id"], payload["registration_id"])
        if latest["version"] != row["version"] or not latest["enabled"]:
            return {"id": payload["scan_id"], "status": "obsolete", "reason": "Account configuration changed during discovery; results were not published."}
        current_run = storage.get(conn, RUN, payload["scan_id"])
        if current_run and not current_run.get("retryable"):
            return _public_run(current_run)
        for outcome in outcomes:
            previous = storage.get(conn, SCOPE, outcome["scope_id"])
            if previous and previous["last_attempt_at"] > started:
                # A slower older scan must not replace a newer observation.
                continue
            data = {k: v for k, v in outcome.items() if k not in {"scope_id", "resources", "relationships", "retryable"}}
            data.update(workspace_id=row["workspace_id"], team="", configuration_version=row["version"], generation_id=previous.get("generation_id") if previous else None,
                last_success_at=previous.get("last_success_at") if previous else None, resource_count=previous.get("resource_count", 0) if previous else 0,
                relationship_count=previous.get("relationship_count", 0) if previous else 0, retained_previous=bool(previous and previous.get("generation_id")))
            if outcome["status"] == "complete":
                # A retried job is a new observation. Reusing a prior attempt's
                # generation could roll back a newer successfully published scan.
                generation_id = storage.digest([payload["scan_id"], outcome["scope_id"], started,
                                                outcome["resources"], outcome["relationships"]])[:40]
                generation = storage.get(conn, GENERATION, generation_id)
                if generation is None:
                    generation = storage.put(conn, GENERATION, generation_id, dict(workspace_id=row["workspace_id"], account_id=row["account_id"], team="", region=outcome["region"], collector=outcome["collector"], observed_at=started, resources=outcome["resources"], relationships=outcome["relationships"]), "discovery-worker")
                data.update(generation_id=generation_id, last_success_at=generation["observed_at"], resource_count=len(generation["resources"]), relationship_count=len(generation["relationships"]), retained_previous=False)
            storage.put(conn, SCOPE, outcome["scope_id"], data, "discovery-worker", expected=previous["version"] if previous else 0)
        record = dict(workspace_id=row["workspace_id"], account_id=row["account_id"], team="", configuration_version=row["version"], regions=regions, collectors=row["collectors"], status=run_status, started_at=started, finished_at=finished, api_calls=budget.calls, retryable=retryable)
        saved = storage.put(conn, RUN, payload["scan_id"], record, "discovery-worker", expected=current_run["version"] if current_run else 0)
    if retryable:
        raise RetryableDiscoveryError("Discovery recorded a transient failure; the worker may retry within its attempt limit.")
    return _public_run(saved)

def _public_run(row):
    return {k: row[k] for k in ("id", "account_id", "regions", "collectors", "status", "started_at", "finished_at", "api_calls")}

def inventory(conn, context, registration_id=None):
    _authorize(context, registration_id)
    accounts = registrations(conn, context)
    if registration_id is not None:
        _registration(conn, context.workspace_id, registration_id)
        accounts = [a for a in accounts if a["account_id"] == registration_id]
    resources, relationships, coverage = {}, {}, []
    truncated_resources = truncated_relationships = False
    instant = _now()
    for account in accounts:
        for region in account["regions"]:
            for collector in account["collectors"]:
                scope_id = storage.digest([context.workspace_id, account["account_id"], region, collector])[:40]
                scope = storage.get(conn, SCOPE, scope_id)
                if scope is None:
                    coverage.append(dict(account_id=account["account_id"], region=region, collector=collector, status="not_scanned" if account["enabled"] else "disabled", reason="No complete discovery observation is available.", last_attempt_at=None, last_success_at=None, generation_id=None, resource_count=0, relationship_count=0, retained_previous=False))
                    continue
                view = {key: value for key, value in scope.items() if key not in {"id", "version", "created_at", "updated_at", "workspace_id", "team"}}
                if not account["enabled"]:
                    view.update(status="disabled", reason="Discovery is disabled; displayed evidence is historical.")
                elif scope["configuration_version"] != account["version"]:
                    view.update(status="stale_configuration", reason="Registration changed; displayed evidence predates the new configuration.")
                coverage.append(view)
                observed = datetime.fromisoformat(view["last_success_at"]) if view.get("last_success_at") else None
                age = max(0, (instant - observed).total_seconds() / 3600) if observed else None
                view.update(age_hours=round(age, 1) if age is not None else None,
                            freshness="unknown" if age is None else "stale" if age > max(24, account["interval_hours"] * 2) else "fresh")
                generation = storage.get(conn, GENERATION, scope["generation_id"]) if scope.get("generation_id") else None
                if generation:
                    for item in generation["resources"]:
                        if len(resources) >= MAX_VISIBLE_RESOURCES and item["id"] not in resources:
                            truncated_resources = True
                            continue
                        safe = copy.deepcopy(item)
                        safe.update(collector=collector, generation_id=generation["id"], current_refresh_status=view["status"])
                        resources.setdefault(item["id"], safe)
                    for item in generation["relationships"]:
                        if len(relationships) >= MAX_VISIBLE_EDGES and item["id"] not in relationships:
                            truncated_relationships = True
                            continue
                        safe = copy.deepcopy(item)
                        safe.update(collector=collector, generation_id=generation["id"], current_refresh_status=view["status"])
                        relationships.setdefault(item["id"], safe)
    allowed = {a["account_id"] for a in accounts}
    # Resolve only against observations already authorized and included in this
    # response. Ambiguous, missing or hidden owner identities remain unresolved.
    index = {}
    for resource in resources.values():
        if resource.get("arn"):
            key = resource["region"], resource["resource_type"], resource["resource_id"]
            index.setdefault(key, set()).add(resource["arn"])
    for edge in relationships.values():
        unresolved = False
        for endpoint in ("source", "target"):
            reference = edge.get(endpoint + "_reference")
            if reference:
                matches = index.get((reference["region"], reference["resource_type"], reference["resource_id"]), set())
                if len(matches) == 1:
                    edge[endpoint] = next(iter(matches))
                else:
                    unresolved = True
        edge["unresolved"] = unresolved
    runs = [_public_run(r) for r in storage.objects(conn, RUN, context) if r.get("workspace_id") == context.workspace_id and r["account_id"] in allowed][:30]
    return dict(registrations=accounts, resources=sorted(resources.values(), key=lambda r:r["id"]), relationships=sorted(relationships.values(), key=lambda r:r["id"]), coverage=coverage, last_runs=runs,
        observation_only=True, truncated=truncated_resources or truncated_relationships,
        truncation={"resources":truncated_resources,"relationships":truncated_relationships,"resource_limit":MAX_VISIBLE_RESOURCES,"relationship_limit":MAX_VISIBLE_EDGES},
        note="Observed configuration relationships are not traffic attribution or compliance. Missing resources do not establish deletion; incomplete refreshes retain the last complete collector generation. Large views are capped; filter to one account for more detail.")
