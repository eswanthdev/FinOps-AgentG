"""Business groups, called virtual tags in the code: groupings made of ordered rules, applied to the bill when a query runs.

The first rule that matches a line gives it its value; everything else gets the default, so each line has exactly one value and
totals never change. Rules hold fixed fields, fixed comparisons and plain text. Nothing a person types becomes SQL: text is only
ever a quoted literal, and there are no regular expressions.
"""
from __future__ import annotations

import json
import re
from contextvars import ContextVar
from datetime import date

from .model import CostQuery, QueryError

CURRENT: ContextVar[dict] = ContextVar("costlens_virtual_tags", default={})  # key -> definition, for the request being answered
MAX_TAGS, MAX_RULES, MAX_CONDITIONS, MAX_VALUES, MAX_CHARS = 20, 50, 5, 20, 60_000
MAX_RESOURCE_VALUES = 300  # a list of resource IDs: what belongs to a group when nothing on the bill says so
DEFAULT = "Unallocated"
FIELDS = {"account": "Account ID", "service": "Service code", "region": "Region", "usage_type": "Usage type", "operation": "Operation",
          "line_item_type": "Charge type", "resource": "Resource ID", "caller": "AI caller"}
# The same fields in an Azure bill (they keep their query names: account is the subscription, region the location).
AZURE_FIELDS = {"account": "Subscription ID", "service": "Service", "region": "Location", "resource_group": "Resource group",
                "usage_type": "Meter", "operation": "Meter subcategory", "line_item_type": "Charge type", "resource": "Resource ID"}
# ...and in a Google Cloud bill (account is the project, usage_type the SKU, operation the pricing model).
GCP_FIELDS = {"account": "Project ID", "service": "Service", "region": "Location", "usage_type": "SKU", "operation": "Pricing model",
              "line_item_type": "Cost type", "resource": "Resource ID"}
OPERATORS = {"is": "is", "starts": "starts with", "ends": "ends with", "contains": "contains", "empty": "is empty"}


def fields() -> dict:
    from ..clouds import current
    return {"azure": AZURE_FIELDS, "gcp": GCP_FIELDS}.get(current(), FIELDS)


def literal(text: str) -> str:
    return "'" + text.replace("'", "''") + "'"


def _text(value, what: str, limit: int = 128) -> str:
    if not isinstance(value, str) or not 0 < len(value.strip()) <= limit or re.search(r"[\x00-\x1f\x7f]", value):
        raise QueryError(f"{what} must be plain text of 1 to {limit} characters.")
    return value.strip()


def key_for(name: str) -> str:
    key = re.sub(r"[^a-z0-9]+", "_", _text(name, "The name", 40).lower()).strip("_")
    if not key:
        raise QueryError("Use letters or numbers in the name.")
    return key


def validate(raw) -> dict:
    """A definition with only the known parts, or a QueryError that says what to change."""
    if not isinstance(raw, dict) or not isinstance(raw.get("rules"), list) or not 1 <= len(raw["rules"]) <= MAX_RULES:
        raise QueryError(f"Add 1 to {MAX_RULES} rules.")
    rules = []
    for number, rule in enumerate(raw["rules"], 1):
        if not isinstance(rule, dict) or not isinstance(rule.get("when"), list) or not 1 <= len(rule["when"]) <= MAX_CONDITIONS:
            raise QueryError(f"Rule {number} needs 1 to {MAX_CONDITIONS} conditions.")
        when = []
        for c in rule["when"]:
            field, op, typed = (c.get("field"), c.get("op"), c.get("values") or []) if isinstance(c, dict) else (None, None, [])
            if not isinstance(field, str) or not isinstance(op, str) or field not in fields() and not re.fullmatch(r"tag:[A-Za-z0-9_:/.-]{1,128}", field) or op not in OPERATORS:
                raise QueryError(f"Rule {number} has an unknown field or comparison.")
            if op == "empty":
                typed = []
            elif not isinstance(typed, list) or not 1 <= len(typed) <= (MAX_RESOURCE_VALUES if (field, op) == ("resource", "is") else MAX_VALUES):
                raise QueryError(f"Rule {number}: give 1 to {MAX_VALUES} values to compare with, or up to {MAX_RESOURCE_VALUES} resource IDs.")
            when.append({"field": field, "op": op, "values": [_text(v, f"Rule {number}: each value", 256) for v in typed]})
        rules.append({"value": _text(rule.get("value"), f"Rule {number}: the group name"), "when": when})
    found = {"default": _text(raw.get("default") or DEFAULT, "The name for everything else"), "rules": rules}
    if any(v.lower() in ("other", "(untagged)") for v in values(found)):
        raise QueryError("Use another name than Other: charts use it for small groups they add together.")
    if len(json.dumps(found)) > MAX_CHARS:
        raise QueryError("These rules are too long. Use fewer values, or a 'starts with' comparison.")
    return found


