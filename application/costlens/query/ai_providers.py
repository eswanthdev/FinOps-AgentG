"""What the AI providers workspace shows: Anthropic and OpenAI spend and tokens, from the rows the provider reports put in the database.

Both providers bill in US dollars, so their amounts may be added. Code does the sums in integer nano-dollars; a provider with no rows
for the period reads "no data", never zero.
"""
from __future__ import annotations

from datetime import date, timedelta
import math
import os
from decimal import Decimal

from ..ingest import ai_providers as source
from .money_text import money

KIND_TEXT = {"input": "Input tokens", "output": "Output tokens", "cache_read": "Cache reads", "cache_write": "Cache writes",
             "web_search": "Web search", "code_execution": "Code execution", "seats": "Seats", "ai_credits": "AI credits",
             "usage": "Usage beyond the plan", "other": "Other"}
IDLE_DAYS = 30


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
        state = ("error" if k.get("error") else "ok" if k.get("refreshed_at") or first else "waiting") if configured else ("ok" if first or k.get("refreshed_at") else "not_connected")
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
        if not part and not provider:
            continue  # a provider with nothing in the period stays out of the picture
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
        "by_model": sorted(({"provider": p, "name": source.PROVIDERS[p], "model": m or "Not by model (seats and other charges)", "nanos": n, "cost": money(n), "share": _pct(n, total),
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


def tools(conn, today: date, provider: str | None = None, people: int = 500) -> list[dict]:
    """Each seat-based tool: seats held, used in the last 30 days, idle, and what the idle seats (and, for Microsoft 365 Copilot, licences
    bought but not given to anyone) cost a month at the seat price. A seat given out in the last 30 days and not used yet is new, not idle."""
    since = (today - timedelta(days=IDLE_DAYS)).isoformat()
    out = []
    for p in source.TOOLS:
        if provider and p != provider:
            continue
        summary = conn.execute("SELECT * FROM ai_tool_summary WHERE provider = ?", (p,)).fetchone()
        seats = [dict(r) for r in conn.execute("SELECT user, plan, assigned_at, last_active, ending FROM ai_tool_seats WHERE provider = ? ORDER BY user", (p,))]
        if not summary and not seats:
            continue
        summary = dict(summary) if summary else {}
        used = [x for x in seats if x["last_active"] and x["last_active"][:10] >= since]
        new = [x for x in seats if x not in used and x["assigned_at"] and x["assigned_at"][:10] >= since]
        idle = sorted((x for x in seats if x not in used and x not in new), key=lambda x: (x["last_active"] or "", x["user"]))
        price = summary.get("seat_price_nanos")
        held = summary.get("seats") or len(seats)
        unassigned = max(0, (summary.get("bought") or 0) - held) if summary.get("bought") else 0
        waste = price * (len(idle) + unassigned) if price else None
        out.append({"provider": p, "name": source.PROVIDERS[p], "plan": summary.get("plan") or "", "seats": held, "bought": summary.get("bought"),
                    "unassigned": unassigned, "used": len(used), "new": len(new), "idle": len(idle), "used_share": _pct(len(used), len(seats)),
                    "seat_price": money(price) if price else None, "price_source": summary.get("price_source"),
                    "monthly": money(price * held) if price else None, "idle_monthly_nanos": waste, "idle_monthly": money(waste) if waste else None,
                    "note": summary.get("note"), "idle_people": [{**x, "ending": x["ending"]} for x in idle[:people]], "more_idle": max(0, len(idle) - people)})
    return out


# ---------------------------------------------------------------- the whole picture: one AI bill, adoption, models, people, what moved

import re  # noqa: E402

FAMILIES = (("Claude", r"claude|opus|sonnet|haiku"), ("GPT and o-series", r"gpt|^o\d|chatgpt|codex"), ("Gemini", r"gemini"),
            ("Grok", r"grok"), ("Mistral", r"mistral|codestral|ministral"), ("Llama", r"llama"))
TOP_TIER = re.compile(r"opus|gpt-5(?!.*(mini|nano))|gpt-4\.5|(^|[^a-z])o1(?!-mini)|(^|[^a-z])o3(?!-mini)|gemini-[\d.]+-pro|grok-4(?!.*fast)", re.I)
PER_SEAT = ("seats",)


def family(model: str) -> str:
    m = (model or "").lower()
    if not m:
        return "Not by model"
    return next((name for name, pattern in FAMILIES if re.search(pattern, m)), "Other models")


def identity(user: str) -> str:
    """One name for a person across tools: the email in lower case. A GitHub login is kept as it is: it matches only when it is an email."""
    return (user or "").strip().lower()


def _sum(conn, sql: str, args=()) -> list[dict]:
    return [dict(r) for r in conn.execute(sql, args)]


def change(conn, days: int, today: date, provider: str | None = None) -> dict | None:
    """Why the spend of the last `days` days differs from the `days` before them (`ai_change.explain`). None without an earlier period."""
    from . import ai_change
    end = today + timedelta(days=1)
    start = end - timedelta(days=days)
    first = start - timedelta(days=days)
    where, args = ("AND provider = ?", (provider,)) if provider else ("", ())
    span = (first.isoformat(), end.isoformat(), *args)
    costs = _sum(conn, f"SELECT provider, day >= '{start.isoformat()}' AS late, model, kind, SUM(nanos) AS nanos FROM ai_provider_costs WHERE day >= ? AND day < ? {where} GROUP BY 1, 2, 3, 4", span)
    usage = {(r["provider"], r["late"], r["model"], r["kind"]): r["tokens"] for r in _sum(
        conn, f"SELECT provider, day >= '{start.isoformat()}' AS late, model, kind, SUM(tokens) AS tokens FROM ai_provider_usage WHERE day >= ? AND day < ? {where} GROUP BY 1, 2, 3, 4", span)}
    if not any(not r["late"] for r in costs) or not any(r["late"] for r in costs):
        return None  # one of the two periods has no report: there is nothing to compare
    name = lambda r: (r["model"] or "") if provider or not r["model"] else f"{source.PROVIDERS[r['provider']]} {r['model']}"  # noqa: E731
    lines = lambda late: [{"model": name(r), "kind": r["kind"], "nanos": r["nanos"], "tokens": usage.get((r["provider"], r["late"], r["model"], r["kind"]))}  # noqa: E731
                          for r in costs if bool(r["late"]) == late]
    # requests are counted by some providers only: the volume is split by them only where every provider with token lines counts them, in both periods
    with_tokens = {(p, late) for (p, late, _m, k), n in usage.items() if k in ai_change.TOKEN and n}
    asked = {}
    for (p, late, _m, k), n in usage.items():
        if k == "requests":
            asked[(p, late)] = asked.get((p, late), 0) + n
    requests = (sum(n for (_p, late), n in asked.items() if not late), sum(n for (_p, late), n in asked.items() if late)) if with_tokens and with_tokens <= set(asked) else None
    found = ai_change.explain(lines(False), lines(True), requests)
    return {**found, "days": days, "start": start.isoformat(), "end": end.isoformat(), "before_start": first.isoformat()}


def insights(conn, days: int, today: date) -> dict:
    """Everything the AI providers overview shows beyond the provider lines: what is paid per use and per seat, a month-end forecast,
    the model families across every provider, each tool's adoption and cost per active user, and what moved in the last 7 days."""
    end = today + timedelta(days=1)
    start = end - timedelta(days=days)
    rows = _sum(conn, "SELECT provider, day, model, project, kind, nanos FROM ai_provider_costs WHERE day >= ? AND day < ?", ((start - timedelta(days=days)).isoformat(), end.isoformat()))
    now = [r for r in rows if r["day"] >= start.isoformat()]
    seat = sum(r["nanos"] for r in now if r["kind"] in PER_SEAT)
    use = sum(r["nanos"] for r in now) - seat

    # month-end forecast: this month so far, plus the last 7 days' daily average for the days left
    month = today.replace(day=1)
    so_far = sum(r["nanos"] for r in rows if r["day"] >= month.isoformat())
    week = sum(r["nanos"] for r in rows if r["day"] > (today - timedelta(days=7)).isoformat())
    next_month = (month + timedelta(days=32)).replace(day=1)
    left = (next_month - today).days - 1
    forecast = so_far + week * left // 7 if rows else None

    fam: dict = {}
    top = 0
    for r in now:
        if r["kind"] in PER_SEAT:
            continue
        f = family(r["model"])
        fam[f] = fam.get(f, 0) + r["nanos"]
        top += r["nanos"] if TOP_TIER.search(r["model"] or "") else 0
    by_model_use = sum(fam.values())

    tools = {t["provider"]: t for t in _tool_numbers(conn, today, now)}

    movers = []
    a, b = (today - timedelta(days=6)).isoformat(), (today - timedelta(days=13)).isoformat()
    for keys, label in ((("provider", "project"), "project"), (("provider", "model"), "model")):
        recent, before = {}, {}
        for r in rows:
            k = tuple(r[x] for x in keys)
            if r["day"] >= a:
                recent[k] = recent.get(k, 0) + r["nanos"]
            elif r["day"] >= b:
                before[k] = before.get(k, 0) + r["nanos"]
        for k in set(recent) | set(before):
            if not k[1] and label == "project":
                continue  # no project: the model line says it
            n, o = recent.get(k, 0), before.get(k, 0)
            if n - o >= 10**9 and (not o or (n - o) * 5 >= o):  # at least $1 and a fifth more
                name = k[1] or ("seats" if label == "model" else "default")
                movers.append({"provider": k[0], "name": source.PROVIDERS[k[0]], "what": label, "key": name, "now_nanos": n, "before_nanos": o,
                               "text": f"{source.PROVIDERS[k[0]]} {label} {name}: {money(n)} in the last 7 days, against {money(o)} the 7 days before."
                               if o else f"{source.PROVIDERS[k[0]]} {label} {name}: {money(n)} in the last 7 days, new this week."})
    movers.sort(key=lambda m: -(m["now_nanos"] - m["before_nanos"]))
    return {
        "per_use_nanos": use, "per_use": money(use) if now else None, "per_seat_nanos": seat, "per_seat": money(seat) if seat else None,
        "seat_estimates": [{"provider": t["provider"], "name": t["name"], "monthly": t["seat_estimate"], "price_source": t["price_source"]}
                           for t in tools.values() if t["seat_estimate"]],
        "month": month.isoformat(), "so_far": money(so_far) if rows else None, "forecast_nanos": forecast, "forecast": money(forecast) if forecast is not None else None,
        "families": sorted(({"family": f, "nanos": n, "cost": money(n), "share": _pct(n, by_model_use)} for f, n in fam.items() if n), key=lambda x: -x["nanos"]),
        "top_tier": money(top) if top else None, "top_tier_share": _pct(top, by_model_use),
        "adoption": list(tools.values()), "movers": movers[:6],
        "heatmap": heatmap(conn, today), "concentration": concentration(conn, days, today),
    }


def _tool_numbers(conn, today: date, now: list[dict]) -> list[dict]:
    """Each seat tool's funnel (bought, given out, used in 30 days, used in 7) and its cost per person who used it."""
    out = []
    for t in tools(conn, today, people=0):
        seats = _sum(conn, "SELECT last_active FROM ai_tool_seats WHERE provider = ?", (t["provider"],))
        week = sum(1 for x in seats if x["last_active"] and x["last_active"][:10] > (today - timedelta(days=7)).isoformat())
        billed = sum(r["nanos"] for r in now if r["provider"] == t["provider"])
        billed_seats = sum(r["nanos"] for r in now if r["provider"] == t["provider"] and r["kind"] in PER_SEAT)
        summary = conn.execute("SELECT seat_price_nanos FROM ai_tool_summary WHERE provider = ?", (t["provider"],)).fetchone()
        price = summary["seat_price_nanos"] if summary else None
        monthly = billed if billed_seats else billed + (price * t["seats"] if price else 0)  # seats from the bill, or seat price × seats held
        out.append({**{k: t[k] for k in ("provider", "name", "seats", "bought", "used", "idle", "unassigned", "price_source", "used_share")},
                    "used_week": week, "regular": regular_users(conn, t["provider"], today), "billed_seats": bool(billed_seats), "monthly": money(monthly) if monthly else None,
                    "seat_estimate": money(price * t["seats"]) if price and t["seats"] and not billed_seats else None,
                    "per_active": money(monthly // t["used"]) if monthly and t["used"] else None,
                    "per_seat": money(monthly // t["seats"]) if monthly and t["seats"] else None})
    return out


def people(conn) -> list[dict]:
    """One line per person with every AI seat they hold and when they last used each, people with several tools first."""
    by: dict = {}
    for r in _sum(conn, "SELECT provider, user, plan, last_active FROM ai_tool_seats"):
        by.setdefault(identity(r["user"]), []).append({"provider": r["provider"], "name": source.PROVIDERS[r["provider"]], "plan": r["plan"], "last_active": r["last_active"]})
    return sorted(({"person": p, "tools": sorted(t, key=lambda x: x["provider"])} for p, t in by.items()), key=lambda x: (-len(x["tools"]), x["person"]))


def recommendations(conn, today: date, clouds_context=None) -> dict:
    """What to change, with money. Idle seats are counted; the rest are estimates to test first and are shown apart, never added to them:
    each of them would lower the same spend."""
    cards = []
    since = (today - timedelta(days=IDLE_DAYS)).isoformat()
    for t in tools(conn, today):
        n = t["idle"] + t["unassigned"]
        if not n:
            continue
        cards.append({"id": f"ai-idle-{t['provider']}", "kind": "idle_seats", "provider": t["provider"], "name": t["name"], "counted": True,
                      "title": f"{n} {t['name']} seat{'s' if n != 1 else ''} nobody used in 30 days",
                      "action": "Take the seats back" + (", and stop buying licences nobody is given" if t["unassigned"] else ""),
                      "why": (f"{t['idle']} of {t['seats']} seats had no use in the last 30 days" + (f"; {t['unassigned']} licences are bought but not given to anyone" if t["unassigned"] else "") + "."),
                      "monthly_nanos": t["idle_monthly_nanos"], "monthly": t["idle_monthly"],
                      "basis": ("At the seat price from the bill." if t["price_source"] == "bill" else "At the list price, before any discount." if t["price_source"] == "list"
                                else "At the seat price you set." if t["price_source"] == "set" else "Not priced: set the seat price to see the money."),
                      "people": [x["user"] for x in t["idle_people"][:20]], "people_label": "Idle"})
    # one tool per person: the same person holds two coding assistants and used only one of them
    two = []
    for p in people(conn):
        held = {x["provider"]: x for x in p["tools"] if x["provider"] in ("github_copilot", "cursor")}
        if len(held) == 2:
            used = [k for k, x in held.items() if x["last_active"] and x["last_active"][:10] >= since]
            if len(used) == 1:
                two.append({"person": p["person"], "keep": source.PROVIDERS[used[0]], "drop": source.PROVIDERS[next(k for k in held if k not in used)]})
    if two:
        cards.append({"id": "ai-two-tools", "kind": "two_tools", "counted": False, "provider": None, "name": "GitHub Copilot and Cursor",
                      "title": f"{len(two)} {'people hold' if len(two) != 1 else 'person holds'} both GitHub Copilot and Cursor and use only one",
                      "action": "Keep the tool each person uses and take back the other seat",
                      "why": "Both are coding assistants. The seat they leave unused is already in that tool's idle seats, so its money is counted there once.",
                      "monthly_nanos": None, "monthly": None, "basis": "Included in the idle seats above.", "pairs": two[:50]})
    # prompt caching and cheaper models, from the last 30 days of the API providers' own prices
    start = (today - timedelta(days=29)).isoformat()
    cost = {}
    for r in _sum(conn, "SELECT provider, model, kind, SUM(nanos) AS n FROM ai_provider_costs WHERE day >= ? AND provider IN ('anthropic', 'openai') GROUP BY 1, 2, 3", (start,)):
        cost.setdefault((r["provider"], r["model"]), {})[r["kind"]] = r["n"]
    toks = {}
    for r in _sum(conn, "SELECT provider, model, kind, SUM(tokens) AS n FROM ai_provider_usage WHERE day >= ? AND provider IN ('anthropic', 'openai') GROUP BY 1, 2, 3", (start,)):
        toks.setdefault((r["provider"], r["model"]), {})[r["kind"]] = r["n"]
    for (prov, model), c in sorted(cost.items(), key=lambda kv: -kv[1].get("input", 0)):
        t = toks.get((prov, model), {})
        inp, read = t.get("input", 0), t.get("cache_read", 0)
        if not model or c.get("input", 0) < 10 * 10**9 or not inp or read > (inp + read) // 5:
            continue  # under $10 of input a month, or a fifth or more already read from cache
        per_in = Decimal(c["input"]) / inp
        ratio = (Decimal(c["cache_read"]) / read / per_in) if read and c.get("cache_read") else None
        saving = int(Decimal(c["input"]) / 2 * (1 - ratio)) if ratio is not None and ratio < 1 else None
        cards.append({"id": f"ai-cache-{prov}-{model}", "kind": "caching", "provider": prov, "name": source.PROVIDERS[prov], "counted": False, "model": model,
                      "title": f"{model} reads only {_pct(read, inp + read)}% of its input from the cache" if read else f"{model} reads none of its input from the cache",
                      "action": "Put the parts of the prompt that repeat (instructions, documents, tools) first and mark them for caching",
                      "why": f"{money(c['input'])} of input in the last 30 days. Cached input is billed at about {round(ratio * 100)}% of the input price on your bill." if ratio is not None
                      else f"{money(c['input'])} of input in the last 30 days, with almost none read from the cache.",
                      "monthly_nanos": saving, "monthly": money(saving) if saving else None,
                      "basis": "Up to this much a month if half of the input were read from the cache instead. It depends on prompts repeating." if saving
                      else "Not priced: the bill has no cache reads for this model yet to price them from."})
    for (prov, model), c in cost.items():
        spent = sum(c.values())
        if not model or not TOP_TIER.search(model) or spent < 50 * 10**9:
            continue
        t = toks.get((prov, model), {})
        sibling = max(((m, sum(v.values())) for (p2, m), v in cost.items() if p2 == prov and m and not TOP_TIER.search(m) and family(m) == family(model)),
                      key=lambda x: x[1], default=None)
        estimate = ratio = None
        if sibling:  # the smaller model's input price per token next to this one's, both from your own bill, applied to all of this spend
            s_in, s_tok = cost.get((prov, sibling[0]), {}).get("input", 0), toks.get((prov, sibling[0]), {}).get("input", 0)
            m_in, m_tok = c.get("input", 0), t.get("input", 0)
            if s_in and s_tok and m_in and m_tok:
                ratio = (Decimal(s_in) / s_tok) / (Decimal(m_in) / m_tok)
                estimate = int(Decimal(spent) * (1 - ratio)) if ratio < 1 else None
        short = t.get("input") and t.get("output", 0) * 10 < t["input"]
        cards.append({"id": f"ai-model-{prov}-{model}", "kind": "cheaper_model", "provider": prov, "name": source.PROVIDERS[prov], "counted": False, "model": model,
                      "title": f"{money(spent)} on {model} in 30 days",
                      "action": f"Try {sibling[0]} on a sample of real requests" if sibling else "Try a smaller model of the same family on a sample of real requests",
                      "why": ("Answers are short next to the input, a pattern smaller models often handle. " if short else "") +
                             "Judge it on the finished task, not the price per token: a smaller model that needs more turns can cost more.",
                      "monthly_nanos": estimate if estimate and estimate > 0 else None, "monthly": money(estimate) if estimate and estimate > 0 else None,
                      "basis": f"If the same work cost what {sibling[0]} costs you: its input price on your bill is {round(ratio * 100)}% of this model's. Quality must be tested first." if estimate and estimate > 0
                      else "Not priced: no smaller model of this family on your bill to price from."})
    cards += _people_cards(conn, today) + _batch_cards(conn, today, cost) + _commitment_cards(cost, clouds_context)
    counted = sum(c["monthly_nanos"] or 0 for c in cards if c["counted"])
    possible = max((c["monthly_nanos"] or 0 for c in cards if not c["counted"]), default=0)
    return {"cards": cards, "counted_nanos": counted, "counted": money(counted) if counted else None,
            "possible_top": money(possible) if possible else None}



# ---------------------------------------------------------------- use over time, who spends, and the advice that needs them

REGULAR_WEEKDAYS = 10  # a regular user was active on at least half the weekdays of the last four weeks
LIGHT_DAYS = 3  # a light user was active on 1 to 3 days in 30
WEEKS = 8


def _days_by_user(conn, provider: str, since: str) -> dict:
    out: dict = {}
    for r in conn.execute("SELECT user, day FROM ai_tool_days WHERE provider = ? AND day >= ?", (provider, since)):
        out.setdefault(identity(r["user"]), set()).add(r["day"])
    return out


def regular_users(conn, provider: str, today: date) -> int | None:
    """People active on at least half the weekdays of the last four weeks. None when the tool does not say who was active each day."""
    since = today - timedelta(days=27)
    if not conn.execute("SELECT 1 FROM ai_tool_days WHERE provider = ? LIMIT 1", (provider,)).fetchone():
        return None
    by = _days_by_user(conn, provider, since.isoformat())
    return sum(1 for days in by.values() if sum(1 for d in days if date.fromisoformat(d).weekday() < 5) >= REGULAR_WEEKDAYS)


def _daily(conn, provider: str, since: str) -> dict:
    """People active each day: as the tool counts them, or counted from who was active."""
    found = {r["day"]: r["active"] for r in conn.execute("SELECT day, active FROM ai_tool_daily WHERE provider = ? AND day >= ?", (provider, since))}
    if found:
        return found
    return {r["day"]: r["n"] for r in conn.execute("SELECT day, COUNT(DISTINCT lower(user)) AS n FROM ai_tool_days WHERE provider = ? AND day >= ? GROUP BY day", (provider, since))}


def heatmap(conn, today: date) -> list[dict]:
    """Each seat tool's people active per day over the last eight weeks, Monday to Sunday, as a share of the seats held: whether use is
    growing or fading after a rollout."""
    start = today - timedelta(days=today.weekday() + 7 * (WEEKS - 1))
    out = []
    for p in source.TOOLS:
        counts = _daily(conn, p, start.isoformat())
        if not counts:
            continue
        summary = conn.execute("SELECT seats FROM ai_tool_summary WHERE provider = ?", (p,)).fetchone()
        seats = (summary["seats"] if summary else None) or conn.execute("SELECT COUNT(*) FROM ai_tool_seats WHERE provider = ?", (p,)).fetchone()[0]
        known = (min(counts), max(counts))  # a day inside what the tool reported, with nobody on it, had nobody active
        weeks = []
        for w in range(WEEKS):
            days = []
            for i in range(7):
                d = start + timedelta(days=7 * w + i)
                n = counts.get(d.isoformat(), 0 if known[0] <= d.isoformat() <= known[1] else None)
                days.append(None if d > today or n is None else {"day": d.isoformat(), "active": n, "share": _pct(n, seats) if seats else None,
                                                                 "level": min(4, (n * 5 // seats) if seats else 0)})
            weeks.append({"start": (start + timedelta(days=7 * w)).isoformat(), "days": days})
        weekday_avg = []
        for w in weeks:  # weekdays only: weekends say little about adoption
            vals = [c["active"] for c in w["days"][:5] if c]
            weekday_avg.append(sum(vals) / len(vals) if vals else None)
        averages = [x for x in weekday_avg if x is not None]
        trend = None
        if len(averages) >= 4:
            first, last = sum(averages[:2]) / 2, sum(averages[-2:]) / 2
            if first and abs(last - first) / first >= 0.1:
                trend = f"Weekday use {'rose' if last > first else 'fell'} from about {round(first)} to {round(last)} people a day."
            else:
                trend = f"Weekday use held at about {round(last)} people a day."
        out.append({"provider": p, "name": source.PROVIDERS[p], "seats": seats, "weeks": weeks, "trend": trend})
    return out


def _top_share(values: dict) -> dict | None:
    """What the top tenth (at least one) of the names spent, as a share of all of it. Only for five names or more."""
    items = sorted(((k, v) for k, v in values.items() if v > 0), key=lambda kv: -kv[1])
    if len(items) < 5:
        return None
    k = max(1, math.ceil(len(items) / 10))
    total, top = sum(v for _, v in items), sum(v for _, v in items[:k])
    return {"count": len(items), "top": k, "share": _pct(top, total), "spend": money(top), "names": [{"name": n, "cost": money(v)} for n, v in items[:k]]}


def concentration(conn, days: int, today: date) -> dict:
    """How much of the per-use spend comes from the top tenth of projects, and of people where a tool says who spent it."""
    end = today + timedelta(days=1)
    start = (end - timedelta(days=days)).isoformat()
    projects: dict = {}
    for r in conn.execute("SELECT provider, project, SUM(nanos) AS n FROM ai_provider_costs WHERE day >= ? AND day < ? AND kind != 'seats' "
                          "GROUP BY provider, project", (start, end.isoformat())):
        projects[f"{source.PROVIDERS[r['provider']]} {r['project'] or 'default'}"] = r["n"]
    people: dict = {}
    for r in conn.execute("SELECT user, SUM(nanos) AS n FROM ai_user_spend WHERE day >= ? AND day < ? GROUP BY lower(user)", (start, end.isoformat())):
        people[identity(r["user"])] = r["n"]
    return {"projects": _top_share(projects), "people": _top_share(people)}


def _people_cards(conn, today: date) -> list[dict]:
    cards = []
    since = (today - timedelta(days=IDLE_DAYS - 1)).isoformat()
    for p in source.TOOLS:
        if not conn.execute("SELECT 1 FROM ai_tool_days WHERE provider = ? LIMIT 1", (p,)).fetchone():
            continue
        by = _days_by_user(conn, p, since)
        holders = {identity(r["user"]) for r in conn.execute("SELECT user FROM ai_tool_seats WHERE provider = ?", (p,))}
        light = sorted((u, len(d)) for u, d in by.items() if u in holders and 0 < len(d) <= LIGHT_DAYS)
        if not light:
            continue
        row = conn.execute("SELECT seat_price_nanos, price_source FROM ai_tool_summary WHERE provider = ?", (p,)).fetchone()
        price = row["seat_price_nanos"] if row else None
        monthly = price * len(light) if price else None
        cards.append({"id": f"ai-light-{p}", "kind": "light_users", "provider": p, "name": source.PROVIDERS[p], "counted": False,
                      "title": f"{len(light)} {'people' if len(light) != 1 else 'person'} used {source.PROVIDERS[p]} on {LIGHT_DAYS} days or fewer in 30",
                      "action": "Ask whether they need a seat of their own; take it back, or move them to a cheaper plan where the tool has one",
                      "why": "A seat costs the same whether it is used every day or twice a month. Light users are not idle, so they are not in the idle seats.",
                      "monthly_nanos": monthly, "monthly": money(monthly) if monthly else None,
                      "basis": "Up to this much if every one of these seats were taken back." if monthly else "Not priced: set the seat price to see the money.",
                      "people": [f"{u} ({n} day{'s' if n != 1 else ''})" for u, n in light[:20]], "people_label": "Light users"})
    # GitHub Copilot Enterprise seats used like Business seats: the plan difference, at list prices unless the operator sets them
    enterprise = [dict(r) for r in conn.execute("SELECT user, last_active FROM ai_tool_seats WHERE provider = 'github_copilot' AND lower(plan) LIKE '%enterprise%'")]
    active = [x for x in enterprise if x["last_active"] and x["last_active"][:10] >= since]
    if active:
        gap = _usd_env("COSTLENS_GITHUB_COPILOT_ENTERPRISE_USD", 39) - _usd_env("COSTLENS_GITHUB_COPILOT_BUSINESS_USD", 19)
        monthly = int(gap * 10**9) * len(active) if gap > 0 else None
        cards.append({"id": "ai-plan-github_copilot", "kind": "plan_down", "provider": "github_copilot", "name": "GitHub Copilot", "counted": False,
                      "title": f"{len(active)} GitHub Copilot Enterprise seat{'s' if len(active) != 1 else ''} in use",
                      "action": "Move the people who use only completions and chat to Copilot Business",
                      "why": "Enterprise adds features such as knowledge bases and Copilot on github.com. Ask who uses them: GitHub's reports do not say.",
                      "monthly_nanos": monthly, "monthly": money(monthly) if monthly else None,
                      "basis": "Up to this much if every one moved, at the plan prices set for CostLens (list prices unless you set your own).",
                      "people": [x["user"] for x in active[:20]], "people_label": "In use"})
    # people whose on-demand spend runs far above the rest: a limit per person, set in the tool itself
    start = (today - timedelta(days=29)).isoformat()
    for p in sorted({r["provider"] for r in conn.execute("SELECT DISTINCT provider FROM ai_user_spend WHERE day >= ?", (start,))}):
        spend = {identity(r["user"]): r["n"] for r in conn.execute(
            "SELECT user, SUM(nanos) AS n FROM ai_user_spend WHERE provider = ? AND day >= ? GROUP BY lower(user)", (p, start)) if r["n"] > 0}
        if len(spend) < 5:
            continue
        values = sorted(spend.values())
        median = values[len(values) // 2] if len(values) % 2 else (values[len(values) // 2 - 1] + values[len(values) // 2]) // 2
        cap = max(3 * median, 20 * 10**9)
        over = sorted(((u, n) for u, n in spend.items() if n > cap), key=lambda x: -x[1])
        if not over:
            continue
        excess = sum(n - cap for _, n in over)
        cards.append({"id": f"ai-cap-{p}", "kind": "spend_cap", "provider": p, "name": source.PROVIDERS[p], "counted": False,
                      "title": f"{len(over)} {'people' if len(over) != 1 else 'person'} spent more than {money(cap)} on demand in {source.PROVIDERS[p]} in 30 days",
                      "action": f"Set a spending limit per person in {source.PROVIDERS[p]}, around {money(cap)} a month, and raise it for those who need more",
                      "why": f"The middle person spent {money(median)}. CostLens reads the spend; the limit is set in the tool.",
                      "monthly_nanos": excess, "monthly": money(excess),
                      "basis": "Up to this much: the spend above the limit last month. Some of it may be work worth paying for.",
                      "people": [f"{u} ({money(n)})" for u, n in over[:20]], "people_label": "Above the limit"})
    return cards


def _usd_env(name: str, default: int) -> Decimal:
    try:
        return Decimal(os.environ.get(name, "").strip() or default)
    except ArithmeticError:
        return Decimal(default)


BATCH_DISCOUNT = Decimal("0.5")  # Anthropic's Message Batches and OpenAI's Batch API both bill half the standard price


def _batch_cards(conn, today: date, cost: dict) -> list[dict]:
    """Work that runs around the clock, as jobs do, and could wait for a batch answer at half the price. Needs at least two days of hours."""
    rows = _sum(conn, "SELECT provider, hour, model, project, batch, tokens FROM ai_provider_hours")
    by: dict = {}
    span: dict = {}
    for r in rows:
        by.setdefault((r["provider"], r["project"], r["model"]), []).append(r)
        span.setdefault(r["provider"], set()).add(r["hour"])
    start = (today - timedelta(days=29)).isoformat()
    spent = {(r["provider"], r["project"], r["model"]): r["n"] for r in conn.execute(
        "SELECT provider, project, model, SUM(nanos) AS n FROM ai_provider_costs WHERE day >= ? AND provider IN ('anthropic', 'openai') "
        "AND kind != 'seats' GROUP BY 1, 2, 3", (start,))}
    cards = []
    for (prov, project, model), rs in by.items():
        hours = sorted(span[prov])
        if len(hours) < 48 or not model:
            continue
        standard = {r["hour"]: r["tokens"] for r in rs if not r["batch"]}
        batched = sum(r["tokens"] for r in rs if r["batch"])
        total = sum(standard.values()) + batched
        if not standard or batched * 2 >= total:
            continue  # half or more already goes through batch
        busy = len(standard) / len(hours)
        by_hour = [0] * 24
        for h, n in standard.items():
            by_hour[int(h[11:13])] += n
        if busy < 0.8 or min(by_hour) * 4 < max(by_hour):
            continue  # quiet hours: people are waiting on these answers
        money_30 = spent.get((prov, project, model), 0)
        saving = int(Decimal(money_30) * BATCH_DISCOUNT * standard_share(standard, total)) if money_30 else None
        if saving is not None and saving < 5 * 10**9:
            continue
        cards.append({"id": f"ai-batch-{prov}-{project}-{model}", "kind": "batch", "provider": prov, "name": source.PROVIDERS[prov], "counted": False,
                      "model": model, "title": f"{model} in {project} runs around the clock",
                      "action": "Send the requests nobody waits for (reports, tagging, evaluations) through the batch API",
                      "why": f"It was in use in {int(busy * 100)}% of the last {len(hours)} hours, nights included: the pattern of jobs, not people. "
                             "Batch answers come within a day at half the price.",
                      "monthly_nanos": saving, "monthly": money(saving) if saving else None,
                      "basis": "Up to this much if all of it could wait for a batch answer." if saving else "Not priced: no cost for this model and project in 30 days."})
    return sorted(cards, key=lambda c: -(c["monthly_nanos"] or 0))[:10]


def standard_share(standard: dict, total: int) -> Decimal:
    return Decimal(sum(standard.values())) / total if total else Decimal(0)


def _commitment_cards(cost: dict, clouds_context) -> list[dict]:
    """Direct API spend that could be bought through a cloud where the company already has credits or a commitment."""
    direct = {p: sum(sum(v.values()) for (prov, _), v in cost.items() if prov == p) for p in ("anthropic", "openai")}
    if not any(direct.values()) or clouds_context is None:
        return []
    found = clouds_context() if callable(clouds_context) else clouds_context
    cards = []
    aws = (found or {}).get("aws") or {}
    if direct["anthropic"] and aws.get("credits_nanos"):
        move = min(direct["anthropic"], aws["credits_nanos"])
        cards.append({"id": "ai-commit-aws", "kind": "buy_through", "provider": "anthropic", "name": "Anthropic and AWS", "counted": False,
                      "title": f"{money(direct['anthropic'])} of Claude bought directly while AWS credits pay part of the AWS bill",
                      "action": "Run the same Claude models through Amazon Bedrock, where AWS credits can pay for them",
                      "why": f"The AWS bill used {money(aws['credits_nanos'])} of credits in its last 30 days. AWS Activate credits cover third-party models on "
                             "Bedrock, but check your credits' terms for each model before moving: some models are billed through AWS Marketplace.",
                      "monthly_nanos": move, "monthly": money(move),
                      "basis": "Up to this much a month of Claude paid by credits instead of cash, if they cover it. Bedrock's list prices for Claude match Anthropic's."})
    azure = (found or {}).get("azure") or {}
    if direct["openai"] and azure.get("connected"):
        cards.append({"id": "ai-commit-azure", "kind": "buy_through", "provider": "openai", "name": "OpenAI and Azure", "counted": False,
                      "title": f"{money(direct['openai'])} of OpenAI bought directly while the company also runs Azure",
                      "action": "Check whether you have an Azure consumption commitment; if so, run the same models through Azure OpenAI",
                      "why": "Azure OpenAI spend counts toward a Microsoft Azure Consumption Commitment. Spend bought directly from OpenAI does not.",
                      "monthly_nanos": None, "monthly": None, "basis": "Not priced: CostLens cannot see whether there is a commitment, or how much of it is left."})
    return cards
