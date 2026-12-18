"""Azure costs: what the Azure subscription costs, by day, service, resource group, Region and resource.

The rows come from the Azure cost export, copied into the lake by ingest/azure_export.py, and are read through the same scoped
Athena backend as the AWS bill: fixed SQL, fixed table, no model-written queries. Amounts stay in the billing currency (often
INR) as integer nano-units and are rounded half-even only for display. Nothing from AWS is read or mixed in. Missing evidence
is said, not guessed: a period with no rows reports that, and the newest day is marked as possibly incomplete.
"""
from __future__ import annotations

import calendar
import re
from concurrent.futures import ThreadPoolExecutor
from datetime import date, timedelta
from decimal import ROUND_HALF_EVEN, Decimal

from ..money import nanos_to_cents_str, pct_change, share_pct

PERIODS = {"mtd": "This month", "last_month": "Last month", "30d": "Last 30 days", "90d": "Last 90 days"}
DIMENSIONS = {  # key -> (label, SQL over the canonical columns)
    "service": ("Service", "service"),
    "resource_group": ("Resource group", "resource_group"),
    "location": ("Region", "location"),
    "subscription": ("Subscription", "coalesce(nullif(subscription_name, ''), subscription_id)"),
    "resource": ("Resource", "resource_name"),
    "charge_type": ("Charge type", "charge_type"),
}
TOP_SERVICES, TOP_GROUPS, TOP_SHOWN, TOP_RESOURCES = 6, 50, 10, 25
SYMBOLS = {"INR": "₹", "USD": "$", "EUR": "€", "GBP": "£", "JPY": "¥", "AUD": "A$", "CAD": "C$", "SGD": "S$"}
NONE = "(none)"


def check_period(period) -> str:
    if period not in PERIODS:
        raise ValueError("period must be one of " + ", ".join(PERIODS))
    return period


def windows(period: str, today: date) -> dict:
    """The chosen window and the one it is compared with. Ends are exclusive."""
    check_period(period)
    first = today.replace(day=1)
    if period == "mtd":
        start, end = first, today + timedelta(days=1)
        before = (first - timedelta(days=1)).replace(day=1)
        days = (end - start).days
        last_day = calendar.monthrange(before.year, before.month)[1]
        return {"start": start, "end": end, "compare_start": before,
                "compare_end": before + timedelta(days=min(days, last_day)), "compare_label": "the same days last month"}
    if period == "last_month":
        start = (first - timedelta(days=1)).replace(day=1)
        before = (start - timedelta(days=1)).replace(day=1)
        return {"start": start, "end": first, "compare_start": before, "compare_end": start, "compare_label": "the month before"}
    length = 30 if period == "30d" else 90
    end = today + timedelta(days=1)
    start = end - timedelta(days=length)
    return {"start": start, "end": end, "compare_start": start - timedelta(days=length), "compare_end": start,
            "compare_label": f"the {length} days before"}


