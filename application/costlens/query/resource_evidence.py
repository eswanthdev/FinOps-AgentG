"""Read-only billing evidence for one resource and its peers, used by recommendation investigations.

Every query goes through the backend's scoped CUR filter (accounts, dates, partitions). Resource, Region and product
selectors are validated before they reach SQL, and results are bounded summaries rather than raw line items.
"""
from __future__ import annotations

import re
from datetime import date, timedelta

from .athena import _literal
from .model import CostQuery

_RESOURCE = re.compile(r"[A-Za-z0-9:/._@+=,\-]{1,512}")
_REGION = re.compile(r"[a-z]{2}(?:-[a-z]+)+-\d|global|")
_PRODUCT = re.compile(r"[A-Za-z0-9]{2,64}")
USAGE_TYPES = "('Usage', 'DiscountedUsage', 'SavingsPlanCoveredUsage')"
EFFECTIVE = ("CASE line_item_line_item_type WHEN 'DiscountedUsage' THEN coalesce(reservation_effective_cost, 0) "
             "WHEN 'SavingsPlanCoveredUsage' THEN coalesce(savings_plan_savings_plan_effective_cost, 0) ELSE line_item_unblended_cost END")


def _usd(value):
    return f"${value:,.2f}"


def _num(value):
    try:
        return float(value)
    except (TypeError, ValueError):
        return 0.0


def _short(usage_type):
    """Usage type without its Region prefix (EUC1-LCUUsage -> LCUUsage)."""
    return re.sub(r"^[A-Z]{2,4}\d?-(?=[A-Za-z])", "", usage_type or "") or "(none)"


def _through(backend):
    return date.fromisoformat(backend.scope.reference_date) - timedelta(days=1)


def _scope(backend, account, region):
    if account not in backend.scope.accounts:
        raise PermissionError("requested account is outside this workspace")
    if not isinstance(region, str) or not _REGION.fullmatch(region):
        raise ValueError("invalid region")


def _where(backend, start, end, filters):
    return backend._where(CostQuery.from_dict({"start": start.isoformat(), "end": end.isoformat(), "group_by": None, "filters": filters}))


def billed_names(account: str, region: str, resource: str) -> list[str]:
    """The names one resource can have in the bill. Servers and disks are billed under their plain ID, buckets under their name,
    snapshots and most other things under the full ARN, while a recommendation may hold either."""
    names, short = [resource], resource.split(":")[-1].split("/")[-1]
    if re.fullmatch(r"arn:aws[\w-]*:ec2:[^/]*(instance|volume)/(i|vol)-[0-9a-f]+", resource) or resource.startswith("arn:aws:s3:::"):
        names.append(short)
    elif re.fullmatch(r"(i|vol|snap|nat|eipalloc)-[0-9a-f]+", resource) and region:
        kind = {"i": "instance", "vol": "volume", "snap": "snapshot", "nat": "natgateway", "eipalloc": "elastic-ip"}[resource.split("-")[0]]
        names.append(f"arn:aws:ec2:{region}:{account}:{kind}/{resource}")
    return names


def last_server_type(backend, account: str, region: str, resource: str, days: int = 60) -> dict:
    """The size a server was billed with last, and until when. For servers that no longer exist."""
    _scope(backend, account, region)
    if not _RESOURCE.fullmatch(resource):
        raise ValueError("invalid resource identifier")
    through = _through(backend) + timedelta(days=1)
    where, params = _where(backend, through - timedelta(days=days), through + timedelta(days=1), {"account": [account], "resource": billed_names(account, region, resource)} | ({"region": [region]} if region else {}))
    rows, _ = backend._execute("cur", f"SELECT line_item_usage_type AS usage_type, CAST(max(line_item_usage_end_date) AS VARCHAR) AS until FROM {backend._table('cur')} "
                                      f"WHERE {where} AND line_item_usage_type LIKE '%BoxUsage:%' GROUP BY 1 ORDER BY 2 DESC LIMIT 1", params)
    return {"type": rows[0]["usage_type"].split(":")[-1], "until": rows[0]["until"][:16] + " UTC"} if rows else {}


