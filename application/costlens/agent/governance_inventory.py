"""Read-only, bounded live inventory for supported governance predicates."""
import json
import os
import re
from datetime import datetime, timezone

from . import policy_facts, policy_language, volume_checks

SUPPORTED = {"ebs", "elb"} | set(policy_facts.KINDS)
MAX_RESOURCES = 10000
MAX_PAGES = 100


class InventoryLimit(ValueError):
    pass


def _failure(exc):
    if isinstance(exc, InventoryLimit):
        return str(exc)
    if hasattr(exc, "response"):
        code = exc.response.get("Error", {}).get("Code", "")
        if isinstance(code, str) and re.fullmatch(r"[A-Za-z0-9_.-]{1,80}", code):
            return f"{type(exc).__name__}: {code}"
    return type(exc).__name__


def requested_services(conn):
    services = set()
    for row in conn.execute("SELECT rule_key FROM gov_authored_rules"):
        key = row["rule_key"]
        if key in ("gp2_rule", "attachment_rule"):
            services.add("ebs")
        elif key.startswith("v1:"):
            services.add(policy_language.validate(json.loads(key[3:]))["service"])
    return services


def _pages(client, operation, result_key, **arguments):
    token = None
    request_token = "Marker" if operation in ("describe_load_balancers", "describe_target_groups") else "NextToken"
    response_token = "NextMarker" if request_token == "Marker" else "NextToken"
    for _ in range(MAX_PAGES):
        response = getattr(client, operation)(**arguments, **({request_token: token} if token else {}))
        if not isinstance(response.get(result_key), list):
            raise ValueError(f"AWS response missing {result_key}")
        yield response[result_key]
        token = response.get(response_token)
        if not token:
            return
    raise InventoryLimit("AWS pagination limit reached")


def _read_role():
    """Read-only clients through the role every account has for CostLens, or None when no role is set."""
    role = os.environ.get("COSTLENS_READ_ROLE", "").strip()
    if not role:
        return None
    from ..query.dependencies import role_clients
    return role_clients(role)


def _facts(service, accounts, regions, reader, info, failures):
    """One kind of resource from policy_facts: every resource in the accounts and Regions, as rows of facts."""
    spec = policy_facts.KINDS[service]
    places = [(a, "us-east-1") for a in accounts] if spec.get("once") else [(a, r) for a in accounts for r in regions]
    if not places:
        info.update(complete=False)
        info["errors"].append("No account and Region are registered for live checks.")
    for account, region in places:
        try:
            found, problems = policy_facts.rows(reader(spec["api"], account, region), service, account, region)
            info["records"].extend(found)
            info["errors"].extend(problems)
            info["covered"].add((account, "all Regions" if spec.get("once") else region))
            if problems:
                info["complete"] = False
        except failures as exc:
            info["complete"] = False
            info["errors"].append(f"{account}/{region} could not be read ({_failure(exc)}).")
    info["errors"] = list(dict.fromkeys(info["errors"]))


