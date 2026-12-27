"""Azure Commitments: the pages of the AWS Savings Plans and Reservations console, from Azure's own records.

- What you hold, and how well it is used: the reservations and savings plans the read-only identity can see, Azure's 1, 7 and 30
  day utilization and the daily utilization of the last 90 days (read hourly by the jobs function, azure_commitments ingest).
- Coverage: from the Azure cost export, where each usage line says whether a reservation, a savings plan or pay-as-you-go paid for
  it, and what it would have cost at pay-as-you-go prices.
- What to buy: Azure's own savings plan and reservation recommendations, for each term and look-back period.
- Purchase Analyzer: Azure simulates each hour of the look-back period for many hourly commitments; the analyzer shows that curve
  and reads any amount on it. Between two simulated amounts it interpolates, and says so. Azure makes no simulation when it saw too
  little eligible use, so CostLens can also work it out itself (own_analysis): the savings plan applied to each day of the cost export,
  the use with the largest discount first, with each meter's discount from Microsoft's retail price list (azure_prices).
Nothing is bought or changed in Azure. Amounts stay in the currency Azure gives; amounts in different currencies are never added.
"""
from __future__ import annotations

import re
from collections import defaultdict
from datetime import date, datetime, timedelta, timezone
from decimal import ROUND_HALF_EVEN, Decimal, InvalidOperation

from .athena import _literal
from .model import CostQuery

TERMS = ("P1Y", "P3Y")
LOOKBACKS = ("Last7Days", "Last30Days", "Last60Days")
PERIODS = {"7d": 7, "30d": 30, "90d": 90}
GRANULARITIES = ("DAILY", "MONTHLY")
HOURS_A_MONTH = Decimal(730)
EXPIRING_DAYS = 90
# Services a savings plan for compute can pay for, and services that have reservations, by their name in the cost export
SP_SERVICES = ("virtual machines", "azure app service", "functions", "container instances", "azure container apps", "azure spring apps",
               "azure dedicated host")
RI_SERVICES = ("virtual machines", "sql database", "sql managed instance", "azure cosmos db", "azure database for postgresql",
               "azure database for mysql", "azure database for mariadb", "redis cache", "azure cache for redis", "azure synapse analytics",
               "azure data explorer", "azure databricks", "azure app service", "storage", "azure vmware solution", "azure managed redis")
PAGES = {
    "sp_overview": {}, "sp_inventory": {},
    "sp_util": {"period": (tuple(PERIODS), "30d")},
    "sp_cov": {"period": (tuple(PERIODS), "30d"), "granularity": (GRANULARITIES, "DAILY")},
    "sp_recs": {"term": (TERMS, "P1Y"), "lookback": (LOOKBACKS, "Last30Days")},
    "sp_analyzer": {"term": (TERMS, "P1Y"), "lookback": (LOOKBACKS, "Last30Days"), "hourly": (None, ""), "subscription": (None, ""),
                    "engine": (("auto", "azure", "costlens"), "auto")},
    "ri_overview": {}, "ri_inventory": {},
    "ri_util": {"period": (tuple(PERIODS), "30d")},
    "ri_cov": {"period": (tuple(PERIODS), "30d"), "granularity": (GRANULARITIES, "DAILY")},
    "ri_recs": {"term": (TERMS, "P1Y"), "lookback": (LOOKBACKS, "Last30Days"), "resource_type": (None, "all")},
}
SOURCE = "Azure Cost Management, the Azure reservations and savings plans APIs, and the Azure cost export"
PORTAL = {"savings_plan": "https://portal.azure.com/#view/Microsoft_Azure_Reservations/CreateBlade/referrer/documentation/filters/%7B%22reservedResourceType%22%3A%22SavingsPlan%22%7D",
          "reservation": "https://portal.azure.com/#view/Microsoft_Azure_Reservations/CreateBlade/referrer/documentation",
          "manage": "https://portal.azure.com/#view/Microsoft_Azure_Reservations/ReservationsBrowseBlade"}
