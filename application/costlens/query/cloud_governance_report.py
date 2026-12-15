"""Govern page from the live data lake: configured policies evaluated in Athena over the last 30 days of CUR.

Each policy is one bounded Athena query: per account, the affected resource count, exact amortized spend
and the 10 largest resources. Violations, impact, risks and guardrail drafts reuse the existing
governance pipeline. Nothing is enforced: drafts are review text only. Budget coverage and guardrail
targets use read-only AWS Budgets and Organizations calls when permitted, and report "unknown" otherwise.
"""
from __future__ import annotations

import json
import os
from concurrent.futures import ThreadPoolExecutor
from datetime import date, timedelta

from ..agent.govern import WINDOW_DAYS, GovernancePipeline, ImpactWorker, _totals
from ..agent.service_checks import utilization
from ..agent.volume_checks import billing_volume_checks
from ..ingest.governance import ORG_SCHEMA_VERSION, PolicySpec
from ..query.engine import _fmt_usd
from .athena import _literal

TOP_RESOURCES = 5
USAGE_TYPES = ("Usage", "SavingsPlanCoveredUsage")
GLOBAL_REGIONS = ("", "global")


def load_policies():
    path = os.environ.get("COSTLENS_GOVERNANCE_FILE", "")
    if not path or not os.path.exists(path):
        return None
    with open(path, encoding="utf-8") as handle:
        config = json.load(handle)
    specs = [PolicySpec.from_dict(p) for p in config.get("policies", [])]
    if len({s.id for s in specs}) != len(specs):
        raise ValueError("duplicate governance policy id")
    return {"policies": [{"id": s.id, "name": s.name, "kind": s.kind, "params": s.params, "enabled": True} for s in specs],
            "budget_coverage": bool(config.get("budget_coverage")), "organization": bool(config.get("organization"))}


class _Impact(ImpactWorker):
    """Billing-only impact. First-seen dates are not computed over the full CUR history in this view."""

    def _first_seen(self, account_id, resource_id):
        return None

    def _links(self):
        return {}

    def _simulate(self, violations, window):
        seen = {}
        for v in violations:
            if v["spend_nanos"] is None:
                continue
            for r in v["resources"]:
                seen[(v["account_id"], r["resource_id"])] = r
        total = sum(v["spend_nanos"] or 0 for v in violations if v["kind"] != "budget_coverage")
        touched = sum(v.get("affected_resources", v["resource_count"]) for v in violations if v["kind"] != "budget_coverage")
        summary = ("No billed usage in the last 30 days would have been touched by this rule." if not touched else
                   f"In the last 30 days this rule touches {touched} resource{'s' if touched != 1 else ''}, {_fmt_usd(total)} of spend. "
                   "A guardrail blocks new actions; resources that are already running would not be stopped.")
        return {"resources": touched, "spend_nanos": total, "spend_display": _fmt_usd(total), "new_in_window": None, "summary": summary}


