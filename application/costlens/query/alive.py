"""Which recommended resources still exist.

The bill and the AWS recommendation exports are up to a day or two behind, so they still name things that are already deleted. Before
Optimize shows a recommendation, the resource is looked up in AWS, read-only. A resource is left out only when AWS clearly says that it is
gone. When AWS cannot be asked, or CostLens has no lookup for the type, the recommendation stays.
"""
from __future__ import annotations

import logging
import re
from concurrent.futures import ThreadPoolExecutor

from .dependencies import GONE

MAX_RESOURCES, BATCH = 400, 150
log = logging.getLogger("costlens.alive")
ENDED = {"terminated", "shutting-down", "deleted", "deleting", "PendingDeletion", "PendingReplicaDeletion", "DELETING", "INACTIVE"}
# Looked up together: ID prefix -> (operation, filter name, list in the answer, ID field). An ID that does not come back does not exist.
BATCHES = {"vol": ("describe_volumes", "volume-id", "Volumes", "VolumeId"), "snap": ("describe_snapshots", "snapshot-id", "Snapshots", "SnapshotId"), "nat": ("describe_nat_gateways", "nat-gateway-id", "NatGateways", "NatGatewayId"),
           "eipalloc": ("describe_addresses", "allocation-id", "Addresses", "AllocationId"), "eni": ("describe_network_interfaces", "network-interface-id", "NetworkInterfaces", "NetworkInterfaceId"),
           "vpce": ("describe_vpc_endpoints", "vpc-endpoint-id", "VpcEndpoints", "VpcEndpointId"), "i": ("describe_instances", "instance-id", "Reservations", "InstanceId")}
# Looked up one by one: pattern -> (service, operation, arguments from the ARN, path to the state or None).
SINGLE = ((r":kms:.*:key/", "kms", "describe_key", lambda a: {"KeyId": a}, ("KeyMetadata", "KeyState")),
          (r":lambda:.*:function:", "lambda", "get_function_configuration", lambda a: {"FunctionName": a.split(":function:")[1].split(":")[0]}, None),
          (r":rds:.*:db:", "rds", "describe_db_instances", lambda a: {"DBInstanceIdentifier": a.split(":db:")[1]}, None),
          (r":rds:.*:cluster:", "rds", "describe_db_clusters", lambda a: {"DBClusterIdentifier": a.split(":cluster:")[1]}, None),
          (r":dynamodb:.*:table/", "dynamodb", "describe_table", lambda a: {"TableName": a.split(":table/")[1].split("/")[0]}, ("Table", "TableStatus")),
          (r":secretsmanager:.*:secret:", "secretsmanager", "describe_secret", lambda a: {"SecretId": a}, ("DeletedDate",)),
          (r":loadbalancer/(app|net|gwy)/", "elbv2", "describe_load_balancers", lambda a: {"LoadBalancerArns": [a]}, None),
          (r":elasticloadbalancing:.*:loadbalancer/[^/]+$", "elb", "describe_load_balancers", lambda a: {"LoadBalancerNames": [a.split("/")[-1]]}, None),
          (r":elasticfilesystem:.*file-system/fs-", "efs", "describe_file_systems", lambda a: {"FileSystemId": a.split("/")[-1]}, None),
          (r":fsx:.*file-system/fs-", "fsx", "describe_file_systems", lambda a: {"FileSystemIds": [a.split("/")[-1]]}, None),
          (r":network-firewall:.*:firewall/", "network-firewall", "describe_firewall", lambda a: {"FirewallArn": a}, ("FirewallStatus", "Status")))
# Findings about everything of one kind in a Region ("public IP addresses in Frankfurt"): is there anything left of that kind?
KINDS = {"EBS volumes": "vol", "EBS snapshots": "snap", "NAT gateways": "nat", "CPU credits": "i", "Public IPv4": "ip"}

