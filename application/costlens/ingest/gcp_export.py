"""Copy the Google Cloud billing export into the CostLens data lake.

Cloud Billing exports usage cost to BigQuery only. This job signs in as the read-only service account `costlens-reader`, finds
the export table in the configured dataset (the detailed "resource" table when it exists, else the standard one), and for each
invoice month that changed since the last copy runs one aggregating query and writes one Parquet file to S3, where the Glue
table `gcp_cost` reads it through Athena like every other source.

Nothing is written to Google Cloud: a query job is the only thing created there, and it only reads. Amounts are summed in
BigQuery as NUMERIC and copied as exact decimal text in the billing currency, with credits kept apart from cost so the
net (cost + credits) and the gross are both known. Configured by COSTLENS_GCP (JSON, no secrets).

Sign-in has no stored key (Workload Identity Federation): Google trusts the jobs function's own AWS role. The function signs an
AWS GetCallerIdentity request with its short-lived AWS credentials, Google's Security Token Service checks it with AWS and gives
a short-lived token, and that token acts as the read-only service account costlens-reader. COSTLENS_GCP names the provider
("audience"). A service account key in Secrets Manager (COSTLENS_GCP_SECRET) is still accepted where an organization allows keys.
"""
from __future__ import annotations

import io
import json
import os
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from decimal import ROUND_HALF_EVEN, Decimal, InvalidOperation

TOKEN_URI = "https://oauth2.googleapis.com/token"
SCOPE = "https://www.googleapis.com/auth/cloud-platform"  # what the account may do is set by its read-only roles, not the scope
HOSTS = ("oauth2.googleapis.com", "sts.googleapis.com", "iamcredentials.googleapis.com", "bigquery.googleapis.com", "cloudasset.googleapis.com", "recommender.googleapis.com",
         "compute.googleapis.com", "monitoring.googleapis.com", "logging.googleapis.com", "cloudresourcemanager.googleapis.com",
         "cloudbilling.googleapis.com")
BQ = "https://bigquery.googleapis.com/bigquery/v2"
COLUMNS = ("day", "billing_period", "billing_account_id", "project_id", "project_name", "location", "service", "sku",
           "resource_id", "resource_name", "cost_type", "cost", "credits", "credit_commitment", "credit_sustained",
           "credit_promotion", "credit_other", "currency", "quantity", "unit", "labels", "list_cost", "pricing_model")
DETAILED, STANDARD = "gcp_billing_export_resource_v1_", "gcp_billing_export_v1_"
MAX_ROWS = 2_000_000  # one month, after grouping; far above a small bill
MAX_PAGES = 400
DAY_ZONE = "America/Los_Angeles"  # Google's billing reports and invoices count days in Pacific time
_PROJECT = re.compile(r"[a-z][a-z0-9-]{4,28}[a-z0-9]")
_DATASET = re.compile(r"[A-Za-z0-9_]{1,300}")
_TABLE = re.compile(r"gcp_billing_export_(?:resource_)?v1_[A-Za-z0-9_]{1,100}")
_EMAIL = re.compile(r"[a-z0-9-]{6,30}@[a-z0-9-]{6,30}\.iam\.gserviceaccount\.com")
_MONTH = re.compile(r"\d{6}")
_AUDIENCE = re.compile(r"//iam\.googleapis\.com/projects/\d{6,20}/locations/global/workloadIdentityPools/[a-z0-9-]{4,32}/providers/[a-z0-9-]{4,32}")
STS = "https://sts.googleapis.com/v1/token"
IAM_CREDENTIALS = "https://iamcredentials.googleapis.com/v1/projects/-/serviceAccounts/{}:generateAccessToken"


class GcpError(RuntimeError):
    """A message safe to log: it never holds a secret or a row of data."""


