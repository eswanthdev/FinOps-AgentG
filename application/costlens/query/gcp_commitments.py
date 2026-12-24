"""Google Cloud Commitments: the committed use discounts you hold, how much of your VM use they cover, and what Google recommends.

- What you hold: the resource-based commitments Compute Engine lists, read hourly (ingest/gcp_resources.commitments).
- Coverage: from the billing export. VM vCPU and memory use is eligible; committed use credits are the part a commitment paid for.
  What commitments cost is the "Commitment v1" fee lines. Spend-based commitments show as their own credits and fees too.
- What to buy: Google's committed use recommendations (google.compute.commitment.UsageCommitmentRecommender).
Nothing is bought or changed in Google Cloud here: buying is workflow/gcp_purchases.py. Amounts are in the bill's currency.
"""
from __future__ import annotations

from collections import defaultdict
from datetime import date, datetime, timedelta
from decimal import ROUND_HALF_EVEN, Decimal

from .athena import _literal
from .gcp_backend import PROJECT

PERIODS = {"7d": 7, "30d": 30, "90d": 90}
GRANULARITIES = ("DAILY", "MONTHLY")
EXPIRING_DAYS = 90
PAGES = {"cud_overview": {}, "cud_inventory": {}, "cud_recs": {},
         "cud_cov": {"period": (tuple(PERIODS), "30d"), "granularity": (GRANULARITIES, "DAILY")}}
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
        value = params.get(key, default)
        if value not in allowed:
            raise ValueError(f"{key} must be one of " + ", ".join(allowed))
        out[key] = value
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


def page(backend, doc: dict | None, recs_doc: dict | None, name: str, params: dict, today: date) -> dict:
    held = (doc or {}).get("commitments")
    base = {"page": name, "params": params, "source": SOURCE, "read_at": (doc or {}).get("read_at"), "currency": backend.currency, "console": CONSOLE,
            "errors": [e for e in (doc or {}).get("errors") or [] if "commitment" in e.lower()][:3]}
    why = None if doc is not None else "Google Cloud's resources have not been read yet. The jobs function reads them every hour."
    rows = sorted((row(c, today) for c in held or []), key=lambda r: (not r["active"], r["days_left"] if r["days_left"] is not None else 10**6, r["name"] or ""))
    if name == "cud_inventory":
        return {**base, "items": rows, "why": why}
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
