"""Optimize by application: what each application could save.

An application is one value of a business group. The bill says in which group a resource's cost falls, and a recommendation follows
its resource. A recommendation about a whole account or a kind of usage has no resource on the bill: it is listed apart and never
guessed into an application. Each recommendation is in exactly one place, so the applications and the rest add up to the report.
Amounts are whole cents, like the sections of the report.
"""
from __future__ import annotations

import re
from concurrent.futures import ThreadPoolExecutor
from datetime import date
from decimal import ROUND_HALF_EVEN, Decimal

from . import virtual_tags
from .athena import _literal
from .model import CostQuery
from .optimize_sections import _cents

MAX_RESOURCES, CHUNK, LISTED, SHOWN = 1000, 200, 200, 200
ID = re.compile(r"[\w.:/+=@,-]{1,512}")  # a resource ID as the bill writes it; anything else is not one resource


def tail(resource) -> str:
    """The last part of a resource ID: the same for a short ID and for its ARN."""
    found = re.search(r"[^/:]+$", str(resource or "").lower())
    return found[0] if found else ""


def shown(resource: str) -> str:
    """A resource as people know it: its name where the ID has one, and never only the random part at the end."""
    parts = re.split(r"[/:]", str(resource or ""))
    if len(parts) > 2 and re.fullmatch(r"[0-9a-f]{12,}", parts[-1]) and parts[-2] not in ("app", "net", "gwy"):
        return parts[-2]  # a load balancer or target group: the name comes before the random part
    return parts[-1] or str(resource or "")


def ids(rec: dict) -> list[str]:
    """How the bill may write the resource of a recommendation, most exact first."""
    return [v.lower() for v in dict.fromkeys(str(rec.get(k) or "") for k in ("resource_arn", "resource_id", "resource_key")) if ID.fullmatch(v)]


def _usd(nanos: int) -> float:
    return float((Decimal(nanos) / Decimal(10_000_000)).quantize(Decimal(1), ROUND_HALF_EVEN) / 100)


def _source(backend) -> str:
    """The billing table the backend reads: the AWS CUR, or the Azure cost export."""
    return getattr(backend, "source", "cur")


def _table(backend) -> str:
    return backend._table(_source(backend))


def _money(backend) -> str:
    """The cost of one billing line as whole nanos: unblended cost on AWS, the actual cost on Azure."""
    return backend._nanos(backend._cost(CostQuery(start=date(2000, 1, 1), end=date(2000, 1, 2), group_by=None, credits="exclude")))


def _period(backend, start: date, end: date):
    return backend._where(CostQuery(start=start, end=end, group_by=None, credits="exclude"))


def athena_places(backend, definition: dict, recs: list[dict], start: date, end: date) -> dict:
    """The group each recommended resource is billed in: {"by_id", "by_tail": name -> {group: nanos}, "left_out"}."""
    definition = virtual_tags.validate(definition)
    wanted = list(dict.fromkeys(tail(i) for r in recs for i in ids(r)[:1] if tail(i)))
    asked, left_out = wanted[:MAX_RESOURCES], max(0, len(wanted) - MAX_RESOURCES)
    where, params = _period(backend, start, end)
    d, money, table = backend._dimension, _money(backend), _table(backend)
    group = virtual_tags.case(definition, d)

    def read(part):
        sql = (f"SELECT resource, grp, CAST(SUM(n) AS VARCHAR) AS nanos FROM (SELECT lower({d('resource')}) AS resource, {group} AS grp, {money} AS n "
               f"FROM {table} WHERE {where} AND regexp_extract(lower({d('resource')}), '[^/:]+$') IN ({', '.join('?' for _ in part)})) x "
               f"GROUP BY 1, 2 ORDER BY SUM(n) DESC, 1, 2 LIMIT {backend.scope.max_rows}")
        return backend._execute(_source(backend), sql, [*params, *map(_literal, part)])[0]

    parts = [asked[n:n + CHUNK] for n in range(0, len(asked), CHUNK)]
    with ThreadPoolExecutor(4) as pool:
        rows = [r for found in pool.map(read, parts) for r in found]
    by_id, by_tail = {}, {}
    for r in rows:
        for held, key in ((by_id, r["resource"]), (by_tail, tail(r["resource"]))):
            groups = held.setdefault(key, {})
            groups[r["grp"]] = groups.get(r["grp"], 0) + int(r["nanos"])
    return {"by_id": by_id, "by_tail": by_tail, "left_out": left_out}


def place(rec: dict, found: dict) -> str | None:
    """The application of one recommendation, or None when the bill does not show its resource."""
    names = ids(rec)
    groups = next((found["by_id"][i] for i in names if i in found["by_id"]), None) or next((found["by_tail"][tail(i)] for i in names if tail(i) in found["by_tail"]), None)
    return max(sorted(groups), key=groups.get) if groups else None


