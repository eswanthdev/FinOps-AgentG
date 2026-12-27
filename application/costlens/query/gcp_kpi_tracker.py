"""KPI tracker for Google Cloud: the same kind of list as the AWS KPI Dashboard's (kpi_tracker.py), measured on the GCP billing export.

Each AWS KPI has a Google counterpart where Google has one: N1 and M1 machine families for EC2 previous generation, Spot VMs, AMD
families (N2D, C2D, T2D, C3D, N4D), Arm families (T2A, C4A) for Graviton, balanced persistent disks for gp3, disk snapshots over a
year, Cloud Storage Standard for S3 Standard, multi- and dual-region storage, and SQL Server licences on Cloud SQL. The commitment
KPIs read the committed use credits on each line: VM and Cloud SQL usage that no commitment covered.

The tests read Google's own names (service description, SKU description, resource name), so they hold for any customer. Amounts are
the cost before credits (Google's price for the use), in the bill's currency, as integer nano-units. kpi_tracker.report turns the
sums into the table.
"""
from __future__ import annotations

from datetime import date
from decimal import Decimal

from . import custom_goals
from .athena import _literal
from .kpi_tracker import MAX_GROUPS, _months
from .model import CostQuery

CLOUD = "gcp"
# Patterns on lower-case SKU descriptions, the same in Athena (Java) and Python. Kept here so the tests check them against real names.
VM = r"(instance|vcpu|core|ram|memory)"
NOT_VM = r"commitment|licen[cs]e|gpu|tpu|disk|snapshot|image|network|egress|ip charge|sole tenancy premium"
OLD = r"(^|[^a-z0-9])(n1|m1)[ -]|^custom instance|^custom extended|^memory-optimized instance|^predefined instance"
SPOT = r"spot|preemptible"
AMD = r"(^|[^a-z0-9])(n2d|c2d|t2d|c3d|n4d)[ -]"
AMD_BASE = r"(^|[^a-z0-9])(n2|n2d|c2|c2d|c3|c3d|n4|n4d|t2d)[ -]"
ARM = r"(^|[^a-z0-9])(t2a|c4a)[ -]"
ARM_BASE = r"(^|[^a-z0-9])(e2|n2|n2d|t2d|c3|c3d|n4|n4d|c4|t2a|c4a)[ -]"
PD = r"pd capacity|hyperdisk"
SSD = r"ssd backed pd capacity|^ssd pd"
STORED = r"storage$|storage [a-z]|^(standard|nearline|coldline|archive) storage"
NOT_STORED = r"operations|retrieval|egress|early delete|class [ab]|replication|transfer|data access"
MULTI = r"multi-region|dual-region|multi region|dual region"
SQL_COMPUTE = r"vcpu|cpu|ram|memory"

