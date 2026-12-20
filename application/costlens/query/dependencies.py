"""Is a change safe? What a resource is attached to, what uses it, and whether anything still reaches it.

Every fact comes from a read-only AWS call made now, or from CloudWatch over the last 14 days. A check that could not be made is
listed as unknown; it never counts as "nothing uses it". Verdicts: stop (do not do this), care (check first), ok (nothing found that
uses it), gone (no longer exists), unknown (no detailed check for this type).
"""
from __future__ import annotations

import logging
import re
import threading
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone

from .whatif import off_minutes

DAYS, MAX_CHECKS = 14, 12
OWN = ("costlens", "costlens-lake", "costlens-build")  # the stacks this application runs on
GONE = re.compile(r"NotFound|NoSuch|ResourceNotFound|NotFoundException", re.I)
log = logging.getLogger("costlens.dependencies")


def role_clients(role: str, session=None):
    """Read-only clients in any account of the organisation, through one fixed role name set by the operator."""
    import boto3
    from botocore.config import Config
    from .. import customer
    if not re.fullmatch(r"[\w+=,.@-]{1,64}", role):
        raise ValueError("invalid role name")
    session, held, lock = session or boto3.Session(), {}, threading.Lock()
    config = Config(connect_timeout=3, read_timeout=10, retries={"max_attempts": 3})

    def client(service, account, region):
        if not re.fullmatch(r"\d{12}", account) or not re.fullmatch(r"[a-z]{2}(-[a-z]+)+-\d", region):
            raise ValueError("invalid account or Region")
        with lock:
            keys, until = held.get(account, (None, None))
            if keys is None or until < datetime.now(timezone.utc) + timedelta(minutes=5):
                raw = session.client("sts", config=config).assume_role(RoleArn=f"arn:aws:iam::{account}:role/{role}", RoleSessionName="costlens-what-if", DurationSeconds=3600, **customer.external_id())["Credentials"]
                keys, until = dict(aws_access_key_id=raw["AccessKeyId"], aws_secret_access_key=raw["SecretAccessKey"], aws_session_token=raw["SessionToken"]), raw["Expiration"]
                held[account] = keys, until
            return boto3.client(service, region_name=region, config=config, **keys)
    return client


class Look:
    """One resource being checked: AWS calls, what they showed, and what could not be read."""

    def __init__(self, clients, item: dict, action: str, off=None, zone=0, together=(), lines=(), now=None, days=DAYS):
        self.clients, self.item, self.action, self.off, self.zone, self.together = clients, item, action, off, zone, set(together)
        self.account, self.region, self.resource, self.lines = item["account"], item["region"] or "us-east-1", item["resource"], lines
        self.now, self.days = now or datetime.now(timezone.utc), days
        self.facts, self.steps, self.unknown, self.chain = [], [], [], []

    def call(self, service, operation, key=None, default=None, what="", **arguments):
        """One AWS call. A refusal or an error is written down, not hidden. A resource that does not exist raises LookupError."""
        try:
            found = getattr(self.clients(service, self.account, self.region), operation)(**arguments)
            return found.get(key, default) if key else found
        except Exception as exc:  # noqa: BLE001 - one unreadable detail must not hide the rest
            code = getattr(exc, "response", {}).get("Error", {}).get("Code", "") if isinstance(getattr(exc, "response", None), dict) else ""
            if not what:  # the resource itself: without it there is nothing to say
                if GONE.search(code):
                    raise LookupError(code) from exc
                raise
            if GONE.search(code):
                return default
            log.warning("what-if check %s.%s: %s", service, operation, code or type(exc).__name__)
            self.unknown.append(f"Could not read {what or operation.replace('_', ' ')}{' (' + code + ')' if code else ''}.")
            return default

    def metrics(self, *wanted) -> dict:
        """label -> [(time, value)] per hour over the period looked at. A series without any data is an empty list; None means it could not be read."""
        queries = [{"Id": f"m{n}", "MetricStat": {"Metric": {"Namespace": space, "MetricName": name, "Dimensions": [{"Name": k, "Value": v} for k, v in dims.items()]}, "Period": 3600, "Stat": stat}}
                   for n, (_, space, name, dims, stat) in enumerate(wanted)]
        found = self.call("cloudwatch", "get_metric_data", "MetricDataResults", None, "usage figures", MetricDataQueries=queries,
                          StartTime=self.now - timedelta(days=self.days), EndTime=self.now)
        if found is None:
            return {label: None for label, *_ in wanted}
        by = {r["Id"]: list(zip(r.get("Timestamps", []), r.get("Values", []))) for r in found}
        return {label: by.get(f"m{n}", []) for n, (label, *_) in enumerate(wanted)}

    def node(self, kind, name, state=""):
        self.chain.append({"kind": kind, "name": name, "state": state})

    def done(self, verdict, headline):
        return {"verdict": verdict, "headline": headline, "facts": self.facts, "steps": self.steps, "unknown": list(dict.fromkeys(self.unknown)), "chain": self.chain}


def _tag(tags, key="Name"):
    return next((t.get("Value") or t.get("value") for t in tags or [] if (t.get("Key") or t.get("key")) == key), None)


def _size(value: float) -> str:
    for unit in ("bytes", "KB", "MB", "GB"):
        if value < 1000 or unit == "GB":
            return f"{value:,.0f} {unit}" if unit == "bytes" or value >= 10 else f"{value:,.1f} {unit}"
        value /= 1000


def _number(value: float) -> str:
    return f"{value:,.0f}" if value >= 10 or value == int(value) else f"{value:.1f}"


def _span(series) -> int:
    """Hours between the first reading and now, at least 1."""
    return max(1, len({t for t, _ in series}))


