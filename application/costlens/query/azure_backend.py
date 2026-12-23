"""The Azure cost export, read with the same typed queries as the AWS bill.

AzureBackend is the AWS backend with the Azure table underneath: the same validated CostQuery, the same scoped and limited
Athena workgroup, the same exact half-even sums, and the same result shapes, so Ask, dashboards, business groups and the data
page work unchanged. Only the column names, the currency and the subscription scope differ. The fields keep their AWS names
in queries (account is the subscription, region the Azure location, usage_type the meter, line_item_type the charge type),
and the labels people see say the Azure words.

Amounts stay in the billing currency (INR here). The usage export has actual cost only: no amortized view and no credits.
"""
from __future__ import annotations

import re
from dataclasses import replace
from datetime import date, timedelta

from .athena import AthenaBackend, _literal
from .azure_costs import money
from .model import NO_CALLER, NO_MODEL, NOT_INSTANCE, QueryError

COLUMNS = {"service": "service", "account": "subscription_id", "region": "location", "usage_type": "meter",
           "line_item_type": "charge_type", "resource": "resource_id", "operation": "service_detail", "resource_group": "resource_group",
           "model": f"'{NO_MODEL}'", "caller": f"'{NO_CALLER}'", "instance_type": f"'{NOT_INSTANCE}'"}
TAG_KEY = re.compile(r"^[A-Za-z0-9_:/.-]{1,128}$")  # the tag keys a query may name; others stay in the data but are not offered
NOT_CONNECTED = "Azure is not connected to CostLens yet. Its cost export has to be copied into the data lake first."
NO_DATA = "Azure is connected, but no Azure cost has been copied into CostLens yet. The copy runs every hour."


class AzureBackend(AthenaBackend):
    source = "azure"

    def __init__(self, scope, athena, glue, currency: str, **kwargs):
        super().__init__(scope, athena, glue, **kwargs)
        self.currency = currency

    @classmethod
    def from_aws(cls, aws: AthenaBackend, today: date) -> "AzureBackend":
        """The Azure workspace of an installation: its subscriptions, currency and tag keys, read from the copied export."""
        if "azure" not in aws.scope.tables:
            raise LookupError(NOT_CONNECTED)
        probe = cls(aws.scope, aws.athena, aws.glue, "USD", clock=aws.clock, sleep=aws.sleep)
        probe._tables = aws._tables
        since = (today - timedelta(days=120)).isoformat()
        table = probe._table("azure")
        rows, _ = probe._execute("azure", f"SELECT subscription_id, max(subscription_name) AS name, currency, count(*) AS lines FROM {table} "
                                          f"WHERE day >= {_literal(since)} AND subscription_id <> '' GROUP BY 1, 3 ORDER BY 4 DESC LIMIT 200", [])
        if not rows:
            raise LookupError(NO_DATA)
        counts = {}
        for row in rows:
            counts[row["currency"]] = counts.get(row["currency"], 0) + int(row["lines"] or 0)
        currency = max(counts, key=lambda code: (counts[code], code))
        names = {}
        for row in rows:
            if row["subscription_id"] not in names:
                names[row["subscription_id"]] = (row["name"] or "")[:128]
        if not all(names.values()):  # an export without subscription names: the names Azure listed for Advisor, else the ID
            listed = {}
            try:
                from .azure_optimize import load
                doc, _ = load()
                listed = {str(s.get("id")): str(s.get("name") or "")[:128] for s in (doc or {}).get("subscriptions") or []}
            except Exception:  # noqa: BLE001 - names are a courtesy
                pass
            names = {k: v or listed.get(k) or k for k, v in names.items()}
        keys, _ = probe._execute("azure", f"SELECT k, count(*) AS n FROM {table} CROSS JOIN UNNEST(map_keys(coalesce("
                                          f"try_cast(json_parse(tags) AS map(varchar, varchar)), MAP()))) AS t(k) "
                                          f"WHERE day >= {_literal(since)} GROUP BY 1 ORDER BY 2 DESC, 1 LIMIT 40", [])
        tag_keys = tuple(k["k"] for k in keys if k.get("k") and TAG_KEY.fullmatch(k["k"]))[:20]
        scope = replace(aws.scope, accounts=tuple(sorted(names))[:100], account_names=names, tag_keys=tag_keys)
        backend = cls(scope, aws.athena, aws.glue, currency, clock=aws.clock, sleep=aws.sleep)
        backend._tables = aws._tables
        backend.other_currencies = sorted(code for code in counts if code != currency)
        return backend

    other_currencies: list = []

    def dimension_names(self):
        return ("service", "account", "region", "resource_group", "usage_type", "line_item_type")

    def sources(self):
        return ["azure"]

    def show(self, nanos: int) -> str:
        return money(nanos, self.currency)

    @staticmethod
    def _day(length=10):
        return f"substr(day, 1, {length})"

    def _cost(self, q):
        if q.metric == "amortized":
            raise QueryError("The Azure cost export holds actual cost only, so amortized cost is not available for Azure.")
        return "cost"

    def _invalid(self, money_sql: str) -> str:
        return f"({money_sql}) IS NULL OR currency IS NULL OR currency <> {_literal(self.currency)}"

    def _dimension(self, name):
        if name in COLUMNS:
            return COLUMNS[name]
        if name and name.startswith("vtag:") and name[5:] in self.virtual:
            from .virtual_tags import case
            return case(self.virtual[name[5:]], self._dimension)
        if name and name.startswith("tag:") and name[4:] in self.scope.tag_keys:
            return "element_at(try_cast(json_parse(tags) AS map(varchar, varchar)), " + _literal(name[4:]) + ")"
        raise QueryError("dimension is not in the configured allow-list")

    def _where(self, q):
        if not self.scope.accounts:
            raise QueryError(NO_DATA)
        clauses = ["day >= ?", "day < ?", "subscription_id IN (" + ",".join("?" for _ in self.scope.accounts) + ")"]
        parameters = [_literal(q.start.isoformat()), _literal(q.end.isoformat()), *map(_literal, self.scope.accounts)]
        # Azure's usage export has no credit lines, so before and after credits are the same amount.
        for dimension, values in q.filters.items():
            if dimension == "account" and not set(values) <= set(self.scope.accounts):
                raise PermissionError("requested subscription is outside this workspace")
            expr = self._dimension(dimension)
            clauses.append("coalesce(nullif(" + expr + ", ''), '(untagged)') IN (" + ",".join("?" for _ in values) + ")")
            parameters.extend(map(_literal, values))
        return " AND ".join(clauses), parameters

    # The AWS evidence tools (recommendations, Storage Lens, resource measurements) have no Azure source.
    def _unavailable(self, *_, **__):
        return {"status": "unavailable", "reason": "This evidence comes from AWS and has no Azure equivalent in CostLens yet."}

    recommendations = opportunities = storage_metrics = _unavailable

    def measure_resource(self, *_, **__):
        raise QueryError("Savings measurement is not available for Azure yet.")

    measure_commitment = measure_resource
