"""Three checks of a cloud's AI bill that need no judgement of quality (owner's request, 2 January 2027; the AI spend plan's MVP):
prompt caching, batch for work that can wait, and a premium model giving short answers. Azure reads its cost export, Google Cloud its
billing export; both give one line for each model, kind of token and price group, by resource or project and by day.

The bill shows no requests and no prompts, so the checks say only what the token lines show:
- caching: much prompt text, and little or none of it read from a cache;
- batch: no batch use of the model, billed on nearly every day with weekends about as busy as working days (steady work that may not
  need an answer at once);
- premium model: a model named as a premium one whose answers are a small share of its tokens (short answers, often a task a smaller
  model does).
None claims a saving: how much a change saves depends on the prompts and on quality, which the bill cannot show. The rule documents
hold the texts and the thresholds; the defaults below are only used when a document has no value, and each stays within its range."""
from __future__ import annotations

from decimal import Decimal
import re

CHECKS = ("caching", "batch", "premium")
DEFAULTS = {"min_cost": Decimal(50), "max_cached_pct": Decimal(10), "min_days_pct": Decimal(90), "weekend_level_pct": Decimal(60), "max_output_pct": Decimal(15)}
RANGES = {"min_cost": (Decimal(0), Decimal(10**7)), "max_cached_pct": (Decimal(0), Decimal(100)), "min_days_pct": (Decimal(50), Decimal(100)),
          "weekend_level_pct": (Decimal(0), Decimal(100)), "max_output_pct": (Decimal(1), Decimal(100))}
PREMIUM = {"azure": (("gpt 4o", "gpt-4o", "gpt 4.1", "gpt-4.1", "gpt 5", "gpt-5", "o1", "o3", "gpt 4 ", "gpt-4 "), ("mini", "nano")),
           "gcp": (("pro", "ultra"), ("flash", "lite"))}


def value(get, name: str) -> Decimal:
    """A threshold from the rule document, or the default, kept inside its allowed range."""
    low, high = RANGES[name]
    try:
        found = Decimal(str(get(name, DEFAULTS[name])))
    except Exception:  # noqa: BLE001 - a threshold that is not a number falls back to the default
        found = DEFAULTS[name]
    return min(max(found, low), high) if found.is_finite() else DEFAULTS[name]


def premium(model: str, cloud: str, words=None, small=None) -> bool:
    low = f" {model.lower()} "
    like, not_like = PREMIUM[cloud]
    like, not_like = words or like, small or not_like
    return any(re.search(rf"(?<![a-z0-9]){re.escape(w.strip())}(?![a-z0-9])", low) for w in like) and not any(s in low for s in not_like)


def findings(rows: list[dict], parse, cloud: str, days: int, weekend_days: int, get=None) -> list[dict]:
    """rows: {"key", "account", "region", "service", "meter", "n" (nanos), "q" (tokens, already in tokens), "days", "weekend", "working"} for
    each key (a resource or a project) and meter. parse(meter) -> {"kind", "model", "group": (place, model, form, tier)} or None.
    get(check, name, default): a rule's threshold. Returns one finding for each check that applies to a key and model."""
    get = get or (lambda check, name, default: default)
    models: dict = {}
    for r in rows:
        t = parse(r["meter"])
        if not t or not r["n"]:
            continue
        cell = models.setdefault((r["key"], t["model"]), {"key": r["key"], "account": r["account"], "region": r["region"], "service": r["service"], "model": t["model"],
                                                          "n": 0, "input_n": 0, "q": {}, "batch_n": 0, "days": 0, "weekend": 0, "working": 0})
        cell["n"] += r["n"]
        cell["q"][t["kind"]] = cell["q"].get(t["kind"], Decimal(0)) + Decimal(r["q"] or 0)
        if t["kind"] in ("input", "cacheread", "cachewrite"):
            cell["input_n"] += r["n"]
        if "batch" in (t["group"][3] or ""):
            cell["batch_n"] += r["n"]
        else:  # the days and the weekends of standard use
            cell["days"] = max(cell["days"], int(r["days"] or 0))
            cell["weekend"] += r["weekend"] or 0
            cell["working"] += r["working"] or 0
    out = []
    working_days = days - weekend_days
    for m in models.values():
        prompt = sum(m["q"].get(k, Decimal(0)) for k in ("input", "cacheread", "cachewrite"))
        tokens = prompt + m["q"].get("output", Decimal(0))
        unit = Decimal(10**9)
        if m["input_n"] >= value(lambda n, d: get("caching", n, d), "min_cost") * unit and prompt > 0:
            cached = m["q"].get("cacheread", Decimal(0)) * 100 / prompt
            if cached < value(lambda n, d: get("caching", n, d), "max_cached_pct"):
                out.append({**m, "check": "caching", "cached_pct": cached.quantize(Decimal("0.1")), "prompt": prompt,
                            "seen": (f"{m['model']}: {_tokens(prompt)} prompt tokens in the 30 days, " + (f"{cached.quantize(Decimal('0.1'))}% of them read from a cache" if cached else "none of them read from a cache") + ".")})
        standard = m["n"] - m["batch_n"]
        g = lambda n, d: get("batch", n, d)  # noqa: E731
        if (m["batch_n"] == 0 and standard >= value(g, "min_cost") * unit and days and weekend_days >= 2 and working_days >= 3
                and m["days"] * 100 >= value(g, "min_days_pct") * days and m["working"] > 0
                and Decimal(m["weekend"]) / weekend_days * 100 >= value(g, "weekend_level_pct") * Decimal(m["working"]) / working_days):
            out.append({**m, "check": "batch", "seen": (f"{m['model']}: billed on {m['days']} of {days} days, with weekends about as busy as working days, "
                                                         "and none of it through batch.")})
        g = lambda n, d: get("premium", n, d)  # noqa: E731
        words, small = get("premium", "premium_like", None), get("premium", "small_like", None)
        if tokens > 0 and m["n"] >= value(g, "min_cost") * unit and premium(m["model"], cloud, words, small):
            share = m["q"].get("output", Decimal(0)) * 100 / tokens
            if share <= value(g, "max_output_pct"):
                out.append({**m, "check": "premium", "output_pct": share.quantize(Decimal("0.1")),
                            "seen": f"{m['model']} is a premium model, and its answers are {share.quantize(Decimal('0.1'))}% of its {_tokens(tokens)} tokens in the 30 days: short answers."})
    return sorted(out, key=lambda f: (-f["n"], f["check"], f["key"], f["model"]))


def _tokens(n: Decimal) -> str:
    n = int(n)
    return f"{n / 1e9:.1f} billion" if n >= 10**9 else f"{n / 1e6:.1f} million" if n >= 10**6 else f"{n:,}"