def values(definition: dict) -> list[str]:
    return list(dict.fromkeys([*(r["value"] for r in definition["rules"]), definition["default"]]))


def condition(c: dict, column, sqlite: bool = False) -> str:
    """One comparison. Upper and lower case are the same."""
    x = f"lower(coalesce({column(c['field'])}, ''))"
    if c["op"] == "empty":
        return f"{x} = ''"
    texts = [literal(v.lower()) for v in c["values"]]
    find = "instr" if sqlite else "strpos"
    if c["op"] == "is":
        return f"{x} IN ({', '.join(texts)})"
    if c["op"] == "ends":
        tests = [f"substr({x}, -length({t})) = {t}" for t in texts]
    else:
        tests = [f"{find}({x}, {t}) {'= 1' if c['op'] == 'starts' else '> 0'}" for t in texts]
    return "(" + " OR ".join(tests) + ")"


def _rule(rule: dict, column, sqlite: bool) -> str:
    return " AND ".join(condition(c, column, sqlite) for c in rule["when"])


def case(definition: dict, column, sqlite: bool = False) -> str:
    """SQL that names the group of one line."""
    whens = " ".join(f"WHEN {_rule(r, column, sqlite)} THEN {literal(r['value'])}" for r in definition["rules"])
    return f"(CASE {whens} ELSE {literal(definition['default'])} END)"


def wanted(query: CostQuery, known: dict) -> dict:
    """The definitions a query uses."""
    keys = [d[5:] for d in (query.group_by or "", *query.filters) if d.startswith("vtag:")]
    if any(k not in known for k in keys):
        raise QueryError("This business group no longer exists.")
    return {k: known[k] for k in keys}


def _preview_sql(definition: dict, column, money: str, source: str, where: str, sqlite: bool) -> str:
    rules = [_rule(r, column, sqlite) for r in definition["rules"]]
    flags = ", ".join(f"CASE WHEN {r} THEN 1 ELSE 0 END AS m{n}" for n, r in enumerate(rules, 1))
    first = "CASE " + " ".join(f"WHEN m{n} = 1 THEN {n}" for n in range(1, len(rules) + 1)) + " ELSE 0 END"
    total = lambda test: f"CAST(coalesce(SUM(CASE WHEN {test} THEN n ELSE 0 END), 0) AS {'TEXT' if sqlite else 'VARCHAR'})"
    sums = ", ".join(f"{total(f'f = {n}')} AS r{n}, {total(f'm{n} = 1')} AS a{n}" for n in range(1, len(rules) + 1))
    return (f"SELECT {total('1 = 1')} AS total, {total('f = 0')} AS rest, {sums} FROM (SELECT *, {first} AS f FROM "
            f"(SELECT {money} AS n, {flags} FROM {source} WHERE {where}) x) y")


def _preview(definition: dict, row: dict) -> dict:
    total, rest = int(row["total"]), int(row["rest"])
    rules = [{"value": r["value"], "nanos": int(row[f"r{n}"]), "earlier": int(row[f"a{n}"]) - int(row[f"r{n}"])} for n, r in enumerate(definition["rules"], 1)]
    return {"total": total, "rest": rest, "rules": rules, "adds_up": rest + sum(r["nanos"] for r in rules) == total}


