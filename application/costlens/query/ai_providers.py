"""What the AI providers workspace shows: Anthropic and OpenAI spend and tokens, from the rows the provider reports put in the database.

Both providers bill in US dollars, so their amounts may be added. Code does the sums in integer nano-dollars; a provider with no rows
for the period reads "no data", never zero.
"""
from __future__ import annotations

from datetime import date, timedelta
from decimal import Decimal

from ..ingest import ai_providers as source
from .money_text import money

KIND_TEXT = {"input": "Input tokens", "output": "Output tokens", "cache_read": "Cache reads", "cache_write": "Cache writes",
             "web_search": "Web search", "code_execution": "Code execution", "other": "Other"}


def _pct(part: int, whole: int) -> str | None:
    return f"{(Decimal(part) * 100 / Decimal(whole)).quantize(Decimal('0.1'))}" if whole else None


def _cents(nanos: int) -> int:
    return int((Decimal(nanos) / Decimal(10**7)).to_integral_value())


def status(conn) -> list[dict]:
    kept = {r["provider"]: dict(r) for r in conn.execute("SELECT provider, refreshed_at, error, error_at FROM ai_provider_status")}
    days = {r["provider"]: (r["first"], r["last"]) for r in conn.execute("SELECT provider, MIN(day) AS first, MAX(day) AS last FROM ai_provider_costs GROUP BY provider")}
    out = []
    for p, name in source.PROVIDERS.items():
        k, (first, last) = kept.get(p) or {}, days.get(p, (None, None))
        configured = source.configured(p)
        state = ("error" if k.get("error") else "ok" if k.get("refreshed_at") or first else "waiting") if configured else ("ok" if first else "not_connected")
        out.append({"provider": p, "name": name, "configured": configured, "state": state, "refreshed_at": k.get("refreshed_at"),
                    "error": k.get("error"), "error_at": k.get("error_at"), "first_day": first, "last_day": last})
    return out


def view(conn, days: int, today: date, provider: str | None = None) -> dict:
    """The last `days` days up to today, and the same number of days before them for the change."""
    end = today + timedelta(days=1)
    start = end - timedelta(days=days)
    before = start - timedelta(days=days)
    where, args = ("AND provider = ?", (provider,)) if provider else ("", ())
    rows = [dict(r) for r in conn.execute(f"SELECT provider, day, model, project, kind, nanos FROM ai_provider_costs WHERE day >= ? AND day < ? {where}",
                                          (before.isoformat(), end.isoformat(), *args))]
    now = [r for r in rows if r["day"] >= start.isoformat()]
    previous = sum(r["nanos"] for r in rows if r["day"] < start.isoformat())
    usage = [dict(r) for r in conn.execute(f"SELECT provider, day, model, project, kind, tokens FROM ai_provider_usage WHERE day >= ? AND day < ? {where}",
                                           (start.isoformat(), end.isoformat(), *args))]
    total = sum(r["nanos"] for r in now)
    providers = [p for p in source.PROVIDERS if not provider or p == provider]

    def group(keys, rows_, value="nanos"):
        out: dict = {}
        for r in rows_:
            k = tuple(r[x] for x in keys)
            out[k] = out.get(k, 0) + r[value]
        return out

    by_provider = group(("provider",), now)
    by_model = group(("provider", "model"), now)
    by_project = group(("provider", "project"), now)
    by_kind = group(("kind",), now)
    tokens = group(("provider", "model", "kind"), usage, "tokens")
    token_kinds = group(("kind",), usage, "tokens")
    day_list = [(start + timedelta(days=i)).isoformat() for i in range(days)]
    per_day = group(("provider", "day"), now)
    series = []
    for p in providers:
        values = [_cents(per_day.get((p, d), 0)) for d in day_list]
        part = by_provider.get((p,), 0)
        series.append({"key": p, "name": source.PROVIDERS[p], "values_cents": values, "total": str(Decimal(part) / Decimal(10**9)), "share_pct": _pct(part, total)})
    inp, cached = token_kinds.get(("input",), 0), token_kinds.get(("cache_read",), 0)
    return {
        "days": days, "start": start.isoformat(), "end": end.isoformat(), "provider": provider,
        "has_data": bool(now), "total_nanos": total, "total": money(total) if now else None,
        "previous": money(previous) if previous else None, "change_pct": _pct(total - previous, previous) if previous and now else None,
        "by_provider": [{"provider": p, "name": source.PROVIDERS[p], "nanos": by_provider.get((p,), 0), "cost": money(by_provider.get((p,), 0)),
                         "share": _pct(by_provider.get((p,), 0), total)} for p in providers if by_provider.get((p,))],
        "chart": {"kind": "explore", "chart": "stacked", "title": "AI provider spend by day", "buckets": day_list,
                  "series": series, "bucket_totals_cents": [sum(se["values_cents"][i] for se in series) for i in range(days)]},
        "by_model": sorted(({"provider": p, "name": source.PROVIDERS[p], "model": m or "(no model)", "nanos": n, "cost": money(n), "share": _pct(n, total),
                             "input": tokens.get((p, m, "input"), 0), "output": tokens.get((p, m, "output"), 0),
                             "cache_read": tokens.get((p, m, "cache_read"), 0), "cache_write": tokens.get((p, m, "cache_write"), 0),
                             "requests": tokens.get((p, m, "requests"))} for (p, m), n in by_model.items()), key=lambda r: (-r["nanos"], r["model"])),
        "by_project": sorted(({"provider": p, "name": source.PROVIDERS[p], "project": j, "nanos": n, "cost": money(n), "share": _pct(n, total)}
                              for (p, j), n in by_project.items()), key=lambda r: (-r["nanos"], r["project"])),
        "by_kind": sorted(({"kind": k, "label": KIND_TEXT.get(k, k), "nanos": n, "cost": money(n), "share": _pct(n, total)} for (k,), n in by_kind.items()),
                          key=lambda r: -r["nanos"]),
        "tokens": {"input": inp, "output": token_kinds.get(("output",), 0), "cache_read": cached, "cache_write": token_kinds.get(("cache_write",), 0),
                   "requests": token_kinds.get(("requests",)), "cached_share": _pct(cached, inp + cached)},
    }
