"""KPI tracker: the KPIs of the AWS Cloud Intelligence "KPI Dashboard" (without its Graviton ones), and goals people write in
their own words, by month, against goals that people set.

The tests on billing lines, the default goals and the saving rates follow the published definition (MIT-0):
https://github.com/aws-solutions-library-samples/cloud-intelligence-dashboards-framework, dashboards/kpi_dashboard and data/queries/kpi.
Three things differ on purpose. Money is integer nano-USD. Snapshots older than a year need a year of bills, so a shorter history gives
no value, not 0%. Several KPIs describe the same spending, so the total counts only the largest saving of each group.
"""
from __future__ import annotations

import json
import sys
from datetime import date
from decimal import ROUND_HALF_EVEN, Decimal
from pathlib import Path

from . import custom_goals
from .athena import _literal
from .kpis import MONTHS
from .model import CostQuery
from .money_text import money

FAMILIES = json.loads((Path(__file__).parent / "kpi_instances.json").read_text(encoding="utf-8"))["families"]
OPEN_ENGINES = ("Aurora MySQL", "Aurora PostgreSQL", "MariaDB", "PostgreSQL", "MySQL")
MAX_GROUPS = 12
CENT = 10_000_000  # nano-USD. Free usage leaves billionths of a dollar behind, and a percentage of that says nothing

# id, name, page group, better, default goal, (part, whole), [(sum, saving rate in percent)], spending it shares with other KPIs, formula, saving rule, what is behind it
_EC2, _USE = {"service": ["AmazonEC2"]}, "usage_type"
SPECS = [
    ("old", "EC2 previous generation", "Optimization", "max", 10, ("old", "ec2"), [("old", 5)], "compute", "Previous-generation instances ÷ all EC2 instance cost.", "5% of the cost that moves.", ("instance_type", _EC2)),
    ("spot", "EC2 Spot", "Optimization", "min", 10, ("spot", "ec2"), [("spot_open", 55)], "compute", "Spot instances, at on-demand prices, ÷ all EC2 instance cost.", "55% of cost not on Spot, reservations or EC2 Instance Savings Plans.", ("instance_type", _EC2)),
    ("amd", "EC2 AMD", "Optimization", "min", 20, ("amd", "amd_base"), [("amd_open", 10)], "compute", "AMD instances ÷ instances that are or could be AMD. Graviton is left out.", "10% against Intel.", ("instance_type", _EC2)),
    ("gp3", "EBS gp3 of gp", "Optimization", "min", 50, ("gp3", "gp"), [("gp2_saving", 100)], "gp3", "1 − gp2 cost ÷ cost of gp2 and gp3.", "Storage 20% cheaper, less the extra speed that larger gp2 disks include.", (_USE, _EC2)),
    ("snapshots", "EBS snapshots over 1 year", "Optimization", "max", 25, ("snap_old", "snap"), [("snap_old", 100)], "snapshots", "Snapshots first billed 12 months ago or earlier ÷ all snapshot cost.", "All of the cost that goes.", (_USE, _EC2)),
    ("s3_standard", "S3 Standard", "Optimization", "max", 65, ("s3_std", "s3"), [("s3_std", 30)], "s3", "S3 Standard storage ÷ all S3 storage cost.", "30% of the storage that moves.", (_USE, {"service": ["AmazonS3"]})),
    ("rds_open", "RDS open source engines", "Optimization", "min", 75, ("rds_free", "rds_count"), [("rds_oracle", 15), ("rds_sql", 25)], "rds", "Databases that need no license ÷ all databases, by number.", "15% of Oracle and 25% of SQL Server cost.", (_USE, {"service": ["AmazonRDS"]})),
    ("compute_od", "Compute on-demand", "Commitments", "max", 30, ("compute_od", "compute"), [("compute_od_cost", 20)], "compute", "EC2, containers and Lambda at on-demand prices ÷ all of that cost.", "20% of the cost that gets a commitment.", ("line_item_type", _EC2)),
    ("sagemaker_od", "SageMaker on-demand", "Commitments", "max", 50, ("sagemaker_od", "sagemaker"), [("sagemaker_od_cost", 20)], "sagemaker", "SageMaker instances at on-demand prices ÷ all SageMaker instance cost.", "20% of the cost that gets a commitment.", ("line_item_type", {"service": ["AmazonSageMaker"]})),
    ("rds_od", "RDS on-demand", "Commitments", "max", 50, ("rds_od", "rds"), [("rds_od_cost", 20)], "rds", "Databases at on-demand prices ÷ all database instance cost.", "20% of the cost that gets a commitment.", ("line_item_type", {"service": ["AmazonRDS"]})),
    ("cache_od", "ElastiCache on-demand", "Commitments", "max", 50, ("cache_od", "cache"), [("cache_od_cost", 20)], "cache", "Nodes at on-demand prices ÷ all node cost.", "20% of the cost that gets a commitment.", ("line_item_type", {"service": ["AmazonElastiCache"]})),
    ("search_od", "OpenSearch on-demand", "Commitments", "max", 50, ("search_od", "search"), [("search_od_cost", 20)], "search", "Nodes at on-demand prices ÷ all node cost.", "20% of the cost that gets a commitment.", ("line_item_type", {"service": ["AmazonES"]})),
    ("redshift_od", "Redshift on-demand", "Commitments", "max", 50, ("redshift_od", "redshift"), [("redshift_od_cost", 20)], "redshift", "Nodes at on-demand prices ÷ all node cost.", "20% of the cost that gets a commitment.", ("line_item_type", {"service": ["AmazonRedshift"]})),
    ("dynamodb_od", "DynamoDB on-demand", "Commitments", "max", 50, ("dynamodb_od", "dynamodb"), [("dynamodb_od_cost", 20)], "dynamodb", "Provisioned capacity without a reservation ÷ all read and write capacity cost.", "20% of the cost that gets a commitment.", ("line_item_type", {"service": ["AmazonDynamoDB"]})),
]
IDS = {s[0]: s for s in SPECS}
GOALS = {s[0]: str(s[4]) for s in SPECS}
CLOUD = "aws"
DEFAULTS = "AWS default"
SOURCE = "KPIs, default goals and saving rates come from the AWS Cloud Intelligence KPI Dashboard. AWS counts only the gap to the goal, so the savings are careful estimates."


