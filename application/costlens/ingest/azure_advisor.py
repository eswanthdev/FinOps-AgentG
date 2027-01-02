"""Copy Azure Advisor's cost recommendations into the CostLens data lake.

The jobs function signs in as the same read-only identity that reads the cost export (Reader on the subscription is enough),
lists the subscriptions it can see and reads each one's Advisor recommendations in the Cost category. It keeps a fixed set
of fields, never the whole response, and writes one JSON file to the Azure bucket of the lake:
s3://<lake>-azure-<account>/azure/advisor/recommendations.json. The web application reads that file for Optimize.

Nothing is written to Azure: no recommendation is generated, dismissed or postponed from here. Amounts stay exact decimal
text in the currency Advisor reports, so the page can refuse an amount in a currency other than the bill's.
"""
from __future__ import annotations

import json
import re
import urllib.error
import urllib.parse
from datetime import datetime, timezone

from .azure_export import AzureExportError, _request, config, exact

ARM = "https://management.azure.com"
KEY = "azure/advisor/recommendations.json"
MAX_SUBSCRIPTIONS = 100
MAX_PAGES = 50
_GUID = re.compile(r"[0-9a-fA-F-]{36}")
# Extended properties worth showing next to a recommendation; everything else Advisor sends is left out.
DETAILS = ("MaxCpuP95", "MaxMemoryP95", "MaxTotalNetworkP95", "MaxCpuP95Lookback", "deploymentId", "roleName", "displaySKU",
           "displayQty", "sku", "vmSize", "qty", "location", "regionId", "currentSku", "targetSku", "recommendationMessage",
           "ObservationPeriodStartDate", "ObservationPeriodEndDate", "lookbackPeriod", "term", "scope", "reservedResourceType")
LINK_HOSTS = ("learn.microsoft.com", "docs.microsoft.com", "aka.ms", "azure.microsoft.com")


class AdvisorError(AzureExportError):
    """A message safe to log: it never holds a secret or a response body."""


def _text(value, limit=300):
    if value is None:
        return None
    text = str(value).strip()
    return text[:limit] if text else None


def _link(url):
    if not isinstance(url, str):
        return None
    parts = urllib.parse.urlsplit(url.strip())
    return url.strip()[:500] if parts.scheme == "https" and parts.hostname in LINK_HOSTS else None


def _day(text):
    try:
        return datetime.fromisoformat(str(text).replace("Z", "+00:00")).date().isoformat()
    except ValueError:
        return None


def _said(exc) -> str:
    """Azure's own reason for refusing a read, in plain text: its error code and the start of its message."""
    try:
        error = json.loads(exc.read() or b"{}").get("error") or {}
    except Exception:  # noqa: BLE001 - not every answer is JSON
        return ""
    text = re.sub(r"[\x00-\x1f\x7f]+", " ", f"{error.get('code') or ''}: {error.get('message') or ''}").strip(" :")
    return f" ({text[:240]})" if text else ""


class Arm:
    """GET requests to Azure Resource Manager with an Entra ID token. Read only; only https://management.azure.com URLs."""

    def __init__(self, credentials: dict, http=_request):
        if not all(isinstance(credentials.get(k), str) and credentials[k] for k in ("tenant_id", "client_id", "client_secret")):
            raise AdvisorError("the Azure secret must hold tenant_id, client_id and client_secret")
        if not _GUID.fullmatch(credentials["tenant_id"]):
            raise AdvisorError("the Azure tenant ID is not valid")
        self.credentials, self.http, self._token = credentials, http, None

    def _headers(self):
        if self._token is None:
            form = urllib.parse.urlencode({"grant_type": "client_credentials", "client_id": self.credentials["client_id"],
                                           "client_secret": self.credentials["client_secret"], "scope": ARM + "/.default"})
            url = f"https://login.microsoftonline.com/{self.credentials['tenant_id']}/oauth2/v2.0/token"
            try:
                self._token = json.loads(self.http(url, form.encode(), {"Content-Type": "application/x-www-form-urlencoded"}))["access_token"]
            except Exception as exc:  # noqa: BLE001 - the response may repeat request details; say only what failed
                raise AdvisorError("Azure sign-in failed for the CostLens reader identity") from exc
        return {"Authorization": "Bearer " + self._token, "Accept": "application/json"}

    def pages(self, url: str, what: str):
        """Every item of a listing, following nextLink within Resource Manager only."""
        for _ in range(MAX_PAGES):
            if not url.startswith(ARM + "/"):
                raise AdvisorError(f"{what}: Azure returned a next page outside Resource Manager")
            try:
                page = json.loads(self.http(url, None, self._headers()))
            except AdvisorError:
                raise
            except urllib.error.HTTPError as exc:
                hint = " (the CostLens reader identity needs the Reader role on the subscription)" if exc.code in (401, 403) else ""
                raise AdvisorError(f"{what} could not be read: HTTP {exc.code}{hint}{_said(exc)}") from exc
            except Exception as exc:  # noqa: BLE001
                raise AdvisorError(f"{what} could not be read: {type(exc).__name__}") from exc
            yield from page.get("value") or []
            url = page.get("nextLink") or ""
            if not url:
                return
        raise AdvisorError(f"{what}: more than {MAX_PAGES} pages")

    def get(self, url: str, what: str) -> dict | None:
        """One read-only GET inside Resource Manager. None when Azure says the item does not exist (404)."""
        if not url.startswith(ARM + "/"):
            raise AdvisorError(f"{what}: not a Resource Manager address")
        try:
            return json.loads(self.http(url, None, self._headers()))
        except AdvisorError:
            raise
        except urllib.error.HTTPError as exc:
            if exc.code == 404:
                return None
            raise AdvisorError(f"{what} could not be read: HTTP {exc.code}") from exc
        except Exception as exc:  # noqa: BLE001
            raise AdvisorError(f"{what} could not be read: {type(exc).__name__}") from exc

    def post(self, url: str, body: dict, what: str) -> dict:
        """One read-only query sent with POST (Azure Resource Graph answers queries this way). Resource Manager only."""
        if not url.startswith(ARM + "/"):
            raise AdvisorError(f"{what}: not a Resource Manager address")
        try:
            return json.loads(self.http(url, json.dumps(body).encode(), {**self._headers(), "Content-Type": "application/json"}))
        except AdvisorError:
            raise
        except urllib.error.HTTPError as exc:
            hint = " (the CostLens reader identity needs the Reader role on the subscription)" if exc.code in (401, 403) else ""
            raise AdvisorError(f"{what} could not be read: HTTP {exc.code}{hint}") from exc
        except Exception as exc:  # noqa: BLE001
            raise AdvisorError(f"{what} could not be read: {type(exc).__name__}") from exc


