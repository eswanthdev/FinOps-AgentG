"""Showback and chargeback (owner's decisions, 1 January 2027): one billing month's bill, by the groups of a business group.

A business group gives every line of the bill exactly one group, or its default ("Unallocated"), so nothing is counted twice and
nothing is left out. A statement for a group has three amounts:

- direct: what landed on the group's own lines. Each group keeps the Savings Plan, discount and credit amounts that landed on its
  lines (owner's decision); they are not pooled.
- shared: its part of the shared costs. Shared costs are the support plans and tax of the whole bill and, unless the setting says
  to keep it apart, everything no rule placed (Unallocated). They are split in proportion to each group's direct spend (the
  default), evenly, or by fixed percentages an administrator gives.
- total: direct plus shared.

The statements, plus anything that could not be shared, add up exactly to the amount billed: a split is made in whole nanos by the
largest remainder, and the report checks the sum. Showback is the month as it stands. Chargeback is the same statement closed by an
administrator after the month has ended; it is stored as it was and no longer changes (`showback_closed`).

The steps are those of "From usage to the bill" (query/bill.py), and each cloud's bill is read the same way as there, so the two
screens agree. AWS shares support and tax; Azure and Google Cloud have no support step on the bill, so they share tax. Amounts are in
the bill's currency.
"""
from __future__ import annotations

import json
from datetime import date

from . import bill, virtual_tags
from .model import QueryError

SPLITS = {"spend": "In proportion to each group's direct spend", "even": "Evenly between the groups", "fixed": "By fixed percentages"}
UNALLOCATED = {"share": "Share it between the groups", "keep": "Show it as its own line"}
SHARED = {"aws": ("support", "tax"), "azure": ("tax",), "gcp": ("tax",)}
NAMES = {"support": "Support", "tax": "Tax", "shared_accounts": "Shared accounts", "unallocated": "Unallocated"}
ACCOUNT = __import__("re").compile(r"[A-Za-z0-9][A-Za-z0-9 ._:/-]{0,127}")
MAX_SHARED = 500
BILL = {"aws": "bill", "azure": "cost export", "gcp": "billing export"}


def pool_of(cloud: str) -> tuple:
    return tuple((key, NAMES[key]) for key in (*SHARED[cloud], "shared_accounts", "unallocated"))


def check_shared(raw) -> list[str]:
    """The accounts Memory marks as shared (workflow/environment.py), or a ValueError: only plain account ids reach a query."""
    if raw is None:
        return []
    if not isinstance(raw, list) or len(raw) > MAX_SHARED or any(not isinstance(a, str) or not ACCOUNT.fullmatch(a) for a in raw):
        raise ValueError("shared accounts must be a short list of account ids")
    return sorted(set(raw))
DEFAULTS = {"group": "", "split": "spend", "unallocated": "share", "percents": {}}
BASIS = 10_000  # percentages are kept as hundredths of a percent


def check_settings(raw, known: dict) -> dict:
    """The settings with only the known parts, or a QueryError that says what to change. known: the business groups of this cloud."""
    if not isinstance(raw, dict):
        raise QueryError("The showback settings were not understood.")
    group, split, rest = raw.get("group"), raw.get("split", "spend"), raw.get("unallocated", "share")
    if group not in known:
        raise QueryError("Choose one of the business groups.")
    if split not in SPLITS or rest not in UNALLOCATED:
        raise QueryError("Choose how shared costs are split and what happens to unallocated cost.")
    percents = {}
    if split == "fixed":
        names = [v for v in virtual_tags.values(known[group]) if v != known[group]["default"]]
        given = raw.get("percents")
        if not isinstance(given, dict) or set(given) != set(names):
            raise QueryError("Give a percentage for every group: " + ", ".join(names) + ".")
        for name in names:
            value = given[name]
            if isinstance(value, bool) or not isinstance(value, (int, str)) or not str(value).strip().replace(".", "", 1).isdigit():
                raise QueryError(f"The percentage for {name} must be a number from 0 to 100, with at most two decimals.")
            whole, _, part = str(value).strip().partition(".")
            if len(part) > 2:
                raise QueryError(f"The percentage for {name} can have at most two decimals.")
            percents[name] = int(whole or "0") * 100 + int(part.ljust(2, "0") or "0")
        if sum(percents.values()) != BASIS:
            raise QueryError(f"The percentages add up to {sum(percents.values()) / 100:g}%. They must add up to 100%.")
    return {"group": group, "split": split, "unallocated": rest, "percents": percents}


