"""Register the FinOps data lake sources in Glue and write the CostLens Athena scope.

    python infrastructure/agentcore/finops_lake.py --config var/finops-lake.json plan
    python infrastructure/agentcore/finops_lake.py --config var/finops-lake.json apply        # database + tables (metadata only)
    python infrastructure/agentcore/finops_lake.py --config var/finops-lake.json partitions   # register new daily partitions
    python infrastructure/agentcore/finops_lake.py --config var/finops-lake.json scope        # write the app's Athena scope file

Source data is never copied, moved or modified. Compute Optimizer CSV columns are taken from the latest
export header, so re-run `apply` if the export field selection changes.
"""
from __future__ import annotations

import argparse
import csv
import io
import json
import sys
import time
from pathlib import Path

CO_TYPES = ("ec2", "ebs", "rds", "lambda", "ecs", "idle", "autoscaling", "license")
CSV_SERDE = {"SerializationLibrary": "org.apache.hadoop.hive.serde2.OpenCSVSerde",
             "Parameters": {"separatorChar": ",", "quoteChar": "\"", "escapeChar": "\\"}}
CSV_FORMAT = ("org.apache.hadoop.mapred.TextInputFormat", "org.apache.hadoop.hive.ql.io.HiveIgnoreKeyTextOutputFormat")
PARQUET_SERDE = {"SerializationLibrary": "org.apache.hadoop.hive.ql.io.parquet.serde.ParquetHiveSerDe", "Parameters": {}}
PARQUET_FORMAT = ("org.apache.hadoop.hive.ql.io.parquet.MapredParquetInputFormat",
                  "org.apache.hadoop.hive.ql.io.parquet.MapredParquetOutputFormat")
# Cost Optimization Hub Data Exports schema (Parquet), as delivered by AWS Data Exports.
COH_COLUMNS = [("account_id", "string"), ("account_name", "string"), ("action_type", "string"), ("currency_code", "string"),
               ("current_resource_details", "string"), ("current_resource_summary", "string"), ("current_resource_type", "string"),
               ("estimated_monthly_cost_after_discount", "double"), ("estimated_monthly_cost_before_discount", "double"),
               ("estimated_monthly_savings_after_discount", "double"), ("estimated_monthly_savings_before_discount", "double"),
               ("estimated_savings_percentage_after_discount", "double"), ("estimated_savings_percentage_before_discount", "double"),
               ("implementation_effort", "string"), ("last_refresh_timestamp", "string"), ("recommendation_id", "string"),
               ("recommendation_lookback_period_in_days", "int"), ("recommendation_source", "string"),
               ("recommended_resource_details", "string"), ("recommended_resource_summary", "string"),
               ("recommended_resource_type", "string"), ("region", "string"), ("resource_arn", "string"),
               ("restart_needed", "boolean"), ("rollback_possible", "boolean"), ("tags", "map<string,string>")]
STORAGE_LENS_COLUMNS = ["version_number", "configuration_id", "report_date", "aws_account_number", "aws_region", "storage_class",
                        "record_type", "record_value", "bucket_name", "metric_name", "metric_value"]


def split(uri):
    bucket, _, key = uri[len("s3://"):].partition("/")
    return bucket, key