def subscriptions(arm: Arm) -> list[dict]:
    found = []
    for item in arm.pages(f"{ARM}/subscriptions?api-version=2022-12-01", "the subscription list"):
        sub = str(item.get("subscriptionId") or "")
        if _GUID.fullmatch(sub) and (item.get("state") or "Enabled") in ("Enabled", "PastDue", "Warned"):
            found.append({"id": sub.lower(), "name": _text(item.get("displayName"), 128) or sub.lower()})
    return sorted(found, key=lambda s: s["id"])[:MAX_SUBSCRIPTIONS]


def normalise(item: dict, subscription: str) -> dict | None:
    """One Advisor recommendation, reduced to the fields CostLens shows. None for anything that is not a cost recommendation."""
    p = item.get("properties") or {}
    if str(p.get("category") or "").lower() != "cost":
        return None
    name = str(item.get("name") or "")
    if not _GUID.fullmatch(name):
        return None
    ext = p.get("extendedProperties") or {}
    meta = p.get("resourceMetadata") or {}
    full = str(item.get("id") or "")
    resource = str(meta.get("resourceId") or full.split("/providers/Microsoft.Advisor/recommendations/")[0])
    short = p.get("shortDescription") or {}
    details = {k: _text(ext[k], 120) for k in DETAILS if ext.get(k) not in (None, "")}
    return {
        "name": name.lower(), "subscription_id": subscription,
        "resource_id": resource[:600], "resource_type": (_text(p.get("impactedField"), 200) or "").lower(),
        "resource_name": _text(p.get("impactedValue"), 200),
        "impact": _text(p.get("impact"), 20), "problem": _text(short.get("problem")), "solution": _text(short.get("solution")),
        "type_id": _text(p.get("recommendationTypeId"), 60), "updated": _day(p.get("lastUpdated")),
        "savings": exact(ext.get("savingsAmount"), 4), "annual_savings": exact(ext.get("annualSavingsAmount"), 4),
        "currency": (_text(ext.get("savingsCurrency"), 3) or "").upper() or None,
        "region": _text(ext.get("region") or ext.get("location") or meta.get("location"), 60),
        "current": _text(ext.get("currentSku"), 120), "target": _text(ext.get("targetSku"), 120),
        "term": _text(ext.get("term"), 10), "lookback": _text(ext.get("lookbackPeriod"), 10),
        "reserved_type": _text(ext.get("reservedResourceType"), 60), "scope": _text(ext.get("scope"), 30),
        "link": _link(p.get("learnMoreLink")), "label": _text(p.get("label"), 200), "details": details,
    }


def collect(arm: Arm, now: datetime | None = None) -> dict:
    """Every subscription's cost recommendations. One unreadable subscription is noted; the others are still read."""
    now = now or datetime.now(timezone.utc)
    subs, recs, errors = subscriptions(arm), [], []
    for sub in subs:
        url = (f"{ARM}/subscriptions/{sub['id']}/providers/Microsoft.Advisor/recommendations?api-version=2023-01-01&"
               + urllib.parse.urlencode({"$filter": "Category eq 'Cost'"}))
        try:
            for item in arm.pages(url, f"Advisor recommendations of subscription {sub['id']}"):
                rec = normalise(item, sub["id"])
                if rec is not None:
                    recs.append(rec)
        except AdvisorError as exc:
            errors.append(str(exc))
    recs.sort(key=lambda r: (r["subscription_id"], r["resource_id"].lower(), r["name"]))
    return {"version": 1, "read_at": now.replace(microsecond=0).isoformat(), "subscriptions": subs, "recommendations": recs, "errors": errors}


def write(s3, settings: dict, account: str, doc: dict) -> None:
    s3.put_object(Bucket=settings["bucket"], Key=KEY, Body=json.dumps(doc, sort_keys=True).encode(), ExpectedBucketOwner=account,
                  ContentType="application/json")


def reader_secret() -> dict:
    """The CostLens reader identity's sign-in, from the secret the operator configured. Read at run time and never logged."""
    import os

    import boto3
    return json.loads(boto3.client("secretsmanager").get_secret_value(SecretId=os.environ["COSTLENS_AZURE_SECRET"])["SecretString"])


def run() -> dict:
    """The scheduled step: read Advisor, write the file. The cost export copy is a separate step and runs either way."""
    import os

    import boto3
    settings = config()
    doc = collect(Arm(reader_secret()))
    if not doc["subscriptions"]:
        raise AdvisorError("the CostLens reader identity sees no subscription; give it the Reader role on the subscription")
    write(boto3.client("s3"), settings, os.environ["COSTLENS_ACCOUNT"], doc)
    return {"subscriptions": len(doc["subscriptions"]), "recommendations": len(doc["recommendations"]), "errors": doc["errors"]}