def load(conn, known: dict) -> dict:
    """The saved settings of the cloud in use. Without any, or when their business group is gone, the first business group and the defaults."""
    from ..clouds import current
    row = conn.execute("SELECT data_json FROM showback_settings WHERE cloud = ?", (current(),)).fetchone()
    if row:
        try:
            return check_settings(json.loads(row[0]), known)
        except (QueryError, ValueError):
            pass  # the business group was removed or its groups changed: fall back, and the page says which settings are in use
    return {**DEFAULTS, "group": sorted(known)[0] if known else ""}


def save(conn, user: str, raw, known: dict, now: str) -> dict:
    from ..clouds import current
    settings = check_settings(raw, known)
    conn.execute("INSERT INTO showback_settings(cloud, data_json, updated_by, updated_at) VALUES (?,?,?,?) ON CONFLICT(cloud) DO UPDATE SET "
                 "data_json=excluded.data_json, updated_by=excluded.updated_by, updated_at=excluded.updated_at", (current(), json.dumps({**settings, "percents": {n: f"{v / 100:g}" for n, v in settings["percents"].items()}}), user, now))  # percentages as they are typed, so they are read back by the same check
    return settings


def athena_facts(backend, month: str, definition: dict, shared: list | None = None) -> dict:
    """The month's bill summed by group and step. One query, in the backend's fixed scope. shared: accounts whose whole cost is a shared cost."""
    shared = check_shared(shared)
    if not bill.MONTH.fullmatch(month):
        raise ValueError("month must be YYYY-MM")
    definition = virtual_tags.validate(definition)
    cloud = {"azure": "azure", "gcp": "gcp"}.get(getattr(backend, "source", "cur"), "aws")
    if cloud != "aws":
        return _other(backend, cloud, month, definition, shared)
    columns, parts = backend._describe("cur")
    known = set(columns) | set(parts)
    if "billing_period" in known:
        period = f"billing_period = '{month}'"
    elif "bill_billing_period_start_date" in known:
        period = f"substr(CAST(bill_billing_period_start_date AS VARCHAR), 1, 7) = '{month}'"
    else:
        return {"connected": True, "cloud": "aws", "month": month, "available": False, "reason": "This Cost and Usage Report has no billing period column, so its lines cannot be put in a billing month."}
    from .athena import _literal
    currency = "coalesce(nullif(line_item_currency_code, ''), 'USD')" if "line_item_currency_code" in known else "'USD'"
    mine = f"line_item_usage_account_id IN ({','.join(map(_literal, shared))})" if shared else "false"
    from . import aicost
    tests = [f"regexp_like(coalesce({column}, ''), {_literal(words)})" for column, words in (("line_item_product_code", aicost.AI), ("line_item_usage_type", aicost.MODELS_SOLD_BY_OTHERS)) if column in known]
    ai = "(" + " OR ".join(tests) + ")" if tests else "false"  # a report without these columns names no AI line: nothing is guessed
    sql = (f"SELECT grp, step, currency, shared, ai, CAST(SUM(n) AS VARCHAR) AS nanos, count(*) AS lines, max(d) AS through "
           f"FROM (SELECT {virtual_tags.case(definition, backend._dimension)} AS grp, {bill.aws_step(known)} AS step, {currency} AS currency, ({mine}) AS shared, {ai} AS ai, "
           f"{backend._nanos('line_item_unblended_cost')} AS n, {backend._day()} AS d "
           f"FROM {backend._table('cur')} WHERE {period} AND line_item_usage_account_id IN ({','.join('?' for _ in backend.scope.accounts)})) GROUP BY 1, 2, 3, 4, 5")
    rows, evidence = backend._execute("cur", sql, list(map(_literal, backend.scope.accounts)))
    out = {"connected": True, "cloud": "aws", "month": month, "available": True, "evidence": [evidence]}
    currencies = sorted({r["currency"] for r in rows})
    if len(currencies) > 1:
        return {**out, "available": False, "reason": "This bill has lines in more than one currency (" + ", ".join(currencies) + "), so they are not added together."}
    return {**out, "currency": currencies[0] if currencies else "USD", "lines": sum(int(r["lines"]) for r in rows), "through": max((r["through"] or "" for r in rows), default="") or None,
            "rows": [{"group": r["grp"], "step": r["step"], "nanos": r["nanos"], "shared": _yes(r["shared"]), "ai": _yes(r["ai"])} for r in rows]}