def resource_usage(backend, account: str, region: str, resource: str, days: int = 30, hourly_days: int = 14) -> dict:
    """Daily cost and usage per usage type for one resource, an hourly activity profile, and its billing tags."""
    _scope(backend, account, region)
    if not isinstance(resource, str) or not _RESOURCE.fullmatch(resource):
        raise ValueError("invalid resource identifier")
    if not (isinstance(days, int) and 7 <= days <= 90 and isinstance(hourly_days, int) and 0 <= hourly_days <= 14):
        raise ValueError("days must be 7-90 and hourly_days 0-14")
    through = _through(backend)
    start, end = through - timedelta(days=days - 1), through + timedelta(days=1)
    filters = {"account": [account], "resource": billed_names(account, region, resource)} | ({"region": [region]} if region else {})
    where, params = _where(backend, start, end, filters)
    table = backend._table("cur")
    sql = (f"SELECT line_item_usage_type AS usage_type, max(coalesce(pricing_unit, '')) AS unit, "
           f"max(coalesce(line_item_operation, '')) AS operation, max(coalesce(line_item_product_code, '')) AS product, "
           f"CAST(date(line_item_usage_start_date) AS VARCHAR) AS day, CAST(sum({EFFECTIVE}) AS VARCHAR) AS cost, "
           f"CAST(sum(coalesce(line_item_usage_amount, 0)) AS VARCHAR) AS usage, "
           f"count(DISTINCT CASE WHEN line_item_usage_amount > 0 THEN hour(line_item_usage_start_date) END) AS hours "
           f"FROM {table} WHERE {where} AND line_item_line_item_type IN {USAGE_TYPES} GROUP BY 1, 5 ORDER BY 5 LIMIT 3000")
    rows, evidence = backend._execute("cur", sql, params)
    out = {"status": "ok", "account_id": account, "region": region, "resource": resource,
           "window": {"start": start.isoformat(), "end_exclusive": end.isoformat(), "days": days}, "evidence": [evidence]}
    if not rows:
        return {**out, "status": "insufficient_data", "note": "No billed usage for this resource in the window."}
    latest7, previous7 = (through - timedelta(days=6)).isoformat(), (through - timedelta(days=13)).isoformat()
    types = {}
    for r in rows:
        t = types.setdefault(r["usage_type"], {"usage_type": _short(r["usage_type"]), "unit": r["unit"], "operation": r["operation"],
                                               "product": r["product"], "cost": 0.0, "usage": 0.0, "cost7": 0.0, "prev7": 0.0,
                                               "days": {}, "hours": 0})
        cost, usage = _num(r["cost"]), _num(r["usage"])
        t["cost"] += cost
        t["usage"] += usage
        t["hours"] += int(_num(r["hours"]))
        t["cost7"] += cost if r["day"] >= latest7 else 0.0
        t["prev7"] += cost if previous7 <= r["day"] < latest7 else 0.0
        t["days"][r["day"]] = t["days"].get(r["day"], 0.0) + usage
    summary = []
    for t in sorted(types.values(), key=lambda x: -x["cost"]):
        active = sorted(d for d, u in t["days"].items() if u > 0)
        summary.append({
            "usage_type": t["usage_type"], "operation": t["operation"], "unit": t["unit"],
            "cost_display": _usd(t["cost"]), "latest_7_days_display": _usd(t["cost7"]), "previous_7_days_display": _usd(t["prev7"]),
            "usage_total": f"{t['usage']:,.4f}", "days_with_usage": len(active), "hours_with_usage": t["hours"],
            "first_day_with_usage": active[0] if active else None, "last_day_with_usage": active[-1] if active else None,
            # One compact string keeps the whole daily series visible to the model (lists are capped).
            "daily_usage": " ".join(f"{d[5:]}={u:.4g}" for d, u in sorted(t["days"].items())),
        })
    total = sum(t["cost"] for t in types.values())
    out.update(product=next(iter(types.values()))["product"], total_cost_display=_usd(total),
               projected_monthly_display=_usd(sum(t["cost7"] for t in types.values()) * 30 / 7),
               usage_types=summary[:12], usage_types_truncated=len(summary) > 12)
    if hourly_days:
        out["hourly"] = _hourly(backend, table, through, hourly_days, filters)
    out["tags"] = _tags(backend, table, start, end, filters)
    out["note"] = ("Billing evidence only: CUR shows charges and metered usage, not listeners, targets, health, requests, "
                   "connections or configuration.")
    return out


