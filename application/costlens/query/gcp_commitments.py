"""Google Cloud Commitments: the committed use discounts you hold, how much of your VM use they cover, and what Google recommends.

- What you hold: the resource-based commitments Compute Engine lists, read hourly (ingest/gcp_resources.commitments).
- Coverage: from the billing export. VM vCPU and memory use is eligible; committed use credits are the part a commitment paid for.
  What commitments cost is the "Commitment v1" fee lines. Spend-based commitments show as their own credits and fees too.
- What to buy: Google's committed use recommendations (google.compute.commitment.UsageCommitmentRecommender).
- Purchase Analyzer: Google has none, so CostLens applies a planned resource-based commitment (vCPUs and memory of one machine series
  in one region) to each day of the look-back period in the billing export (query/commitment_sim). The discount is the commitment
  price against the on-demand price in Google's own price catalogue (ingest/gcp_prices); the on-demand price is the bill's own.
Nothing is bought or changed in Google Cloud here: buying is workflow/gcp_purchases.py. Amounts are in the bill's currency.
"""
from __future__ import annotations

import re
from collections import defaultdict
from datetime import date, datetime, timedelta
from decimal import ROUND_HALF_EVEN, Decimal

from .athena import _literal
from .gcp_backend import PROJECT

PERIODS = {"7d": 7, "30d": 30, "90d": 90}
GRANULARITIES = ("DAILY", "MONTHLY")
EXPIRING_DAYS = 90
LOOKBACKS = {"7d": 7, "30d": 30, "60d": 60}
PAGES = {"cud_overview": {}, "cud_inventory": {}, "cud_recs": {},
         "cud_cov": {"period": (tuple(PERIODS), "30d"), "granularity": (GRANULARITIES, "DAILY")},
         "cud_analyzer": {"region": (None, ""), "series": (None, ""), "term": (("1", "3"), "1"), "lookback": (tuple(LOOKBACKS), "30d"), "vcpu": (None, ""), "memory_gb": (None, "")}}
VM_LINE = r"(?i)instance (core|ram)"
NOT_COMMITTED = r"(?i)sole tenancy|custom|preemptible|spot"  # not covered by a series' commitment, or not on-demand
SOURCE = "Compute Engine's list of commitments, Google's committed use recommendations, and the Cloud Billing export"
CONSOLE = {"buy": "https://console.cloud.google.com/compute/commitments/add", "manage": "https://console.cloud.google.com/compute/commitments",
           "spend": "https://console.cloud.google.com/billing/commitments"}
# VM vCPU and memory use: what a resource-based commitment can pay for
ELIGIBLE = r"(?i)(instance core|instance ram|core running|ram running|predefined|custom instance|vcpu|memory)"
FEE = r"(?i)^commitment"


def validate(page, params):
    if not isinstance(page, str) or page not in PAGES:
        raise ValueError("page must be one of " + ", ".join(PAGES))
    params = params or {}
    if not isinstance(params, dict) or set(params) - set(PAGES[page]):
        raise ValueError(f"unsupported selector for {page}")
    out = {}
    for key, (allowed, default) in PAGES[page].items():
        value = params.get(key, default) or default
        if not isinstance(value, str) or allowed is not None and value not in allowed:
            raise ValueError(f"{key} must be one of " + ", ".join(allowed or ()))
        out[key] = value
    if page == "cud_analyzer":
        if out["region"] and not re.fullmatch(r"[a-z]+-[a-z]+\d{1,2}", out["region"]) or out["series"] and not re.fullmatch(r"[A-Z][0-9A-Z]{1,15}", out["series"]):
            raise ValueError("Choose a region and a machine series from the list.")
        if out["vcpu"] and not re.fullmatch(r"\d{1,5}", out["vcpu"]):
            raise ValueError("The vCPUs are a whole number, such as 2.")
        if out["memory_gb"] and not re.fullmatch(r"\d{1,6}(\.(0|00|25|5|50|75))?", out["memory_gb"]):
            raise ValueError("The memory is in GB, in steps of 0.25 GB, such as 8 or 7.5.")
    return out


