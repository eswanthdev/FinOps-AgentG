"""What an Azure policy can check: one row of facts per resource, from the hourly read of Azure Resource Graph.

Every property Azure gives for a resource becomes a fact under its name in snake_case, the path joined by underscores
(properties.hardwareProfile.vmSize is hardware_profile_vm_size, sku.name is sku_name), so a policy can use anything Azure says about
any type of resource without a line of code per field. A list becomes <name>_count, and a short list of words also the words. A date
also gives <name>_age_days. A tag is tag_<key>. Secrets are never kept, even under a fact nobody reads.

A few facts are worked out because people ask for them and Azure does not give them directly: age_days, power_state and
deallocated_days of a virtual machine, unattached_days of a disk, associated of a public IP, apps / apps_running / apps_stopped of an
App Service plan, has_lifecycle_policy of a storage account, owner, has_owner and environment from the tags, and cost_30d from the cost export.

Usage facts are read only when a saved policy names one: <metric>_<average|maximum|minimum|total>_<N>d for any Azure Monitor metric of
the resource over the last N days (1 to 90), one value a day. A resource younger than the period has no figure, and an average or a
maximum with no measurement has none either: a comparison with a missing fact is not known, never compliant. A total with no
measurement is zero, because Azure records a count only when something happens.

Nothing is written to Azure. The file is written by the jobs function only (azure/resources/facts.json).
"""
from __future__ import annotations

import re
import urllib.parse
from datetime import datetime, timedelta, timezone

from .azure_advisor import ARM, AdvisorError

KEY = "azure/resources/facts.json"
MAX_FACTS, MAX_DEPTH, MAX_TEXT, MAX_LIST_WORDS = 220, 6, 200, 10
MAX_USAGE_READS, MAX_KINDS_DEFINED = 400, 40
IDENT = re.compile(r"[a-z][a-z0-9_]{0,63}")
USAGE = re.compile(r"(?P<metric>[a-z0-9_]+?)_(?P<agg>average|maximum|minimum|total)_(?P<days>\d{1,2})d")
SECRET = re.compile(r"password|secret|token|connection_?string|private_?key|primary_?key|secondary_?key|access_?key|instrumentation_?key|_sas_|^sas_|credential|certificate_?data|signature", re.I)
DATE = re.compile(r"\d{4}-\d{2}-\d{2}(T\d{2}:\d{2}(:\d{2}(\.\d+)?)?(Z|[+-]\d{2}:?\d{2})?)?")
CREATED = ("time_created", "creation_time", "created_date", "creation_date", "created_at", "date_created", "created_time", "created")
KINDS = {  # Azure type -> the name a policy uses; any other type gets <provider>_<type> (microsoft.logic/workflows is logic_workflows)
    "microsoft.compute/virtualmachines": "virtual_machine", "microsoft.compute/virtualmachinescalesets": "vm_scale_set", "microsoft.compute/disks": "disk",
    "microsoft.compute/snapshots": "snapshot", "microsoft.network/publicipaddresses": "public_ip", "microsoft.web/serverfarms": "app_service_plan",
    "microsoft.web/sites": "web_app", "microsoft.storage/storageaccounts": "storage_account", "microsoft.sql/servers": "sql_server",
    "microsoft.sql/servers/databases": "sql_database", "microsoft.sql/managedinstances": "sql_managed_instance", "microsoft.documentdb/databaseaccounts": "cosmos_db",
    "microsoft.keyvault/vaults": "key_vault", "microsoft.containerregistry/registries": "container_registry", "microsoft.network/loadbalancers": "load_balancer",
    "microsoft.network/applicationgateways": "application_gateway", "microsoft.network/natgateways": "nat_gateway",
    "microsoft.operationalinsights/workspaces": "log_analytics_workspace", "microsoft.containerservice/managedclusters": "aks_cluster",
    "microsoft.cognitiveservices/accounts": "cognitive_services", "microsoft.network/networkinterfaces": "network_interface",
    "microsoft.network/virtualnetworks": "virtual_network", "microsoft.network/networksecuritygroups": "network_security_group", "microsoft.cache/redis": "redis_cache",
    "microsoft.search/searchservices": "search_service", "microsoft.insights/components": "application_insights", "microsoft.app/containerapps": "container_app",
    "microsoft.dbforpostgresql/flexibleservers": "postgresql_server", "microsoft.dbformysql/flexibleservers": "mysql_server",
    "microsoft.containerinstance/containergroups": "container_instance", "microsoft.network/privateendpoints": "private_endpoint",
}
WORDS = {"virtual_machine": "virtual machines", "disk": "managed disks", "snapshot": "disk snapshots", "public_ip": "public IP addresses",
         "app_service_plan": "App Service plans", "web_app": "web apps", "function_app": "function apps", "storage_account": "storage accounts",
         "sql_server": "SQL servers", "sql_database": "SQL databases", "cosmos_db": "Cosmos DB accounts", "key_vault": "key vaults",
         "container_registry": "container registries", "load_balancer": "load balancers", "application_gateway": "application gateways",
         "nat_gateway": "NAT gateways", "log_analytics_workspace": "Log Analytics workspaces", "aks_cluster": "AKS clusters",
         "cognitive_services": "Azure OpenAI and Cognitive Services accounts", "any_resource": "any resource"}