def missing(spec, facts: dict) -> str | None:  # noqa: ARG001 - the Azure list has reasons of its own
    return None


def _months(today: date) -> list[str]:
    n = today.year * 12 + today.month - 1
    return [f"{(n - k) // 12}-{(n - k) % 12 + 1:02d}" for k in range(MONTHS - 1, -1, -1)]


def _sums() -> dict[str, tuple[str, str]]:
    """name: (test on one line of the CTE b, amount). am = effective cost, ad = the same at on-demand prices when a discount applies, un = billed."""
    ec2, rds, cache, search = ("inst AND product = 'AmazonEC2' AND used", "inst AND product = 'AmazonRDS' AND used", "inst AND product = 'AmazonElastiCache'", "inst AND product = 'AmazonES'")
    free = "opt NOT IN ('Spot', 'Reserved') AND sp NOT LIKE '%EC2%'"
    flex = "(opt = 'OnDemand' OR sp = 'ComputeSavingsPlans')"
    od = " AND used AND opt = 'OnDemand'"
    out = {
        "spend": ("true", "am"),
        "ec2": (ec2, "am"), "old": (f"{ec2} AND f_old AND {free}", "am"), "spot": (f"{ec2} AND opt = 'Spot'", "ad"), "spot_open": (f"{ec2} AND {free}", "ad"),
        "amd": (f"{ec2} AND f_chip = 'AMD'", "am"), "amd_base": (f"{ec2} AND chip <> 'Graviton' AND (chip = 'AMD' OR ({flex} AND f_amd))", "am"), "amd_open": (f"{ec2} AND {flex} AND f_amd AND chip = 'Other'", "am"),
        "rds": (rds, "ad"), "rds_od": (f"{rds} AND opt = 'OnDemand'", "ad"), "rds_od_cost": (f"{rds} AND opt = 'OnDemand'", "am"),
        "rds_oracle": (f"{rds} AND engine = 'Oracle'", "ad"), "rds_sql": (f"{rds} AND engine = 'SQL Server'", "ad"),
        "cache": (cache, "ad"), "cache_od": (cache + od, "ad"), "cache_od_cost": (cache + od, "am"),
        "search": (search, "ad"), "search_od": (search + od, "ad"), "search_od_cost": (search + od, "am"),
        "s3": ("stored", "un"), "s3_std": ("stored AND class = 'Standard'", "un"),
        "gp": ("disk IN ('gp2', 'gp3')", "un"), "gp3": ("disk = 'gp3'", "un"), "snap": ("snap <> ''", "un"),
    }
    groups = {"compute": "('AmazonEC2', 'AmazonECS', 'AmazonEKS', 'AWSLambda', 'ComputeSavingsPlans')", "sagemaker": "('AmazonSageMaker', 'MachineLearningSavingsPlans')", "redshift": "('AmazonRedshift')", "dynamodb": "('AmazonDynamoDB')"}
    extra = {"sagemaker": " AND itype <> ''", "dynamodb": " AND op = 'CommittedThroughput'"}
    for name, products in groups.items():
        out[name] = (f"inst AND product IN {products}", "ad")
        out[name + "_od"] = (f"inst AND product IN {products}{od}{extra.get(name, '')}", "ad")
        out[name + "_od_cost"] = (out[name + "_od"][0], "am")
    return out


