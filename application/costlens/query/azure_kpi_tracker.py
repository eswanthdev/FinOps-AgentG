"""KPI tracker for Azure: the same kind of list as the AWS KPI Dashboard's (kpi_tracker.py), measured on the Azure cost export.

Each AWS KPI has an Azure counterpart where Azure has one: older virtual machine series for EC2 previous generation, Spot VMs, AMD
series, Premium SSD v2 for gp3, disk snapshots, the Hot blob tier for S3 Standard, open-source database engines, and the share still
at pay-as-you-go prices for each service that Azure reservations or savings plans cover. Two are Azure's own: Windows licences paid
with the VM (Azure Hybrid Benefit) and geo-redundant storage. App Service plans on older tiers stand where AWS has none.

The tests read Azure's own names (meter category, meter subcategory, meter, resource ID), so they hold for any Azure customer. The
commitment KPIs need the export's pricing model; an export without it (pay-as-you-go and sponsorship subscriptions) gives no value,
never 0%. Amounts are in the bill's currency, as integer nano-units. kpi_tracker.report turns the sums into the table.
"""
from __future__ import annotations

from datetime import date
from decimal import Decimal

from . import custom_goals
from .athena import _literal
from .kpi_tracker import MAX_GROUPS, _months
from .model import CostQuery

CLOUD = "azure"
# Patterns on lower-case text, the same in Athena (Java) and Python. Kept here so the tests can check them against real names.
VM_TEXT = "concat(det, ' ', mtr)"
OLD_VM = r"(^|[^a-z])(a|d|ds|f|fs|g|gs|h|l|ls) series|(^|[^a-z0-9])basic\.?a|v[1-3]([^0-9]|$)"
NEW_LINE = r"(^|[^a-z])(b|m)[a-z]*v2"  # Bsv2 and Msv2 are the newest B and M series, not old ones
AMD = r"(^|[^a-z])(d|e|f|l|nc|nv)[a-z]*a[a-z]*v[0-9]"
ARM = r"(^|[^a-z])(d|e)[a-z]*p[a-z]*v[0-9]"
AMD_BASE = r"(^|[^a-z])(d|e|f)[a-z]*v[4-9]"
SPOT = r"(^|[^a-z])(spot|low priority)([^a-z]|$)"
GEO = r"(^|[^a-z])(ra-)?(gzrs|grs)([^a-z]|$)"
COOL = r"cool|cold|archive|premium"
OPEN_DB = r"azure database for (postgresql|mysql|mariadb)"
COMPUTE = r"^(virtual machines|azure dedicated host|container apps|functions)$"