def config(raw: str | None = None) -> dict:
    """The operator's settings, checked. The project and dataset are never taken from anywhere else."""
    found = json.loads(raw if raw is not None else os.environ.get("COSTLENS_GCP", "") or "{}")
    if not isinstance(found, dict) or set(found) - {"project", "dataset", "bucket", "key_prefix", "audience"}:
        raise GcpError("COSTLENS_GCP has unknown settings")
    project, dataset = found.get("project", ""), found.get("dataset", "")
    bucket, key_prefix = found.get("bucket", ""), found.get("key_prefix", "gcp/cost").strip("/")
    if not _PROJECT.fullmatch(project) or not _DATASET.fullmatch(dataset):
        raise GcpError("COSTLENS_GCP project or dataset is not valid")
    if not re.fullmatch(r"[a-z0-9][a-z0-9.-]{1,61}[a-z0-9]", bucket) or not re.fullmatch(r"[A-Za-z0-9_/-]{1,200}", key_prefix):
        raise GcpError("COSTLENS_GCP bucket or key prefix is not valid")
    audience = found.get("audience", "")
    if audience and not _AUDIENCE.fullmatch(audience):
        raise GcpError("COSTLENS_GCP audience is not a workload identity provider")
    return {"project": project, "dataset": dataset, "bucket": bucket, "key_prefix": key_prefix, "audience": audience}


def enabled() -> bool:
    return bool(os.environ.get("COSTLENS_GCP", "").strip())


def _request(url, data=None, headers=None, timeout=60):
    request = urllib.request.Request(url, data=data, headers=headers or {}, method="POST" if data is not None else "GET")
    with urllib.request.urlopen(request, timeout=timeout) as response:  # noqa: S310 - fixed https Google endpoints only
        return response.read()


def said(exc) -> str:
    """Google's own reason for refusing a call: its status and the start of its message. Never a secret."""
    try:
        error = json.loads(exc.read() or b"{}").get("error") or {}
    except Exception:  # noqa: BLE001 - not every answer is JSON
        return ""
    if not isinstance(error, dict):
        return ""
    reason = next((d.get("reason") for d in error.get("details") or [] if isinstance(d, dict) and d.get("reason")), "")
    text = re.sub(r"[\x00-\x1f\x7f]+", " ", f"{error.get('status') or reason or ''}: {error.get('message') or ''}").strip(" :")
    return text[:300]


class Google:
    """Calls to Google Cloud APIs as the read-only service account. Only https URLs on the listed Google hosts."""

    def __init__(self, key: dict, http=_request, clock=time.time):
        if not isinstance(key, dict) or key.get("type") != "service_account":
            raise GcpError("the GCP secret must be the service account's JSON key (type service_account)")
        email, private = key.get("client_email"), key.get("private_key")
        if not isinstance(email, str) or not _EMAIL.fullmatch(email):
            raise GcpError("the GCP secret's client_email is not a service account address")
        if not isinstance(private, str) or "PRIVATE KEY-----" not in private:
            raise GcpError("the GCP secret has no private key")
        if key.get("token_uri", TOKEN_URI) != TOKEN_URI:
            raise GcpError("the GCP secret's token_uri is not Google's")
        self.email, self._key, self._kid = email, private, str(key.get("private_key_id") or "")
        self.http, self.clock, self._token, self._expires = http, clock, None, 0.0

    def _bearer(self) -> str:
        now = self.clock()
        if self._token is None or now > self._expires - 300:
            import jwt  # PyJWT with cryptography, in the cloud image
            claims = {"iss": self.email, "scope": SCOPE, "aud": TOKEN_URI, "iat": int(now), "exp": int(now) + 3600}
            try:
                assertion = jwt.encode(claims, self._key, algorithm="RS256", headers={"kid": self._kid} if self._kid else None)
            except Exception as exc:  # noqa: BLE001 - the key text must never reach a log
                raise GcpError("the GCP service account key could not sign; store the JSON key file as it was downloaded") from None
            form = urllib.parse.urlencode({"grant_type": "urn:ietf:params:oauth:grant-type:jwt-bearer", "assertion": assertion})
            try:
                answer = json.loads(self.http(TOKEN_URI, form.encode(), {"Content-Type": "application/x-www-form-urlencoded"}))
            except urllib.error.HTTPError as exc:
                raise GcpError(f"Google sign-in failed for {self.email} (HTTP {exc.code}); the key may be deleted or disabled") from None
            except Exception:  # noqa: BLE001
                raise GcpError("Google sign-in could not be reached") from None
            self._token, self._expires = answer.get("access_token"), now + float(answer.get("expires_in") or 3600)
            if not self._token:
                raise GcpError("Google sign-in gave no token")
        return self._token

    def call(self, url: str, body: dict | None = None, timeout: int = 90) -> dict:
        parts = urllib.parse.urlsplit(url)
        if parts.scheme != "https" or parts.hostname not in HOSTS:
            raise GcpError("refused a call outside Google's APIs")
        headers = {"Authorization": "Bearer " + self._bearer(), "Accept": "application/json"}
        data = None
        if body is not None:
            data, headers["Content-Type"] = json.dumps(body).encode(), "application/json"
        try:
            return json.loads(self.http(url, data, headers, timeout) or b"{}")
        except urllib.error.HTTPError as exc:
            raise GcpCallError(exc.code, parts.hostname.split(".")[0], said(exc)) from None
        except GcpError:
            raise
        except Exception as exc:  # noqa: BLE001 - no response body or header is logged
            raise GcpError(f"{parts.hostname.split('.')[0]} could not be reached ({type(exc).__name__})") from None

    def get(self, url: str, **params) -> dict:
        query = urllib.parse.urlencode({k: v for k, v in params.items() if v not in (None, "")})
        return self.call(url + ("?" + query if query else ""))