ANY = "any_resource"  # a policy on every resource, whatever its type (tags, location, cost)


def snake(name: str) -> str:
    text = re.sub(r"(?<=[a-z0-9])(?=[A-Z])|(?<=[A-Z])(?=[A-Z][a-z])", "_", str(name))
    return re.sub(r"[^a-z0-9]+", "_", text.lower()).strip("_")


def kind_of(azure_type: str, facts: dict | None = None) -> str:
    azure_type = str(azure_type or "").lower()
    if azure_type == "microsoft.web/sites" and "functionapp" in str((facts or {}).get("kind") or "").lower():
        return "function_app"
    found = KINDS.get(azure_type) or snake(azure_type.removeprefix("microsoft.").replace("/", "_"))
    return found[:64] if IDENT.fullmatch(found[:64]) else "other"


def _when(text) -> datetime | None:
    if not isinstance(text, str) or not DATE.fullmatch(text.strip()):
        return None
    try:
        found = datetime.fromisoformat(text.strip().replace("Z", "+00:00"))
    except ValueError:
        return None
    return found if found.tzinfo else found.replace(tzinfo=timezone.utc)


def flatten(item: dict, now: datetime) -> dict:
    """Every plain value of one Resource Graph row, under a fact name. Bounded in number, depth and length."""
    facts: dict = {}

    def put(name: str, value) -> None:
        if len(facts) >= MAX_FACTS or not IDENT.fullmatch(name) or name in facts or SECRET.search(name):
            return
        if isinstance(value, str):
            value = value[:MAX_TEXT]
            when = _when(value)
            if when is not None and len(facts) < MAX_FACTS and IDENT.fullmatch(name + "_age_days"):
                facts[name + "_age_days"] = max(0, (now - when).days)
        facts[name] = value

    def walk(value, path: list[str], depth: int) -> None:
        name = "_".join(p for p in path if p)
        if isinstance(value, dict):
            if depth >= MAX_DEPTH:
                return
            for k, v in value.items():
                walk(v, path + [snake(k)], depth + 1)
        elif isinstance(value, list):
            if not name:
                return
            put(name + "_count", len(value))
            if value and len(value) <= MAX_LIST_WORDS and all(isinstance(v, (str, int, float)) and not isinstance(v, bool) for v in value):
                put(name, ", ".join(str(v) for v in value))
        elif isinstance(value, (bool, int, float)) or (isinstance(value, str) and value != ""):
            if name:
                put(name, value)

    for key in ("name", "kind", "location", "managedBy"):
        if isinstance(item.get(key), str) and item[key]:
            put(snake(key), item[key][:MAX_TEXT])
    put("type", str(item.get("type") or "").lower())
    put("resource_group", str(item.get("resourceGroup") or ""))
    put("subscription_id", str(item.get("subscriptionId") or "").lower())
    walk(item.get("sku") or {}, ["sku"], 1)
    walk(item.get("identity") or {}, ["identity"], 1)
    if isinstance(item.get("zones"), list):
        walk(item["zones"], ["zones"], 1)
    walk(item.get("properties") or {}, [], 0)
    tags = item.get("tags") if isinstance(item.get("tags"), dict) else {}
    facts["tags_read"] = True
    for key, value in list(tags.items())[:50]:
        name = "tag_" + snake(key)
        if IDENT.fullmatch(name) and not SECRET.search(name) and name not in facts:
            facts[name] = str(value)[:MAX_TEXT]
    facts["tag_count"] = len(tags)
    return facts


