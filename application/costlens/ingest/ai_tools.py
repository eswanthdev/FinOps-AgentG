"""AI tools paid per seat: GitHub Copilot, Microsoft 365 Copilot and Cursor.

For each, CostLens reads who holds a seat and when they last used it, plus what the tool billed beyond the seats where the tool reports it.
A seat with no use in 30 days is idle: that is the money to win back. Amounts are US dollars, in integer nano-dollars.

  GitHub Copilot:   GET /orgs/{org}/copilot/billing and /copilot/billing/seats (who has a seat, last activity), /copilot/metrics (how many
                    were active each day, when the organisation allows the metrics), and the organisation's
                    billing reports /organizations/{org}/settings/billing/usage (seat charges) and /ai_credit/usage (AI credits by model).
                    Credentials: {"org": "...", "token": "..."}; the token needs read access to the organisation's administration.
  Microsoft 365 Copilot: Microsoft Graph with an app registration (client credentials): /subscribedSkus for licences bought and
                    assigned, the Copilot usage report for each licensed user's last activity, and the user count trend for how many
                    were active each day. Graph gives no price, so a seat is
                    priced at the list price ($30 a month) unless the operator sets COSTLENS_M365_COPILOT_SEAT_USD.
                    Credentials: {"tenant_id": "...", "client_id": "...", "client_secret": "..."}; the app needs Organization.Read.All
                    and Reports.Read.All (application).
  Cursor:           the team Admin API: /teams/members, /teams/daily-usage-data (who was active, each day) and /teams/filtered-usage-events
                    (what was charged, by model and by person). Credentials: {"key": "..."}. Cursor's seat price is not in the API; it is used only
                    when the operator sets COSTLENS_CURSOR_SEAT_USD.
"""
from __future__ import annotations

import base64
import os
import urllib.parse
from datetime import date, datetime, time as dtime, timedelta, timezone
from decimal import Decimal

from .ai_providers import MAX_PAGES, ProviderError, _get, _merge, _nanos

GITHUB = "https://api.github.com"
GRAPH = "https://graph.microsoft.com"
CURSOR = "https://api.cursor.com"
M365_LIST_USD = Decimal("30")  # Microsoft 365 Copilot list price per user a month, annual commitment


def _seat_price(provider: str) -> Decimal | None:
    text = os.environ.get(f"COSTLENS_{provider.upper()}_SEAT_USD", "").strip()
    try:
        return Decimal(text) if text else None
    except ArithmeticError:
        return None


def _days(start: date, end: date):
    d = start
    while d < end:
        yield d
        d += timedelta(days=1)


# ---------------------------------------------------------------- GitHub Copilot

def github_copilot(creds: dict, start: date, end: date, opener=None) -> dict:
    org = creds.get("org") or ""
    if not org or not creds.get("token"):
        raise ProviderError("the GitHub organisation or token is missing")
    org_q = urllib.parse.quote(org, safe="")
    headers = {"Authorization": f"Bearer {creds['token']}", "X-GitHub-Api-Version": "2022-11-28"}
    billing = _get(f"{GITHUB}/orgs/{org_q}/copilot/billing", headers, opener)
    seats, page = [], 1
    while page <= MAX_PAGES:
        doc = _get(f"{GITHUB}/orgs/{org_q}/copilot/billing/seats?per_page=100&page={page}", headers, opener)
        batch = doc.get("seats") or []
        seats += batch
        if len(batch) < 100 or len(seats) >= (doc.get("total_seats") or 0):
            break
        page += 1
    costs, usage = [], []
    for d in _days(start, end):
        when = f"year={d.year}&month={d.month}&day={d.day}"
        for item in _get(f"{GITHUB}/organizations/{org_q}/settings/billing/usage?{when}", headers, opener).get("usageItems") or []:
            sku = (item.get("sku") or "").lower()
            if (item.get("product") or "").lower() != "copilot" or "credit" in sku or "premium request" in sku:
                continue  # AI credits come from their own report, with the model
            costs.append({"day": d.isoformat(), "model": "", "project": org, "kind": "seats", "nanos": _nanos(Decimal(str(item.get("netAmount") or 0)))})
        try:
            credits = _get(f"{GITHUB}/organizations/{org_q}/settings/billing/ai_credit/usage?{when}", headers, opener).get("usageItems") or []
        except ProviderError as e:
            if "404" not in str(e):
                raise
            credits = []  # an organisation not yet on AI credits
        for item in credits:
            model = item.get("model") or ""
            costs.append({"day": d.isoformat(), "model": model, "project": org, "kind": "ai_credits", "nanos": _nanos(Decimal(str(item.get("netAmount") or 0)))})
            if item.get("grossQuantity"):
                usage.append({"day": d.isoformat(), "model": model, "project": org, "kind": "ai_credits", "tokens": int(Decimal(str(item["grossQuantity"])))})
    daily = _github_daily(org_q, headers, opener, end)
    seat_rows = [{"user": (s.get("assignee") or {}).get("login") or "(unknown)", "plan": s.get("plan_type") or billing.get("plan_type") or "",
                  "assigned_at": s.get("created_at"), "last_active": s.get("last_activity_at"), "ending": s.get("pending_cancellation_date")} for s in seats]
    total = (billing.get("seat_breakdown") or {}).get("total")
    month = [c for c in costs if c["kind"] == "seats"]
    set_price = _seat_price("github_copilot")
    billed = sum(c["nanos"] for c in month)
    count = total or len(seat_rows)
    if set_price is not None:
        price, source = _nanos(set_price), "set"
    elif billed and count and (end - start).days >= 28:  # a month of seat charges from the bill, shared by the seats held now
        price, source = int(billed * 30 / (end - start).days / count), "bill"
    else:
        price, source = None, None
    found = {"costs": costs, "usage": usage, "seats": seat_rows,
             "summary": {"plan": billing.get("plan_type") or "", "seats": count, "bought": None, "seat_price_nanos": price, "price_source": source}}
    if daily is not None:
        found["daily"] = daily
    return found


