"""Read-only, bounded live inventory for supported governance predicates.

With the read-only role, every kind is read in every enabled Region of every account in scope, many places at a time. The operator can
name the Regions instead (COSTLENS_LIVE_REGIONS). Without the role, disks and load balancers are read through the registered collector.
"""
import json
import os
import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor, wait
from datetime import datetime, timezone

from . import policy_facts, policy_language, policy_usage, volume_checks

SUPPORTED = {"ebs", "elb"} | set(policy_facts.KINDS)
MAX_RESOURCES = 10000
MAX_PAGES = 100
WORKERS, BUDGET_SECONDS = 24, 20  # the page must answer within the gateway's 29 seconds
CLIENT_SECONDS, REGION_SECONDS, PLACE_SECONDS = 240, 3600, 90  # how long a warm function reuses a client, a list of Regions, one place's answer
_REGION = re.compile(r"[a-z]{2}(?:-[a-z0-9]+)+-\d")
_LOCK = threading.Lock()
_READERS, _CLIENTS, _REGIONS, _PLACES = {}, {}, {}, {}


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


def requested(conn):
    """The kinds of resource the saved policies are about, and the facts each one compares."""
    fields = {}
    for row in conn.execute("SELECT rule_key FROM gov_authored_rules"):
        key = row["rule_key"]
        if key in ("gp2_rule", "attachment_rule"):
            fields.setdefault("ebs", set())
        elif key.startswith("v1:"):
            spec = policy_language.validate(json.loads(key[3:]))
            fields.setdefault(spec["service"], set()).update(a[k] for group in spec["any_of"] for a in group for k in ("field", "other_field") if k in a)
    return fields


def requested_services(conn):
    return set(requested(conn))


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
    if role not in _READERS:
        from ..query.dependencies import role_clients
        _READERS[role] = role_clients(role)

    def client(api, account, region):
        key, now = (role, api, account, region), time.monotonic()
        with _LOCK:  # one client is built at a time; a built client is safe to share between threads
            held = _CLIENTS.get(key)
            if held is None or now - held[0] > CLIENT_SECONDS:
                held = _CLIENTS[key] = (now, _READERS[role](api, account, region))
            return held[1]
    client.remembers = role
    return client


def _regions(reader, account, fallback, errors):
    """The Regions to read in one account: the operator's list, or every Region that is enabled in the account."""
    fixed = sorted({r.strip() for r in os.environ.get("COSTLENS_LIVE_REGIONS", "").split(",") if _REGION.fullmatch(r.strip())})
    if fixed:
        return fixed
    key = (getattr(reader, "remembers", None), account)
    held = _REGIONS.get(key) if key[0] else None
    if held and time.monotonic() - held[0] < REGION_SECONDS:
        return held[1]
    try:
        found = reader("ec2", account, os.environ.get("AWS_REGION") or "us-east-1").describe_regions()["Regions"]
        names = sorted({r["RegionName"] for r in found if _REGION.fullmatch(str(r.get("RegionName")))})
        if not names:
            raise ValueError("no Region")
    except Exception as exc:  # noqa: BLE001 - the Regions that are registered are still read, and the gap is said
        errors.append(f"The Regions of {account} could not be listed ({_failure(exc)}), so only {', '.join(fallback) or 'no Region'} was checked there.")
        return list(fallback)
    if key[0]:
        _REGIONS[key] = (time.monotonic(), names)
    return names


def _volume(item, account, region, now):
    check = volume_checks.evaluate(item)["attachment_rule"]
    return {**policy_facts.flatten(item, now), "tags_read": True, "service": "ebs", "account": account, "region": region,
            "resource_id": item["VolumeId"], "volume_type": item.get("VolumeType"), "state": item.get("State"),
            "attached": {"Pass": True, "Non-compliant": False}.get(check), "attachments": item.get("Attachments"),
            "size_gib": item.get("Size"), "iops": item.get("Iops"), "throughput_mibps": item.get("Throughput")}