CHARGES = (("PublicIPv4", "ip"), ("ElasticIP", "ip"), ("EBS:Snapshot", "snap"), ("EBS:Volume", "vol"), ("NatGateway", "nat"), ("CPUCredits", "i"))  # the same, named by its charge in the bill


def target(rec: dict):
    """(kind of lookup, what to look up) of one recommendation, or None when CostLens has no lookup for it."""
    arn, rid, region = rec.get("resource_arn") or "", str(rec.get("resource_id") or ""), rec.get("region") or ""
    account = str(rec.get("account_id") or "")
    if not re.fullmatch(r"\d{12}", account):
        return None
    if arn.startswith("arn:aws:s3:::") or rec.get("service") == "s3" and re.fullmatch(r"[a-z0-9][a-z0-9.-]{1,61}[a-z0-9]", rid):
        return "bucket", (account, (arn[13:] or rid).split("/")[0])
    if not re.fullmatch(r"[a-z]{2}(-[a-z]+)+-\d", region):
        return None
    for text in (rid, arn):
        hit = re.search(r"(?:^|/)((i|vol|snap|nat|eipalloc|eni|vpce)-[0-9a-f]+)$", text)
        if hit:
            return "batch", (account, region, hit[2], hit[1])
    if arn and any(re.search(pattern, arn) for pattern, *_ in SINGLE):
        return "single", (account, region, arn)
    if rec.get("kind", "resource") != "commitment" and (rid.startswith(account + ":") or " | " in rid):  # one finding for a whole Region
        kind = next((k for text, k in CHARGES if text in rid), None) or KINDS.get(rec.get("component")) if rec.get("service") == "ec2_other" else "i" if rec.get("service") == "ec2" else None
        return ("region", (account, region, kind)) if kind else None
    return None


def _pages(client, operation, key, **arguments):
    """Everything an EC2 list operation returns, servers without their reservations."""
    token = None
    for _ in range(40):
        page = getattr(client, operation)(**arguments, **({"NextToken": token} if token else {}))
        for row in page.get(key) or []:
            yield from row["Instances"] if key == "Reservations" else [row]
        token = page.get("NextToken")
        if not token:
            return


def _state(row) -> str:
    state = row.get("State")
    return (state.get("Name", "") if isinstance(state, dict) else state) or ""


def _batch(clients, account, region, prefix, ids) -> set:
    operation, name, key, field = BATCHES[prefix]
    client, found = clients("ec2", account, region), set()
    for start in range(0, len(ids), BATCH):
        wanted = {"Filter" if prefix == "nat" else "Filters": [{"Name": name, "Values": ids[start:start + BATCH]}]}
        found |= {row[field] for row in _pages(client, operation, key, **wanted) if _state(row) not in ENDED}
    return set(ids) - found


def _any(clients, account, region, kind) -> bool:
    """Is there at least one of this kind in the Region?"""
    client = clients("ec2", account, region)
    if kind == "ip":
        return bool(client.describe_addresses().get("Addresses")) or any((n.get("Association") or {}).get("PublicIp") for n in _pages(client, "describe_network_interfaces", "NetworkInterfaces"))
    operation, _, key, _ = BATCHES[kind]
    return any(_state(row) not in ENDED for row in _pages(client, operation, key, **({"OwnerIds": ["self"]} if kind == "snap" else {})))


def _single(clients, account, region, arn) -> bool:
    _, service, operation, arguments, path = next(s for s in SINGLE if re.search(s[0], arn))
    try:
        found = getattr(clients(service, account, region), operation)(**arguments(arn))
    except Exception as exc:  # noqa: BLE001 - only "not found" means gone
        code = (getattr(exc, "response", None) or {}).get("Error", {}).get("Code", "")
        if GONE.search(code):
            return False
        raise
    for key in path or ():
        found = (found or {}).get(key)
    return not path or (found is None if path == ("DeletedDate",) else found not in ENDED)