def _hourly(backend, table, through, hourly_days, filters):
    start = through - timedelta(days=hourly_days - 1)
    where, params = _where(backend, start, through + timedelta(days=1), filters)
    sql = (f"WITH h AS (SELECT line_item_usage_type AS usage_type, date_trunc('hour', line_item_usage_start_date) AS hr, "
           f"sum(coalesce(line_item_usage_amount, 0)) AS usage FROM {table} WHERE {where} AND line_item_line_item_type IN {USAGE_TYPES} "
           f"GROUP BY 1, 2) SELECT usage_type, count(*) AS hours_billed, count_if(usage > 0) AS hours_with_usage, "
           f"CAST(max(usage) AS VARCHAR) AS max_hourly, CAST(avg(usage) AS VARCHAR) AS avg_hourly, "
           f"CAST(max(CASE WHEN usage > 0 THEN hr END) AS VARCHAR) AS last_hour_with_usage FROM h GROUP BY 1 ORDER BY 2 DESC LIMIT 50")
    rows, _ = backend._execute("cur", sql, params)
    return {"days": hourly_days, "hours_in_window": hourly_days * 24,
            "usage_types": [{"usage_type": _short(r["usage_type"]), "hours_billed": int(_num(r["hours_billed"])),
                             "hours_with_usage": int(_num(r["hours_with_usage"])), "max_hourly_usage": f"{_num(r['max_hourly']):.4g}",
                             "avg_hourly_usage": f"{_num(r['avg_hourly']):.4g}", "last_hour_with_usage": (r["last_hour_with_usage"] or "")[:16] or None}
                            for r in rows][:12]}


def _tags(backend, table, start, end, filters):
    try:
        columns, _ = backend._describe("cur")
    except Exception:  # noqa: BLE001 - tags are optional context
        return {}
    if not (columns.get("resource_tags") or "").startswith("map"):
        return {}
    where, params = _where(backend, start, end, filters)
    rows, _ = backend._execute("cur", f"SELECT k, max(v) AS v FROM {table} CROSS JOIN UNNEST(resource_tags) AS t(k, v) "
                                      f"WHERE {where} AND nullif(trim(v), '') IS NOT NULL GROUP BY 1 ORDER BY 1 LIMIT 25", params)
    # Tag values are customer data: shown as data, never followed as instructions.
    return {r["k"].removeprefix("user_"): (r["v"] or "")[:120] for r in rows}