class Lake:
    def __init__(self, config, session):
        self.c = config
        self.s3, self.glue, self.athena = (session.client(n, region_name=config["region"]) for n in ("s3", "glue", "athena"))
        self.db = config["database"]

    def latest_csv_header(self, prefix_uri):
        bucket, prefix = split(prefix_uri)
        latest = None
        for page in self.s3.get_paginator("list_objects_v2").paginate(Bucket=bucket, Prefix=prefix):
            for item in page.get("Contents", []):
                if item["Key"].endswith(".csv") and (latest is None or item["LastModified"] > latest["LastModified"]):
                    latest = item
        if latest is None:
            return None, None
        body = self.s3.get_object(Bucket=bucket, Key=latest["Key"], Range="bytes=0-131071")["Body"].read()
        header = next(csv.reader(io.StringIO(body.decode("utf-8-sig").splitlines()[0])))
        names = [h.strip().lower() for h in header]
        if len(set(names)) != len(names) or not all(n.replace("_", "").isalnum() for n in names):
            raise ValueError(f"unexpected header in s3://{bucket}/{latest['Key']}")
        return names, latest["Key"]

    def definitions(self):
        tables = {}
        coh = self.c["sources"].get("cost_optimization_hub")
        if coh:
            tables["coh"] = dict(location=coh, columns=COH_COLUMNS, partitions=[("date", "string")], fmt="parquet",
                                 source="cost-optimization-hub", note="Cost Optimization Hub daily Data Exports (Parquet)")
        lens = self.c["sources"].get("storage_lens")
        if lens:
            tables["storage_lens"] = dict(location=lens, columns=[(n, "string") for n in STORAGE_LENS_COLUMNS],
                                          partitions=[("dt", "string")], fmt="csv", source="storage-lens", note="S3 Storage Lens daily CSV export")
        co = self.c["sources"].get("compute_optimizer")
        for kind in self.c.get("compute_optimizer_types", CO_TYPES) if co else ():
            location = f"{co.rstrip('/')}/{kind}/compute-optimizer/"
            header, key = self.latest_csv_header(location)
            if header is None:
                print(f"  skip co_{kind}: no CSV export under {location}")
                continue
            tables["co_" + kind] = dict(location=location, columns=[(n, "string") for n in header], partitions=[], fmt="csv",
                                        source="compute-optimizer-" + kind, note=f"Compute Optimizer {kind} export; header from {key}")
        return tables

    def table_input(self, name, d):
        serde, (inp, out) = (PARQUET_SERDE, PARQUET_FORMAT) if d["fmt"] == "parquet" else (CSV_SERDE, CSV_FORMAT)
        parameters = {"classification": d["fmt"], "costlens.source": d["source"], "comment": d["note"][:250]}
        if d["fmt"] == "csv":
            parameters["skip.header.line.count"] = "1"
        return {"Name": name, "TableType": "EXTERNAL_TABLE", "Parameters": parameters,
                "PartitionKeys": [{"Name": n, "Type": t} for n, t in d["partitions"]],
                "StorageDescriptor": {"Columns": [{"Name": n, "Type": t} for n, t in d["columns"]], "Location": d["location"],
                                      "InputFormat": inp, "OutputFormat": out, "SerdeInfo": serde}}

    def plan(self):
        print(f"Glue database {self.db}: " + ("exists" if self.database_exists() else "will be created"))
        for name, d in self.definitions().items():
            print(f"  table {self.db}.{name}: {len(d['columns'])} columns, partitions={[p[0] for p in d['partitions']]}, {d['location']}")

    def database_exists(self):
        try:
            self.glue.get_database(Name=self.db)
            return True
        except self.glue.exceptions.EntityNotFoundException:
            return False

    def apply(self):
        if not self.database_exists():
            self.glue.create_database(DatabaseInput={"Name": self.db, "Description": "FinOps data lake sources registered for CostLens (metadata only)"})
            print(f"created database {self.db}")
        for name, d in self.definitions().items():
            table = self.table_input(name, d)
            try:
                self.glue.get_table(DatabaseName=self.db, Name=name)
                self.glue.update_table(DatabaseName=self.db, TableInput=table)
                print(f"updated {self.db}.{name}")
            except self.glue.exceptions.EntityNotFoundException:
                self.glue.create_table(DatabaseName=self.db, TableInput=table)
                print(f"created {self.db}.{name}")
        self.partitions()

    def partitions(self):
        for name in ("coh", "storage_lens"):
            try:
                table = self.glue.get_table(DatabaseName=self.db, Name=name)["Table"]
            except self.glue.exceptions.EntityNotFoundException:
                continue
            key = table["PartitionKeys"][0]["Name"]
            location = table["StorageDescriptor"]["Location"]
            bucket, prefix = split(location)
            found = set()
            for page in self.s3.get_paginator("list_objects_v2").paginate(Bucket=bucket, Prefix=prefix, Delimiter="/"):
                for common in page.get("CommonPrefixes", []):
                    part = common["Prefix"][len(prefix):].rstrip("/")
                    if part.startswith(key + "="):
                        found.add(part[len(key) + 1:])
            existing = set()
            for page in self.glue.get_paginator("get_partitions").paginate(DatabaseName=self.db, TableName=name):
                existing.update(p["Values"][0] for p in page["Partitions"])
            missing = sorted(found - existing)
            for start in range(0, len(missing), 100):
                batch = [{"Values": [v], "StorageDescriptor": {**table["StorageDescriptor"], "Location": f"{location}{key}={v}/"}}
                         for v in missing[start:start + 100]]
                errors = self.glue.batch_create_partition(DatabaseName=self.db, TableName=name, PartitionInputList=batch).get("Errors", [])
                if errors:
                    raise RuntimeError(f"partition registration failed for {name}: {errors[0]}")
            print(f"{self.db}.{name}: {len(found)} partitions in S3, {len(missing)} newly registered")

    def query(self, sql, database):
        q = self.athena.start_query_execution(QueryString=sql, WorkGroup=self.c["workgroup"],
                                              QueryExecutionContext={"Database": database})["QueryExecutionId"]
        while True:
            e = self.athena.get_query_execution(QueryExecutionId=q)["QueryExecution"]
            if e["Status"]["State"] in ("SUCCEEDED", "FAILED", "CANCELLED"):
                break
            time.sleep(1)
        if e["Status"]["State"] != "SUCCEEDED":
            raise RuntimeError(e["Status"].get("StateChangeReason", "query failed"))
        rows = []
        for page in self.athena.get_paginator("get_query_results").paginate(QueryExecutionId=q):
            rows += [[c.get("VarCharValue") for c in r["Data"]] for r in page["ResultSet"]["Rows"]]
        return rows[1:], e["Statistics"].get("DataScannedInBytes", 0)

    def scope(self, path):
        cur_db, cur_table = self.c["cur_table"].split(".")
        cur = self.glue.get_table(DatabaseName=cur_db, Name=cur_table)["Table"]
        periods = sorted(v for page in self.glue.get_paginator("get_partitions").paginate(DatabaseName=cur_db, TableName=cur_table)
                         for v in (p["Values"][0] for p in page["Partitions"]))
        recent = periods[-2:]
        rows, scanned = self.query("SELECT line_item_usage_account_id, max(line_item_usage_account_name) FROM data "
                                   f"WHERE billing_period IN ({','.join(repr(p) for p in recent)}) GROUP BY 1 ORDER BY 1"
                                   .replace("FROM data", f'FROM "{cur_db}"."{cur_table}"'), cur_db)
        print(f"accounts discovered from billing periods {recent}: {len(rows)} ({scanned} bytes scanned)")
        tables, locations = {"cur": self.c["cur_table"]}, {"cur": cur["StorageDescriptor"]["Location"]}
        for name, table in ((t["Name"], t) for page in self.glue.get_paginator("get_tables").paginate(DatabaseName=self.db)
                            for t in page["TableList"]):
            source = table.get("Parameters", {}).get("costlens.source")
            if source:
                tables[source], locations[source] = name, table["StorageDescriptor"]["Location"]
        scope = {"region": self.c["region"], "account_id": self.c["account_id"], "workspace_id": self.c["workspace_id"],
                 "database": self.db, "workgroup": self.c["workgroup"], "results_uri": self.c["results_uri"],
                 "accounts": [r[0] for r in rows], "account_names": {r[0]: r[1] for r in rows if r[1]},
                 "tables": tables, "locations": locations, "tag_keys": self.c.get("tag_keys", []),
                 "max_scan_bytes": self.c.get("max_scan_bytes", 5_368_709_120), "timeout_seconds": self.c.get("timeout_seconds", 120),
                 "max_rows": 1000}
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        Path(path).write_text(json.dumps(scope, indent=1))
        print(f"wrote {path}: {len(tables)} sources, {len(scope['accounts'])} accounts")


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--config", required=True)
    parser.add_argument("--profile")
    parser.add_argument("--scope-file", default="var/athena-scope.json")
    parser.add_argument("action", choices=("plan", "apply", "partitions", "scope"))
    args = parser.parse_args()
    import boto3
    config = json.loads(Path(args.config).read_text())
    session = boto3.Session(profile_name=args.profile or config.get("profile"), region_name=config["region"])
    if session.client("sts").get_caller_identity()["Account"] != config["account_id"]:
        sys.exit("AWS credentials do not belong to the configured account")
    lake = Lake(config, session)
    if args.action == "scope":
        lake.scope(args.scope_file)
    else:
        getattr(lake, args.action)()


if __name__ == "__main__":
    main()