def collect(services, accounts, collector, errors, reader=None):
    """Collect all pages in registered scope, marking incomplete partitions explicitly."""
    try:
        from botocore.exceptions import BotoCoreError, ClientError
    except ImportError:
        BotoCoreError = ClientError = RuntimeError
    failures = (BotoCoreError, ClientError, PermissionError, ValueError, OSError)
    observed_at = datetime.now(timezone.utc).isoformat()
    results = {}
    for service in services:
        info = {"source": "AWS live configuration", "as_of": observed_at, "complete": True,
                "errors": [], "records": [], "covered": set()}
        results[service] = info
        if service not in SUPPORTED:
            info.update(complete=False, errors=[f"CostLens cannot read {service} resources yet. It can check: " + ", ".join(sorted(SUPPORTED)) + "."])
            continue
        if service in policy_facts.KINDS:
            if reader is None:
                info.update(complete=False, errors=["No read-only role is set up, so these resources cannot be read."])
                continue
            _facts(service, sorted(accounts), sorted(collector.regions) if collector else [], reader, info, failures + (Exception,))
            continue
        if collector is None:
            info.update(complete=False, errors=list(errors))
            continue
        selected = sorted(set(accounts) & collector.accounts)
        missing = sorted(set(accounts) - collector.accounts)
        if missing:
            info["complete"] = False
            info["errors"].append(f"{len(missing)} scoped account(s) are not registered with the collector.")
        if not selected or not collector.regions:
            info["complete"] = False
            info["errors"].append("No registered account and region scope is available.")
        for account in selected:
            for region in sorted(collector.regions):
                partition = []
                try:
                    client = collector.client("ec2" if service == "ebs" else "elbv2", account, region)
                    operation, result = ("describe_volumes", "Volumes") if service == "ebs" else ("describe_load_balancers", "LoadBalancers")
                    for page in _pages(client, operation, result):
                        for item in page:
                            if len(info["records"]) + len(partition) >= MAX_RESOURCES:
                                raise InventoryLimit("resource limit reached")
                            if service == "ebs":
                                attachments = item.get("Attachments")
                                check = volume_checks.evaluate(item)["attachment_rule"]
                                attached = {"Pass": True, "Non-compliant": False}.get(check)
                                record = {"service": service, "account": account, "region": region,
                                          "resource_id": item["VolumeId"], "volume_type": item.get("VolumeType"),
                                          "state": item.get("State"), "attached": attached,
                                          "attachments": attachments,
                                          "size_gib": item.get("Size"), "iops": item.get("Iops"),
                                          "throughput_mibps": item.get("Throughput")}
                            else:
                                arn = item["LoadBalancerArn"]
                                record = {"service": service, "account": account, "region": region,
                                          "resource_id": arn, "load_balancer_type": item.get("Type"),
                                          "state": (item.get("State") or {}).get("Code"),
                                          "attached_target_group_count": None}
                                try:
                                    count = 0
                                    for targets in _pages(client, "describe_target_groups", "TargetGroups", LoadBalancerArn=arn):
                                        count += len(targets)
                                    record["attached_target_group_count"] = count
                                except failures as exc:
                                    info["complete"] = False
                                    info["errors"].append(f"Target groups unavailable for {arn} in {account}/{region} ({_failure(exc)}).")
                            partition.append(record)
                    info["covered"].add((account, region))
                except failures as exc:
                    info["complete"] = False
                    info["errors"].append(f"Inventory incomplete for {account}/{region} ({_failure(exc)}).")
                info["records"].extend(partition)
    return results


def _billing_records(report, authorized, covered):
    """CUR volume observations for authorized account/regions that live inventory did not fully cover."""
    inventory = report.get("volume_checks") or {}
    if inventory.get("source") != "CUR storage usage":
        return None, []
    volumes = [dict(v) for v in inventory.get("volumes", [])
               if v.get("account") in authorized and (v.get("account"), v.get("region")) not in covered]
    for v in volumes:
        v["source"] = inventory["source"]
    records = [{"service": "ebs", "account": v["account"], "region": v["region"], "resource_id": v["volume_id"],
                "volume_type": v.get("volume_type"), "state": None, "attached": None,
                "observed_at": v.get("observed_at"), "evidence": inventory["source"]} for v in volumes]
    return inventory, list(zip(records, volumes))


def _with_storage(records, buckets):
    """Adds what S3 Storage Lens says about each bucket: its size, and the share held by old versions."""
    known = {(b.get("account_id"), b.get("bucket_name")): b for b in buckets or []}
    for r in records:
        b = known.get((r["account"], r["resource_id"]))
        try:
            stored, old = float(b["storage_bytes"]), float(b["noncurrent_bytes"])
        except (TypeError, ValueError, KeyError):
            continue
        if stored > 0:
            r["storage_gib"] = round(stored / 1024 ** 3, 3)
            r["noncurrent_version_storage_percent"] = round(old / stored * 100, 2)


