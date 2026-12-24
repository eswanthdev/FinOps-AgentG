"""Scoped SELECT-only Athena tools. Configuration is supplied by the operator.

No model-supplied SQL, catalog, table, bucket, workgroup or role is accepted.
The existing SQLite engine remains the local dashboard backend.
"""
from __future__ import annotations

import re
import time
import uuid
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal

from ..money import nanos_to_cents_str, pct_change
from .model import GEO, NO_CALLER, NO_MODEL, NOT_INSTANCE, CostQuery, QueryError

_IDENTIFIER = re.compile(r"^[a-z][a-z0-9_]{0,127}$")
_DIMENSIONS = {"service": "line_item_product_code", "account": "line_item_usage_account_id",
               "region": "product_region_code", "usage_type": "line_item_usage_type",
               "line_item_type": "line_item_line_item_type", "resource": "line_item_resource_id", "operation": "line_item_operation",
               "model": (f"CASE WHEN regexp_like(line_item_resource_id, '^arn:aws[a-z-]*:bedrock:.*(inference-profile|model)/') "
                         f"THEN regexp_replace(regexp_extract(line_item_resource_id, '[^/]+$'), '^({'|'.join(GEO)})\\.', '') ELSE '{NO_MODEL}' END"),
               "instance_type": ("CASE WHEN regexp_like(line_item_usage_type, '(Usage|UsageIOOptimized|ESInstance|Node):[a-z0-9-]+\\.') "
                                 f"THEN split_part(line_item_usage_type, ':', 2) ELSE '{NOT_INSTANCE}' END")}
CO_TYPES = ("ec2", "ebs", "rds", "lambda", "ecs", "idle", "autoscaling", "license")
# Normalized view of each native Compute Optimizer CSV export (Glue lowercases column names):
# resource ARN, finding, current, recommended, monthly savings value, currency, refresh timestamp.
_AFTER = ("recommendationoptions_1_estimatedmonthlysavingsafterdiscounts_value",
          "recommendationoptions_1_estimatedmonthlysavingsafterdiscounts_currency")
CO_COLUMNS = {
    "ec2": ("instancearn", "finding", "currentinstancetype", "recommendationoptions_1_instancetype", *_AFTER, "lastrefreshtimestamp_utc"),
    "ebs": ("volumearn", "finding",
            "concat(currentconfiguration_volumetype, ' ', currentconfiguration_volumesize, ' GiB')",
            "concat(recommendationoptions_1_configuration_volumetype, ' ', recommendationoptions_1_configuration_volumesize, ' GiB')",
            *_AFTER, "lastrefreshtimestamp_utc"),
    "rds": ("resourcearn", "instancefinding", "currentdbinstanceclass", "instancerecommendationoptions_1_dbinstanceclass",
            "instancerecommendationoptions_1_estimatedmonthlysavingsvalueafterdiscounts",
            "instancerecommendationoptions_1_estimatedmonthlysavingscurrencyafterdiscounts", "lastrefreshtimestamp"),
    "lambda": ("functionarn", "finding", "concat(currentconfiguration_memorysize, ' MB')",
               "concat(recommendationoptions_1_configuration_memorysize, ' MB')", *_AFTER, "lastrefreshtimestamp_utc"),
    "ecs": ("servicearn", "finding",
            "concat('cpu ', currentserviceconfiguration_cpu, ', memory ', currentserviceconfiguration_memory)",
            "concat('cpu ', recommendationoptions_1_cpu, ', memory ', recommendationoptions_1_memory)", *_AFTER, "lastrefreshtimestamp_utc"),
    "idle": ("resourcearn", "finding", "resourcetype", "'Stop or delete the idle resource'",
             "estimatedmonthlysavingsvalueafterdiscounts", "estimatedmonthlysavingscurrencyafterdiscounts", "lastrefreshtimestamp_utc"),
    "autoscaling": ("autoscalinggrouparn", "finding", "currentconfiguration_instancetype",
                    "recommendationoptions_1_configuration_instancetype", *_AFTER, "lastrefreshtimestamp_utc"),
    "license": ("resourcearn", "finding",
                "concat(currentlicenseconfiguration_licenseedition, ' / ', currentlicenseconfiguration_licensemodel)",
                "concat(recommendationoptions_1_licenseedition, ' / ', recommendationoptions_1_licensemodel)",
                "recommendationoptions_1_estimatedmonthlysavingsvalue", "recommendationoptions_1_estimatedmonthlysavingscurrency",
                "lastrefreshtimestamp_utc"),
}
OPTIONAL_SOURCES = {"azure", "gcp", "cost-optimization-hub", "trusted-advisor", "savings-plans", "storage-lens", "opportunities",
                    *("compute-optimizer-" + kind for kind in CO_TYPES)}
SOURCES = {"cur"} | OPTIONAL_SOURCES
STORAGE_METRICS = ("StorageBytes", "ObjectCount", "IncompleteMultipartUploadStorageBytes", "NonCurrentVersionStorageBytes")