NO_ROLE = ("The CostLens reader identity cannot see the {what} you hold. Reservations and savings plans are not under the subscription: "
           "give the identity the Reservations Reader or Savings plan Reader role (or Reader on each one) to list them here.")


def validate(page, params):
    if not isinstance(page, str) or page not in PAGES:
        raise ValueError("page must be one of " + ", ".join(PAGES))
    params = params or {}
    if not isinstance(params, dict) or set(params) - set(PAGES[page]):
        raise ValueError(f"unsupported selector for {page}")
    out = {}
    for key, (allowed, default) in PAGES[page].items():
        value = params.get(key) or default
        if not isinstance(value, str):
            raise ValueError(f"{key} must be text")
        if allowed is not None and value not in allowed:
            raise ValueError(f"{key} must be one of " + ", ".join(allowed))
        if key == "hourly" and value:
            try:
                number = Decimal(value)
            except InvalidOperation as exc:
                raise ValueError("The hourly commitment must be a number.") from exc
            if not number.is_finite() or not Decimal(0) < number <= Decimal(10**6):
                raise ValueError("The hourly commitment must be above 0 and at most 1,000,000.")
        if key in ("subscription", "resource_type") and len(value) > 60:
            raise ValueError(f"{key} is too long")
        out[key] = value
    return out


def _dec(text) -> Decimal | None:
    try:
        number = Decimal(str(text))
    except (InvalidOperation, TypeError, ValueError):
        return None
    return number if number.is_finite() else None


def _money(value: Decimal | None, places="0.01"):
    return None if value is None else float(value.quantize(Decimal(places), ROUND_HALF_EVEN))