def _since(look: Look, series) -> str:
    days = (look.now - min(t for t, _ in series)).total_seconds() / 86400
    return f"the last {round(days)} days" if days >= 1.5 else f"the last {max(1, round(days * 24))} hours"


def _owner(look: Look, tags) -> str | None:
    """Who manages it, from its tags. Returns the CloudFormation stack."""
    stack, group = _tag(tags, "aws:cloudformation:stack-name"), _tag(tags, "aws:autoscaling:groupName")
    if group:
        look.facts.append(f"It belongs to the Auto Scaling group {group}, which starts a replacement when it is stopped or deleted.")
    if stack:
        look.facts.append(f"It was created by the CloudFormation stack {stack}.")
        look.steps.append(f"Change it in the stack {stack}, not by hand. Otherwise the stack no longer matches what is running.")
    made = _tag(tags, "managed-by")
    if made and not stack:
        look.facts.append(f"Its managed-by tag says {made}, so change it there.")
    person = _tag(tags, "owner") or _tag(tags, "team")
    if person:
        look.facts.append(f"The owner tag says {person}.")
    return stack


def _own(look, stack):
    return look.done("stop", f"This is part of CostLens itself (stack {stack}). Removing it would break this site.") if stack in OWN else None


# ------------------------------------------------------------------ servers
def _server(look: Look, instance_id: str, what="the server") -> dict | None:
    found = look.call("ec2", "describe_instances", "Reservations", [], what, InstanceIds=[instance_id])
    return next((i for r in found for i in r["Instances"]), None)


def _served(look: Look, instance: dict) -> list[str]:
    """Load balancer target groups that send traffic to this server."""
    groups = look.call("elbv2", "describe_target_groups", "TargetGroups", [], "load balancer targets") or []
    ids, hits = {instance["InstanceId"], instance.get("PrivateIpAddress")}, []
    for g in [g for g in groups if g.get("TargetType") in ("instance", "ip")][:25]:
        for t in look.call("elbv2", "describe_target_health", "TargetHealthDescriptions", [], "load balancer targets", TargetGroupArn=g["TargetGroupArn"]) or []:
            if t["Target"]["Id"] in ids:
                name = (g.get("LoadBalancerArns") or ["no load balancer"])[0].split("/")[2 if g.get("LoadBalancerArns") else 0]
                hits.append(f"{name} ({t['TargetHealth']['State']})")
    return hits


def _activity(look: Look, instance_id: str) -> dict:
    d = {"InstanceId": instance_id}
    m = look.metrics(("cpu", "AWS/EC2", "CPUUtilization", d, "Average"), ("in", "AWS/EC2", "NetworkIn", d, "Sum"), ("out", "AWS/EC2", "NetworkOut", d, "Sum"))
    cpu, received, sent = m["cpu"], m["in"], m["out"]
    if not cpu:
        return {"known": False, "quiet": False, "text": "CloudWatch has no readings for it in the last 14 days." if cpu == [] else ""}
    hours, average, top = _span(cpu), sum(v for _, v in cpu) / len(cpu), max(v for _, v in cpu)
    got, gave = sum(v for _, v in received or []), sum(v for _, v in sent or [])
    quiet = average <= 10 and (got + gave) / hours * 24 <= 5_000_000  # the limits AWS Trusted Advisor uses for low use
    return {"known": True, "quiet": quiet, "cpu": cpu, "received": got, "hours": hours,
            "text": f"In {_since(look, cpu)} its processor ran at {average:.1f}% on average (busiest hour {top:.1f}%), and it received {_size(got)} and sent {_size(gave)} over the network."}


def _open_ports(look: Look, groups: list[str]) -> list[str] | None:
    if not groups:
        return []
    found = look.call("ec2", "describe_security_groups", "SecurityGroups", None, "firewall rules", GroupIds=groups)
    if found is None:
        return None
    ports = []
    for rule in (r for g in found for r in g["IpPermissions"]):
        if any(x.get("CidrIp") == "0.0.0.0/0" for x in rule.get("IpRanges", [])) or any(x.get("CidrIpv6") == "::/0" for x in rule.get("Ipv6Ranges", [])):
            low, high = rule.get("FromPort"), rule.get("ToPort")
            ports.append("all ports" if low is None or low == -1 else str(low) if low == high else f"{low}-{high}")
    return sorted(set(ports))


