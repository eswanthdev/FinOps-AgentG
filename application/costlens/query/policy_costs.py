"""What the resources of written policies cost.

Each resource is looked up on the bill by its ID, in its own account, for the last 30 days, before credits. A resource with no line on
the bill in that period has no cost here: it is shown as not billed, never as zero-cost by guess. A resource that breaks several
policies counts once in the total. This is the cost of the resources, not a saving.
"""
from __future__ import annotations

import re
from concurrent.futures import ThreadPoolExecutor
from datetime import date

from . import virtual_tags
from .athena import _literal
from .optimize_apps import ID, _period, _usd, tail

MAX_RESOURCES, CHUNK = 1000, 200
# How the bill writes the ID of each kind of resource, so that a function and a bucket of the same name are never mixed up.
MARKS = {"ec2": r"(^|[/:])i-[0-9a-f]+$", "ebs": r"(^|[/:])vol-[0-9a-f]+$", "snapshot": r"(^|[/:])snap-[0-9a-f]+$", "public_ip": r"(^|[/:])eipalloc-[0-9a-f]+$",
         "nat_gateway": r"(^|[/:])nat-[0-9a-f]+$", "lambda": r":function:[^:/]+$", "rds": r":db:[^:/]+$", "s3": r"^[^:/]+$|^arn:aws[a-z-]*:s3:::[^:/]+$",
         "elb": r"loadbalancer/", "dynamodb": r":table/[^:/]+$"}
NOT_BILLED = "Not on the bill"


def money(nanos: int) -> str:
    return f"${_usd(nanos):,.2f}"


def athena_costs(backend, resources: list[dict], start: date, end: date, definition: dict | None = None) -> dict:
    """The cost of each resource: {"costs": [{"nanos", "groups": {application: nanos}} or None, one per resource], "left_out"}."""
    definition = virtual_tags.validate(definition) if definition else None
    names = list(dict.fromkeys(tail(r["id"]) for r in resources if tail(r["id"])))
    asked, left = names[:MAX_RESOURCES], set(names[MAX_RESOURCES:])
    where, params = _period(backend, start, end)
    d, cost = backend._dimension, backend._nanos("line_item_unblended_cost")
    group = virtual_tags.case(definition, d) if definition else "''"

    def read(part):
        sql = (f"SELECT resource, account, grp, CAST(SUM(n) AS VARCHAR) AS nanos FROM (SELECT lower({d('resource')}) AS resource, {d('account')} AS account, {group} AS grp, {cost} AS n "
               f"FROM {backend._table('cur')} WHERE {where} AND regexp_extract(lower({d('resource')}), '[^/:]+$') IN ({', '.join('?' for _ in part)})) x "
               f"GROUP BY 1, 2, 3 ORDER BY SUM(n) DESC, 1, 2, 3 LIMIT {backend.scope.max_rows}")
        return backend._execute("cur", sql, [*params, *map(_literal, part)])[0]

    parts = [asked[n:n + CHUNK] for n in range(0, len(asked), CHUNK)]
    with ThreadPoolExecutor(4) as pool:
        rows = [r for found in pool.map(read, parts) for r in found] if parts else []
    billed = {}
    for r in rows:
        billed.setdefault((tail(r["resource"]), str(r["account"])), []).append(r)
    costs = []
    for r in resources:
        mark, name = MARKS.get(r["kind"]), tail(r["id"])
        lines = [b for b in billed.get((name, r["account"]), []) if mark and re.search(mark, b["resource"])]
        if name in left or not lines:
            costs.append(None)
            continue
        groups = {}
        for b in lines:
            groups[b["grp"]] = groups.get(b["grp"], 0) + int(b["nanos"])
        costs.append({"nanos": sum(groups.values()), "groups": groups})
    return {"costs": costs, "left_out": sum(1 for r in resources if tail(r["id"]) in left)}


