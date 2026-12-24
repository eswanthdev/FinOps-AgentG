"""What-if: what a change would do to the monthly bill, for anything that is in the bill.

The bill gives each item's cost, when it was first and last charged, and how its cost is spread over the week. From that come the
monthly cost of what is still running, and the cost after stopping it, running it for fewer hours, using more or less of it, or
switching its type or Region. Nothing is changed in AWS. Money is integer nano-USD. When the bill or the AWS price list cannot
answer, the item keeps its cost and says why.
"""
from __future__ import annotations

import json
import re
from datetime import date, datetime, timedelta
from decimal import Decimal

from . import sections
from .athena import _literal, display
from .model import CostQuery, QueryError

DAYS, HOURS_IN_MONTH, PAGE, ENDED, MAX_ITEMS = 30, 730, 80, 20, 100  # AWS also counts a month as 730 hours
USED = ("Usage", "DiscountedUsage", "SavingsPlanCoveredUsage")
REST = "(smaller items)"
ACTIONS = ("none", "stop", "delete", "hours", "percent", "type", "region")
WORD = re.compile(r"[a-z0-9][a-z0-9_.:/-]{2,127}")
TYPE = re.compile(r"(?:smaller|bigger|graviton|gp3|s3-ia|s3-instant|(?:db\.|cache\.)?[a-z][a-z0-9-]{0,14}\.(?:nano|micro|small|medium|large|\d{0,2}xlarge|metal)(?:\.search)?)")
# AWS Region -> the prefixes its usage types can have.
REGIONS = {"us-east-1": ("", "USE1-"), "us-east-2": ("USE2-",), "us-west-1": ("USW1-",), "us-west-2": ("USW2-",), "ca-central-1": ("CAN1-",), "sa-east-1": ("SAE1-",),
           "eu-west-1": ("EU-", "EUW1-"), "eu-west-2": ("EUW2-",), "eu-west-3": ("EUW3-",), "eu-central-1": ("EUC1-",), "eu-north-1": ("EUN1-",), "eu-south-1": ("EUS1-",),
           "ap-south-1": ("APS3-",), "ap-southeast-1": ("APS1-",), "ap-southeast-2": ("APS2-",), "ap-northeast-1": ("APN1-",), "ap-northeast-2": ("APN2-",),
           "ap-northeast-3": ("APN3-",), "ap-east-1": ("APE1-",), "me-south-1": ("MES1-",), "af-south-1": ("AFS1-",)}
_PREFIX = re.compile(r"^(?:" + "|".join(sorted({p[:-1] for v in REGIONS.values() for p in v if p}, key=len, reverse=True)) + r")-")