def _when(text) -> datetime | None:
    try:
        found = datetime.fromisoformat(str(text).replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return None
    return found if found.tzinfo else found.replace(tzinfo=timezone.utc)


def _days_left(end, today: date) -> int | None:
    found = _when(end)
    return None if found is None else (found.date() - today).days


def _active(item: dict, today: date) -> bool:
    left = _days_left(item.get("end"), today)
    return str(item.get("status") or "").lower() in ("succeeded", "active", "") and (left is None or left >= 0)


def _held(doc: dict | None, kind: str) -> tuple[list | None, str | None]:
    """(what is held, why it is not known)."""
    if not doc:
        return None, "Azure's commitments have not been read yet. The jobs function reads them every hour."
    items = doc.get(kind)
    if items is None:
        what = "savings plans" if kind == "savings_plans" else "reservations"
        refused = any(what[:-1] in e.lower() and ("403" in e or "401" in e) for e in doc.get("errors") or [])
        return None, NO_ROLE.format(what=what) if refused else f"Azure's {what} could not be read: " + "; ".join(e for e in doc.get("errors") or [] if what in e.lower())[:300]
    return items, None


def _row(item: dict, today: date) -> dict:
    util = item.get("utilization") or {}
    out = {k: item.get(k) for k in ("id", "name", "term", "billing", "status", "scope", "scope_name", "renew", "trend", "start", "end")}
    out.update({"days_left": _days_left(item.get("end"), today), "active": _active(item, today),
                "utilization_1d": _money(_dec(util.get("1d")), "0.1"), "utilization_7d": _money(_dec(util.get("7d")), "0.1"), "utilization_30d": _money(_dec(util.get("30d")), "0.1")})
    if item["kind"] == "savings_plan":
        hourly = _dec((item.get("hourly") or {}).get("amount"))
        out.update(plan=item.get("plan"), hourly=_money(hourly, "0.001"), currency=(item.get("hourly") or {}).get("currency"),
                   monthly=_money(hourly * HOURS_A_MONTH if hourly is not None else None))
    else:
        out.update(sku=item.get("sku"), resource_type=item.get("resource_type"), location=item.get("location"), quantity=item.get("quantity"), flexibility=item.get("flexibility"))
    return out


def _weighted(rows: list[dict], key: str, weight: str | None) -> float | None:
    pairs = [(Decimal(str(r[key])), Decimal(str(r.get(weight) or 1)) if weight else Decimal(1)) for r in rows if r.get(key) is not None and r["active"]]
    total = sum(w for _, w in pairs)
    return _money(sum(v * w for v, w in pairs) / total, "0.1") if pairs and total else None


def _days(period: str, today: date) -> tuple[date, date]:
    return today - timedelta(days=PERIODS[period] - 1), today


# ------------------------------------------------------------------ coverage, from the cost export
def coverage(backend, kind: str, start: date, end: date, granularity: str) -> dict:
    """How much of the eligible usage a savings plan (or a reservation) paid for, at pay-as-you-go prices, by day or month and by service."""
    columns = backend._describe("azure")[0]
    if "pricing_model" not in columns:
        return {"state": "unpriced", "reason": "The cost export in the lake has no pricing model column yet."}
    services = SP_SERVICES if kind == "savings_plan" else RI_SERVICES
    covered = "savingsplan" if kind == "savings_plan" else "reservation"
    where, params = backend._where(CostQuery(start=start, end=end + timedelta(days=1), group_by=None))
    payg = backend._nanos("coalesce(nullif(payg_cost, ''), cost)")
    period = "substr(day, 1, 7)" if granularity == "MONTHLY" else "substr(day, 1, 10)"
    eligible = f"lower(service) IN ({', '.join(_literal(s) for s in services)})"
    sql = (f"SELECT {period} AS period, service, CAST(SUM(CASE WHEN pm = {_literal(covered)} THEN n ELSE 0 END) AS VARCHAR) AS covered, "
           f"CAST(SUM(CASE WHEN pm = 'ondemand' THEN n ELSE 0 END) AS VARCHAR) AS on_demand, CAST(count_if(pm <> '') AS VARCHAR) AS priced "
           f"FROM (SELECT day, service, lower(coalesce(pricing_model, '')) AS pm, {payg} AS n FROM {backend._table('azure')} "
           f"WHERE {where} AND currency = {_literal(backend.currency)} AND lower(coalesce(charge_type, '')) IN ('', 'usage') AND {eligible}) x "
           f"GROUP BY 1, 2 ORDER BY 1, 2")
    rows, _ = backend._execute("azure", sql, params)
    if rows and not any(int(r["priced"]) for r in rows):
        return {"state": "unpriced", "reason": "Your Azure cost export has no pricing model, so it cannot tell what a reservation or savings plan "
                                               "paid for. An Actual cost export with the newer schema has it."}
    by_period, by_service = defaultdict(lambda: [0, 0]), defaultdict(lambda: [0, 0])
    for r in rows:
        for held, k in ((by_period, r["period"]), (by_service, r["service"])):
            held[k][0] += int(r["covered"])
            held[k][1] += int(r["on_demand"])
    nanos = lambda n: _money(Decimal(n) / Decimal(10**9))  # noqa: E731
    line = lambda k, c, o: {"key": k, "covered": nanos(c), "on_demand": nanos(o), "coverage_pct": _money(Decimal(c) * 100 / Decimal(c + o), "0.1") if c + o else None}  # noqa: E731
    total_c, total_o = sum(v[0] for v in by_period.values()), sum(v[1] for v in by_period.values())
    return {"state": "ok", "currency": backend.currency, "total": line("total", total_c, total_o),
            "periods": [line(k, *v) for k, v in sorted(by_period.items())],
            "services": sorted((line(k, *v) for k, v in by_service.items() if v[0] or v[1]), key=lambda x: -(x["covered"] + x["on_demand"]))}


# ------------------------------------------------------------------ recommendations and the Purchase Analyzer
def _monthly(amount, hours) -> Decimal | None:
    value = _dec(amount)
    return None if value is None or not hours else value * HOURS_A_MONTH / Decimal(hours)


def _point(d: dict, hours) -> dict:
    return {"hourly": _money(_dec(d.get("hourly")), "0.001"), "coverage_pct": _money(_dec(d.get("coverage")), "0.1"), "utilization_pct": _money(_dec(d.get("utilization")), "0.1"),
            "savings_month": _money(_monthly(d.get("savings"), hours)), "savings_pct": _money(_dec(d.get("savings_pct")), "0.1"),
            "wastage_month": _money(_monthly(d.get("wastage_cost"), hours)), "commitment_month": _money(_monthly(d.get("benefit_cost"), hours)),
            "on_demand_month": _money(_monthly(d.get("overage_cost"), hours)), "total_month": _money(_monthly(d.get("total_cost"), hours))}


def _sp_rec(r: dict) -> dict:
    hours = r.get("hours")
    return {"subscription": r.get("subscription"), "term": r.get("term"), "lookback": r.get("lookback"), "plan": r.get("plan"), "currency": r.get("currency"),
            "first_day": (r.get("first_day") or "")[:10], "last_day": (r.get("last_day") or "")[:10], "hours": hours,
            "cost_without_month": _money(_monthly(r.get("cost_without"), hours)), "recommended": _point(r.get("recommended") or {}, hours),
            "choices": len(r.get("all") or [])}


def _pick(doc, term, lookback, subscription=""):
    found = [r for r in (doc or {}).get("savings_plan_recommendations") or [] if r.get("term") == term and r.get("lookback") == lookback]
    return [r for r in found if not subscription or r.get("subscription") == subscription]


def analyze(doc: dict | None, term: str, lookback: str, hourly: str, subscription: str = "") -> dict:
    """The curve Azure simulated for one subscription, term and look-back, and what a chosen hourly commitment would do."""
    found = _pick(doc, term, lookback, subscription)
    if not found:
        return {"state": "none", "reason": "Azure has no savings plan simulation for this term and look-back period: it makes one only when "
                                           "the subscription had usage a savings plan could cover."}
    rec = max(found, key=lambda r: _dec((r.get("recommended") or {}).get("savings")) or 0)
    hours = rec.get("hours")
    curve = [_point(d, hours) for d in rec.get("all") or [] if _dec(d.get("hourly"))]
    out = {"state": "ok", **_sp_rec(rec), "curve": curve, "subscriptions": sorted({r["subscription"] for r in _pick(doc, term, lookback)})}
    chosen = _dec(hourly) if hourly else _dec((rec.get("recommended") or {}).get("hourly"))
    if chosen is None or not curve:
        return {**out, "chosen": None}
    amounts = [Decimal(str(p["hourly"])).normalize() for p in curve]
    exact_point = next((p for p, a in zip(curve, amounts) if a == chosen), None)
    if exact_point:
        return {**out, "chosen": {**exact_point, "how": "simulated by Azure"}}
    if chosen < amounts[0] or chosen > amounts[-1]:
        near = curve[0] if chosen < amounts[0] else curve[-1]
        return {**out, "chosen": {**near, "hourly": _money(chosen, "0.001"), "how": "outside the amounts Azure simulated",
                                  "note": f"Azure simulated {amounts[0]:f} to {amounts[-1]:f} an hour; the figures shown are those of the nearest amount."}}
    i = next(n for n, a in enumerate(amounts) if a > chosen)
    lo, hi, share = curve[i - 1], curve[i], (chosen - amounts[i - 1]) / (amounts[i] - amounts[i - 1])
    mix = {k: (None if lo[k] is None or hi[k] is None else _money(Decimal(str(lo[k])) + (Decimal(str(hi[k])) - Decimal(str(lo[k]))) * share, "0.1" if k.endswith("pct") else "0.01"))
           for k in lo if k != "hourly"}
    return {**out, "chosen": {**mix, "hourly": _money(chosen, "0.001"), "how": f"between the amounts Azure simulated ({amounts[i - 1]:f} and {amounts[i]:f} an hour)"}}


LOOKBACK_DAYS = {"Last7Days": 7, "Last30Days": 30, "Last60Days": 60}
MAX_METERS = 40  # meters priced from the price list, largest first; the rest are named as not priced


def eligible_use(backend, start: date, end: date) -> list[dict]:
    """Day by day, each meter of the services a savings plan can cover: what was paid at pay-as-you-go prices, and how it was paid."""
    columns = backend._describe("azure")[0]
    payg = "coalesce(nullif(payg_cost, ''), cost)" if "payg_cost" in columns else "cost"
    pm = "lower(coalesce(pricing_model, ''))" if "pricing_model" in columns else "''"
    where, params = backend._where(CostQuery.from_dict({"start": start.isoformat(), "end": end.isoformat(), "group_by": None}))
    services = ", ".join(_literal(s) for s in SP_SERVICES)
    sql = (f"SELECT substr(day, 1, 10) AS day, coalesce(service, '') AS service, coalesce(service_detail, '') AS detail, coalesce(meter, '') AS meter, "
           f"lower(coalesce(location, '')) AS location, {pm} AS pm, CAST(SUM({backend._nanos(payg)}) AS VARCHAR) AS n FROM {backend._table('azure')} "
           f"WHERE {where} AND currency = {_literal(backend.currency)} AND lower(coalesce(service, '')) IN ({services}) "
           f"AND lower(coalesce(charge_type, '')) IN ('', 'usage') GROUP BY 1, 2, 3, 4, 5, 6")
    rows, _ = backend._execute("azure", sql, params)
    return [{**{k: r[k] or "" for k in ("day", "service", "detail", "meter", "location", "pm")}, "n": int(Decimal(r["n"] or 0))} for r in rows]


def own_analysis(lines: list[dict], term: str, hourly: str, first: date, last: date, rates_for) -> dict:
    """The savings plan applied by CostLens to each day of the cost export. rates_for(asks) gives each meter's discounts."""
    from . import azure_prices
    from . import commitment_sim as sim
    keys = defaultdict(int)
    for r in lines:
        if r["pm"] in ("", "ondemand") and r["n"] > 0:
            keys[(r["service"], r["detail"], r["meter"], r["location"])] += r["n"]
    ranked = sorted(keys, key=lambda k: -keys[k])
    found = rates_for([azure_prices.meter_ask(*k) for k in ranked[:MAX_METERS]])
    status = dict(zip(ranked, found))  # {} has no savings plan price; None is not known (not asked, or the price list did not answer)
    rate = {k: (f or {}).get(term) for k, f in status.items()}
    name = lambda k: " ".join(x for x in (k[0], k[2]) if x)  # noqa: E731
    listed = lambda ks: [{"meter": name(k), "on_demand": sim._units(Decimal(keys[k]))} for k in ks]  # noqa: E731
    not_covered = listed([k for k, f in status.items() if f is not None and not f.get(term)])
    unknown = listed([k for k in ranked if status.get(k) is None])
    days = []
    for day in sorted({r["day"] for r in lines}):
        today_lines = [r for r in lines if r["day"] == day]
        days.append({"day": day, "hours": 24,
                     "lines": [(rate[k], r["n"]) for r in today_lines for k in [(r["service"], r["detail"], r["meter"], r["location"])] if r["pm"] in ("", "ondemand") and rate.get(k)],
                     "covered_now": sum(r["n"] for r in today_lines if r["pm"] in ("savingsplan", "reservation"))})
    base = {"engine": "costlens", "term": term, "first_day": first.isoformat(), "last_day": last.isoformat(), "hours": 24 * len(days), "subscription": "all subscriptions",
            "subscriptions": [], "not_covered": not_covered, "not_priced": unknown,
            "notes": [sim.DAILY_NOTE, "The discounts are Microsoft's public list rates for each meter. Prices agreed in a contract can differ.",
                      "Microsoft gives the savings plan discount only to subscriptions under an Enterprise Agreement, a Microsoft Customer Agreement or a Microsoft Partner Agreement."]}
    if not any(line for d in days for line in d["lines"]):
        return {**base, "state": "none", "reason": "Nothing in the cost export of this period is use that an Azure savings plan for compute covers at a discount"
                + (f" ({', '.join(x['meter'] for x in not_covered[:3])} have no savings plan price)." if not_covered else ".")}
    step = Decimal(10**6)  # 0.001 an hour, the smallest amount shown
    best = sim.best(days, step)
    chosen = Decimal(hourly) * sim.NANO if hourly else best
    out = {**base, "state": "ok", "cost_without_month": sim.point(sim.run(days, Decimal(0)), Decimal(0))["on_demand_month"],
           "curve": [sim.point(f, c) for c, f in sim.curve(days, 16, step)],
           "recommended": sim.point(sim.run(days, best), best) if best else {"hourly": 0.0, "savings_month": 0.0}}
    if chosen is None:
        return {**out, "chosen": None, "reason": "No hourly commitment would have saved money in this period."}
    result = sim.run(days, chosen)
    return {**out, "chosen": {**sim.point(result, chosen), "how": "chosen" if hourly else "the amount that saves the most"}, "days": sim.daily(result)}


def newest_day(backend) -> date | None:
    rows, _ = backend._execute("azure", f"SELECT max(substr(day, 1, 10)) AS day FROM {backend._table('azure')} WHERE currency = ?", [_literal(backend.currency)])
    found = (rows or [{}])[0].get("day")
    return date.fromisoformat(found) if found else None


def _ri_rec(r: dict) -> dict:
    lookback_days = {"Last7Days": 7, "Last30Days": 30, "Last60Days": 60}.get(r.get("lookback"), 30)
    month = lambda v: _money(_dec(v) * Decimal(30) / Decimal(lookback_days) if _dec(v) is not None else None)  # noqa: E731 - Azure gives the look-back period
    return {"subscription": r.get("subscription"), "resource_type": r.get("resource_type"), "sku": r.get("sku"), "location": r.get("location"),
            "quantity": _money(_dec(r.get("quantity")), "0.01"), "term": r.get("term"), "scope": r.get("scope"), "currency": r.get("currency"),
            "cost_without_month": month(r.get("cost_without")), "cost_with_month": month(r.get("cost_with")), "savings_month": month(r.get("savings")),
            "first_day": (r.get("first_day") or "")[:10], "flexibility_group": r.get("flexibility_group")}


# ------------------------------------------------------------------ pages
def page(backend, doc: dict | None, name: str, params: dict, today: date) -> dict:
    held_doc = (doc or {}).get("commitments")
    base = {"page": name, "params": params, "source": SOURCE, "read_at": (held_doc or {}).get("read_at"), "currency": backend.currency, "portal": PORTAL,
            "errors": plain_errors((held_doc or {}).get("errors") or [])}
    kind = "savings_plans" if name.startswith("sp_") else "reservations"
    subs = {str(x.get("id")): x.get("name") for x in (doc or {}).get("subscriptions") or [] if isinstance(x, dict)}
    named = lambda recs: [{**r, "subscription_name": subs.get(r.get("subscription")) or r.get("subscription")} for r in recs]  # noqa: E731
    items, why = _held(held_doc, kind)
    rows = [_row(i, today) for i in items or []]
    rows.sort(key=lambda r: (not r["active"], r["days_left"] if r["days_left"] is not None else 10**6, r["name"] or ""))
    if name in ("sp_inventory", "ri_inventory"):
        return {**base, "items": rows, "why": why}
    if name in ("sp_util", "ri_util"):
        start, end = _days(params["period"], today)
        daily = [d for d in (held_doc or {}).get("daily") or [] if d.get("kind") == kind[:-1] and start.isoformat() <= str(d.get("day")) <= end.isoformat()]
        names = {str(i.get("id") or "").rsplit("/", 1)[-1].lower(): i.get("name") for i in items or []}
        per = defaultdict(list)
        for d in daily:
            per[d.get("day")].append(_dec(d.get("average")))
        days = [{"day": day, "utilization_pct": _money(sum(v) / len(v), "0.1")} for day, v in sorted(per.items()) if all(x is not None for x in v)]
        by = defaultdict(list)
        for d in daily:
            by[(d.get("benefit") or "").lower()].append(_dec(d.get("average")))
        each = [{"name": names.get(k) or k, "utilization_pct": _money(sum(v) / len(v), "0.1"), "days": len(v)} for k, v in by.items() if v and all(x is not None for x in v)]
        unused = None
        if kind == "savings_plans":  # the commitment not used, from Azure's daily average per plan
            hourly = {str(r["id"] or "").rsplit("/", 1)[-1].lower(): Decimal(str(r["hourly"])) for r in rows if r.get("hourly") is not None}
            parts = [hourly[(d.get("benefit") or "").lower()] * 24 * (100 - _dec(d.get("average"))) / 100 for d in daily
                     if (d.get("benefit") or "").lower() in hourly and _dec(d.get("average")) is not None]
            unused = _money(sum(parts)) if parts else None
        return {**base, "period": {"start": start.isoformat(), "end": end.isoformat()}, "days": days, "each": sorted(each, key=lambda x: x["utilization_pct"]),
                "unused": unused, "average_30d": _weighted(rows, "utilization_30d", "hourly" if kind == "savings_plans" else "quantity"), "why": why, "held": len(rows)}
    if name in ("sp_cov", "ri_cov"):
        start, end = _days(params["period"], today)
        return {**base, "period": {"start": start.isoformat(), "end": end.isoformat()}, **coverage(backend, kind[:-1], start, end, params["granularity"])}
    if name == "sp_recs":
        recs = [_sp_rec(r) for r in _pick(held_doc, params["term"], params["lookback"])]
        return {**base, "recommendations": named(sorted(recs, key=lambda r: -(r["recommended"]["savings_month"] or 0))), "read": held_doc is not None,
                "advisor": _advisor(doc, "savings")}
    if name == "ri_recs":
        found = [r for r in (held_doc or {}).get("reservation_recommendations") or [] if r.get("term") == params["term"] and r.get("lookback") == params["lookback"]]
        types = sorted({r.get("resource_type") or "" for r in found} - {""})
        if params["resource_type"] != "all":
            found = [r for r in found if r.get("resource_type") == params["resource_type"]]
        recs = sorted((_ri_rec(r) for r in found), key=lambda r: -(r["savings_month"] or 0))
        return {**base, "recommendations": named(recs), "resource_types": types, "read": held_doc is not None, "advisor": _advisor(doc, "reserv")}
    if name == "sp_analyzer":
        has_azure = bool(_pick(held_doc, params["term"], params["lookback"]))
        engine = params["engine"] if params["engine"] != "auto" else "azure" if has_azure else "costlens"
        engines = (["azure"] if has_azure else []) + ["costlens"]
        if engine == "azure":
            return {**base, **analyze(held_doc, params["term"], params["lookback"], params["hourly"], params["subscription"]), "engine": "azure", "engines": engines}
        from . import azure_prices
        newest = newest_day(backend)
        if newest is None:
            return {**base, "state": "none", "reason": "The cost export has no cost in this currency yet.", "engine": "costlens", "engines": engines}
        first = newest - timedelta(days=LOOKBACK_DAYS[params["lookback"]])  # the newest day is still being added to by Azure: left out
        made = own_analysis(eligible_use(backend, first, newest), params["term"], params["hourly"], first, newest - timedelta(days=1), azure_prices.savings_plan_rates)
        return {**base, **made, "currency": backend.currency, "engines": engines}
    # the overviews
    active = [r for r in rows if r["active"]]
    start, end = _days("30d", today)
    cov = coverage(backend, kind[:-1], start, end, "MONTHLY")
    if kind == "savings_plans":
        recs = [_sp_rec(r) for r in _pick(held_doc, "P1Y", "Last30Days")]
        best = max(recs, key=lambda r: r["recommended"]["savings_month"] or 0, default=None)
        totals = defaultdict(Decimal)
        for r in active:
            if r.get("hourly") is not None:
                totals[r.get("currency") or ""] += Decimal(str(r["hourly"]))
        return {**base, "why": why, "held": len(rows), "active": len(active), "hourly": [{"currency": c, "hourly": _money(v, "0.001")} for c, v in totals.items()],
                "utilization_30d": _weighted(rows, "utilization_30d", "hourly"), "expiring": [r for r in active if r["days_left"] is not None and r["days_left"] <= EXPIRING_DAYS],
                "coverage": cov, "recommendation": best}
    recs = [_ri_rec(r) for r in (held_doc or {}).get("reservation_recommendations") or [] if r.get("term") == "P1Y" and r.get("lookback") == "Last30Days"]
    by_currency = defaultdict(Decimal)
    for r in recs:
        if r["savings_month"] is not None:
            by_currency[r["currency"] or ""] += Decimal(str(r["savings_month"]))
    return {**base, "why": why, "held": len(rows), "active": len(active), "utilization_30d": _weighted(rows, "utilization_30d", "quantity"),
            "expiring": [r for r in active if r["days_left"] is not None and r["days_left"] <= EXPIRING_DAYS], "coverage": cov,
            "recommendations": len(recs), "savings": [{"currency": c, "savings_month": _money(v)} for c, v in by_currency.items()]}


def plain_errors(errors: list[str]) -> list[str]:
    """What Azure refused, one plain line per kind: the roles for what you hold are said on the page itself, and one refusal
    repeated for each term and period is said once, with Azure's own reason."""
    out = []
    for e in errors:
        if " 401" in e or " 403" in e:
            continue
        reason = e.split(": HTTP ", 1)[1] if ": HTTP " in e else e
        reason = reason.split(" (", 1)[1].rstrip(")") if " (" in reason else "HTTP " + reason
        reason = re.sub(r"\s*\(Request ID: [^)]*\)?", "", reason).strip()
        if "savings plan recommendations" in e:
            line = f"Azure gives no savings plan recommendations for this subscription. Azure says: {reason}"
            if "only Enterprise Agreement and Microsoft Customer Agreement" in reason:
                line = ("Azure gives savings plan recommendations, and its Purchase Analyzer simulations, only for Enterprise Agreement and "
                        "Microsoft Customer Agreement subscriptions. This subscription has another offer, so these pages stay empty for it.")
        elif "reservation recommendations" in e:
            line = f"Azure refused some reservation recommendations. Azure says: {reason}"
        elif "utilization" in e.lower():
            line = f"Azure refused the daily utilization of a commitment. Azure says: {reason}"
        else:
            line = e
        if line not in out:
            out.append(line)
    return out[:5]


def _advisor(doc, word: str) -> int:
    """How many of Azure Advisor's recommendations are about buying a savings plan or a reservation (shown in Optimize too)."""
    from . import azure_optimize
    found, _ = azure_optimize.load()
    return sum(1 for r in (found or {}).get("recommendations") or [] if word in str(r.get("problem") or r.get("title") or "").lower())


def dashboard(backend, name: str, params) -> dict:
    from . import azure_topology
    selected = validate(name, params)
    doc, _ = azure_topology.load()
    today = date.fromisoformat(backend.scope.reference_date)
    return {"status": "ok", "summary": page(backend, doc, name, selected, today)}
