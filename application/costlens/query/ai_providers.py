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
                    "used_week": week, "billed_seats": bool(billed_seats), "monthly": money(monthly) if monthly else None,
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


def recommendations(conn, today: date) -> dict:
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
                      "people": [x["user"] for x in t["idle_people"][:20]]})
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
                      "why": f"{money(c['input'])} of input in the last 30 days. Cached input is billed at about {int(ratio * 100)}% of the input price on your bill." if ratio is not None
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
                      "basis": f"If the same work cost what {sibling[0]} costs you: its input price on your bill is {int(ratio * 100)}% of this model's. Quality must be tested first." if estimate and estimate > 0
                      else "Not priced: no smaller model of this family on your bill to price from."})
    counted = sum(c["monthly_nanos"] or 0 for c in cards if c["counted"])
    possible = max((c["monthly_nanos"] or 0 for c in cards if not c["counted"]), default=0)
    return {"cards": cards, "counted_nanos": counted, "counted": money(counted) if counted else None,
            "possible_top": money(possible) if possible else None}
