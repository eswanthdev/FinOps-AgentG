"""What one AI answer of CostLens costs, at the token prices in the customer's own bill, and how well that explains the bill.

Every answer is recorded with its tokens. The bill gives the price of each kind of token. Failed tries are part of the cost, because
they were paid for. An answer whose tokens or price are not known is counted and said, never shown as free.
"""
from __future__ import annotations

import json
import re
from datetime import date, timedelta
from decimal import ROUND_HALF_EVEN, Decimal

from .aicost import _level, money, percent, token_line
from .model import GEO

TOKENS = {"input": "input_tokens", "cacheread": "cache_read_tokens", "cachewrite": "cache_write_tokens", "output": "output_tokens"}
KINDS = (("What-if", "What-if"), ("Activity", "Who did what"), ("Recommendation", "Recommendation check"))
PARTS = {"output": "Text the AI writes", "cachewrite": "New text it reads and stores for reuse", "input": "New text it reads once", "cacheread": "Text reused from the cache", "prompt": "Text it reads (split not recorded)"}


def small(nanos: int) -> str:
    """An answer often costs less than a cent."""
    if not 0 < nanos < 10_000_000:
        return money(nanos)
    cents = (Decimal(nanos) / 10_000_000).quantize(Decimal("0.1"), rounding=ROUND_HALF_EVEN)
    return "less than 0.1 cents" if cents < Decimal("0.1") else f"{cents} cents"


def _whole(value: Decimal) -> int:
    return int(value.quantize(Decimal(1), rounding=ROUND_HALF_EVEN))


def bill_prices(usage: list[dict]) -> list[dict]:
    """Price in nano-USD of one token, for each model and price group in the bill."""
    groups: dict = {}
    for u in usage:
        t, size = token_line(u["usage"]), re.match(r"(?i)(?:1 ?)?([km]) tokens?$", u["unit"].strip())
        if not t or not size or Decimal(u["q"]) <= 0:
            continue
        g = groups.setdefault((*t["group"], u["model"]), {"model": t["model"] or u["model"], "place": t["group"][0], "tier": t["group"][3], "n": {}, "q": {}})
        g["n"][t["kind"]] = g["n"].get(t["kind"], 0) + u["n"]
        g["q"][t["kind"]] = g["q"].get(t["kind"], Decimal(0)) + Decimal(u["q"]) * (1000 if size[1].lower() == "k" else 1_000_000)
    out = []
    for g in groups.values():
        prompt = [k for k in ("input", "cacheread", "cachewrite") if k in g["q"]]
        prices = {k: Decimal(g["n"][k]) / g["q"][k] for k in g["q"]}
        if prompt:
            prices["prompt"] = Decimal(sum(g["n"][k] for k in prompt)) / sum(g["q"][k] for k in prompt)
        out.append({**g, "prices": prices, "tokens": sum(g["q"].values())})
    return out


def price_for(model: str, known: list[dict]) -> dict | None:
    """The price group of a model ID such as us.amazon.ergo-1.0."""
    plain = lambda text: re.sub(r"[^a-z0-9]", "", text.lower())
    geo = next((g for g in GEO if model.startswith(g + ".")), "")
    fits = [g for g in known if plain(g["model"]) and plain(g["model"]) in plain(model)]
    if not fits:
        return None
    place = lambda g: re.sub(r"^MP:", "", g["place"]).upper()
    best = max(fits, key=lambda g: (len(plain(g["model"])), ("global" in g["tier"]) == (geo == "global"), bool(geo) and place(g).startswith(geo[:2].upper()), g["tokens"]))
    return best["prices"]


def price_run(run: dict, known: list[dict]) -> dict:
    """state: priced, code (no model was needed) or unknown. parts: nano-USD per kind of token."""
    trace, evidence = json.loads(run["trace_json"] or "[]"), json.loads(run["evidence_json"] or "[]")
    steps = [s for s in trace if isinstance(s, dict) and s.get("event") in ("handoff", "usage") and s.get("model_usage")]
    lost = any(isinstance(e, dict) and e.get("accounting_unknown") for e in evidence)
    parts, tokens, exact = {}, run["input_tokens"] + run["output_tokens"], True
    if tokens == 0:
        return {"state": "unknown" if lost or run["status"] != "ok" else "code", "parts": {}, "nanos": 0, "tokens": 0, "exact": True}
    if steps:
        uses = [(u.get("model") or "", {k: int(u.get(f) or 0) for k, f in TOKENS.items()}) for s in steps for u in s["model_usage"]]
    else:  # recorded before the split was kept: priced at the average price of all text this model read
        uses, exact = [(run["model"].split("·")[-1].strip(), {"prompt": run["input_tokens"], "output": run["output_tokens"]})], False
    for model, amounts in uses:
        if not any(amounts.values()):
            continue
        prices = price_for(model, known)
        if prices is None or any(n and k not in prices for k, n in amounts.items()):
            return {"state": "unknown", "parts": {}, "nanos": 0, "tokens": tokens, "exact": exact}
        for k, n in amounts.items():
            if n:
                parts[k] = parts.get(k, Decimal(0)) + n * prices[k]
    parts = {k: _whole(v) for k, v in parts.items()}
    return {"state": "priced", "parts": parts, "nanos": sum(parts.values()), "tokens": tokens, "exact": exact and not lost}