def server(look: Look):
    i = _server(look, look.resource.rsplit("/", 1)[-1], "")
    if not i:
        raise LookupError("instance")
    name, state = _tag(i.get("Tags")) or i["InstanceId"], i["State"]["Name"]
    if state == "terminated":
        raise LookupError("terminated")
    look.node("Server", name, state)
    stack = _owner(look, i.get("Tags"))
    served, use = _served(look, i), _activity(look, i["InstanceId"])
    if use["text"]:
        look.facts.append(use["text"])
    for x in served:
        look.node("Load balancer", x, "sends traffic to it")
    disks = [b["Ebs"] | {"at": b["DeviceName"]} for b in i.get("BlockDeviceMappings", []) if "Ebs" in b]
    kept = [d["VolumeId"] for d in disks if not d.get("DeleteOnTermination")]
    if look.action == "delete":
        look.facts.append(f"{len(disks) - len(kept)} of its {len(disks)} disks are deleted with it." + (f" {', '.join(kept)} stays and keeps costing money." if kept else " Their data is lost unless you take a snapshot."))
        look.steps.insert(0, "Take a snapshot of its disks first.")
        if look.call("ec2", "describe_instance_attribute", "DisableApiTermination", {}, "deletion protection", InstanceId=i["InstanceId"], Attribute="disableApiTermination").get("Value"):
            look.facts.append("Deletion protection is on, so AWS refuses until it is switched off.")
    else:
        look.facts.append("It can be started again with the same disks. Its private address stays; a public address that is not an Elastic IP changes.")
    if i.get("SourceDestCheck") is False:
        look.facts.append("It may forward traffic for other servers (its source check is off), so others can lose their connection too.")
    own = _own(look, stack)
    if own:
        return own
    busy = []
    if look.action == "hours" and look.off and use.get("cpu"):
        off = off_minutes(look.off, look.zone)
        quiet_hours = [(t, v) for t, v in use["cpu"] if off[t.astimezone(timezone.utc).weekday() * 24 + t.astimezone(timezone.utc).hour] >= 30]
        busy = [v for _, v in quiet_hours if v > 10]
        look.facts.append(f"In the hours you would switch it off, the processor went above 10% in {len(busy)} of {len(quiet_hours)} hours." if quiet_hours else "There are no readings yet for the hours you would switch it off.")
    if state == "stopped":
        return look.done("care", f"{name} is already stopped. Only its disks and fixed IP addresses cost money now.")
    if look.action == "type":
        look.steps.append("Stop it, change the type and start it again. Plan a few minutes of downtime.")
        return look.done("care", f"{name} has to be stopped for a few minutes to change its type." + (f" It now gets traffic from {', '.join(served)}." if served else ""))
    if served:
        look.steps.insert(0, "Take it out of the load balancer first and watch for errors.")
        return look.done("stop", f"{name} is in use: {', '.join(served)} sends traffic to it.")
    if busy:
        return look.done("stop", f"{name} does work in the hours you would switch it off.")
    if use["known"] and not use["quiet"]:
        return look.done("stop", f"{name} is running and busy. Something uses it.")
    if use["known"]:
        look.steps.append("Stop it for a week before you delete it. If nobody notices, delete it." if look.action == "delete" else "Ask the owner, then switch it off and watch for a day.")
        return look.done("care", f"{name} is running but nearly idle. No load balancer sends traffic to it.")
    return look.done("care", f"{name} is running, and there is not enough usage data to say if it is needed.")


def disk(look: Look):
    v = (look.call("ec2", "describe_volumes", "Volumes", [], VolumeIds=[look.resource.rsplit("/", 1)[-1]]) or [None])[0]
    if not v:
        raise LookupError("volume")
    vid, name = v["VolumeId"], _tag(v.get("Tags")) or v["VolumeId"]
    look.node("Disk", f"{name}, {v['Size']} GB {v['VolumeType']}", "attached" if v["Attachments"] else "not attached")
    stack = _owner(look, v.get("Tags"))
    m = look.metrics(("read", "AWS/EBS", "VolumeReadOps", {"VolumeId": vid}, "Sum"), ("write", "AWS/EBS", "VolumeWriteOps", {"VolumeId": vid}, "Sum"))
    used = (m["read"] or []) + (m["write"] or [])
    if used:
        look.facts.append(f"In {_since(look, used)} it was read {_number(sum(x for _, x in m['read'] or []))} times and written {_number(sum(x for _, x in m['write'] or []))} times.")
    elif m["read"] is not None:
        look.facts.append("Nothing read or wrote it in the last 14 days.")
    copies = look.call("ec2", "describe_snapshots", "Snapshots", None, "its snapshots", OwnerIds=["self"], Filters=[{"Name": "volume-id", "Values": [vid]}])
    if copies is not None:
        newest = max((s["StartTime"] for s in copies), default=None)
        look.facts.append(f"It has {len(copies)} snapshot{'s' if len(copies) != 1 else ''}" + (f"; the newest is from {newest.day} {newest:%B}." if newest else ", so deleting it loses the data for good."))
    own = _own(look, stack)
    if own:
        return own
    if v["Attachments"]:
        a = v["Attachments"][0]
        i = _server(look, a["InstanceId"]) or {}
        owner, state = _tag(i.get("Tags")) or a["InstanceId"], i.get("State", {}).get("Name", "unknown")
        system = a.get("Device") == i.get("RootDeviceName")
        look.node("Server", owner, state)
        for x in _served(look, i) if i else []:
            look.node("Load balancer", x, "sends traffic to it")
        look.facts.insert(0, f"It is {'the system disk' if system else 'a data disk'} of the server {owner} ({a['InstanceId']}), which is {state}.")
        if look.action == "type":
            return look.done("ok", f"This can be changed while {owner} keeps running.")
        if a["InstanceId"] in look.together:
            return look.done("care", f"It goes together with its server {owner}, which you also chose. See that server first.")
        look.steps.insert(0, f"Decide about the server {owner} first. " + ("This disk is deleted with it." if a.get("DeleteOnTermination") else "This disk stays when the server is deleted, so delete it afterwards."))
        return look.done("stop", f"You cannot delete it now: it is attached to {owner}." + (" It is the system disk, so the server cannot run without it." if system else " AWS refuses to delete an attached disk."))
    look.node("Nothing", "no server uses it")
    if look.action == "type":
        return look.done("ok", "Nothing uses it, so the change is safe. Consider deleting it instead.")
    if copies == [] or copies is None:
        look.steps.insert(0, "Take a snapshot first. It costs less than the disk, and you can restore from it.")
    return look.done("ok", "Nothing is attached to it. It is safe to delete once you have a snapshot." if not copies else "Nothing is attached to it, and a snapshot exists.")