class CloudGovernance(GovernancePipeline):
    def __init__(self, backend, config, budgets=None, organizations=None):
        super().__init__(None)
        self.backend, self.config = backend, config
        self.impact = _Impact(None, self.trace)
        self.budgets, self.organizations = budgets, organizations
        self.notes = []

    # ------------------------------------------------------------------ evidence
    def window(self):
        ref = date.fromisoformat(self.backend.scope.reference_date)
        coverage = self.backend.coverage((ref - timedelta(days=WINDOW_DAYS + 15)).isoformat(), ref.isoformat())
        days = [p["data_through"] for p in coverage["periods"] if p.get("data_through")]
        if not days:
            return None
        through = min(date.fromisoformat(max(days)), ref - timedelta(days=1))
        start, end = through - timedelta(days=WINDOW_DAYS - 1), through + timedelta(days=1)
        return {"start": start, "end": end, "notes": ["Billing finality is unknown for the most recent days."]}

    def _tag_missing(self, key):
        columns, _ = self.backend._describe("cur")
        bare = key.removeprefix("user:")
        variants = ["user:" + bare, "user_" + bare, bare]
        if columns.get("resource_tags", "string").startswith("map"):
            value = "coalesce(" + ", ".join(f"element_at(resource_tags, {_literal(v)})" for v in variants) + ", '')"
        else:
            paths = [_literal('$["' + v + '"]') for v in variants]
            value = "coalesce(" + ", ".join(f"json_extract_scalar(resource_tags, {p})" for p in paths) + ", '')"
        return f"trim({value}) = ''"

    def _violations_query(self, window, condition, extra_columns=""):
        b = self.backend
        from .model import CostQuery
        q = CostQuery.from_dict({"start": window["start"].isoformat(), "end": window["end"].isoformat(), "group_by": None})
        where, params = b._where(q)
        money = b._workflow_amortized()
        types = ",".join(_literal(t) for t in USAGE_TYPES)
        region_list = (", array_join(array_sort(array_distinct(flatten(array_agg(regions)))), ',') AS regions"
                       if extra_columns else "")
        region_select = "s.regions AS regions, " if extra_columns else ""
        sql = (f"WITH r AS (SELECT line_item_usage_account_id AS a, coalesce(line_item_resource_id, '') AS res, "
               f"SUM({b._nanos(money)}) AS t, count_if(({money}) IS NULL) AS bad, min(line_item_usage_type) AS ut{extra_columns} "
               f"FROM {b._table('cur')} WHERE {where} AND line_item_line_item_type IN ({types}) AND ({condition}) GROUP BY 1, 2), "
               f"s AS (SELECT a, count(*) AS n, SUM(t) AS total, SUM(bad) AS bad_total{region_list} FROM r GROUP BY a), "
               f"top AS (SELECT a, res, t, ut, row_number() OVER (PARTITION BY a ORDER BY t DESC, res) AS rn FROM r) "
               f"SELECT s.a AS account_id, CAST(s.n AS VARCHAR) AS resources, CAST(s.total AS VARCHAR) AS total, CAST(s.bad_total AS VARCHAR) AS bad, "
               f"{region_select}top.res AS resource_id, CAST(top.t AS VARCHAR) AS spend, top.ut AS usage_type "
               f"FROM s JOIN top ON s.a = top.a WHERE top.rn <= {TOP_RESOURCES} ORDER BY s.a, top.rn LIMIT {b.scope.max_rows}")
        rows, _ = b._execute("cur", sql, params)
        grouped = {}
        for row in rows:
            grouped.setdefault(row["account_id"], []).append(row)
        return grouped

    def _account_totals(self, window):
        b = self.backend
        from .model import CostQuery
        q = CostQuery.from_dict({"start": window["start"].isoformat(), "end": window["end"].isoformat(), "group_by": None})
        where, params = b._where(q)
        money = b._workflow_amortized()
        rows, _ = b._execute("cur", f"SELECT line_item_usage_account_id AS a, CAST(SUM({b._nanos(money)}) AS VARCHAR) AS t, "
                                    f"count_if(({money}) IS NULL) AS bad FROM {b._table('cur')} WHERE {where} GROUP BY 1", params)
        return {r["a"]: (int(r["t"] or 0), int(r["bad"] or 0) > 0) for r in rows}

    def _query(self, window, account, extra=None):
        return {"kind": "explore", "start": window["start"].isoformat(), "end": window["end"].isoformat(), "granularity": "daily",
                "group_by": "resource", "metric": "amortized", "top_n": 10, "chart": "stacked",
                "filters": {"account": [account], "line_item_type": list(USAGE_TYPES), **(extra or {})}}

    def _raws(self, policy, grouped, window, detail):
        found = []
        for account, rows in grouped.items():
            first = rows[0]
            extra = {"region": first["regions"].split(",")} if first.get("regions") else None
            found.append({"policy": policy, "account_id": account, "query": self._query(window, account, extra),
                          "total": int(first["total"] or 0), "unsupported": int(first["bad"] or 0) > 0,
                          "detail": detail(first), "affected_resources": int(first["resources"]),
                          "rows": [{"resource_id": r["resource_id"], "t": int(r["spend"] or 0), "tags": "{}", "usage_type": r["usage_type"]}
                                   for r in rows]})
        return found

    def _budget_gaps(self, policy, window, totals):
        response = self.budgets.describe_budgets(AccountId=self.backend.scope.account_id, MaxResults=100)
        covered, everything = set(), False
        for budget in response.get("Budgets", []):
            filters = budget.get("CostFilters") or {}
            expression = budget.get("FilterExpression")
            linked = filters.get("LinkedAccount") or ((expression or {}).get("Dimensions", {}).get("Values")
                                                      if (expression or {}).get("Dimensions", {}).get("Key") == "LINKED_ACCOUNT" else None)
            if linked:
                covered.update(linked)
            elif not filters and not expression:
                everything = True
        if everything:
            return []
        return [{"policy": policy, "account_id": a, "query": self._query(window, a), "total": t, "unsupported": bad,
                 "detail": "This account has no AWS Budget that covers all of its spend.", "affected_resources": 0, "rows": []}
                for a, (t, bad) in sorted(totals.items()) if a not in covered]

    def organization(self):
        org = self.organizations
        info = org.describe_organization()["Organization"]
        root = org.list_roots()["Roots"][0]["Id"]
        units, stack = [], [(root, None)]
        while stack:
            parent, _ = stack.pop()
            for page in org.get_paginator("list_organizational_units_for_parent").paginate(ParentId=parent):
                for ou in page["OrganizationalUnits"]:
                    accounts = [a["Id"] for p in org.get_paginator("list_accounts_for_parent").paginate(ParentId=ou["Id"]) for a in p["Accounts"]]
                    if accounts:
                        units.append({"id": ou["Id"], "name": ou["Name"][:80], "accounts": accounts})
                    stack.append((ou["Id"], ou["Name"]))
        scps = []
        for page in org.get_paginator("list_policies").paginate(Filter="SERVICE_CONTROL_POLICY"):
            for p in page["Policies"]:
                targets = [t["TargetId"] for tp in org.get_paginator("list_targets_for_policy").paginate(PolicyId=p["Id"]) for t in tp["Targets"]]
                scps.append({"name": p["Name"], "targets": ["root" if t == root else t for t in targets]})
        return {"schemaVersion": ORG_SCHEMA_VERSION, "managementAccount": info["MasterAccountId"],
                "organizationalUnits": units, "serviceControlPolicies": scps}

    # ------------------------------------------------------------------ run
    def evaluate(self, policies, window):
        jobs = {}
        with ThreadPoolExecutor(max_workers=4) as pool:
            for p in policies:
                if p["kind"] == "required_tag":
                    jobs[p["id"]] = pool.submit(self._violations_query, window, self._tag_missing(p["params"]["key"]))
                elif p["kind"] == "allowed_regions":
                    allowed = ",".join(_literal(r) for r in [*p["params"]["regions"], *GLOBAL_REGIONS])
                    jobs[p["id"]] = pool.submit(self._violations_query, window,
                                                f"coalesce(product_region_code, '') NOT IN ({allowed})",
                                                ", array_agg(DISTINCT product_region_code) AS regions")
                elif p["kind"] == "restricted_instance":
                    families = " OR ".join(f"line_item_usage_type LIKE {_literal('%BoxUsage:' + f + '.%')}" for f in p["params"]["families"])
                    accounts = ",".join(_literal(a) for a in p["params"]["accounts"])
                    jobs[p["id"]] = pool.submit(self._violations_query, window, f"({families}) AND line_item_usage_account_id IN ({accounts})")
                elif p["kind"] == "budget_coverage":
                    jobs[p["id"]] = pool.submit(self._account_totals, window)
            results = {pid: job.result() for pid, job in jobs.items()}
        found = {}
        for p in policies:
            kind, params = p["kind"], p["params"]
            if kind == "required_tag":
                found[p["id"]] = self._raws(p, results[p["id"]], window, lambda r, k=params["key"]: f"{r['resources']} billed resources without the tag {k}.")
            elif kind == "allowed_regions":
                found[p["id"]] = self._raws(p, results[p["id"]], window, lambda r: f"Usage in regions outside the list: {r['regions'].replace(',', ', ')}.")
            elif kind == "restricted_instance":
                found[p["id"]] = self._raws(p, results[p["id"]], window, lambda r: f"{r['resources']} resources use restricted instance families.")
            elif kind == "budget_coverage":
                if self.budgets is None:
                    found[p["id"]] = None
                    continue
                try:
                    found[p["id"]] = self._budget_gaps(p, window, results[p["id"]])
                except Exception as exc:  # noqa: BLE001 - e.g. AccessDenied: the result is unknown, never compliant
                    self.notes.append(f"Budget coverage is unknown: AWS Budgets could not be read ({type(exc).__name__}).")
                    found[p["id"]] = None
        return found

    def run(self):
        config = self.config or {"policies": []}  # service checks, volumes and workspace guardrails do not need a policy
        policies = [dict(p) for p in config["policies"]]
        window = self.window()
        if window is None:
            return {"state": "no_data", "reason": "No CUR data in the last 30 days.", "violations": [], "guardrails": [],
                    "policies": policies, "totals": _totals([], [])}
        org = None
        if config.get("organization") and self.organizations is not None:
            try:
                org = self.organization()
            except Exception as exc:  # noqa: BLE001 - guardrail drafts then say why they are blocked
                self.notes.append(f"Organization structure could not be read ({type(exc).__name__}); guardrail drafts are blocked.")
        names = {a: self.backend.scope.account_names.get(a, a) for a in self.backend.scope.accounts}
        ref = date.fromisoformat(self.backend.scope.reference_date)
        found = self.evaluate(policies, window)
        violations, guardrails = [], []
        for p in policies:
            raws = found.get(p["id"])
            if raws is None:
                p["result"] = "unknown"
                continue
            built = []
            for raw in raws:
                v = self._violation(raw, names, {}, {}, ref, window)
                v["affected_resources"] = raw["affected_resources"]
                v["resource_count"] = raw["affected_resources"]
                if raw["affected_resources"] > len(raw["rows"]):
                    v["limitations"].insert(0, f"The {len(raw['rows'])} largest of {raw['affected_resources']} affected resources are listed.")
                built.append(self.risk.call("assess_violation", v=v, window=window))
            p["result"] = "violations" if built else "compliant"
            p["violation_count"] = len(built)
            violations += built
            if config.get("organization"):
                impact = self.impact.call("simulate", violations=built, window=window)
                g = self.guardrails.call("draft", policy=p, impact=impact, org=org, names=names, state={})
                if g:
                    guardrails.append(self.risk.call("assess_guardrail", g=g, org=org))
        violations.sort(key=lambda v: (v["status"] != "open", v["kind"] == "budget_coverage", -(v["spend_nanos"] or 0), v["id"]))
        totals = _totals(violations, guardrails)
        last = (window["end"] - timedelta(days=1)).isoformat()
        try:
            volumes = self.billing_volumes(window)
        except Exception as exc:  # noqa: BLE001 - unavailable billing evidence must remain unknown
            volumes = None
            self.notes.append(f"EBS billing evidence could not be read ({type(exc).__name__}); volume guardrails are awaiting evidence.")
        try:
            checks = self.service_checks()
        except Exception as exc:  # noqa: BLE001 - one unreadable source must not hide the rest of the report
            checks = []
            self.notes.append(f"EC2 and S3 checks could not be read ({type(exc).__name__}); their result is unknown.")
        return {"state": "ok", "violations": violations, "guardrails": guardrails, "policies": policies, "totals": totals,
                "workers": self.trace, "organization_loaded": org is not None, "workflow_read_only": True,
                "window": {"start": window["start"].isoformat(), "end": last, "notes": window["notes"] + self.notes},
                "reference_date": ref.isoformat(), "source_snapshot_as_of": last,
                "registered_accounts": list(self.backend.scope.accounts), "accounts": names,
                "service_checks": checks, "volume_checks": volumes,
                "policy_origin": "Policies configured for this workspace and evaluated in Athena over the last 30 days of CUR." if policies
                else "No governance policies are set up yet, so no policy was checked.",
                "method": {"Evidence": "Amortized cost over the last 30 days of CUR, queried live in Athena.",
                           "Resources": f"Each violation counts every affected resource; the {TOP_RESOURCES} largest per account are listed.",
                           "Spend total": "The listed resources count once, even if they break several policies. Budget coverage is left out.",
                           "Impact": "An estimate from billing data. CUR does not show API calls, and guardrails do not stop running resources.",
                           "Changes": "Read-only. Drafts are review text; CostLens applies nothing in AWS."}}

    def billing_volumes(self, window):
        """Latest billed storage usage per EBS volume; CUR is billing evidence, not live inventory."""
        from .model import CostQuery
        b = self.backend
        query = CostQuery.from_dict({"start": window["start"].isoformat(), "end": window["end"].isoformat(), "group_by": None})
        where, params = b._where(query)
        sql = (
            f"WITH observations AS (SELECT line_item_usage_account_id AS account, "
            f"coalesce(product_region_code, '') AS region, line_item_resource_id AS volume_id, "
            f"date(line_item_usage_start_date) AS observed_at, line_item_usage_type AS usage_type, "
            f"max(date(line_item_usage_start_date)) OVER (PARTITION BY line_item_usage_account_id, "
            f"coalesce(product_region_code, ''), line_item_resource_id) AS latest "
            f"FROM {b._table('cur')} WHERE {where} AND line_item_product_code = 'AmazonEC2' "
            f"AND line_item_resource_id LIKE '%vol-%' AND line_item_usage_type LIKE '%EBS:VolumeUsage%' "
            f"AND line_item_line_item_type IN ('Usage', 'SavingsPlanCoveredUsage', 'DiscountedUsage')), "
            f"volumes AS (SELECT account, region, volume_id, observed_at, "
            f"array_join(array_sort(array_distinct(array_agg(usage_type))), '|') AS usage_types "
            f"FROM observations WHERE observed_at = latest GROUP BY account, region, volume_id, observed_at) "
            f"SELECT account, region, volume_id, CAST(observed_at AS VARCHAR) AS observed_at, usage_types, "
            f"CAST(count(*) OVER () AS VARCHAR) AS total_observed FROM volumes "
            f"ORDER BY account, region, volume_id LIMIT {b.scope.max_rows}"
        )
        data, _ = b._execute("cur", sql, params)
        rows = [dict(account=r["account"], region=r["region"], volume_id=r["volume_id"],
                     observed_at=r["observed_at"], usage_types=r["usage_types"].split("|")) for r in data]
        total = int(data[0]["total_observed"]) if data else 0
        return billing_volume_checks(rows, (window["end"] - timedelta(days=1)).isoformat(), total)

    def service_checks(self):
        rows = []
        b = self.backend
        if "compute-optimizer-ec2" in b.scope.tables:
            table = b._table("compute-optimizer-ec2")
            accounts = ",".join("?" for _ in b.scope.accounts)
            data, _ = b._execute("compute-optimizer-ec2",
                f"SELECT accountid, instancearn, utilizationmetrics_cpu_maximum AS cpu_max, utilizationmetrics_memory_maximum AS memory_max, "
                f"lookbackperiodindays AS lookback, lastrefreshtimestamp_utc AS refreshed FROM (SELECT *, \"$path\" AS p, "
                f"max(\"$path\") OVER (PARTITION BY accountid) AS latest FROM {table} WHERE regexp_like(accountid, '^[0-9]{{12}}$') "
                f"AND accountid IN ({accounts})) WHERE p = latest LIMIT {b.scope.max_rows}", list(map(_literal, b.scope.accounts)))
            for r in data:
                try:
                    lookback = int(float(r["lookback"] or 0))
                except ValueError:
                    lookback = 0
                refreshed = (r["refreshed"] or "")[:10]
                status, evidence = utilization({"last_refresh": refreshed or "1970-01-01", "lookback_days": lookback,
                                                "cpu_max": r["cpu_max"], "memory_max": r["memory_max"]},
                                               date.fromisoformat(refreshed) if refreshed else date.today())
                arn = r["instancearn"]
                rows.append({"service": "EC2", "account": r["accountid"], "region": arn.split(":")[3] if arn.count(":") > 4 else "",
                             "resource": arn.rsplit("/", 1)[-1], "rule": "Review EC2 with peak CPU and memory below 10%",
                             "status": status, "evidence": evidence})
        if "storage-lens" in b.scope.tables:
            metrics = b.storage_metrics()
            stale = len(metrics.get("warnings", [])) > 1
            for r in metrics.get("buckets", []):
                value = r.get("incomplete_multipart_bytes")
                status = "Unknown" if value in (None, "") else "Non-compliant" if int(value) >= 10 * 1024**3 else "Pass"
                detail = f"Storage Lens {r['report_date']}: {int(value) / 1024**3:.2f} GiB in incomplete uploads" if value not in (None, "") else "No metric"
                rows.append({"service": "S3", "account": r["account_id"], "region": r["region"], "resource": r["bucket_name"],
                             "rule": "Review incomplete multipart uploads at 10 GiB or more",
                             "status": status, "evidence": detail + (" (stale export)" if stale else "")})
        return rows
