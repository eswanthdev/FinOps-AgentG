"""Copy the list of Azure resources, and which resources each one names, into the CostLens data lake for Topology.

The jobs function asks Azure Resource Graph, as the same read-only identity that reads the cost export and Advisor (Reader on the
subscription), for every resource of the subscriptions it can see: its ID, name, type, resource group and location. A resource's
settings name the resources it uses (a virtual machine its network card and disks, a network card its network and public
address, a web app its App Service plan). Only those IDs are kept, never the settings themselves. One JSON file is written to the
Azure bucket of the lake: azure/resources/inventory.json. Nothing is written to Azure.
"""
from __future__ import annotations

import json
import re
from datetime import datetime, timedelta, timezone

from .azure_advisor import ARM, AdvisorError, Arm, _text, subscriptions
from .azure_export import config

KEY = "azure/resources/inventory.json"
GRAPH = f"{ARM}/providers/Microsoft.ResourceGraph/resources?api-version=2022-10-01"
QUERY = "Resources | project id, name, type, resourceGroup, location, subscriptionId, managedBy, sku, kind, tags, properties"
MAX_RESOURCES, MAX_REFS, PAGE, MAX_PAGES = 5000, 50, 1000, 10
# A top-level resource ID; anything after its name (a subnet of a network, an IP configuration of a card) belongs to it.
TOP = re.compile(r"/subscriptions/[0-9a-f-]{36}/resourcegroups/[^/\"\\\\\s]{1,90}/providers/[a-z0-9.]{2,80}/[a-z0-9]{1,80}/[^/\"\\\\\s]{1,260}", re.I)


# An Azure SQL database is billed under its own ID (a child of its server), so it keeps that ID.
DATABASE = re.compile(TOP.pattern + r"/databases/[^/\"\\\s]{1,128}$", re.I)
NON_PROD = {"dev", "development", "test", "testing", "qa", "uat", "staging", "stage", "sandbox", "sbx", "nonprod", "non-prod", "demo", "poc", "lab"}
ENV_KEYS = ("environment", "env", "stage", "environmenttype", "env-type", "tier")
MAX_POLICY_READS = 100  # storage accounts whose lifecycle policy is read each hour
OWNER_KEYS = ("owner", "createdby", "created-by", "created_by", "team", "contact", "costowner", "technicalowner", "businessowner")
# Azure Monitor platform metrics read for each kind of resource: 30 days, one value a day (average, busiest minute, total).
# Only these numbers are kept. Names are Azure's own; a resource whose kind is not listed is not measured.
METRICS = {
    "microsoft.compute/virtualmachines": ["Percentage CPU", "Available Memory Bytes", "Network In Total", "Network Out Total"],
    "microsoft.web/serverfarms": ["CpuPercentage", "MemoryPercentage", "HttpQueueLength"],
    "microsoft.web/sites": ["Requests", "Http5xx"],
    "microsoft.storage/storageaccounts": ["Transactions", "UsedCapacity"],
    "microsoft.compute/disks": ["Composite Disk Read Operations/sec", "Composite Disk Write Operations/sec"],
    "microsoft.sql/servers/databases": ["cpu_percent", "storage_percent"],
    "microsoft.documentdb/databaseaccounts": ["NormalizedRUConsumption", "TotalRequestUnits"],
    "microsoft.containerregistry/registries": ["TotalPullCount", "TotalPushCount", "StorageUsed"],
    "microsoft.cognitiveservices/accounts": ["TotalCalls", "ProcessedPromptTokens"],
    "microsoft.search/searchservices": ["SearchQueriesPerSecond"],
    "microsoft.cache/redis": ["percentProcessorTime", "usedmemorypercentage"],
    "microsoft.network/loadbalancers": ["ByteCount"],
    "microsoft.network/applicationgateways": ["Throughput"],
    "microsoft.network/natgateways": ["ByteCount"],
    "microsoft.network/publicipaddresses": ["ByteCount"],
}
MAX_METRIC_READS, METRIC_DAYS = 300, 30
MAX_EVENTS, ACTIVITY_DAYS = 2000, 30


def top(resource_id: str) -> str | None:
    m = TOP.match(resource_id or "")
    return m[0].lower() if m else None


