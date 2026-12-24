"""What-if for Azure: what is still running, from the Azure cost export, in the shape whatif.assess reads.

The export is daily, not hourly. As with CostLens's local data (whatif.local_facts), each day's cost is spread evenly over its 24
hours, so the AWS rules for "still running" and "a month of it" apply unchanged: a line charged on at least 80% of its days runs all
the time and has stopped once a whole day passes without it; anything else gets 3 days. Azure adds a day's cost a day or so later,
so "the latest day" is the day before the newest one in the export: a resource is not called stopped because today is not in yet.

A line is one resource (or, without one, one meter) of one service in one subscription: resource = resource ID, usage_type = meter,
operation = meter subcategory, region = location, account = subscription. Amounts are in the bill's currency, in nano-units.
Read only. Nothing is changed in Azure.
"""
from __future__ import annotations

from datetime import date
from decimal import Decimal

from . import sections
from .athena import _literal
from .whatif import DAYS, ENDED, HOURS_IN_MONTH, PAGE, REST, WORD, _query

# How one cloud's daily export is read: its table, the expression for each what-if column, the cost, and the columns a search looks in.
# Google Cloud's (query/gcp_whatif) uses the same queries with its own.
AZURE = {"table": "azure", "resource": "coalesce(resource_id, '')", "service": "coalesce(nullif(service, ''), '(no service)')", "usage_type": "coalesce(meter, '')",
         "operation": "coalesce(service_detail, '')", "region": "lower(coalesce(location, ''))", "account": "subscription_id", "cost": "cost",
         "find": ("coalesce(resource_id, '')", "coalesce(meter, '')", "coalesce(resource_group, '')"), "name": "Azure"}


def _base(backend, filters: dict, today: date, narrow: str = "", shape: dict = AZURE) -> tuple[str, list]:
    """Common table expressions d (each line's cost per day), e (the latest complete day) and k (each line: cost, first and last day)."""
    where, params = backend._where(_query(filters, today))
    whole, whole_params = backend._where(_query({}, today))
    n = backend._nanos(shape["cost"])
    t = backend._table(shape["table"])
    currency = _literal(backend.currency)
    keys = "resource, service, usage_type, operation, region, account"
    return (f"d AS (SELECT {shape['resource']} AS resource, {shape['service']} AS service, {shape['usage_type']} AS usage_type, "
            f"{shape['operation']} AS operation, {shape['region']} AS region, {shape['account']} AS account, substr(day, 1, 10) AS day, SUM({n}) AS n "
            f"FROM {t} WHERE {where} AND currency = {currency}{narrow} GROUP BY 1, 2, 3, 4, 5, 6, 7), "
            f"e AS (SELECT CASE WHEN max(substr(day, 1, 10)) > min(substr(day, 1, 10)) THEN substr(CAST(date_add('day', -1, date(max(substr(day, 1, 10)))) AS VARCHAR), 1, 10) "
            f"ELSE max(substr(day, 1, 10)) END AS latest FROM {t} WHERE {whole} AND currency = {currency}), "
            f"k AS (SELECT {keys}, SUM(n) AS nanos, min(day) AS first, max(day) AS last, count(DISTINCT day) AS days FROM d GROUP BY {keys} HAVING SUM(n) > 0)"), [*params, *whole_params]


def _running() -> tuple[str, str]:
    """(is a line still running, its hours to divide by): whatif.measure on whole days, over k CROSS JOIN e."""
    ran = "(date_diff('day', date(first), date(last)) + 1)"
    steady = f"(days * 10 >= {ran} * 8)"
    return (f"(date_diff('day', date(last), date(latest)) <= CASE WHEN {steady} THEN 0 ELSE 3 END)",
            f"CASE WHEN {steady} THEN {ran} * 24 ELSE greatest((date_diff('day', date(first), date(latest)) + 1) * 24, 24) END")