class Federated(Google):
    """Google as costlens-reader with no stored key: the AWS role's own credentials are exchanged for a short-lived token."""

    def __init__(self, audience: str, reader: str, http=_request, clock=time.time, credentials=None, region: str = "us-east-1"):
        if not _AUDIENCE.fullmatch(audience or ""):
            raise GcpError("the workload identity provider is not valid")
        if not _EMAIL.fullmatch(reader or ""):
            raise GcpError("the reader is not a service account address")
        if not re.fullmatch(r"[a-z]{2}(-[a-z]+)+-\d", region):
            raise GcpError("the AWS Region is not valid")
        self.email, self.audience, self.region, self.credentials = reader, audience, region, credentials
        self.http, self.clock, self._token, self._expires = http, clock, None, 0.0

    def subject_token(self) -> str:
        """A signed AWS GetCallerIdentity request, as Google's Security Token Service expects it. Google sends it to AWS."""
        from botocore.auth import SigV4Auth
        from botocore.awsrequest import AWSRequest
        if self.credentials is None:
            import boto3
            self.credentials = boto3.Session().get_credentials()
        frozen = self.credentials.get_frozen_credentials()
        host = f"sts.{self.region}.amazonaws.com"
        url = f"https://{host}?Action=GetCallerIdentity&Version=2011-06-15"
        request = AWSRequest(method="POST", url=url, headers={"host": host, "x-goog-cloud-target-resource": self.audience})
        SigV4Auth(frozen, "sts", self.region).add_auth(request)
        headers = sorted(({"key": k if k == "Authorization" else k.lower(), "value": v} for k, v in request.headers.items()), key=lambda h: h["key"])
        return urllib.parse.quote(json.dumps({"url": url, "method": "POST", "headers": headers}, separators=(",", ":"), sort_keys=True))

    def _bearer(self) -> str:
        now = self.clock()
        if self._token is not None and now <= self._expires - 300:
            return self._token
        form = urllib.parse.urlencode({"audience": self.audience, "grant_type": "urn:ietf:params:oauth:grant-type:token-exchange",
                                       "requested_token_type": "urn:ietf:params:oauth:token-type:access_token", "scope": SCOPE,
                                       "subject_token_type": "urn:ietf:params:aws:token-type:aws4_request", "subject_token": self.subject_token()})
        try:
            federated = json.loads(self.http(STS, form.encode(), {"Content-Type": "application/x-www-form-urlencoded"}))["access_token"]
        except urllib.error.HTTPError as exc:
            reason = said(exc)
            raise GcpError(f"Google did not accept the CostLens AWS role (HTTP {exc.code}){': ' + reason if reason else ''}") from None
        except Exception:  # noqa: BLE001
            raise GcpError("Google's token service could not be reached") from None
        body = json.dumps({"scope": [SCOPE], "lifetime": "3600s"}).encode()
        try:
            answer = json.loads(self.http(IAM_CREDENTIALS.format(self.email), body,
                                          {"Authorization": "Bearer " + federated, "Content-Type": "application/json"}))
        except urllib.error.HTTPError as exc:
            reason = said(exc)
            raise GcpError(f"the CostLens AWS role may not act as {self.email} (HTTP {exc.code}); give it Workload Identity User on the "
                           f"service account{': ' + reason if reason else ''}") from None
        except Exception:  # noqa: BLE001
            raise GcpError("Google's credentials service could not be reached") from None
        self._token, self._expires = answer.get("accessToken"), now + 3600
        if not self._token:
            raise GcpError("Google gave no token for the reader")
        return self._token