def derive(row: dict, inventory: dict, events: dict, now: datetime) -> None:
    """The facts worked out for one resource. inventory: the hourly resource list by ID; events: Activity Log lines by resource."""
    f, kind = row["facts"], row["kind"]
    ages = [f.get(c + "_age_days") for c in CREATED if isinstance(f.get(c + "_age_days"), int)]
    if ages:
        f["age_days"] = max(ages)
    mine = inventory.get(row["id"]) or {}
    known = mine.get("facts") or {}
    if known.get("owner"):
        f["owner"] = known["owner"]
    if known.get("env"):
        f["environment"] = "non-production" if known["env"] == "nonprod" else "production"
    if f.get("tags_read") is True:  # decided for every resource whose tags were read, so "no owner" is never "not known"
        f["has_owner"] = bool(f.get("owner"))
    if kind == "virtual_machine":
        code = str(f.get("extended_instance_view_power_state_code") or "")
        if code:
            f["power_state"] = code.rsplit("/", 1)[-1].lower()
        if f.get("hardware_profile_vm_size"):
            f["vm_size"] = f["hardware_profile_vm_size"]
        if f.get("storage_profile_os_disk_os_type"):
            f["os_type"] = f["storage_profile_os_disk_os_type"]
        last = {}
        for e in events.get(row["id"], []):  # newest first
            op = e["operation"].lower()
            for word in ("deallocate", "poweroff", "start", "restart"):
                if op.endswith(f"/{word}/action") and word not in last:
                    last[word] = e["time"]
        def since(word):  # days since the last such action in the Activity Log (30 days); not known when it is older
            when = _when(last.get(word))
            return None if when is None else max(0, (now - when).days)
        if f.get("power_state") == "deallocated":
            f["deallocated_days"] = since("deallocate")
        elif f.get("power_state") == "running":
            f["deallocated_days"] = 0
        if f.get("power_state") in ("stopped", "deallocated"):
            f["stopped_days"] = since("deallocate") if f["power_state"] == "deallocated" else since("poweroff")
        elif f.get("power_state") == "running":
            f["stopped_days"] = 0
    elif kind == "disk":
        state = str(f.get("disk_state") or "")
        if state:
            f["attached"] = state.lower() != "unattached"
            f["unattached_days"] = 0 if f["attached"] else f.get("last_ownership_update_time_age_days", f.get("time_created_age_days"))
    elif kind == "public_ip":
        f["associated"] = bool(f.get("ip_configuration_id") or f.get("nat_gateway_id"))
    elif kind == "app_service_plan":
        sites = [r for r in inventory.values() if r.get("type") == "microsoft.web/sites" and row["id"] in (r.get("refs") or [])]
        f["apps"] = len(sites)
        f["apps_running"] = sum(1 for s in sites if str((s.get("facts") or {}).get("state") or "").lower() == "running")
        f["apps_stopped"] = f["apps"] - f["apps_running"]
    elif kind == "storage_account" and isinstance(known.get("lifecycle"), bool):
        f["has_lifecycle_policy"] = known["lifecycle"]


def wanted_usage(specs: list[dict]) -> dict[str, set[str]]:
    """kind -> the usage facts the saved Azure policies compare."""
    out: dict[str, set[str]] = {}
    for spec in specs:
        for group in spec.get("any_of", []):
            for atom in group:
                for name in (atom.get("field"), atom.get("other_field")):
                    m = USAGE.fullmatch(name or "")
                    if m and 1 <= int(m["days"]) <= 90:
                        out.setdefault(spec["service"], set()).add(name)
    return out


def definitions(arm, rows: list[dict], errors: list[str]) -> dict:
    """kind -> the Azure Monitor metrics its resources offer: [{"fact", "name", "unit"}], from one resource of each kind."""
    out, seen = {}, set()
    for row in rows:
        if row["kind"] in seen or len(seen) >= MAX_KINDS_DEFINED:
            continue
        seen.add(row["kind"])
        try:
            found = arm.get(f"{ARM}{row['id']}/providers/Microsoft.Insights/metricDefinitions?api-version=2018-01-01", "Azure Monitor metric definitions") or {}
        except AdvisorError:
            continue  # this type has no metrics, or Azure did not answer: its policies have no usage facts
        listed = []
        for d in (found.get("value") or [])[:80]:
            name = str(((d.get("name") or {}).get("value")) or "")
            fact = snake(name)
            if name and IDENT.fullmatch(fact):
                listed.append({"fact": fact, "name": name[:120], "unit": str(d.get("unit") or "")[:30]})
        if listed:
            out[row["kind"]] = listed
    return out