# ------------------------------------------------------------------ Athena
def athena_facts(backend, period: str, today: date) -> dict:
    """The sums behind the page, as exact integer text. Every query reads only the azure table in its fixed scope."""
    if "azure" not in backend.scope.tables:
        return {"connected": False}
    w = windows(period, today)
    table, n = backend._table("azure"), backend._nanos("cost")
    span = f"day >= '{w['compare_start'].isoformat()}' AND day < '{w['end'].isoformat()}'"
    now = f"day >= '{w['start'].isoformat()}'"
    run = lambda sql: backend._execute("azure", sql, [])  # noqa: E731

    rows, evidence = run(f"SELECT currency, max(CASE WHEN {now} THEN day END) AS through, CAST(SUM(CASE WHEN {now} THEN {n} ELSE 0 END) AS VARCHAR) AS cur, "
                         f"CAST(SUM(CASE WHEN {now} THEN 0 ELSE {n} END) AS VARCHAR) AS prev, count(*) AS lines "
                         f"FROM {table} WHERE {span} GROUP BY 1 ORDER BY SUM({n}) DESC")
    if not rows:
        return {"connected": True, "currencies": [], "evidence": [evidence]}
    currency = rows[0]["currency"] or "USD"
    if not re.fullmatch(r"[A-Z]{3}", currency):
        raise ValueError("unexpected billing currency in the Azure export")
    base = f"FROM {table} WHERE {span} AND currency = '{currency}'"
    dims = ", ".join(f"coalesce(nullif({sql}, ''), '{NONE}') AS {key}" for key, (_, sql) in DIMENSIONS.items())
    current = base.replace("WHERE " + span, f"WHERE day >= '{w['start'].isoformat()}' AND day < '{w['end'].isoformat()}'")

    daily_sql = (f"WITH t AS (SELECT day, coalesce(nullif(service, ''), '{NONE}') AS service, {n} AS n {current}), "
                 f"top AS (SELECT service FROM t GROUP BY 1 ORDER BY SUM(n) DESC LIMIT {TOP_SERVICES}) "
                 "SELECT day, CASE WHEN service IN (SELECT service FROM top) THEN service ELSE 'Other' END AS service, "
                 "CAST(SUM(n) AS VARCHAR) AS n FROM t GROUP BY 1, 2 ORDER BY 1, 2")
    arms = " UNION ALL ".join(f"SELECT '{key}' AS dim, {key} AS k, cur, prev FROM (SELECT {key}, SUM(CASE WHEN {now} THEN n ELSE 0 END) AS cur, "
                              f"SUM(CASE WHEN {now} THEN 0 ELSE n END) AS prev FROM g GROUP BY 1)" for key in DIMENSIONS)
    groups_sql = (f"WITH g AS (SELECT day, {dims}, {n} AS n {base}), a AS ({arms}), "
                  "r AS (SELECT *, row_number() OVER (PARTITION BY dim ORDER BY cur DESC, k) AS rank FROM a) "
                  f"SELECT dim, k, CAST(cur AS VARCHAR) AS cur, CAST(prev AS VARCHAR) AS prev FROM r WHERE rank <= {TOP_GROUPS} "
                  "UNION ALL SELECT dim, '__rest__', CAST(SUM(cur) AS VARCHAR), CAST(SUM(prev) AS VARCHAR) FROM r "
                  f"WHERE rank > {TOP_GROUPS} GROUP BY dim")
    resources_sql = (f"SELECT resource_name, resource_id, max(resource_group) AS resource_group, max(service) AS service, "
                     f"max(location) AS location, CAST(SUM({n}) AS VARCHAR) AS n, max(day) AS last_day {current} AND resource_id <> '' "
                     f"GROUP BY 1, 2 ORDER BY SUM({n}) DESC LIMIT {TOP_RESOURCES}")
    with ThreadPoolExecutor(3) as pool:  # three small reads of the same table, side by side
        daily, groups, resources = (pool.submit(run, sql) for sql in (daily_sql, groups_sql, resources_sql))
        daily, groups, resources = daily.result(), groups.result(), resources.result()
    return {"connected": True, "currencies": [[r["currency"], r["cur"], r["prev"], r["through"]] for r in rows],
            "currency": currency, "daily": [[r["day"], r["service"], r["n"]] for r in daily[0]],
            "groups": [[r["dim"], r["k"], r["cur"], r["prev"]] for r in groups[0]],
            "resources": [[r["resource_name"], r["resource_id"], r["resource_group"], r["service"], r["location"], r["n"], r["last_day"]]
                          for r in resources[0]],
            "evidence": [evidence, daily[1], groups[1], resources[1]]}


# ------------------------------------------------------------------ the page
def _cents(nanos: int) -> int:
    return int(nanos_to_cents_str(nanos).replace(".", ""))


def _grouped(digits: str, indian: bool) -> str:
    if not indian or len(digits) <= 3:
        return f"{int(digits):,}"
    head, tail = digits[:-3], digits[-3:]
    pairs = []
    while len(head) > 2:
        pairs.insert(0, head[-2:])
        head = head[:-2]
    return ",".join([head, *pairs, tail]) if head else ",".join([*pairs, tail])


def money(nanos: int, currency: str) -> str:
    """₹1,23,456.78 for INR (Indian grouping), $1,234.56 for USD; amounts that round to zero are not shown as zero."""
    symbol = SYMBOLS.get(currency, currency + " ")
    if 0 < abs(nanos) <= 5_000_000:
        return ("-" if nanos < 0 else "") + "<" + symbol + "0.01"
    whole, fraction = nanos_to_cents_str(abs(nanos)).split(".")
    sign = "-" if nanos < 0 and nanos_to_cents_str(abs(nanos)) != "0.00" else ""
    return f"{sign}{symbol}{_grouped(whole, currency == 'INR')}.{fraction}"


def _days(start: date, end: date) -> list[str]:
    return [(start + timedelta(days=i)).isoformat() for i in range((end - start).days)]