def augment(conn, report, context=None, collector_factory=None, reader=None):
    services = requested_services(conn)
    if not services:
        return report
    try:
        from botocore.exceptions import BotoCoreError, ClientError
    except ImportError:
        BotoCoreError = ClientError = RuntimeError
    accounts = report.get("registered_accounts")
    errors = []
    collector = None
    authorized = []
    try:
        configuration = None
        if accounts is None or collector_factory is None:
            configuration = json.loads(os.environ.get("COSTLENS_COLLECTOR_CONFIG", "{}"))
            if not isinstance(configuration, dict):
                raise ValueError("Collector configuration must be an object.")
        if accounts is None:
            accounts = configuration.get("accounts", [])
        if not isinstance(accounts, (list, tuple)) or any(not isinstance(a, str) or not re.fullmatch(r"\d{12}", a) for a in accounts):
            raise ValueError("Invalid account scope.")
        if context is not None:
            context.require("read")
            if context.teams:
                raise PermissionError("Live inventory cannot enforce team-scoped access.")
            if not context.unrestricted:
                accounts = [account for account in accounts if account in context.accounts]
        if not accounts:
            raise PermissionError("No authorized accounts are registered for live inventory.")
        authorized = list(accounts)
        if collector_factory is None:
            registered = configuration.get("accounts")
            regions = configuration.get("regions")
            roles = configuration.get("roles", {})
            if (not isinstance(registered, list) or not registered
                    or any(not isinstance(a, str) or not re.fullmatch(r"\d{12}", a) for a in registered)
                    or not isinstance(regions, list) or not regions
                    or any(not isinstance(r, str) or not re.fullmatch(r"[a-z]{2}(?:-[a-z0-9]+)+-\d", r) for r in regions)
                    or not isinstance(roles, dict)):
                raise ValueError("Invalid collector account or region configuration.")
            from ..workflow.collectors import configured
            collector_factory = configured
        collector = collector_factory()
    except (BotoCoreError, ClientError, PermissionError, ValueError, OSError, ImportError) as exc:
        errors.append(f"Live read-only access is not configured ({type(exc).__name__}).")
        accounts = []
    if reader is None and services & set(policy_facts.KINDS):
        try:
            reader = _read_role()
        except Exception as exc:  # noqa: BLE001 - without the role these kinds say that they could not be read
            errors.append(f"The read-only role could not be used ({type(exc).__name__}).")
    inventories = collect(services, accounts, collector, errors, reader)
    if "s3" in inventories:
        _with_storage(inventories["s3"]["records"], report.get("bucket_storage"))
        if report.get("bucket_storage") is None:
            inventories["s3"]["errors"].append("S3 Storage Lens figures are not connected, so bucket sizes and the share of old versions are not known.")
    if "ebs" in inventories:
        info = inventories["ebs"]
        live_ids = {(r["account"], r["region"], r["resource_id"]) for r in info["records"]}
        volumes = []
        for r in info["records"]:
            result = volume_checks.evaluate({"VolumeId": r["resource_id"], "VolumeType": r["volume_type"],
                                             "State": r["state"], "Attachments": r["attachments"]})
            result.update(account=r["account"], region=r["region"], observed_at=info["as_of"], source=info["source"])
            volumes.append(result)
        billing, fallback = _billing_records(report, set(authorized), info["covered"])
        fallback = [(r, v) for r, v in fallback if (r["account"], r["region"], r["resource_id"]) not in live_ids]
        live_note = f"Live AWS inventory covered {len(info['covered'])} account/region pair(s)."
        if billing is not None:
            info["records"].extend(r for r, _ in fallback)
            volumes.extend(v for _, v in fallback)
            info["errors"] = [e for e in info["errors"] if "not registered" not in e and "No registered" not in e
                              and "not configured" not in e]
            info["errors"].insert(0, (live_note + " " if info["covered"] else "")
                                  + f"{len(fallback)} volume(s) in accounts without live read-only access use CUR billing "
                                  f"evidence from the latest billed day ({billing.get('as_of')}). Unbilled volumes and later "
                                  "changes are not visible, and attachment state is unknown.")
            info["complete"] = info["complete"] and not fallback and not billing.get("truncated")
            info["source"] = " + ".join(filter(None, ["AWS live configuration" if info["covered"] else None,
                                                      billing["source"] if fallback or not info["covered"] else None]))
            if not info["covered"]:
                info["as_of"] = billing.get("as_of")
        report["volume_checks"] = {"source": info["source"], "as_of": info["as_of"], "volumes": volumes,
                                   "limitation": " ".join(info["errors"]) or "Live inventory covers only registered accounts and regions.",
                                   "truncated": not info["complete"],
                                   "total_observed": billing.get("total_observed") if billing and billing.get("truncated") else None}
    if "elb" in inventories and not inventories["elb"]["covered"]:
        inventories["elb"]["errors"] = [
            "Target-group attachments can only be read live (elasticloadbalancing:DescribeTargetGroups). Live "
            "read-only access is not configured for the accounts that own the load balancers; CUR billing data "
            "does not record attachments."] + [e for e in inventories["elb"]["errors"]
                                               if "not registered" not in e and "No registered" not in e and "not configured" not in e]
    report["live_policy_inventory"] = inventories
    report["policy_observations"] = [r for r in report.get("policy_observations", []) if r.get("service") not in inventories]
    for info in inventories.values():
        if not info["covered"] and info["source"] == "AWS live configuration":
            info["source"] = info["as_of"] = None
        info["covered"] = sorted("/".join(pair) for pair in info["covered"])
        report["policy_observations"].extend(info["records"])
    return report