def _yes(value) -> bool:
    return value is True or str(value).lower() in ("true", "1")


def _other(backend, cloud: str, month: str, definition: dict, shared: list) -> dict:
    """Azure and Google Cloud: the same lines as their From usage to the bill, summed by group too."""
    import re
    if cloud not in backend.scope.tables:
        return {"connected": False, "cloud": cloud, "month": month}
    currency = getattr(backend, "currency", None)
    if not isinstance(currency, str) or not re.fullmatch(r"[A-Z]{3}", currency):
        raise ValueError("unexpected billing currency in the export")
    from .athena import _literal
    group = virtual_tags.case(definition, backend._dimension)
    mine = f"({backend._dimension('account')} IN ({','.join(map(_literal, shared))}))" if shared else "(false)"
    where = f"billing_period = '{month}' AND currency = '{currency}'"
    out = {"connected": True, "cloud": cloud, "month": month, "available": True, "currency": currency}
    has = {c for part in backend._describe(cloud) for c in part}  # an AI line is named only from columns the export has: nothing is guessed
    if cloud == "azure":
        from . import azure_aicost
        azure_ai = (azure_aicost.ai_sql() if {"service", "meter", "resource_id"} <= has else
                    f"regexp_like({azure_aicost.SERVICE}, {_literal('(?i)' + azure_aicost.AI)})" if "service" in has else "false")
        sql = (f"SELECT grp, step, shared, ai, CAST(SUM(n) AS VARCHAR) AS nanos, count(*) AS lines, max(d) AS through FROM (SELECT {group} AS grp, {bill.AZURE_STEP} AS step, {mine} AS shared, "
               f"{azure_ai} AS ai, {backend._nanos('cost')} AS n, day AS d FROM {backend._table('azure')} WHERE {where}) GROUP BY 1, 2, 3, 4")
        rows, evidence = backend._execute("azure", sql, [])
        found = [{"group": r["grp"], "step": r["step"], "nanos": r["nanos"], "shared": _yes(r["shared"]), "ai": _yes(r["ai"])} for r in rows]
    else:
        kinds = ("credit_commitment", "credit_sustained", "credit_promotion")
        amount = lambda name: backend._nanos(f"coalesce(nullif({name}, ''), '0')")  # noqa: E731
        from . import gcp_aicost
        is_ai = f"regexp_like(coalesce(service, ''), {_literal('(?i)' + gcp_aicost.AI_ALL)})" if "service" in has else "false"
        sql = (f"SELECT grp, kind, shared, ai, CAST(SUM(cost_n) AS VARCHAR) AS cost, CAST(SUM(credits_n) AS VARCHAR) AS credits, "
               + ", ".join(f"CAST(SUM({k}_n) AS VARCHAR) AS {k}" for k in kinds) + ", count(*) AS lines, max(d) AS through "
               f"FROM (SELECT {group} AS grp, coalesce(cost_type, '') AS kind, {mine} AS shared, {is_ai} AS ai, {amount('cost')} AS cost_n, {amount('credits')} AS credits_n, "
               + ", ".join(f"{amount(k)} AS {k}_n" for k in kinds) + f", day AS d FROM {backend._table('gcp')} WHERE {where}) GROUP BY 1, 2, 3, 4")
        rows, evidence = backend._execute("gcp", sql, [])
        found = []
        for r in rows:  # cost by its cost type, each kind of credit its own step, as on the strip
            named = sum(int(r[k]) for k in kinds)
            one = {"group": r["grp"], "shared": _yes(r["shared"]), "ai": _yes(r["ai"])}
            found += [{**one, "step": bill.GCP_COST_STEP.get(r["kind"].lower(), "other"), "nanos": r["cost"]},
                      *[{**one, "step": k, "nanos": r[k]} for k in kinds], {**one, "step": "credit_other", "nanos": str(int(r["credits"]) - named)}]
    return {**out, "lines": sum(int(r["lines"]) for r in rows), "through": max((r["through"] or "" for r in rows), default="") or None, "rows": found, "evidence": [evidence]}