def connect(settings: dict) -> Google:
    """The reader, signed in without a key when a provider is configured, else with the key in Secrets Manager."""
    if settings.get("audience"):
        return Federated(settings["audience"], f"costlens-reader@{settings['project']}.iam.gserviceaccount.com",
                         region=os.environ.get("AWS_REGION", "us-east-1"))
    if not os.environ.get("COSTLENS_GCP_SECRET", "").strip():
        raise GcpError("Google Cloud has no sign-in: set the workload identity provider (GcpAudience) on the stack")
    return Google(secret())


class GcpCallError(GcpError):
    def __init__(self, code: int, api: str, reason: str):
        self.code, self.api, self.reason = code, api, reason
        super().__init__(f"{api} refused the call (HTTP {code}){': ' + reason if reason else ''}")

    @property
    def disabled(self) -> bool:
        return self.code == 403 and ("SERVICE_DISABLED" in self.reason or "has not been used" in self.reason or "is disabled" in self.reason)


# ------------------------------------------------------------------ BigQuery (read only)
def dataset(google: Google, settings: dict) -> dict:
    try:
        found = google.get(f"{BQ}/projects/{settings['project']}/datasets/{settings['dataset']}")
    except GcpCallError as exc:
        if exc.code == 404:
            raise GcpError(f"dataset {settings['dataset']} was not found in project {settings['project']}") from None
        if exc.code == 403:
            raise GcpError(f"the reader may not see dataset {settings['dataset']}; give costlens-reader BigQuery Data Viewer on it ({exc.reason[:160]})") from None
        raise
    return {"location": str(found.get("location") or "US")}


def tables(google: Google, settings: dict) -> list[str]:
    names, token = [], None
    for _ in range(20):
        page = google.get(f"{BQ}/projects/{settings['project']}/datasets/{settings['dataset']}/tables", maxResults=1000, pageToken=token)
        names += [t.get("tableReference", {}).get("tableId", "") for t in page.get("tables") or []]
        token = page.get("nextPageToken")
        if not token:
            break
    return names


def choose(names: list[str]) -> tuple[str, bool]:
    """The detailed export table when there is one (it names each resource), else the standard one."""
    for prefix, detailed in ((DETAILED, True), (STANDARD, False)):
        found = sorted(n for n in names if n.startswith(prefix) and _TABLE.fullmatch(n))
        if found:
            return found[0], detailed
    raise GcpError("the dataset has no gcp_billing_export table yet; Google fills it a few hours after the export is turned on")


def columns(google: Google, settings: dict, table: str) -> set[str]:
    found = google.get(f"{BQ}/projects/{settings['project']}/datasets/{settings['dataset']}/tables/{table}", fields="schema")
    return {f.get("name") for f in (found.get("schema") or {}).get("fields") or []}


def query(google: Google, settings: dict, sql: str, location: str, params: dict | None = None) -> list[dict]:
    """Rows of a standard-SQL query as dicts of text (BigQuery's REST answer gives every value as text or null)."""
    body = {"query": sql, "useLegacySql": False, "location": location, "timeoutMs": 55000, "maxResults": 50000,
            "parameterMode": "NAMED", "queryParameters": [
                {"name": k, "parameterType": {"type": "STRING"}, "parameterValue": {"value": v}} for k, v in (params or {}).items()]}
    base = f"{BQ}/projects/{settings['project']}/queries"
    try:
        page = google.call(base, body, timeout=120)
    except GcpCallError as exc:
        if exc.code == 403:
            raise GcpError(f"BigQuery refused the query; give costlens-reader BigQuery Job User on the project ({exc.reason[:160]})") from None
        raise
    job = (page.get("jobReference") or {}).get("jobId")
    for _ in range(40):
        if page.get("jobComplete"):
            break
        page = google.get(f"{base}/{job}", location=location, timeoutMs=55000, maxResults=50000)
    else:
        raise GcpError("the billing query did not finish in time")
    names = [f["name"] for f in (page.get("schema") or {}).get("fields") or []]
    rows = []
    for _ in range(MAX_PAGES):
        for row in page.get("rows") or []:
            rows.append({n: cell.get("v") for n, cell in zip(names, row.get("f") or [])})
        if len(rows) > MAX_ROWS:
            raise GcpError(f"a month of the billing export has more than {MAX_ROWS} grouped rows")
        token = page.get("pageToken")
        if not token:
            return rows
        page = google.get(f"{base}/{job}", location=location, pageToken=token, maxResults=50000)
    raise GcpError("the billing query had too many pages")


