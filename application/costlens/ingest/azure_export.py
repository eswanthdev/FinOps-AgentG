"""Copy the Azure cost export into the CostLens data lake.

Azure Cost Management writes a daily "Actual cost" export (month to date) to a storage account. This job signs in as the
read-only identity, finds the newest run of each month, turns its rows into one fixed set of columns and writes one Parquet
file per month to S3, where the Glue table `azure_cost` reads them through Athena like every other source.

Nothing is written to Azure. Column names differ between Azure agreement types and dataset versions, so each canonical column
lists the names it accepts; a run without a date or cost column stops with the names it found, never with guessed values.
Amounts are copied as exact decimal text in the billing currency. Configured by COSTLENS_AZURE (JSON, no secrets) and
COSTLENS_AZURE_SECRET (the name of the AWS Secrets Manager secret holding tenant_id, client_id and client_secret).
"""
from __future__ import annotations

import csv
import gzip
import io
import json
import os
import re
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from datetime import date, datetime
from decimal import ROUND_HALF_EVEN, Decimal, InvalidOperation

API_VERSION = "2023-11-03"
MAX_RUN_BYTES = 300 * 1024 * 1024  # one month of one export; well inside the jobs function's memory
MAX_EXPORTS = 10  # export folders read, one per subscription
COLUMNS = ("day", "billing_period", "subscription_id", "subscription_name", "resource_group", "location", "service",
           "service_detail", "meter", "resource_id", "resource_name", "charge_type", "publisher_type", "cost", "currency",
           "quantity", "unit", "tags", "pricing_model", "payg_cost")
# canonical column -> names Azure uses for it (compared without case, spaces or underscores), first match wins
ALIASES = {
    "day": ("date", "usagedatetime", "usagedate", "chargeperiodstart"),
    "cost": ("costinbillingcurrency", "pretaxcost", "cost", "billedcost", "costinbillingcurrencyamount"),
    "currency": ("billingcurrency", "billingcurrencycode", "currency"),
    "subscription_id": ("subscriptionid", "subscriptionguid"),
    "subscription_name": ("subscriptionname",),
    "resource_group": ("resourcegroup", "resourcegroupname"),
    "location": ("resourcelocation", "location", "regionname"),
    "service": ("metercategory", "servicename", "consumedservice"),
    "service_detail": ("metersubcategory", "servicesubcategory"),
    "meter": ("metername",),
    "resource_id": ("resourceid", "instanceid", "instancename"),
    "charge_type": ("chargetype",),
    "publisher_type": ("publishertype",),
    "quantity": ("quantity", "usagequantity", "consumedquantity"),
    "unit": ("unitofmeasure", "unit", "consumedunit"),
    "tags": ("tags",),
    # how the line was priced (Microsoft Customer Agreement and EA name it PricingModel, FOCUS PricingCategory), and the same use at
    # pay-as-you-go prices (paygCostInBillingCurrency, FOCUS ListCost; EA gives PayGPrice per unit instead). Older exports have neither.
    "pricing_model": ("pricingmodel", "pricingcategory"),
    "payg_cost": ("paygcostinbillingcurrency", "listcost"),
    "payg_price": ("paygprice",),
}
# Azure's words for how a line was priced, as three: pay-as-you-go, Spot, or a commitment (reservation or savings plan).
PRICING = {"ondemand": "OnDemand", "standard": "OnDemand", "spot": "Spot", "dynamic": "Spot", "reservation": "Reservation",
           "savingsplan": "SavingsPlan", "committed": "Commitment"}  # reservations and savings plans kept apart for Commitments coverage
REQUIRED = ("day", "cost")
_ACCOUNT = re.compile(r"[a-z0-9]{3,24}")
_CONTAINER = re.compile(r"[a-z0-9](?!.*--)[a-z0-9-]{1,61}[a-z0-9]")
_PREFIX = re.compile(r"[A-Za-z0-9_./=-]{0,400}")
_RANGE = re.compile(r"(?:^|/)(\d{8})-(\d{8})/")
_DATA = (".parquet", ".csv", ".csv.gz")


