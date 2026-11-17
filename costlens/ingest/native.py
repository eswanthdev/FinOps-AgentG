"""Registered, bounded S3 deliveries. Native manifests remain distinct from fixtures."""
import csv
import gzip
import hashlib
import io
import json
import re
from dataclasses import dataclass
from datetime import datetime, timezone
from decimal import Decimal
from urllib.parse import urlparse

from .sources import DeliveryRef, FileAccessDenied
from .aws_cur import normalize_row
from .cur2 import REQUIRED_COLUMNS
from .loader import ingest_delivery, SCHEMA_VERSION
from ..workflow import storage
from ..store import transaction, utc_now


@dataclass(frozen=True)
class SourceRegistration:
    id: str
    kind: str
    bucket: str
    prefix: str
    accounts: tuple[str, ...]
    region: str = "eu-central-1"
    manifest_suffix: str = "Manifest.json"
    max_bytes: int = 134217728
    max_rows: int = 200000
    max_files: int = 100
    freshness_hours: int = 48
    interval_hours: int = 6
    discovery: str = "manifest"

    def __post_init__(self):
        if not re.fullmatch(r"[a-zA-Z0-9_-]{1,64}", self.id) or self.kind not in {"cur", "cost-optimization-hub", "compute-optimizer", "trusted-advisor", "business-metrics"}:
            raise ValueError("Invalid source registration.")
        if not re.fullmatch(r"[a-z0-9][a-z0-9.-]{1,61}[a-z0-9]", self.bucket):
            raise ValueError("Invalid source bucket.")
        if not self.prefix or not self.prefix.endswith("/") or self.prefix.startswith("/") or ".." in self.prefix.split("/"):
            raise ValueError("Register an explicit source prefix ending in /.")
        if not self.accounts or any(not re.fullmatch(r"\d{12}", a) for a in self.accounts):
            raise ValueError("Register explicit AWS account IDs.")
        if not 1 <= self.max_files <= 100 or not 1 <= self.max_rows <= 200000 or not 1 <= self.max_bytes <= 134217728:
            raise ValueError("Source limits exceed the single-host ingestion budget.")
        if type(self.freshness_hours) is not int or not 1 <= self.freshness_hours <= 744 or type(self.interval_hours) is not int or not 1 <= self.interval_hours <= 168:
            raise ValueError("Invalid source freshness or discovery interval.")
        if self.discovery not in ("manifest", "compute-optimizer-jobs") or self.discovery == "compute-optimizer-jobs" and self.kind != "compute-optimizer":
            raise ValueError("Invalid provider discovery mode.")