def _one(service, client_for, account, region, fields, failures, limit):
    """One kind of resource in one account and Region: its rows, what could not be read, and whether the whole place was read.

    Raises when nothing of the place can be read. What was read before a limit or a failure is kept, and the place then counts as not read whole.
    """
    now, whole = datetime.now(timezone.utc), True
    if service in policy_facts.KINDS:
        found, problems = policy_facts.rows(client_for(policy_facts.KINDS[service]["api"], account, region), service, account, region, now)
    else:
        found, problems = [], []
        client = client_for("ec2" if service == "ebs" else "elbv2", account, region)
        operation, result = ("describe_volumes", "Volumes") if service == "ebs" else ("describe_load_balancers", "LoadBalancers")
        try:
            for page in _pages(client, operation, result):
                for item in page:
                    if len(found) >= limit:
                        raise InventoryLimit("resource limit reached")
                    if service == "ebs":
                        found.append(_volume(item, account, region, now))
                        continue
                    arn = item["LoadBalancerArn"]
                    record = {**policy_facts.flatten(item, now), "service": service, "account": account, "region": region, "resource_id": arn,
                              "load_balancer_type": item.get("Type"), "state": (item.get("State") or {}).get("Code"), "attached_target_group_count": None}
                    try:
                        record["attached_target_group_count"] = sum(len(targets) for targets in _pages(client, "describe_target_groups", "TargetGroups", LoadBalancerArn=arn))
                    except failures as exc:
                        problems.append(f"Target groups unavailable for {arn} in {account}/{region} ({_failure(exc)}).")
                    found.append(record)
        except failures as exc:
            if not found:
                raise
            whole = False
            problems.append(f"Inventory incomplete for {account}/{region} ({_failure(exc)}).")
    problems.extend(policy_usage.attach(lambda: client_for("cloudwatch", account, region), service, found, fields, now))
    return found, problems, whole


def _remembered(reader, service, account, region, fields, work):
    """One place's answer, kept for a short while in a warm function so that opening the page twice does not read AWS twice."""
    role = getattr(reader, "remembers", None)
    if not role:
        return work()
    key = (role, service, account, region, tuple(sorted(f for f in fields if policy_usage.wanted(service, [f]))))
    held = _PLACES.get(key)
    if held is None or time.monotonic() - held[0] > PLACE_SECONDS:
        held = _PLACES[key] = (time.monotonic(), *work())
    return [dict(row) for row in held[1]], list(held[2]), held[3]


def _unread(places):
    """One line for the places that could not be read, however many there are."""
    lines = []
    for reason in dict.fromkeys(r for _, r in places):
        names = [name for name, why in places if why == reason]
        lines.append(f"{names[0]} could not be read ({reason})." if len(names) == 1 else
                     f"{len(names)} places could not be read ({reason}): {', '.join(names[:3])}{f' and {len(names) - 3} more' if len(names) > 3 else ''}.")
    return lines


def where(covered):
    """In words, where a kind of resource was read: "account/Region" for one place, a count for many."""
    pairs = sorted({tuple(c.split("/", 1)) if isinstance(c, str) else tuple(c) for c in covered or ()})
    if not pairs:
        return ""
    if len(pairs) == 1:
        return f"Checked in {pairs[0][0]}/{pairs[0][1]}."
    accounts = sorted({a for a, _ in pairs})
    if all(region == "all Regions" for _, region in pairs):
        return f"Checked in all Regions of {len(accounts)} accounts."
    return (f"Checked in {len(pairs)} Regions of account {accounts[0]}." if len(accounts) == 1
            else f"Checked in {len(accounts)} accounts, {len(pairs)} account and Region pairs in all.")


