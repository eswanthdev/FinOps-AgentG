"""SaaS vendors' cost and usage, down to the meter: what each vendor charged for, how much was used, and at what unit price.

Every vendor lands in one table in the shape of FOCUS (the FinOps Foundation's billing format): day, product, meter, resource,
quantity, unit, cost, list cost, currency, and what paid for it (a commitment, on demand, a credit). Vendors that publish FOCUS are read
through one reader; the others through their own billing APIs. All access is read-only, with a key the operator stores.

  Elastic Cloud  Billing costs API: for each deployment, capacity by resource, and data transfer and storage by meter (data in, data
                 out, data between nodes, snapshot storage and API calls). Charged in Elastic Consumption Units, worth $1.00 each.
  Datadog        Estimated cost by product, with what was committed and what was on demand (this month and last).
  Snowflake      SNOWFLAKE.ORGANIZATION_USAGE.USAGE_IN_CURRENCY_DAILY through the SQL API: compute, storage and data transfer by account,
                 and whether each was paid from the capacity commitment or as overage. One fixed query; nothing else is run.
  MongoDB Atlas  The FOCUS Data API (FOCUS 1.3): one report per invoice.
  A FOCUS file   Any vendor's FOCUS export, uploaded by an administrator.
"""
from __future__ import annotations

import base64
import csv
import gzip
import io
import json
import os
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import date, datetime, timedelta, timezone
from decimal import ROUND_HALF_EVEN, Decimal, InvalidOperation

VENDORS = {"elastic": "Elastic Cloud", "datadog": "Datadog", "snowflake": "Snowflake", "mongodb": "MongoDB Atlas"}
KEEP_DAYS = 400  # a year and a bit: renewals are judged on a year of use
WINDOW = {"elastic": 7}  # days read again on each daily read (Elastic is read one day at a time); 31 for the others
EVERY_HOURS = 20  # vendors report a day or more late: one read a day is enough
AGENT = "CostLens/1.0 (https://costlens.cloudaip.com)"
ATLAS = "https://cloud.mongodb.com"
MAX_UPLOAD = 5 * 1024 * 1024
MAX_INSTANCES = 25


class VendorError(RuntimeError):
    """A vendor refused or failed. The text is safe to show: it never holds the key."""


def configured(vendor: str) -> bool:
    v = vendor.upper()
    return bool(os.environ.get(f"COSTLENS_SAAS_{v}_SECRET") or os.environ.get(f"COSTLENS_SAAS_{v}_KEY"))


def credentials(vendor: str) -> dict:
    """What the operator stored for a vendor, as JSON fields. Read when the vendor is read, never kept."""
    v = vendor.upper()
    text = os.environ.get(f"COSTLENS_SAAS_{v}_KEY", "").strip()
    if not text:
        import boto3
        text = boto3.client("secretsmanager").get_secret_value(SecretId=os.environ[f"COSTLENS_SAAS_{v}_SECRET"])["SecretString"].strip()
    try:
        doc = json.loads(text)
    except ValueError:
        return {"key": text}
    return {k: str(v).strip() for k, v in doc.items()} if isinstance(doc, dict) else {"key": text}


def _call(url: str, headers: dict, opener=None, body: dict | None = None, form: dict | None = None, raw: bool = False):
    """GET, or POST with a JSON body or a form. JSON back, or the bytes when raw."""
    data = json.dumps(body).encode() if body is not None else urllib.parse.urlencode(form).encode() if form is not None else None
    kind = {"Content-Type": "application/json"} if body is not None else {"Content-Type": "application/x-www-form-urlencoded"} if form is not None else {}
    request = urllib.request.Request(url, data=data, method="POST" if data is not None else "GET",
                                     headers={"Accept": "application/json", **headers, **kind, "User-Agent": AGENT})
    try:
        with (opener or urllib.request.urlopen)(request, timeout=60) as r:
            got = r.read()
    except urllib.error.HTTPError as e:
        reason = {401: "the key was refused", 403: "the key may not read billing (a billing viewer or admin role is needed)",
                  404: "not found", 429: "the vendor asked CostLens to slow down"}.get(e.code, f"the vendor answered {e.code}")
        raise VendorError(reason) from None
    except (urllib.error.URLError, TimeoutError) as e:
        raise VendorError(f"the vendor could not be reached ({type(e).__name__})") from None
    if raw:
        return gzip.decompress(got) if got[:2] == b"\x1f\x8b" else got
    try:
        return json.loads(got)
    except ValueError:
        raise VendorError("the vendor's answer was not JSON") from None


