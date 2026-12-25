"""Anthropic and OpenAI API spend, read from each provider's own organisation reports with an admin key.

Each provider bills in US dollars. CostLens keeps one row per day, model, project (an Anthropic workspace or an OpenAI project) and kind
of charge, in integer nano-dollars, for the last 90 days, plus the tokens behind it. Nothing else is read: no prompt, no answer, no user.

  Anthropic: GET /v1/organizations/cost_report (amounts are decimal strings in cents) and
             GET /v1/organizations/usage_report/messages, with an Admin API key (sk-ant-admin...).
  OpenAI:    GET /v1/organization/costs (amounts in dollars) and GET /v1/organization/usage/completions, with an admin key.

Where the key comes from is operator configuration: COSTLENS_<PROVIDER>_ADMIN_SECRET names a Secrets Manager secret holding the key
(as {"key": "..."} or the bare key); COSTLENS_<PROVIDER>_ADMIN_KEY may hold it directly when running locally. The key is never stored,
logged or returned.
"""
from __future__ import annotations

import json
import os
import urllib.error
import urllib.parse
import urllib.request
from datetime import date, datetime, time as dtime, timedelta, timezone
from decimal import Decimal, ROUND_HALF_EVEN

PROVIDERS = {"anthropic": "Anthropic", "openai": "OpenAI", "github_copilot": "GitHub Copilot", "m365_copilot": "Microsoft 365 Copilot", "cursor": "Cursor"}
TOOLS = ("github_copilot", "m365_copilot", "cursor")  # paid per seat: CostLens also keeps who holds a seat and when they last used it
KEEP_DAYS = 90
KINDS = ("input", "output", "cache_read", "cache_write", "web_search", "code_execution", "seats", "ai_credits", "usage", "other")
ANTHROPIC = "https://api.anthropic.com"
OPENAI = "https://api.openai.com"
AGENT = "CostLens/1.0 (https://costlens.cloudaip.com)"
MAX_PAGES = 60


class ProviderError(RuntimeError):
    """A provider refused or failed. The text is safe to show: it never holds the key."""


def configured(provider: str) -> bool:
    p = provider.upper()
    return bool(os.environ.get(f"COSTLENS_{p}_ADMIN_SECRET") or os.environ.get(f"COSTLENS_{p}_ADMIN_KEY"))


def credentials(provider: str) -> dict:
    """What the operator stored for a provider: {"key": ...} for a single key, or several fields (a GitHub organisation and token,
    a Microsoft tenant, app and secret). Read when the provider is read, never kept."""
    p = provider.upper()
    text = os.environ.get(f"COSTLENS_{p}_ADMIN_KEY", "").strip()
    if not text:
        import boto3
        text = boto3.client("secretsmanager").get_secret_value(SecretId=os.environ[f"COSTLENS_{p}_ADMIN_SECRET"])["SecretString"].strip()
    try:
        doc = json.loads(text)
    except ValueError:
        return {"key": text}
    return {k: str(v).strip() for k, v in doc.items()} if isinstance(doc, dict) else {"key": text}


def admin_key(provider: str) -> str:
    return credentials(provider).get("key", "")


def _get(url: str, headers: dict, opener=None, body: dict | None = None, form: dict | None = None) -> dict:
    """GET, or POST with a JSON body or a form. The answer is JSON."""
    data = json.dumps(body).encode() if body is not None else urllib.parse.urlencode(form).encode() if form is not None else None
    kind = {"Content-Type": "application/json"} if body is not None else {"Content-Type": "application/x-www-form-urlencoded"} if form is not None else {}
    request = urllib.request.Request(url, data=data, method="POST" if data is not None else "GET",
                                     headers={**headers, **kind, "User-Agent": AGENT, "Accept": "application/json"})
    try:
        with (opener or urllib.request.urlopen)(request, timeout=30) as r:
            return json.loads(r.read())
    except urllib.error.HTTPError as e:
        reason = {401: "the admin key was refused", 403: "the key may not read organisation reports (an admin key is needed)",
                  429: "the provider asked CostLens to slow down"}.get(e.code, f"the provider answered {e.code}")
        raise ProviderError(reason) from None
    except (urllib.error.URLError, TimeoutError, ValueError) as e:
        raise ProviderError(f"the provider could not be reached ({type(e).__name__})") from None


