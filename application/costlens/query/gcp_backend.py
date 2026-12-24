"""The Google Cloud billing export, read with the same typed queries as the AWS bill.

GcpBackend is the AWS backend with the gcp_cost table underneath: the same validated CostQuery, the same scoped and limited
Athena workgroup, the same exact half-even sums and the same result shapes. Only the column names, the currency and the project
scope differ. Fields keep their AWS names in queries (account is the project, region the location, usage_type the SKU,
line_item_type the cost type, operation the pricing model) and the labels people see say Google's words.

Google's export puts credits (free trial, free tier, sustained use and committed use discounts) on each line, so cost after
credits is cost plus credits (credits are negative) and cost before credits is the cost column. There is no amortized view:
commitment fees already arrive as daily charges. Charges with no project (support, taxes, some adjustments) are kept as the
account "(no project)", so the total matches Google's own reports.
"""
from __future__ import annotations

import re
from dataclasses import replace
from datetime import date, timedelta

from .athena import AthenaBackend, _literal
from .azure_costs import money
from .model import NO_CALLER, NO_MODEL, NOT_INSTANCE, QueryError

NO_PROJECT = "(no project)"
PROJECT = f"coalesce(nullif(project_id, ''), '{NO_PROJECT}')"
NET = "(CAST(cost AS DECIMAL(28,10)) + CAST(coalesce(nullif(credits, ''), '0') AS DECIMAL(28,10)))"
COLUMNS = {"service": "service", "account": PROJECT, "region": "location", "usage_type": "sku", "line_item_type": "cost_type",
           "resource": "resource_id", "operation": "pricing_model",
           "model": f"'{NO_MODEL}'", "caller": f"'{NO_CALLER}'", "instance_type": f"'{NOT_INSTANCE}'"}
LABEL_KEY = re.compile(r"^[a-z0-9_-]{1,63}$")  # Google label keys; others stay in the data but are not offered
NOT_CONNECTED = "Google Cloud is not connected to CostLens yet. Its billing export has to be copied into the data lake first."
NO_DATA = "Google Cloud is connected, but no cost has been copied into CostLens yet. The copy runs every hour."


class GcpBackend(AthenaBackend):
    source = "gcp"
    other_currencies: list = []

    def __init__(self, scope, athena, glue, currency: str, **kwargs):
        super().__init__(scope, athena, glue, **kwargs)
        self.currency = currency

    @classmethod
    def from_aws(cls, aws: AthenaBackend, today: date) -> "GcpBackend":
        """The GCP workspace of an installation: its projects, currency and label keys, read from the copied export."""
        if "gcp" not in aws.scope.tables:
            raise LookupError(NOT_CONNECTED)
        probe = cls(aws.scope, aws.athena, aws.glue, "USD", clock=aws.clock, sleep=aws.sleep)
        probe._tables = aws._tables
        since = (today - timedelta(days=400)).isoformat()
        table = probe._table("gcp")
        rows, _ = probe._execute("gcp", f"SELECT {PROJECT} AS project, max(project_name) AS name, currency, count(*) AS lines FROM {table} "
                                        f"WHERE day >= {_literal(since)} GROUP BY 1, 3 ORDER BY 4 DESC LIMIT 200", [])
        if not rows:
            raise LookupError(NO_DATA)
        counts = {}
        for row in rows:
            counts[row["currency"]] = counts.get(row["currency"], 0) + int(row["lines"] or 0)
        currency = max(counts, key=lambda code: (counts[code], code))
        names = {}
        for row in rows:
            names.setdefault(row["project"], (row["name"] or row["project"])[:128])
        keys, _ = probe._execute("gcp", f"SELECT k, count(*) AS n FROM {table} CROSS JOIN UNNEST(map_keys(coalesce("
                                        f"try_cast(json_parse(labels) AS map(varchar, varchar)), MAP()))) AS t(k) "
                                        f"WHERE day >= {_literal(since)} GROUP BY 1 ORDER BY 2 DESC, 1 LIMIT 40", [])
        tag_keys = tuple(k["k"] for k in keys if k.get("k") and LABEL_KEY.fullmatch(k["k"]))[:20]
        scope = replace(aws.scope, accounts=tuple(sorted(names))[:100], account_names=names, tag_keys=tag_keys)
        backend = cls(scope, aws.athena, aws.glue, currency, clock=aws.clock, sleep=aws.sleep)
        backend._tables = aws._tables
        backend.other_currencies = sorted(code for code in counts if code != currency)
        return backend

    def dimension_names(self):
        return ("service", "account", "region", "usage_type", "line_item_type", "operation")

    def sources(self):
        return ["gcp"]

    def show(self, nanos: int) -> str:
        return money(nanos, self.currency)

    @staticmethod
    def _day(length=10):
        return f"substr(day, 1, {length})"

    def _cost(self, q):
        if q.metric == "amortized":
            raise QueryError("Google's billing export has no amortized cost: commitment fees already arrive as daily charges.")
        return "cost" if q.credits == "exclude" else NET

    def _invalid(self, money_sql: str) -> str:
        return f"({money_sql}) IS NULL OR currency IS NULL OR currency <> {_literal(self.currency)}"

    def _dimension(self, name):
        if name in COLUMNS:
            return COLUMNS[name]
        if name and name.startswith("vtag:") and name[5:] in self.virtual:
            from .virtual_tags import case
            return case(self.virtual[name[5:]], self._dimension)
        if name and name.startswith("tag:") and name[4:] in self.scope.tag_keys:
            return "element_at(try_cast(json_parse(labels) AS map(varchar, varchar)), " + _literal(name[4:]) + ")"
        raise QueryError("dimension is not in the configured allow-list")

    def _where(self, q):
        if not self.scope.accounts:
            raise QueryError(NO_DATA)
        clauses = ["day >= ?", "day < ?", f"{PROJECT} IN (" + ",".join("?" for _ in self.scope.accounts) + ")"]
        parameters = [_literal(q.start.isoformat()), _literal(q.end.isoformat()), *map(_literal, self.scope.accounts)]
        for dimension, values in q.filters.items():
            if dimension == "account" and not set(values) <= set(self.scope.accounts):
                raise PermissionError("requested project is outside this workspace")
            expr = self._dimension(dimension)
            clauses.append("coalesce(nullif(" + expr + ", ''), '(untagged)') IN (" + ",".join("?" for _ in values) + ")")
            parameters.extend(map(_literal, values))
        return " AND ".join(clauses), parameters

    # The AWS evidence tools (recommendations, Storage Lens, resource measurements) read AWS; none of them run for GCP.
    def _unavailable(self, *_, **__):
        return {"status": "unavailable", "reason": "This evidence comes from AWS and has no Google Cloud equivalent in CostLens yet."}

    recommendations = opportunities = storage_metrics = _unavailable

    def measure_resource(self, *_, **__):
        raise QueryError("Savings measurement is not available for Google Cloud yet.")

    measure_commitment = measure_resource