def split(amount: int, weights: dict) -> dict | None:
    """amount in whole nanos between the names, in proportion to their weights, adding up exactly: what rounding leaves goes one nano at a
    time to the largest remainders, ties by name. None when no name has a weight, so nothing can be said about whose it is."""
    total = sum(weights.values())
    if total <= 0:
        return None
    sign, left = (-1 if amount < 0 else 1), abs(amount)
    shares = {name: left * w // total for name, w in weights.items()}
    rest = sorted(weights, key=lambda name: (-(left * weights[name] % total), name))
    for name in rest[:left - sum(shares.values())]:
        shares[name] += 1
    return {name: sign * n for name, n in shares.items()}


def _statements(facts: dict, definition: dict, settings: dict) -> dict:
    default, names = definition["default"], [v for v in virtual_tags.values(definition) if v != definition["default"]]
    POOL = pool_of(facts["cloud"])
    direct, steps, pool, billed = {n: 0 for n in names}, {n: {} for n in names}, {key: 0 for key, _ in POOL}, 0
    ai, ai_billed = {n: 0 for n in names}, 0  # of which AI: the lines of the cloud's AI services, with the discounts and credits on those same lines
    for r in facts["rows"]:
        nanos = int(r["nanos"])
        billed += nanos
        ai_billed += nanos if r.get("ai") else 0
        if r["step"] in SHARED[facts["cloud"]]:  # support and tax are shared costs wherever their lines landed
            pool[r["step"]] += nanos
        elif r.get("shared"):  # an account Memory marks as shared: all of its cost is shared between the groups
            pool["shared_accounts"] += nanos
        elif r["group"] == default or r["group"] not in direct:
            pool["unallocated"] += nanos
        else:
            direct[r["group"]] += nanos
            ai[r["group"]] += nanos if r.get("ai") else 0
            steps[r["group"]][r["step"]] = steps[r["group"]].get(r["step"], 0) + nanos
    weights = ({n: max(direct[n], 0) for n in names} if settings["split"] == "spend" else {n: 1 for n in names} if settings["split"] == "even"
               else {n: settings["percents"].get(n, 0) for n in names})
    shared, apart = {n: {} for n in names}, {}
    for key, _ in POOL:
        made = None if key == "unallocated" and settings["unallocated"] == "keep" else split(pool[key], weights)
        if made is None:
            apart[key] = pool[key]  # kept as its own line: by the setting, or because no group has a weight to split by
        else:
            for n in names:
                shared[n][key] = made[n]
    return {"names": names, "direct": direct, "steps": steps, "pool": pool, "shared": shared, "apart": apart, "billed": billed, "ai": ai, "ai_billed": ai_billed,
            "totals": {n: direct[n] + sum(shared[n].values()) for n in names}, "weights": weights}


def report(facts: dict, definition: dict, settings: dict, month: str, today: date, before: dict | None = None) -> dict:
    """The page, worked out from the sums. Every amount on it comes from facts. before: the facts of the month before, for the change."""
    this = today.isoformat()[:7]
    shown = {"key": month, "label": bill.label(month), "so_far": month == this}
    base = {"month": shown, "months": [{"key": m, "label": bill.label(m), "name": "This month" if m == this else "Last month"} for m in (this, bill.previous(this))],
            "settings": {**settings, "percents": {n: f"{v / 100:g}" for n, v in settings["percents"].items()}}, "splits": SPLITS, "unallocated_choices": UNALLOCATED}
    if not facts.get("connected"):
        return {"status": "not_connected", **base}
    if not facts.get("available"):
        return {"status": "unavailable", "reason": facts.get("reason") or "", **base}
    if not facts.get("lines"):
        return {"status": "no_data", "reason": f"No bill lines for {shown['label']} have arrived yet.", **base}
    now = _statements(facts, definition, settings)
    earlier = _statements(before, definition, settings) if before and before.get("available") and before.get("lines") else None
    cloud = facts["cloud"]
    POOL, amount, labels = pool_of(cloud), bill._amount, dict(bill.STEPS[cloud])
    rows = []
    for n in sorted(now["names"], key=lambda n: (-now["totals"][n], n)):
        rows.append({"group": n, "direct": amount(now["direct"][n]), "shared": amount(sum(now["shared"][n].values())), "total": amount(now["totals"][n]),
                     "steps": [{"key": key, "label": labels[key], **amount(now["steps"][n][key])} for key, _ in bill.STEPS[cloud] if now["steps"][n].get(key)],
                     "shares": [{"key": key, "label": label, **amount(now["shared"][n][key])} for key, label in POOL if now["shared"][n].get(key)],
                     "ai": amount(now["ai"][n]) if now["ai"][n] else None,
                     "change": amount(now["totals"][n] - earlier["totals"][n]) if earlier and n in earlier["totals"] else None})
    apart = [{"key": key, "label": label + (" (not shared)" if key != "unallocated" or settings["unallocated"] == "share" else ""), **amount(now["apart"][key])}
             for key, label in POOL if now["apart"].get(key)]
    placed = sum(now["totals"].values()) + sum(now["apart"].values())
    shared = "the support plans and tax" if cloud == "aws" else "the tax"
    kept = "the Savings Plan, discount and credit amounts" if cloud == "aws" else "the credits and committed use discounts" if cloud == "gcp" else "the refunds and adjustments"
    how = [f"Each line of {shown['label']}'s {BILL[cloud]} is in exactly one group of the business group, by its rules, or in {definition['default']}. "
           f"Direct is what landed on a group's own lines, with {kept} that landed there.",
           f"Shared costs are {shared} of the whole bill{', the accounts marked as shared in Memory' if now['pool']['shared_accounts'] else ''}{'' if settings['unallocated'] == 'keep' else ' and everything no rule placed'}. "
           f"They are split {SPLITS[settings['split']].lower()}, in whole nanos, so the parts add up exactly.",
           "Of which AI is the part of a group's direct cost that is on the lines of the cloud's AI services, with the discounts and credits on those same lines. It is inside Direct, not added to it.",
           "The statements and the lines kept apart add up to the amount billed, the same amount as From usage to the bill."
           + (" Amounts are unblended cost." if cloud == "aws" else f" Amounts are in the bill's currency, {facts['currency']}.")]
    if settings["split"] == "spend" and not sum(now["weights"].values()):
        how.append("No group has a direct spend above zero this month, so there is nothing to split the shared costs by. They are shown apart.")
    return {"status": "ok", "cloud": cloud, "currency": facts["currency"], "through": facts.get("through"), "group": settings["group"], "rows": rows, "apart": apart,
            "pool": [{"key": key, "label": label, **amount(now["pool"][key])} for key, label in POOL if now["pool"][key]],
            "billed": amount(now["billed"]), "adds_up": placed == now["billed"], "how": how,
            "ai": {"billed": amount(now["ai_billed"]), "in_groups": amount(sum(now["ai"].values()))} if now["ai_billed"] else None, **base}


# ------------------------------------------------------------------------------------------------------------------ chargeback
def closed(conn, month: str) -> dict | None:
    from ..clouds import current
    row = conn.execute("SELECT data_json, closed_by, closed_at FROM showback_closed WHERE cloud = ? AND month = ?", (current(), month)).fetchone()
    return {**json.loads(row[0]), "closed": {"by": row[1], "at": row[2]}} if row else None


def close(conn, user: str, found: dict, today: date, now: str) -> dict:
    """Keep a month's statement as it is. Only a month that has ended, only a statement that adds up, and only once."""
    from ..clouds import current
    if found.get("status") != "ok" or not found.get("adds_up"):
        raise QueryError("This month's statement cannot be closed, because its bill could not be read in full.")
    month = found["month"]["key"]
    if month >= today.isoformat()[:7]:
        raise QueryError("A month can be closed after it has ended. Until then its bill still changes.")
    if closed(conn, month):
        raise QueryError(f"{found['month']['label']} is already closed.")
    kept = {k: v for k, v in found.items() if k not in ("months", "splits", "unallocated_choices")}
    conn.execute("INSERT INTO showback_closed(cloud, month, data_json, closed_by, closed_at) VALUES (?,?,?,?,?)", (current(), month, json.dumps(kept), user, now))
    return closed(conn, month)


def reopen(conn, month: str) -> None:
    from ..clouds import current
    if conn.execute("DELETE FROM showback_closed WHERE cloud = ? AND month = ?", (current(), month)).rowcount == 0:
        raise QueryError("This month is not closed.")


def _plain(cents: int) -> str:
    return f"{'-' if cents < 0 else ''}{abs(cents) // 100}.{abs(cents) % 100:02d}"


def _cell(text: str) -> str:
    text = str(text)
    if text and text[0] in "=+-@\t\r":  # never let a group's name run as a formula in a spreadsheet
        text = "'" + text
    return '"' + text.replace('"', '""') + '"' if any(c in text for c in ',"\n\r') else text


def csv(found: dict) -> str:
    """The statement for finance: one line per group and per line kept apart, and the total. Amounts to the cent, in the bill's currency."""
    POOL = pool_of(found.get("cloud") or "aws")
    keys = [key for key, _ in POOL]
    lines = [["Month", "Group", "Direct", "Of which AI", *[label + " share" for _, label in POOL], "Total", "Currency"]]
    for r in found["rows"]:
        shares = {s["key"]: s["cents"] for s in r["shares"]}
        lines.append([found["month"]["key"], r["group"], _plain(r["direct"]["cents"]), _plain((r.get("ai") or {}).get("cents", 0)), *[_plain(shares.get(k, 0)) for k in keys], _plain(r["total"]["cents"]), found["currency"]])
    for a in found["apart"]:
        lines.append([found["month"]["key"], a["label"], "", "", *["" for _ in keys], _plain(a["cents"]), found["currency"]])
    lines.append([found["month"]["key"], "Billed", "", _plain(((found.get("ai") or {}).get("billed") or {}).get("cents", 0)) if found.get("ai") else "", *["" for _ in keys], _plain(found["billed"]["cents"]), found["currency"]])
    return "\r\n".join(",".join(_cell(c) for c in line) for line in lines) + "\r\n"