def _literal(value: str) -> str:
    # Athena ExecutionParameters are SQL expressions, not raw strings.
    return "'" + value.replace("'", "''") + "'"


def display(nanos: int) -> str:
    from ..clouds import CURRENCY
    if CURRENCY.get() != "USD":  # an Azure request: the bill's own currency (see server: clouds.bill per request)
        from .azure_costs import money
        return money(nanos, CURRENCY.get())
    amount = nanos_to_cents_str(abs(nanos))
    whole, fraction = amount.split(".")
    return f"{'-' if nanos < 0 and amount != '0.00' else ''}${int(whole):,}.{fraction}"


@dataclass(frozen=True)
class AthenaScope:
    region: str
    account_id: str
    workspace_id: str
    database: str
    workgroup: str
    results_uri: str
    accounts: tuple[str, ...]
    tables: dict[str, str]
    locations: dict[str, str]
    tag_keys: tuple[str, ...] = ("user:team", "user:env", "user:app")
    max_scan_bytes: int = 10_000_000
    timeout_seconds: int = 45
    max_rows: int = 500
    catalog: str = "AwsDataCatalog"
    reference_date: str = field(default_factory=lambda: date.today().isoformat())
    account_names: dict = field(default_factory=dict)

    @classmethod
    def from_dict(cls, raw: dict):
        if set(raw) - set(cls.__dataclass_fields__):
            raise ValueError("unknown Athena scope setting")
        scope = cls(**{**raw, "accounts": tuple(raw["accounts"]),
                       "tag_keys": tuple(raw.get("tag_keys", ("user:team", "user:env", "user:app"))),
                       "account_names": dict(raw.get("account_names", {}))})
        # A table may be qualified as database.table when sources live in different Glue databases.
        names = [scope.database, *(part for value in scope.tables.values() for part in str(value).split("."))]
        if (not all(_IDENTIFIER.fullmatch(v) for v in names)
                or any(str(value).count(".") > 1 for value in scope.tables.values())):
            raise ValueError("invalid catalog identifier")
        if (scope.catalog != "AwsDataCatalog" or not re.fullmatch(r"[a-zA-Z0-9_-]{1,128}", scope.workgroup)
                or not scope.workspace_id or not re.fullmatch(r"\d{12}", scope.account_id)):
            raise ValueError("invalid fixed scope")
        if not scope.accounts or len(scope.accounts) > 100 or not all(re.fullmatch(r"\d{12}", a) for a in scope.accounts):
            raise ValueError("explicit account scope is required")
        if (not set(scope.account_names) <= set(scope.accounts)
                or not all(isinstance(v, str) and 0 < len(v) <= 128 for v in scope.account_names.values())):
            raise ValueError("account names must describe configured accounts")
        if "cur" not in scope.tables or set(scope.tables) - SOURCES or set(scope.tables) != set(scope.locations):
            raise ValueError("a registered cur table and a location for every source are required")
        if (not 10_000_000 <= scope.max_scan_bytes <= 10_737_418_240 or not 1 <= scope.timeout_seconds <= 300
                or not 1 <= scope.max_rows <= 1000):
            raise ValueError("invalid query limits")
        for uri in (*scope.locations.values(), scope.results_uri):
            if not re.fullmatch(r"s3://[a-z0-9][a-z0-9.-]{1,61}[a-z0-9]/[A-Za-z0-9_=/.-]+/", uri) or "/../" in uri:
                raise ValueError("S3 locations must be explicit bucket prefixes")
        if any(scope.results_uri.startswith(uri) or uri.startswith(scope.results_uri) for uri in scope.locations.values()):
            raise ValueError("query results must be separate from source prefixes")
        if not all(re.fullmatch(r"[A-Za-z0-9_:/.-]{1,128}", key) for key in scope.tag_keys):
            raise ValueError("invalid configured tag key")
        return scope