def _github_daily(org_q: str, headers: dict, opener, end: date) -> list[dict] | None:
    """People active with Copilot each day, for up to the last 28 days, from the organisation's Copilot metrics. None when GitHub does
    not give them (the metrics policy is off, or the token may not read them): the rest of the read stands."""
    since = (end - timedelta(days=28)).isoformat()
    try:
        days = _get(f"{GITHUB}/orgs/{org_q}/copilot/metrics?since={since}T00:00:00Z&per_page=28", headers, opener)
    except ProviderError:
        return None
    rows = days if isinstance(days, list) else days.get("data") or days.get("days") or []
    out = [{"day": str(d.get("date"))[:10], "active": int(d.get("total_active_users") or 0)} for d in rows if isinstance(d, dict) and d.get("date")]
    return out or None


# ---------------------------------------------------------------- Microsoft 365 Copilot

def _graph_token(creds: dict, opener) -> str:
    for field in ("tenant_id", "client_id", "client_secret"):
        if not creds.get(field):
            raise ProviderError(f"the Microsoft {field.replace('_', ' ')} is missing")
    doc = _get(f"https://login.microsoftonline.com/{urllib.parse.quote(creds['tenant_id'], safe='')}/oauth2/v2.0/token", {}, opener,
               form={"grant_type": "client_credentials", "client_id": creds["client_id"], "client_secret": creds["client_secret"],
                     "scope": "https://graph.microsoft.com/.default"})
    if not doc.get("access_token"):
        raise ProviderError("Microsoft gave no access token")
    return doc["access_token"]


def _copilot_sku(part: str) -> bool:
    p = (part or "").upper()
    return "COPILOT" in p and "STUDIO" not in p


def m365_copilot(creds: dict, start: date, end: date, opener=None) -> dict:
    headers = {"Authorization": f"Bearer {_graph_token(creds, opener)}"}
    skus = [s for s in _get(f"{GRAPH}/v1.0/subscribedSkus", headers, opener).get("value") or [] if _copilot_sku(s.get("skuPartNumber"))]
    bought = sum(int((s.get("prepaidUnits") or {}).get("enabled") or 0) for s in skus)
    assigned = sum(int(s.get("consumedUnits") or 0) for s in skus)
    report = "getMicrosoft365CopilotUsageUserDetail(period='D30')?$format=application/json"
    try:
        url = f"{GRAPH}/v1.0/copilot/reports/{report}"
        doc = _get(url, headers, opener)
    except ProviderError as e:
        if "404" not in str(e) and "400" not in str(e):
            raise
        url = f"{GRAPH}/beta/reports/{report}"  # the older address of the same report
        doc = _get(url, headers, opener)
    people = list(doc.get("value") or [])
    for _ in range(MAX_PAGES):
        if not doc.get("@odata.nextLink"):
            break
        doc = _get(doc["@odata.nextLink"], headers, opener)
        people += doc.get("value") or []
    seats = [{"user": p.get("userPrincipalName") or p.get("displayName") or "(hidden)", "plan": ", ".join(sorted({s.get("skuPartNumber") or "" for s in skus})),
              "assigned_at": None, "last_active": p.get("lastActivityDate") or None, "ending": None} for p in people]
    daily = _m365_daily(headers, opener)
    set_price = _seat_price("m365_copilot")
    price = set_price if set_price is not None else M365_LIST_USD
    note = "User names are hidden in the Microsoft 365 reports settings." if any(len(s["user"]) == 32 and s["user"].isalnum() and s["user"].upper() == s["user"] for s in seats) else None
    found = {"costs": [], "usage": [], "seats": seats,
             "summary": {"plan": "Microsoft 365 Copilot", "seats": assigned or len(seats), "bought": bought or None, "seat_price_nanos": _nanos(price),
                         "price_source": "set" if set_price is not None else "list", "note": note}}
    if daily:
        found["daily"] = daily
    return found