_VM = {"service": ["Virtual Machines"]}
_STORAGE = {"service": ["Storage"]}
# id, name, page group, better, default goal, (part, whole), [(sum, saving rate in percent)], spending it shares with other KPIs, formula, saving rule, what is behind it
SPECS = [
    ("vm_old", "VMs on an older series", "Optimization", "max", 10, ("vm_old", "vm"), [("vm_old", 10)], "compute",
     "Virtual machines of a series at v3 or before (Dv3, Ev3, Fsv2, Av2, D, DS) ÷ all virtual machine cost. Bsv2 and Msv2 are new, so they are left out.",
     "10% of the cost that moves to a v5 or v6 series.", ("usage_type", _VM)),
    ("vm_spot", "Spot VMs", "Optimization", "min", 10, ("vm_spot", "vm_ad"), [("vm_spot_open", 55)], "compute",
     "Spot virtual machines ÷ all virtual machine cost, both at pay-as-you-go prices where the export gives them.",
     "55% of cost not on Spot or a commitment.", ("usage_type", _VM)),
    ("vm_amd", "VMs on AMD", "Optimization", "min", 20, ("vm_amd", "vm_amd_base"), [("vm_amd_open", 10)], "compute",
     "AMD series (Dasv5, Easv5, Fasv6 and others with an a) ÷ D, E and F series at v4 or later that are or could be AMD. Arm series (p) are left out.",
     "10% against the Intel series.", ("usage_type", _VM)),
    ("vm_windows", "VMs paying for Windows", "Optimization", "max", 10, ("vm_windows", "vm"), [("vm_windows", 40)], "compute",
     "Virtual machines billed with the Windows licence ÷ all virtual machine cost. With Azure Hybrid Benefit they are billed as Linux.",
     "40% of the cost, if you hold Windows Server licences with Software Assurance.", ("usage_type", _VM)),
    ("app_old", "App Service on older plans", "Optimization", "max", 10, ("app_old", "app"), [("app_old", 20)], "compute",
     "App Service plans on Standard, Premium or Premium v2 ÷ all App Service plan cost. Premium v3 and later give more for the price.",
     "20% of the cost that moves to Premium v3.", ("usage_type", {"service": ["Azure App Service"]})),
    ("disk_v2", "Premium SSD v2 of Premium SSD", "Optimization", "min", 50, ("disk_v2", "disk_premium"), [("disk_v1", 30)], "disks",
     "Premium SSD v2 disk cost ÷ all Premium SSD disk cost. Premium SSD v2 cannot be an operating system disk.",
     "30% of the cost that moves: size, speed and throughput are paid separately.", ("usage_type", _STORAGE)),
    ("snapshots", "Disk snapshots over 1 year", "Optimization", "max", 25, ("snap_old", "snap"), [("snap_old", 100)], "snapshots",
     "Snapshots first billed 12 months ago or earlier ÷ all snapshot cost.", "All of the cost that goes.", ("resource", _STORAGE)),
    ("blob_hot", "Blob storage on the Hot tier", "Optimization", "max", 65, ("blob_hot", "blob"), [("blob_hot", 30)], "storage",
     "Block blob data stored on the Hot tier ÷ all block blob data stored. Operations and transfer are left out.",
     "30% of the storage that moves to Cool or Cold.", ("usage_type", _STORAGE)),
    ("storage_geo", "Geo-redundant storage", "Optimization", "max", 30, ("stored_geo", "stored"), [("stored_geo", 40)], "storage",
     "Data stored with GRS, RA-GRS, GZRS or RA-GZRS ÷ all data stored in storage accounts.",
     "40% of the storage that moves to LRS or ZRS, where a second region is not needed.", ("usage_type", _STORAGE)),
    ("db_open", "Databases on open-source engines", "Optimization", "min", 75, ("db_free", "db_count"), [("db_sql", 25)], "sql",
     "Azure Database for PostgreSQL, MySQL and MariaDB ÷ those and Azure SQL Database and Managed Instance, by number of databases.",
     "25% of the SQL cost.", ("service", {})),
    ("compute_od", "Compute on pay-as-you-go", "Commitments", "max", 30, ("compute_od", "compute"), [("compute_od_cost", 20)], "compute",
     "Virtual machines, dedicated hosts, Container Apps, Functions and App Service Premium v3 and Isolated v2 at pay-as-you-go prices ÷ all of that cost. Spot is left out.",
     "20% of the cost that gets a reservation or savings plan.", ("service", {})),
    ("sql_od", "SQL Database on pay-as-you-go", "Commitments", "max", 50, ("sql_od", "sql"), [("sql_od_cost", 20)], "sql",
     "vCore compute of Azure SQL Database and Managed Instance at pay-as-you-go prices ÷ all of that compute.",
     "20% of the cost that gets a reservation.", ("usage_type", {"service": ["SQL Database"]})),
    ("opendb_od", "PostgreSQL and MySQL on pay-as-you-go", "Commitments", "max", 50, ("opendb_od", "opendb"), [("opendb_od_cost", 20)], "opendb",
     "vCore compute of Azure Database for PostgreSQL and MySQL at pay-as-you-go prices ÷ all of that compute.",
     "20% of the cost that gets a reservation.", ("service", {})),
    ("cosmos_od", "Cosmos DB on pay-as-you-go", "Commitments", "max", 50, ("cosmos_od", "cosmos"), [("cosmos_od_cost", 20)], "cosmos",
     "Provisioned throughput (RU/s) at pay-as-you-go prices ÷ all provisioned throughput cost. Serverless is left out.",
     "20% of the cost that gets a reservation.", ("usage_type", {"service": ["Azure Cosmos DB"]})),
    ("redis_od", "Azure Cache for Redis on pay-as-you-go", "Commitments", "max", 50, ("redis_od", "redis"), [("redis_od_cost", 20)], "redis",
     "Cache instances at pay-as-you-go prices ÷ all cache instance cost.", "20% of the cost that gets a reservation.", ("usage_type", {"service": ["Redis Cache"]})),
]
IDS = {s[0]: s for s in SPECS}
GOALS = {s[0]: str(s[4]) for s in SPECS}
COMMITMENTS = {s[0] for s in SPECS if s[2] == "Commitments"}
UNPRICED = ("Your Azure cost export has no pricing model, so it cannot tell pay-as-you-go from reservations and savings plans. "
            "Exports of a Microsoft Customer Agreement or an Enterprise Agreement have it.")