class AzureExportError(RuntimeError):
    """A message safe to log: it never holds a secret or a row of data."""


def config(raw: str | None = None) -> dict:
    """The operator's settings, checked. The storage account and folder are never taken from anywhere else."""
    found = json.loads(raw if raw is not None else os.environ.get("COSTLENS_AZURE", "") or "{}")
    if not isinstance(found, dict) or set(found) - {"storage_account", "container", "prefix", "bucket", "key_prefix"}:
        raise AzureExportError("COSTLENS_AZURE has unknown settings")
    account, container = found.get("storage_account", ""), found.get("container", "")
    # one export folder, or several separated by commas: one export per subscription, all in the same storage container
    raw_prefixes = found.get("prefix", "")
    prefixes = [x.strip().strip("/") for x in raw_prefixes.split(",")] if isinstance(raw_prefixes, str) else [None]
    bucket, key_prefix = found.get("bucket", ""), found.get("key_prefix", "azure/cost").strip("/")
    if not _ACCOUNT.fullmatch(account) or not _CONTAINER.fullmatch(container) or not 1 <= len(prefixes) <= MAX_EXPORTS \
            or any(x is None or not _PREFIX.fullmatch(x) or ".." in x for x in prefixes) or len(set(prefixes)) != len(prefixes) \
            or (len(prefixes) > 1 and any(a != b and (a + "/").startswith(b + "/") for a in prefixes for b in prefixes)):
        raise AzureExportError("COSTLENS_AZURE storage account, container or prefix is not valid")
    if not re.fullmatch(r"[a-z0-9][a-z0-9.-]{1,61}[a-z0-9]", bucket) or not re.fullmatch(r"[A-Za-z0-9_/-]{1,200}", key_prefix):
        raise AzureExportError("COSTLENS_AZURE bucket or key prefix is not valid")
    folders = [x + "/" if x else "" for x in prefixes]
    return {"storage_account": account, "container": container, "prefix": folders[0], "prefixes": folders,
            "bucket": bucket, "key_prefix": key_prefix}


def enabled() -> bool:
    return bool(os.environ.get("COSTLENS_AZURE", "").strip() and os.environ.get("COSTLENS_AZURE_SECRET", "").strip())


# ------------------------------------------------------------------ Azure (read only)
def _request(url, data=None, headers=None, timeout=60):
    request = urllib.request.Request(url, data=data, headers=headers or {}, method="POST" if data is not None else "GET")
    with urllib.request.urlopen(request, timeout=timeout) as response:  # noqa: S310 - fixed https Azure endpoints only
        return response.read()