def environment(tags) -> str | None:
    """The resource's environment tag, as one of a few words: only its value is kept, never the other tags."""
    if not isinstance(tags, dict):
        return None
    by_key = {str(k).lower(): v for k, v in tags.items()}
    value = next((by_key[k] for k in ENV_KEYS if isinstance(by_key.get(k), str)), None)
    if value is None:
        return None
    word = re.sub(r"[^a-z-]", "", value.lower())[:20]
    return "nonprod" if word in NON_PROD else "prod" if word in ("prod", "production", "prd", "live") else None


def refs(item: dict, own: str) -> list[str]:
    """Top-level IDs that a resource's settings (and managedBy) name, other than itself."""
    text = json.dumps([item.get("properties"), item.get("managedBy")], default=str)
    found = dict.fromkeys(m[0].lower() for m in TOP.finditer(text))
    found.pop(own, None)
    return list(found)[:MAX_REFS]


_WORD = re.compile(r"[^A-Za-z0-9/._ -]")


def _word(value, size=40) -> str | None:
    """A short state or SKU name, never free text."""
    return _WORD.sub("", str(value))[:size] or None if isinstance(value, str) else None


def _count(value) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) and 0 <= value < 10**7 else None


def _day(value) -> str | None:
    m = re.match(r"(\d{4}-\d{2}-\d{2})", value) if isinstance(value, str) else None
    return m[1] if m else None


def owner(tags) -> str | None:
    """Who the resource's tags name as its owner or team, as a short text; never the other tags."""
    if not isinstance(tags, dict):
        return None
    by_key = {re.sub(r"[\s]", "", str(k).lower()): v for k, v in tags.items()}
    value = next((by_key[k] for k in OWNER_KEYS if isinstance(by_key.get(k), str) and by_key[k].strip()), None)
    return re.sub(r"[^\w@.\- ]", "", value)[:80] or None if value else None