def _narrow(section: str, part: str, find: str, shape: dict = AZURE) -> str:
    if not all(isinstance(v, str) for v in (section, part, find)) or section and section not in sections.SECTIONS or (part or find) and not section or find and not sections.FIND.fullmatch(find):
        raise ValueError("invalid section")
    narrow = sections.narrow(section, part, sections.sql(shape["service"], shape["usage_type"], shape["resource"]))
    if find:
        narrow += " AND (" + " OR ".join(f"strpos(lower({t}), {_literal(find)}) > 0" for t in shape["find"]) + ")"
    return narrow


def _monthly(n: str) -> str:
    running, span = _running()
    return f"CAST(round(CAST({n} AS DECIMAL(28,0)) * {HOURS_IN_MONTH} / {span}) AS DECIMAL(38,0))"


def athena_sections(backend, today: date, account: str = "", shape: dict = AZURE) -> dict:
    """What each group of each section costs a month if it goes on like this."""
    base, params = _base(backend, {"account": [account]} if account else {}, today, shape=shape)
    running, _ = _running()
    item = "concat(account, '|', service, '|', CASE WHEN resource = '' THEN concat('use:', usage_type) ELSE resource END)"
    rows, evidence = backend._execute(shape["table"], f"WITH {base}, l AS (SELECT {sections.sql('service', 'usage_type', 'resource')} AS place, {item} AS item, "
                                      f"{_monthly('nanos')} AS monthly FROM k CROSS JOIN e WHERE {running}) "
                                      f"SELECT (SELECT latest FROM e) AS latest, place, count(DISTINCT item) AS items, CAST(SUM(monthly) AS VARCHAR) AS now "
                                      f"FROM l GROUP BY place ORDER BY SUM(monthly) DESC LIMIT {backend.scope.max_rows}", params)
    latest = rows[0]["latest"] if rows else _latest(backend, today, shape)
    return {"rows": [{"place": r["place"], "items": int(r["items"]), "now": int(Decimal(r["now"]))} for r in rows if r.get("place")],
            "latest": latest + " 23" if latest else None, "evidence": [evidence], "currency": backend.currency}


def _latest(backend, today: date, shape: dict = AZURE) -> str | None:
    base, params = _base(backend, {}, today, shape=shape)
    rows, _ = backend._execute(shape["table"], f"WITH {base} SELECT latest FROM e", params)
    return rows[0]["latest"] if rows else None