class RegisteredS3Source:
    name = "registered-native-s3"

    def __init__(self, registration, client):
        self.config = registration
        self.s3 = client

    def key(self, value):
        if not isinstance(value, str):
            raise FileAccessDenied("Invalid source object key.")
        if value.startswith("s3://"):
            uri = urlparse(value)
            if uri.netloc != self.config.bucket:
                raise FileAccessDenied("Manifest references another bucket.")
            value = uri.path.lstrip("/")
        if not value.startswith(self.config.prefix) or any(p in ("..", ".") for p in value.split("/")):
            raise FileAccessDenied("Manifest object is outside the registered prefix.")
        return value

    def list_deliveries(self):
        refs, token = [], None
        for _ in range(100):
            request = dict(Bucket=self.config.bucket, Prefix=self.config.prefix, MaxKeys=1000)
            if token:
                request["ContinuationToken"] = token
            page = self.s3.list_objects_v2(**request)
            refs.extend(DeliveryRef(x["Key"]) for x in page.get("Contents", []) if x["Key"].endswith(self.config.manifest_suffix))
            if not page.get("IsTruncated"):
                return sorted(refs, key=lambda r: r.uri)
            token = page.get("NextContinuationToken")
            if not token:
                break
        raise ValueError("Source discovery exceeded its pagination budget.")

    def read_object(self, key, limit):
        key = self.key(key)
        head = self.s3.head_object(Bucket=self.config.bucket, Key=key)
        if head["ContentLength"] > limit:
            raise ValueError("Source object exceeds the configured byte limit.")
        request = dict(Bucket=self.config.bucket, Key=key, IfMatch=head["ETag"])
        if head.get("VersionId") and head["VersionId"] != "null":
            request["VersionId"] = head["VersionId"]
        response = self.s3.get_object(**request)
        body = response["Body"]
        try:
            data = body.read(limit+1)
        finally:
            body.close()
        if len(data) != head["ContentLength"] or len(data) > limit:
            raise ValueError("Source object is incomplete or exceeds its byte limit.")
        return data, dict(key=key, etag=head["ETag"], version_id=head.get("VersionId"),
                          modified=head["LastModified"].isoformat(), sha256=hashlib.sha256(data).hexdigest(), size=len(data))

    def snapshot(self, ref):
        manifest_bytes, manifest_object = self.read_object(ref.uri, 2_000_000)
        manifest = json.loads(manifest_bytes)
        # Data Exports/CUR manifests with reportKeys, and explicit delivery envelopes
        # with dataFiles. Additional Athena SQL/helper objects are never ingested.
        files = manifest.get("reportKeys", manifest.get("dataFiles"))
        if not isinstance(files, list) or not 1 <= len(files) <= self.config.max_files:
            raise ValueError("Unsupported manifest: a complete reportKeys or dataFiles list is required.")
        keys = [self.key(f if isinstance(f, str) else f["key"]) for f in files]
        if len(keys) != len(set(keys)):
            raise ValueError("Manifest contains duplicate data objects.")
        rows, objects, size, decoded_size = [], [], 0, 0
        for key in keys:
            data, obj = self.read_object(key, self.config.max_bytes-size)
            size += len(data)
            if obj["modified"] > manifest_object["modified"]:
                raise ValueError("Data was overwritten after this manifest; wait for a completed delivery.")
            decoded = decode_rows(key, data, self.config.max_bytes-decoded_size, self.config.max_rows-len(rows))
            decoded_size += len(json.dumps(decoded, default=str).encode())
            if decoded_size > self.config.max_bytes:
                raise ValueError("Decoded delivery exceeds the total byte limit.")
            rows.extend(decoded)
            objects.append(obj)
        current = self.s3.head_object(Bucket=self.config.bucket, Key=self.key(ref.uri))
        if current["ETag"] != manifest_object["etag"]:
            raise ValueError("Manifest changed during ingestion; retry the delivery.")
        for obj in objects:
            current = self.s3.head_object(Bucket=self.config.bucket, Key=obj["key"])
            if current["ETag"] != obj["etag"] or current.get("VersionId") != obj["version_id"]:
                raise ValueError("Data changed during ingestion; retry the delivery.")
        observed = manifest.get("billingPeriod", {})
        period = observed if isinstance(observed, str) else str(observed.get("start", ""))[:7]
        if not re.fullmatch(r"\d{4}-\d{2}", period or ""):
            found = re.search(r"BILLING_PERIOD=(\d{4}-\d{2})", ref.uri)
            period = found[1] if found else ""
        generation = str(manifest.get("executionId") or manifest.get("assemblyId") or storage.digest([manifest_object, objects]))
        # AWS populates bill_invoice_id after finalizing each line item. A closed
        # period with an ID on every delivered row is final, but remains revisable.
        finality = "final" if (self.config.kind == "cur" and rows and period
            and period < datetime.now(timezone.utc).strftime("%Y-%m")
            and all(str(r.get("bill_invoice_id") or "").strip() for r in rows)) else "unknown"
        return dict(id=storage.digest([self.config.id, generation, period])[:32], source_id=self.config.id,
                    generation=generation, period=period, manifest=manifest_object, objects=objects, rows=rows,
                    source_generated_at=manifest.get("exportTimestamp"), collected_at=utc_now(),
                    observed_start=observed.get("start") if isinstance(observed, dict) else None,
                    observed_end=observed.get("end") if isinstance(observed, dict) else None,
                    completeness="complete", finality=finality, adapter_version="native-v1")


def decode_rows(key, data, max_bytes, max_rows):
    if key.endswith(".gz"):
        with gzip.GzipFile(fileobj=io.BytesIO(data)) as stream:
            data = stream.read(max_bytes+1)
        if len(data) > max_bytes:
            raise ValueError("Decoded source exceeds its byte limit.")
    if key.endswith(".parquet"):
        import pyarrow.parquet as pq
        file = pq.ParquetFile(io.BytesIO(data))
        if file.metadata.num_rows > max_rows or sum(file.metadata.row_group(i).total_byte_size for i in range(file.num_row_groups)) > max_bytes:
            raise ValueError("Parquet exceeds the decoded delivery limit.")
        rows = file.read().to_pylist()
    else:
        reader = csv.DictReader(io.StringIO(data.decode("utf-8-sig")), strict=True)
        if not reader.fieldnames or len(reader.fieldnames) != len(set(reader.fieldnames)):
            raise ValueError("CSV columns must be distinct.")
        rows = []
        for row in reader:
            if len(rows) >= max_rows or None in row or any(v is None for v in row.values()):
                raise ValueError("CSV is incomplete or exceeds the row limit.")
            rows.append(row)
    return rows


def scalar(value):
    if value is None:
        return ""
    if isinstance(value, datetime):
        return value.astimezone(timezone.utc).isoformat()
    if isinstance(value, (dict, list)):
        return json.dumps(value, default=str)
    return str(value)