def _money(value: Decimal | None, places="0.01"):
    return None if value is None else float(value.quantize(Decimal(places), ROUND_HALF_EVEN))


def _when(text) -> datetime | None:
    try:
        return datetime.fromisoformat(str(text).replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return None


def row(c: dict, today: date) -> dict:
    end = _when(c.get("end"))
    left = (end.date() - today).days if end else None
    amounts = {str(r.get("type") or ""): r.get("amount") for r in c.get("resources") or []}
    memory = amounts.get("MEMORY")
    return {"name": c.get("name"), "region": c.get("region"), "status": c.get("status"), "active": str(c.get("status") or "").upper() == "ACTIVE",
            "plan": {"TWELVE_MONTH": "1 year", "THIRTY_SIX_MONTH": "3 years"}.get(c.get("plan"), c.get("plan")), "type": c.get("type"),
            "category": c.get("category"), "vcpu": amounts.get("VCPU"), "memory_gb": f"{int(memory) / 1024:g}" if str(memory or "").isdigit() else None,
            "gpus": amounts.get("ACCELERATOR"), "start": (c.get("start") or "")[:10] or None, "end": (c.get("end") or "")[:10] or None,
            "days_left": left, "renews": bool(c.get("auto_renew"))}


def coverage(backend, start: date, end: date, granularity: str) -> dict:
    """How much of the eligible VM use committed use discounts paid for, and what the commitments cost, by day or month and by series."""
    projects = backend.scope.accounts
    n = lambda column: backend._nanos(f"coalesce(nullif({column}, ''), '0')")  # noqa: E731
    period = "substr(day, 1, 7)" if granularity == "MONTHLY" else "substr(day, 1, 10)"
    sql = (f"SELECT {period} AS period, regexp_extract(sku, '^([A-Za-z0-9]+)', 1) AS series, "
           f"CAST(SUM(CASE WHEN regexp_like(sku, {_literal(ELIGIBLE)}) AND NOT regexp_like(sku, {_literal(FEE)}) THEN {n('cost')} ELSE 0 END) AS VARCHAR) AS eligible, "
           f"CAST(SUM(CASE WHEN regexp_like(sku, {_literal(ELIGIBLE)}) AND NOT regexp_like(sku, {_literal(FEE)}) THEN -{n('credit_commitment')} ELSE 0 END) AS VARCHAR) AS covered, "
           f"CAST(SUM(CASE WHEN regexp_like(sku, {_literal(FEE)}) THEN {n('cost')} ELSE 0 END) AS VARCHAR) AS fees "
           f"FROM {backend._table('gcp')} WHERE day >= ? AND day < ? AND currency = ? AND service = 'Compute Engine' "
           f"AND {PROJECT} IN (" + ",".join("?" for _ in projects) + ") GROUP BY 1, 2 ORDER BY 1, 2")
    rows, _ = backend._execute("gcp", sql, [_literal(start.isoformat()), _literal((end + timedelta(days=1)).isoformat()), _literal(backend.currency),
                                            *map(_literal, projects)])
    by_period, by_series = defaultdict(lambda: [0, 0, 0]), defaultdict(lambda: [0, 0, 0])
    for r in rows:
        values = [int(Decimal(r[k] or 0)) for k in ("eligible", "covered", "fees")]
        for held, k in ((by_period, r["period"]), (by_series, r["series"] or "Other")):
            for i, v in enumerate(values):
                held[k][i] += v
    units = lambda v: _money(Decimal(v) / Decimal(10**9))  # noqa: E731

    def line(k, eligible, covered, fees):
        covered = min(max(covered, 0), eligible) if eligible > 0 else max(covered, 0)
        return {"key": k, "covered": units(covered), "on_demand": units(max(eligible - covered, 0)), "fees": units(fees),
                "coverage_pct": _money(Decimal(covered) * 100 / Decimal(eligible), "0.1") if eligible > 0 else None}
    total = [sum(v[i] for v in by_period.values()) for i in range(3)]
    return {"state": "ok", "currency": backend.currency, "total": line("total", *total), "periods": [line(k, *v) for k, v in sorted(by_period.items())],
            "series": sorted((line(k, *v) for k, v in by_series.items() if any(v)), key=lambda x: -((x["covered"] or 0) + (x["on_demand"] or 0)))}


def recommendations(found: dict | None) -> list[dict]:
    """Google's committed use recommendations, as a month of saving."""
    from .gcp_optimize import monthly_saving
    out = []
    for a in (found or {}).get("recommendations") or []:
        if "commitment" not in str(a.get("recommender") or "") or (a.get("state") or "ACTIVE") != "ACTIVE":
            continue
        saving, basis = monthly_saving(a, a.get("currency") or "")
        out.append({"description": a.get("description"), "region": a.get("location"), "subtype": a.get("subtype"), "priority": a.get("priority"),
                    "savings_month": saving, "currency": a.get("currency"), "note": basis, "refreshed": (a.get("refreshed") or "")[:10] or None})
    return sorted(out, key=lambda r: -(r["savings_month"] or 0))


# ------------------------------------------------------------------ Purchase Analyzer: worked out by CostLens
def vm_use(backend, start: date, end: date) -> list[dict]:
    """Day by day, for each region, machine series and vCPU or memory: what was paid at on-demand prices (after the free tier and
    after any commitment), what commitments already paid for, and the on-demand price per unit the bill charged."""
    projects = backend.scope.accounts
    n = lambda column: backend._nanos(f"coalesce(nullif({column}, ''), '0')")  # noqa: E731
    free = "regexp_like(sku, '(?i)free tier')"
    q = "coalesce(try_cast(nullif(quantity, '') AS DECIMAL(28,10)), 0)"
    sql = (f"SELECT substr(day, 1, 10) AS day, location AS region, upper(regexp_extract(sku, '^([A-Za-z0-9]+)', 1)) AS series, "
           f"CASE WHEN regexp_like(sku, '(?i)instance core') THEN 'core' ELSE 'ram' END AS kind, "
           f"CAST(SUM(CASE WHEN {free} THEN 0 ELSE {q} END) AS VARCHAR) AS listed, CAST(SUM(CASE WHEN {free} THEN 0 ELSE {n('cost')} END) AS VARCHAR) AS listed_cost, "
           f"CAST(SUM({n('cost')}) AS VARCHAR) AS net, CAST(SUM({n('credit_commitment')}) AS VARCHAR) AS cud "
           f"FROM {backend._table('gcp')} WHERE day >= ? AND day < ? AND currency = ? AND service = 'Compute Engine' AND regexp_like(sku, {_literal(VM_LINE)}) "
           f"AND NOT regexp_like(sku, {_literal(NOT_COMMITTED)}) AND {PROJECT} IN (" + ",".join("?" for _ in projects) + ") GROUP BY 1, 2, 3, 4 ORDER BY 1")
    rows, _ = backend._execute("gcp", sql, [_literal(start.isoformat()), _literal(end.isoformat()), _literal(backend.currency), *map(_literal, projects)])
    return [{"day": r["day"], "region": r["region"] or "", "series": r["series"] or "", "kind": r["kind"], "listed": Decimal(r["listed"] or 0),
             "listed_cost": int(Decimal(r["listed_cost"] or 0)), "net": int(Decimal(r["net"] or 0)), "cud": int(Decimal(r["cud"] or 0))} for r in rows]


def newest_day(backend) -> date | None:
    rows, _ = backend._execute("gcp", f"SELECT max(substr(day, 1, 10)) AS day FROM {backend._table('gcp')} WHERE currency = ?", [_literal(backend.currency)])
    found = (rows or [{}])[0].get("day")
    return date.fromisoformat(found) if found else None


def analyze(lines: list[dict], prices: dict | None, params: dict, first: date, last: date) -> dict:
    """What the planned commitment (params vcpu and memory_gb; blank is the amount that saves the most) would have done each day."""
    from ..workflow.gcp_purchases import TYPES
    from . import commitment_sim as sim
    kinds = {"core": ("vCPU", "vcpu", Decimal(1)), "ram": ("GB of memory", "memory_gb", Decimal("0.25"))}
    by = defaultdict(lambda: {"core": [], "ram": []})
    for r in lines:
        by[(r["region"], r["series"])][r["kind"]].append(r)
    term = params["term"]
    held = ((prices or {}).get("regions") or {})
    options = []
    for (region, series), parts in by.items():
        spend = sum(r["net"] + r["cud"] for k in parts for r in parts[k])
        if spend <= 0 or not region or not series:
            continue
        priced = all(series in ((held.get(region) or {}).get("commit") or {}).get(term, {}).get(k, {}) and series in (held.get(region) or {}).get(k, {}) for k in kinds)
        options.append({"region": region, "series": series, "type": next((t for t, s in TYPES.items() if s == series), None), "priced": priced,
                        "on_demand": sim._units(Decimal(spend)), "buyable": series in TYPES.values()})
    options.sort(key=lambda o: -o["on_demand"])
    base = {"first_day": first.isoformat(), "last_day": last.isoformat(), "term": term, "options": options, "notes": [sim.DAILY_NOTE], "prices_read": (prices or {}).get("read_at")}
    if not options:
        return {**base, "state": "none", "reason": "The billing export has no on-demand vCPU or memory use of Compute Engine in this period that a commitment could cover."}
    pick = next((o for o in options if o["region"] == params["region"] and o["series"] == params["series"]), None) if params["region"] else options[0]
    if pick is None:
        return {**base, "state": "none", "reason": f"There is no on-demand {params['series']} use in {params['region']} in this period."}
    base.update(region=pick["region"], series=pick["series"], type=pick["type"], buyable=pick["buyable"])
    place = held.get(pick["region"]) or {}
    parts, days_out, totals = {}, {}, defaultdict(Decimal)
    for kind, (unit, field, step_units) in kinds.items():
        rows = by[(pick["region"], pick["series"])][kind]
        listed, listed_cost = sum((r["listed"] for r in rows), Decimal(0)), sum(r["listed_cost"] for r in rows)
        on_demand, commit = (place.get(kind) or {}).get(pick["series"]), ((place.get("commit") or {}).get(term, {}).get(kind) or {}).get(pick["series"])
        if not rows or listed <= 0 or listed_cost <= 0:
            continue
        if not on_demand or not commit or Decimal(commit) >= Decimal(on_demand):
            parts[kind] = {"unit": unit, "state": "no_price", "reason": f"Google's price catalogue has no {term}-year commitment price for {pick['series']} {unit} in {pick['region']} yet."}
            continue
        rate = 1 - Decimal(commit) / Decimal(on_demand)  # Google's discount, from its own list prices
        price = Decimal(listed_cost) / listed  # nano-units per vCPU-hour or GiB-hour, as the bill charged
        step = price * step_units * (1 - rate)  # one vCPU, or 0.25 GB, an hour, at the commitment price
        days = [{"day": d, "hours": 24, "lines": [(rate, max(sum(r["net"] + r["cud"] for r in rows if r["day"] == d), 0))],
                 "covered_now": max(-sum(r["cud"] for r in rows if r["day"] == d), 0)} for d in sorted({r["day"] for r in rows})]
        best = sim.best(days, step)
        chosen = Decimal(params[field]) if params[field] else (best or Decimal(0)) / step * step_units
        hourly = chosen / step_units * step
        found = sim.run(days, hourly)
        curve = [{"amount": float(c / step * step_units), **sim.point(f, c)} for c, f in sim.curve(days, 12, step)]
        parts[kind] = {"unit": unit, "state": "ok", "amount": float(chosen), "recommended": float(best / step * step_units) if best else 0.0,
                       "discount_pct": float((rate * 100).quantize(Decimal("0.1"))), "price": sim._units(price * (1 - rate), "0.0001"), "on_demand_price": sim._units(price, "0.0001"),
                       "result": sim.point(found, hourly), "curve": curve, "how": "chosen" if params[field] else "the amount that saves the most"}
        for d in found["days"]:
            row = days_out.setdefault(d["day"], defaultdict(Decimal))
            for k in ("eligible", "covered", "used", "paid", "covered_now"):
                row[k] += d[k]
        for k in ("eligible", "covered", "used", "paid", "covered_now"):
            totals[k] += found[k]
        totals["hours"] = Decimal(found["hours"])
    if not any(p.get("state") == "ok" for p in parts.values()):
        return {**base, "state": "none", "parts": parts, "reason": next((p["reason"] for p in parts.values() if p.get("reason")), "There is nothing to analyze.")}
    both = {"days": [], **{k: totals[k] for k in ("eligible", "covered", "used", "paid", "covered_now")}, "hours": int(totals["hours"])}
    summary = sim.point(both, Decimal(0))
    summary.pop("hourly")
    daily = sim.daily({"days": [{"day": k, **v} for k, v in sorted(days_out.items())]})
    return {**base, "state": "ok", "parts": parts, "summary": summary, "days": daily}


def page(backend, doc: dict | None, recs_doc: dict | None, name: str, params: dict, today: date) -> dict:
    held = (doc or {}).get("commitments")
    base = {"page": name, "params": params, "source": SOURCE, "read_at": (doc or {}).get("read_at"), "currency": backend.currency, "console": CONSOLE,
            "errors": [e for e in (doc or {}).get("errors") or [] if "commitment" in e.lower()][:3]}
    why = None if doc is not None else "Google Cloud's resources have not been read yet. The jobs function reads them every hour."
    rows = sorted((row(c, today) for c in held or []), key=lambda r: (not r["active"], r["days_left"] if r["days_left"] is not None else 10**6, r["name"] or ""))
    if name == "cud_inventory":
        return {**base, "items": rows, "why": why}
    if name == "cud_analyzer":
        from ..ingest import gcp_prices
        newest = newest_day(backend)
        if newest is None:
            return {**base, "state": "none", "reason": "The billing export has no cost in this currency yet."}
        first = newest - timedelta(days=LOOKBACKS[params["lookback"]])  # the newest day is still being added to by Google: left out
        return {**base, **analyze(vm_use(backend, first, newest), gcp_prices.load(), params, first, newest - timedelta(days=1))}
    if name == "cud_recs":
        return {**base, "recommendations": recommendations(recs_doc), "read": recs_doc is not None}
    if name == "cud_cov":
        start, end = today - timedelta(days=PERIODS[params["period"]] - 1), today
        return {**base, "period": {"start": start.isoformat(), "end": end.isoformat()}, **coverage(backend, start, end, params["granularity"])}
    active = [r for r in rows if r["active"]]
    recs = recommendations(recs_doc)
    start = today - timedelta(days=29)
    return {**base, "why": why, "held": len(rows), "active": len(active), "vcpu": sum(int(r["vcpu"]) for r in active if str(r["vcpu"] or "").isdigit()),
            "expiring": [r for r in active if r["days_left"] is not None and r["days_left"] <= EXPIRING_DAYS], "coverage": coverage(backend, start, today, "MONTHLY"),
            "recommendations": len(recs), "best": recs[0] if recs else None}


def dashboard(backend, name: str, params) -> dict:
    from . import gcp_optimize, gcp_topology
    selected = validate(name, params)
    doc, _ = gcp_topology.load()
    recs, _ = gcp_optimize.load()
    return {"status": "ok", "summary": page(backend, doc, recs, name, selected, date.fromisoformat(backend.scope.reference_date))}