def _nanos(amount) -> int:
    return int((Decimal(str(amount)) * 10**9).to_integral_value(ROUND_HALF_EVEN))


def _dec(text) -> Decimal | None:
    if text is None or text == "":
        return None
    try:
        return Decimal(str(text))
    except InvalidOperation:
        return None


def _row(day, product, meter, resource, unit, quantity, cost, currency, list_cost=None, paid_from="") -> dict:
    return {"day": str(day)[:10], "product": product or "Other", "meter": meter or "Other", "resource": resource or "", "unit": unit or "",
            "quantity": float(quantity) if quantity is not None else None, "nanos": _nanos(cost),
            "list_nanos": _nanos(list_cost) if list_cost is not None else None, "currency": (currency or "USD").upper()[:3], "paid_from": paid_from or ""}


# ---------------------------------------------------------------- FOCUS (any vendor that publishes it, and uploaded files)

def from_focus(text: str) -> list[dict]:
    """Rows of a FOCUS export (1.0 to 1.3). Taxes are left out; credits stay, negative, marked as credits."""
    out = []
    for r in csv.DictReader(io.StringIO(text.lstrip("\ufeff"))):
        def g(*names):
            return next((r[n].strip() for n in names if (r.get(n) or "").strip()), "")
        category = g("ChargeCategory").lower()
        day, cost = g("ChargePeriodStart")[:10], _dec(g("BilledCost", "EffectiveCost"))
        if category == "tax" or not re.fullmatch(r"\d{4}-\d{2}-\d{2}", day) or cost is None:
            continue
        paid = "credit" if category == "credit" else "commitment" if g("CommitmentDiscountId", "ContractApplied") else ""
        out.append(_row(day, g("ServiceName", "ServiceCategory"), g("SkuMeter", "ChargeDescription", "SkuId"),
                        g("ResourceName", "ResourceId", "SubAccountName"), g("ConsumedUnit", "PricingUnit"),
                        _dec(g("ConsumedQuantity", "PricingQuantity")), cost, g("BillingCurrency"), _dec(g("ListCost")), paid))
    return out


# ---------------------------------------------------------------- Elastic Cloud

def _elastic_unit(formatted: str) -> tuple[Decimal | None, str]:
    """'1.5 GB' -> (1.5, 'GB'); '12,345 requests' -> (12345, 'requests')."""
    m = re.match(r"\s*([\d.,]+)\s*([A-Za-z/ ]*)", formatted or "")
    if not m:
        return None, ""
    return _dec(m.group(1).replace(",", "")), m.group(2).strip()


def _elastic_items(doc: dict, day: str, deployment: str) -> list[dict]:
    rows = []
    for x in doc.get("resources") or []:  # capacity: what each instance size ran for, and its price
        rows.append(_row(day, x.get("kind") or "capacity", f"Capacity: {x.get('name') or x.get('sku') or 'instances'}", deployment, "hours",
                         x.get("hours"), x.get("price") or 0, "USD"))
    for x in doc.get("data_transfer_and_storage") or []:
        quantity, unit = _elastic_unit((x.get("quantity") or {}).get("formatted_value", ""))
        rows.append(_row(day, "data transfer and storage", x.get("name") or x.get("type"), deployment, unit,
                         quantity, x.get("cost") or 0, "USD"))
    return rows


def elastic(creds: dict, start: date, end: date, opener=None) -> list[dict]:
    """Each deployment's itemized costs, one day at a time. Costs are in Elastic Consumption Units, worth $1.00 each."""
    org = urllib.parse.quote(creds.get("organization_id") or creds.get("org") or "", safe="")
    if not org:
        raise VendorError("the stored key has no organization_id")
    headers = {"Authorization": f"ApiKey {creds.get('api_key') or creds.get('key')}"}
    base = (creds.get("base") or "https://api.elastic-cloud.com").rstrip("/")
    span = {"from": f"{start.isoformat()}T00:00:00Z", "to": f"{end.isoformat()}T00:00:00Z"}
    paths = ((f"/api/v2/billing/organizations/{org}/costs/instances", f"/api/v2/billing/organizations/{org}/costs/instances/{{id}}/items"),
             (f"/api/v1/billing/costs/{org}/deployments", f"/api/v1/billing/costs/{org}/deployments/{{id}}/items"))
    for listing, items in paths:  # the v2 billing API first; the older v1 one where v2 is not there
        try:
            doc = _call(base + listing + "?" + urllib.parse.urlencode(span), headers, opener)
        except VendorError as e:
            if str(e) == "not found":
                continue
            raise
        found = doc.get("instances") or doc.get("deployments") or []
        rows = []
        for x in found[:MAX_INSTANCES]:
            ident = x.get("id") or x.get("instance_id") or x.get("deployment_id")
            name = x.get("name") or x.get("instance_name") or x.get("deployment_name") or ident
            if not ident:
                continue
            day = start
            while day < end:
                one = {"from": f"{day.isoformat()}T00:00:00Z", "to": f"{(day + timedelta(days=1)).isoformat()}T00:00:00Z"}
                rows += _elastic_items(_call(base + items.format(id=urllib.parse.quote(str(ident), safe="")) + "?" + urllib.parse.urlencode(one),
                                             headers, opener), day.isoformat(), name)
                day += timedelta(days=1)
        return rows
    raise VendorError("the Elastic billing costs API was not found for this organization")