SUMS = _sums()
COUNTS = {"rds_free": "license = 'No license required'", "rds_count": "license IN ('No license required', 'License included', 'Bring your own license')"}
NAMES = (*SUMS, *COUNTS, "gp2_saving", "snap_old")


def athena_facts(backend, group: str, today: date, goals: list[dict] = ()) -> dict:
    """One row for each group and month. Group is empty for the whole bill, or a dimension of the bill.
    Goals are the ones people wrote, already checked: each adds its own sums to the same scan."""
    months = _months(today)
    start, end = date.fromisoformat(months[0] + "-01"), date.fromordinal(today.toordinal() + 1)
    q = CostQuery.from_dict({"start": start.isoformat(), "end": end.isoformat(), "group_by": group or None, "credits": "exclude"})
    where, params = backend._where(q)
    columns = backend._describe("cur")[0]
    text = lambda name: f"coalesce({name}, '')" if name in columns else "''"
    product = lambda key: f"coalesce(element_at(product, '{key}'), '')" if columns.get("product", "").startswith("map") else "''"
    arn = lambda *names: next((text(n) for n in names if n in columns), "''")
    grp = f"coalesce(nullif({backend._dimension(group)}, ''), '(untagged)')" if group else "'All'"
    code, usage, op, itype, charge = text("line_item_product_code"), text("line_item_usage_type"), text("line_item_operation"), text("product_instance_type"), text("line_item_line_item_type")
    resource, unit, chip = text("line_item_resource_id"), text("pricing_unit"), product("physical_processor")
    family = f"lower(split_part({itype}, '.', CASE WHEN {code} IN ('AmazonRDS', 'AmazonElastiCache') THEN 2 ELSE 1 END))"
    used = f"{charge} LIKE '%Usage%'"

    def known(test):
        """Is the family in the AWS list with this property?"""
        parts = [f"({code} = {_literal(p)} AND {family} IN ({', '.join(_literal(f) for f, v in fams.items() if test(v))}))" for p, fams in FAMILIES.items() if any(test(v) for v in fams.values())]
        return "(" + " OR ".join(parts) + ")"
    amortized = backend._workflow_amortized()
    listed = "pricing_public_on_demand_cost"
    adjusted = f"CASE WHEN (({usage} LIKE '%Spot%' AND {listed} > 0) OR {charge} IN ('SavingsPlanCoveredUsage', 'DiscountedUsage')) THEN {listed} ELSE {amortized} END"
    inst = (f"({resource} <> '' AND {text('product_servicecode')} <> 'AWSDataTransfer' AND {usage} NOT LIKE '%DataXfer%' AND ({used} OR {charge} IN ('RIFee', 'SavingsPlanRecurringFee')) AND ("
            f"({code} = 'AmazonEC2' AND {itype} <> '' AND {op} LIKE '%RunInstances%') OR ({code} IN ('AmazonElastiCache', 'AmazonES', 'AmazonRDS', 'AmazonRedshift', 'AmazonSageMaker') AND {itype} <> '') "
            f"OR ({code} = 'AmazonDynamoDB' AND {op} IN ('CommittedThroughput', 'PayPerRequestThroughput') AND regexp_like({usage}, '(Read|Write)CapacityUnit-Hrs') AND {usage} NOT LIKE '%Repl%') "
            f"OR ({code} = 'AWSLambda' AND regexp_like({usage}, 'Lambda-(Provisioned-GB-Second|GB-Second|Provisioned-Concurrency)')) OR {usage} LIKE '%Fargate%' OR {code} IN ('ComputeSavingsPlans', 'MachineLearningSavingsPlans')))")
    adjusted_chip = (f"CASE WHEN {used} AND {chip} LIKE '%Graviton%' THEN 'Graviton' WHEN {used} AND {chip} LIKE '%AMD%' THEN 'AMD' "
                     f"WHEN {code} IN ('AmazonES', 'AmazonElastiCache') AND regexp_like({itype}, '[467]g') THEN 'Graviton' WHEN {code} = 'AWSLambda' AND {usage} LIKE '%ARM%' THEN 'Graviton' "
                     f"WHEN {usage} LIKE '%Fargate%' AND {usage} LIKE '%ARM%' THEN 'Graviton' ELSE 'Other' END")
    option = (f"CASE WHEN {arn('savings_plan_savings_plan_a_r_n', 'savings_plan_savings_plan_arn')} <> '' THEN 'SavingsPlan' WHEN {arn('reservation_reservation_a_r_n', 'reservation_reservation_arn')} <> '' THEN 'Reserved' "
              f"WHEN {usage} LIKE '%Spot%' THEN 'Spot' ELSE 'OnDemand' END")
    disk = f"CASE WHEN {code} = 'AmazonEC2' AND {charge} = 'Usage' AND {usage} LIKE '%EBS%' AND {usage} NOT LIKE '%Snap%' THEN {product('volume_api_name')} ELSE '' END"
    snap = f"CASE WHEN {code} = 'AmazonEC2' AND {used} AND {resource} <> '' AND {usage} LIKE '%EBS:Snapshot%' THEN CASE WHEN {usage} LIKE '%SnapshotArchive%' THEN 'archive' ELSE 'snapshot' END ELSE '' END"
    b = (f"b AS (SELECT {grp} AS grp, {backend._day(7)} AS month, {code} AS product, {op} AS op, {itype} AS itype, {charge} AS charge, {used} AS used, {option} AS opt, {text('savings_plan_offering_type')} AS sp, {inst} AS inst, "
         f"{adjusted_chip} AS chip, {known(lambda v: v[0])} AS f_old, {known(lambda v: v[2])} AS f_amd, CASE WHEN {known(lambda v: v[1] == 'AMD')} THEN 'AMD' WHEN {known(lambda v: v[1] == 'Graviton')} THEN 'Graviton' ELSE '' END AS f_chip, "
         f"lower({product('operating_system')}) LIKE '%window%' AS windows, {product('operating_system')} AS os, {usage} AS usage, {text('product_region_code')} AS region, "
         f"{text('line_item_usage_account_id')} AS account, {product('database_engine')} AS engine, {product('license_model')} AS license, {resource} AS resource, "
         f"({used} AND {code} IN ('AmazonS3', 'AmazonGlacier') AND {resource} <> '' AND {unit} = 'GB-Mo' AND {op} LIKE '%Storage%') AS stored, {product('volume_type')} AS class, {disk} AS disk, {usage} LIKE '%EBS:VolumeUsage%' AS space, {snap} AS snap, "
         f"CAST(line_item_usage_amount AS DECIMAL(24,6)) AS qty, coalesce(line_item_currency_code, 'USD') <> 'USD' AS alien, "
         f"{backend._nanos(f'coalesce({amortized}, 0)')} AS am, {backend._nanos(f'coalesce({adjusted}, 0)')} AS ad, {backend._nanos('coalesce(line_item_unblended_cost, 0)')} AS un FROM {backend._table('cur')} WHERE {where})")
    old_where, old_params = backend._where(CostQuery(start=date(start.year - 1, start.month, 1), end=end, group_by=None, credits="exclude"))
    kept = f"({usage} LIKE '%EBS:Snapshot%' AND {usage} NOT LIKE '%SnapshotArchive%')"
    first = f"h AS (SELECT CASE WHEN {kept} THEN {resource} ELSE '' END AS resource, {kept} AS snap, min({backend._day(10)}) AS first FROM {backend._table('cur')} WHERE {old_where} GROUP BY 1, 2)"
    gb, space = "SUM(CASE WHEN space THEN qty ELSE 0 END)", "SUM(CASE WHEN space THEN un ELSE 0 END)"
    cheaper = "CAST(sc AS DECIMAL(22,0)) * DECIMAL '0.8'"
    total = lambda test, amount: f"coalesce(SUM(CASE WHEN {test} THEN {amount} ELSE 0 END), 0)"
    own = custom_goals.sums(list(goals))
    sums = ", ".join([*(f"CAST({total(t, a)} AS VARCHAR) AS {n}" for n, (t, a) in SUMS.items()),
                      *(f"CAST({total(t, 'am')} AS VARCHAR) AS {n}" for n, t in own.items()),
                      *(f"CAST(count(DISTINCT CASE WHEN inst AND used AND product = 'AmazonRDS' AND {t} THEN resource END) AS VARCHAR) AS {n}" for n, t in COUNTS.items())])
    sql = (f"WITH {b}, {first}, "
           f"g AS (SELECT grp FROM b GROUP BY 1 ORDER BY SUM(am) DESC, grp LIMIT {MAX_GROUPS}), "
           f"v AS (SELECT grp, month, resource, SUM(un) AS cost, {space} AS sc, {gb} AS gb FROM b WHERE disk = 'gp2' GROUP BY 1, 2, 3), "
           f"w AS (SELECT grp, month, SUM(CASE WHEN gb > 0 THEN cost - {cheaper} - ({cheaper} / gb) * ((CASE WHEN gb <= 150 THEN DECIMAL '0' ELSE DECIMAL '62.5' END) + DECIMAL '0.06' * (least(greatest(gb * 3, 3000), 16000) - 3000)) ELSE 0 END) AS saving FROM v GROUP BY 1, 2), "
           f"s AS (SELECT b.grp, b.month, SUM(b.un) AS cost FROM b JOIN h ON b.resource = h.resource AND h.snap WHERE b.snap = 'snapshot' AND date_diff('month', date(concat(substr(h.first, 1, 7), '-01')), date(concat(b.month, '-01'))) >= 12 GROUP BY 1, 2), "
           f"t AS (SELECT grp, month, count_if(alien) AS foreign_rows, {sums} FROM b GROUP BY 1, 2) "
           f"SELECT t.*, CAST(round(coalesce(w.saving, 0)) AS VARCHAR) AS gp2_saving, CAST(coalesce(s.cost, 0) AS VARCHAR) AS snap_old, (SELECT min(first) FROM h) AS oldest "
           f"FROM t JOIN g ON t.grp = g.grp LEFT JOIN w ON t.grp = w.grp AND t.month = w.month LEFT JOIN s ON t.grp = s.grp AND t.month = s.month ORDER BY t.grp, t.month LIMIT {MAX_GROUPS * MONTHS}")
    rows, evidence = backend._execute("cur", sql, [*params, *old_params])
    if any(int(r["foreign_rows"] or 0) for r in rows):
        raise ValueError("KPIs need a bill in US dollars.")
    whole = lambda text: int(Decimal(text or "0"))
    return {"rows": [{"group": r["grp"], "month": r["month"], **{n: whole(r[n]) for n in (*NAMES, *own)}} for r in rows], "oldest": rows[0]["oldest"] if rows else None, "evidence": [evidence]}