DEFAULTS = "Default"  # who set the default goals, as the page names it
SOURCE = ("The KPIs are the Azure counterparts of the AWS Cloud Intelligence KPI Dashboard's, with two of Azure's own: Windows licences and "
          "geo-redundant storage. Goals and saving rates are careful estimates: only the gap to the goal counts.")


def _sums() -> dict[str, tuple[str, str]]:
    """name: (test on one line of the CTE b, amount). am = billed cost, ad = the same use at pay-as-you-go prices where the export gives them."""
    vm = "used AND svc = 'virtual machines'"
    spot = f"(pm = 'spot' OR regexp_like({VM_TEXT}, {_literal(SPOT)}))"
    free = f"pm NOT IN ('commitment') AND NOT {spot}"
    base = f"{vm} AND regexp_like({VM_TEXT}, {_literal(AMD_BASE)}) AND NOT regexp_like({VM_TEXT}, {_literal(ARM)})"
    amd = f"regexp_like({VM_TEXT}, {_literal(AMD)})"
    app = "used AND svc LIKE '%app service%' AND det LIKE '%plan%'"
    disk = "used AND svc = 'storage' AND mtr NOT LIKE '%snapshot%'"
    stored = "used AND svc = 'storage' AND mtr LIKE '%data stored%'"
    blob = f"{stored} AND regexp_like(det, 'block blob|blob storage')"
    priced = "used AND pm IN ('ondemand', 'reservation', 'savingsplan', 'commitment')"
    sets = {
        "compute": f"(regexp_like(svc, {_literal(COMPUTE)}) OR (svc LIKE '%app service%' AND regexp_like(mtr, 'v[3-9]|^i[0-9]'))) AND NOT {spot}",
        "sql": "svc IN ('sql database', 'sql managed instance') AND mtr LIKE '%vcore%'",
        "opendb": "regexp_like(svc, 'azure database for (postgresql|mysql)') AND mtr LIKE '%vcore%'",
        "cosmos": "svc LIKE '%cosmos db%' AND regexp_like(mtr, 'ru/s|100 ru')",
        "redis": "svc LIKE '%redis%' AND (mtr LIKE '%cache%' OR mtr LIKE '%instance%')",
    }
    out = {
        "spend": ("true", "am"),
        "vm": (vm, "am"), "vm_ad": (vm, "ad"),
        "vm_old": (f"{vm} AND regexp_like({VM_TEXT}, {_literal(OLD_VM)}) AND NOT regexp_like({VM_TEXT}, {_literal(NEW_LINE)}) AND {free}", "am"),
        "vm_spot": (f"{vm} AND {spot}", "ad"), "vm_spot_open": (f"{vm} AND {free}", "ad"),
        "vm_amd": (f"{base} AND {amd}", "am"), "vm_amd_base": (base, "am"), "vm_amd_open": (f"{base} AND NOT {amd} AND {free}", "am"),
        "vm_windows": (f"{vm} AND {VM_TEXT} LIKE '%windows%'", "am"),
        "app": (app, "am"), "app_old": (f"{app} AND regexp_like({VM_TEXT}, 'standard|premium') AND NOT regexp_like(mtr, 'v[3-9]')", "am"),
        "disk_premium": (f"{disk} AND regexp_like(det, '^premium ssd (v2|managed disks)')", "am"),
        "disk_v2": (f"{disk} AND det LIKE 'premium ssd v2%'", "am"), "disk_v1": (f"{disk} AND det LIKE 'premium ssd managed disks%'", "am"),
        "snap": ("snapshot", "am"),
        "blob": (blob, "am"), "blob_hot": (f"{blob} AND NOT regexp_like(mtr, {_literal(COOL)})", "am"),
        "stored": (stored, "am"), "stored_geo": (f"{stored} AND regexp_like(mtr, {_literal(GEO)})", "am"),
        "db_sql": ("used AND svc IN ('sql database', 'sql managed instance')", "am"),
    }
    for name, test in sets.items():
        out[name] = (f"{priced} AND {test}", "ad")
        out[name + "_od"] = (f"{priced} AND pm = 'ondemand' AND {test}", "ad")
        out[name + "_od_cost"] = (out[name + "_od"][0], "am")
    return out


SUMS = _sums()
COUNTS = {"db_free": f"regexp_like(svc, {_literal(OPEN_DB)})", "db_count": f"(regexp_like(svc, {_literal(OPEN_DB)}) OR svc IN ('sql database', 'sql managed instance'))"}
NAMES = (*SUMS, *COUNTS, "snap_old")