class AzureBlobs:
    """List and read blobs of one container with an Entra ID token. Read only."""

    def __init__(self, account: str, container: str, credentials: dict, http=_request):
        if not all(isinstance(credentials.get(k), str) and credentials[k] for k in ("tenant_id", "client_id", "client_secret")):
            raise AzureExportError("the Azure secret must hold tenant_id, client_id and client_secret")
        if not re.fullmatch(r"[0-9a-fA-F-]{36}", credentials["tenant_id"]):
            raise AzureExportError("the Azure tenant ID is not valid")
        self.base = f"https://{account}.blob.core.windows.net/{container}"
        self.credentials, self.http, self._token = credentials, http, None

    def _headers(self):
        if self._token is None:
            form = urllib.parse.urlencode({"grant_type": "client_credentials", "client_id": self.credentials["client_id"],
                                           "client_secret": self.credentials["client_secret"], "scope": "https://storage.azure.com/.default"})
            url = f"https://login.microsoftonline.com/{self.credentials['tenant_id']}/oauth2/v2.0/token"
            try:
                self._token = json.loads(self.http(url, form.encode(), {"Content-Type": "application/x-www-form-urlencoded"}))["access_token"]
            except Exception as exc:  # noqa: BLE001 - the response may repeat request details; say only what failed
                raise AzureExportError("Azure sign-in failed for the CostLens reader identity") from exc
        return {"Authorization": "Bearer " + self._token, "x-ms-version": API_VERSION}

    def list(self, prefix: str) -> list[dict]:
        blobs, marker = [], ""
        while True:
            query = {"restype": "container", "comp": "list", "prefix": prefix, "maxresults": "5000"}
            if marker:
                query["marker"] = marker
            try:
                root = ET.fromstring(self.http(self.base + "?" + urllib.parse.urlencode(query), None, self._headers()))
            except AzureExportError:
                raise
            except Exception as exc:  # noqa: BLE001
                raise AzureExportError("the export container could not be listed; check the Storage Blob Data Reader role") from exc
            for blob in root.iter("Blob"):
                props = blob.find("Properties")
                blobs.append({"name": blob.findtext("Name", ""), "size": int(props.findtext("Content-Length", "0") or 0),
                              "modified": props.findtext("Last-Modified", "")})
            marker = root.findtext("NextMarker") or ""
            if not marker:
                return blobs

    def read(self, name: str) -> bytes:
        try:
            return self.http(self.base + "/" + urllib.parse.quote(name), None, self._headers(), 300)
        except Exception as exc:  # noqa: BLE001
            raise AzureExportError("an export file could not be read") from exc


# ------------------------------------------------------------------ choosing the run to copy
def _modified(text: str) -> datetime:
    try:
        return datetime.strptime(text, "%a, %d %b %Y %H:%M:%S %Z")
    except ValueError:
        return datetime.min


def latest_runs(blobs: list[dict], prefix: str) -> dict:
    """For each month folder of the export, the files of its newest run.

    An export writes <prefix><export>/<YYYYMMDD-YYYYMMDD>/<run>/... ; a run is the folder that holds the data files. The newest
    run is the one whose files were written last, so a run that is still being written is never mixed with an older one."""
    runs = {}
    for blob in blobs:
        name = blob["name"]
        if not name.startswith(prefix) or not name.lower().endswith(_DATA):
            continue
        found = _RANGE.search(name[len(prefix):])
        if not found:
            continue
        folder = name.rsplit("/", 1)[0]
        runs.setdefault(found.group(1)[:6], {}).setdefault(folder, []).append(blob)
    chosen = {}
    for month, folders in runs.items():
        folder, files = max(folders.items(), key=lambda item: (max(_modified(b["modified"]) for b in item[1]), item[0]))
        chosen[f"{month[:4]}-{month[4:]}"] = {"run": folder, "files": sorted(files, key=lambda b: b["name"]),
                                              "modified": max(b["modified"] for b in files)}
    return chosen


# ------------------------------------------------------------------ rows
def _key(name: str) -> str:
    return re.sub(r"[\s_]", "", str(name)).lower()


def mapping(names) -> dict:
    """Canonical column -> source column name. Raises with the names found when a required column is missing."""
    by_key = {}
    for name in names:
        by_key.setdefault(_key(name), name)
    chosen = {}
    for column, aliases in ALIASES.items():
        for alias in aliases:
            if alias in by_key:
                chosen[column] = by_key[alias]
                break
    missing = [c for c in REQUIRED if c not in chosen]
    if missing:
        shown = ", ".join(sorted(str(n) for n in names)[:80])
        raise AzureExportError(f"the export has no {' or '.join(missing)} column; columns found: {shown}")
    return chosen


def parse_day(value) -> str | None:
    if value is None:
        return None
    if isinstance(value, datetime):
        return value.date().isoformat()
    if isinstance(value, date):
        return value.isoformat()
    text = str(value).strip()
    iso = re.match(r"(\d{4})-(\d{2})-(\d{2})", text)
    if iso:
        return "-".join(iso.groups())
    us = re.match(r"(\d{1,2})/(\d{1,2})/(\d{4})", text)  # pay-as-you-go CSV exports write MM/DD/YYYY
    if us:
        return f"{us.group(3)}-{int(us.group(1)):02d}-{int(us.group(2)):02d}"
    return None