class AthenaBackend:
    source = "cur"  # the billing table this backend reads; the Azure backend reads "azure"
    currency = "USD"

    def __init__(self, scope: AthenaScope, athena, glue, *, clock=time.monotonic, sleep=time.sleep):
        self.scope, self.athena, self.glue = scope, athena, glue
        self.clock, self.sleep = clock, sleep
        self._tables = {}
        self._checked = {}  # source -> when its scope check expires; the check costs three or more AWS calls

    def _parts(self, source):
        value = self.scope.tables[source]
        return tuple(value.split(".")) if "." in value else (self.scope.database, value)

    def _table(self, source):
        database, table = self._parts(source)
        return f'"{database}"."{table}"'

    virtual: dict = {}  # virtual tag definitions for one query; see with_virtual

    def with_virtual(self, definitions):
        """A copy of this backend that knows these virtual tags. The definitions are checked again here."""
        import copy
        from .virtual_tags import MAX_TAGS, validate
        if not isinstance(definitions, dict) or len(definitions) > MAX_TAGS:
            raise ValueError("invalid virtual tags")
        twin = copy.copy(self)
        twin.virtual = {str(key): validate(value) for key, value in definitions.items()}
        return twin

    def _describe(self, source):
        """Column types and partition keys of a registered table (schema only; cached per process)."""
        if source not in self._tables:
            database, name = self._parts(source)
            table = self.glue.get_table(CatalogId=self.scope.account_id, DatabaseName=database, Name=name)["Table"]
            self._tables[source] = ({c["Name"]: c.get("Type", "string") for c in table.get("StorageDescriptor", {}).get("Columns", [])},
                                    [k["Name"] for k in table.get("PartitionKeys", [])])
        return self._tables[source]

    @staticmethod
    def _day(length=10):
        # CUR 2.0 Parquet uses timestamp columns; CSV-based tables use strings. Both render as ISO text.
        return f"substr(CAST(line_item_usage_start_date AS VARCHAR), 1, {length})"

    def measure_resource(self, account, resource, start, end):
        """Typed measurement for savings; incomplete currency/charge evidence fails closed."""
        q = CostQuery.from_dict({"start": start, "end": end, "filters": {"account": [account], "resource": [resource]}, "group_by": None})
        where, parameters = self._where(q)
        money = self._workflow_amortized()
        sql = (f'SELECT {self._day()} AS day, line_item_line_item_type AS charge, line_item_usage_type AS usage_type, '
               f'CAST(SUM({self._nanos(money)}) AS VARCHAR) AS nanos, CAST(SUM(CAST(line_item_usage_amount AS DECIMAL(28,10))) AS VARCHAR) AS usage, '
               f'count_if(({money}) IS NULL OR line_item_currency_code IS NULL OR line_item_currency_code <> \'USD\') AS invalid '
               f'FROM {self._table("cur")} WHERE {where} GROUP BY 1,2,3 ORDER BY 1 LIMIT {self.scope.max_rows+1}')
        rows, evidence = self._execute("cur", sql, parameters)
        usage_types = {"Usage", "SavingsPlanCoveredUsage", "DiscountedUsage"}
        cost_types = usage_types | {"SavingsPlanNegation"}
        return dict(status="ok", account_id=account, resource_id=resource,
                    cost_nanos=sum(int(r["nanos"] or 0) for r in rows if r["charge"] in cost_types),
                    usage=str(sum((Decimal(r["usage"] or "0") for r in rows if r["charge"] in usage_types), Decimal(0))),
                    days_with_usage=len({r["day"] for r in rows if r["charge"] in usage_types}),
                    usage_types=sorted({r["usage_type"] for r in rows if r["charge"] in usage_types}),
                    covered=any(r["charge"] in ("SavingsPlanCoveredUsage", "DiscountedUsage") for r in rows),
                    unsupported=any(int(r["invalid"]) for r in rows),
                    credit_nanos=sum(int(r["nanos"] or 0) for r in rows if r["charge"] in ("Credit", "Refund")), evidence=[evidence])

    def _workflow_amortized(self):
        columns = set(self._describe("cur")[0])
        extra = ""
        for arn in ("reservation_reservation_a_r_n", "reservation_reservation_arn"):
            if arn in columns:
                extra += f"WHEN line_item_line_item_type='Fee' AND nullif({arn},'') IS NOT NULL THEN DECIMAL '0' "
                break
        if "reservation_effective_cost" in columns:
            extra += "WHEN line_item_line_item_type='DiscountedUsage' THEN reservation_effective_cost "
        if {"reservation_unused_amortized_upfront_fee_for_billing_period", "reservation_unused_recurring_fee"} <= columns:
            extra += "WHEN line_item_line_item_type='RIFee' THEN reservation_unused_amortized_upfront_fee_for_billing_period+reservation_unused_recurring_fee "
        if "savings_plan_amortized_upfront_commitment_for_billing_period" in columns:
            extra += "WHEN line_item_line_item_type='SavingsPlanUpfrontFee' AND savings_plan_amortized_upfront_commitment_for_billing_period IS NOT NULL THEN DECIMAL '0' "
        # Discount line items are not amortized: AWS amortized cost includes them at their billed amount.
        return ("CASE " + extra + "WHEN line_item_line_item_type IN ('Usage','Tax','Fee','Credit','Refund','SppDiscount','BundledDiscount',"
                "'Discount','EdpDiscount','PrivateRateDiscount','DistributorDiscount') THEN line_item_unblended_cost "
                "WHEN line_item_line_item_type='SavingsPlanCoveredUsage' THEN savings_plan_savings_plan_effective_cost "
                "WHEN line_item_line_item_type='SavingsPlanNegation' THEN DECIMAL '0' "
                "WHEN line_item_line_item_type='SavingsPlanRecurringFee' AND savings_plan_total_commitment_to_date>=savings_plan_used_commitment "
                "THEN savings_plan_total_commitment_to_date-savings_plan_used_commitment ELSE NULL END")

    def measure_commitment(self, account, start, end):
        q = CostQuery.from_dict({"start": start, "end": end, "filters": {"account": [account], "line_item_type": ["SavingsPlanRecurringFee", "RIFee"]}, "group_by": None})
        where, parameters = self._where(q)
        money = self._workflow_amortized()
        sql = (f'SELECT CAST(SUM({self._nanos(money)}) AS VARCHAR) AS nanos, count_if(({money}) IS NULL) AS invalid '
               f'FROM {self._table("cur")} WHERE {where}')
        rows, evidence = self._execute("cur", sql, parameters)
        if any(int(r["invalid"] or 0) for r in rows):
            return {"status": "insufficient_data", "reason": "Commitment charges cannot be fully amortized."}
        return {"status": "ok", "unused_nanos": sum(int(r["nanos"] or 0) for r in rows), "evidence": [evidence]}

    CHECK_SECONDS = 600
    REUSE_MINUTES = 30  # identical queries within this time are answered from Athena's stored result; the bill changes once a day

    def _check(self, source: str):
        if self._checked.get(source, 0) > time.monotonic():
            return
        self._check_now(source)
        self._checked[source] = time.monotonic() + self.CHECK_SECONDS

    def _check_now(self, source: str):
        config = self.athena.get_work_group(WorkGroup=self.scope.workgroup)["WorkGroup"]["Configuration"]
        result = config.get("ResultConfiguration", {})
        if (not config.get("EnforceWorkGroupConfiguration") or not config.get("BytesScannedCutoffPerQuery")
                or config["BytesScannedCutoffPerQuery"] > self.scope.max_scan_bytes
                or result.get("OutputLocation") != self.scope.results_uri
                or result.get("ExpectedBucketOwner") != self.scope.account_id
                or result.get("EncryptionConfiguration", {}).get("EncryptionOption") not in ("SSE_S3", "SSE_KMS")):
            raise PermissionError("Athena workgroup does not enforce the configured limits and destination")
        database, name = self._parts(source)
        table = self.glue.get_table(CatalogId=self.scope.account_id, DatabaseName=database, Name=name)["Table"]
        if table.get("TableType") != "EXTERNAL_TABLE" or table.get("StorageDescriptor", {}).get("Location") != self.scope.locations[source]:
            raise PermissionError("registered table location changed")
        if table.get("TargetTable") or table.get("ViewOriginalText") or table.get("Parameters", {}).get("projection.enabled") == "true":
            raise PermissionError("views, links and projected locations are not accepted")
        # Explicit partitions may otherwise redirect an allowed table to another bucket.
        token = None
        count = 0
        while True:
            request = dict(CatalogId=self.scope.account_id, DatabaseName=database, TableName=name, MaxResults=100)
            if token:
                request["NextToken"] = token
            response = self.glue.get_partitions(**request)
            for partition in response.get("Partitions", []):
                count += 1
                location = partition.get("StorageDescriptor", {}).get("Location", "")
                if not location.startswith(self.scope.locations[source]) or "/../" in location or count > 1000:
                    raise PermissionError("partition is outside the registered source scope")
            token = response.get("NextToken")
            if not token:
                break

    def _execute(self, source, sql: str, parameters: list[str]) -> tuple[list[dict], dict]:
        sources = (source,) if isinstance(source, str) else tuple(source)
        for item in sources:
            self._check(item)
        request = dict(QueryString=sql, ClientRequestToken=str(uuid.uuid4()), WorkGroup=self.scope.workgroup,
                       QueryExecutionContext={"Catalog": self.scope.catalog, "Database": self.scope.database},
                       ResultConfiguration={"OutputLocation": self.scope.results_uri, "ExpectedBucketOwner": self.scope.account_id,
                                            "EncryptionConfiguration": {"EncryptionOption": "SSE_S3"}},
                       ResultReuseConfiguration={"ResultReuseByAgeConfiguration": {"Enabled": True, "MaxAgeInMinutes": self.REUSE_MINUTES}})
        if parameters:
            request["ExecutionParameters"] = parameters
        query_id = self.athena.start_query_execution(**request)["QueryExecutionId"]
        started, polls = self.clock(), 0
        while True:
            execution = self.athena.get_query_execution(QueryExecutionId=query_id)["QueryExecution"]
            state = execution["Status"]["State"]
            scanned = execution.get("Statistics", {}).get("DataScannedInBytes", 0)
            if scanned > self.scope.max_scan_bytes or self.clock() - started > self.scope.timeout_seconds:
                self.athena.stop_query_execution(QueryExecutionId=query_id)
                raise TimeoutError("Athena query reached its scan or time limit")
            if state == "SUCCEEDED":
                break
            if state in ("FAILED", "CANCELLED"):
                raise RuntimeError("Athena query failed; execution " + query_id)
            polls += 1
            self.sleep(0.1 if polls <= 20 else 0.25)  # most answers come in the first two seconds
        rows, token, first = [], None, True
        while True:
            request = {"QueryExecutionId": query_id, "MaxResults": min(self.scope.max_rows + 2, 1000)}
            if token:
                request["NextToken"] = token
            page = self.athena.get_query_results(**request)
            columns = [c["Name"] for c in page["ResultSet"]["ResultSetMetadata"]["ColumnInfo"]]
            records = page["ResultSet"]["Rows"]
            for row in records[1:] if first else records:
                rows.append({key: cell.get("VarCharValue") for key, cell in zip(columns, row["Data"])})
                if len(rows) > self.scope.max_rows:
                    raise ValueError("result exceeds row limit; narrow the query")
            first = False
            token = page.get("NextToken")
            if not token:
                break
        return rows, {"query_execution_id": query_id, "bytes_scanned": scanned,
                      "source": ",".join(sources), "location": ",".join(self.scope.locations[item] for item in sources)}

    def _dimension(self, name):
        if name == "caller":
            who = "line_item_iam_principal"  # in the export since December 2026
            if who not in self._describe("cur")[0]:
                return f"'{NO_CALLER}'"
            return (f"CASE WHEN coalesce({who}, '') = '' THEN '{NO_CALLER}' WHEN {who} LIKE '%:root' THEN 'root user' "
                    f"WHEN {who} LIKE '%:assumed-role/%' THEN split_part({who}, '/', 2) ELSE regexp_extract({who}, '[^/:]+$') END")
        if name in _DIMENSIONS:
            return _DIMENSIONS[name]
        if name and name.startswith("vtag:") and name[5:] in self.virtual:
            from .virtual_tags import case
            return case(self.virtual[name[5:]], self._dimension)
        if name and name.startswith("tag:") and name[4:] in self.scope.tag_keys:
            if self._describe("cur")[0].get("resource_tags", "string").startswith("map"):
                return "element_at(resource_tags, " + _literal(name[4:]) + ")"
            return "element_at(try_cast(json_parse(resource_tags) AS map(varchar,varchar)), " + _literal(name[4:]) + ")"
        raise QueryError("dimension is not in the configured allow-list")

    def _where(self, q):
        clauses, parameters = [], []
        if "billing_period" in self._describe("cur")[1]:
            # Partition pruning: CUR 2.0 places each usage month in its own billing period.
            last = date.fromordinal(q.end.toordinal() - 1)
            clauses.append("billing_period BETWEEN ? AND ?")
            parameters += [_literal(q.start.isoformat()[:7]), _literal(last.isoformat()[:7])]
        clauses += [f"CAST(line_item_usage_start_date AS VARCHAR) >= ?", f"CAST(line_item_usage_start_date AS VARCHAR) < ?",
                    "line_item_usage_account_id IN (" + ",".join("?" for _ in self.scope.accounts) + ")"]
        parameters += [_literal(q.start.isoformat()), _literal(q.end.isoformat()), *map(_literal, self.scope.accounts)]
        if q.credits == "exclude":
            clauses.append("line_item_line_item_type <> 'Credit'")
        for dimension, values in q.filters.items():
            if dimension == "account" and not set(values) <= set(self.scope.accounts):
                raise PermissionError("requested account is outside this workspace")
            expr = self._dimension(dimension)
            clauses.append("coalesce(nullif(" + expr + ", ''), '(untagged)') IN (" + ",".join("?" for _ in values) + ")")
            parameters.extend(map(_literal, values))
        return " AND ".join(clauses), parameters

    def dimension_names(self) -> tuple[str, ...]:
        """The fixed splits offered as filters, in order."""
        return ("service", "account", "region", "usage_type", "line_item_type")

    def sources(self) -> list[str]:
        """The registered tables the data page lists. The AWS page names the Azure export too, as shown only in the Azure workspace."""
        return list(self.scope.tables)

    def show(self, nanos: int) -> str:
        """An amount as people read it, in the bill's currency."""
        return display(nanos)

    def _cost(self, q):
        """The cost expression of one billing row for the query's metric."""
        return self._workflow_amortized() if q.metric == "amortized" else "line_item_unblended_cost"

    def _invalid(self, money: str) -> str:
        """Rows whose amount cannot be summed exactly in this bill's currency."""
        return f"({money}) IS NULL OR line_item_currency_code IS NULL OR line_item_currency_code <> 'USD'"

    @staticmethod
    def _nanos(expression):
        # CUR has ten decimal places. Convert each row with half-even rounding,
        # before aggregation, matching the existing engine's nano-USD contract.
        x = f"(CAST(({expression}) AS DECIMAL(28,10)) * DECIMAL '1000000000')"
        return (f"(CAST(round({x}, 0) AS DECIMAL(38,0)) - CASE WHEN abs({x} - truncate({x})) = DECIMAL '0.5' "
                f"AND mod(abs(truncate({x})), 2) = 0 THEN CAST(sign({x}) AS DECIMAL(38,0)) ELSE DECIMAL '0' END)")

    def _aggregate(self, q):
        where, parameters = self._where(q)
        dimension = self._dimension(q.group_by) if q.group_by else "'Total'"
        bucket = (self._day(10) if q.granularity == "daily" else self._day(7) if q.granularity == "monthly" else "'Total'")
        money = self._cost(q)
        if q.granularity == "daily":
            buckets = (q.end - q.start).days
        elif q.granularity == "monthly":
            buckets = (q.end.year - q.start.year) * 12 + q.end.month - q.start.month + 1
        else:
            buckets = 1
        # Long-tail groups (e.g. thousands of resources) are folded into Other inside Athena,
        # so the exact total is preserved without exceeding the row limit.
        cap = max(q.top_n, self.scope.max_rows // max(buckets, 1) - 1)
        sql = (f'WITH g AS (SELECT {bucket} AS bucket, coalesce({dimension}, \'(untagged)\') AS group_key, '
               f'SUM({self._nanos(money)}) AS nanos, '
               f'count_if({self._invalid(money)}) AS invalid_rows, '
               f'array_agg(DISTINCT {self._day()}) AS days '
               f'FROM {self._table(self.source)} WHERE {where} GROUP BY 1,2), '
               f'r AS (SELECT group_key, rank() OVER (ORDER BY SUM(nanos) DESC, group_key) AS rk FROM g GROUP BY group_key) '
               f"SELECT g.bucket AS bucket, CASE WHEN r.rk <= {cap} THEN g.group_key ELSE 'Other' END AS group_key, "
               f'CAST(SUM(g.nanos) AS VARCHAR) AS nanos, SUM(g.invalid_rows) AS invalid_rows, '
               f"array_join(array_sort(array_distinct(flatten(array_agg(g.days)))), ',') AS observed_days "
               f'FROM g JOIN r ON g.group_key = r.group_key '
               f'GROUP BY 1,2 ORDER BY 1,2 LIMIT {self.scope.max_rows + 1}')
        rows, evidence = self._execute(self.source, sql, parameters)
        if any(int(r["invalid_rows"]) for r in rows):
            raise QueryError("currency or amortization evidence is unsupported")
        return [{"bucket": r["bucket"], "key": r["group_key"], "nanos": int(r["nanos"] or 0),
                 "days": (r.get("observed_days") or "").split(",") if r.get("observed_days") else []} for r in rows], evidence

    def query(self, raw: dict):
        q = CostQuery.from_dict(raw)
        try:
            rows, evidence = self._aggregate(q)
            total = sum(r["nanos"] for r in rows)
            if not rows:
                return {"status": "insufficient_data", "reason": "No billing evidence in this scope and window", "evidence": [evidence]}
            totals = {}
            for row in rows:
                totals[row["key"]] = totals.get(row["key"], 0) + row["nanos"]
            selected = set(sorted((key for key in totals if key != "Other"), key=lambda key: (-totals[key], key))[:q.top_n])
            collapsed = {}
            for row in rows:
                key = row["key"] if row["key"] in selected else "Other"
                index = row["bucket"], key
                collapsed[index] = collapsed.get(index, 0) + row["nanos"]
            result = {"status": "ok", "kind": q.kind, "query": q.to_dict(),
                      "total_display": self.show(total), "total_nanos": str(total), "metric": q.metric, "currency": self.currency,
                      "rows": [{"bucket": bucket, "group": key, "cost_display": self.show(nanos)}
                               for (bucket, key), nanos in sorted(collapsed.items())], "evidence": [evidence],
                      "evidence_query": q.to_dict(),
                      "warnings": ["Billing finality is unknown. Missing days are not assumed to be zero."]}
            result["summary"] = f"{q.metric_label} for {q.start} to {q.end} (exclusive): {self.show(total)}."
            if q.kind == "variance":
                previous = CostQuery.from_dict({**q.to_dict(), "kind": "explore", "start": q.compare_start.isoformat(),
                                               "end": q.compare_end.isoformat()})
                baseline, before_evidence = self._aggregate(previous)
                if not baseline:
                    return {"status": "insufficient_data", "reason": "No comparison-period evidence", "evidence": [evidence, before_evidence]}
                before = sum(r["nanos"] for r in baseline)
                result.update(baseline_display=self.show(before), change_display=self.show(total-before),
                              change_pct=pct_change(total, before))
                result["evidence"].append(before_evidence)
                if (q.end-q.start).days != (q.compare_end-q.compare_start).days:
                    result["warnings"].append("Comparison windows have different lengths; change is not normalized per day.")
            return result
        except (QueryError, ValueError) as exc:
            return {"status": "insufficient_data", "reason": str(exc)}

    def coverage(self, start: str, end: str):
        q = CostQuery.from_dict({"start": start, "end": end, "group_by": None})
        where, parameters = self._where(q)
        sql = (f'SELECT {self._day(7)} AS period, min({self._day()}) AS first_day, '
               f'max({self._day()}) AS data_through, count(*) AS rows '
               f'FROM {self._table(self.source)} WHERE {where} GROUP BY 1 ORDER BY 1 LIMIT 40')
        rows, evidence = self._execute(self.source, sql, parameters)
        return {"status": "ok" if rows else "insufficient_data", "periods": rows, "evidence": [evidence],
                "note": "Presence is not final billing or proof of complete coverage."}

    def _account_scope(self, account):
        if account and account not in self.scope.accounts:
            raise PermissionError("requested account is outside this workspace")
        return (account,) if account else self.scope.accounts

    @staticmethod
    def _with_display(rows):
        for row in rows:
            for key in list(row):
                if key.startswith("estimated_monthly_") and not key.endswith("_display") and row[key] not in (None, ""):
                    try:
                        row[key + "_display"] = display(int((Decimal(row[key]) * 1_000_000_000).to_integral_value()))
                    except ArithmeticError:
                        row[key] = None
        return rows

    def _coh(self, accounts, limit):
        table = self._table("cost-optimization-hub")
        sql = (f'SELECT recommendation_id, account_id, account_name, region, resource_arn, action_type, current_resource_type, '
               f'current_resource_summary, recommended_resource_type, recommended_resource_summary, recommendation_source, '
               f'implementation_effort, CAST(restart_needed AS VARCHAR) AS restart_needed, CAST(rollback_possible AS VARCHAR) AS rollback_possible, '
               f'CAST(estimated_monthly_savings_after_discount AS VARCHAR) AS estimated_monthly_savings_after_discount, '
               f'CAST(estimated_savings_percentage_after_discount AS VARCHAR) AS estimated_savings_percentage_after_discount, '
               f'currency_code, last_refresh_timestamp, "date" AS snapshot_date '
               f'FROM {table} WHERE "date" = (SELECT max("date") FROM {table}) '
               f'AND account_id IN ({",".join("?" for _ in accounts)}) '
               f'ORDER BY estimated_monthly_savings_after_discount DESC NULLS LAST, recommendation_id LIMIT {limit}')
        return self._execute("cost-optimization-hub", sql, list(map(_literal, accounts)))

    def _compute_optimizer(self, accounts, limit):
        sources = [f"compute-optimizer-{kind}" for kind in CO_TYPES if f"compute-optimizer-{kind}" in self.scope.tables]
        if not sources:
            return None
        parts, parameters = [], []
        placeholders = ",".join("?" for _ in accounts)
        for source in sources:
            kind = source.rsplit("-", 1)[1]
            arn, finding, current, recommended, savings, currency, refreshed = CO_COLUMNS[kind]
            # Each export is a CSV snapshot; the bucket keeps older exports and their JSON metadata.
            # Keep only real rows from the latest export per account and region.
            parts.append(
                f"SELECT {_literal(kind)} AS resource_type, accountid AS account_id, {arn} AS resource_arn, {finding} AS finding, "
                f"{current} AS current_configuration, {recommended} AS recommended_configuration, "
                f"CAST(try_cast(nullif({savings}, '') AS DOUBLE) AS VARCHAR) AS estimated_monthly_savings, "
                f"{currency} AS currency_code, {refreshed} AS last_refresh "
                f'FROM (SELECT *, "$path" AS export_path, max("$path") OVER (PARTITION BY accountid, '
                f"regexp_extract(\"$path\", '/([a-z]{{2}}(?:-[a-z]+)+-[0-9])-[0-9]{{4}}-', 1)) AS latest_path "
                f"FROM {self._table(source)} WHERE regexp_like(accountid, '^[0-9]{{12}}$') AND accountid IN ({placeholders})) "
                f"WHERE export_path = latest_path")
            parameters += list(map(_literal, accounts))
        sql = ("SELECT * FROM (" + " UNION ALL ".join(parts) + ") "
               f"ORDER BY try_cast(estimated_monthly_savings AS DOUBLE) DESC NULLS LAST, resource_arn LIMIT {limit}")
        return self._execute(tuple(sources), sql, parameters)

    def recommendations(self, source: str, account: str = ""):
        if source not in ("cost-optimization-hub", "compute-optimizer", "trusted-advisor", "savings-plans"):
            raise QueryError("unsupported recommendation source")
        accounts = self._account_scope(account)
        limit = min(self.scope.max_rows, 200)
        note = "Source proposals, not independently validated or additive savings. Cross-source recommendations overlap."
        if source == "compute-optimizer":
            result = self._compute_optimizer(accounts, limit)
            if result is None:
                return {"status": "unavailable", "source": source, "reason": "Compute Optimizer exports are not registered"}
            rows, evidence = result
        elif source not in self.scope.tables:
            return {"status": "unavailable", "source": source, "reason": f"{source} is not registered for this workspace"}
        elif source == "cost-optimization-hub":
            rows, evidence = self._coh(accounts, limit)
        else:
            sql = (f'SELECT * FROM {self._table(source)} '
                   f'WHERE account_id IN ({",".join("?" for _ in accounts)}) LIMIT {limit}')
            rows, evidence = self._execute(source, sql, list(map(_literal, accounts)))
        return {"status": "ok", "source": source, "recommendations": self._with_display(rows), "evidence": [evidence],
                "truncated": len(rows) >= limit, "note": note + (f" Showing the {limit} largest estimates." if len(rows) >= limit else "")}

    def storage_metrics(self, account: str = "", bucket: str = ""):
        if "storage-lens" not in self.scope.tables:
            return {"status": "unavailable", "reason": "Storage Lens export is not registered"}
        accounts = self._account_scope(account)
        if bucket and not re.fullmatch(r"[a-z0-9][a-z0-9.-]{1,61}[a-z0-9]", bucket):
            raise ValueError("invalid bucket name")
        table = self._table("storage-lens")
        metric = lambda name, alias: (f"CAST(sum(CASE WHEN metric_name = {_literal(name)} "
                                      f"THEN try_cast(metric_value AS DECIMAL(38,0)) END) AS VARCHAR) AS {alias}")
        sql = (f"SELECT aws_account_number AS account_id, aws_region AS region, bucket_name, max(report_date) AS report_date, "
               f"{metric('StorageBytes', 'storage_bytes')}, {metric('ObjectCount', 'object_count')}, "
               f"{metric('IncompleteMultipartUploadStorageBytes', 'incomplete_multipart_bytes')}, "
               f"{metric('NonCurrentVersionStorageBytes', 'noncurrent_version_bytes')}, "
               f"array_join(array_sort(array_agg(DISTINCT storage_class)), ',') AS storage_classes "
               # Bucket metrics are reported per storage class only (no total row), so classes are summed.
               f"FROM {table} WHERE dt = (SELECT max(dt) FROM {table}) AND record_type = 'BUCKET' "
               f"AND storage_class <> '' AND aws_account_number IN ({','.join('?' for _ in accounts)})"
               + (" AND bucket_name = ?" if bucket else "") +
               f" GROUP BY 1,2,3 ORDER BY try_cast(storage_bytes AS DECIMAL(38,0)) DESC NULLS LAST, bucket_name LIMIT 50")
        rows, evidence = self._execute("storage-lens", sql, [*map(_literal, accounts), *([_literal(bucket)] if bucket else [])])
        report = max((r["report_date"] for r in rows if r.get("report_date")), default=None)
        warnings = ["Storage Lens values are daily snapshots; bucket configuration alone is not usage evidence."]
        if report and (date.fromisoformat(self.scope.reference_date) - date.fromisoformat(report)).days > 7:
            warnings.append(f"The latest Storage Lens export is from {report}; values may be stale.")
        return {"status": "ok" if rows else "insufficient_data", "report_date": report, "buckets": rows,
                "evidence": [evidence], "warnings": warnings}

    def opportunities(self, account: str = ""):
        if "opportunities" not in self.scope.tables:
            if "cost-optimization-hub" not in self.scope.tables:
                return {"status": "unavailable", "reason": "Common opportunity table is not configured"}
            # Cost Optimization Hub already deduplicates Compute Optimizer and other AWS sources.
            rows, evidence = self._coh(self._account_scope(account), min(self.scope.max_rows, 200))
            opportunities = []
            for row in self._with_display(rows):
                claim = {"source": "cost-optimization-hub", "recommendation_id": row["recommendation_id"],
                         "underlying_source": row["recommendation_source"],
                         "estimated_monthly_savings": row["estimated_monthly_savings_after_discount"],
                         "estimated_monthly_savings_display": row.get("estimated_monthly_savings_after_discount_display")}
                opportunities.append(dict(
                    opportunity_id=row["recommendation_id"], account_id=row["account_id"], account_name=row["account_name"],
                    region=row["region"], resource_arn=row["resource_arn"], resource_type=row["current_resource_type"],
                    action=row["action_type"], current=row["current_resource_summary"], target=row["recommended_resource_summary"],
                    source_claim_display=row.get("estimated_monthly_savings_after_discount_display"),
                    selected_source="cost-optimization-hub", claim_sources=[claim], evidence_links=[],
                    has_alternatives=False, implementation_effort=row["implementation_effort"],
                    restart_needed=row["restart_needed"], rollback_possible=row["rollback_possible"],
                    validation_state="unvalidated", counted=False, review_status="open", snapshot_date=row["snapshot_date"]))
            return {"status": "ok", "opportunities": opportunities, "evidence": [evidence],
                    "snapshot_date": rows[0]["snapshot_date"] if rows else None,
                    "note": "Latest Cost Optimization Hub snapshot (after discounts). Claims are unvalidated estimates, "
                            "alternatives can overlap, and no savings total is counted here."}
        accounts = self._account_scope(account)
        sql = (f'SELECT opportunity_id,account_id,resource_arn,action,target,source_claim_display,selected_source,'
               f'claim_sources_json,evidence_json,has_alternatives,validation_state,counted,review_status '
               f'FROM {self._table("opportunities")} '
               f'WHERE workspace_id = ? AND state = ? AND account_id IN ({",".join("?" for _ in accounts)}) '
               f'ORDER BY opportunity_id LIMIT {self.scope.max_rows + 1}')
        rows,evidence = self._execute("opportunities",sql,[_literal(self.scope.workspace_id),_literal("active"),*map(_literal,accounts)])
        import json
        for row in rows:
            row["claim_sources"] = json.loads(row.pop("claim_sources_json"))
            row["evidence_links"] = json.loads(row.pop("evidence_json"))
        return {"status":"ok","opportunities":rows,"evidence":[evidence],
                "note":"Deduplicated source proposals. These claims are unvalidated, alternatives overlap, and no savings total is counted here."}