# ------------------------------------------------------------------ rows
def exact(value, places: int | None = 10) -> str | None:
    if value is None or value == "":
        return None
    try:
        number = Decimal(str(value).strip())
    except InvalidOperation:
        return None
    if not number.is_finite():
        return None
    if places is not None:
        number = number.quantize(Decimal(1).scaleb(-places), rounding=ROUND_HALF_EVEN)
    return format(number, "f")


def labels_json(value) -> str:
    """Labels as a JSON object; the export writes them as a list of key/value pairs."""
    try:
        found = json.loads(value) if isinstance(value, str) else value
    except ValueError:
        return "{}"
    pairs = {}
    for item in found or []:
        if isinstance(item, dict) and item.get("key"):
            pairs[str(item["key"])[:128]] = str(item.get("value") or "")[:256]
        if len(pairs) >= 50:
            break
    return json.dumps(pairs, sort_keys=True)


def pricing(sku: str, commitment_credit: str) -> str:
    """How a line was priced: a commitment (its fee, or usage it covered), Spot, or on demand."""
    text = (sku or "").lower()
    if "commitment" in text or (commitment_credit and Decimal(commitment_credit) != 0):
        return "Commitment"
    if "spot" in text or "preemptible" in text:
        return "Spot"
    return "OnDemand"


def month_sql(table_ref: str, detailed: bool, has: set[str]) -> str:
    resource = ("IFNULL(resource.global_name, '') AS resource_id, IFNULL(resource.name, '') AS resource_name" if detailed and "resource" in has
                else "'' AS resource_id, '' AS resource_name")
    list_cost = "CAST(SUM(CAST(IFNULL(cost_at_list, cost) AS NUMERIC)) AS STRING)" if "cost_at_list" in has else "''"

    def credit(where):
        return f"CAST(SUM(IFNULL((SELECT SUM(CAST(c.amount AS NUMERIC)) FROM UNNEST(credits) c {where}), 0)) AS STRING)"
    return f"""SELECT FORMAT_DATE('%Y-%m-%d', DATE(usage_start_time, '{DAY_ZONE}')) AS day,
  IFNULL(billing_account_id, '') AS billing_account_id, IFNULL(project.id, '') AS project_id, IFNULL(project.name, '') AS project_name,
  IFNULL(location.region, IFNULL(location.location, '')) AS location, IFNULL(service.description, '') AS service,
  IFNULL(sku.description, '') AS sku, {resource}, IFNULL(cost_type, '') AS cost_type,
  CAST(SUM(CAST(cost AS NUMERIC)) AS STRING) AS cost,
  {credit('')} AS credits,
  {credit("WHERE c.type LIKE 'COMMITTED_USAGE_DISCOUNT%'")} AS credit_commitment,
  {credit("WHERE c.type = 'SUSTAINED_USAGE_DISCOUNT'")} AS credit_sustained,
  {credit("WHERE c.type IN ('PROMOTION', 'FREE_TIER')")} AS credit_promotion,
  {credit("WHERE IFNULL(c.type, '') NOT IN ('PROMOTION', 'FREE_TIER', 'SUSTAINED_USAGE_DISCOUNT') AND IFNULL(c.type, '') NOT LIKE 'COMMITTED_USAGE_DISCOUNT%'")} AS credit_other,
  IFNULL(currency, '') AS currency, CAST(SUM(CAST(IFNULL(usage.amount_in_pricing_units, 0) AS NUMERIC)) AS STRING) AS quantity,
  IFNULL(usage.pricing_unit, '') AS unit, TO_JSON_STRING(labels) AS labels, {list_cost} AS list_cost
FROM `{table_ref}` WHERE invoice.month = @month
GROUP BY day, billing_account_id, project_id, project_name, location, service, sku, resource_id, resource_name, cost_type, currency, unit, labels"""