def exact(value, places: int | None = None) -> str | None:
    """Decimal text of an amount. Parquet may hold it as a binary float; its shortest round-trip text is what Azure wrote.
    With places, rounded half-even to that many decimals (the lake keeps amounts at the 10 places Athena converts exactly)."""
    if value is None or value == "":
        return None
    try:
        number = Decimal(repr(value) if isinstance(value, float) else str(value).strip())
    except InvalidOperation:
        return None
    if not number.is_finite():
        return None
    if places is not None:
        number = number.quantize(Decimal(1).scaleb(-places), rounding=ROUND_HALF_EVEN)
    return format(number, "f")


def tags_json(value) -> str:
    """Tags as a JSON object. Some exports write them without the outer braces."""
    if value in (None, ""):
        return "{}"
    if isinstance(value, dict):
        found = value
    else:
        text = str(value).strip()
        found = None
        for candidate in (text, "{" + text + "}"):
            try:
                found = json.loads(candidate)
                break
            except ValueError:
                continue
        if not isinstance(found, dict):
            return "{}"
    return json.dumps({str(k)[:128]: str(v)[:256] for k, v in list(found.items())[:50]}, sort_keys=True)


def normalise(records, names, run: str) -> list[dict]:
    """Rows in the canonical columns, all as text. Rows without a valid date or amount are counted, never guessed."""
    columns = mapping(names)
    rows, skipped = [], 0
    for record in records:
        get = lambda c: record.get(columns[c]) if c in columns else None  # noqa: E731
        day, cost = parse_day(get("day")), exact(get("cost"), 10)
        if day is None or cost is None:
            skipped += 1
            continue
        resource_id = str(get("resource_id") or "")
        row = {c: ("" if get(c) is None else str(get(c)))[:1024] for c in ("subscription_id", "subscription_name", "resource_group",
                                                                           "location", "service", "service_detail", "meter",
                                                                           "charge_type", "publisher_type", "currency", "unit")}
        row.update(day=day, billing_period=day[:7], cost=cost, quantity=exact(get("quantity")) or "", resource_id=resource_id[:1024],
                   resource_name=resource_id.rstrip("/").rsplit("/", 1)[-1][:256] if resource_id else "", tags=tags_json(get("tags")))
        row["resource_group"] = row["resource_group"].lower()  # Azure writes the same group in mixed case
        row["location"] = row["location"].lower().replace(" ", "")
        row["currency"] = row["currency"].upper() or "USD"
        row["pricing_model"] = PRICING.get(re.sub(r"[^a-z]", "", str(get("pricing_model") or "").lower()), "")
        payg = exact(get("payg_cost"), 10)
        if payg is None and get("payg_price") is not None and row["quantity"]:
            price = exact(get("payg_price"))
            payg = None if price is None else exact(Decimal(price) * Decimal(row["quantity"]), 10)
        row["payg_cost"] = payg or ""
        rows.append(row)
    if skipped and not rows:
        raise AzureExportError(f"no row of run {run} had a readable date and amount")
    return rows


def read_file(name: str, body: bytes):
    """(records, column names) of one export file."""
    lower = name.lower()
    if lower.endswith(".parquet"):
        import pyarrow.parquet as pq
        table = pq.read_table(io.BytesIO(body))
        return table.to_pylist(), table.column_names
    text = (gzip.decompress(body) if lower.endswith(".gz") else body).decode("utf-8-sig")
    reader = csv.DictReader(io.StringIO(text))
    return list(reader), reader.fieldnames or []