def snapshot(look: Look):
    sid = look.resource.rsplit("/", 1)[-1]
    s = (look.call("ec2", "describe_snapshots", "Snapshots", [], SnapshotIds=[sid]) or [None])[0]
    if not s:
        raise LookupError("snapshot")
    look.node("Snapshot", _tag(s.get("Tags")) or sid, f"{s['VolumeSize']} GB, {s['StartTime']:%d %b %Y}")
    stack = _owner(look, s.get("Tags"))
    images = look.call("ec2", "describe_images", "Images", None, "server images", Owners=["self"], Filters=[{"Name": "block-device-mapping.snapshot-id", "Values": [sid]}])
    source = look.call("ec2", "describe_volumes", "Volumes", [], "its source disk", VolumeIds=[s["VolumeId"]]) if s.get("VolumeId", "vol-ffffffff") != "vol-ffffffff" else []
    look.facts.append("The disk it was made from still exists." if source else "The disk it was made from is gone, so this can be the last copy of that data.")
    if images:
        for x in images:
            look.node("Server image", x.get("Name") or x["ImageId"], "needs this snapshot")
        return look.done("stop", f"The server image {images[0].get('Name') or images[0]['ImageId']} needs it. AWS refuses to delete it while the image exists.")
    return _own(look, stack) or look.done("care" if not source else "ok", "It can be the last copy of a deleted disk. Ask who owned it first." if not source else "No server image uses it, and its disk still exists.")


# ------------------------------------------------------------------ network
def _records(look: Look, *targets) -> list[str] | None:
    """DNS names in Route 53 that point to an address or a load balancer."""
    zones = look.call("route53", "list_hosted_zones", "HostedZones", None, "DNS records")
    if zones is None:
        return None
    wanted, hits = {str(t).lower().rstrip(".") for t in targets if t}, []
    for z in zones[:20]:
        for r in look.call("route53", "list_resource_record_sets", "ResourceRecordSets", [], "DNS records", HostedZoneId=z["Id"]) or []:
            values = [v["Value"] for v in r.get("ResourceRecords", [])] + [r.get("AliasTarget", {}).get("DNSName", "")]
            if any(v.lower().rstrip(".").removeprefix("dualstack.") in wanted for v in values):
                hits.append(r["Name"].rstrip("."))
    return hits


def _dns(look: Look, *targets) -> list[str]:
    names = _records(look, *targets)
    if names:
        look.node("DNS name", ", ".join(names[:3]), "points here")
        look.facts.append(f"The DNS name {', '.join(names[:3])} points to it. Change that first, or visitors get an error.")
    elif names == []:
        look.facts.append("No DNS name in Route 53 in this account points to it.")
    return names or []


def address(look: Look):
    """A public IP address, from its allocation or from the network interface that holds it."""
    rid, elastic, eni, public = look.resource.rsplit("/", 1)[-1], None, None, None
    if rid.startswith("eipalloc-"):
        elastic = (look.call("ec2", "describe_addresses", "Addresses", [], AllocationIds=[rid]) or [None])[0]
        if not elastic:
            raise LookupError("address")
        public, held = elastic["PublicIp"], elastic.get("NetworkInterfaceId")
        eni = (look.call("ec2", "describe_network_interfaces", "NetworkInterfaces", [], "its network interface", NetworkInterfaceIds=[held]) or [None])[0] if held else None
    else:
        eni = (look.call("ec2", "describe_network_interfaces", "NetworkInterfaces", [], NetworkInterfaceIds=[rid]) or [None])[0]
        if not eni:
            raise LookupError("interface")
        public = eni.get("Association", {}).get("PublicIp")
    look.node("Public IP address", public or rid, "attached" if eni else "not attached")
    stack = _owner(look, (elastic or {}).get("Tags") or (eni or {}).get("TagSet"))
    own = _own(look, stack)
    if own:
        return own
    if not eni:
        names = _dns(look, public)
        look.node("Nothing", "no server or load balancer uses it")
        look.facts.append("It is attached to nothing, so no request can reach anything through it. AWS charges for it all the same.")
        look.steps.append("Check that no partner or firewall has this address on an allow list. You cannot get the same address back.")
        return look.done("stop", f"{names[0]} still points to this address.") if names else look.done("ok", "Nothing uses this address. It is safe to release.")
    kind, instance_id = eni.get("InterfaceType", "interface"), eni.get("Attachment", {}).get("InstanceId")
    if instance_id:
        i = _server(look, instance_id) or {}
        name, state = _tag(i.get("Tags")) or instance_id, i.get("State", {}).get("Name", "unknown")
        look.node("Server", name, state)
        use, ports = _activity(look, instance_id), _open_ports(look, [g["GroupId"] for g in eni.get("Groups", [])])
        if ports is not None:
            look.facts.append(f"Its firewall lets the whole internet in on {', '.join(ports)}." if ports else "Its firewall lets nobody in from the whole internet, so this address is used only for outgoing traffic or by listed addresses.")
        if use["text"]:
            look.facts.append(use["text"])
        logs = look.call("ec2", "describe_flow_logs", "FlowLogs", None, "flow logs", Filters=[{"Name": "resource-id", "Values": [eni["NetworkInterfaceId"], eni["SubnetId"], eni["VpcId"]]}])
        if logs == []:
            look.unknown.append("Who sends the requests is not known, because VPC flow logs are off. The traffic above is all network traffic of the server.")
        names = _dns(look, public)
        look.steps += [f"Give {name} another way out (a NAT gateway or a VPC endpoint) if it needs the internet.", "You need another way to log in, such as Session Manager."]
        if names or use["known"] and not use["quiet"]:
            return look.done("stop", f"It is attached to the server {name}, which is {state} and has traffic.")
        return look.done("care", f"It is attached to the server {name}, which is {state}" + (" but has almost no traffic." if use["known"] else ". There is not enough usage data to say more."))
    text = eni.get("Description", "")
    owner = re.sub(r"^(ELB|Interface for NAT Gateway) ?", "", text) or kind
    what = "NAT gateway" if kind == "nat_gateway" else "Load balancer" if text.startswith("ELB ") else kind.replace("_", " ").capitalize()
    look.node(what, owner, eni.get("Status", ""))
    return look.done("stop", f"It belongs to the {what[0].lower() + what[1:] if what != 'NAT gateway' else what} {owner}. It cannot be removed on its own. Look at that first.")