def _pages(base: str, params: list[tuple], headers: dict, opener, page_param: str = "page") -> list[dict]:
    out, page = [], None
    for _ in range(MAX_PAGES):
        query = params + ([(page_param, page)] if page else [])
        doc = _get(base + "?" + urllib.parse.urlencode(query), headers, opener)
        out += doc.get("data") or []
        if not doc.get("has_more") or not doc.get("next_page"):
            return out
        page = doc["next_page"]
    raise ProviderError("the report had more pages than CostLens reads in one go")


def _nanos(dollars: Decimal) -> int:
    return int((dollars * 10**9).to_integral_value(ROUND_HALF_EVEN))


def _day(bucket: dict) -> str:
    start = bucket.get("starting_at") or bucket.get("start_time")
    if isinstance(start, (int, float)):
        return datetime.fromtimestamp(start, timezone.utc).date().isoformat()
    return str(start)[:10]


# ---------------------------------------------------------------- Anthropic

ANTHROPIC_TOKEN = {"uncached_input_tokens": "input", "output_tokens": "output", "cache_read_input_tokens": "cache_read",
                   "cache_creation.ephemeral_1h_input_tokens": "cache_write", "cache_creation.ephemeral_5m_input_tokens": "cache_write"}


def anthropic(key: str, start: date, end: date, opener=None) -> dict:
    """Days start to end (exclusive) of Anthropic cost and token use."""
    headers = {"x-api-key": key, "anthropic-version": "2023-06-01"}
    span = [("starting_at", f"{start.isoformat()}T00:00:00Z"), ("ending_at", f"{end.isoformat()}T00:00:00Z"), ("bucket_width", "1d")]
    costs = []
    for bucket in _pages(ANTHROPIC + "/v1/organizations/cost_report", span + [("group_by[]", "workspace_id"), ("group_by[]", "description"), ("limit", "31")], headers, opener):
        for r in bucket.get("results") or []:
            kind = {"web_search": "web_search", "code_execution": "code_execution"}.get(r.get("cost_type")) or ANTHROPIC_TOKEN.get(r.get("token_type") or "", "other")
            cents = Decimal(str(r.get("amount") or "0"))
            if (r.get("currency") or "USD").upper() != "USD":
                raise ProviderError(f"Anthropic reported a cost in {r.get('currency')}; CostLens reads US dollars only")
            costs.append({"day": _day(bucket), "model": r.get("model") or "", "project": r.get("workspace_id") or "default", "kind": kind, "nanos": _nanos(cents / 100)})
    usage = []
    for bucket in _pages(ANTHROPIC + "/v1/organizations/usage_report/messages", span + [("group_by[]", "model"), ("group_by[]", "workspace_id"), ("limit", "31")], headers, opener):
        for r in bucket.get("results") or []:
            write = sum(int(v or 0) for v in (r.get("cache_creation") or {}).values())
            for kind, n in (("input", r.get("uncached_input_tokens")), ("output", r.get("output_tokens")), ("cache_read", r.get("cache_read_input_tokens")),
                            ("cache_write", write), ("web_search", (r.get("server_tool_use") or {}).get("web_search_requests"))):
                if n:
                    usage.append({"day": _day(bucket), "model": r.get("model") or "", "project": r.get("workspace_id") or "default", "kind": kind, "tokens": int(n)})
    found = {"costs": costs, "usage": usage}
    since = max(start, end - timedelta(days=HOUR_DAYS))
    try:  # the last few days by the hour, with batch use apart: whether work runs around the clock, as jobs do
        hours = []
        span_h = [("starting_at", f"{since.isoformat()}T00:00:00Z"), ("ending_at", f"{end.isoformat()}T00:00:00Z"), ("bucket_width", "1h")]
        for bucket in _pages(ANTHROPIC + "/v1/organizations/usage_report/messages", span_h + [("group_by[]", "model"), ("group_by[]", "workspace_id"),
                             ("group_by[]", "service_tier"), ("limit", "168")], headers, opener):
            for r in bucket.get("results") or []:
                n = sum(int(r.get(f) or 0) for f in ("uncached_input_tokens", "output_tokens", "cache_read_input_tokens")) + \
                    sum(int(v or 0) for v in (r.get("cache_creation") or {}).values())
                if n:
                    hours.append({"hour": _hour(bucket), "model": r.get("model") or "", "project": r.get("workspace_id") or "default",
                                  "batch": (r.get("service_tier") or "") == "batch", "tokens": n})
        found["hours"], found["covers"] = hours, {"hours": since.isoformat() + "T00"}
    except ProviderError:
        pass  # hours are extra: the day figures stand without them
    return found