def facts(item: dict, kind: str) -> dict:
    """The few settings the Optimize checks read, as fixed small values: a disk's state, a machine's power state, how many apps a
    plan hosts, whether a public address is attached, how many backends a load balancer has. Nothing else is kept."""
    p = item.get("properties") if isinstance(item.get("properties"), dict) else {}
    sku = item.get("sku") if isinstance(item.get("sku"), dict) else {}
    env = environment(item.get("tags"))
    size = lambda d: _count(d.get("diskSizeGB"))
    pools = lambda: [x.get("properties") or {} for x in (p.get("backendAddressPools") or []) if isinstance(x, dict)]
    found = {}
    if kind == "microsoft.compute/disks":
        found = {"state": _word(p.get("diskState")), "size_gb": size(p), "created": _day(p.get("timeCreated")), "sku": _word(sku.get("name"))}
    elif kind == "microsoft.compute/snapshots":
        found = {"size_gb": size(p), "created": _day(p.get("timeCreated")), "sku": _word(sku.get("name"))}
    elif kind == "microsoft.compute/virtualmachines":
        code = ((((p.get("extended") or {}).get("instanceView") or {}).get("powerState") or {}).get("code"))
        os_type = (((p.get("storageProfile") or {}).get("osDisk") or {}).get("osType"))
        found = {"power": _word(code.rsplit("/", 1)[-1].lower()) if isinstance(code, str) else None, "os": _word(os_type),
                 "license": _word(p.get("licenseType")), "spot": p.get("priority") in ("Spot", "Low"), "size": _word((p.get("hardwareProfile") or {}).get("vmSize"))}
    elif kind == "microsoft.network/publicipaddresses":
        found = {"attached": bool(p.get("ipConfiguration") or p.get("natGateway")), "sku": _word(sku.get("name"))}
    elif kind == "microsoft.web/serverfarms":
        found = {"sites": _count(p.get("numberOfSites")), "sku": _word(sku.get("name")), "tier": _word(sku.get("tier")), "workers": _count(sku.get("capacity"))}
    elif kind == "microsoft.web/sites":
        found = {"state": _word(p.get("state"))}
    elif kind in ("microsoft.network/loadbalancers", "microsoft.network/applicationgateways"):
        found = {"backends": sum(len(x.get("backendIPConfigurations") or []) + len(x.get("loadBalancerBackendAddresses") or [])
                                 + len(x.get("backendAddresses") or []) for x in pools()), "sku": _word(sku.get("name"))}
    elif kind == "microsoft.network/natgateways":
        found = {"subnets": len(p.get("subnets") or [])}
    elif kind == "microsoft.storage/storageaccounts":
        found = {"sku": _word(sku.get("name")), "kind": _word(item.get("kind")), "tier": _word(p.get("accessTier"))}
    elif kind == "microsoft.sql/servers/databases":
        name, kinds = str(sku.get("name") or ""), str(item.get("kind") or "").lower()
        found = {"sku": _word(name), "tier": _word(sku.get("tier")), "license": _word(p.get("licenseType")), "pool": bool(p.get("elasticPoolId")),
                 "serverless": "serverless" in kinds or "_s_" in name.lower(), "vcore": "vcore" in kinds or name.upper().startswith(("GP_", "BC_", "HS_")),
                 "backup": _word(p.get("requestedBackupStorageRedundancy") or p.get("currentBackupStorageRedundancy"))}
    elif kind == "microsoft.sql/managedinstances":
        found = {"tier": _word(sku.get("tier")), "license": _word(p.get("licenseType")), "backup": _word(p.get("requestedBackupStorageRedundancy") or p.get("storageAccountType"))}
    elif kind == "microsoft.documentdb/databaseaccounts":
        caps = [str((c or {}).get("name")) for c in p.get("capabilities") or [] if isinstance(c, dict)]
        found = {"regions": len(p.get("locations") or []) or None, "serverless": "EnableServerless" in caps, "multi_write": bool(p.get("enableMultipleWriteLocations"))}
    elif kind == "microsoft.operationalinsights/workspaces":
        cap = (p.get("workspaceCapping") or {}).get("dailyQuotaGb")
        found = {"retention": _count(p.get("retentionInDays")), "sku": _word((p.get("sku") or {}).get("name")),
                 "cap": cap if isinstance(cap, (int, float)) and not isinstance(cap, bool) and cap >= 0 else None}
    if env:
        found["env"] = env
    who = owner(item.get("tags"))
    if who:
        found["owner"] = who
    return {k: v for k, v in found.items() if v is not None}


def _number(value):
    return round(float(value), 3) if isinstance(value, (int, float)) and not isinstance(value, bool) else None


def metrics(arm: Arm, resources: list[dict], errors: list[str], now: datetime) -> None:
    """Azure Monitor: for each listed kind of resource, one value a day for 30 days, as [day, average, busiest minute, total]."""
    import urllib.parse
    from concurrent.futures import ThreadPoolExecutor
    wanted = [r for r in resources if r["type"] in METRICS][:MAX_METRIC_READS]
    if not wanted:
        return
    start = (now - timedelta(days=METRIC_DAYS)).strftime("%Y-%m-%dT00:00:00Z")
    span = urllib.parse.quote(f"{start}/{now.strftime('%Y-%m-%dT%H:%M:%SZ')}", safe="")
    failed = []

    def ask(r, names):
        quoted = urllib.parse.quote(",".join(names), safe=",")
        return arm.get(f"{ARM}{r['id']}/providers/Microsoft.Insights/metrics?api-version=2023-10-01&metricnames={quoted}&timespan={span}"
                       f"&interval=P1D&aggregation=Average,Maximum,Total", "Azure Monitor metrics") or {}

    def read(r):
        try:
            values = ask(r, METRICS[r["type"]]).get("value") or []
        except AdvisorError as exc:
            values, problem = [], exc  # one metric Azure does not offer for this resource refuses the whole request: ask one by one
            for name in METRICS[r["type"]]:
                try:
                    values += ask(r, [name]).get("value") or []
                except AdvisorError as one:
                    problem = one
            if not values:
                failed.append(str(problem))
                return
        out = {}
        for metric in values:
            name = str(((metric.get("name") or {}).get("value")) or "")
            if name not in METRICS[r["type"]]:
                continue
            days = []
            for series in (metric.get("timeseries") or [])[:1]:
                for point in (series.get("data") or [])[-METRIC_DAYS - 1:]:
                    day = _day(point.get("timeStamp"))
                    values = [_number(point.get(k)) for k in ("average", "maximum", "total")]
                    if day and any(v is not None for v in values):
                        days.append([day, *values])
            if days:
                out[name] = {"unit": _word(metric.get("unit")) or "", "days": days}
        if out:
            r["metrics"] = out

    if hasattr(arm, "_headers"):
        arm._headers()  # sign in once, before the reads run side by side
    with ThreadPoolExecutor(8) as pool:
        list(pool.map(read, wanted))
    if failed:
        errors.append(f"Azure Monitor metrics of {len(failed)} resource{'s' if len(failed) != 1 else ''} could not be read: {failed[0]}")