def balancer(look: Look):
    b = (look.call("elbv2", "describe_load_balancers", "LoadBalancers", [], LoadBalancerArns=[look.resource]) or [None])[0]
    if not b:
        raise LookupError("load balancer")
    look.node("Load balancer", b["LoadBalancerName"], b["State"]["Code"])
    tags = (look.call("elbv2", "describe_tags", "TagDescriptions", [], "its tags", ResourceArns=[look.resource]) or [{}])[0].get("Tags")
    stack, short = _owner(look, tags), look.resource.split("loadbalancer/")[-1]
    network = b["Type"] == "network"
    m = look.metrics(("n", "AWS/NetworkELB" if network else "AWS/ApplicationELB", "NewFlowCount" if network else "RequestCount", {"LoadBalancer": short}, "Sum"))["n"]
    total = sum(v for _, v in m or [])
    if m is not None:
        look.facts.append(f"It handled {_number(total)} {'connections' if network else 'requests'} in {_since(look, m) if m else 'the last 14 days'}.")
    healthy = 0
    for g in look.call("elbv2", "describe_target_groups", "TargetGroups", [], "its targets", LoadBalancerArn=look.resource) or []:
        health = look.call("elbv2", "describe_target_health", "TargetHealthDescriptions", [], "its targets", TargetGroupArn=g["TargetGroupArn"]) or []
        ok = sum(t["TargetHealth"]["State"] == "healthy" for t in health)
        healthy += ok
        look.node("Targets", g["TargetGroupName"], f"{ok} of {len(health)} healthy")
    names = _dns(look, b["DNSName"])
    own = _own(look, stack)
    if own:
        return own
    if b.get("Type") and total:
        return look.done("stop", f"It is in use: {_number(total)} {'connections' if network else 'requests'} in the last 14 days.")
    if m is None:
        return look.done("care", "Its traffic could not be read, so check it before you delete it.")
    return look.done("care" if names or healthy else "ok", "It had no requests, but " + (f"{names[0]} still points to it." if names else "working servers are still behind it.") if names or healthy else "It had no requests in 14 days, and nothing healthy is behind it.")


def nat(look: Look):
    nid = look.resource.rsplit("/", 1)[-1]
    n = (look.call("ec2", "describe_nat_gateways", "NatGateways", [], NatGatewayIds=[nid]) or [None])[0]
    if not n or n["State"] == "deleted":
        raise LookupError("nat")
    look.node("NAT gateway", _tag(n.get("Tags")) or nid, n["State"])
    stack = _owner(look, n.get("Tags"))
    tables = look.call("ec2", "describe_route_tables", "RouteTables", None, "route tables", Filters=[{"Name": "route.nat-gateway-id", "Values": [nid]}])
    subnets = [a["SubnetId"] for t in tables or [] for a in t["Associations"] if a.get("SubnetId")]
    if tables is not None:
        look.node("Subnets", f"{len(subnets)} subnets" if subnets else "no subnets", "reach the internet through it")
        look.facts.append(f"{len(tables)} route table{'s' if len(tables) != 1 else ''} and {len(subnets)} subnet{'s' if len(subnets) != 1 else ''} send their internet traffic through it.")
    m = look.metrics(("out", "AWS/NATGateway", "BytesOutToDestination", {"NatGatewayId": nid}, "Sum"))["out"]
    sent = sum(v for _, v in m or [])
    if m is not None:
        look.facts.append(f"It sent {_size(sent)} to the internet in {_since(look, m) if m else 'the last 14 days'}.")
    own = _own(look, stack)
    if own:
        return own
    look.steps.append("For S3 and DynamoDB traffic, a free gateway endpoint can replace it.")
    if sent > 5_000_000:
        return look.done("stop", "Private servers use it to reach the internet.")
    return look.done("care" if tables else "ok", "Routes still point to it, but almost nothing goes through it." if tables else "No route points to it and nothing goes through it.")


# ------------------------------------------------------------------ data and code
def database(look: Look):
    name = look.resource.rsplit(":", 1)[-1]
    d = (look.call("rds", "describe_db_instances", "DBInstances", [], DBInstanceIdentifier=name) or [None])[0]
    if not d:
        raise LookupError("database")
    look.node("Database", name, d["DBInstanceStatus"])
    stack = _owner(look, d.get("TagList"))
    m = look.metrics(("c", "AWS/RDS", "DatabaseConnections", {"DBInstanceIdentifier": name}, "Maximum"))["c"]
    top = max((v for _, v in m or []), default=0)
    if m:
        look.facts.append(f"The most connections at one time in {_since(look, m)} was {_number(top)}.")
    for r in d.get("ReadReplicaDBInstanceIdentifiers", []):
        look.node("Read replica", r, "copies from it")
    look.facts.append("Deletion protection is on, so AWS refuses until it is switched off." if d.get("DeletionProtection") else "Deletion protection is off.")
    look.facts.append(f"Automatic backups are kept for {d.get('BackupRetentionPeriod', 0)} days. They are removed with the database unless you keep them." if d.get("BackupRetentionPeriod") else "It has no automatic backups.")
    look.steps.append("Take a final snapshot first." if look.action == "delete" else "AWS starts it again after 7 days, so stop it on a schedule.")
    own = _own(look, stack)
    if own:
        return own
    if top or d.get("ReadReplicaDBInstanceIdentifiers"):
        return look.done("stop", "Applications are connected to it." if top else "Other databases copy from it.")
    return look.done("care", "Nobody connected to it in this time. Ask the owner, and take a snapshot." if m else "There is no usage data for it, so ask the owner first.")


