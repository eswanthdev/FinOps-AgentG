"""What the SaaS workspace shows: each vendor's spend down to the meter, the same kinds of meter side by side across vendors, and what
was paid on demand. Vendors bill in different currencies: amounts are added only within one currency, never across."""
from __future__ import annotations

import re
from datetime import date, timedelta
from decimal import Decimal

from .. import clouds
from ..ingest import saas as source
from .money_text import money as _money

KINDS = ("compute", "data transfer", "storage", "requests", "ingest", "other")
KIND_TEXT = {"compute": "Compute and capacity", "data transfer": "Data transfer", "storage": "Storage and backups", "requests": "Requests and API calls",
             "ingest": "Logs, metrics and events", "other": "Other"}
_RULES = (("data transfer", r"transfer|data[ _-]?(in|out)\b|internode|inter-node|egress|ingress|network|bandwidth"),
          ("requests", r"api call|storage[ _]api|request|calls\b|quer(y|ies)|synthetic|\btests?\b"),
          ("storage", r"storage|snapshot|backup|bytes|retention|archive"),
          ("ingest", r"log|metric|span|trace|event|ingest|\brum\b|session|profil"),
          ("compute", r"capacity|compute|credit|hours?\b|instance|cluster|warehouse|host|vcu|cku|serverless|container|elasticsearch|kibana|apm|integrations"))


def kind(product: str, meter: str, unit: str = "") -> str:
    """The kind of meter, from the meter's own name and unit first and the product's only when they say nothing."""
    for text in (f"{meter} {unit}".lower(), (product or "").lower()):
        found = next((k for k, pattern in _RULES if re.search(pattern, text)), None)
        if found:
            return found
    return "other"


def money(n: int, currency: str) -> str:
    with clouds.bill(currency):
        return _money(n)


def unit_money(nanos_per_unit: Decimal, currency: str) -> str:
    """A unit price keeps the digits a small one needs: $0.032 a GB, not $0.03."""
    value = Decimal(nanos_per_unit) / Decimal(10**9)
    places = 2 if value >= 1 else 4 if value >= Decimal("0.0001") else 7
    text = f"{value:,.{places}f}"
    if places > 2:
        text = text.rstrip("0")
        text = text if len(text.split(".")[1]) >= 2 else text + "0" * (2 - len(text.split(".")[1]))
    return clouds.symbol(currency) + text


def amount(q: float) -> str:
    """1440.0 -> '1,440'; 12.054 -> '12.05'."""
    text = f"{q:,.2f}"
    return text.rstrip("0").rstrip(".") if "." in text else text


def _pct(part: int, whole: int) -> str | None:
    return f"{(Decimal(part) * 100 / Decimal(whole)).quantize(Decimal('0.1'))}" if whole else None


def _cents(n: int) -> int:
    return int((Decimal(n) / Decimal(10**7)).to_integral_value())


def status(conn) -> list[dict]:
    kept = {r["vendor"]: dict(r) for r in conn.execute("SELECT vendor, name, source, refreshed_at, error, error_at FROM saas_vendors")}
    days = {r["vendor"]: dict(r) for r in conn.execute("SELECT vendor, MIN(day) AS first, MAX(day) AS last, GROUP_CONCAT(DISTINCT currency) AS currencies "
                                                       "FROM saas_costs GROUP BY vendor")}
    out = []
    for v in [*source.VENDORS, *sorted(k for k in kept if k not in source.VENDORS)]:
        k, d = kept.get(v) or {}, days.get(v) or {}
        configured = v in source.VENDORS and source.configured(v)
        state = ("error" if k.get("error") else "ok" if k.get("refreshed_at") or d.get("first") else "waiting" if configured
                 else "not_connected")
        out.append({"vendor": v, "name": k.get("name") or source.VENDORS.get(v, v), "source": k.get("source") or ("api" if v in source.VENDORS else "file"),
                    "configured": configured, "state": state, "refreshed_at": k.get("refreshed_at"), "error": k.get("error"), "error_at": k.get("error_at"),
                    "first_day": d.get("first"), "last_day": d.get("last"), "currencies": (d.get("currencies") or "").split(",") if d.get("currencies") else []})
    return out


def _rows(conn, start: date, end: date, vendor: str | None) -> list[dict]:
    where, args = ("AND vendor = ?", (vendor,)) if vendor else ("", ())
    return [dict(r) for r in conn.execute(f"SELECT vendor, day, product, meter, resource, paid_from, unit, quantity, nanos, list_nanos, currency "
                                          f"FROM saas_costs WHERE day >= ? AND day < ? {where}", (start.isoformat(), end.isoformat(), *args))]