def athena_preview(backend, definition: dict, start: date, end: date) -> dict:
    definition = validate(definition)
    q = CostQuery(start=start, end=end, group_by=None, credits="exclude")
    where, params = backend._where(q)
    rows, _ = backend._execute(backend.source, _preview_sql(definition, backend._dimension, backend._nanos(backend._cost(q)), backend._table(backend.source), where, False), params)
    return _preview(definition, rows[0])


def local_column(field: str) -> str:
    from .model import DIMENSIONS
    return f"json_extract(resource_tags, {literal('$.' + json.dumps(field[4:]))})" if field.startswith("tag:") else DIMENSIONS[field]


def local_preview(conn, definition: dict, start: date, end: date) -> dict:
    from . import engine
    where, params = engine._where(CostQuery(start=start, end=end, group_by=None, credits="exclude"), start, end)
    return _preview(definition, conn.execute(_preview_sql(definition, local_column, "unblended_nanos", "line_items", where, True), params).fetchone())


# ------------------------------------------------------------------ storage
# AWS and Azure keep their own business groups; the ones made in the Azure workspace are named in cloud_items.
def load(conn) -> dict:
    from ..clouds import keep
    rows = keep(conn, "vtag", conn.execute("SELECT key, spec_json FROM virtual_tags ORDER BY key").fetchall(), key="key")
    return {r["key"]: json.loads(r["spec_json"]) for r in rows}


def listing(conn) -> list[dict]:
    from ..clouds import keep
    rows = keep(conn, "vtag", conn.execute("SELECT * FROM virtual_tags ORDER BY key").fetchall(), key="key")
    return [{"key": r["key"], "version": r["version"], "updated_at": r["updated_at"], "values": values(json.loads(r["spec_json"])), **json.loads(r["spec_json"])}
            for r in rows]


def save(conn, user: str, name: str, raw, now: str, replace: bool) -> dict:
    """Every version is kept, so a change can be traced and undone."""
    from ..clouds import current, mark, owner
    key, definition = key_for(name), validate(raw)
    row = conn.execute("SELECT version FROM virtual_tags WHERE key=?", (key,)).fetchone()
    if row and owner(conn, "vtag", key) != current():
        other = {"aws": "AWS", "azure": "Azure", "gcp": "Google Cloud"}[owner(conn, "vtag", key)]
        raise QueryError(f"The {other} workspace already has a business group called {key}. Choose another name.")
    if row and not replace:
        raise QueryError(f"There is already a business group called {key}. Open it to change it, or choose another name.")
    if not row and conn.execute("SELECT count(*) FROM virtual_tags").fetchone()[0] >= MAX_TAGS:
        raise QueryError(f"There can be {MAX_TAGS} business groups. Remove one first.")
    last = conn.execute("SELECT max(version) FROM virtual_tag_versions WHERE key=?", (key,)).fetchone()[0] or 0
    spec = json.dumps(definition)
    conn.execute("INSERT INTO virtual_tag_versions(key, version, spec_json, updated_by, updated_at) VALUES (?,?,?,?,?)", (key, last + 1, spec, user, now))
    conn.execute("INSERT INTO virtual_tags(key, spec_json, version, updated_by, updated_at) VALUES (?,?,?,?,?) ON CONFLICT(key) DO UPDATE SET "
                 "spec_json=excluded.spec_json, version=excluded.version, updated_by=excluded.updated_by, updated_at=excluded.updated_at", (key, spec, last + 1, user, now))
    mark(conn, "vtag", key)
    return {"key": key, "version": last + 1}


def remove(conn, key: str) -> None:
    used = [r["title"] for r in conn.execute("SELECT title, spec_json FROM dashboards") if f'"vtag:{key}"' in r["spec_json"]]
    if used:
        raise QueryError(f"{len(used)} saved dashboard{'s use' if len(used) > 1 else ' uses'} this business group. Remove {'them' if len(used) > 1 else 'it'} first.")
    from ..clouds import current, forget, owner
    if owner(conn, "vtag", key) != current() or conn.execute("DELETE FROM virtual_tags WHERE key=?", (key,)).rowcount == 0:
        raise QueryError("This business group no longer exists.")
    forget(conn, "vtag", key)