# ---------------------------------------------------------------- Datadog

DATADOG_PAID = {"committed": "commitment", "on_demand": "on demand"}


def datadog(creds: dict, start: date, end: date, opener=None) -> list[dict]:
    """Estimated cost by product and day, split into what the commitment covered and what was on demand. Datadog keeps the current
    and previous month here; the read never asks for more than 31 days."""
    site = creds.get("site") or "datadoghq.com"
    if not re.fullmatch(r"[a-z0-9.-]+", site):
        raise VendorError("the stored Datadog site is not a site name")
    headers = {"DD-API-KEY": creds.get("api_key", ""), "DD-APPLICATION-KEY": creds.get("app_key", "")}
    query = urllib.parse.urlencode({"start_date": start.isoformat(), "end_date": (end - timedelta(days=1)).isoformat()})
    doc = _call(f"https://api.{site}/api/v2/usage/estimated_cost?{query}", headers, opener)
    rows = []
    for item in doc.get("data") or []:
        a = item.get("attributes") or {}
        day, org = str(a.get("date") or "")[:10], a.get("org_name") or ""
        charges = a.get("charges") or []
        split = [c for c in charges if c.get("charge_type") in DATADOG_PAID]
        for c in split or [c for c in charges if c.get("charge_type") in (None, "total")]:
            if c.get("cost"):
                rows.append(_row(day, "Datadog", c.get("product_name"), org, "", None, c["cost"], "USD", paid_from=DATADOG_PAID.get(c.get("charge_type"), "")))
    return rows


# ---------------------------------------------------------------- Snowflake

SNOWFLAKE_PAID = {"capacity": "commitment", "rollover": "commitment", "overage": "on demand", "free usage": "free", "rebate": "credit", "support_credit": "credit"}
SNOWFLAKE_SQL = ("SELECT USAGE_DATE, ACCOUNT_NAME, RATING_TYPE, SERVICE_TYPE, USAGE_TYPE, USAGE, CURRENCY, USAGE_IN_CURRENCY, BALANCE_SOURCE "
                 "FROM SNOWFLAKE.ORGANIZATION_USAGE.USAGE_IN_CURRENCY_DAILY WHERE USAGE_DATE >= '{start}' AND USAGE_DATE < '{end}'")


def snowflake(creds: dict, start: date, end: date, opener=None, sleep=time.sleep) -> list[dict]:
    """The organisation's daily usage in currency, through the SQL API with a programmatic access token. One fixed query."""
    account = creds.get("account", "")
    if not re.fullmatch(r"[A-Za-z0-9_.-]+", account):
        raise VendorError("the stored Snowflake account is not an account identifier")
    base = f"https://{account}.snowflakecomputing.com/api/v2/statements"
    headers = {"Authorization": f"Bearer {creds.get('token') or creds.get('key')}", "X-Snowflake-Authorization-Token-Type": "PROGRAMMATIC_ACCESS_TOKEN"}
    body = {"statement": SNOWFLAKE_SQL.format(start=start.isoformat(), end=end.isoformat()), "timeout": 120,
            **({"warehouse": creds["warehouse"]} if creds.get("warehouse") else {}), **({"role": creds["role"]} if creds.get("role") else {})}
    doc = _call(base, headers, opener, body=body)
    for _ in range(40):  # a statement that runs longer answers with a handle to ask again
        if doc.get("data") is not None or not doc.get("statementHandle"):
            break
        sleep(3)
        doc = _call(f"{base}/{doc['statementHandle']}", headers, opener)
    if doc.get("data") is None:
        raise VendorError("the Snowflake query did not finish in time")
    meta = doc.get("resultSetMetaData") or {}
    names = [c["name"].upper() for c in meta.get("rowType") or []]
    data = list(doc["data"])
    for part in range(1, len(meta.get("partitionInfo") or [])):
        data += _call(f"{base}/{doc['statementHandle']}?partition={part}", headers, opener).get("data") or []
    rows = []
    for values in data:
        r = dict(zip(names, values))
        rating = (r.get("RATING_TYPE") or "other").lower()
        unit = "credits" if rating == "compute" else "TB" if rating in ("storage", "data_transfer", "data transfer") else ""
        rows.append(_row(r.get("USAGE_DATE"), rating.replace("_", " "), (r.get("SERVICE_TYPE") or r.get("USAGE_TYPE") or "").lower().replace("_", " "),
                         r.get("ACCOUNT_NAME"), unit, _dec(r.get("USAGE")), _dec(r.get("USAGE_IN_CURRENCY")) or 0, r.get("CURRENCY"),
                         paid_from=SNOWFLAKE_PAID.get((r.get("BALANCE_SOURCE") or "").lower(), "")))
    return rows