_VM = {"service": ["Compute Engine"]}
_STORAGE = {"service": ["Cloud Storage"]}
_SQL = {"service": ["Cloud SQL"]}
# id, name, page group, better, default goal, (part, whole), [(sum, saving rate in percent)], spending it shares with other KPIs, formula, saving rule, what is behind it
SPECS = [
    ("vm_old", "VMs on an older family", "Optimization", "max", 10, ("vm_old", "vm"), [("vm_old", 15)], "compute",
     "VM vCPU and memory on N1, M1 or the first custom machine types ÷ all VM vCPU and memory cost.",
     "15% of the cost that moves to N2, N4, C3 or E2.", ("usage_type", _VM)),
    ("vm_spot", "Spot VMs", "Optimization", "min", 10, ("vm_spot", "vm"), [("vm_spot_open", 60)], "compute",
     "Spot (and preemptible) VM vCPU and memory ÷ all VM vCPU and memory cost.",
     "60% of cost not on Spot or a commitment.", ("usage_type", _VM)),
    ("vm_amd", "VMs on AMD", "Optimization", "min", 20, ("vm_amd", "vm_amd_base"), [("vm_amd_open", 10)], "compute",
     "AMD families (N2D, C2D, T2D, C3D, N4D) ÷ the families that are or have an AMD twin (N2, C2, C3, N4 and the AMD ones).",
     "10% against the Intel families.", ("usage_type", _VM)),
    ("vm_arm", "VMs on Arm", "Optimization", "min", 10, ("vm_arm", "vm_arm_base"), [("vm_arm_open", 20)], "compute",
     "Arm families (Tau T2A, Axion C4A) ÷ general-purpose and compute families that have an Arm choice (E2, N2, N2D, T2D, C3, C3D, N4, C4).",
     "20% of the cost that moves to Arm.", ("usage_type", _VM)),
    ("disk_ssd", "SSD persistent disks", "Optimization", "max", 30, ("disk_ssd", "disk"), [("disk_ssd", 40)], "disks",
     "SSD persistent disk capacity ÷ all persistent disk and Hyperdisk capacity. Balanced disks give most of the speed for less.",
     "40% of the cost that moves to balanced persistent disks.", ("usage_type", _VM)),
    ("snapshots", "Disk snapshots over 1 year", "Optimization", "max", 25, ("snap_old", "snap"), [("snap_old", 100)], "snapshots",
     "Snapshots first billed 12 months ago or earlier ÷ all snapshot cost.", "All of the cost that goes.", ("resource", _VM)),
    ("gcs_standard", "Cloud Storage on Standard", "Optimization", "max", 65, ("gcs_standard", "gcs"), [("gcs_standard", 30)], "storage",
     "Data stored in the Standard class ÷ all Cloud Storage data stored. Operations and transfer are left out.",
     "30% of the storage that moves to Nearline, Coldline or Autoclass.", ("usage_type", _STORAGE)),
    ("gcs_multi", "Multi- and dual-region storage", "Optimization", "max", 30, ("gcs_multi", "gcs"), [("gcs_multi", 25)], "storage",
     "Data stored in multi-region or dual-region buckets ÷ all Cloud Storage data stored.",
     "25% of the storage that moves to one region, where a second region is not needed.", ("usage_type", _STORAGE)),
    ("sql_server", "Cloud SQL paying for SQL Server", "Optimization", "max", 25, ("sql_server", "sql"), [("sql_server", 50)], "sql",
     "Cloud SQL cost with a SQL Server licence ÷ all Cloud SQL cost.", "50% of the cost that moves to PostgreSQL or MySQL.", ("usage_type", _SQL)),
    ("compute_od", "VMs on on-demand prices", "Commitments", "max", 30, ("vm_od", "vm_free"), [("vm_od", 25)], "compute",
     "VM vCPU and memory that no committed use discount covered ÷ all VM vCPU and memory cost. Spot is left out.",
     "25% of the cost that gets a 1-year commitment.", ("operation", _VM)),
    ("sql_od", "Cloud SQL on on-demand prices", "Commitments", "max", 50, ("sql_od", "sql_compute"), [("sql_od", 25)], "sql",
     "Cloud SQL vCPU and memory that no committed use discount covered ÷ all Cloud SQL vCPU and memory cost.",
     "25% of the cost that gets a 1-year commitment.", ("operation", _SQL)),
]
IDS = {s[0]: s for s in SPECS}
GOALS = {s[0]: str(s[4]) for s in SPECS}
COMMITMENTS = {s[0] for s in SPECS if s[2] == "Commitments"}
DEFAULTS = "Default"
SOURCE = ("The KPIs are the Google Cloud counterparts of the AWS Cloud Intelligence KPI Dashboard's. Goals and saving rates are careful "
          "estimates: only the gap to the goal counts.")
COUNTS: dict = {}


def _sums() -> dict[str, tuple[str, str]]:
    """name: (test on one line of the CTE b, amount). am = cost before credits."""
    vm = f"used AND svc = 'compute engine' AND regexp_like(sku, {_literal(VM)}) AND NOT regexp_like(sku, {_literal(NOT_VM)})"
    spot = f"regexp_like(sku, {_literal(SPOT)})"
    free = f"NOT cud AND NOT {spot}"
    amd_base = f"{vm} AND regexp_like(sku, {_literal(AMD_BASE)})"
    arm_base = f"{vm} AND regexp_like(sku, {_literal(ARM_BASE)})"
    disk = f"used AND svc = 'compute engine' AND regexp_like(sku, {_literal(PD)})"
    gcs = f"used AND svc = 'cloud storage' AND regexp_like(sku, {_literal(STORED)}) AND NOT regexp_like(sku, {_literal(NOT_STORED)})"
    sql = "used AND svc = 'cloud sql'"
    sql_compute = f"{sql} AND regexp_like(sku, {_literal(SQL_COMPUTE)}) AND NOT regexp_like(sku, 'licen[cs]e|storage|backup|network')"
    return {
        "spend": ("true", "am"),
        "vm": (vm, "am"), "vm_free": (f"{vm} AND NOT {spot}", "am"),
        "vm_old": (f"{vm} AND regexp_like(sku, {_literal(OLD)}) AND {free}", "am"),
        "vm_spot": (f"{vm} AND {spot}", "am"), "vm_spot_open": (f"{vm} AND {free}", "am"),
        "vm_amd": (f"{amd_base} AND regexp_like(sku, {_literal(AMD)})", "am"), "vm_amd_base": (amd_base, "am"),
        "vm_amd_open": (f"{amd_base} AND NOT regexp_like(sku, {_literal(AMD)}) AND {free}", "am"),
        "vm_arm": (f"{arm_base} AND regexp_like(sku, {_literal(ARM)})", "am"), "vm_arm_base": (arm_base, "am"),
        "vm_arm_open": (f"{arm_base} AND NOT regexp_like(sku, {_literal(ARM)}) AND {free}", "am"),
        "disk": (disk, "am"), "disk_ssd": (f"{disk} AND regexp_like(sku, {_literal(SSD)})", "am"),
        "snap": ("snapshot", "am"),
        "gcs": (gcs, "am"), "gcs_standard": (f"{gcs} AND regexp_like(sku, '(^|[^a-z])standard storage|^storage$|regional storage|multi-regional storage')", "am"),
        "gcs_multi": (f"{gcs} AND regexp_like(sku, {_literal(MULTI)})", "am"),
        "sql": (sql, "am"), "sql_server": (f"{sql} AND sku LIKE '%sql server%'", "am"),
        "sql_compute": (sql_compute, "am"), "sql_od": (f"{sql_compute} AND NOT cud", "am"),
        "vm_od": (f"{vm} AND {free}", "am"),
    }