def report(facts: dict, period: str, today: date) -> dict:
    """The page, worked out from the sums. Every amount on it comes from facts."""
    check_period(period)
    w = windows(period, today)
    label = PERIODS[period]
    shown = {"key": period, "label": label, "start": w["start"].isoformat(), "end": (w["end"] - timedelta(days=1)).isoformat(),
             "compare": w["compare_label"], "periods": [{"key": k, "label": v} for k, v in PERIODS.items()]}
    if not facts.get("connected"):
        return {"status": "not_connected", "period": shown}
    if not facts.get("currencies"):
        return {"status": "no_data", "period": shown,
                "reason": f"No Azure costs have arrived for {label.lower()} yet. The export runs daily; the first files can take up to a day."}
    currency = facts["currency"]
    main = next(c for c in facts["currencies"] if c[0] == currency)
    total, before, through = int(main[1] or 0), int(main[2] or 0), main[3]
    if not through:
        return {"status": "no_data", "period": shown,
                "reason": f"No Azure costs were billed in {label.lower()}. Earlier costs are there: choose a longer period."}
    notes = []
    others = [c[0] for c in facts["currencies"] if c[0] != currency]
    if others:
        notes.append(f"Some charges are billed in {', '.join(others)}. They are left out; only {currency} amounts are added up here.")
    last = min(date.fromisoformat(through), w["end"] - timedelta(days=1)) if through else None
    if last and last >= today - timedelta(days=1):
        notes.append(f"{last.strftime('%-d %b')} may still grow: Azure adds a day's charges over the following hours.")
    notes.append("Amounts are before credits. Sponsorship and other credits are applied on the Azure invoice, not in this export.")

    kpis = [{"label": label, "value": money(total, currency), "sub": f"through {date.fromisoformat(through).strftime('%-d %b %Y')}" if through else ""},
            {"label": "Compared with " + w["compare_label"], "value": money(before, currency),
             "sub": (("+" if total >= before else "") + pct_change(total, before) + "%") if before else "nothing billed then"}]
    if last:
        elapsed = (last - w["start"]).days + 1
        if elapsed > 0:
            per_day = int((Decimal(total) / elapsed).to_integral_value(rounding=ROUND_HALF_EVEN))
            kpis.append({"label": "Per day", "value": money(per_day, currency), "sub": f"over {elapsed} day{'s' if elapsed != 1 else ''}"})
            if period == "mtd" and elapsed < calendar.monthrange(today.year, today.month)[1]:
                month_days = calendar.monthrange(today.year, today.month)[1]
                kpis.append({"label": "Month at this pace", "value": money(per_day * month_days, currency),
                             "sub": f"{elapsed} of {month_days} days in; a straight-line estimate"})

    # daily cost, stacked by the largest services
    buckets = _days(w["start"], (last + timedelta(days=1)) if last else w["end"])
    by_service = {}
    for day, service, n in facts.get("daily", []):
        by_service.setdefault(service, {})[day] = by_service.setdefault(service, {}).get(day, 0) + int(n)
    order = sorted(by_service, key=lambda s: (s == "Other", -sum(by_service[s].values()), s))
    daily_total = sum(sum(v.values()) for v in by_service.values())
    series = [{"key": s, "name": s, "values_cents": [_cents(by_service[s].get(d, 0)) for d in buckets],
               "total": nanos_to_cents_str(sum(by_service[s].values())), "share_pct": share_pct(sum(by_service[s].values()), daily_total)}
              for s in order]
    daily = {"title": f"Daily cost by service, {label.lower()}", "buckets": buckets, "series": series, "currency": currency,
             "bucket_totals_cents": [sum(se["values_cents"][i] for se in series) for i in range(len(buckets))]}

    # breakdowns: the largest ten, the rest together
    found = {}
    for dim, key, cur, prev in facts.get("groups", []):
        found.setdefault(dim, []).append((key, int(cur or 0), int(prev or 0)))
    breakdowns = {}
    for dim, (dim_label, _) in DIMENSIONS.items():
        rows = [r for r in found.get(dim, []) if r[0] != "__rest__" and r[1] != 0]
        rest = [r for r in found.get(dim, []) if r[0] == "__rest__"]
        extra = rows[TOP_SHOWN:]
        rows = rows[:TOP_SHOWN]
        other = sum(r[1] for r in extra) + sum(r[1] for r in rest)
        other_before = sum(r[2] for r in extra) + sum(r[2] for r in rest)
        if other:
            rows.append(("Other", other, other_before))
        items = [{"key": k, "name": k, "cost": money(c, currency), "cents": _cents(c), "share_pct": share_pct(c, total),
                  "before": money(p, currency), "change_pct": pct_change(c, p) if p else None} for k, c, p in rows]
        chart = {"title": f"{label} by {dim_label.lower()}", "buckets": ["total"], "currency": currency,
                 "series": [{"key": i["key"], "name": i["name"], "values_cents": [i["cents"]], "total": nanos_to_cents_str(c),
                             "share_pct": i["share_pct"]} for i, (_, c, _p) in zip(items, rows)]}
        breakdowns[dim] = {"label": dim_label, "rows": items, "chart": chart}

    resources = [{"name": name or rid, "id": rid, "resource_group": rg, "service": svc, "location": loc,
                  "cost": money(int(n), currency), "share_pct": share_pct(int(n), total), "last_day": last_day}
                 for name, rid, rg, svc, loc, n, last_day in facts.get("resources", [])]
    return {"status": "ok", "period": shown, "currency": currency, "symbol": SYMBOLS.get(currency, currency + " "),
            "through": through, "total": money(total, currency), "kpis": kpis, "daily": daily, "breakdowns": breakdowns,
            "resources": resources, "notes": notes,
            "how": ["Read from the daily Azure cost export (Actual cost, month to date), copied into the CostLens data lake every hour when it changes.",
                    f"Amounts are exact sums in {currency}, rounded only for display. AWS costs are never added in.",
                    "The comparison uses the same number of days, so a month in progress is compared with the same days of the month before.",
                    "Services are Azure meter categories. Resources are named by the last part of their Azure resource ID."]}


def local_facts() -> dict:
    """Without the cloud data lake there is no Azure data to read."""
    return {"connected": False}
