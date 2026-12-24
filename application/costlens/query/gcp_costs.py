"""Google Cloud costs: what the GCP billing account costs, by day, service, project, location, SKU and resource.

The rows come from the Cloud Billing export, copied from BigQuery into the lake by ingest/gcp_export.py, and are read through
the same scoped Athena backend as the AWS bill: fixed SQL, fixed table, no model-written queries. Amounts are after credits
(cost plus credits, which are negative) unless a line says before credits; they stay in the billing currency as integer
nano-units and are rounded half-even only for display. Nothing from AWS or Azure is read or mixed in.
"""
from __future__ import annotations

import calendar
import re
from concurrent.futures import ThreadPoolExecutor
from datetime import date, timedelta
from decimal import ROUND_HALF_EVEN, Decimal

from ..money import nanos_to_cents_str, pct_change, share_pct
from .azure_costs import PERIODS, SYMBOLS, _cents, _days, check_period, money, windows
from .gcp_backend import NET, PROJECT

DIMENSIONS = {  # key -> (label, SQL over the canonical columns)
    "service": ("Service", "service"),
    "project": ("Project", f"coalesce(nullif(project_name, ''), {PROJECT})"),
    "location": ("Location", "location"),
    "sku": ("SKU", "sku"),
    "resource": ("Resource", "resource_name"),
    "pricing_model": ("Pricing model", "pricing_model"),
}
TOP_SERVICES, TOP_GROUPS, TOP_SHOWN, TOP_RESOURCES = 6, 50, 10, 25
NONE = "(none)"
CREDIT_KINDS = {"credit_promotion": "Free trial and free tier", "credit_sustained": "Sustained use discounts",
                "credit_commitment": "Committed use discounts", "credit_other": "Other credits"}

__all__ = ["PERIODS", "check_period", "athena_facts", "report", "local_facts"]