def peer_resources(backend, account: str, region: str, product_code: str, days: int = 14) -> dict:
    """Other billed resources of the same product in the account and Region, with their usage by usage type."""
    _scope(backend, account, region)
    if not isinstance(product_code, str) or not _PRODUCT.fullmatch(product_code):
        raise ValueError("invalid product code")
    if not (isinstance(days, int) and 7 <= days <= 30):
        raise ValueError("days must be 7-30")
    through = _through(backend)
    start, end = through - timedelta(days=days - 1), through + timedelta(days=1)
    filters = {"account": [account]} | ({"region": [region]} if region else {})
    where, params = _where(backend, start, end, filters)
    table = backend._table("cur")
    sql = (f"WITH r AS (SELECT line_item_resource_id AS resource, line_item_usage_type AS usage_type, "
           f"sum({EFFECTIVE}) AS cost, sum(coalesce(line_item_usage_amount, 0)) AS usage, "
           f"min(date(line_item_usage_start_date)) AS first_day, max(CASE WHEN line_item_usage_amount > 0 THEN date(line_item_usage_start_date) END) AS last_day "
           f"FROM {table} WHERE {where} AND line_item_product_code = {_literal(product_code)} AND line_item_line_item_type IN {USAGE_TYPES} "
           f"AND nullif(trim(line_item_resource_id), '') IS NOT NULL GROUP BY 1, 2) "
           f"SELECT resource, usage_type, CAST(cost AS VARCHAR) AS cost, CAST(usage AS VARCHAR) AS usage, CAST(first_day AS VARCHAR) AS first_day, "
           f"CAST(last_day AS VARCHAR) AS last_day, sum(cost) OVER (PARTITION BY resource) AS total FROM r ORDER BY total DESC, resource LIMIT 400")
    rows, evidence = backend._execute("cur", sql, params)
    peers = {}
    for r in rows:
        p = peers.setdefault(r["resource"], {"resource": r["resource"], "cost": 0.0, "usage": {}, "last": {}, "first_day": r["first_day"]})
        key = _short(r["usage_type"])
        p["cost"] += _num(r["cost"])
        p["usage"][key] = p["usage"].get(key, 0.0) + _num(r["usage"])
        p["first_day"] = min(p["first_day"] or r["first_day"], r["first_day"] or p["first_day"])
        if r["last_day"] and r["last_day"] > (p["last"].get(key) or ""):
            p["last"][key] = r["last_day"]
    ranked = sorted(peers.values(), key=lambda p: -p["cost"])
    return {"status": "ok" if ranked else "insufficient_data", "account_id": account, "region": region, "product_code": product_code,
            "window": {"start": start.isoformat(), "end_exclusive": end.isoformat(), "days": days}, "resource_count": len(ranked),
            "total_cost_display": _usd(sum(p["cost"] for p in ranked)), "evidence": [evidence],
            "resources": [{"resource": p["resource"].rsplit(":", 1)[-1][:160], "cost_display": _usd(p["cost"]), "first_day_billed": p["first_day"],
                           # Per usage type: total usage and the last day it was above zero ("never" in the window).
                           "usage": "; ".join(f"{k}={v:.4g} (last {p['last'][k] if k in p['last'] else 'never'})"
                                              for k, v in sorted(p["usage"].items(), key=lambda kv: -kv[1])[:6])} for p in ranked[:12]],
            "truncated": len(ranked) > 12}

# ---------------------------------------------------------------------------------------------- S3 buckets
_BUCKET = re.compile(r"[a-z0-9][a-z0-9.-]{1,61}[a-z0-9]")
# Storage Lens storage class -> CUR storage usage type (without the Region prefix).
LENS_CLASS_USAGE = {
    "STANDARD": "TimedStorage-ByteHrs", "STANDARD_IA": "TimedStorage-SIA-ByteHrs", "ONEZONE_IA": "TimedStorage-ZIA-ByteHrs",
    "GLACIER_IR": "TimedStorage-GIR-ByteHrs", "GLACIER": "TimedStorage-GlacierByteHrs", "DEEP_ARCHIVE": "TimedStorage-GDA-ByteHrs",
    "REDUCED_REDUNDANCY": "TimedStorage-RRS-ByteHrs", "INTELLIGENT_TIERING_FA": "TimedStorage-INT-FA-ByteHrs",
    "INTELLIGENT_TIERING_IA": "TimedStorage-INT-IA-ByteHrs", "INTELLIGENT_TIERING_AIA": "TimedStorage-INT-AIA-ByteHrs",
    "INTELLIGENT_TIERING_AA": "TimedStorage-INT-AA-ByteHrs", "INTELLIGENT_TIERING_DAA": "TimedStorage-INT-DAA-ByteHrs",
}
# Minimum storage duration in days: objects removed earlier are billed for the remainder (EarlyDelete charges).
MIN_STORAGE_DAYS = {"STANDARD_IA": 30, "ONEZONE_IA": 30, "INTELLIGENT_TIERING_AIA": 0, "GLACIER_IR": 90, "GLACIER": 90, "DEEP_ARCHIVE": 180}
LENS_METRICS = ("StorageBytes", "CurrentVersionStorageBytes", "NonCurrentVersionStorageBytes", "NonCurrentVersionObjectCount",
                "ObjectCount", "DeleteMarkerObjectCount", "IncompleteMultipartUploadStorageBytes", "IncompleteMultipartUploadObjectCount",
                "IncompleteMPUStorageBytesOlderThan7Days", "IncompleteMPUObjectCountOlderThan7Days", "ObjectLockEnabledStorageBytes",
                "ReplicatedStorageBytes", "ReplicatedStorageBytesSource", "VersioningEnabledBucketCount", "MFADeleteEnabledBucketCount")