HOUR_DAYS = 3


def _hour(bucket: dict) -> str:
    start = bucket.get("starting_at") or bucket.get("start_time")
    if isinstance(start, (int, float)):
        return datetime.fromtimestamp(start, timezone.utc).strftime("%Y-%m-%dT%H")
    return str(start)[:13]


# ---------------------------------------------------------------- OpenAI

def _openai_kind(line_item: str, token_type: str | None) -> tuple[str, str]:
    """The model and kind of an OpenAI line item such as "gpt-4o-2024-08-06, input" or "gpt-4o, cached input"."""
    model, _, rest = (line_item or "").rpartition(", ")
    words = (token_type or rest or line_item or "").lower()
    kind = "cache_read" if "cached" in words or "cache_read" in words else "cache_write" if "cache_write" in words or "cache write" in words \
        else "input" if "input" in words else "output" if "output" in words else "other"
    return (model or ""), kind


def openai(key: str, start: date, end: date, opener=None) -> dict:
    """Days start to end (exclusive) of OpenAI cost and token use."""
    headers = {"Authorization": f"Bearer {key}"}
    t0 = int(datetime.combine(start, dtime(), timezone.utc).timestamp())
    t1 = int(datetime.combine(end, dtime(), timezone.utc).timestamp())
    span = [("start_time", str(t0)), ("end_time", str(t1)), ("bucket_width", "1d")]
    costs = []
    for bucket in _pages(OPENAI + "/v1/organization/costs", span + [("group_by", "line_item"), ("group_by", "project_id"), ("limit", "180")], headers, opener):
        for r in bucket.get("results") or bucket.get("result") or []:
            amount = r.get("amount") or {}
            if (amount.get("currency") or "usd").lower() != "usd":
                raise ProviderError(f"OpenAI reported a cost in {amount.get('currency')}; CostLens reads US dollars only")
            model, kind = _openai_kind(r.get("line_item") or "", r.get("token_type"))
            costs.append({"day": _day(bucket), "model": r.get("model") or model, "project": r.get("project_id") or "default", "kind": kind,
                          "nanos": _nanos(Decimal(str(amount.get("value") or 0)))})
    usage = []
    for bucket in _pages(OPENAI + "/v1/organization/usage/completions", span + [("group_by", "model"), ("group_by", "project_id"), ("limit", "31")], headers, opener):
        for r in bucket.get("results") or bucket.get("result") or []:
            cached = int(r.get("input_cached_tokens") or 0)
            for kind, n in (("input", int(r.get("input_tokens") or 0) - cached), ("cache_read", cached), ("cache_write", r.get("input_cache_write_tokens")),
                            ("output", r.get("output_tokens")), ("requests", r.get("num_model_requests"))):
                if n:
                    usage.append({"day": _day(bucket), "model": r.get("model") or "", "project": r.get("project_id") or "default", "kind": kind, "tokens": int(n)})
    found = {"costs": costs, "usage": usage}
    since = max(start, end - timedelta(days=HOUR_DAYS))
    try:
        hours = []
        t_h = int(datetime.combine(since, dtime(), timezone.utc).timestamp())
        for bucket in _pages(OPENAI + "/v1/organization/usage/completions", [("start_time", str(t_h)), ("end_time", str(t1)), ("bucket_width", "1h"),
                             ("group_by", "model"), ("group_by", "project_id"), ("group_by", "batch"), ("limit", "168")], headers, opener):
            for r in bucket.get("results") or bucket.get("result") or []:
                n = int(r.get("input_tokens") or 0) + int(r.get("output_tokens") or 0)
                if n:
                    hours.append({"hour": _hour(bucket), "model": r.get("model") or "", "project": r.get("project_id") or "default",
                                  "batch": bool(r.get("batch")), "tokens": n})
        found["hours"], found["covers"] = hours, {"hours": since.isoformat() + "T00"}
    except ProviderError:
        pass
    return found