# ---------------------------------------------------------------- MongoDB Atlas (FOCUS Data API)

def mongodb(creds: dict, start: date, end: date, opener=None, sleep=time.sleep) -> list[dict]:
    """Each invoice of the months read, as a FOCUS 1.3 report, with a service account (client id and secret)."""
    org = urllib.parse.quote(creds.get("org_id", ""), safe="")
    if not org:
        raise VendorError("the stored key has no org_id")
    basic = base64.b64encode(f"{creds.get('client_id', '')}:{creds.get('client_secret', '')}".encode()).decode()
    token = _call(f"{ATLAS}/api/oauth/token", {"Authorization": f"Basic {basic}"}, opener, form={"grant_type": "client_credentials"}).get("access_token")
    if not token:
        raise VendorError("MongoDB gave no access token")
    headers = {"Authorization": f"Bearer {token}", "Accept": "application/vnd.atlas.2025-03-12+json"}
    months, day = [], start.replace(day=1)
    while day < end:
        months.append((day.year, day.month))
        day = (day + timedelta(days=32)).replace(day=1)
    rows = []
    for year, month in months:
        found = _call(f"{ATLAS}/api/atlas/v2/orgs/{org}/associatedInvoices?" + urllib.parse.urlencode({"month": month, "year": year, "includeLinkedOrgs": "true"}),
                      headers, opener)
        for invoice in found.get("associatedInvoices") or []:
            ident = urllib.parse.quote(str(invoice.get("invoiceId")), safe="")
            report = _call(f"{ATLAS}/api/atlas/v2/orgs/{org}/invoices/{ident}/reports", headers, opener,
                           body={"reportType": "FOCUS", "reportFormat": "CSV", "formatSpecVersion": "1.3"})
            report_id = urllib.parse.quote(str(report.get("reportId")), safe="")  # later answers need not repeat it
            wait = 5
            for _ in range(12):  # MongoDB asks for no more than one look every five seconds, longer as the job runs on
                if report.get("state") in ("SUCCEEDED", "FAILED"):
                    break
                sleep(wait)
                wait = min(wait * 2, 30)
                report = _call(f"{ATLAS}/api/atlas/v2/orgs/{org}/invoices/{ident}/reports/{report_id}", headers, opener)
            if report.get("state") != "SUCCEEDED" or not report.get("downloadUrl"):
                raise VendorError(f"MongoDB's FOCUS report did not finish ({report.get('failureReason') or report.get('state') or 'no answer'})")
            text = _call(report["downloadUrl"], {}, opener, raw=True).decode("utf-8", "replace")  # a signed link: no key is sent
            rows += [r for r in from_focus(text) if start.isoformat() <= r["day"] < end.isoformat()]
    return rows


def _readers():
    return {"elastic": elastic, "datadog": datadog, "snowflake": snowflake, "mongodb": mongodb}


# ---------------------------------------------------------------- keeping it