def view(conn, days: int, today: date, vendor: str | None = None) -> dict:
    """The last `days` days up to today, and the same number of days before them for the change."""
    end = today + timedelta(days=1)
    start = end - timedelta(days=days)
    before = start - timedelta(days=days)
    names = {s["vendor"]: s["name"] for s in status(conn)}
    rows = _rows(conn, before, end, vendor)
    now = [r for r in rows if r["day"] >= start.isoformat()]
    prev = [r for r in rows if r["day"] < start.isoformat()]

    def total(rs, cur):
        return sum(r["nanos"] for r in rs if r["currency"] == cur)

    currencies = sorted({r["currency"] for r in now}, key=lambda c: -total(now, c))
    main = currencies[0] if currencies else "USD"
    totals = [{"currency": c, "nanos": total(now, c), "total": money(total(now, c), c),
               "previous": money(total(prev, c), c) if total(prev, c) else None,
               "change_pct": _pct(total(now, c) - total(prev, c), total(prev, c)) if total(prev, c) else None} for c in currencies]

    # by vendor, within each currency
    by_vendor: dict = {}
    for r in now:
        by_vendor[(r["vendor"], r["currency"])] = by_vendor.get((r["vendor"], r["currency"]), 0) + r["nanos"]
    before_vendor: dict = {}
    for r in prev:
        before_vendor[(r["vendor"], r["currency"])] = before_vendor.get((r["vendor"], r["currency"]), 0) + r["nanos"]
    vendors = [{"vendor": v, "name": names.get(v, v), "currency": c, "nanos": n, "cost": money(n, c), "share": _pct(n, total(now, c)),
                "change_pct": _pct(n - before_vendor.get((v, c), 0), before_vendor[(v, c)]) if before_vendor.get((v, c)) else None}
               for (v, c), n in sorted(by_vendor.items(), key=lambda kv: -kv[1])]

    # every meter, with its quantity and unit price
    meters: dict = {}
    for r in rows:
        k = (r["vendor"], r["product"], r["meter"], r["unit"], r["currency"])
        m = meters.setdefault(k, {"nanos": 0, "before": 0, "quantity": None, "resources": set()})
        if r["day"] >= start.isoformat():
            m["nanos"] += r["nanos"]
            m["resources"].add(r["resource"])
            if r["quantity"] is not None:
                m["quantity"] = (m["quantity"] or 0) + r["quantity"]
        else:
            m["before"] += r["nanos"]
    meter_rows = []
    for (v, p, me, unit, c), m in meters.items():
        if not m["nanos"] and not m["quantity"]:
            continue  # a free meter with a quantity (Elastic's data in) still shows
        q = m["quantity"]
        price = Decimal(m["nanos"]) / Decimal(str(q)) if q else None
        meter_rows.append({"vendor": v, "name": names.get(v, v), "product": p, "meter": me, "kind": kind(p, me, unit), "unit": unit, "currency": c,
                           "quantity": round(q, 3) if q is not None else None, "unit_price": unit_money(price, c) if price else None,
                           "nanos": m["nanos"], "cost": money(m["nanos"], c), "share": _pct(m["nanos"], total(now, c)),
                           "change_pct": _pct(m["nanos"] - m["before"], m["before"]) if m["before"] else None, "resources": len(m["resources"])})
    meter_rows.sort(key=lambda x: -x["nanos"])

    # the same kinds of meter across vendors (main currency)
    kinds = []
    for k in KINDS:
        part = [x for x in meter_rows if x["kind"] == k and x["currency"] == main]
        if not part:
            continue
        per_vendor: dict = {}
        for x in part:
            pv = per_vendor.setdefault(x["vendor"], {"vendor": x["vendor"], "name": x["name"], "nanos": 0, "quantities": {}})
            pv["nanos"] += x["nanos"]
            if x["quantity"] is not None and x["unit"]:
                pv["quantities"][x["unit"]] = pv["quantities"].get(x["unit"], 0) + x["quantity"]
        n = sum(x["nanos"] for x in part)
        kinds.append({"kind": k, "label": KIND_TEXT[k], "nanos": n, "cost": money(n, main), "share": _pct(n, total(now, main)),
                      "vendors": sorted(({**pv, "cost": money(pv["nanos"], main),
                                          "quantity": ", ".join(f"{amount(q)} {u}" for u, q in pv["quantities"].items()) or None}
                                         for pv in per_vendor.values()), key=lambda x: -x["nanos"])})

    by_resource: dict = {}
    for r in now:
        if r["resource"]:
            key = (r["vendor"], r["resource"], r["currency"])
            by_resource[key] = by_resource.get(key, 0) + r["nanos"]
    resources = [{"vendor": v, "name": names.get(v, v), "resource": res, "currency": c, "nanos": n, "cost": money(n, c), "share": _pct(n, total(now, c))}
                 for (v, res, c), n in sorted(by_resource.items(), key=lambda kv: -kv[1])][:500]

    paid: dict = {}
    for r in now:
        if r["currency"] == main and r["paid_from"]:
            paid[r["paid_from"]] = paid.get(r["paid_from"], 0) + r["nanos"]

    # by day, stacked: by vendor for the whole workspace, by meter for one vendor (the six largest and the rest)
    day_list = [(start + timedelta(days=i)).isoformat() for i in range(days)]
    if vendor:
        top = [(x["product"], x["meter"]) for x in meter_rows if x["currency"] == main][:6]
        label = {t: f"{t[1]}" for t in top}
        def key_of(r):
            return (r["product"], r["meter"]) if (r["product"], r["meter"]) in label else ("", "Other meters")
        label[("", "Other meters")] = "Other meters"
    else:
        top = [x["vendor"] for x in vendors if x["currency"] == main]
        label = {v: names.get(v, v) for v in top}
        def key_of(r):
            return r["vendor"]
    per_day: dict = {}
    for r in now:
        if r["currency"] == main:
            k = key_of(r)
            per_day[(k, r["day"])] = per_day.get((k, r["day"]), 0) + r["nanos"]
    series = []
    for k, text in label.items():
        values = [_cents(per_day.get((k, d), 0)) for d in day_list]
        part = sum(per_day.get((k, d), 0) for d in day_list)
        if part:
            series.append({"key": "|".join(k) if isinstance(k, tuple) else k, "name": text, "values_cents": values,
                           "total": str(Decimal(part) / Decimal(10**9)), "share_pct": _pct(part, total(now, main))})

    # this month so far, and the last 7 days' pace for the days left (main currency)
    month = today.replace(day=1)
    month_rows = [r for r in _rows(conn, month, end, vendor) if r["currency"] == main]
    so_far = sum(r["nanos"] for r in month_rows)
    week = sum(r["nanos"] for r in now if r["currency"] == main and r["day"] > (today - timedelta(days=7)).isoformat())
    left = ((month + timedelta(days=32)).replace(day=1) - today).days - 1
    forecast = so_far + week * left // 7 if month_rows else None

    movers = []
    recent, earlier = {}, {}
    for r in rows:
        k = (r["vendor"], r["meter"], r["currency"])
        if r["day"] > (today - timedelta(days=7)).isoformat():
            recent[k] = recent.get(k, 0) + r["nanos"]
        elif r["day"] > (today - timedelta(days=14)).isoformat():
            earlier[k] = earlier.get(k, 0) + r["nanos"]
    for k in set(recent) | set(earlier):
        n, o = recent.get(k, 0), earlier.get(k, 0)
        if n - o >= 10**9 and (not o or (n - o) * 4 >= o):  # at least one unit of currency and a quarter more
            v, me, c = k
            movers.append({"vendor": v, "name": names.get(v, v), "meter": me, "nanos": n - o,
                           "text": f"{names.get(v, v)} {me}: {money(n, c)} in the last 7 days, against {money(o, c)} the 7 days before." if o
                           else f"{names.get(v, v)} {me}: {money(n, c)} in the last 7 days, new this week."})
    movers.sort(key=lambda m: -m["nanos"])

    return {"days": days, "start": start.isoformat(), "end": end.isoformat(), "vendor": vendor, "has_data": bool(now),
            "currency": main, "currencies": currencies, "totals": totals, "vendors": vendors, "meters": meter_rows[:1000], "kinds": kinds,
            "resources": resources, "paid": [{"paid_from": p, "nanos": n, "cost": money(n, main), "share": _pct(n, total(now, main))}
                                             for p, n in sorted(paid.items(), key=lambda kv: -kv[1])],
            "on_demand": money(paid.get("on demand", 0), main) if paid.get("on demand") else None,
            "chart": {"kind": "explore", "chart": "stacked", "title": "SaaS spend by day", "buckets": day_list, "series": series,
                      "bucket_totals_cents": [sum(se["values_cents"][i] for se in series) for i in range(days)]},
            "month": month.isoformat(), "so_far": money(so_far, main) if month_rows else None,
            "forecast": money(forecast, main) if forecast is not None else None, "movers": movers[:6]}