# ------------------------------------------------------------------ the table
def _percent(value: Decimal) -> str:
    shown = (value * 100).quantize(Decimal(1), rounding=ROUND_HALF_EVEN)
    return "<1%" if 0 < value and shown == 0 else ">99%" if value < 1 and shown == 100 else f"{shown + 0}%"


def _round(value: Decimal) -> int:
    return int(value.quantize(Decimal(1), rounding=ROUND_HALF_EVEN))


def _value(spec, row: dict, counts=None) -> Decimal | None:
    part, whole = spec[5]
    return Decimal(row[part]) / Decimal(row[whole]) if row[whole] >= (1 if whole in (COUNTS if counts is None else counts) else CENT) else None


def _cell(spec, row: dict, goal: Decimal | None, usable: bool, counts=None) -> tuple[dict, int | None]:
    """What the table shows, and the saving in nano-USD if the goal were met: possible saving x distance to the goal, as AWS calculates it."""
    value = _value(spec, row, counts) if usable else None
    if value is None:
        tiny = usable and row[spec[5][1]] != 0
        return {"value": None, "met": None, "saving": None, **({"note": "Costs less than 1 cent, too little for a percentage"} if tiny else {})}, None
    if goal is None:
        return {"value": _percent(value), "met": None, "saving": None}, None
    met = value >= goal if spec[3] == "min" else value <= goal
    possible = sum(Decimal(row[name]) * rate / 100 for name, rate in spec[6])
    saving = 0 if met else max(0, _round(possible * abs(goal - value)))
    return {"value": _percent(value), "met": met, "saving": money(saving)}, saving