class CurDelivery:
    """Internal verified envelope generated from a native manifest, never vice versa."""
    def __init__(self, registration, snapshot):
        period = snapshot["period"]
        rows = []
        for raw in snapshot["rows"]:
            for column in ("resource_tags", "product"):
                if isinstance(raw.get(column), list):
                    raw[column] = dict(raw[column])
            raw = {k: scalar(v) for k, v in raw.items()}
            if raw.get("line_item_usage_account_id") not in registration.accounts:
                raise FileAccessDenied("CUR account is outside the registered source scope.")
            rows.append(normalize_row(raw, period))
        columns = list(REQUIRED_COLUMNS)
        for row in rows:
            columns.extend(k for k in row if k not in columns)
        buf = io.StringIO(newline="")
        writer = csv.DictWriter(buf, fieldnames=columns)
        writer.writeheader()
        writer.writerows(rows)
        self.data = buf.getvalue().encode()
        self.manifest = dict(schemaVersion=SCHEMA_VERSION, exportName=registration.id,
                             billingPeriod=period, executionId=snapshot["id"],
                             exportTimestamp=snapshot["manifest"]["modified"], periodComplete=snapshot.get("finality") == "final",
                             dataFiles=[dict(key="normalized.csv", sha256=hashlib.sha256(self.data).hexdigest(), rowCount=len(rows))])

    def read_manifest(self, ref):
        return self.manifest

    def read_data_file(self, ref, key):
        if key != "normalized.csv":
            raise FileAccessDenied("Unknown normalized object.")
        return self.data


def ingest_registered(conn, source, ref):
    snapshot = source.snapshot(ref)
    fingerprint = storage.digest([snapshot["manifest"]["sha256"], snapshot["objects"]])
    existing = storage.get(conn, "delivery", snapshot["id"])
    if existing:
        if existing["fingerprint"] != fingerprint:
            raise ValueError("Delivery identity has conflicting contents.")
        return {"status": "duplicate", "delivery_id": snapshot["id"]}
    if source.config.kind == "cur":
        exports = {r[0] for r in conn.execute("SELECT DISTINCT export_name FROM deliveries WHERE status='active'")}
        if exports and exports != {source.config.id}:
            raise ValueError("Register one authoritative CUR export per database; merging overlapping exports is unsafe.")
        result = ingest_delivery(conn, CurDelivery(source.config, snapshot), DeliveryRef(ref.uri)).to_dict()
        if result["status"] not in ("active", "duplicate", "stale"):
            raise ValueError(result["detail"])
    else:
        newest = conn.execute("SELECT payload FROM wf_objects WHERE kind='delivery' AND json_extract(payload,'$.source_id')=? ORDER BY json_extract(payload,'$.manifest.modified') DESC LIMIT 1", (source.config.id,)).fetchone()
        result = {"status": "stale" if newest and json.loads(newest[0])["manifest"]["modified"] > snapshot["manifest"]["modified"] else "active"}
    with transaction(conn):
        metadata = {k: v for k, v in snapshot.items() if k != "rows"}
        metadata.update(fingerprint=fingerprint, row_count=len(snapshot["rows"]), status=result["status"], source_kind=source.config.kind, freshness_hours=source.config.freshness_hours)
        storage.put(conn, "delivery", snapshot["id"], metadata, "ingestion")
        if source.config.kind == "business-metrics" and result["status"] == "active":
            from ..workflow.economics import import_metrics
            from ..workflow.access import AccessContext
            output = io.StringIO()
            writer = csv.DictWriter(output, fieldnames=("metric", "team", "start", "end", "value", "unit"))
            writer.writeheader()
            writer.writerows(snapshot["rows"])
            import_metrics(conn, AccessContext("source-worker", role="administrator", unrestricted=True), output.getvalue())
        elif source.config.kind != "cur" and result["status"] == "active":
            publish_recommendations(conn, source.config, snapshot)
    return {**result, "delivery_id": snapshot["id"]}


def publish_recommendations(conn, registration, snapshot):
    for index, raw in enumerate(snapshot["rows"]):
        account = scalar(raw.get("account_id", raw.get("accountId", "")))
        if account not in registration.accounts:
            raise FileAccessDenied("Recommendation account is outside source scope.")
        provider_id = scalar(raw.get("recommendation_id", raw.get("recommendationId", raw.get("instanceArn", raw.get("resourceArn", "")))))
        if not provider_id:
            raise ValueError("Recommendation lacks a stable provider identity.")
        identity = storage.digest([registration.id, provider_id])[:32]
        old = storage.get(conn, "source_recommendation", identity)
        payload = dict(account_id=account, source_id=registration.id, source_kind=registration.kind,
                       provider_id=provider_id, delivery_id=snapshot["id"],
                       observed_at=snapshot["source_generated_at"] or snapshot["manifest"]["modified"], collected_at=snapshot["collected_at"],
                       freshness_hours=registration.freshness_hours,
                       evidence=json.loads(json.dumps(raw, default=str)), counted=False)
        storage.put(conn, "source_recommendation", identity, payload, "ingestion", old["version"] if old else 0)