def athena_facts(backend, period: str, today: date) -> dict:
    """The sums behind the page, as exact integer text. Every query reads only the gcp table in its fixed scope."""
    if "gcp" not in backend.scope.tables:
        return {"connected": False}
    w = windows(period, today)
    table, n, gross = backend._table("gcp"), backend._nanos(NET), backend._nanos("cost")
    credit = {k: backend._nanos(f"coalesce(nullif({k}, ''), '0')") for k in CREDIT_KINDS}
    span = f"day >= '{w['compare_start'].isoformat()}' AND day < '{w['end'].isoformat()}'"
    now = f"day >= '{w['start'].isoformat()}'"
    run = lambda sql: backend._execute("gcp", sql, [])  # noqa: E731

    credit_sums = ", ".join(f"CAST(SUM(CASE WHEN {now} THEN {sql} ELSE 0 END) AS VARCHAR) AS {k}" for k, sql in credit.items())
    rows, evidence = run(f"SELECT currency, max(CASE WHEN {now} THEN day END) AS through, CAST(SUM(CASE WHEN {now} THEN {n} ELSE 0 END) AS VARCHAR) AS cur, "
                         f"CAST(SUM(CASE WHEN {now} THEN 0 ELSE {n} END) AS VARCHAR) AS prev, "
                         f"CAST(SUM(CASE WHEN {now} THEN {gross} ELSE 0 END) AS VARCHAR) AS gross, {credit_sums}, count(*) AS lines "
                         f"FROM {table} WHERE {span} GROUP BY 1 ORDER BY SUM({gross}) DESC")
    if not rows:
        return {"connected": True, "currencies": [], "evidence": [evidence]}
    currency = rows[0]["currency"] or "USD"
    if not re.fullmatch(r"[A-Z]{3}", currency):
        raise ValueError("unexpected billing currency in the Google Cloud export")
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
    resources_sql = (f"SELECT resource_name, resource_id, max(coalesce(nullif(project_name, ''), {PROJECT})) AS project, max(service) AS service, "
                     f"max(location) AS location, CAST(SUM({n}) AS VARCHAR) AS n, max(day) AS last_day {current} AND resource_id <> '' "
                     f"GROUP BY 1, 2 ORDER BY SUM({n}) DESC LIMIT {TOP_RESOURCES}")
    with ThreadPoolExecutor(3) as pool:  # three small reads of the same table, side by side
        daily, groups, resources = (pool.submit(run, sql) for sql in (daily_sql, groups_sql, resources_sql))
        daily, groups, resources = daily.result(), groups.result(), resources.result()
    return {"connected": True, "currencies": [[r["currency"], r["cur"], r["prev"], r["through"]] for r in rows],
            "currency": currency, "gross": rows[0]["gross"], "credits": {k: rows[0][k] for k in CREDIT_KINDS},
            "daily": [[r["day"], r["service"], r["n"]] for r in daily[0]],
            "groups": [[r["dim"], r["k"], r["cur"], r["prev"]] for r in groups[0]],
            "resources": [[r["resource_name"], r["resource_id"], r["project"], r["service"], r["location"], r["n"], r["last_day"]]
                          for r in resources[0]],
            "detailed": bool(resources[0]),
            "evidence": [evidence, daily[1], groups[1], resources[1]]}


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
                "reason": f"No Google Cloud costs have arrived for {label.lower()} yet. Google updates the billing export several times a day."}
    currency = facts["currency"]
    main = next(c for c in facts["currencies"] if c[0] == currency)
    total, before, through = int(main[1] or 0), int(main[2] or 0), main[3]
    if not through:
        return {"status": "no_data", "period": shown,
                "reason": f"No Google Cloud costs were billed in {label.lower()}. Earlier costs are there: choose a longer period."}
    gross = int(facts.get("gross") or 0)
    credits = {k: int(v or 0) for k, v in (facts.get("credits") or {}).items()}
    notes = []
    others = [c[0] for c in facts["currencies"] if c[0] != currency]
    if others:
        notes.append(f"Some charges are billed in {', '.join(others)}. They are left out; only {currency} amounts are added up here.")
    last = min(date.fromisoformat(through), w["end"] - timedelta(days=1)) if through else None
    if last and last >= today - timedelta(days=2):
        notes.append(f"{last.strftime('%-d %b')} may still grow: Google adds a day's charges to the export over the following day.")
    if not facts.get("detailed"):
        notes.append("No charge names a resource: the standard billing export has projects and SKUs only. Turn on the detailed "
                     "usage cost export in Cloud Billing to see each resource.")

    kpis = [{"label": label, "value": money(total, currency), "sub": f"after credits, through {date.fromisoformat(through).strftime('%-d %b %Y')}"},
            {"label": "Compared with " + w["compare_label"], "value": money(before, currency),
             "sub": (("+" if total >= before else "") + pct_change(total, before) + "%") if before else "nothing billed then"}]
    used = sum(credits.values())
    if used:
        biggest = min(credits, key=lambda k: credits[k])  # credits are negative: the largest is the lowest
        kpis.append({"label": "Credits", "value": money(-used, currency),
                     "sub": f"of {money(gross, currency)} before credits; mostly {CREDIT_KINDS[biggest].lower()}"})
    if last:
        elapsed = (last - w["start"]).days + 1
        if elapsed > 0:
            per_day = int((Decimal(total) / elapsed).to_integral_value(rounding=ROUND_HALF_EVEN))
            kpis.append({"label": "Per day", "value": money(per_day, currency), "sub": f"over {elapsed} day{'s' if elapsed != 1 else ''}"})
            if period == "mtd" and elapsed < calendar.monthrange(today.year, today.month)[1]:
                month_days = calendar.monthrange(today.year, today.month)[1]
                kpis.append({"label": "Month at this pace", "value": money(per_day * month_days, currency),
                             "sub": f"{elapsed} of {month_days} days in; a straight-line estimate"})

    buckets = _days(w["start"], (last + timedelta(days=1)) if last else w["end"])
    by_service = {}
    for day, service, n in facts.get("daily", []):
        by_service.setdefault(service, {})[day] = by_service.setdefault(service, {}).get(day, 0) + int(n)
    order = sorted(by_service, key=lambda s: (s == "Other", -sum(by_service[s].values()), s))
    daily_total = sum(sum(v.values()) for v in by_service.values())
    series = [{"key": s, "name": s, "values_cents": [_cents(by_service[s].get(d, 0)) for d in buckets],
               "total": nanos_to_cents_str(sum(by_service[s].values())), "share_pct": share_pct(sum(by_service[s].values()), daily_total)}
              for s in order]
    daily = {"title": f"Daily cost by service after credits, {label.lower()}", "buckets": buckets, "series": series, "currency": currency,
             "bucket_totals_cents": [sum(se["values_cents"][i] for se in series) for i in range(len(buckets))]}

    found = {}
    for dim, key, cur, prev in facts.get("groups", []):
        found.setdefault(dim, []).append((key, int(cur or 0), int(prev or 0)))
    breakdowns = {}
    for dim, (dim_label, _) in DIMENSIONS.items():
        rows = [r for r in found.get(dim, []) if r[0] != "__rest__" and r[1] != 0]
        rest = [r for r in found.get(dim, []) if r[0] == "__rest__"]
        extra, rows = rows[TOP_SHOWN:], rows[:TOP_SHOWN]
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

    resources = [{"name": name or rid, "id": rid, "project": project, "service": svc, "location": loc,
                  "cost": money(int(n), currency), "share_pct": share_pct(int(n), total), "last_day": last_day}
                 for name, rid, project, svc, loc, n, last_day in facts.get("resources", [])]
    credit_rows = [{"name": CREDIT_KINDS[k], "amount": money(-v, currency)} for k, v in sorted(credits.items(), key=lambda kv: kv[1]) if v]
    return {"status": "ok", "period": shown, "currency": currency, "symbol": SYMBOLS.get(currency, currency + " "),
            "through": through, "total": money(total, currency), "gross": money(gross, currency), "credits": credit_rows,
            "kpis": kpis, "daily": daily, "breakdowns": breakdowns, "resources": resources, "notes": notes,
            "how": ["Read from the Cloud Billing export in BigQuery, copied into the CostLens data lake every hour when Google changes it.",
                    f"Amounts are cost after credits: Google's cost plus its credits (free trial, free tier, sustained and committed use). "
                    f"Exact sums in {currency}, rounded only for display. AWS and Azure costs are never added in.",
                    "Days are counted in Pacific time, as on Google's own billing reports and invoices.",
                    "The comparison uses the same number of days, so a month in progress is compared with the same days of the month before."]}


def local_facts() -> dict:
    """Without the cloud data lake there is no Google Cloud data to read."""
    return {"connected": False}