def athena_facts(backend, filters: dict, words: list[str], topic: str, today: date, section: str = "", part: str = "", find: str = "", page: int = 1,
                 shape: dict = AZURE) -> dict:
    """Each line's cost, first and last day, and cost per day of the week. Running items first, page by page; items named in the
    question come first. The first page also has the rest of the running items added together, and the items that stopped last."""
    if not isinstance(words, list) or len(words) > 8 or not all(isinstance(w, str) and WORD.fullmatch(w) for w in words):
        raise ValueError("invalid names")
    if topic:
        raise ValueError(f"Naming a kind of cost is not available for {shape['name']} yet. Open a section instead.")
    if isinstance(page, bool) or not isinstance(page, int) or not 1 <= page <= 1000:
        raise ValueError("invalid page")
    base, params = _base(backend, filters, today, _narrow(section, part, find, shape), shape)
    running, _ = _running()
    keys = "resource, service, usage_type, operation, region, account"
    item = "account, service, CASE WHEN resource = '' THEN usage_type ELSE resource END"
    named = " OR ".join(f"strpos(lower(resource), {_literal(w)}) > 0" for w in words) or "false"
    low = (page - 1) * PAGE
    on_page = f"(u.live AND u.place > {low} AND u.place <= {low + PAGE}" + (f" OR NOT u.live AND u.place <= {ENDED})" if page == 1 else ")")
    rest = f"u.live AND u.running AND u.place > {PAGE}" if page == 1 else "false"
    own = lambda column, other: f"CASE WHEN {on_page} THEN u.{column} ELSE {_literal(other)} END AS {column}"
    sql = (f"WITH {base}, "
           f"t AS (SELECT k.*, {running} AS running, {_monthly('nanos')} AS monthly FROM k CROSS JOIN e), "
           f"i AS (SELECT *, SUM(nanos) OVER (PARTITION BY {item}) AS total, max(CASE WHEN running THEN 1 ELSE 0 END) OVER (PARTITION BY {item}) = 1 AS live FROM t), "
           f"u AS (SELECT *, dense_rank() OVER (PARTITION BY live ORDER BY ({named}) DESC, total DESC, {item}) AS place FROM i), "
           f"m AS (SELECT (SELECT latest FROM e) AS latest, (SELECT count(*) FROM d) AS seen, "
           f"(SELECT coalesce(max(place), 0) FROM u WHERE live) AS running_items, (SELECT coalesce(max(place), 0) FROM u WHERE NOT live) AS ended_items), "
           f"p AS (SELECT {', '.join(f'u.{k}' for k in keys.split(', '))} FROM u WHERE {on_page}), "
           f"w AS (SELECT {', '.join(f'd.{k}' for k in keys.split(', '))}, day_of_week(date(d.day)) AS dow, SUM(d.n) AS n FROM d JOIN p ON "
           + " AND ".join(f"d.{k} = p.{k}" for k in keys.split(", ")) + f" GROUP BY {', '.join(f'd.{k}' for k in keys.split(', '))}, day_of_week(date(d.day))), "
           f"l AS (SELECT {keys}, array_join(array_agg(concat(CAST(dow AS VARCHAR), ':', CAST(n AS VARCHAR))), ',') AS week FROM w GROUP BY {keys}), "
           f"c AS (SELECT account, service, CAST(SUM(monthly) AS VARCHAR) AS monthly FROM u WHERE {rest} GROUP BY 1, 2), "
           f"o AS (SELECT u.resource, u.service, u.usage_type, u.operation, u.region, u.account, CAST(u.nanos AS VARCHAR) AS nanos, u.first, u.last, u.days, l.week, "
           f"CAST(NULL AS VARCHAR) AS monthly FROM u JOIN l ON " + " AND ".join(f"u.{k} = l.{k}" for k in keys.split(", ")) + f" WHERE {on_page} "
           f"UNION ALL SELECT {_literal(REST)}, c.service, '', '', '', c.account, '0', NULL, NULL, 0, NULL, c.monthly FROM c) "
           f"SELECT m.latest, m.seen, m.running_items, m.ended_items, o.* FROM m LEFT JOIN o ON true LIMIT {backend.scope.max_rows + 1}")
    rows, evidence = backend._execute(shape["table"], sql, params)
    latest = rows[0]["latest"] if rows else None
    lines = []
    for r in rows:
        if not r.get("service"):
            continue
        if r["resource"] == REST:  # the rest of the running items of a service, added together; each was measured by itself
            lines.append({"resource": REST, "service": r["service"], "usage_type": "", "operation": "", "region": "", "account": r["account"], "covered": False,
                          "nanos": int(Decimal(r["monthly"])), "first": latest + " 00", "last": latest + " 23", "hours": 24, "monthly": int(Decimal(r["monthly"])), "week": []})
            continue
        week = {}
        for part in (r["week"] or "").split(","):
            if not part:
                continue
            dow, n = (int(Decimal(v)) for v in part.split(":"))
            for h in range(24):  # a day's cost, spread evenly over its hours
                week[(dow - 1) * 24 + h] = week.get((dow - 1) * 24 + h, 0) + n // 24 + (h < n % 24)
        lines.append({**{k: r[k] or "" for k in ("resource", "service", "usage_type", "operation", "region", "account")}, "covered": False,
                      "nanos": int(Decimal(r["nanos"])), "first": r["first"] + " 00", "last": r["last"] + " 23", "hours": int(r["days"]) * 24, "week": [list(p) for p in week.items()]})
    count = lambda name: int(rows[0].get(name) or 0) if rows else 0
    return {"lines": lines, "latest": latest + " 23" if latest else None, "seen": count("seen"), "running_items": count("running_items"), "ended_items": count("ended_items"),
            "evidence": [evidence], "currency": backend.currency, "days": DAYS}