def athena_resources(backend, definition: dict, value: str, start: date, end: date) -> dict:
    """What the application is made of: its resources that cost the most, each with its service."""
    definition = virtual_tags.validate(definition)
    where, params = _period(backend, start, end)
    d, limit = backend._dimension, min(LISTED, backend.scope.max_rows - 1)
    sql = (f"SELECT resource, service, CAST(SUM(n) AS VARCHAR) AS nanos FROM (SELECT {d('resource')} AS resource, {d('service')} AS service, "
           f"{virtual_tags.case(definition, d)} AS grp, {_money(backend)} AS n FROM {_table(backend)} "
           f"WHERE {where} AND coalesce({d('resource')}, '') <> '') x WHERE grp = ? GROUP BY 1, 2 HAVING SUM(n) > 0 ORDER BY SUM(n) DESC, 1 LIMIT {limit + 1}")
    rows, _ = backend._execute(_source(backend), sql, [*params, _literal(value)])
    return {"resources": [{"resource": r["resource"], "service": r["service"] or "", "nanos": int(r["nanos"])} for r in rows[:limit]], "more": len(rows) > limit}


def _costs(definition: dict, preview: dict) -> dict:
    cost = {v: 0 for v in virtual_tags.values(definition)}
    for rule, row in zip(definition["rules"], preview["rules"]):
        cost[rule["value"]] += row["nanos"]
    cost[definition["default"]] += preview["rest"]
    return cost


def _saving(recs: list[dict]) -> int:
    return sum(_cents(r.get("monthly_savings_usd")) for r in recs if r.get("counted") and r.get("kind", "resource") == "resource")


def _order(recs: list[dict]) -> list[dict]:
    return sorted(recs, key=lambda r: (not r.get("counted"), -(r.get("monthly_savings_usd") or 0), -(r.get("current_monthly_cost_usd") or 0), r["id"]))


def _row(name: str, recs: list[dict], nanos: int | None, rest: bool) -> dict:
    return {"name": name, "rest": rest, "monthly_cost_usd": None if nanos is None else _usd(nanos), "potential_monthly_savings_usd": _saving(recs) / 100,
            "recommendation_count": len(recs), "resources_with_recommendations": len({(ids(r) or [r["id"]])[0] for r in recs})}


def split(report: dict, definition: dict, preview: dict, found: dict) -> dict:
    """Every recommendation in one place: an application, or apart."""
    cost = _costs(definition, preview)
    held, apart = {v: [] for v in cost}, []
    for r in report["recommendations"]:
        where = place(r, found) if r.get("kind", "resource") == "resource" else None
        (held[where] if where in held else apart).append(r)
    return {"cost": cost, "held": held, "apart": apart}


def applications(report: dict, definition: dict, preview: dict, found: dict) -> dict:
    """The applications, the one that could save the most first; what belongs to none of them comes last."""
    parts = split(report, definition, preview, found)
    rows = [_row(v, parts["held"][v], parts["cost"][v], v == definition["default"]) for v in parts["cost"]]
    rows = [r for r in rows if r["monthly_cost_usd"] or r["recommendation_count"]]
    rows.sort(key=lambda r: (r["rest"], -r["potential_monthly_savings_usd"], -(r["monthly_cost_usd"] or 0), r["name"]))
    return {"applications": rows, "apart": _row("", parts["apart"], None, False), "left_out": found["left_out"]}


def application(report: dict, definition: dict, preview: dict, found: dict, value: str | None, resources: dict | None = None) -> dict:
    """One application: its saving, its recommendations and what it is made of. value None is what belongs to no application."""
    parts = split(report, definition, preview, found)
    if value is not None and value not in parts["held"]:
        raise ValueError("unknown application")
    recs = _order(parts["apart"] if value is None else parts["held"][value])
    by_resource = {}
    for r in recs:
        for name in {tail(i) for i in ids(r)}:
            by_resource.setdefault(name, []).append(r)
    listed = []
    for x in (resources or {}).get("resources", []):
        mine = by_resource.get(tail(x["resource"]), [])
        listed.append({"resource": x["resource"], "name": shown(x["resource"]), "service": x["service"], "monthly_cost_usd": _usd(x["nanos"]),
                       "recommendation_count": len(mine), "potential_monthly_savings_usd": _saving(mine) / 100})
    row = _row(value or "", recs, None if value is None else parts["cost"][value], value == definition["default"])
    return {"application": row, "recommendations": recs[:SHOWN], "total_recommendations": len(recs), "resources": listed, "more_resources": bool((resources or {}).get("more"))}