def usage(arm, rows: list[dict], wanted: dict[str, set[str]], defined: dict, errors: list[str], now: datetime) -> None:
    """Reads each usage fact a saved policy names, for the resources of its kind (at most MAX_USAGE_READS a run)."""
    from concurrent.futures import ThreadPoolExecutor
    jobs = []
    for row in rows:
        names = {d["fact"]: d["name"] for d in defined.get(row["kind"], [])}
        for fact in sorted(wanted.get(row["kind"], set()) | wanted.get(ANY, set())):
            m = USAGE.fullmatch(fact)
            if m and m["metric"] in names:
                jobs.append((row, fact, names[m["metric"]], m["agg"], int(m["days"])))
    failed = []

    def read(job):
        row, fact, metric, agg, days = job
        if not isinstance(row["facts"].get("age_days"), int) or row["facts"]["age_days"] < days:
            return  # younger than the period, or its age is not known: no figure
        start = (now - timedelta(days=days)).strftime("%Y-%m-%dT%H:%M:%SZ")
        span = urllib.parse.quote(f"{start}/{now.strftime('%Y-%m-%dT%H:%M:%SZ')}", safe="")
        try:
            found = arm.get(f"{ARM}{row['id']}/providers/Microsoft.Insights/metrics?api-version=2023-10-01&metricnames={urllib.parse.quote(metric, safe='')}"
                            f"&timespan={span}&interval=P1D&aggregation={agg.capitalize()}", "Azure Monitor metrics") or {}
        except AdvisorError as exc:
            failed.append(str(exc))
            return
        points = [p.get(agg) for m in (found.get("value") or [])[:1] for s in (m.get("timeseries") or [])[:1] for p in (s.get("data") or [])]
        numbers = [float(p) for p in points if isinstance(p, (int, float)) and not isinstance(p, bool)]
        if agg == "total":
            row["facts"][fact] = round(sum(numbers), 4)
        elif numbers:
            row["facts"][fact] = round({"average": sum(numbers) / len(numbers), "maximum": max(numbers), "minimum": min(numbers)}[agg], 4)

    if jobs and hasattr(arm, "_headers"):
        arm._headers()
    with ThreadPoolExecutor(8) as pool:
        list(pool.map(read, jobs[:MAX_USAGE_READS]))
    if len(jobs) > MAX_USAGE_READS:
        errors.append(f"Only {MAX_USAGE_READS} of {len(jobs)} usage figures were read this hour.")
    if failed:
        errors.append(f"{len(failed)} usage figure{'s' if len(failed) != 1 else ''} could not be read: {failed[0][:200]}")


def build(arm, raw: list[dict], inventory_doc: dict, specs: list[dict], costs: dict | None, now: datetime | None = None) -> dict:
    """The facts file: every resource with its facts, the metrics each kind offers, and what could not be read."""
    from .azure_resources import top
    now = now or datetime.now(timezone.utc)
    errors: list[str] = []
    inventory = {r["id"]: r for r in inventory_doc.get("resources") or []}
    events: dict = {}
    for e in inventory_doc.get("activity") or []:
        events.setdefault(e["resource"], []).append(e)
    rows = []
    for item in raw:
        whole = str(item.get("id") or "")
        own = whole.lower() if str(item.get("type") or "").lower() == "microsoft.sql/servers/databases" else top(whole)
        if not own or own.endswith("/databases/master"):
            continue
        facts = flatten(item, now)
        row = {"id": own, "type": str(item.get("type") or "").lower(), "kind": kind_of(item.get("type"), facts), "name": str(item.get("name") or "")[:200],
               "subscription": str(item.get("subscriptionId") or "").lower(), "location": str(item.get("location") or "").lower(), "facts": facts}
        derive(row, inventory, events, now)
        if costs is not None:
            row["facts"]["cost_30d"] = round(costs.get(own, 0) / 1e9, 2)  # in the bill's currency; a resource the export does not name cost nothing
            row["cost_nanos"] = int(costs.get(own, 0))  # the exact figure for sums; cost_30d is for policies to compare
        rows.append(row)
    rows.sort(key=lambda r: r["id"])
    wanted = wanted_usage(specs)
    defined = definitions(arm, rows, errors) if hasattr(arm, "get") else {}
    if wanted and hasattr(arm, "get"):
        usage(arm, rows, wanted, defined, errors, now)
    return {"version": 1, "read_at": now.replace(microsecond=0).isoformat(), "complete": inventory_doc.get("complete") is True,
            "subscriptions": inventory_doc.get("subscriptions") or [], "resources": rows, "metrics": defined, "costs_read": costs is not None,
            "errors": (inventory_doc.get("errors") or [])[:5] + errors[:5]}