def function(look: Look):
    name = look.resource.split(":function:")[-1].split(":")[0]
    f = look.call("lambda", "get_function_configuration", FunctionName=name)
    look.node("Function", name, f.get("State", "") or "ready")
    tags = look.call("lambda", "list_tags", "Tags", {}, "its tags", Resource=f["FunctionArn"]) or {}
    stack = _owner(look, [{"Key": k, "Value": v} for k, v in tags.items()])
    m = look.metrics(("n", "AWS/Lambda", "Invocations", {"FunctionName": name}, "Sum"))["n"]
    runs = sum(v for _, v in m or [])
    if m is not None:
        look.facts.append(f"It ran {_number(runs)} times in {_since(look, m) if m else 'the last 14 days'}.")
    for s in look.call("lambda", "list_event_source_mappings", "EventSourceMappings", [], "its triggers", FunctionName=name) or []:
        look.node("Trigger", s.get("EventSourceArn", "").split(":")[-1], s.get("State", ""))
    policy = look.call("lambda", "get_policy", "Policy", "", "its callers", FunctionName=name) or ""
    callers = sorted(set(re.findall(r'"Service":"([a-z0-9.-]+)\.amazonaws\.com"', policy)))
    if callers:
        look.node("Callers", ", ".join(callers), "may start it")
    return _own(look, stack) or (look.done("stop", f"It is in use: it ran {_number(runs)} times.") if runs else look.done("care", "It did not run in this time" + (f", but {', '.join(callers)} can still start it." if callers else ".")))


def table(look: Look):
    name = look.resource.rsplit("/", 1)[-1]
    t = look.call("dynamodb", "describe_table", "Table", TableName=name)
    look.node("Table", name, f"{t.get('ItemCount', 0):,} items")
    stack = _owner(look, look.call("dynamodb", "list_tags_of_resource", "Tags", [], "its tags", ResourceArn=t["TableArn"]))
    m = look.metrics(("r", "AWS/DynamoDB", "ConsumedReadCapacityUnits", {"TableName": name}, "Sum"), ("w", "AWS/DynamoDB", "ConsumedWriteCapacityUnits", {"TableName": name}, "Sum"))
    read, wrote = (sum(v for _, v in m[k] or []) for k in "rw")
    if m["r"] is not None:
        look.facts.append(f"It used {_number(read)} read units and {_number(wrote)} write units in {_since(look, (m['r'] or []) + (m['w'] or [])) if m['r'] or m['w'] else 'the last 14 days'}.")
    backup = look.call("dynamodb", "describe_continuous_backups", "ContinuousBackupsDescription", {}, "its backups", TableName=name) or {}
    on = backup.get("PointInTimeRecoveryDescription", {}).get("PointInTimeRecoveryStatus") == "ENABLED"
    look.facts.append("Point-in-time backup is on." if on else "Point-in-time backup is off, so deleted data cannot be restored.")
    return _own(look, stack) or (look.done("stop", "Applications read or write it.") if read or wrote else look.done("care", "Nothing read or wrote it in this time. Export the data before you delete it."))


def bucket(look: Look):
    name = look.resource.split(":::")[-1]
    place = look.call("s3", "get_bucket_location", Bucket=name)
    look.region = place.get("LocationConstraint") or "us-east-1"
    tags = look.call("s3", "get_bucket_tagging", "TagSet", [], "its tags", Bucket=name)
    count = look.call("cloudwatch", "get_metric_statistics", "Datapoints", None, "its size", Namespace="AWS/S3", MetricName="NumberOfObjects", Period=86400, Statistics=["Average"],
                      Dimensions=[{"Name": "BucketName", "Value": name}, {"Name": "StorageType", "Value": "AllStorageTypes"}], StartTime=self_start(look, 4), EndTime=look.now)
    files = int(max(count, key=lambda p: p["Timestamp"])["Average"]) if count else None
    look.node("Bucket", name, f"{files:,} files" if files is not None else "")
    stack = _owner(look, tags)
    asked = [x for x in look.lines if "Requests" in x["usage_type"]]
    if asked:
        last = max(x["last"] for x in asked)
        look.facts.append(f"The bill shows requests to it up to {last}:00 UTC, so something still reads, writes or lists it.")
    told = look.call("s3", "get_bucket_notification_configuration", None, {}, "its notifications", Bucket=name) or {}
    for kind in ("TopicConfigurations", "QueueConfigurations", "LambdaFunctionConfigurations"):
        if told.get(kind):
            look.node("Trigger", kind.replace("Configurations", "").lower(), "starts when a file arrives")
    trails = [t["Name"] for t in look.call("cloudtrail", "describe_trails", "trailList", [], "audit trails") or [] if t.get("S3BucketName") == name]
    if trails:
        look.node("Audit trail", ", ".join(trails), "writes here")
    policy = look.call("s3", "get_bucket_policy", "Policy", "", "its access policy", Bucket=name) or ""
    services = sorted(set(re.findall(r"([a-z0-9.-]+)\.amazonaws\.com", policy)))
    if services:
        look.node("AWS services", ", ".join(services[:4]), "have access")
    keeps = look.call("s3", "get_bucket_versioning", "Status", "", "versioning", Bucket=name) == "Enabled"
    look.facts.append("Versioning is on, so old versions also have to be deleted, and they cost money too." if keeps else "Versioning is off: a deleted file is gone.")
    own = _own(look, stack)
    if own:
        return own
    if trails:
        return look.done("stop", f"The audit trail {trails[0]} writes to it.")
    return look.done("care", "Something still uses it. Find out who before you delete files." if asked else "No requests are in the bill, but check who owns the data first.")


def self_start(look: Look, days: int):
    return look.now - timedelta(days=days)