def athena_facts(backend, group: str, today: date, goals: list[dict] = ()) -> dict:
    """One row for each group and month, in the bill's currency. Group is empty for the whole bill, or a dimension of the bill.
    Goals are the ones people wrote, already checked: each adds its own sums to the same scan."""
    own = custom_goals.sums(list(goals), CLOUD)
    months = _months(today)
    start, end = date.fromisoformat(months[0] + "-01"), date.fromordinal(today.toordinal() + 1)
    where, params = backend._where(CostQuery.from_dict({"start": start.isoformat(), "end": end.isoformat(), "group_by": group or None}))
    columns = backend._describe("azure")[0]
    text = lambda name: f"lower(coalesce({name}, ''))" if name in columns else "''"  # an older table may not have the newer columns
    grp = f"coalesce(nullif({backend._dimension(group)}, ''), '(untagged)')" if group else "'All'"
    payg = f"coalesce(nullif(payg_cost, ''), cost)" if "payg_cost" in columns else "cost"
    currency = f"currency = {_literal(backend.currency)}"
    snapshot = "lower(coalesce(resource_id, '')) LIKE '%/microsoft.compute/snapshots/%'"
    b = (f"b AS (SELECT {grp} AS grp, substr(day, 1, 7) AS month, {text('service')} AS svc, {text('service_detail')} AS det, {text('meter')} AS mtr, "
         f"{text('resource_id')} AS res, {text('charge_type')} IN ('', 'usage') AS used, {text('pricing_model')} AS pm, {snapshot} AS snapshot, "
         f"{text('location')} AS loc, {text('subscription_id')} AS sub, {text('resource_group')} AS rg, {text('resource_name')} AS rname, {text('charge_type')} AS chg, "
         f"{backend._nanos('cost')} AS am, {backend._nanos(payg)} AS ad FROM {backend._table('azure')} WHERE {where} AND {currency})")
    old_where, old_params = backend._where(CostQuery(start=date(start.year - 1, start.month, 1), end=end, group_by=None))  # a year before, for the age of snapshots
    first = f"h AS (SELECT lower(resource_id) AS res, min(substr(day, 1, 10)) AS first FROM {backend._table('azure')} WHERE {old_where} AND {currency} AND {snapshot} GROUP BY 1)"
    total = lambda test, amount: f"coalesce(SUM(CASE WHEN {test} THEN {amount} ELSE 0 END), 0)"
    sums = ", ".join([*(f"CAST({total(t, a)} AS VARCHAR) AS {n}" for n, (t, a) in SUMS.items()), *(f"CAST({total(t, 'am')} AS VARCHAR) AS {n}" for n, t in own.items()),
                      *(f"CAST(count(DISTINCT CASE WHEN used AND {t} THEN res END) AS VARCHAR) AS {n}" for n, t in COUNTS.items())])
    sql = (f"WITH {b}, {first}, "
           f"g AS (SELECT grp FROM b GROUP BY 1 ORDER BY SUM(am) DESC, grp LIMIT {MAX_GROUPS}), "
           f"s AS (SELECT b.grp, b.month, SUM(b.am) AS cost FROM b JOIN h ON b.res = h.res WHERE b.snapshot AND "
           f"date_diff('month', date(concat(substr(h.first, 1, 7), '-01')), date(concat(b.month, '-01'))) >= 12 GROUP BY 1, 2), "
           f"t AS (SELECT grp, month, count_if(pm <> '') AS priced_rows, {sums} FROM b GROUP BY 1, 2) "
           f"SELECT t.*, CAST(coalesce(s.cost, 0) AS VARCHAR) AS snap_old, (SELECT min(day) FROM {backend._table('azure')} WHERE {old_where} AND {currency}) AS billed "
           f"FROM t JOIN g ON t.grp = g.grp LEFT JOIN s ON t.grp = s.grp AND t.month = s.month ORDER BY t.grp, t.month LIMIT {MAX_GROUPS * len(months)}")
    rows, evidence = backend._execute("azure", sql, [*params, *old_params, *old_params])
    whole = lambda text: int(Decimal(text or "0"))
    return {"rows": [{"group": r["grp"], "month": r["month"], **{n: whole(r[n]) for n in (*NAMES, *own)}} for r in rows],
            "oldest": (rows[0]["billed"] or "")[:10] if rows else None, "priced": any(int(r["priced_rows"] or 0) for r in rows),
            "evidence": [evidence], "cloud": CLOUD, "currency": backend.currency}


def missing(spec, facts: dict) -> str | None:
    """Why a KPI has no value whatever the month, if the export says so."""
    return UNPRICED if spec[0] in COMMITMENTS and not facts.get("priced") else None