SUMS = _sums()
NAMES = (*SUMS, *COUNTS, "snap_old")


def athena_facts(backend, group: str, today: date, goals: list[dict] = ()) -> dict:
    """One row for each group and month, in the bill's currency. Group is empty for the whole bill, or a dimension of the bill.
    Goals are the ones people wrote, already checked: each adds its own sums to the same scan."""
    own = custom_goals.sums(list(goals), CLOUD)
    months = _months(today)
    start, end = date.fromisoformat(months[0] + "-01"), date.fromordinal(today.toordinal() + 1)
    where, params = backend._where(CostQuery.from_dict({"start": start.isoformat(), "end": end.isoformat(), "group_by": group or None}))
    grp = f"coalesce(nullif({backend._dimension(group)}, ''), '(untagged)')" if group else "'All'"
    currency = f"currency = {_literal(backend.currency)}"
    snapshot = "regexp_like(lower(coalesce(sku, '')), 'snapshot') AND coalesce(resource_id, '') <> ''"
    cud = "coalesce(try_cast(nullif(credit_commitment, '') AS DECIMAL(28,10)), 0) <> 0"
    b = (f"b AS (SELECT {grp} AS grp, substr(day, 1, 7) AS month, lower(coalesce(service, '')) AS svc, lower(coalesce(sku, '')) AS sku, "
         f"lower(coalesce(resource_id, '')) AS res, coalesce(cost_type, '') IN ('', 'regular') AS used, {cud} AS cud, {snapshot} AS snapshot, "
         f"lower(coalesce(pricing_model, '')) AS pm, lower(coalesce(location, '')) AS loc, lower(coalesce(project_id, '')) AS proj, lower(coalesce(resource_name, '')) AS rname, lower(coalesce(cost_type, '')) AS ctype, "
         f"{backend._nanos('cost')} AS am FROM {backend._table('gcp')} WHERE {where} AND {currency})")
    old_where, old_params = backend._where(CostQuery(start=date(start.year - 1, start.month, 1), end=end, group_by=None))  # a year before, for snapshot ages
    first = f"h AS (SELECT lower(resource_id) AS res, min(substr(day, 1, 10)) AS first FROM {backend._table('gcp')} WHERE {old_where} AND {currency} AND {snapshot} GROUP BY 1)"
    total = lambda test, amount: f"coalesce(SUM(CASE WHEN {test} THEN {amount} ELSE 0 END), 0)"
    sums = ", ".join([*(f"CAST({total(t, a)} AS VARCHAR) AS {n}" for n, (t, a) in SUMS.items()), *(f"CAST({total(t, 'am')} AS VARCHAR) AS {n}" for n, t in own.items())])
    sql = (f"WITH {b}, {first}, "
           f"g AS (SELECT grp FROM b GROUP BY 1 ORDER BY SUM(am) DESC, grp LIMIT {MAX_GROUPS}), "
           f"s AS (SELECT b.grp, b.month, SUM(b.am) AS cost FROM b JOIN h ON b.res = h.res WHERE b.snapshot AND "
           f"date_diff('month', date(concat(substr(h.first, 1, 7), '-01')), date(concat(b.month, '-01'))) >= 12 GROUP BY 1, 2), "
           f"t AS (SELECT grp, month, {sums} FROM b GROUP BY 1, 2) "
           f"SELECT t.*, CAST(coalesce(s.cost, 0) AS VARCHAR) AS snap_old, (SELECT min(day) FROM {backend._table('gcp')} WHERE {old_where} AND {currency}) AS billed "
           f"FROM t JOIN g ON t.grp = g.grp LEFT JOIN s ON t.grp = s.grp AND t.month = s.month ORDER BY t.grp, t.month LIMIT {MAX_GROUPS * len(months)}")
    rows, evidence = backend._execute("gcp", sql, [*params, *old_params, *old_params])
    whole = lambda text: int(Decimal(text or "0"))
    return {"rows": [{"group": r["grp"], "month": r["month"], **{n: whole(r[n]) for n in (*NAMES, *own)}} for r in rows],
            "oldest": (rows[0]["billed"] or "")[:10] if rows else None, "evidence": [evidence], "cloud": CLOUD, "currency": backend.currency}


def missing(spec, facts: dict) -> str | None:
    return None