def athena_days(backend, resources: list[dict], start: date, end: date) -> list[dict | None]:
    """The cost of each resource day by day: [{day: nanos} or None]. For what a fix was worth on the bill."""
    names = list(dict.fromkeys(tail(r["id"]) for r in resources if tail(r["id"])))[:MAX_RESOURCES]
    where, params = _period(backend, start, end)
    d, cost = backend._dimension, backend._nanos("line_item_unblended_cost")

    def read(part):
        sql = (f"SELECT resource, account, day, CAST(SUM(n) AS VARCHAR) AS nanos FROM (SELECT lower({d('resource')}) AS resource, {d('account')} AS account, "
               f"substr(CAST(line_item_usage_start_date AS VARCHAR), 1, 10) AS day, {cost} AS n FROM {backend._table('cur')} "
               f"WHERE {where} AND regexp_extract(lower({d('resource')}), '[^/:]+$') IN ({', '.join('?' for _ in part)})) x GROUP BY 1, 2, 3 ORDER BY 1, 2, 3 LIMIT {backend.scope.max_rows}")
        return backend._execute("cur", sql, [*params, *map(_literal, part)])[0]

    parts = [names[n:n + 40] for n in range(0, len(names), 40)]
    with ThreadPoolExecutor(4) as pool:
        rows = [r for found in pool.map(read, parts) for r in found] if parts else []
    billed = {}
    for r in rows:
        billed.setdefault((tail(r["resource"]), str(r["account"])), []).append(r)
    out = []
    for r in resources:
        mark, days = MARKS.get(r["kind"]), {}
        for b in billed.get((tail(r["id"]), r["account"]), []):
            if mark and re.search(mark, b["resource"]):
                days[b["day"]] = days.get(b["day"], 0) + int(b["nanos"])
        out.append(days or None)
    return out


def wanted(rules: list[dict]) -> list[dict]:
    """Every resource the policies decided on, once, the non-compliant ones first so that they are priced when the list is long."""
    order = {"non_compliant": 0, "excepted": 1, "compliant": 2}
    seen, out = set(), []
    for item in sorted((i for rule in rules for i in rule.get("resources", []) if i["outcome"] in order), key=lambda i: order[i["outcome"]]):
        key = (item["kind"], item["account"], item["id"])
        if key not in seen and ID.fullmatch(item["id"]) and re.fullmatch(r"\d{12}", str(item["account"])):
            seen.add(key)
            out.append({"kind": item["kind"], "account": item["account"], "id": item["id"]})
    return out


def priced(rules: list[dict], resources: list[dict], found: dict, grouped: bool, money=money) -> dict:
    """The page's figures: the cost of non-compliant resources in all, per policy and per resource, and a line per application."""
    cost = {(r["kind"], r["account"], r["id"]): c for r, c in zip(resources, found["costs"])}

    def place(c):
        return max(sorted(c["groups"]), key=c["groups"].get) if c and grouped else None

    per_rule, outside, apps = {}, {}, {}
    for rule in rules:
        items, total, unpriced, nanos = {}, 0, 0, {}
        for item in rule.get("resources", []):
            key = (item["kind"], item["account"], item["id"])
            c = cost.get(key)
            if grouped and item["outcome"] in ("non_compliant", "compliant", "excepted"):
                line = apps.setdefault(place(c) or NOT_BILLED, {"checks": 0, "compliant": 0, "non_compliant": 0, "excepted": 0, "keys": {}})
                line["checks"] += 1
                line[item["outcome"]] += 1
                if item["outcome"] == "non_compliant" and c:
                    line["keys"][key] = c["nanos"]
            if item["outcome"] not in ("non_compliant", "excepted"):
                continue
            items["|".join((item["account"], item["region"], item["id"]))] = {"display": money(c["nanos"]) if c else None, "application": place(c)}
            if c:
                nanos["|".join((item["account"], item["region"], item["id"]))] = c["nanos"]
            if item["outcome"] == "non_compliant":
                if c:
                    total += c["nanos"]
                    outside[key] = c["nanos"]
                else:
                    unpriced += 1
        per_rule[rule["rule_key"]] = {"nanos": total, "display": money(total), "unpriced": unpriced, "items": items, "item_nanos": nanos}
    lines = [{"name": name, "checks": a["checks"], "compliant": a["compliant"], "non_compliant": a["non_compliant"], "excepted": a["excepted"],
              "percent": round(100 * (a["compliant"] + a["excepted"]) / a["checks"]) if a["checks"] else None,
              "nanos": sum(a["keys"].values()), "display": money(sum(a["keys"].values()))} for name, a in apps.items()]
    lines.sort(key=lambda a: (a["name"] == NOT_BILLED, -a["nanos"], -a["non_compliant"], a["name"]))
    return {"total": {"nanos": sum(outside.values()), "display": money(sum(outside.values())), "resources": len(outside),
                      "unpriced": len({(i["kind"], i["account"], i["id"]) for rule in rules for i in rule.get("resources", []) if i["outcome"] == "non_compliant"}) - len(outside)},
            "rules": per_rule, "applications": lines, "left_out": found.get("left_out", 0)}