# What each charge is: (service, usage type, name, how it behaves, what to check first). The first match counts.
# pause: can be off for some hours. fixed: runs until it is deleted. storage: costs money until the data is deleted. use: costs money only when used.
KINDS = [
    (r"AmazonEC2", r"(BoxUsage|SpotUsage|DedicatedUsage|UnusedBox)", "Server", "pause", "Everything on the server goes offline. Its disks and fixed IP addresses keep costing money while it is stopped."),
    (r"AmazonRDS|DocDB|Neptune", r"(InstanceUsage|Multi-AZ\w*Usage|ServerlessV2\w*Usage|ServerlessUsage)", "Database", "pause", "Applications lose the database. AWS starts a stopped database again after 7 days, so it has to be stopped again."),
    (r"Redshift", r"Node", "Data warehouse", "pause", "Queries and loads stop while the warehouse is paused."),
    (r"", r"Fargate", "Container", "pause", "The service on these containers goes offline."),
    (r"AppRunner|SageMaker", r"(Notebk|Notebook|Studio|App|Provisioned)", "Workspace", "pause", "People cannot use it while it is off. Save open work first."),
    (r"", r"LoadBalancerUsage", "Load balancer", "fixed", "Everything behind it becomes unreachable. A load balancer cannot be paused, only deleted."),
    (r"", r"NatGateway-Hours", "NAT gateway", "fixed", "Private servers lose internet access. A NAT gateway cannot be paused, only deleted."),
    (r"", r"VpcEndpoint", "VPC endpoint", "fixed", "Private access to that service stops. It cannot be paused, only deleted."),
    (r"", r"PublicIPv4:IdleAddress", "Unused public IP address", "fixed", "Nothing uses this address now. Once released, you cannot get the same address back."),
    (r"", r"PublicIPv4", "Public IP address", "fixed", "Whatever uses this address loses it. Check what is attached first."),
    (r"ElastiCache|MemoryDB", r"(NodeUsage|Serverless)", "Cache", "fixed", "Applications lose the cache and the data in it. It cannot be paused, only deleted."),
    (r"AmazonES|OpenSearch", r"ESInstance", "Search cluster", "fixed", "Search stops. It cannot be paused, only deleted."),
    (r"AmazonEKS", r"", "Kubernetes cluster", "fixed", "The cluster and everything on it goes away. It cannot be paused, only deleted."),
    (r"kms", r"KMS-Keys", "Encryption key", "fixed", "Data encrypted with a deleted key can never be read again. AWS waits 7 to 30 days before it deletes a key."),
    (r"AmazonEC2", r"EBS:Snapshot", "Disk snapshot", "storage", "You can no longer restore from a deleted snapshot."),
    (r"AmazonEC2", r"EBS:", "Disk", "storage", "Data on a deleted disk is gone. Take a snapshot first."),
    (r"AmazonRDS|DocDB|Neptune", r"(Storage|Backup|Snapshot)", "Database storage", "storage", "Data and backups are gone once deleted. Take a final snapshot first."),
    (r"AWSBackup", r"", "Backup", "storage", "You can no longer restore from deleted backups. Check your retention rules."),
    (r"AmazonS3|Glacier", r"(TimedStorage|ByteHrs)", "Stored files", "storage", "Deleted files are gone unless versioning keeps a copy."),
    (r"", r"(TimedStorage|StorageUsage|ByteHrs|StorageLens|Storage)", "Stored data", "storage", "Deleted data is gone. Check who still reads it."),
]
USE = ("Use", "use", "Whatever uses it stops working. It only costs money while it is used.")
# Azure: (pattern over "service|meter|resource ID", name, how it behaves, what to check first). The first match counts.
AZURE_KINDS = [
    (r"^Virtual Machines[^|]*\|.*/microsoft\.compute/virtualmachines(scalesets)?/", "Virtual machine", "pause",
     "Everything on the machine goes offline. Stop it from the Azure portal (deallocate) or Azure keeps charging for it. Its disks and public IP addresses keep costing money while it is stopped."),
    (r"/microsoft\.compute/snapshots/", "Disk snapshot", "storage", "You can no longer restore from a deleted snapshot."),
    (r"/microsoft\.compute/disks/", "Disk", "storage", "Data on a deleted disk is gone. Take a snapshot first."),
    (r"/microsoft\.network/publicipaddresses/", "Public IP address", "fixed", "Whatever uses this address loses it. A static address you release cannot be got back."),
    (r"/microsoft\.network/(loadbalancers|applicationgateways)/", "Load balancer", "fixed", "Everything behind it becomes unreachable. It cannot be paused, only deleted."),
    (r"/microsoft\.network/(natgateways|virtualnetworkgateways|bastionhosts|azurefirewalls)/", "Gateway", "fixed", "Whatever connects through it loses the connection. It cannot be paused, only deleted."),
    (r"/microsoft\.web/serverfarms/", "App Service plan", "fixed",
     "Every app on this plan goes offline. A plan costs the same whether its apps are running or stopped: only scaling it down or deleting it saves money."),
    (r"/microsoft\.containerservice/managedclusters/", "Kubernetes cluster", "pause", "Everything on the cluster stops while it is stopped. Its disks keep costing money."),
    (r"/microsoft\.containerregistry/registries/", "Container registry", "fixed", "Deployments that pull images from it fail. Images are gone once it is deleted."),
    (r"/microsoft\.dbfor(postgresql|mysql)/flexibleservers/", "Database", "pause", "Applications lose the database. Azure starts a stopped server again after 7 days."),
    (r"/microsoft\.(sql|documentdb|dbforpostgresql|dbformysql|dbformariadb)/", "Database", "fixed", "Applications lose the database. Take a backup first; a provisioned database cannot be paused."),
    (r"/microsoft\.cache/", "Cache", "fixed", "Applications lose the cache and the data in it. It cannot be paused, only deleted."),
    (r"/microsoft\.search/searchservices/", "Search service", "fixed", "Search stops and its indexes are gone. It cannot be paused, only deleted."),
    (r"/microsoft\.recoveryservices/vaults/", "Backup", "storage", "You can no longer restore from deleted backups. Check your retention rules."),
    (r"/microsoft\.storage/storageaccounts/.*", "Stored data", "use", "Whatever reads or writes this storage account stops working."),
]
# Google Cloud: (pattern over "service|SKU|resource ID", name, how it behaves, what to check first). The first match counts.
GCP_KINDS = [
    (r"\|[^|]*snapshot[^|]*\||/snapshots/", "Disk snapshot", "storage", "You can no longer restore from a deleted snapshot."),
    (r"\|[^|]*(static ip|external ip|ip address)[^|]*\||/addresses/", "IP address", "fixed",
     "Whatever uses this address loses it. A static address you release cannot be got back. An address no VM uses is charged by the hour."),
    (r"^Compute Engine\|[^|]*(pd capacity|ssd backed pd|balanced pd|hyperdisk|regional pd|storage pd)|/disks/", "Disk", "storage",
     "Data on a deleted disk is gone. Take a snapshot first. A disk keeps costing money while its VM is stopped."),
    (r"^Compute Engine\|[^|]*(instance core|instance ram|predefined|custom|core running|ram running|gpu|sole tenancy)|/instances/", "VM", "pause",
     "Everything on the VM goes offline. A stopped VM costs nothing for its processor and memory, but its disks and static addresses keep costing money."),
    (r"^(Kubernetes Engine|GKE)", "Kubernetes cluster", "fixed", "The cluster and everything on it goes away. A cluster's management fee is charged until it is deleted."),
    (r"^Cloud SQL\|[^|]*(storage|backup)", "Database storage", "storage", "Data and backups are gone once deleted. Take an export first."),
    (r"^(Cloud SQL|AlloyDB|Cloud Spanner|Cloud Bigtable)", "Database", "pause", "Applications lose the database. A stopped Cloud SQL instance still pays for its storage."),
    (r"^(Cloud Memorystore|Memorystore)", "Cache", "fixed", "Applications lose the cache and the data in it. It cannot be paused, only deleted."),
    (r"^Networking\|[^|]*(nat gateway|cloud nat)", "NAT gateway", "fixed", "Private VMs lose internet access. It cannot be paused, only deleted."),
    (r"^Networking\|[^|]*(load balanc|forwarding rule)", "Load balancer", "fixed", "Everything behind it becomes unreachable. It cannot be paused, only deleted."),
    (r"^(Cloud Storage)\|[^|]*storage", "Stored files", "storage", "Deleted files are gone unless object versioning or soft delete keeps a copy."),
    (r"^BigQuery\|[^|]*storage", "Stored data", "storage", "Deleted tables are gone after the time-travel window. Check who still queries them."),
    (r"^Cloud Logging\|[^|]*(storage|retention)", "Stored logs", "storage", "Deleted logs are gone. Check no audit needs them."),
]
AZURE_STORED = re.compile(r"(?i)\|[^|]*(data stored|capacity|stored)[^|]*\|")  # a storage account's stored data costs money until it is deleted
# Services where switching off has an effect that people often miss, and why some of them cost nothing.
SERVICES = [
    (r"CloudTrail", "You lose the record of who did what in the account. Keep at least one trail for security.",
     "AWS does not charge for the first copy of management events in each Region. A second trail with the same events, or a trail with data events, is charged. The log files are charged under S3."),
    (r"CloudWatch", "Alarms, dashboards or logs stop, so a problem can go unnoticed.", "Small use of CloudWatch is free."),
    (r"AWSConfig", "You lose the history of configuration changes, and rules that depend on it stop.", ""),
    (r"GuardDuty|SecurityHub|Inspector|Macie", "You lose security findings. Ask the security team first.", ""),
    (r"AWSCostExplorer", "Tools that read cost through the AWS API stop, including parts of CostLens. The Cost Explorer page in AWS stays free.", ""),
    (r"Bedrock", "Applications that call these AI models or agents stop working, including CostLens if it uses them.", ""),
    (r"AWSLambda", "Functions stop running. They only cost money while they run.", "The first million requests each month are free."),
    (r"Athena", "Reports that query the data lake stop, including CostLens.", ""),
]
_SIZES = ("nano", "micro", "small", "medium", "large", "xlarge", "2xlarge", "4xlarge", "8xlarge", "12xlarge", "16xlarge", "24xlarge")
_INSTANCE = re.compile(r"(?P<pre>db\.|cache\.)?(?P<family>[a-z]+\d+[a-z-]*)\.(?P<size>nano|micro|small|medium|large|\d{0,2}xlarge|metal)")


def div(n: int, d: int) -> int:
    """n / d to the nearest whole number, half to even."""
    q, r = divmod(n, d)
    return q + (2 * r > d or 2 * r == d and q % 2)