def to_parquet(rows: list[dict]) -> bytes:
    import pyarrow as pa
    import pyarrow.parquet as pq
    table = pa.table({c: pa.array([r[c] for r in rows], type=pa.string()) for c in COLUMNS})
    out = io.BytesIO()
    pq.write_table(table, out, compression="snappy")
    return out.getvalue()


# ------------------------------------------------------------------ the job
def sync(blobs: AzureBlobs, s3, settings: dict, owner: str) -> dict:
    """Copy every month whose newest run changed since the last copy. Returns what was done, without data."""
    # the copy state sits next to the table's folder, never inside it, or Athena would read it as data
    state_key = settings["key_prefix"].rsplit("/", 1)[0] + "/state.json" if "/" in settings["key_prefix"] else settings["key_prefix"] + "-state.json"
    place = {"Bucket": settings["bucket"], "ExpectedBucketOwner": owner}
    try:
        state = json.loads(s3.get_object(**place, Key=state_key)["Body"].read(1_000_000))
    except Exception as exc:  # noqa: BLE001 - only "not there yet" means a first run
        if getattr(exc, "response", {}).get("Error", {}).get("Code") not in ("NoSuchKey", "404"):
            raise
        state = {}
    by_month = {}  # month -> the newest run of each export folder
    for prefix in settings.get("prefixes") or [settings["prefix"]]:
        for month, run in latest_runs(blobs.list(prefix), prefix).items():
            by_month.setdefault(month, []).append(run)
    if not by_month:
        return {"months": 0, "copied": [], "note": "no export run has written files yet"}
    copied = []
    for month, runs in sorted(by_month.items()):
        marks = [{"run": run["run"], "modified": run["modified"], "files": len(run["files"])} for run in sorted(runs, key=lambda r: r["run"])]
        mark = marks[0] if len(marks) == 1 else {"runs": marks}  # one export keeps the mark it always had, so nothing is copied again
        if state.get(month) == mark:
            continue
        per_run = []
        for run in runs:
            size = sum(b["size"] for b in run["files"])
            if size > MAX_RUN_BYTES:
                raise AzureExportError(f"the {month} export run is {size // 1_048_576} MB, above the {MAX_RUN_BYTES // 1_048_576} MB limit")
            got = []
            for blob in run["files"]:
                records, names = read_file(blob["name"], blobs.read(blob["name"]))
                got += normalise(records, names, run["run"])
            per_run.append((_modified(run["modified"]), run["run"], [r for r in got if r["billing_period"] == month] or got))  # a run covers one month
        # two exports can cover the same subscription (a subscription's own and a billing account's): each subscription's rows come
        # from the newest run that holds it, never from both, so no cost is counted twice
        owner_of = {}
        for modified, name, got in sorted(per_run, key=lambda x: (x[0], x[1])):
            for sub in {r["subscription_id"] for r in got}:
                owner_of[sub] = name
        rows = [r for _, name, got in per_run for r in got if owner_of[r["subscription_id"]] == name]
        s3.put_object(**place, Key=f"{settings['key_prefix']}/{month}.parquet", Body=to_parquet(rows),
                      ContentType="application/vnd.apache.parquet", ServerSideEncryption="AES256")
        state[month] = mark
        copied.append({"month": month, "rows": len(rows), "files": sum(len(run["files"]) for run in runs)})
    if copied:
        s3.put_object(**place, Key=state_key, Body=json.dumps(state, sort_keys=True).encode(), ContentType="application/json",
                      ServerSideEncryption="AES256")
    return {"months": len(by_month), "copied": copied}


def run() -> dict:
    """The scheduled step: read the secret, copy what changed."""
    import boto3
    settings = config()
    secret = json.loads(boto3.client("secretsmanager").get_secret_value(SecretId=os.environ["COSTLENS_AZURE_SECRET"])["SecretString"])
    blobs = AzureBlobs(settings["storage_account"], settings["container"], secret)
    return sync(blobs, boto3.client("s3"), settings, os.environ["COSTLENS_ACCOUNT"])