def save(conn, vendor: str, name: str, source: str, start: date, end: date, rows: list[dict], now: datetime) -> dict:
    """Replace the days read; keep KEEP_DAYS. Rows with the same day, product, meter, resource and payment are added together."""
    merged: dict = {}
    for r in rows:
        k = (r["day"], r["product"], r["meter"], r["resource"], r["paid_from"])
        old = merged.get(k)
        if old is None:
            merged[k] = dict(r)
            continue
        old["nanos"] += r["nanos"]
        old["list_nanos"] = (old["list_nanos"] or 0) + r["list_nanos"] if r["list_nanos"] is not None else old["list_nanos"]
        old["quantity"] = (old["quantity"] or 0) + r["quantity"] if r["quantity"] is not None else old["quantity"]
    oldest = (now.date() - timedelta(days=KEEP_DAYS)).isoformat()
    conn.execute("DELETE FROM saas_costs WHERE vendor = ? AND ((day >= ? AND day < ?) OR day < ?)", (vendor, start.isoformat(), end.isoformat(), oldest))
    conn.executemany("INSERT INTO saas_costs (vendor, day, product, meter, resource, paid_from, unit, quantity, nanos, list_nanos, currency) "
                     "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                     [(vendor, r["day"], r["product"], r["meter"], r["resource"], r["paid_from"], r["unit"], r["quantity"], r["nanos"], r["list_nanos"], r["currency"])
                      for r in merged.values() if start.isoformat() <= r["day"] < end.isoformat() and r["day"] >= oldest])
    conn.execute("INSERT INTO saas_vendors (vendor, name, source, refreshed_at, error, error_at) VALUES (?, ?, ?, ?, NULL, NULL) "
                 "ON CONFLICT(vendor) DO UPDATE SET name = excluded.name, source = excluded.source, refreshed_at = excluded.refreshed_at, error = NULL, error_at = NULL",
                 (vendor, name, source, now.isoformat(timespec="seconds")))
    conn.commit()
    return {"vendor": vendor, "days": (end - start).days, "rows": len(merged)}


def note(conn, vendor: str, error: str, now: datetime) -> None:
    conn.execute("INSERT INTO saas_vendors (vendor, name, source, error, error_at) VALUES (?, ?, 'api', ?, ?) "
                 "ON CONFLICT(vendor) DO UPDATE SET error = excluded.error, error_at = excluded.error_at",
                 (vendor, VENDORS.get(vendor, vendor), error[:300], now.isoformat(timespec="seconds")))
    conn.commit()


def refresh(conn, now: datetime | None = None, vendors=None, readers=None, keys=None, full: bool = False) -> dict:
    """Read each connected vendor once a day: the last 31 days (7 for Elastic), or 90 the first time."""
    now = now or datetime.now(timezone.utc)
    done = {}
    for vendor in vendors or [v for v in VENDORS if configured(v)]:
        row = conn.execute("SELECT refreshed_at FROM saas_vendors WHERE vendor = ?", (vendor,)).fetchone()
        last = datetime.fromisoformat(row[0]) if row and row[0] else None
        if not full and last and now - last < timedelta(hours=EVERY_HOURS):
            continue
        end = now.date() + timedelta(days=1)
        start = end - timedelta(days=90 if not last or full else WINDOW.get(vendor, 31))
        if vendor == "datadog":  # Datadog keeps this month and last only
            start = max(start, (now.date().replace(day=1) - timedelta(days=1)).replace(day=1))
        try:
            given = (keys or {}).get(vendor)
            creds = given if isinstance(given, dict) else credentials(vendor)
            rows = (readers or _readers())[vendor](creds, start, end)
            done[vendor] = save(conn, vendor, VENDORS[vendor], "api", start, end, rows, now)
        except VendorError as e:
            note(conn, vendor, str(e), now)
            done[vendor] = {"vendor": vendor, "error": str(e)}
        except Exception as e:  # noqa: BLE001 - a secret that cannot be read, or an answer of an unknown shape
            text = f"could not be read ({type(e).__name__})"
            note(conn, vendor, text, now)
            done[vendor] = {"vendor": vendor, "error": text}
    return done


def upload(conn, name: str, text: str, now: datetime) -> dict:
    """An administrator's FOCUS file for a vendor CostLens has no reader for. It replaces the days the file covers."""
    name = re.sub(r"\s+", " ", (name or "").strip())[:60]
    slug = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")[:40]
    if not slug:
        raise VendorError("give the vendor a name")
    if len(text.encode()) > MAX_UPLOAD:
        raise VendorError("the file is larger than 5 MB: upload one month at a time")
    rows = from_focus(text)
    if not rows:
        raise VendorError("no FOCUS rows found: the file needs at least the ChargePeriodStart and BilledCost columns")
    days = sorted(r["day"] for r in rows)
    start, end = date.fromisoformat(days[0]), date.fromisoformat(days[-1]) + timedelta(days=1)
    return save(conn, f"file-{slug}", name, "file", start, end, rows, now)