def _readers():
    from . import ai_tools
    return {"anthropic": lambda c, s, e, o=None: anthropic(c["key"], s, e, o), "openai": lambda c, s, e, o=None: openai(c["key"], s, e, o),
            "github_copilot": ai_tools.github_copilot, "m365_copilot": ai_tools.m365_copilot, "cursor": ai_tools.cursor}


# ---------------------------------------------------------------- keeping it

def _merge(rows: list[dict], value: str) -> list[dict]:
    """Rows that share day, model, project and kind added together: a report can split one day into several lines."""
    out: dict = {}
    for r in rows:
        k = (r["day"], r["model"], r["project"], r["kind"])
        out[k] = out.get(k, 0) + r[value]
    return [{"day": d, "model": m, "project": p, "kind": k, value: v} for (d, m, p, k), v in sorted(out.items())]


def save(conn, provider: str, start: date, end: date, found: dict, now: datetime) -> dict:
    """Replace the days start to end with what was read, keep 90 days, and note when it was read."""
    from ..store import transaction
    costs, usage = _merge(found["costs"], "nanos"), _merge(found["usage"], "tokens")
    oldest = (now.date() - timedelta(days=KEEP_DAYS)).isoformat()
    with transaction(conn):
        conn.execute("DELETE FROM ai_provider_costs WHERE provider = ? AND ((day >= ? AND day < ?) OR day < ?)", (provider, start.isoformat(), end.isoformat(), oldest))
        conn.execute("DELETE FROM ai_provider_usage WHERE provider = ? AND ((day >= ? AND day < ?) OR day < ?)", (provider, start.isoformat(), end.isoformat(), oldest))
        conn.executemany("INSERT INTO ai_provider_costs (provider, day, model, project, kind, nanos) VALUES (?, ?, ?, ?, ?, ?)",
                         [(provider, r["day"], r["model"], r["project"], r["kind"], r["nanos"]) for r in costs if r["day"] >= oldest])
        conn.executemany("INSERT INTO ai_provider_usage (provider, day, model, project, kind, tokens) VALUES (?, ?, ?, ?, ?, ?)",
                         [(provider, r["day"], r["model"], r["project"], r["kind"], r["tokens"]) for r in usage if r["day"] >= oldest])
        conn.execute("INSERT INTO ai_provider_status (provider, refreshed_at, error) VALUES (?, ?, NULL) "
                     "ON CONFLICT(provider) DO UPDATE SET refreshed_at = excluded.refreshed_at, error = NULL", (provider, now.isoformat(timespec="seconds")))
        if "seats" in found:  # who holds a seat now: replaced whole each time
            conn.execute("DELETE FROM ai_tool_seats WHERE provider = ?", (provider,))
            conn.executemany("INSERT INTO ai_tool_seats (provider, user, plan, assigned_at, last_active, ending) VALUES (?, ?, ?, ?, ?, ?)",
                             [(provider, x["user"], x.get("plan") or "", x.get("assigned_at"), x.get("last_active"), x.get("ending")) for x in found["seats"]])
            summary = found.get("summary") or {}
            conn.execute("INSERT INTO ai_tool_summary (provider, plan, seats, bought, seat_price_nanos, price_source, note) VALUES (?, ?, ?, ?, ?, ?, ?) "
                         "ON CONFLICT(provider) DO UPDATE SET plan = excluded.plan, seats = excluded.seats, bought = excluded.bought, "
                         "seat_price_nanos = excluded.seat_price_nanos, price_source = excluded.price_source, note = excluded.note",
                         (provider, summary.get("plan") or "", summary["seats"] if summary.get("seats") is not None else len(found["seats"]),
                          summary.get("bought"), summary.get("seat_price_nanos"), summary.get("price_source"), summary.get("note")))
        _save_extras(conn, provider, start, end, found, oldest, now)
    return {"provider": provider, "days": (end - start).days, "cost_rows": len(costs), "usage_rows": len(usage), "seats": len(found.get("seats") or [])}


HOURS_KEEP_DAYS = 14