def _m365_daily(headers: dict, opener) -> list[dict]:
    """People active with Microsoft 365 Copilot each day of the last 30, from the Copilot user count trend. Empty when the report
    is not given: the rest of the read stands."""
    report = "getMicrosoft365CopilotUserCountTrend(period='D30')?$format=application/json"
    for url in (f"{GRAPH}/v1.0/copilot/reports/{report}", f"{GRAPH}/beta/reports/{report}"):
        try:
            doc = _get(url, headers, opener)
        except ProviderError:
            continue
        out: dict = {}

        def walk(node):
            if isinstance(node, dict):
                day = node.get("reportDate")
                active = node.get("anyAppActiveUsers", node.get("activeUsers"))
                if day and isinstance(active, (int, float)):
                    out[str(day)[:10]] = int(active)
                for v in node.values():
                    walk(v)
            elif isinstance(node, list):
                for v in node:
                    walk(v)
        walk(doc)
        if out:
            return [{"day": d, "active": n} for d, n in sorted(out.items())]
    return []


# ---------------------------------------------------------------- Cursor

def _ms(d: date) -> int:
    return int(datetime.combine(d, dtime(), timezone.utc).timestamp() * 1000)


def cursor(creds: dict, start: date, end: date, opener=None) -> dict:
    if not creds.get("key"):
        raise ProviderError("the Cursor admin key is missing")
    headers = {"Authorization": "Basic " + base64.b64encode(f"{creds['key']}:".encode()).decode()}
    members = [m for m in _get(f"{CURSOR}/teams/members", headers, opener).get("teamMembers") or [] if not m.get("isRemoved")]
    active: dict = {}
    days: list = []  # each person's active days: light users and regular users
    spend: list = []  # what each person was charged on demand: spend caps and concentration
    since = end - timedelta(days=30)
    for page in range(1, MAX_PAGES + 1):
        doc = _get(f"{CURSOR}/teams/daily-usage-data", headers, opener, body={"startDate": _ms(since), "endDate": _ms(end), "page": page, "pageSize": 500})
        for row in doc.get("data") or []:
            if row.get("isActive") and row.get("email"):
                day = row.get("day") or datetime.fromtimestamp(int(row.get("date") or 0) / 1000, timezone.utc).date().isoformat()
                active[row["email"]] = max(active.get(row["email"], ""), day)
                days.append({"day": day, "user": row["email"].strip().lower()})
        if not (doc.get("pagination") or {}).get("hasNextPage"):
            break
    costs, usage = [], []
    for page in range(1, MAX_PAGES + 1):
        doc = _get(f"{CURSOR}/teams/filtered-usage-events", headers, opener,
                   body={"startDate": _ms(start), "endDate": _ms(end) - 1, "page": page, "pageSize": 1000})
        for e in doc.get("usageEvents") or []:
            day = datetime.fromtimestamp(int(e.get("timestamp") or 0) / 1000, timezone.utc).date().isoformat()
            model = e.get("model") or ""
            cents = Decimal(str(e.get("chargedCents") or 0))
            if cents:
                costs.append({"day": day, "model": model, "project": "team", "kind": "usage", "nanos": _nanos(cents / 100)})
                if e.get("userEmail"):
                    spend.append({"day": day, "user": e["userEmail"].strip().lower(), "nanos": _nanos(cents / 100)})
            tokens = e.get("tokenUsage") or {}
            for kind, field in (("input", "inputTokens"), ("output", "outputTokens"), ("cache_read", "cacheReadTokens"), ("cache_write", "cacheWriteTokens")):
                if tokens.get(field):
                    usage.append({"day": day, "model": model, "project": "team", "kind": kind, "tokens": int(tokens[field])})
        if not (doc.get("pagination") or {}).get("hasNextPage"):
            break
    seats = [{"user": m.get("email") or m.get("name") or m.get("id") or "(unknown)", "plan": m.get("role") or "", "assigned_at": None,
              "last_active": active.get(m.get("email")), "ending": None} for m in members]
    set_price = _seat_price("cursor")
    return {"costs": _merge(costs, "nanos"), "usage": _merge(usage, "tokens"), "seats": seats, "activity": days, "user_spend": spend,
            "covers": {"activity": since.isoformat(), "user_spend": start.isoformat()},
            "summary": {"plan": "Cursor team", "seats": len(seats), "bought": None,
                        "seat_price_nanos": _nanos(set_price) if set_price is not None else None, "price_source": "set" if set_price is not None else None}}