# ------------------------------------------------------------------ the scenario
def _whole(value, low: int, high: int, what: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or not low <= value <= high:
        raise QueryError(f"{what} must be a whole number from {low} to {high}.")
    return value


def validate(raw) -> dict:
    """A scenario with only the known parts, or a QueryError that says what to change."""
    if not isinstance(raw, dict):
        raise QueryError("Say what to change.")
    action = raw.get("action", "none")
    if action not in ACTIONS:
        raise QueryError("Choose what to change.")
    label, words, items = raw.get("label") or "", raw.get("words") or [], raw.get("items")
    if not isinstance(label, str) or not isinstance(words, list) or len(words) > 8 or not all(isinstance(w, str) and WORD.fullmatch(w) for w in words):
        raise QueryError("The name to look for is not valid.")
    if items is not None and (not isinstance(items, list) or len(items) > MAX_ITEMS or not all(isinstance(i, str) and 0 < len(i) <= 700 for i in items)):
        raise QueryError("The chosen items are not valid.")
    filters = CostQuery.from_dict({"start": "2026-01-01", "end": "2026-01-02", "group_by": None, "filters": raw.get("filters") or {}}).to_dict()["filters"]
    topic = raw.get("topic") or ""
    if not isinstance(topic, str) or topic and topic not in topics():
        raise QueryError("This kind of cost is not known.")
    section, part, find = raw.get("section") or "", raw.get("kind") or "", raw.get("find") or ""
    if not all(isinstance(v, str) for v in (section, part, find)) or section and section not in sections.SECTIONS or part and not (section and sections.KIND.fullmatch(part)):
        raise QueryError("Choose a section from the list.")
    find = " ".join(find.lower().split())
    if find and not (section and sections.FIND.fullmatch(find)):
        raise QueryError("Search for part of a name or an ID, with letters and numbers.")
    found = {"action": action, "filters": filters, "topic": topic, "section": section, "kind": part, "find": find, "page": _whole(raw.get("page") or 1, 1, 1000, "The page"), "label": label.strip()[:80], "words": words, "items": items, "zone": _whole(raw.get("zone", 0), -840, 840, "The time zone")}
    if action == "hours":
        off = raw.get("off") if isinstance(raw.get("off"), dict) else {}
        found["off"] = {"night": off.get("night") is True, "weekend": off.get("weekend") is True,
                        "start": _whole(off.get("start", 20), 0, 23, "The hour"), "end": _whole(off.get("end", 8), 0, 23, "The hour")}
        if not (found["off"]["night"] or found["off"]["weekend"]) or found["off"]["night"] and found["off"]["start"] == found["off"]["end"]:
            raise QueryError("Choose the hours when it is off.")
    if action == "percent":
        found["percent"] = _whole(raw.get("percent"), -100, 1000, "The percentage")
    if action in ("type", "region"):
        to = raw.get("to")
        if not isinstance(to, str) or not (to in REGIONS if action == "region" else TYPE.fullmatch(to)):
            raise QueryError("Choose a Region from the list." if action == "region" else "Give a type such as t3.micro, gp3 or Graviton.")
        found["to"] = to
    return found


# ------------------------------------------------------------------ facts from the bill
def _query(filters: dict, today: date) -> CostQuery:
    return CostQuery.from_dict({"start": (today - timedelta(days=DAYS)).isoformat(), "end": (today + timedelta(days=1)).isoformat(), "group_by": None,
                                "filters": filters, "credits": "exclude"})


def topics() -> dict:
    """Kinds of cost a person can name, such as Load balancers: name -> (billing field, pattern). Fixed in the code, never typed by a person."""
    from ..agent.dashboard_plan import _FAMILIES, _TOPICS
    return {**{label: ("service", values) for _, label, values in _FAMILIES}, **{label: (field, values) for _, label, field, values in _TOPICS}}


def _narrow_section(backend, section: str, part: str, find: str) -> str:
    if not all(isinstance(v, str) for v in (section, part, find)) or section and section not in sections.SECTIONS or (part or find) and not section or find and not sections.FIND.fullmatch(find):
        raise ValueError("invalid section")
    resource = "coalesce(line_item_resource_id, '')"
    narrow = sections.narrow(section, part, sections.sql("line_item_product_code", "line_item_usage_type", resource))
    if find:
        name = next((k for k in backend.scope.tag_keys if k.lower() in ("user_name", "user:name", "name")), None)
        texts = [resource, "line_item_usage_type", *([f"coalesce({backend._dimension('tag:' + name)}, '')"] if name else [])]
        narrow += " AND (" + " OR ".join(f"strpos(lower({t}), {_literal(find)}) > 0" for t in texts) + ")"
    return narrow


def _when(hour: str) -> str:
    return f"date_parse({hour}, '%Y-%m-%d %H')"


def _running(first: str, last: str, hours: str, latest: str) -> tuple[str, str]:
    """(is a line still running, its hours to divide by), in Athena. The same rules as `measure`."""
    ran = f"(date_diff('hour', {_when(first)}, {_when(last)}) + 1)"
    steady = f"({hours} * 10 >= {ran} * 8 AND {hours} > 1)"
    return (f"(date_diff('hour', {_when(last)}, {_when(latest)}) <= CASE WHEN {steady} THEN 12 ELSE 72 END)",
            f"CASE WHEN {steady} THEN {ran} ELSE greatest(date_diff('hour', {_when(first)}, {_when(latest)}) + 1, 24) END")


def _monthly(backend, today: date, filters: dict) -> tuple[str, list]:
    """Common table expressions m (the latest hour) and l: every running line with its monthly cost, its item and its resource."""
    where, params = backend._where(_query(filters, today))
    hour = "replace(substr(CAST(line_item_usage_start_date AS VARCHAR), 1, 13), 'T', ' ')"
    running, span = _running("first", "last", "hours", "latest")
    return (f"h AS (SELECT line_item_usage_account_id AS account, line_item_product_code AS service, coalesce(line_item_resource_id, '') AS resource, line_item_usage_type AS usage_type, "
            f"coalesce(line_item_operation, '') AS operation, coalesce(product_region_code, '') AS region, line_item_line_item_type <> 'Usage' AS covered, "
            f"SUM({backend._nanos(f'coalesce({backend._workflow_amortized()}, 0)')}) AS n, min({hour}) AS first, max({hour}) AS last, count(DISTINCT {hour}) AS hours, "
            f"count_if(coalesce(line_item_currency_code, 'USD') <> 'USD') AS foreign_rows FROM {backend._table('cur')} WHERE {where} AND line_item_line_item_type IN ({','.join(map(_literal, USED))}) GROUP BY 1,2,3,4,5,6,7), "
            f"m AS (SELECT max(last) AS latest, SUM(foreign_rows) AS foreign_rows FROM h), "
            f"l AS (SELECT h.account, h.service, h.resource, h.usage_type, concat(h.account, '|', h.service, '|', CASE WHEN h.resource = '' THEN concat('use:', h.usage_type) ELSE h.resource END) AS item, "
            f"CAST(round(CAST(h.n AS DECIMAL(28,0)) * {HOURS_IN_MONTH} / {span}) AS DECIMAL(38,0)) AS monthly FROM h CROSS JOIN m WHERE h.n > 0 AND {running})"), params


def athena_sections(backend, today: date, account: str = "") -> dict:
    """What each group of each section costs a month if it goes on like this."""
    tables, params = _monthly(backend, today, {"account": [account]} if account else {})
    rows, evidence = backend._execute("cur", f"WITH {tables}, p AS (SELECT {sections.sql('service', 'usage_type', 'resource')} AS place, item, monthly FROM l) "
                                      f"SELECT (SELECT latest FROM m) AS latest, (SELECT CAST(foreign_rows AS VARCHAR) FROM m) AS foreign_rows, place, count(DISTINCT item) AS items, "
                                      f"CAST(SUM(monthly) AS VARCHAR) AS now FROM p GROUP BY place ORDER BY SUM(monthly) DESC LIMIT {backend.scope.max_rows}", params)
    if rows and int(rows[0]["foreign_rows"] or 0):
        raise ValueError("What-if needs a bill in US dollars.")
    return {"rows": [{"place": r["place"], "items": int(r["items"]), "now": int(Decimal(r["now"]))} for r in rows], "latest": rows[0]["latest"] if rows else None, "evidence": [evidence]}


def athena_costs(backend, ids: list[str], today: date) -> dict:
    """Monthly cost and item ID of disks and fixed IP addresses, by their short ID."""
    ids = sorted({i for i in ids if isinstance(i, str) and re.fullmatch(r"(?:vol|eipalloc)-[0-9a-f]{1,40}", i)})[:800]
    if not ids:
        return {}
    tables, params = _monthly(backend, today, {})
    rows, _ = backend._execute("cur", f"WITH {tables}, c AS (SELECT regexp_extract(resource, '[^/:]+$') AS id, item, monthly FROM l WHERE service IN ('AmazonEC2', 'AmazonVPC')) "
                               f"SELECT id, min(item) AS item, CAST(SUM(monthly) AS VARCHAR) AS now FROM c WHERE id IN ({','.join(map(_literal, ids))}) GROUP BY id LIMIT {backend.scope.max_rows}", params)
    return {r["id"]: {"item": r["item"], "now": int(Decimal(r["now"]))} for r in rows}


def local_sections(conn, today: date) -> dict:
    facts, groups = local_facts(conn, {}, [], "", today, page=None), {}
    for x in facts["lines"]:
        m = measure(x, facts["latest"])
        if m["running"]:
            g = groups.setdefault("/".join(sections.place(x["service"], x["usage_type"], x["resource"])), {"items": set(), "now": 0})
            g["items"].add(item_id(x))
            g["now"] += m["now"]
    return {"rows": [{"place": p, "items": len(g["items"]), "now": g["now"]} for p, g in groups.items()], "latest": facts["latest"], "evidence": []}


def athena_facts(backend, filters: dict, words: list[str], topic: str, today: date, section: str = "", part: str = "", find: str = "", page: int = 1) -> dict:
    """Cost, first and last hour, and cost per hour of the week for each resource and usage type. Items that were asked for by name come first."""
    if not isinstance(words, list) or len(words) > 8 or not all(isinstance(w, str) and WORD.fullmatch(w) for w in words):
        raise ValueError("invalid names")
    where, params = backend._where(_query(filters, today))
    whole, whole_params = backend._where(_query({}, today))
    narrow = ""
    if topic:
        field, pattern = topics()[topic]
        narrow = f" AND regexp_like(coalesce({backend._dimension(field)}, ''), {_literal('(?i)' + pattern)})"
    narrow += _narrow_section(backend, section, part, find)
    used = f"line_item_line_item_type IN ({','.join(map(_literal, USED))})"
    hour = "replace(substr(CAST(line_item_usage_start_date AS VARCHAR), 1, 13), 'T', ' ')"
    if isinstance(page, bool) or not isinstance(page, int) or not 1 <= page <= 1000:
        raise ValueError("invalid page")
    named = " OR ".join(f"strpos(lower(resource), {_literal(w)}) > 0" for w in words) or "false"
    keys = "resource, service, usage_type, operation, region, account, covered"
    item = "account, service, CASE WHEN resource = '' THEN usage_type ELSE resource END"
    running, span = _running("first", "last", "hours", "latest")
    low = (page - 1) * PAGE
    # Running items first, page by page. The first page also has the rest of them added together, and the items that stopped last cost.
    on_page = f"(u.live AND u.place > {low} AND u.place <= {low + PAGE}" + (f" OR NOT u.live AND u.place <= {ENDED})" if page == 1 else ")")
    rest = f"u.live AND u.running AND u.place > {PAGE}" if page == 1 else "false"
    kept = f"({on_page} OR {rest})"
    own = lambda column, other: f"CASE WHEN {on_page} THEN h.{column} ELSE {_literal(other)} END AS {column}"
    sql = (f"WITH h AS (SELECT coalesce(line_item_resource_id, '') AS resource, line_item_product_code AS service, line_item_usage_type AS usage_type, "
           f"coalesce(line_item_operation, '') AS operation, coalesce(product_region_code, '') AS region, line_item_usage_account_id AS account, "
           f"line_item_line_item_type <> 'Usage' AS covered, {hour} AS hour, SUM({backend._nanos(f'coalesce({backend._workflow_amortized()}, 0)')}) AS n, "
           f"count_if(coalesce(line_item_currency_code, 'USD') <> 'USD') AS foreign_rows "
           f"FROM {backend._table('cur')} WHERE {where} AND {used}{narrow} GROUP BY 1,2,3,4,5,6,7,8), "
           f"e AS (SELECT max({hour}) AS latest FROM {backend._table('cur')} WHERE {whole} AND {used}), "
           f"k AS (SELECT {keys}, SUM(n) AS nanos, min(hour) AS first, max(hour) AS last, count(DISTINCT hour) AS hours FROM h GROUP BY {keys} HAVING SUM(n) > 0), "
           f"t AS (SELECT {keys}, nanos, {running} AS running, CAST(round(CAST(nanos AS DECIMAL(28,0)) * {HOURS_IN_MONTH} / {span}) AS DECIMAL(38,0)) AS monthly FROM k CROSS JOIN e), "
           f"i AS (SELECT *, SUM(nanos) OVER (PARTITION BY {item}) AS total, max(CASE WHEN running THEN 1 ELSE 0 END) OVER (PARTITION BY {item}) = 1 AS live FROM t), "
           f"u AS (SELECT *, dense_rank() OVER (PARTITION BY live ORDER BY ({named}) DESC, total DESC, {item}) AS place FROM i), "
           f"m AS (SELECT (SELECT latest FROM e) AS latest, (SELECT count(*) FROM h) AS seen, (SELECT coalesce(SUM(foreign_rows), 0) FROM h) AS foreign_rows, "
           f"(SELECT coalesce(max(place), 0) FROM u WHERE live) AS running_items, (SELECT coalesce(max(place), 0) FROM u WHERE NOT live) AS ended_items), "
           f"j AS (SELECT {own('resource', REST)}, h.service, {own('usage_type', '')}, {own('operation', '')}, {own('region', '')}, h.account, h.covered, h.hour, h.n "
           f"FROM h JOIN u ON " + " AND ".join(f"h.{k} = u.{k}" for k in keys.split(", ")) + f" WHERE {kept}), "
           f"c AS (SELECT account, service, covered, CAST(SUM(monthly) AS VARCHAR) AS monthly FROM u WHERE {rest} GROUP BY 1, 2, 3), "
           f"w AS (SELECT {keys}, (day_of_week(date(substr(hour, 1, 10))) - 1) * 24 + CAST(substr(hour, 12, 2) AS INTEGER) AS slot, SUM(n) AS n, min(hour) AS first, max(hour) AS last, "
           f"count(DISTINCT hour) AS hours FROM j GROUP BY {keys}, 8), "
           f"l AS (SELECT {keys}, CAST(SUM(n) AS VARCHAR) AS nanos, min(first) AS first, max(last) AS last, SUM(hours) AS hours, "
           f"array_join(array_agg(concat(CAST(slot AS VARCHAR), ':', CAST(n AS VARCHAR))), ',') AS week FROM w GROUP BY {keys}) "
           f"SELECT m.latest, m.seen, m.foreign_rows, m.running_items, m.ended_items, l.*, c.monthly FROM m LEFT JOIN l ON true "
           f"LEFT JOIN c ON l.resource = {_literal(REST)} AND l.account = c.account AND l.service = c.service AND l.covered = c.covered LIMIT {backend.scope.max_rows + 1}")
    rows, evidence = backend._execute("cur", sql, [*params, *whole_params])
    if rows and int(rows[0]["foreign_rows"] or 0):
        raise ValueError("What-if needs a bill in US dollars.")
    lines = [{**{k: r[k] or "" for k in ("resource", "service", "usage_type", "operation", "region", "account", "first", "last")}, "covered": r["covered"] == "true",
              "nanos": int(r["nanos"]), "hours": int(r["hours"]), **({"monthly": int(Decimal(r["monthly"]))} if r.get("monthly") else {}), "week": [[int(v) for v in part.split(":")] for part in r["week"].split(",")]}
             for r in rows if r.get("nanos")]
    count = lambda name: int(rows[0].get(name) or 0) if rows else 0
    return {"lines": lines, "latest": rows[0]["latest"] if rows else None, "seen": count("seen"), "running_items": count("running_items"), "ended_items": count("ended_items"), "evidence": [evidence]}


def local_facts(conn, filters: dict, words: list[str], topic: str, today: date, section: str = "", part: str = "", find: str = "", page: int | None = 1) -> dict:
    """The same from the local database, which holds days, not hours: each day is spread evenly over its 24 hours."""
    from . import engine
    q = _query(filters, today)
    where, params = engine._where(q, q.start, q.end)
    marks, found, seen = ",".join("?" * len(USED)), {}, 0
    for r in conn.execute("SELECT resource_id, service, usage_type, operation, region, account_id, line_item_type <> 'Usage' AS covered, usage_date, "
                          f"SUM(coalesce(amortized_nanos, unblended_nanos)) AS n FROM line_items WHERE {where} AND line_item_type IN ({marks}) GROUP BY 1,2,3,4,5,6,7,8 ORDER BY 8", [*params, *USED]):
        if topic and not re.search(topics()[topic][1], r[topics()[topic][0]], re.I):
            continue
        if section and (sections.place(r["service"], r["usage_type"], r["resource_id"] or "")[:2 if part else 1] != ((section, part) if part else (section,)) or find not in f"{r['resource_id']} {r['usage_type']}".lower()):
            continue
        seen += 1
        key = tuple(r)[:7]
        line = found.setdefault(key, {**dict(zip(("resource", "service", "usage_type", "operation", "region", "account"), (v or "" for v in key))), "covered": bool(r["covered"]),
                                      "nanos": 0, "first": r["usage_date"] + " 00", "last": "", "hours": 0, "week": {}})
        line.update(nanos=line["nanos"] + r["n"], last=r["usage_date"] + " 23", hours=line["hours"] + 24)
        slot = date.fromisoformat(r["usage_date"]).weekday() * 24
        for h in range(24):
            line["week"][slot + h] = line["week"].get(slot + h, 0) + r["n"] // 24 + (h < r["n"] % 24)
    lines = [{**x, "week": [list(p) for p in x["week"].items()]} for x in found.values() if x["nanos"] > 0]
    lines.sort(key=lambda x: (not any(w in x["resource"].lower() for w in words), -x["nanos"], x["resource"], x["usage_type"]))
    latest = conn.execute(f"SELECT max(usage_date) FROM line_items WHERE line_item_type IN ({marks})", USED).fetchone()[0]
    latest, live, gone = latest and latest + " 23", {}, {}
    for x in lines:
        (live if measure(x, latest)["running"] else gone).setdefault(item_id(x), 0)
        if item_id(x) in live:
            live[item_id(x)] += x["nanos"]
    order = sorted(live, key=lambda i: (not any(w in i.lower() for w in words), -live[i], i))
    gone = [i for i in gone if i not in live]
    keep = set(order[(page - 1) * PAGE:page * PAGE] + (gone[:ENDED] if page == 1 else [])) if page else None
    return {"lines": lines if keep is None else [x for x in lines if item_id(x) in keep], "latest": latest, "seen": seen, "running_items": len(order), "ended_items": len(gone), "evidence": []}


# ------------------------------------------------------------------ what each line is
def kind(line: dict) -> dict:
    from ..clouds import is_azure, is_gcp
    if is_gcp():
        text = f"{line['service']}|{line['usage_type']}|{line['resource']}"
        name, behaves, check = next((k[1:] for k in GCP_KINDS if re.search(k[0], text, re.I)), USE)
        return {"name": name, "behaves": behaves, "check": check}
    if is_azure():
        text = f"{line['service']}|{line['usage_type']}|{line['resource']}"
        name, behaves, check = next((k[1:] for k in AZURE_KINDS if re.search(k[0], text, re.I)), USE)
        if name == "Stored data":  # in a storage account only the stored data keeps costing; reads and writes cost only when used
            name, behaves = ("Stored data", "storage") if AZURE_STORED.search(text) else ("Storage use", "use")
        return {"name": name, "behaves": behaves, "check": check}
    name, behaves, check = next((k[2:] for k in KINDS if re.search(k[0], line["service"]) and re.search(k[1], line["usage_type"])), USE)
    special = next((s[1] for s in SERVICES if re.search(s[0], line["service"])), None)
    if special and behaves == "use":
        check = special
    return {"name": name, "behaves": behaves, "check": check}


_SHORT = {"AWSELB": "Load balancing", "awskms": "KMS", "awswaf": "WAF", "AWSDataTransfer": "Data transfer", "AmazonES": "OpenSearch", "AmazonBedrockAgentCore": "Bedrock AgentCore",
          "AWSCostExplorer": "Cost Explorer", "AmazonApiGateway": "API Gateway", "AWSSecretsManager": "Secrets Manager", "AWSConfig": "AWS Config"}


def service_name(code: str) -> str:
    return _SHORT.get(code) or re.sub(r"^(Amazon|AWS)(?=[A-Z])", "", code)


def item_name(line: dict) -> str:
    """A short name for people: its Name tag when known. The full ID stays in the item."""
    if line.get("title"):
        return line["title"]
    if not line["resource"] or line["resource"] == REST:
        return f"Smaller {service_name(line['service'])} items" if line["resource"] else _PREFIX.sub("", line["usage_type"])
    tail = line["resource"].split(":", 5)[-1] if line["resource"].startswith("arn:") else line["resource"]
    parts = tail.split("/")
    if parts[0] == "loadbalancer" and len(parts) > 2:
        return parts[2]
    if parts[0] == "runtime" and len(parts) > 1:
        return re.sub(r"-[A-Za-z0-9]{10}$", "", parts[1])
    return parts[-1].split(":")[-1] or tail


def item_id(line: dict) -> str:
    return "|".join((line["account"], line["service"], line["resource"] or "use:" + line["usage_type"]))


def _hour(text: str) -> datetime:
    return datetime.strptime(text[:13], "%Y-%m-%d %H")


def measure(line: dict, latest: str) -> dict:
    """Monthly cost if it goes on like this, and whether it is still running.

    Something charged in at least 80% of its hours runs all the time: 12 hours without a charge mean it has stopped. Anything else is
    charged now and then, or once a day, and gets 3 days. Both are measured from the latest hour in the bill, not from now."""
    first, last, end = _hour(line["first"]), _hour(line["last"]), _hour(latest)
    ran = int((last - first).total_seconds()) // 3600 + 1
    steady = line["hours"] * 10 >= ran * 8 and line["hours"] > 1
    if "monthly" in line:  # many small items added together: each was measured by itself
        return {"running": True, "steady": steady, "now": line["monthly"], "span": ran}
    quiet = int((end - last).total_seconds()) // 3600
    if quiet > (12 if steady else 72):
        return {"running": False, "steady": steady, "now": 0, "span": ran}
    span = ran if steady else max(int((end - first).total_seconds()) // 3600 + 1, 24)
    return {"running": True, "steady": steady, "now": div(line["nanos"] * HOURS_IN_MONTH, span), "span": span}


# ------------------------------------------------------------------ the change
def _off(minute: int, off: dict) -> bool:
    """Is it off in this minute of the local week? Monday 00:00 is 0."""
    day, hour = minute // 1440, minute % 1440 // 60
    if off["weekend"] and day >= 5:
        return True
    return off["night"] and (off["start"] <= hour < off["end"] if off["start"] < off["end"] else hour >= off["start"] or hour < off["end"])


def off_minutes(off: dict, zone: int) -> list[int]:
    """Minutes off in each UTC hour of the week. `zone` is the person's offset from UTC in minutes."""
    return [sum(_off((slot * 60 + m + zone) % 10080, off) for m in range(60)) for slot in range(168)]


# Azure: one size smaller or bigger, from the bill's meter. App Service plans move along their tier; machines halve or double their vCPUs.
_AZ_PLANS = [["P0v3", "P1v3", "P2v3", "P3v3"], ["P1mv3", "P2mv3", "P3mv3", "P4mv3", "P5mv3"], ["P1v2", "P2v2", "P3v2"], ["B1", "B2", "B3"], ["S1", "S2", "S3"],
             ["I1v2", "I2v2", "I3v2", "I4v2", "I5v2", "I6v2"]]
_AZ_VM = re.compile(r"(?P<family>[A-Z]+)(?P<n>\d+)(?P<suffix>[a-z]*)(?P<version> v\d+)?")


def _azure_size(line: dict, to: str) -> str | None:
    if to not in ("smaller", "bigger"):
        return None
    step = 1 if to == "bigger" else -1
    meter = line["usage_type"]
    if line["service"] == "Azure App Service":
        size, app = re.sub(r" App$", "", meter), meter.endswith(" App")
        ladder = next((l for l in _AZ_PLANS if size in l), None)
        if not ladder or not 0 <= ladder.index(size) + step < len(ladder):
            return None
        return ladder[ladder.index(size) + step] + (" App" if app else "")
    if line["service"] == "Virtual Machines":
        m = _AZ_VM.fullmatch(meter)
        if not m:
            return None
        n = int(m["n"])
        new = n * 2 if step > 0 else n // 2 if n % 2 == 0 else 0
        return f"{m['family']}{new}{m['suffix']}{m['version'] or ''}" if 1 <= new <= 96 else None
    return None


def _with_type(line: dict, to: str) -> str | None:
    """The usage type after the switch, or None when this line has no such switch."""
    if _daily():  # the Azure export: sizes from its meters; Google Cloud sizes are not priced yet
        from ..clouds import is_azure
        return _azure_size(line, to) if is_azure() else None
    usage = line["usage_type"]
    if to == "gp3":
        return usage[:-3] + "gp3" if usage.endswith("VolumeUsage.gp2") else None
    if to in ("s3-ia", "s3-instant"):
        return usage.replace("TimedStorage-ByteHrs", "TimedStorage-SIA-ByteHrs" if to == "s3-ia" else "TimedStorage-GIR-ByteHrs") if usage.endswith("TimedStorage-ByteHrs") and line["service"] == "AmazonS3" else None
    m = _INSTANCE.search(usage)
    if not m or kind(line)["behaves"] not in ("pause", "fixed"):
        return None
    pre, family, size = m["pre"] or "", m["family"], m["size"]
    if to in ("smaller", "bigger"):
        place = _SIZES.index(size) + (1 if to == "bigger" else -1) if size in _SIZES else -1
        new = f"{pre}{family}.{_SIZES[place]}" if 0 <= place < len(_SIZES) else None
    elif to == "graviton":
        g = re.fullmatch(r"([tmcr])(\d+)([a-z]*)", family)
        new = f"{pre}{'t4g' if g[1] == 't' else g[1] + '7g'}.{size}" if g and "g" not in g[3] else None
    else:
        bare = re.sub(r"^(?:db|cache)\.|\.search$", "", to)
        new = pre + bare
    return usage[:m.start()] + new + usage[m.end():] if new and new != m[0] else None


def _in_region(line: dict, to: str) -> list[str]:
    bare = _PREFIX.sub("", line["usage_type"])
    return [p + bare for p in REGIONS[to]]


def wanted_prices(lines: list[dict], scenario: dict) -> list[dict]:
    """The list prices a switch needs: now and after, for each usage type."""
    out = {}
    for line in lines:
        if scenario["action"] == "type":
            new = [u for u in [_with_type(line, scenario["to"])] if u]
            region = line["region"]
        elif scenario["action"] == "region" and line["region"] in REGIONS and line["region"] != scenario["to"]:
            new, region = _in_region(line, scenario["to"]), scenario["to"]
        else:
            continue
        for usage, where in [(line["usage_type"], line["region"]), *((u, region) for u in new)] if new else []:
            out[(line["service"], usage, line["operation"], where)] = None
    return [dict(zip(("service", "usage_type", "operation", "region"), key)) for key in out][:80]


def list_prices(prices, wanted: list) -> list[dict]:
    """AWS public on-demand prices for exact usage types. A price that is missing or not unique is None."""
    if not isinstance(wanted, list) or len(wanted) > 80:
        raise ValueError("invalid price request")
    out = []
    for item in wanted:
        if not isinstance(item, dict) or set(item) != {"service", "usage_type", "operation", "region"} or not all(isinstance(v, str) and len(v) <= 200 for v in item.values()):
            raise ValueError("invalid price request")
        filters = {"usagetype": item["usage_type"], **({"regionCode": item["region"]} if item["region"] else {})}
        price = prices.unit_price(item["service"], {**filters, "operation": item["operation"]}) if item["operation"] else None
        if price is None:
            price = prices.unit_price(item["service"], filters)
        out.append({**item, "price": None if price is None else str(Decimal(str(price)))})
    return out


def _after(line: dict, m: dict, scenario: dict, prices: dict) -> tuple[int, str]:
    """(monthly cost after the change, why, when it is not simply gone)."""
    now, action, behaves = m["now"], scenario["action"], kind(line)["behaves"]
    if line["covered"] and action not in ("none", "percent") :
        return now, "Covered by a Savings Plan or reservation that you keep paying for."
    if action == "delete":
        return 0, ""
    if line["resource"] == REST and action != "percent":
        return now, "Many small items, not checked one by one."
    if action == "stop":
        if behaves in ("pause", "use"):
            return 0, ""
        return now, "Keeps costing money until the data is deleted." if behaves == "storage" else "It cannot be paused, only deleted."
    if action == "hours":
        if behaves != "pause":
            return now, {"fixed": "Runs until it is deleted. It has no off switch.", "storage": "Stored data costs the same, day and night."}.get(behaves, "Already costs nothing while nobody uses it.")
        off = off_minutes(scenario["off"], scenario["zone"])
        if m["steady"] or m["span"] < 168:  # it runs all the time, or there is no full week to look at
            return div(now * (10080 - sum(off)), 10080), ""
        away = sum(n * off[slot] for slot, n in line["week"])
        after = now - div(now * away, line["nanos"] * 60)
        return after, "Already off for most of these hours." if after * 20 > now * 19 else ""
    if action == "percent":
        if behaves == "fixed":
            return now, "It costs the same however much it is used. Only deleting it saves money."
        return div(now * (100 + scenario["percent"]), 100), ""
    if action in ("type", "region"):
        if action == "type":
            new, region = [u for u in [_with_type(line, scenario["to"])] if u], line["region"]
            if not new:
                return now, "This switch does not apply to it."
        else:
            if line["region"] == scenario["to"]:
                return now, "Already in this Region."
            if line["region"] not in REGIONS:
                return now, "Not tied to a Region."
            new, region = _in_region(line, scenario["to"]), scenario["to"]
        before = prices.get((line["service"], line["usage_type"], line["operation"], line["region"]))
        target = next((p for p in (prices.get((line["service"], u, line["operation"], region)) for u in new) if p is not None), None)
        if not before or target is None:
            return now, ("Azure's retail price list has no single price for this size, so it is left as it is." if _daily()
                         else "AWS has no single list price for this switch, so it is left as it is.")
        top, bottom = (Decimal(target) / Decimal(before)).as_integer_ratio()
        if _daily():  # Azure retail prices are in US dollars; the ratio of the two is applied to the bill in its own currency
            return div(now * top, bottom), f"{new[0]}: ${Decimal(target).normalize():f} instead of ${Decimal(before).normalize():f} an hour at Azure's retail price."
        return div(now * top, bottom), f"{new[0] if action == 'type' else region}: ${Decimal(target).normalize():f} instead of ${Decimal(before).normalize():f} per unit at list price."
    return now, ""


TYPES = ("smaller", "bigger", "graviton", "gp3", "s3-ia", "s3-instant")
# Why a change does nothing for a kind of item, when it fits none of the chosen ones.
MISFIT = {("stop", "storage"): "Stored data cannot be stopped. It costs money until it is deleted.", ("stop", "fixed"): "It cannot be paused, only deleted.",
          ("hours", "storage"): "Stored data costs the same, day and night.", ("hours", "fixed"): "It has no off switch. It runs until it is deleted.",
          ("hours", "use"): "It already costs nothing while nobody uses it.", ("percent", "fixed"): "It costs the same however much it is used. Only deleting it saves money.",
          ("type", ""): "There is no other type, size or storage class to switch to.", ("region", ""): "It is not tied to a Region."}
DOING = {"stop": "Stopping", "hours": "Switching off for some hours", "percent": "Using less or more", "type": "Switching type or size", "region": "Moving to another Region"}


def fits(line: dict, action: str) -> bool:
    """Whether a change can do anything for this line. Deleting fits everything."""
    behaves, rest = kind(line)["behaves"], line["resource"] == REST
    if action in ("none", "delete"):
        return True
    if action == "percent":
        return behaves != "fixed"
    if rest:
        return False
    if action == "stop":
        return behaves in ("pause", "use")
    if action == "hours":
        return behaves == "pause"
    if action == "type":
        return any(_with_type(line, t) for t in TYPES) or bool(_INSTANCE.search(line["usage_type"])) and behaves in ("pause", "fixed")
    if action == "region":
        return line["region"] in REGIONS
    return False


def _fit(lines: list[dict]) -> dict:
    """For each change: how many of these items it can do something for."""
    ids = {item_id(x) for x in lines}
    return {a: len({item_id(x) for x in lines if fits(x, a)}) for a in ACTIONS if a != "none"} | {"of": len(ids)}


def _clock(hour: int) -> str:
    return f"{hour:02d}:00"


def _zone(minutes: int) -> str:
    return "UTC" if not minutes else f"UTC{'+' if minutes > 0 else '-'}{abs(minutes) // 60}" + (f":{abs(minutes) % 60:02d}" if minutes % 60 else "")


TO_NAMES = {"smaller": "one size smaller", "bigger": "one size bigger", "graviton": "Graviton", "gp3": "gp3", "s3-ia": "S3 Infrequent Access", "s3-instant": "S3 Glacier Instant Retrieval"}


def describe(s: dict) -> str:
    """The change in words, to follow 'if you'."""
    what = {"Disks": "the disks", "Public IPv4": "the public IP addresses", "Load balancers": "the load balancers", "Databases": "the databases", "EBS snapshots": "the disk snapshots", "NAT gateway": "the NAT gateways"}.get(s["label"], s["label"]) or "the chosen items"
    if s["action"] == "hours":
        off = s["off"]
        when = " and ".join([f"from {_clock(off['start'])} to {_clock(off['end'])}"] * off["night"] + ["at weekends"] * off["weekend"])
        return f"switch off {what} {when}"
    if s["action"] == "percent":
        p = s["percent"]
        return f"use {abs(p)}% {'less' if p < 0 else 'more'} {what}"
    if s["action"] in ("type", "region"):
        return f"move {what} to {TO_NAMES.get(s['to'], s['to'])}"
    return {"stop": "stop ", "delete": "delete ", "none": "keep "}[s["action"]] + what


def _money(nanos: int) -> str:
    from ..clouds import CURRENCY, symbol
    currency = CURRENCY.get()
    if currency != "USD":  # the Azure bill's currency, set for the request (see Orchestrator.what_if)
        from .azure_costs import money
        return f"less than {symbol(currency)}0.01" if 0 < abs(nanos) < 5_000_000 else money(nanos, currency)
    return "less than $0.01" if 0 < abs(nanos) < 5_000_000 else display(nanos)


def _daily() -> bool:
    from ..clouds import is_azure, is_gcp
    return is_azure() or is_gcp()


def _day(text: str) -> str:
    d = _hour(text)
    return f"{d.day} {d.strftime('%B')}"


def choose(facts: dict, scenario: dict) -> tuple[list[str] | None, list[str]]:
    """(item IDs whose name was in the question, the words that matched). None when no name matched."""
    hits = {w: [i for i in dict.fromkeys(item_id(x) for x in facts["lines"] if w in x["resource"].lower() or w in x.get("title", "").lower())] for w in scenario["words"]}
    hits = {w: ids for w, ids in hits.items() if ids}
    if not hits:
        return None, []
    both = set.intersection(*(set(v) for v in hits.values()))  # two words for one thing narrow it down
    ids = both or {i for v in hits.values() for i in v}
    return [i for i in dict.fromkeys(item_id(x) for x in facts["lines"]) if i in ids][:MAX_ITEMS], list(hits)


def assess(facts: dict, scenario: dict, now: datetime, prices: dict | None = None, names: dict | None = None) -> dict:
    """The answer: every item with its cost now and after, the totals, and what to check first."""
    s, prices, names, latest = scenario, prices or {}, names or {}, facts["latest"]
    title = "What if you " + describe(s) + "?" if s["action"] != "none" else "What if…"
    base = {"status": "ok", "scenario": s, "title": title, "items": [], "ended": [], "checks": [], "notes": [], "zone": _zone(s["zone"]), "data_through": latest,
            "choices": [], "regions": [] if _daily() else list(REGIONS), "regions_now": []}
    subject = s["label"] or "This"
    if s["section"]:
        base["section"] = {"id": s["section"], "name": sections.SECTIONS[s["section"]], "kind": s["kind"], "find": s["find"]}
    if not latest:
        return {**base, "state": "no_data", "lead": "There is no bill for the last 30 days yet."}
    if not facts["lines"] and s["section"]:
        where = sections.label(s["kind"]) if s["kind"] else sections.SECTIONS[s["section"]]
        return {**base, "state": "free", "title": where, "lead": f'Nothing named "{s["find"]}" in {where} in the last {DAYS} days.' if s["find"] else f"{where} has not cost you anything in the last {DAYS} days."}
    if not facts["lines"]:
        free = next((x[2] for x in SERVICES if x[2] and any(re.search(x[0], v) for v in [s["topic"].replace(" ", ""), *s["filters"].get("service", [])])), "")
        lead = (f"{subject} is in your bill, but it costs nothing. Changing it would save $0.00." if facts["seen"] else
                f"{subject} has not cost you anything in the last {DAYS} days. Stopping it would save $0.00.")
        return {**base, "state": "free", "lead": lead, "notes": [free] if free else []}
    chosen = None if s["items"] is None else set(s["items"])
    measured = [(x, measure(x, latest)) for x in facts["lines"]]
    picked = lambda x: chosen is None or item_id(x) in chosen
    live = [(x, m) for x, m in measured if m["running"] and picked(x)]
    usable = [x for x, _ in live] or [x for x, m in measured if m["running"]]
    fit = _fit(usable)
    items, ended = {}, {}
    for x, m in measured:
        key = item_id(x)
        if not m["running"]:
            gone = ended.setdefault(key, {"id": key, "name": item_name(x), "service": service_name(x["service"]), "last": x["last"], "nanos": 0, "picked": picked(x)})
            gone["nanos"] += x["nanos"]
            gone["last"] = max(gone["last"], x["last"])
            continue
        k = kind(x)
        item = items.setdefault(key, {"id": key, "name": item_name(x), "resource": x["resource"], "service": service_name(x["service"]), "code": x["service"], "region": x["region"], "account": names.get(x["account"], x["account"]), "account_id": x["account"],
                                      "kinds": {}, "now": 0, "after": 0, "why": {}, "picked": picked(x), "span": 0})
        after, why = _after(x, m, s, prices) if item["picked"] else (m["now"], "")
        item["now"] += m["now"]
        item["after"] += after
        item["kinds"][k["name"]] = item["kinds"].get(k["name"], 0) + m["now"]
        item["span"] = max(item["span"], m["span"])
        if why:
            item["why"][why] = item["why"].get(why, 0) + m["now"]
    ended = {k: v for k, v in ended.items() if k not in items}
    order = sorted(items.values(), key=lambda i: (not i["picked"], -abs(i["now"] - i["after"]), -i["now"], i["name"]))
    total, after = (sum(i[f] for i in order if i["picked"]) for f in ("now", "after"))
    saving = total - after
    month_end = datetime(now.year + now.month // 12, now.month % 12 + 1, 1)
    left = max(int((month_end - now).total_seconds()) // 60, 0)
    count = sum(i["picked"] for i in order)
    gone = [e for e in ended.values() if e["picked"]]
    checks = {}
    if s["action"] in ("stop", "delete", "hours"):
        for x, m in live:
            if _after(x, m, s, prices)[0] < m["now"]:
                k = kind(x)
                name = k["name"] if k["name"] != "Use" else service_name(x["service"])
                checks[name] = [k["check"], checks.get(name, [0, 0])[1] + m["now"]]
    elif s["action"] == "type" and saving:
        checks["Before you switch"] = [{"gp3": "The change runs while the disk is in use. Check disks that need more than 3,000 operations a second.", "graviton": "Graviton is an Arm processor. A server needs a new Arm image, because its current image will not start, and your software has to run on Arm. A managed database or cache only restarts.",
                                        "s3-ia": "Reading these files costs extra, and each file is billed for at least 30 days.", "s3-instant": "Reading these files costs extra, and each file is billed for at least 90 days."}.get(
                                            "graviton" if re.match(r"(?:db\.|cache\.)?[a-z]+\d+[a-z]*g[a-z]*\.", s["to"]) else s["to"], "Check processor and memory use first. The server or database restarts when its size changes."), 0]
    elif s["action"] == "region" and saving:
        checks["Before you move"] = ["You pay for data transfer during the move, and for both Regions until it is finished. Those costs are not in this estimate.", 0]
    if not count:
        if gone and chosen is not None or gone and not items:
            last = max(e["last"] for e in gone)
            at = "" if _daily() else f", {last[11:13]}:00 UTC"  # the Azure export is daily
            lead, state = f"Nothing left to save: {s['label'] or 'this'} looks stopped already. The last charge was on {_day(last)}{at}.", "ended"
        else:
            lead, state = "Choose one or more items below to see what a change would do.", "choose"
    elif s["action"] != "none" and not fit[s["action"]]:
        most = max(((kind(x)["behaves"], m["now"]) for x, m in live), key=lambda p: p[1], default=("", 0))[0]
        why = MISFIT.get((s["action"], most)) or MISFIT.get((s["action"], ""), "")
        lead, state = f"{DOING[s['action']]} does not apply to {s['label'] or 'the chosen items'}. {why}".strip(), "misfit"
        after, saving = total, 0
        for i in order:
            i["after"] = i["now"]
    elif s["action"] == "none":
        lead, state = f"{s['label'] or 'The chosen items'} cost{'s' if s['label'] else ''} about {_money(total)} a month. Ask below whether a change is safe.", "ok"
    elif saving == 0:
        why = max(((w, n) for i in order if i["picked"] for w, n in i["why"].items()), key=lambda p: p[1], default=("", 0))[0]
        lead, state = f"This would not change your bill of about {_money(total)} a month." + (f" {why}" if why else ""), "ok"
    else:
        share = div(abs(saving) * 100, total) if total else 0
        lead = f"You would {'save' if saving > 0 else 'pay'} about {_money(abs(saving))} {'' if saving > 0 else 'more '}a month if you {describe(s)}. The cost goes from {_money(total)} to {_money(after)} a month" + (f", {share}% {'less' if saving > 0 else 'more'}." if share else ".")
        state = "ok"
    notes = []
    stays = sum(n for i in order if i["picked"] for w, n in i["why"].items() if s["action"] == "stop" and w.startswith("Keeps costing"))
    if stays:
        notes.append(f"About {_money(stays)} a month stays, because stored data costs money until you delete it.")
    elif state == "ok" and s["action"] not in ("none", "delete") and 0 < fit[s["action"]] < fit["of"]:
        notes.append(f"This applies to {fit[s['action']]} of {fit['of']} items. The others stay as they are.")
    young = [i for i in order if i["picked"] and i["span"] < 72]
    if young and state == "ok":
        notes.append(f"{'This is' if count == 1 else f'{len(young)} of these are' if len(young) > 1 else 'One of these is'} new: the bill has less than 3 days of it, so the monthly figure can still move.")
    if state == "ok" and gone:
        notes.append(f"{len(gone)} item{'s have' if len(gone) > 1 else ' has'} already stopped and {'are' if len(gone) > 1 else 'is'} not counted.")
    listed, running_items = [i for i in order if i["resource"] != REST or state != "choose"], facts.get("running_items", len(items))
    if running_items > PAGE and state != "choose":
        notes.append(f"The {PAGE} most expensive items are listed one by one. The rest are added together." if s["items"] is None else f"These come from page {s['page']} of the list.")
    shown = listed[:MAX_ITEMS]
    show = lambda i: {**{k: i[k] for k in ("id", "name", "resource", "service", "region", "account", "account_id", "picked")}, "kind": max(i["kinds"], key=i["kinds"].get), "now": _money(i["now"]), "after": _money(i["after"]),
                      "saving": _money(i["now"] - i["after"]), "better": (i["now"] > i["after"]) - (i["now"] < i["after"]), "why": max(i["why"], key=i["why"].get) if i["why"] else "", "short": i["resource"].split(":")[-1].split("/")[-1], "code": i["code"], "saving_nanos": str(i["now"] - i["after"])}
    parts = {kind(x)["behaves"] for x in usable}
    switch = [t for t in TYPES if any(_with_type(x, t) for x in usable)]
    return {**base, **({"title": f"{sections.label(s['kind']) if s['kind'] else sections.SECTIONS[s['section']]}: running now" if s["section"] else "What is running now"} if state == "choose" else {}), "state": state, "lead": lead, "items": [show(i) for i in shown], "more_items": max(running_items - PAGE * s["page"], 0), "running_items": running_items, "page": s["page"], "pages": max(1, -(-running_items // PAGE)), "from": PAGE * (s["page"] - 1) + 1, "count": count,
            "ended": [{"name": e["name"], "service": e["service"], "last": _day(e["last"]), "cost": _money(e["nanos"]), "picked": e["picked"]} for e in sorted(ended.values(), key=lambda e: -e["nanos"])[:20]], "ended_count": max(facts.get("ended_items", 0), len(ended)),
            "totals": {"now": _money(total), "after": _money(after), "saving": _money(abs(saving)), "more": saving < 0, "year": _money(abs(saving) * 12), "rest_of_month": _money(div(abs(saving) * left, HOURS_IN_MONTH * 60)),
                       "after_share": min(100, div(after * 100, max(total, after))) if max(total, after) > 0 else 0, "now_share": div(total * 100, max(total, after)) if max(total, after) > 0 else 0},
            "checks": [{"name": n, "text": v[0]} for n, v in sorted(checks.items(), key=lambda c: -c[1][1])[:5]], "notes": notes, "can_pause": "pause" in parts, "fit": fit, "parts": sorted(parts),
            "choices": [{"to": t, "name": TO_NAMES[t]} for t in switch], "has_type": any(_INSTANCE.search(x["usage_type"]) for x in usable),
            "regions_now": sorted({x["region"] for x in usable if x["region"] in REGIONS})}