def key(look: Look):
    k = look.call("kms", "describe_key", "KeyMetadata", KeyId=look.resource)
    names = [a["AliasName"] for a in look.call("kms", "list_aliases", "Aliases", [], "its names", KeyId=look.resource) or []]
    look.node("Encryption key", names[0] if names else k["KeyId"], k["KeyState"])
    if k.get("Description"):
        look.facts.append(f"Its description says: {k['Description'][:160]}")
    if k.get("MultiRegion"):
        look.facts.append("It is a multi-Region key: each copy in another Region is charged separately, and the copies must be deleted before the main key.")
    grants = look.call("kms", "list_grants", "Grants", [], "who may use it", KeyId=look.resource) or []
    who = sorted({g.get("GranteePrincipal", "").split(".")[0].split("/")[-1] for g in grants})
    if who:
        look.node("Users", ", ".join(who[:4]), "may use it")
    used = _events(look, k["Arn"], used=True)
    if used:
        e = used[0]
        look.facts.append(f"Last use in the AWS event history: {e['EventName']} by {e.get('Username') or e.get('EventSource', '').split('.')[0]} on {e['EventTime']:%d %B %H:%M} UTC.")
        return look.done("stop", "It was used recently. Data locked with it can never be opened again once the key is deleted.")
    look.steps.append("Disable the key first and wait a few weeks. A disabled key can be switched on again; a deleted key cannot.")
    return look.done("care", "No recent use was found, but data that was locked with it in the past still needs it.")


def _events(look: Look, name: str, used=False) -> list[dict]:
    found = look.call("cloudtrail", "lookup_events", "Events", [], "the AWS event history", LookupAttributes=[{"AttributeKey": "ResourceName", "AttributeValue": name}], MaxResults=50) or []
    return [e for e in found if e["EventName"] in ("Decrypt", "Encrypt", "GenerateDataKey", "GenerateDataKeyWithoutPlaintext", "ReEncrypt", "Sign")] if used else [e for e in found if e.get("ReadOnly") != "true"]


def endpoint(look: Look):
    e = (look.call("ec2", "describe_vpc_endpoints", "VpcEndpoints", [], VpcEndpointIds=[look.resource.rsplit("/", 1)[-1]]) or [None])[0]
    if not e:
        raise LookupError("endpoint")
    look.node("VPC endpoint", e["ServiceName"].split(".")[-1], e["State"])
    look.node("Network", e["VpcId"], f"{len(e.get('SubnetIds', []))} subnets")
    stack = _owner(look, e.get("Tags"))
    return _own(look, stack) or look.done("care", f"Servers in {e['VpcId']} reach {e['ServiceName'].split('.')[-1]} privately through it. Without it they need another way out.")


def model(look: Look):
    name = look.resource.rsplit("/", 1)[-1]
    look.node("AI model", name)
    m = look.metrics(("n", "AWS/Bedrock", "Invocations", {"ModelId": name}, "Sum"))["n"]
    calls = sum(v for _, v in m or [])
    if m is not None:
        look.facts.append(f"It was called {_number(calls)} times in {_since(look, m) if m else 'the last 14 days'}.")
    for who in look.item.get("callers") or []:
        look.node("Caller", who, "uses it")
    ours = any("costlens" in w.lower() for w in look.item.get("callers") or [])
    if ours:
        return look.done("stop", "CostLens uses this model to answer questions.")
    return look.done("stop", f"It is in use: {_number(calls)} calls.") if calls else look.done("care", "No calls were found in this time.")


def other(look: Look):
    """No detailed check for this type: who changed it last, which stack owns it, and how recently the bill shows use."""
    name = look.item["name"]
    look.node(look.item.get("kind") or "Resource", name)
    stack = None
    if look.resource:
        short = look.resource.split(":")[-1].split("/")[-1] or look.resource
        owned = look.call("cloudformation", "describe_stack_resources", "StackResources", [], "its stack", PhysicalResourceId=short) if re.fullmatch(r"[A-Za-z0-9_.:/-]{1,256}", short) else []
        look.unknown = [u for u in look.unknown if not u.startswith("Could not read its stack")]  # AWS answers with an error when no stack owns it
        stack = next((r["StackName"] for r in owned or [] if r.get("PhysicalResourceId") == short), None)
        if stack:
            look.facts.append(f"It was created by the CloudFormation stack {stack}.")
            look.steps.append(f"Change it in the stack {stack}, not by hand.")
        changed = _events(look, short)
        if changed:
            e = changed[0]
            look.facts.append(f"Last change: {e['EventName']} by {e.get('Username') or 'an AWS service'} on {e['EventTime']:%d %B %H:%M} UTC.")
    if look.lines:
        look.facts.append(f"The bill shows use up to {max(x['last'] for x in look.lines)}:00 UTC.")
    own = _own(look, stack)
    if own:
        return own
    look.unknown.append("CostLens has no detailed check for this type yet, so ask the owner before you change it.")
    return look.done("unknown", "It is still being used, according to the bill." if look.lines else "Nothing more is known about it.")


CHECKS = [(r"^i-", server), (r"^vol-", disk), (r"snapshot/snap-|^snap-", snapshot), (r"eipalloc-|/eni-", address), (r":elasticloadbalancing:.*loadbalancer/(app|net|gwy)/", balancer), (r"natgateway/nat-", nat),
          (r":rds:.*:db:", database), (r":lambda:.*:function:", function), (r":dynamodb:.*:table/", table), (r":kms:.*:key/", key), (r"vpc-endpoint/vpce-|^vpce-", endpoint), (r":bedrock:.*(inference-profile|model)/", model)]