def _save_extras(conn, provider: str, start: date, end: date, found: dict, oldest: str, now: datetime) -> None:
    """What some providers report beyond cost: who was active each day (or only how many), what each person spent on demand, and
    tokens by hour. Each is kept only when the provider sent it, and replaces the days it covers."""
    span = (start.isoformat(), end.isoformat())
    for key, table, cols in (("activity", "ai_tool_days", ("day", "user")), ("daily", "ai_tool_daily", ("day", "active")),
                             ("user_spend", "ai_user_spend", ("day", "user", "nanos"))):
        if key not in found:
            continue
        rows = found[key]
        if key == "user_spend":
            merged: dict = {}
            for r in rows:
                merged[(r["day"], r["user"])] = merged.get((r["day"], r["user"]), 0) + int(r["nanos"])
            rows = [{"day": d, "user": u, "nanos": n} for (d, u), n in merged.items()]
        elif key == "activity":
            rows = [{"day": d, "user": u} for d, u in {(r["day"], r["user"]) for r in rows}]
        # only the days the provider covered are replaced: a report shorter than the read must not empty the days before it
        first = (found.get("covers") or {}).get(key) or (min(r["day"] for r in rows) if rows else span[1])
        conn.execute(f"DELETE FROM {table} WHERE provider = ? AND ((day >= ? AND day < ?) OR day < ?)", (provider, first, span[1], oldest))
        conn.executemany(f"INSERT OR REPLACE INTO {table} (provider, {', '.join(cols)}) VALUES (?{', ?' * len(cols)})",
                         [(provider, *[r[c] for c in cols]) for r in rows if r["day"] >= oldest])
    if "hours" in found:
        merged = {}
        for r in found["hours"]:
            k = (r["hour"][:13], r.get("model") or "", r.get("project") or "default", 1 if r.get("batch") else 0)
            merged[k] = merged.get(k, 0) + int(r["tokens"])
        first = (found.get("covers") or {}).get("hours") or (min(k[0] for k in merged) if merged else end.isoformat() + "T00")
        keep = (now - timedelta(days=HOURS_KEEP_DAYS)).strftime("%Y-%m-%dT%H")
        conn.execute("DELETE FROM ai_provider_hours WHERE provider = ? AND (hour >= ? OR hour < ?)", (provider, first, keep))
        conn.executemany("INSERT INTO ai_provider_hours (provider, hour, model, project, batch, tokens) VALUES (?, ?, ?, ?, ?, ?)",
                         [(provider, *k, n) for k, n in merged.items() if k[0] >= keep])


def refresh(conn, now: datetime | None = None, providers=None, readers=None, keys=None, full: bool = False) -> dict:
    """Read each connected provider: the last 3 days every time, the last 31 once a day or when nothing is kept yet."""
    now = now or datetime.now(timezone.utc)
    done = {}
    for provider in providers or [p for p in PROVIDERS if configured(p)]:
        kept = conn.execute("SELECT COUNT(*) FROM ai_provider_costs WHERE provider = ?", (provider,)).fetchone()[0]
        days = 31 if full or not kept or now.hour == 3 else 3
        end = now.date() + timedelta(days=1)
        start = end - timedelta(days=days)
        try:
            given = (keys or {}).get(provider)
            creds = (given if isinstance(given, dict) else {"key": given}) if given else credentials(provider)
            found = (readers or _readers())[provider](creds, start, end)
            done[provider] = save(conn, provider, start, end, found, now)
        except ProviderError as e:
            note(conn, provider, str(e), now)
            done[provider] = {"provider": provider, "error": str(e)}
        except Exception as e:  # noqa: BLE001 - a secret that cannot be read, or an answer of an unknown shape
            text = f"could not be read ({type(e).__name__})"
            note(conn, provider, text, now)
            done[provider] = {"provider": provider, "error": text}
    return done


def note(conn, provider: str, error: str, now: datetime) -> None:
    conn.execute("INSERT INTO ai_provider_status (provider, refreshed_at, error) VALUES (?, ?, ?) "
                 "ON CONFLICT(provider) DO UPDATE SET error = excluded.error", (provider, None, error[:300]))
    conn.execute("UPDATE ai_provider_status SET error_at = ? WHERE provider = ?", (now.isoformat(timespec="seconds"), provider))