def normalise(records: list[dict], month: str) -> list[dict]:
    rows = []
    for record in records:
        cost = exact(record.get("cost"))
        if not record.get("day") or cost is None:
            continue
        row = {c: str(record.get(c) or "")[:1024] for c in ("day", "billing_account_id", "project_id", "project_name", "location",
                                                             "service", "sku", "resource_id", "resource_name", "cost_type", "unit")}
        row.update(billing_period=f"{month[:4]}-{month[4:]}", cost=cost, currency=(record.get("currency") or "USD").upper()[:3],
                   labels=labels_json(record.get("labels")), quantity=exact(record.get("quantity"), None) or "",
                   list_cost=exact(record.get("list_cost")) or "")
        for c in ("credits", "credit_commitment", "credit_sustained", "credit_promotion", "credit_other"):
            row[c] = exact(record.get(c)) or "0.0000000000"
        row["resource_name"] = row["resource_name"] or (row["resource_id"].rstrip("/").rsplit("/", 1)[-1][:256] if row["resource_id"] else "")
        row["pricing_model"] = pricing(row["sku"], row["credit_commitment"])
        rows.append(row)
    return rows


def to_parquet(rows: list[dict]) -> bytes:
    import pyarrow as pa
    import pyarrow.parquet as pq
    table = pa.table({c: pa.array([r[c] for r in rows], type=pa.string()) for c in COLUMNS})
    out = io.BytesIO()
    pq.write_table(table, out, compression="snappy")
    return out.getvalue()


# ------------------------------------------------------------------ the job
def state_key(settings: dict) -> str:
    return settings["key_prefix"].rsplit("/", 1)[0] + "/state.json" if "/" in settings["key_prefix"] else settings["key_prefix"] + "-state.json"


def sync(google: Google, s3, settings: dict, owner: str) -> dict:
    """Copy every invoice month whose rows changed since the last copy. Returns what was done, without data."""
    place = {"Bucket": settings["bucket"], "ExpectedBucketOwner": owner}
    key = state_key(settings)
    try:
        state = json.loads(s3.get_object(**place, Key=key)["Body"].read(1_000_000))
    except Exception as exc:  # noqa: BLE001 - only "not there yet" means a first run
        if getattr(exc, "response", {}).get("Error", {}).get("Code") not in ("NoSuchKey", "404"):
            raise
        state = {}
    location = dataset(google, settings)["location"]
    table, detailed = choose(tables(google, settings))
    has = columns(google, settings, table)
    table_ref = f"{settings['project']}.{settings['dataset']}.{table}"
    months = query(google, settings, f"SELECT invoice.month AS month, CAST(MAX(export_time) AS STRING) AS exported, "
                                     f"CAST(COUNT(*) AS STRING) AS lines FROM `{table_ref}` GROUP BY month", location)
    marks = {m["month"]: {"exported": m["exported"], "lines": m["lines"], "table": table}
             for m in months if isinstance(m.get("month"), str) and _MONTH.fullmatch(m["month"])}
    copied = []
    sql = month_sql(table_ref, detailed, has)
    months_state = state.get("months") or {}
    for month, mark in sorted(marks.items()):
        if months_state.get(month) == mark:
            continue
        rows = normalise(query(google, settings, sql, location, {"month": month}), month)
        s3.put_object(**place, Key=f"{settings['key_prefix']}/{month[:4]}-{month[4:]}.parquet", Body=to_parquet(rows),
                      ContentType="application/vnd.apache.parquet", ServerSideEncryption="AES256")
        months_state[month] = mark
        copied.append({"month": f"{month[:4]}-{month[4:]}", "rows": len(rows)})
    about = {"table": table, "detailed": detailed, "location": location, "dataset": settings["dataset"], "project": settings["project"],
             "reader": google.email, "checked_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())}
    s3.put_object(**place, Key=key, Body=json.dumps({"months": months_state, "about": about}, sort_keys=True).encode(),
                  ContentType="application/json", ServerSideEncryption="AES256")
    return {"months": len(marks), "copied": copied, "table": table, "detailed": detailed}


def secret() -> dict:
    import boto3
    try:
        return json.loads(boto3.client("secretsmanager").get_secret_value(SecretId=os.environ["COSTLENS_GCP_SECRET"])["SecretString"])
    except ValueError:
        raise GcpError("the GCP secret is not JSON; paste the whole key file as plaintext") from None


def run() -> dict:
    """The scheduled step: read the secret, copy what changed."""
    import boto3
    settings = config()
    return sync(connect(settings), boto3.client("s3"), settings, os.environ["COSTLENS_ACCOUNT"])