def gone(clients, recs: list[dict]) -> tuple[set, int]:
    """(targets that no longer exist, how many could not be looked up)."""
    targets = list(dict.fromkeys(t for t in map(target, recs) if t))
    jobs, batches = [], {}
    for kind, what in targets[:MAX_RESOURCES]:
        if kind == "batch":
            batches.setdefault(what[:3], []).append(what[3])
        elif kind == "single":
            jobs.append(([(kind, what)], lambda w=what: set() if _single(clients, *w) else {("single", w)}))
        elif kind == "region":
            jobs.append(([(kind, what)], lambda w=what: set() if _any(clients, *w) else {("region", w)}))
    for place, ids in batches.items():
        jobs.append(([("batch", (*place, i)) for i in ids], lambda p=place, ids=ids: {("batch", (*p, i)) for i in _batch(clients, *p, ids)}))
    buckets = {}
    for kind, what in targets[:MAX_RESOURCES]:
        if kind == "bucket":
            buckets.setdefault(what[0], set()).add(what[1])
    for account, names in buckets.items():
        jobs.append(([("bucket", (account, n)) for n in names], lambda a=account, names=names: {("bucket", (a, n)) for n in names - {b["Name"] for b in clients("s3", a, "us-east-1").list_buckets()["Buckets"]}}))

    def safe(job):
        covered, run = job
        try:
            return run(), 0
        except Exception as exc:  # noqa: BLE001 - an account that cannot be read keeps its recommendations
            log.warning("existence of %s: %s", covered[0][1], type(exc).__name__)
            return set(), len(covered)
    with ThreadPoolExecutor(8) as pool:
        done = list(pool.map(safe, jobs))
    return set().union(*(d[0] for d in done)), sum(d[1] for d in done) + max(0, len(targets) - MAX_RESOURCES)


def prune(report: dict, missing: set, unread: int = 0) -> dict:
    """The report without the recommendations for resources that are gone. Counts and savings are worked out again; costs stay, because they were billed."""
    alive = lambda r: target(r) not in missing
    recs = [r for r in report["recommendations"] if alive(r)]
    left_out = len(report["recommendations"]) - len(recs)
    out = {**report, "recommendations": recs, "services": [], "left_out": left_out}
    for s in report["services"]:
        items = [r for r in recs if r["service"] == s["key"]]
        row = {**s, "recommendation_count": len(items), "potential_monthly_savings_usd": round(sum(r["monthly_savings_usd"] for r in items if r["counted"] and r.get("kind", "resource") == "resource"), 2)}
        if s.get("components"):
            parts = [{**c, "recommendation_count": sum(r.get("component") == c["label"] for r in items)} for c in s["components"]]
            row["components"] = [c for c in parts if c["recommendation_count"] or c.get("monthly_cost_usd") is not None]
        if items or s.get("monthly_cost_usd") is not None:
            out["services"].append(row)
    count = {s["key"]: s["recommendation_count"] for s in out["services"]}
    out["tabs"] = [{**t, "recommendation_count": count[t["key"]]} for t in report["tabs"] if t["key"] in count]
    out["totals"] = {**report["totals"], "recommendation_count": len(recs), "potential_monthly_savings_usd": round(sum(s["potential_monthly_savings_usd"] for s in out["services"]), 2),
                     **{name: sum(r["source_type"] == kind for r in recs) for name, kind in (("aws_native", "aws_native"), ("costlens_rules", "costlens_rule"))}}
    if report.get("governance"):
        out["governance"] = {**report["governance"], "findings": [f for f in report["governance"]["findings"] if alive(f)]}
    notes = []
    if left_out:
        notes.append(f"{left_out} recommendation{'s are' if left_out != 1 else ' is'} not shown, because the resource no longer exists in AWS. The bill is a day or two behind. This is checked again every ten minutes.")
    if unread:
        notes.append(f"{unread} resource{'s' if unread != 1 else ''} could not be looked up in AWS, so {'they are' if unread != 1 else 'it is'} still listed.")
    out["notes"] = [*notes, *(report.get("notes") or [])]
    return out