def check(clients, item: dict, action: str, **more) -> dict:
    """One resource: {verdict, headline, facts, steps, unknown, chain}."""
    look = Look(clients, item, "delete" if action in ("none", "percent") else action, **more)
    run = next((f for pattern, f in CHECKS if re.search(pattern, item["resource"])), bucket if item.get("code") == "AmazonS3" and item["resource"] else other)
    try:
        return {**run(look), "id": item["id"], "name": item["name"]}
    except LookupError:
        return {"id": item["id"], "name": item["name"], "verdict": "gone", "headline": "It no longer exists in AWS. The bill is some hours behind, so it is still listed here.", "facts": [], "steps": [], "unknown": [], "chain": []}
    except Exception as exc:  # noqa: BLE001 - one resource must not stop the others
        refused = re.search(r"AccessDenied|Unauthorized|Forbidden", str(getattr(exc, "response", "")) + str(exc))
        log.warning("what-if check failed for %s: %s", item["resource"][:80], type(exc).__name__)
        return {"id": item["id"], "name": item["name"], "verdict": "unknown", "headline": "It could not be checked in AWS.", "facts": [], "steps": [],
                "unknown": [f"AWS did not let CostLens read this account ({type(exc).__name__}). It needs the read-only role." if refused else f"The check stopped with {type(exc).__name__}."], "chain": []}


def check_all(clients, items: list[dict], action: str, **more) -> list[dict]:
    with ThreadPoolExecutor(6) as pool:
        together = [i["resource"] for i in items] if action == "delete" else []
        lines = more.pop("lines", {})
        return list(pool.map(lambda i: check(clients, i, action, together=together, lines=lines.get(i["id"], ()), **more), items[:MAX_CHECKS]))


def names(clients, places: list) -> dict:
    """Name tags: the last part of a resource ID -> its name, so people see checkout-api and not only i-0ee0…"""
    found = {}

    def read(place):
        try:
            pages = clients("resourcegroupstaggingapi", *place).get_paginator("get_resources").paginate(TagFilters=[{"Key": "Name"}], PaginationConfig={"MaxItems": 2000})
            return [(r["ResourceARN"].split(":")[-1].split("/")[-1], _tag(r["Tags"])) for page in pages for r in page["ResourceTagMappingList"]]
        except Exception as exc:  # noqa: BLE001 - names are a convenience; the IDs are always shown
            log.warning("names in %s: %s", place, type(exc).__name__)
            return []
    with ThreadPoolExecutor(6) as pool:
        for pairs in pool.map(read, places[:20]):
            found.update({k: v[:120] for k, v in pairs if v})
    return found


def stopped(clients, places: list) -> tuple[list[dict], list]:
    """Stopped servers with what stays with them: disks and fixed IP addresses. Their cost comes from the bill, not from here."""
    def read(place):
        ec2 = clients("ec2", *place)
        pages = ec2.get_paginator("describe_instances").paginate(Filters=[{"Name": "instance-state-name", "Values": ["stopping", "stopped"]}], PaginationConfig={"MaxItems": 1000})
        found = [i for page in pages for r in page["Reservations"] for i in r["Instances"]]
        fixed = {}
        for a in ec2.describe_addresses()["Addresses"] if found else []:
            if a.get("InstanceId") and a.get("AllocationId"):
                fixed.setdefault(a["InstanceId"], []).append(a["AllocationId"])
        out = []
        for i in found:
            since = re.search(r"\((\d{4}-\d\d-\d\d)", i.get("StateTransitionReason") or "")
            out.append({"id": i["InstanceId"], "name": _tag(i.get("Tags")) or i["InstanceId"], "type": i.get("InstanceType", ""), "account": place[0], "region": place[1], "since": since[1] if since else None,
                        "disks": [b["Ebs"]["VolumeId"] for b in i.get("BlockDeviceMappings", []) if "Ebs" in b], "addresses": fixed.get(i["InstanceId"], [])})
        return out

    def safe(place):
        try:
            return read(place), None
        except Exception as exc:  # noqa: BLE001 - one closed account or Region does not hide the others
            log.warning("stopped servers in %s: %s", place, type(exc).__name__)
            return [], place
    with ThreadPoolExecutor(8) as pool:
        results = list(pool.map(safe, places[:100]))
    return [i for found, _ in results for i in found], [p for _, p in results if p]


def trails(clients, account: str, region: str) -> dict:
    """CloudTrail as a whole: which trails exist, and which one is an extra, paid copy."""
    look = Look(clients, {"account": account, "region": region, "resource": "", "id": "cloudtrail", "name": "CloudTrail"}, "stop")
    found = look.call("cloudtrail", "describe_trails", "trailList", None, "audit trails")
    if found is None:
        return {**look.done("unknown", "The trails of this account could not be read."), "id": "cloudtrail", "name": "CloudTrail"}
    for t in found:
        look.node("Trail", t["Name"], "all Regions" if t.get("IsMultiRegionTrail") else t.get("HomeRegion", ""))
        look.facts.append(f"{t['Name']} writes to the bucket {t.get('S3BucketName', '')}" + (" for the whole organisation." if t.get("IsOrganizationTrail") else "."))
    if not found:
        text = f"There is no trail in {region}, so there is nothing to stop. AWS keeps 90 days of event history for free; a first trail in S3 would keep it longer."
        return {**look.done("ok", text), "id": "cloudtrail", "name": "CloudTrail"}
    if len(found) == 1:
        return {**look.done("stop", f"{found[0]['Name']} is the only trail. Without it you lose the audit record after 90 days."), "id": "cloudtrail", "name": "CloudTrail"}
    look.steps.append("Keep the trail that covers all Regions, and stop the extra one.")
    return {**look.done("care", f"There are {len(found)} trails. Only the first copy of the management events is free, so an extra trail can be stopped."), "id": "cloudtrail", "name": "CloudTrail"}