def report(facts: dict, targets: dict[str, str | None], today: date, labels: dict | None = None, written: list[dict] = (), kit=None) -> dict:
    """written: the goals people wrote, as {"id", "spec", "words"}; each row of facts carries their sums.
    kit is the module that holds the KPI list: this one for AWS, azure_kpi_tracker for Azure."""
    kit = kit or sys.modules[__name__]
    SPECS, GOALS, NAMES, COUNTS = kit.SPECS, kit.GOALS, kit.NAMES, kit.COUNTS  # noqa: N806 - the list's own names
    months = _months(today)
    goals = {s[0]: targets.get(s[0], GOALS[s[0]]) for s in SPECS}
    labels = labels or {}
    by_group: dict = {}
    for r in facts["rows"]:
        by_group.setdefault(r["group"], {})[r["month"]] = r
    oldest = (facts.get("oldest") or "")[:7]
    age = lambda month: (int(month[:4]) - int(oldest[:4])) * 12 + int(month[5:]) - int(oldest[5:]) if oldest else 0
    every = (*NAMES, *custom_goals.sums(list(written), getattr(kit, "CLOUD", "aws")))  # the KPI list's sums, then each written goal's
    empty = dict.fromkeys(every, 0)
    groups = []
    for name, rows in sorted(by_group.items(), key=lambda p: -sum(r["spend"] for r in p[1].values())):
        all_months = {n: sum(r.get(n, 0) for r in rows.values()) for n in every}
        columns = [*[(m, rows.get(m, empty)) for m in months], ("total", all_months)]
        kpis, best = [], {m: {} for m, _ in columns}
        for spec in SPECS:
            goal = None if goals[spec[0]] is None else Decimal(goals[spec[0]]) / 100
            cells, savings = [], []
            for month, row in columns:
                usable = spec[0] != "snapshots" or (age(months[-1] if month == "total" else month) >= 12)
                cell, saving = _cell(spec, row, goal, usable, COUNTS)
                cells.append(cell)
                if month == "total":  # the months add up to it, so that people can check the sum
                    saving = sum(s for s in savings if s) if any(s is not None for s in savings) else None
                    cell["saving"] = None if saving is None else money(saving)
                savings.append(saving)
                if saving and month != "total":
                    best[month][spec[7]] = max(best[month].get(spec[7], 0), saving)
            kpis.append({"id": spec[0], "cells": cells})
        for g in written:
            kpis.append({"id": f"goal{g['id']}", "cells": [custom_goals.cell(g["spec"], row, g["id"], _percent) for _, row in columns]})
        groups.append({"name": labels.get(name, name), "spend": [money(row["spend"]) for _, row in columns], "kpis": kpis, "savings": [money(n) for n in (*(sum(best[m].values()) for m in months), sum(sum(best[m].values()) for m in months))]})
    # the last full month, or this month so far when the bill starts this month
    at = len(months) - 2 if any(r.get("spend") for rows in by_group.values() for m, r in rows.items() if m == months[-2]) else len(months) - 1
    last = months[at]
    whole = groups[0] if groups else None
    counts = {"met": 0, "missed": 0, "unused": 0}
    if whole:
        for k in whole["kpis"]:
            met = k["cells"][at]["met"]
            counts["unused" if met is None else "met" if met else "missed"] += 1
    return {"status": "ok" if groups else "no_data", "reason": None if groups else "There are no billed days in the last four months.", "source": kit.SOURCE, "defaults": kit.DEFAULTS, "months": [{"month": m, "partial": m == months[-1]} for m in months],
            "specs": [{"id": s[0], "name": s[1], "group": s[2], "better": s[3], "default": GOALS[s[0]], "goal": goals[s[0]], "formula": s[8], "saving": s[9], "behind": {"group_by": s[10][0], "filters": s[10][1]},
                       "missing": f"Needs 12 months of bills. Yours start in {oldest}." if s[0] == "snapshots" and oldest and age(months[-1]) < 12 else kit.missing(s, facts)} for s in SPECS]
            + [{"id": f"goal{g['id']}", "name": g["spec"]["name"], "group": "Your goals", "better": "min" if g["spec"]["better"] == "at_least" else "max", "default": g["spec"]["target"],
                "goal": g["spec"]["target"], "unit": "%" if g["spec"]["measure"] == "share" else "$", "formula": custom_goals.describe(g["spec"]), "saving": None, "behind": None, "missing": None,
                "custom": g["id"], "words": g.get("words", "")} for g in written],
            "groups": groups, "summary": {"month": last, **counts} if len(groups) == 1 else None, "sign": custom_goals.sign()}