def _kind(model: str) -> str:
    return next((name for start, name in KINDS if model.startswith(start)), "Ask")


def report(conn, facts: dict, days: int, today: date, user: str, role: str | None = None) -> dict:
    start = (today - timedelta(days=days)).isoformat()
    rows = conn.execute("SELECT id, user_id, started_at, duration_ms, status, model, input_tokens, output_tokens, question, trace_json, evidence_json, rating FROM agent_runs "
                        "WHERE started_at >= ? ORDER BY started_at", (start,)).fetchall()
    known = bill_prices(facts["usage"])
    runs = [{**{k: r[k] for k in ("id", "user_id", "started_at", "duration_ms", "status", "question", "rating")}, "kind": _kind(r["model"]), **price_run(r, known)} for r in rows]
    if not runs:
        return {"status": "no_data", "reason": f"CostLens wrote no AI answer in the last {days} days."}
    priced, code = [r for r in runs if r["state"] == "priced"], [r for r in runs if r["state"] == "code"]
    good = [r for r in runs if r["status"] == "ok" and r["state"] == "priced"]
    if not good:
        return {"status": "no_price", "reason": "Your bill does not show the price of the AI model that CostLens used yet. AWS adds new charges about once a day."}
    total, useful = sum(r["nanos"] for r in priced), [r for r in good if r["rating"] != -1]
    failed, bad = [r for r in runs if r["status"] != "ok"], [r for r in good if r["rating"] == -1]
    each = _whole(Decimal(total) / len(useful)) if useful else None
    costs = sorted(r["nanos"] for r in good)
    middle = costs[len(costs) // 2] if len(costs) % 2 else _whole(Decimal(costs[len(costs) // 2 - 1] + costs[len(costs) // 2]) / 2)
    count = lambda n, word: f"{n} {word}{'' if n == 1 else 's'}"

    kinds = []
    for name in dict.fromkeys(["Ask", *(k for _, k in KINDS)]):
        of = [r for r in good if r["kind"] == name]
        if of:
            cost = sum(r["nanos"] for r in of)
            kinds.append({"name": name, "answers": len(of), "each": small(_whole(Decimal(cost) / len(of))), "total": money(cost), "tokens": f"{_whole(Decimal(sum(r['tokens'] for r in of)) / len(of)):,}",
                          "seconds": str(_whole(Decimal(sum(r["duration_ms"] for r in of)) / len(of) / 1000)), "n": cost})
    parts = {k: sum(r["parts"].get(k, 0) for r in priced) for k in PARTS}
    dear = sorted(good, key=lambda r: -r["nanos"])[:5]
    out = {
        "status": "ok", "answers": len(good), "each": small(each) if each is not None else None, "typical": small(middle), "dearest": small(costs[-1]), "total": money(total),
        "thousand": money(each * 1000) if each is not None else None, "since": runs[0]["started_at"][:10],
        "failed": {"count": len(failed), "cost": money(sum(r["nanos"] for r in failed)), "unknown": sum(r["state"] == "unknown" for r in failed)}, "bad": {"count": len(bad), "cost": money(sum(r["nanos"] for r in bad))},
        "rated": sum(r["rating"] is not None for r in good), "code": len(code), "unpriced": sum(r["state"] == "unknown" and r["status"] == "ok" for r in runs), "approximate": sum(not r["exact"] for r in good),
        "kinds": [{k: v for k, v in x.items() if k != "n"} for x in sorted(kinds, key=lambda x: -x["n"])],
        "parts": [{"id": k, "name": PARTS[k], "cost": money(n), "share": percent(n, total) or "0%", "level": _level(n, total)} for k, n in sorted(parts.items(), key=lambda p: -p[1]) if n > 0],
        "dear": [{"id": r["id"], "time": r["started_at"], "kind": r["kind"], "question": r["question"] if r["user_id"] == user else None, "cost": small(r["nanos"]), "tokens": f"{r['tokens']:,}", "seconds": str(_whole(Decimal(r["duration_ms"]) / 1000))} for r in dear],
        "check": None}
    out["lead"] = (f"One AI answer from CostLens costs about {out['each']}" + (", failed tries included" if any(r["nanos"] for r in failed) else "") + f". {count(len(good), 'answer')} cost {out['total']} in total." if each is not None else
                   f"{count(len(good), 'answer')} cost {out['total']}, and none was marked as good.")
    # Days that the bill has in full: the newest billed day is still growing.
    latest = max((d["day"] for d in facts["days"]), default="")
    own = [w for w in facts["who"] if role and w["name"] == role and w["kind"] == "tokens"]
    billed = {}
    for w in own:
        for day, n in w.get("series", []):
            if runs[0]["started_at"][:10] <= day < latest:
                billed[day] = billed.get(day, 0) + n
    if billed and sum(billed.values()) > 0:
        ours, theirs = sum(r["nanos"] for r in priced if r["started_at"][:10] in billed), sum(billed.values())
        out["check"] = {"days": len(billed), "billed": money(theirs), "explained": money(ours), "share": percent(min(ours, theirs), theirs) or "0%", "over": ours > theirs}
    return out
