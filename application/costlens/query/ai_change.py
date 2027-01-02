"""Why an AI bill changed (owner's request, 2 January 2027): the difference between two periods, split into causes that add up to it.

The token lines of both periods are walked from the earlier period to the later one, one cause at a time: first the amount of
text, then which models it went to, then how much of the prompt came from a cache, then how long the answers were, and last the
price of the same model and kind of token. Each step is a whole amount of nanos and the steps add up to the change exactly.
Everything that is not priced by the token (seats, agent runtimes, tools) is one more part. Nothing is estimated: a cause the
reports cannot show, such as retries, is named in `not_measured` and gets no amount."""
from __future__ import annotations

from decimal import Decimal
from fractions import Fraction

from .money_text import money

TOKEN = ("input", "output", "cache_read", "cache_write")
PROMPT = ("input", "cache_read", "cache_write")
PARTS = {
    "requests": ("Requests", "More or fewer requests, each the size and price of before."),
    "size": ("Size of a request", "More or less text in each request."),
    "volume": ("Volume", "More or fewer tokens, with the models, caching and prices of before."),
    "mix": ("Model mix", "The same amount of text going to dearer or cheaper models."),
    "cache": ("Caching", "More or less of the prompt read from a cache, and what writing the cache cost."),
    "output": ("Length of answers", "Output tokens as a share of all tokens."),
    "price": ("Price", "The price of a token of the same model and kind: discounts, batch, tiers and price changes."),
    "other": ("Not priced by the token", "Seats, agent runtimes, tools and other AI charges."),
}
MAX_MODELS = 6


def signed(nanos: int) -> str:
    return ("+" if nanos > 0 else "−" if nanos < 0 else "") + money(abs(nanos))


def _fold(lines) -> tuple[dict, int]:
    """({(model, kind): [nanos, tokens]}, nanos not priced by the token)."""
    tokens: dict = {}
    other = 0
    for line in lines:
        q = Fraction(Decimal(str(line.get("tokens") or 0)))
        if line["kind"] in TOKEN and q > 0:
            cell = tokens.setdefault((line["model"] or "", line["kind"]), [0, Fraction(0)])
            cell[0] += line["nanos"]
            cell[1] += q
        else:
            other += line["nanos"]
    return tokens, other


def _levels(old: dict, new: dict) -> list[Fraction]:
    """The token cost after each step from the earlier period to the later one: volume, model mix, caching, length of answers, price."""
    c0, c1 = sum(c for c, _ in old.values()), sum(c for c, _ in new.values())
    q0, q1 = sum((q for _, q in old.values()), Fraction(0)), sum((q for _, q in new.values()), Fraction(0))
    if not q0 or not q1:  # model calls began or ended: all of it is volume
        return [Fraction(c1)] * 5
    models = {m for m, _ in new}
    mix = cache = output = Fraction(0)
    for m in models:
        was = {k: old[(m, k)] for k in TOKEN if (m, k) in old}
        now = {k: new[(m, k)] for k in TOKEN if (m, k) in new}
        cost_now, text_now = sum(c for c, _ in now.values()), sum((q for _, q in now.values()), Fraction(0))
        text_was = sum((q for _, q in was.values()), Fraction(0))
        if not text_was:  # a model that is new: its whole cost is model mix
            mix, cache, output = mix + cost_now, cache + cost_now, output + cost_now
            continue
        price = {k: Fraction(was[k][0]) / was[k][1] if k in was else Fraction(now[k][0]) / now[k][1] for k in {*was, *now}}
        share_was = {k: was[k][1] / text_was for k in was}
        share_now = {k: now[k][1] / text_now for k in now}
        mix += text_now * sum(share_was[k] * price[k] for k in was)
        prompt_was, prompt_now = sum(share_was.get(k, 0) for k in PROMPT), sum(share_now.get(k, 0) for k in PROMPT)
        if prompt_now:  # the prompt keeps its share of the text; inside it, the cache has its new share
            cached = {**{k: prompt_was * share_now.get(k, 0) / prompt_now for k in PROMPT}, "output": share_was.get("output", Fraction(0))}
        else:
            cached = share_was
        cache += text_now * sum(s * price[k] for k, s in cached.items() if s)
        output += sum(now[k][1] * price[k] for k in now)
    return [Fraction(c0) * q1 / q0, mix, cache, output, Fraction(c1)]


def explain(before, now, requests: tuple[int, int] | None = None) -> dict:
    """before, now: lines {"model", "kind", "nanos", "tokens"} of the earlier and the later period. requests: how many requests
    each period had, only where the reports count them for every token line; the volume is then split into requests and their size."""
    old, other_was = _fold(before)
    new, other_now = _fold(now)
    c0, c1 = sum(c for c, _ in old.values()), sum(c for c, _ in new.values())
    volume, mix, cache, output, last = (round(level) for level in _levels(old, new))
    found = []
    if requests and requests[0] > 0 and requests[1] > 0 and c0:
        by_requests = round(Fraction(c0) * requests[1] / requests[0])
        found += [("requests", by_requests - c0), ("size", volume - by_requests)]
    else:
        found.append(("volume", volume - c0))
    found += [("mix", mix - volume), ("cache", cache - mix), ("output", output - cache), ("price", last - output), ("other", other_now - other_was)]
    was, is_now = c0 + other_was, c1 + other_now
    assert sum(n for _, n in found) == is_now - was  # the parts are the change, to the nano
    largest = max((abs(n) for _, n in found), default=0)
    by_model = {}
    for (m, _), (c, _q) in old.items():
        by_model[m] = by_model.get(m, 0) - c
    for (m, _), (c, _q) in new.items():
        by_model[m] = by_model.get(m, 0) + c
    models = sorted(((m, n) for m, n in by_model.items() if n), key=lambda p: (-abs(p[1]), p[0]))[:MAX_MODELS]
    top = max(found, key=lambda p: abs(p[1]))
    return {
        "before_nanos": was, "now_nanos": is_now, "change_nanos": is_now - was,
        "before": money(was), "now": money(is_now), "change": signed(is_now - was),
        "change_pct": f"{round(Fraction(is_now - was) * 100 / was)}%" if was > 0 else None,
        "has_tokens": bool(old or new),
        "parts": [{"id": key, "label": PARTS[key][0], "about": PARTS[key][1], "nanos": n, "amount": signed(n),
                   "level": round(Fraction(abs(n)) * 100 / largest) if largest else 0} for key, n in found if n or key in ("volume", "price")],
        "main": None if not top[1] else {"id": top[0], "label": PARTS[top[0]][0], "amount": signed(top[1])},
        "models": [{"model": m or "Not by model", "nanos": n, "amount": signed(n)} for m, n in models],
        "not_measured": ["Retries: the reports do not say which requests were sent again."]
                        + ([] if requests else ["Size of a request: the reports do not count requests for every model, so it is inside Volume."]),
    }