def collect(services, accounts, collector, errors, reader=None, fields=None):
    """Collect all pages in scope, marking places that could not be read explicitly."""
    try:
        from botocore.exceptions import BotoCoreError, ClientError
    except ImportError:
        BotoCoreError = ClientError = RuntimeError
    failures = (BotoCoreError, ClientError, PermissionError, ValueError, OSError)
    observed_at = datetime.now(timezone.utc).isoformat()
    fields = fields or {}
    results, jobs, regions = {}, [], {}
    for service in sorted(services):
        info = {"source": "AWS live configuration", "as_of": observed_at, "complete": True,
                "errors": [], "records": [], "covered": set()}
        results[service] = info
        if service not in SUPPORTED:
            info.update(complete=False, errors=[f"CostLens cannot read {service} resources yet. It can check: " + ", ".join(sorted(SUPPORTED)) + "."])
            continue
        facts = service in policy_facts.KINDS
        if reader is not None:
            source, client_for = sorted(accounts), reader
            for account in source:
                if account not in regions:
                    listing = []
                    regions[account] = _regions(reader, account, sorted(collector.regions) if collector else [], listing), listing
                if regions[account][1]:
                    info.update(complete=False)
                    info["errors"].extend(regions[account][1])
            places = ([(a, os.environ.get("AWS_REGION") or "us-east-1") for a in source] if facts and policy_facts.KINDS[service].get("once")
                      else [(a, r) for a in source for r in regions[a][0]])
        elif facts:
            info.update(complete=False, errors=["No read-only role is set up, so these resources cannot be read."])
            continue
        elif collector is None:
            info.update(complete=False, errors=list(errors))
            continue
        else:
            client_for = collector.client
            source = sorted(set(accounts) & collector.accounts)
            missing = sorted(set(accounts) - collector.accounts)
            if missing:
                info["complete"] = False
                info["errors"].append(f"{len(missing)} scoped account(s) are not registered with the collector.")
            places = [(a, r) for a in source for r in sorted(collector.regions)]
        if not places:
            info["complete"] = False
            info["errors"].append("No account and Region are registered for live checks." if facts else "No registered account and region scope is available.")
        for account, region in places:
            wanted = fields.get(service) or ()
            jobs.append((service, account, region, lambda s=service, a=account, r=region, w=wanted, c=client_for: _remembered(
                reader, s, a, r, w, lambda: _one(s, c, a, r, w, failures, MAX_RESOURCES))))
    answers, started = {}, time.monotonic()
    if reader is None or len(jobs) < 2:  # the collector answers one place at a time, in order
        for service, account, region, work in jobs:
            try:
                answers[service, account, region] = work()
            except failures + ((Exception,) if reader is not None else ()) as exc:
                answers[service, account, region] = exc
    else:
        pool = ThreadPoolExecutor(max_workers=WORKERS)
        running = {pool.submit(work): (service, account, region) for service, account, region, work in jobs}
        wait(running, timeout=BUDGET_SECONDS)
        for future, key in running.items():
            answers[key] = (TimeoutError("no answer in time") if not future.done() else future.exception() or future.result())
        pool.shutdown(wait=False, cancel_futures=True)
    unread = {}
    for service, account, region, _ in jobs:
        info, answer = results[service], answers[service, account, region]
        once = service in policy_facts.KINDS and policy_facts.KINDS[service].get("once")
        if isinstance(answer, BaseException):
            info["complete"] = False
            if service in policy_facts.KINDS or reader is not None:
                unread.setdefault(service, []).append((f"{account}/{'all Regions' if once else region}", "no answer in time" if isinstance(answer, TimeoutError) else _failure(answer)))
            else:
                info["errors"].append(f"Inventory incomplete for {account}/{region} ({_failure(answer)}).")
            continue
        found, problems, whole = answer
        room = MAX_RESOURCES - len(info["records"])
        if len(found) > room:
            found, whole = found[:room], False
            problems = problems + [f"Inventory incomplete for {account}/{region} (resource limit reached)."]
        info["records"].extend(found)
        info["errors"].extend(problems)
        if whole:
            info["covered"].add((account, "all Regions" if once else region))
        if problems or not whole:
            info["complete"] = False
    for service, places in unread.items():
        results[service]["errors"].extend(_unread(places))
    for info in results.values():
        info["errors"] = list(dict.fromkeys(info["errors"]))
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


def survey(report, context=None, reader=None, kinds=None):
    """Every resource of every kind CostLens can read, in the accounts this person may see: for suggesting policies. Read-only."""
    accounts = report.get("registered_accounts") or []
    if not isinstance(accounts, (list, tuple)) or any(not isinstance(a, str) or not re.fullmatch(r"\d{12}", a) for a in accounts):
        raise ValueError("Invalid account scope.")
    if context is not None:
        context.require("read")
        if context.teams:
            raise PermissionError("Live inventory cannot enforce team-scoped access.")
        if not context.unrestricted:
            accounts = [account for account in accounts if account in context.accounts]
    reader = reader or _read_role()
    if reader is None or not accounts:
        raise PermissionError("No read-only role or no account is set up for live checks.")
    found = collect(set(kinds or SUPPORTED), list(accounts), None, [], reader, {})
    if "s3" in found:
        _with_storage(found["s3"]["records"], report.get("bucket_storage"))
    return found


def augment(conn, report, context=None, collector_factory=None, reader=None):
    fields = requested(conn)
    services = set(fields)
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
    if reader is None and services & SUPPORTED:
        try:
            reader = _read_role()
        except Exception as exc:  # noqa: BLE001 - without the role these kinds say that they could not be read
            errors.append(f"The read-only role could not be used ({type(exc).__name__}).")
    inventories = collect(services, authorized, collector, errors, reader, fields)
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
        if billing is not None and (fallback or not info["covered"]):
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
                                   "limitation": " ".join(info["errors"]) or where(info["covered"]) or "Live inventory covers only registered accounts and regions.",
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
