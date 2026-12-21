"""The data scope of the CostLens data lake: the tables, accounts and tags that exist in it right now.

A scheduled job writes it to S3 and every application environment reads it, so a new account or source appears without a release.
Enabled by COSTLENS_LAKE_DATABASE. The same strict AthenaScope checks apply as for a scope file.
"""
from __future__ import annotations

import json
import os
import re
import threading
import time

from . import customer
from .query.athena import AthenaScope
from .query.model import tag_name

SECONDS = 900
# Only ten tag keys are read, so the ones people split cost by come before technical ones.
BUSINESS_TAGS = {"team", "owner", "env", "environment", "app", "application", "project", "product", "department", "business_unit", "cost_center", "costcenter", "component"}
_CACHE = {"until": 0.0, "raw": None}
_LOCK = threading.Lock()


def enabled() -> bool:
    return bool(os.environ.get("COSTLENS_LAKE_DATABASE", "").strip())


def _place():
    bucket, _, key = os.environ["COSTLENS_SCOPE_URI"][len("s3://"):].partition("/")
    return {"Bucket": bucket, "Key": key, "ExpectedBucketOwner": os.environ["COSTLENS_ACCOUNT"]}


def build(glue, athena, sleep=time.sleep) -> dict:
    """Read the scope from Glue and two small Athena queries over the two latest billing months."""
    env = os.environ
    account, lake, database = env["COSTLENS_ACCOUNT"], env["COSTLENS_LAKE"], env["COSTLENS_LAKE_DATABASE"]

    def query(sql):
        run = athena.start_query_execution(QueryString=sql, WorkGroup=lake, QueryExecutionContext={"Database": database})["QueryExecutionId"]
        for _ in range(120):
            status = athena.get_query_execution(QueryExecutionId=run)["QueryExecution"]["Status"]
            if status["State"] in ("SUCCEEDED", "FAILED", "CANCELLED"):
                break
            sleep(0.5)
        if status["State"] != "SUCCEEDED":
            raise RuntimeError("The data scope query did not finish.")
        rows = athena.get_query_results(QueryExecutionId=run, MaxResults=200)["ResultSet"]["Rows"][1:]
        return [[cell.get("VarCharValue") for cell in row["Data"]] for row in rows]

    tables, locations = {}, {}
    for page in glue.get_paginator("get_tables").paginate(DatabaseName=database):
        for table in page["TableList"]:
            source = "cur" if table["Name"] == "cur" else table.get("Parameters", {}).get("costlens.source")
            if source:
                tables[source], locations[source] = table["Name"], table["StorageDescriptor"]["Location"]
    names, tags = {customer.billed(account): None}, []
    pages = glue.get_paginator("get_partitions").paginate(DatabaseName=database, TableName="cur")
    periods = sorted(p["Values"][0] for page in pages for p in page["Partitions"] if re.fullmatch(r"\d{4}-\d{2}", p["Values"][0]))[-2:]
    if periods:
        where = "WHERE billing_period IN (" + ",".join(f"'{p}'" for p in periods) + ")"
        names.update(query(f"SELECT line_item_usage_account_id, max(line_item_usage_account_name) FROM cur {where} AND "
                           "regexp_like(line_item_usage_account_id, '^[0-9]{12}$') GROUP BY 1 ORDER BY 1 LIMIT 100"))
        tags = [row[0] for row in query("SELECT k, count(*) FROM cur CROSS JOIN UNNEST(map_keys(resource_tags)) AS t(k) "
                                        f"{where} GROUP BY 1 ORDER BY 2 DESC, 1 LIMIT 20")]
    scope = {"region": env["AWS_REGION"], "account_id": account, "workspace_id": env["COSTLENS_WORKSPACE_ID"], "database": database,
             "workgroup": lake, "results_uri": f"s3://{lake}-athena-{account}/costlens/", "accounts": sorted(names),
             "account_names": {k: v[:128] for k, v in sorted(names.items()) if v}, "tables": tables, "locations": locations,
             "tag_keys": sorted((k for k in tags if k and re.fullmatch(r"[A-Za-z0-9_:/.-]{1,128}", k)),
                                key=lambda k: (tag_name(k) not in BUSINESS_TAGS, k))[:10],
             "max_scan_bytes": 1_073_741_824, "timeout_seconds": 60, "max_rows": 1000}
    AthenaScope.from_dict(scope)
    return scope


def refresh() -> dict:
    """Build the scope and save it for every environment."""
    import boto3
    scope = build(boto3.client("glue"), boto3.client("athena"))
    boto3.client("s3").put_object(**_place(), Body=json.dumps(scope, sort_keys=True).encode(), ContentType="application/json", ServerSideEncryption="AES256")
    return scope


def raw() -> str:
    """The saved scope as JSON, re-read every 15 minutes. Built on the spot the first time."""
    with _LOCK:
        if _CACHE["raw"] and _CACHE["until"] > time.monotonic():
            return _CACHE["raw"]
        import boto3
        from botocore.exceptions import ClientError
        try:
            text = boto3.client("s3").get_object(**_place())["Body"].read(1_000_000).decode()
        except ClientError as exc:
            if exc.response.get("Error", {}).get("Code") not in ("NoSuchKey", "404"):
                raise
            text = json.dumps(refresh(), sort_keys=True)
        _CACHE.update(raw=text, until=time.monotonic() + SECONDS)
        return text