def activity(arm: Arm, subs: list[dict], errors: list[str], now: datetime) -> list[dict]:
    """The Azure Activity Log of the last 30 days: who created, changed or deleted which resource, and when. Successful changes only."""
    import urllib.parse
    events = []
    start = (now - timedelta(days=ACTIVITY_DAYS)).strftime("%Y-%m-%dT%H:%M:%SZ")
    end = now.strftime("%Y-%m-%dT%H:%M:%SZ")
    for sub in subs:
        query = urllib.parse.quote(f"eventTimestamp ge '{start}' and eventTimestamp le '{end}'", safe="")
        url = (f"{ARM}/subscriptions/{sub['id']}/providers/Microsoft.Insights/eventtypes/management/values?api-version=2015-04-01"
               f"&$filter={query}&$select=eventTimestamp,operationName,resourceId,caller,status")
        try:
            for item in arm.pages(url, "The Azure Activity Log"):
                op = str(((item.get("operationName") or {}).get("value")) or "")
                if ((item.get("status") or {}).get("value")) != "Succeeded" or not re.search(r"/(write|delete|action)$", op, re.I):
                    continue
                resource = top(str(item.get("resourceId") or ""))
                if not resource:
                    continue
                kind = "deleted" if op.lower().endswith("/delete") else "changed" if op.lower().endswith("/write") else "action"
                events.append({"time": str(item.get("eventTimestamp") or "")[:19], "resource": resource, "operation": _text(op, 120),
                               "kind": kind, "caller": _text(item.get("caller"), 120) or ""})
                if len(events) >= MAX_EVENTS:
                    break
        except AdvisorError as exc:
            errors.append(str(exc))
        if len(events) >= MAX_EVENTS:
            break
    events.sort(key=lambda e: e["time"], reverse=True)
    return events


def lifecycle(arm: Arm, resources: list[dict], errors: list[str]) -> None:
    """Whether each storage account has a lifecycle management policy (one GET each, at most MAX_POLICY_READS an hour)."""
    accounts = [r for r in resources if r["type"] == "microsoft.storage/storageaccounts"][:MAX_POLICY_READS]
    for r in accounts:
        try:
            found = arm.get(f"{ARM}{r['id']}/managementPolicies/default?api-version=2023-05-01", "A storage lifecycle policy")
        except AdvisorError as exc:
            errors.append(str(exc))
            return  # one failure says enough; the others would fail the same way
        r["facts"]["lifecycle"] = bool(found and ((found.get("properties") or {}).get("policy") or {}).get("rules"))


