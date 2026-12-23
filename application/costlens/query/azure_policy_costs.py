"""What the resources of Azure policies cost, from the Azure cost export (the Azure side of policy_costs).

A resource is looked up by its full Azure ID, in lower case, for the last 30 days, in the bill's currency. A resource the export does not
name in that period has no cost here: not billed, never zero by guess. Amounts are whole nanos of the bill's currency.
"""
from __future__ import annotations

from datetime import date

from . import virtual_tags
from .athena import _literal
from .model import CostQuery

MAX_RESOURCES, CHUNK = 1000, 200


def money(nanos: int, currency: str) -> str:
    from ..clouds import symbol
    return f"{'-' if nanos < 0 else ''}{symbol(currency)}{abs(nanos) / 1e9:,.2f}"


def wanted(rules: list[dict]) -> list[dict]:
    """Every Azure resource the policies decided on, once, the non-compliant ones first (policy_costs.wanted)."""
    order = {"non_compliant": 0, "excepted": 1, "compliant": 2}
    seen, out = set(), []
    for item in sorted((i for rule in rules for i in rule.get("resources", []) if i["outcome"] in order), key=lambda i: order[i["outcome"]]):
        key = (item["kind"], item["account"], item["id"])
        if key not in seen and str(item["id"]).startswith("/subscriptions/"):
            seen.add(key)
            out.append({"kind": item["kind"], "account": item["account"], "id": item["id"]})
    return out


def _where(backend, start: date, end: date):
    where, params = backend._where(CostQuery(start=start, end=end, group_by=None))
    return f"{where} AND currency = ?", [*params, _literal(backend.currency)]


def costs(backend, resources: list[dict], start: date, end: date, definition: dict | None = None) -> dict:
    """{"costs": [{"nanos", "groups": {application: nanos}} or None, one per resource], "left_out"} (policy_costs.athena_costs)."""
    definition = virtual_tags.validate(definition) if definition else None
    ids = list(dict.fromkeys(str(r["id"]).lower() for r in resources))
    asked, left = ids[:MAX_RESOURCES], set(ids[MAX_RESOURCES:])
    where, params = _where(backend, start, end)
    d = backend._dimension
    group = virtual_tags.case(definition, d) if definition else "''"
    rows = []
    for n in range(0, len(asked), CHUNK):
        part = asked[n:n + CHUNK]
        sql = (f"SELECT resource, grp, CAST(SUM(n) AS VARCHAR) AS nanos FROM (SELECT lower({d('resource')}) AS resource, {group} AS grp, {backend._nanos('cost')} AS n "
               f"FROM {backend._table('azure')} WHERE {where} AND lower({d('resource')}) IN ({', '.join('?' for _ in part)})) x GROUP BY 1, 2")
        rows += backend._execute("azure", sql, [*params, *map(_literal, part)])[0]
    billed: dict = {}
    for r in rows:
        billed.setdefault(r["resource"], {})[r["grp"]] = billed.get(r["resource"], {}).get(r["grp"], 0) + int(r["nanos"].split(".")[0])
    out = []
    for r in resources:
        groups = billed.get(str(r["id"]).lower())
        out.append(None if str(r["id"]).lower() in left or not groups else {"nanos": sum(groups.values()), "groups": groups})
    return {"costs": out, "left_out": sum(1 for r in resources if str(r["id"]).lower() in left)}


def days(backend, resources: list[dict], start: date, end: date) -> list[dict | None]:
    """The cost of each resource day by day: [{day: nanos} or None], for what a fix was worth (policy_costs.athena_days)."""
    ids = list(dict.fromkeys(str(r["id"]).lower() for r in resources))[:MAX_RESOURCES]
    where, params = _where(backend, start, end)
    d = backend._dimension
    rows = []
    for n in range(0, len(ids), 40):
        part = ids[n:n + 40]
        sql = (f"SELECT resource, day, CAST(SUM(n) AS VARCHAR) AS nanos FROM (SELECT lower({d('resource')}) AS resource, substr(day, 1, 10) AS day, {backend._nanos('cost')} AS n "
               f"FROM {backend._table('azure')} WHERE {where} AND lower({d('resource')}) IN ({', '.join('?' for _ in part)})) x GROUP BY 1, 2")
        rows += backend._execute("azure", sql, [*params, *map(_literal, part)])[0]
    found: dict = {}
    for r in rows:
        found.setdefault(r["resource"], {})[r["day"]] = int(r["nanos"].split(".")[0])
    return [found.get(str(r["id"]).lower()) or None for r in resources]