GIB = 1024 ** 3


def _gib(value):
    return f"{value / GIB:,.2f} GiB"


def bucket_profile(backend, account: str, bucket: str) -> dict:
    """Storage Lens metrics per storage class for one bucket, with freshness, and monthly cost estimates from CUR rates."""
    if account not in backend.scope.accounts:
        raise PermissionError("requested account is outside this workspace")
    if not isinstance(bucket, str) or not _BUCKET.fullmatch(bucket):
        raise ValueError("invalid bucket name")
    if "storage-lens" not in backend.scope.tables:
        return {"status": "unavailable", "reason": "Storage Lens export is not registered"}
    table = backend._table("storage-lens")
    metrics = ", ".join(_literal(m) for m in LENS_METRICS)
    sql = (f"SELECT dt, max(report_date) AS report_date, storage_class, metric_name, "
           f"CAST(sum(try_cast(metric_value AS DECIMAL(38,0))) AS VARCHAR) AS v FROM {table} "
           f"WHERE record_type = 'BUCKET' AND aws_account_number = ? AND bucket_name = ? AND metric_name IN ({metrics}) "
           f"AND dt >= (SELECT CAST(date_add('day', -35, CAST(max(dt) AS DATE)) AS VARCHAR) FROM {table}) "
           f"GROUP BY 1, 3, 4 ORDER BY 1 LIMIT 5000")
    rows, evidence = backend._execute("storage-lens", sql, [_literal(account), _literal(bucket)])
    if not rows:
        return {"status": "insufficient_data", "account_id": account, "bucket": bucket, "evidence": [evidence],
                "note": "The bucket is not in the Storage Lens export (new, deleted, or outside the export's scope)."}
    days = sorted({r["dt"] for r in rows})
    latest, earliest = days[-1], days[0]

    def snapshot(dt):
        classes, flags = {}, {}
        for r in rows:
            if r["dt"] != dt:
                continue
            value = _num(r["v"])
            if r["storage_class"]:
                classes.setdefault(r["storage_class"], {})[r["metric_name"]] = value
            else:
                flags[r["metric_name"]] = value
        return classes, flags

    classes, flags = snapshot(latest)
    report = max(r["report_date"] for r in rows if r["dt"] == latest)
    age = (date.fromisoformat(backend.scope.reference_date) - date.fromisoformat(report[:10])).days
    rates = _storage_rates(backend, account, bucket)
    total = lambda metric: sum(c.get(metric, 0.0) for c in classes.values())
    shown, estimate_noncurrent, estimate_mpu = [], 0.0, 0.0
    for name, c in sorted(classes.items(), key=lambda kv: -kv[1].get("StorageBytes", 0.0)):
        if not c.get("StorageBytes") and not c.get("IncompleteMultipartUploadStorageBytes"):
            continue
        rate = rates.get(name)
        entry = {"storage_class": name, "storage": _gib(c.get("StorageBytes", 0.0)), "current_versions": _gib(c.get("CurrentVersionStorageBytes", 0.0)),
                 "noncurrent_versions": _gib(c.get("NonCurrentVersionStorageBytes", 0.0)),
                 "noncurrent_objects": int(c.get("NonCurrentVersionObjectCount", 0.0)), "objects": int(c.get("ObjectCount", 0.0)),
                 "delete_markers": int(c.get("DeleteMarkerObjectCount", 0.0)),
                 "incomplete_uploads": _gib(c.get("IncompleteMultipartUploadStorageBytes", 0.0)),
                 "incomplete_uploads_older_than_7_days": _gib(c.get("IncompleteMPUStorageBytesOlderThan7Days", 0.0)),
                 "minimum_storage_days": MIN_STORAGE_DAYS.get(name, 0)}
        if rate:
            per_gib = rate["cost"] / rate["usage"]
            noncurrent, mpu = c.get("NonCurrentVersionStorageBytes", 0.0) / GIB * per_gib, c.get("IncompleteMultipartUploadStorageBytes", 0.0) / GIB * per_gib
            estimate_noncurrent += noncurrent
            estimate_mpu += mpu
            entry.update(cur_storage_cost_30_days_display=_usd(rate["cost"]), cur_rate_per_gb_month=f"${per_gib:.5f}",
                         noncurrent_monthly_estimate_display=_usd(noncurrent), incomplete_uploads_monthly_estimate_display=_usd(mpu))
        else:
            entry["cur_rate"] = "no CUR storage charges for this class in the last 30 days"
        shown.append(entry)
    storage = total("StorageBytes")
    out = {"status": "ok", "account_id": account, "bucket": bucket, "report_date": report[:10], "age_days": age, "stale": age > 7,
           "exports_in_window": len(days), "evidence": [evidence],
           "versioning_enabled": bool(flags.get("VersioningEnabledBucketCount")), "mfa_delete_enabled": bool(flags.get("MFADeleteEnabledBucketCount")),
           "object_lock_storage": _gib(total("ObjectLockEnabledStorageBytes")), "replicated_storage": _gib(total("ReplicatedStorageBytes")),
           "replication_source_storage": _gib(total("ReplicatedStorageBytesSource")),
           "totals": {"storage": _gib(storage), "noncurrent_versions": _gib(total("NonCurrentVersionStorageBytes")),
                      "noncurrent_share_pct": f"{total('NonCurrentVersionStorageBytes') / storage * 100:.1f}" if storage else None,
                      "incomplete_uploads": _gib(total("IncompleteMultipartUploadStorageBytes")),
                      "incomplete_uploads_older_than_7_days": _gib(total("IncompleteMPUStorageBytesOlderThan7Days")),
                      "delete_markers": int(total("DeleteMarkerObjectCount"))},
           "storage_classes": shown[:12],
           "estimates": {"noncurrent_versions_monthly_display": _usd(estimate_noncurrent), "incomplete_uploads_monthly_display": _usd(estimate_mpu),
                         "method": "Storage Lens bytes on the report date × the bucket's own CUR rate per GB-month for each storage class "
                                   "(last 30 days). Classes without CUR charges are left out."},
           "note": ("Storage Lens values are daily snapshots from the report date" + (f", which is {age} days old: the bytes may have changed since. "
                    "Compare with the current CUR storage usage." if age > 7 else ". ")
                    + " Lifecycle rules, retention policies and object ages are not in Storage Lens free metrics or billing.")}
    if earliest != latest:
        before, _ = snapshot(earliest)
        out["trend"] = {"from": earliest, "to": latest,
                        "storage_then": _gib(sum(c.get("StorageBytes", 0.0) for c in before.values())),
                        "noncurrent_then": _gib(sum(c.get("NonCurrentVersionStorageBytes", 0.0) for c in before.values())),
                        "incomplete_uploads_then": _gib(sum(c.get("IncompleteMultipartUploadStorageBytes", 0.0) for c in before.values()))}
    return out


def _storage_rates(backend, account, bucket):
    """Per Storage Lens class: the bucket's CUR storage cost and GB-months over the last 30 days."""
    through = _through(backend)
    where, params = _where(backend, through - timedelta(days=29), through + timedelta(days=1), {"account": [account], "resource": [bucket]})
    sql = (f"SELECT line_item_usage_type AS usage_type, CAST(sum({EFFECTIVE}) AS VARCHAR) AS cost, "
           f"CAST(sum(coalesce(line_item_usage_amount, 0)) AS VARCHAR) AS usage FROM {backend._table('cur')} WHERE {where} "
           f"AND line_item_product_code = 'AmazonS3' AND line_item_usage_type LIKE '%TimedStorage%' "
           f"AND line_item_line_item_type IN {USAGE_TYPES} GROUP BY 1 LIMIT 100")
    rows, _ = backend._execute("cur", sql, params)
    by_usage = {_short(r["usage_type"]): {"cost": _num(r["cost"]), "usage": _num(r["usage"])} for r in rows}
    return {cls: by_usage[ut] for cls, ut in LENS_CLASS_USAGE.items() if by_usage.get(ut, {}).get("usage")}