def collect(arm: Arm, subs: list[dict], now: datetime | None = None, items: list | None = None) -> dict:
    """items: a list to receive Resource Graph's own items, settings and all, for the facts file. The returned list never holds them."""
    now = now or datetime.now(timezone.utc)
    resources, errors, skip, read_all = [], [], None, True
    raw = items if items is not None else []
    ids = [s["id"] for s in subs]
    for _ in range(MAX_PAGES):
        options = {"resultFormat": "objectArray", "$top": PAGE, **({"$skipToken": skip} if skip else {})}
        try:
            page = arm.post(GRAPH, {"subscriptions": ids, "query": QUERY, "options": options}, "The Azure resource list")
        except AdvisorError as exc:
            errors.append(str(exc))
            read_all = False
            break
        for item in page.get("data") or []:
            kind = (_text(item.get("type"), 120) or "").lower()
            whole = str(item.get("id") or "")
            own = whole.lower() if kind == "microsoft.sql/servers/databases" and DATABASE.fullmatch(whole) else top(whole)
            if not own or len(resources) >= MAX_RESOURCES or own.endswith("/databases/master"):
                continue
            raw.append(item)  # every property, for the facts written policies check (azure_facts)
            resources.append({"id": own, "name": _text(item.get("name"), 200) or own.rsplit("/", 1)[-1], "type": kind,
                              "group": _text(item.get("resourceGroup"), 90) or own.split("/")[4], "location": (_text(item.get("location"), 60) or "").lower(),
                              "subscription": str(item.get("subscriptionId") or own.split("/")[2]).lower(), "refs": refs(item, own), "facts": facts(item, kind)})
        skip = page.get("$skipToken")
        if not skip or len(resources) >= MAX_RESOURCES:
            break
    else:
        read_all = False  # more pages than are read
    if len(resources) >= MAX_RESOURCES:
        errors.append(f"Only the first {MAX_RESOURCES} resources were read.")
        read_all = False
    events = []
    if hasattr(arm, "get"):
        lifecycle(arm, resources, errors)
        metrics(arm, resources, errors, now)
        events = activity(arm, subs, errors, now) if hasattr(arm, "pages") else []
    resources.sort(key=lambda r: r["id"])
    # complete: every resource of the subscriptions is listed, so one that is missing is gone
    return {"version": 1, "read_at": now.replace(microsecond=0).isoformat(), "subscriptions": subs, "resources": resources, "errors": errors, "complete": read_all,
            "activity": events}


def run(facts=None) -> dict:
    """The scheduled step: read Resource Graph, write the file. The cost export copy and Advisor are separate steps.

    facts: () -> (the saved Azure policies' specs, each resource's cost over 30 days or None), for the facts file of written policies."""
    import os

    import boto3
    settings = config()
    secret = json.loads(boto3.client("secretsmanager").get_secret_value(SecretId=os.environ["COSTLENS_AZURE_SECRET"])["SecretString"])
    arm = Arm(secret)
    subs = subscriptions(arm)
    if not subs:
        raise AdvisorError("the CostLens reader identity sees no subscription; give it the Reader role on the subscription")
    raw = []
    doc = collect(arm, subs, items=raw)
    from . import azure_commitments  # reservations, savings plans and Azure's recommendations to buy, for Commitments
    try:
        doc["commitments"] = azure_commitments.collect(arm, subs)
    except Exception as exc:  # noqa: BLE001 - the resource list is written either way
        doc["commitments"] = {"errors": [f"Azure commitments could not be read: {type(exc).__name__}"]}
    boto3.client("s3").put_object(Bucket=settings["bucket"], Key=KEY, Body=json.dumps(doc, sort_keys=True).encode(),
                                  ExpectedBucketOwner=os.environ["COSTLENS_ACCOUNT"], ContentType="application/json")
    written = None
    if facts is not None:  # the facts of every resource, for written policies; its own file, so the resource list stays small
        from . import azure_facts
        try:
            specs, costs = facts()
            made = azure_facts.build(arm, raw, doc, specs, costs)
            boto3.client("s3").put_object(Bucket=settings["bucket"], Key=azure_facts.KEY, Body=json.dumps(made, sort_keys=True, separators=(",", ":")).encode(),
                                          ExpectedBucketOwner=os.environ["COSTLENS_ACCOUNT"], ContentType="application/json")
            written = {"resources": len(made["resources"]), "kinds": len({r["kind"] for r in made["resources"]}), "errors": made["errors"][5:]}
        except Exception as exc:  # noqa: BLE001 - the resource list is written either way
            written = {"errors": [f"The facts of written policies could not be written: {type(exc).__name__}: {str(exc)[:200]}"]}
    held = doc["commitments"]
    return {"resources": len(doc["resources"]), "errors": doc["errors"], "facts": written, "commitments": {k: len(held[k]) for k in ("savings_plans", "reservations",
            "savings_plan_recommendations", "reservation_recommendations") if isinstance(held.get(k), list)} | {"errors": held.get("errors", [])}}
