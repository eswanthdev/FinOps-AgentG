"""Commitments console: the AWS Savings Plans and Reservations pages, from the same read-only AWS APIs.

Every Cost Explorer call goes through commitments.Commitments, so it is cached (24 hours by default) and counted
against the shared monthly call cap (each call costs USD 0.01). Nothing is purchased or changed. Amounts come
straight from Cost Explorer; CostLens only sums periods or groups and computes the matching percentage.
"""
from __future__ import annotations

import hashlib
import json
import re
import threading
import time
from datetime import date, datetime, timedelta, timezone
from decimal import ROUND_HALF_EVEN, Decimal, InvalidOperation

from . import commitments as ce

PERIODS = ("7d", "30d", "90d", "mtd", "last_month", "6m", "12m")
GRANULARITIES = ("DAILY", "MONTHLY")
TERMS = ("ONE_YEAR", "THREE_YEARS")
PAYMENTS = ("NO_UPFRONT", "PARTIAL_UPFRONT", "ALL_UPFRONT")
LOOKBACKS = ("SEVEN_DAYS", "THIRTY_DAYS", "SIXTY_DAYS")
SCOPES = ("PAYER", "LINKED")
SP_TYPES = ("COMPUTE_SP", "EC2_INSTANCE_SP", "SAGEMAKER_SP", "DATABASE_SP")
ANALYZER_PAGES = ("sp_analyze", "sp_analysis")  # Purchase Analyzer: start an analysis, and read where it stands
RI_KEYS = tuple(ce.RI_SERVICES)
SP_GROUPS = ("SERVICE", "INSTANCE_TYPE_FAMILY", "REGION")  # the only GroupBy keys GetSavingsPlansCoverage accepts
RI_GROUPS = ("INSTANCE_TYPE", "REGION", "LINKED_ACCOUNT", "PLATFORM", "DATABASE_ENGINE", "TENANCY")

PAGES = {
    "sp_overview": {},
    "sp_inventory": {"period": (PERIODS, "30d")},
    "sp_recs": {"plan_type": (SP_TYPES, "COMPUTE_SP"), "term": (TERMS, "ONE_YEAR"), "payment": (PAYMENTS, "NO_UPFRONT"),
                "lookback": (LOOKBACKS, "THIRTY_DAYS"), "scope": (SCOPES, "PAYER")},
    "sp_util": {"period": (PERIODS, "30d"), "granularity": (GRANULARITIES, "DAILY")},
    "sp_cov": {"period": (PERIODS, "30d"), "granularity": (GRANULARITIES, "DAILY"), "group_by": (SP_GROUPS, "SERVICE")},
    "ri_overview": {},
    "ri_inventory": {"period": (PERIODS, "30d")},
    "ri_util": {"period": (PERIODS, "30d"), "granularity": (GRANULARITIES, "DAILY"), "service": (("all",) + RI_KEYS, "all")},
    "ri_cov": {"period": (PERIODS, "30d"), "granularity": (GRANULARITIES, "DAILY"), "service": (RI_KEYS, "ec2"),
               "group_by": (RI_GROUPS, "INSTANCE_TYPE")},
    "ri_recs": {"service": (RI_KEYS, "ec2"), "term": (TERMS, "ONE_YEAR"), "payment": (PAYMENTS, "NO_UPFRONT"),
                "lookback": (LOOKBACKS, "THIRTY_DAYS"), "scope": (SCOPES, "PAYER"), "offering_class": (("STANDARD", "CONVERTIBLE"), "STANDARD")},
}
MAX_PAGES = 5
MAX_ROWS = 500
CUR_TTL_SECONDS = 3 * 3600
SOURCE = "AWS Cost Explorer"
_LOCK = threading.Lock()
_CENT = Decimal("0.01")


def validate(page, params):
    """Exact page and selector values only; anything else is rejected before any AWS call."""
    if not isinstance(page, str) or page not in PAGES:
        raise ValueError("page must be one of " + ", ".join(PAGES))
    if params is None:
        params = {}
    if not isinstance(params, dict):
        raise ValueError("params must be an object")
    spec = PAGES[page]
    unknown = set(params) - set(spec)
    if unknown:
        raise ValueError(f"unsupported selector for {page}: {sorted(unknown)[0]}")
    out = {}
    for key, (allowed, default) in spec.items():
        value = params.get(key, default)
        if value in (None, ""):
            value = default
        if key == "period" and isinstance(value, str) and ".." in value:
            own_dates(value)
        elif not isinstance(value, str) or value not in allowed:
            raise ValueError(f"{key} must be one of " + ", ".join(allowed))
        out[key] = value
    return out


def own_dates(value):
    """A first and a last day chosen by the person, written first..last. At most 395 days, the reach of Cost Explorer."""
    found = re.fullmatch(r"(\d{4}-\d{2}-\d{2})\.\.(\d{4}-\d{2}-\d{2})", value)
    try:
        first, last = (date.fromisoformat(found[1]), date.fromisoformat(found[2])) if found else (None, None)
    except ValueError:
        first = None
    if first is None or first > last or (last - first).days > 395:
        raise ValueError("Choose a first and a last date, at most 395 days apart.")
    return first, last


def period_for(preset, today):
    """Cost Explorer time period for a preset or for chosen dates; End is exclusive, as Cost Explorer expects."""
    if ".." in preset:
        first, last = own_dates(preset)
        end = min(last + timedelta(days=1), today)  # Cost Explorer has nothing for today or later
        if first >= end or (today - first).days > 395:
            raise ValueError("Choose dates in the last 13 months, up to yesterday.")
        return {"Start": first.isoformat(), "End": end.isoformat()}
    first = today.replace(day=1)
    if preset.endswith("d") and preset[:-1].isdigit():
        start = today - timedelta(days=int(preset[:-1]))
    elif preset == "mtd":
        start = first if first < today else (first - timedelta(days=1)).replace(day=1)
    elif preset == "last_month":
        start, today = (first - timedelta(days=1)).replace(day=1), first
    else:
        months = {"6m": 5, "12m": 11}[preset]
        start = first
        for _ in range(months):
            start = (start - timedelta(days=1)).replace(day=1)
    return {"Start": start.isoformat(), "End": today.isoformat()}


def _d(value):
    if value in (None, ""):
        return None
    try:
        return Decimal(str(value))
    except (InvalidOperation, ValueError):
        return None


def _usd(value):
    d = value if isinstance(value, Decimal) else _d(value)
    return None if d is None else float(d.quantize(_CENT, rounding=ROUND_HALF_EVEN))


def _num(value, places="0.01"):
    d = value if isinstance(value, Decimal) else _d(value)
    return None if d is None else float(d.quantize(Decimal(places), rounding=ROUND_HALF_EVEN))


def _ratio(part, whole):
    return _num(part / whole * 100) if part is not None and whole else None


def _sum(values):
    values = [v for v in values if v is not None]
    return sum(values, Decimal(0)) if values else None


class Console:
    def __init__(self, cost_explorer, store, *, savings_plans=None, cur=None, monthly_usd=10.0, ttl_hours=24, today=None, now=None):
        self.c = ce.Commitments(cost_explorer, store, monthly_usd=monthly_usd, ttl_hours=ttl_hours)
        self.sp_api, self.cur, self.store, self.ttl = savings_plans, cur, store, ttl_hours * 3600
        self.now = now or datetime.now(timezone.utc)
        self.today = today or self.now.date()
        self.apis = []
        self.fetched = []

    # ------------------------------------------------------------------ cached calls
    def _get(self, label, operation, **kwargs):
        digest = hashlib.sha256(json.dumps([operation, kwargs], sort_keys=True).encode()).hexdigest()[:16]
        value, fetched = self.c._safe(f"console-{label}-{digest}", operation, **kwargs)
        name = "".join(p.capitalize() for p in operation.split("_"))
        if name not in self.apis:
            self.apis.append(name)
        if fetched:
            self.fetched.append(fetched)
        return value

    def _paged(self, label, operation, token_in, token_out, items, **kwargs):
        """Follow Cost Explorer pagination for at most MAX_PAGES calls; each page is one billed, cached call.

        Returns the collected items, whether more pages were left, and the first page (for totals and metadata)."""
        rows, token, first = [], None, None
        for index in range(MAX_PAGES):
            value = self._get(f"{label}-p{index}", operation, **kwargs, **({token_in: token} if token else {}))
            if not value:
                break
            first = first if first is not None else value
            rows.extend(_dig(value, items) or [])
            token = value.get(token_out)
            if not token:
                break
        return rows, bool(token), first

    def _describe_savings_plans(self):
        """DescribeSavingsPlans is free; cached like the rest. Without permission the inventory uses Cost Explorer only."""
        if self.sp_api is None:
            return None
        key = "console-describe-savings-plans.json"
        cached = self.store.get(key)
        if cached and time.time() - cached.get("_fetched_epoch", 0) < self.ttl:
            if cached.get("error"):
                self.c.notes.append(cached["error"])
            return cached.get("value")
        value, error = [], None
        try:
            token = None
            for _ in range(MAX_PAGES):
                page = self.sp_api.describe_savings_plans(maxResults=100, **({"nextToken": token} if token else {}))
                value.extend(page.get("savingsPlans") or [])
                token = page.get("nextToken")
                if not token:
                    break
        except Exception as exc:  # noqa: BLE001 - queued and retired plans are then not listed
            code = (getattr(exc, "response", None) or {}).get("Error", {}).get("Code", type(exc).__name__)
            value, error = None, (f"DescribeSavingsPlans: {code}. Queued and retired plans are not listed; "
                                  "grant savingsplans:DescribeSavingsPlans to include them.")
            self.c.notes.append(error)
        self.store.put(key, {"value": value, "error": error, "_fetched_epoch": time.time()})
        return value

    def _cur_plans(self, tp):
        """Savings Plans billed in CUR (recurring or upfront fee rows) from the period start to this month.

        CUR has a plan from its first billed hour, while Cost Explorer utilization lags one to two days."""
        if self.cur is None:
            return []
        first, last = tp["Start"][:7], self.today.isoformat()[:7]
        key = f"console-cur-savings-plans-{first}-{last}.json"
        cached = self.store.get(key)
        if cached and time.time() - cached.get("_fetched_epoch", 0) < CUR_TTL_SECONDS:
            rows = cached["rows"]
        else:
            try:
                rows = self._query_cur_plans(first, last)
            except Exception as exc:  # noqa: BLE001 - Cost Explorer data is still shown
                self.c.notes.append(f"CUR Savings Plans lookup failed ({type(exc).__name__}); plans newer than Cost Explorer data may be missing.")
                return []
            self.store.put(key, {"rows": rows, "_fetched_epoch": time.time()})
        if "CUR" not in self.apis:
            self.apis.append("CUR")
        names = getattr(self.cur.scope, "account_names", None) or {}
        plans = []
        for r in rows:
            start, end = r.get("start"), r.get("end_time")
            plans.append({"arn": r["arn"], "id": r["arn"].rsplit("/", 1)[-1], "account_id": r.get("account_id"),
                          "account_name": names.get(r.get("account_id")), "type": _sp_type(r.get("type")), "region": r.get("region") or "Any",
                          "instance_family": r.get("family") or None, "term": r.get("term"), "payment_option": r.get("payment"),
                          "start": start, "end": end, "status": _plan_status(start, end, self.now),
                          "hourly_commitment_usd": _num(r.get("hourly_commitment") or r.get("recurring_fee"), "0.001"),
                          "upfront_fee_usd": _usd(r.get("upfront_fee")) if r.get("upfront_fee") is not None else (0.0 if (r.get("payment") or "").lower() == "no upfront" else None),
                          "recurring_hourly_fee_usd": _num(r.get("recurring_fee"), "0.001"),
                          **_sp_util({}), "source": "CUR"})
        return plans

    def _query_cur_plans(self, first, last):
        from .athena import _literal
        columns = self.cur._describe("cur")[0]
        optional = {"start": "savings_plan_start_time", "end_time": "savings_plan_end_time", "term": "savings_plan_purchase_term",
                    "type": "savings_plan_offering_type", "payment": "savings_plan_payment_option", "region": "savings_plan_region",
                    "family": "savings_plan_instance_type_family"}
        fields = [f"max(CAST({col} AS VARCHAR)) AS {alias}" if col in columns else f"CAST(NULL AS VARCHAR) AS {alias}" for alias, col in optional.items()]
        commitment = ("CAST(max(CASE WHEN line_item_line_item_type = 'SavingsPlanRecurringFee' THEN savings_plan_total_commitment_to_date END) AS VARCHAR)"
                      if "savings_plan_total_commitment_to_date" in columns else "CAST(NULL AS VARCHAR)")
        accounts = self.cur.scope.accounts
        sql = (f"SELECT savings_plan_savings_plan_a_r_n AS arn, max(line_item_usage_account_id) AS account_id, {', '.join(fields)}, "
               f"{commitment} AS hourly_commitment, "
               "CAST(max(CASE WHEN line_item_line_item_type = 'SavingsPlanRecurringFee' THEN line_item_unblended_cost END) AS VARCHAR) AS recurring_fee, "
               "CAST(max(CASE WHEN line_item_line_item_type = 'SavingsPlanUpfrontFee' THEN line_item_unblended_cost END) AS VARCHAR) AS upfront_fee "
               f"FROM {self.cur._table('cur')} WHERE billing_period BETWEEN ? AND ? "
               "AND line_item_line_item_type IN ('SavingsPlanRecurringFee', 'SavingsPlanUpfrontFee') "
               "AND coalesce(savings_plan_savings_plan_a_r_n, '') <> '' "
               f"AND line_item_usage_account_id IN ({','.join('?' for _ in accounts)}) GROUP BY 1 LIMIT {MAX_ROWS}")
        rows, _ = self.cur._execute("cur", sql, [_literal(first), _literal(last), *map(_literal, accounts)])
        return rows

    def _plans(self, tp, describe=False):
        """Cost Explorer plans with utilization, plus CUR plans Cost Explorer does not list yet and, if permitted, DescribeSavingsPlans."""
        plans = self._sp_plans(tp)
        known = {p["arn"] for p in plans}
        for p in self._cur_plans(tp):
            if p["arn"] in known or (p.get("end") and p["end"][:10] < tp["Start"]):
                continue
            p["note"] = "Billed in CUR; Cost Explorer has no utilization for this plan yet (usually 1-2 days after purchase)."
            plans.append(p)
            known.add(p["arn"])
        if describe:
            for d in self._describe_savings_plans() or []:
                if d.get("savingsPlanArn") in known:
                    continue
                plans.append({"arn": d.get("savingsPlanArn"), "id": d.get("savingsPlanId"), "account_id": d.get("savingsPlanArn", "::::").split(":")[4],
                              "account_name": None, "type": _sp_type(d.get("savingsPlanType")), "region": d.get("region") or "Any",
                              "instance_family": d.get("ec2InstanceFamily") or None, "term": _term_seconds(d.get("termDurationInSeconds")),
                              "payment_option": d.get("paymentOption"), "start": d.get("start"), "end": d.get("end"),
                              "status": (d.get("state") or "").replace("-", " ").capitalize(),
                              "hourly_commitment_usd": _num(d.get("commitment"), "0.001"), "upfront_fee_usd": _usd(d.get("upfrontPaymentAmount")),
                              "recurring_hourly_fee_usd": _num(d.get("recurringPaymentAmount"), "0.001"), **_sp_util({}), "source": "DescribeSavingsPlans"})
        for p in plans:
            p["days_remaining"] = _days_until(p.get("end"), self.today)
        plans.sort(key=lambda p: ((p.get("status") or "").lower() != "active", p.get("end") or ""))
        return plans

    # ------------------------------------------------------------------ pages
    def page(self, name, params=None):
        selected = validate(name, params)
        with _LOCK:
            body = getattr(self, name)(**selected)
        budget = self.c.budget
        return {"page": name, "params": selected, **body, "source": SOURCE, "apis": self.apis,
                "fetched": min(self.fetched) if self.fetched else None, "notes": list(dict.fromkeys(self.c.notes)),
                "cost_explorer": {"calls_this_month": budget.calls, "monthly_call_cap": budget.max_calls,
                                  "monthly_cap_usd": round(budget.max_calls * ce.CALL_PRICE_USD, 2), "cache_hours": self.ttl // 3600},
                "read_only": True}

    # Purchase Analyzer ----------------------------------------------------------------------------------------------
    def _answer(self, page, body):
        budget = self.c.budget
        return {"page": page, **body, "source": SOURCE, "notes": list(dict.fromkeys(self.c.notes)), "read_only": True,
                "cost_explorer": {"calls_this_month": budget.calls, "monthly_call_cap": budget.max_calls, "monthly_cap_usd": round(budget.max_calls * ce.CALL_PRICE_USD, 2)}}

    def analyze(self, raw, accounts=()):
        """Asks AWS to analyse one planned Savings Plan. The same choices on the same day are asked once and reuse the analysis."""
        from . import purchase_analyzer as analyzer
        valid = analyzer.check(raw, self.today)
        if valid["scope"] == "LINKED" and valid["account_id"] not in accounts:
            raise PermissionError("requested account is outside this workspace")
        digest, started, refused = hashlib.sha256(json.dumps(valid, sort_keys=True).encode()).hexdigest()[:16], None, ""
        with _LOCK:
            for timed in (True, False):  # the look-back period as times, and as days where AWS asks for days
                try:
                    started, _ = self.c._call(f"console-sp-analyze-{digest}", "start_commitment_purchase_analysis", CommitmentPurchaseAnalysisConfiguration=analyzer.configuration(valid, timed))
                except ce.BudgetReached:
                    raise
                except Exception as exc:  # noqa: BLE001 - AWS says why it refused; the person sees that
                    error = (getattr(exc, "response", None) or {}).get("Error", {})
                    refused = f"{error.get('Code') or type(exc).__name__}: {str(error.get('Message') or exc)[:300]}"
                    if error.get("Code") != "ValidationException":
                        break
                    continue
                break
        if not started:
            raise ValueError("AWS did not start the analysis. " + (refused or "The monthly limit of Cost Explorer requests is reached."))
        return self._answer("sp_analyze", {"analysis_id": started.get("AnalysisId"), "started": started.get("AnalysisStartedTime"),
                                           "estimated_completion": started.get("EstimatedCompletionTime"), "params": valid})

    def analysis(self, analysis_id):
        """Where an analysis stands. A finished one is kept, so it is read from AWS once."""
        from . import purchase_analyzer as analyzer
        if not isinstance(analysis_id, str) or not analyzer.ANALYSIS_ID.fullmatch(analysis_id):
            raise ValueError("unknown analysis")
        kept = self.store.get(f"sp-analysis-{analysis_id}.json")
        if kept:
            return self._answer("sp_analysis", kept["value"])
        with _LOCK:
            self.c.budget.spend()
            response = self.c.ce.get_commitment_purchase_analysis(AnalysisId=analysis_id)
        made = analyzer.shape(response)
        if made["status"] in ("SUCCEEDED", "FAILED"):
            self.store.put(f"sp-analysis-{analysis_id}.json", {"value": made})
        return self._answer("sp_analysis", made)

    # Savings Plans --------------------------------------------------------------------------------------------------
    def sp_overview(self):
        months = period_for("6m", self.today)
        util = self._get("sp-util-monthly", "get_savings_plans_utilization", TimePeriod=months, Granularity="MONTHLY") or {}
        cov = self._get("sp-cov-monthly", "get_savings_plans_coverage", TimePeriod=months, Granularity="MONTHLY") or {}
        coverage = {}
        for row in cov.get("SavingsPlansCoverages") or []:
            start = row["TimePeriod"]["Start"]
            c = coverage.setdefault(start, [Decimal(0), Decimal(0)])
            c[0] += _d(row["Coverage"].get("SpendCoveredBySavingsPlans")) or 0
            c[1] += _d(row["Coverage"].get("OnDemandCost")) or 0
        trend = []
        for row in util.get("SavingsPlansUtilizationsByTime") or []:
            start = row["TimePeriod"]["Start"]
            covered, on_demand = coverage.get(start, (None, None))
            trend.append({"start": start, "end": row["TimePeriod"]["End"], **_sp_util(row),
                          "covered_spend_usd": _usd(covered), "on_demand_spend_usd": _usd(on_demand),
                          "coverage_pct": _ratio(covered, (covered or 0) + (on_demand or 0)) if covered is not None else None})
        this_month = self.today.replace(day=1).isoformat()
        current = next((t for t in trend if t["start"] == this_month), None)
        previous = next((t for t in reversed(trend) if t["start"] < this_month), None)
        plans = self._plans(period_for("30d", self.today))
        active = [p for p in plans if (p.get("status") or "").lower() == "active"]
        return {"period": months, "month_to_date": current, "last_month": previous, "trend": trend,
                "total": _sp_util({"Utilization": (util.get("Total") or {}).get("Utilization"), "Savings": (util.get("Total") or {}).get("Savings"),
                                   "AmortizedCommitment": (util.get("Total") or {}).get("AmortizedCommitment")}) if util.get("Total") else None,
                "active_plans": len(active),
                "active_hourly_commitment_usd": _num(_sum(_d(p.get("hourly_commitment_usd")) for p in active), "0.001"),
                "next_expiry": min((p["end"] for p in active if p.get("end")), default=None)}

    def sp_inventory(self, period):
        tp = period_for(period, self.today)
        plans = self._plans(tp, describe=True)
        return {"period": tp, "plans": plans[:MAX_ROWS], "truncated": len(plans) > MAX_ROWS,
                "totals": {"plans": len(plans), "active": sum(1 for p in plans if (p.get("status") or "").lower() == "active"),
                           "hourly_commitment_usd": _num(_sum(_d(p.get("hourly_commitment_usd")) for p in plans
                                                              if (p.get("status") or "").lower() == "active"), "0.001")}}

    def _sp_plans(self, tp):
        rows, truncated, _ = self._paged("sp-util-details", "get_savings_plans_utilization_details", "NextToken", "NextToken",
                                         "SavingsPlansUtilizationDetails", TimePeriod=tp, MaxResults=100)
        if truncated:
            self.c.notes.append(f"Only the first {MAX_PAGES} pages of Savings Plans are listed.")
        plans = []
        for row in rows:
            a = row.get("Attributes") or {}
            arn = row.get("SavingsPlanArn") or a.get("SavingsPlanARN")
            plans.append({"arn": arn, "id": (arn or "").rsplit("/", 1)[-1], "account_id": a.get("AccountId"), "account_name": a.get("AccountName"),
                          "type": _sp_type(a.get("SavingsPlansType")), "region": a.get("Region") or "Any",
                          "instance_family": a.get("InstanceFamily") or None, "term": a.get("PurchaseTerm"), "payment_option": a.get("PaymentOption"),
                          "start": a.get("StartDateTime"), "end": a.get("EndDateTime"), "status": a.get("Status"),
                          "hourly_commitment_usd": _num(a.get("HourlyCommitment"), "0.001"), "upfront_fee_usd": _usd(a.get("UpfrontFee")),
                          "recurring_hourly_fee_usd": _num(a.get("RecurringHourlyFee"), "0.001"), **_sp_util(row), "source": "GetSavingsPlansUtilizationDetails"})
        return plans

    def sp_recs(self, plan_type, term, payment, lookback, scope):
        details, more, first = self._paged("sp-rec", "get_savings_plans_purchase_recommendation", "NextPageToken", "NextPageToken",
                                           "SavingsPlansPurchaseRecommendation.SavingsPlansPurchaseRecommendationDetails",
                                           SavingsPlansType=plan_type, TermInYears=term, PaymentOption=payment,
                                           LookbackPeriodInDays=lookback, AccountScope=scope, PageSize=100)
        body = ((first or {}).get("SavingsPlansPurchaseRecommendation") or {})
        s = body.get("SavingsPlansPurchaseRecommendationSummary") or {}
        meta = (first or {}).get("Metadata") or {}
        hourly = _d(s.get("HourlyCommitmentToPurchase"))
        rows = [{"account_id": d.get("AccountId"), "instance_family": (d.get("SavingsPlansDetails") or {}).get("InstanceFamily") or None,
                 "region": (d.get("SavingsPlansDetails") or {}).get("Region") or None,
                 "offering_id": (d.get("SavingsPlansDetails") or {}).get("OfferingId"),
                 "hourly_commitment_usd": _num(d.get("HourlyCommitmentToPurchase"), "0.001"), "upfront_cost_usd": _usd(d.get("UpfrontCost")),
                 "estimated_monthly_savings_usd": _usd(d.get("EstimatedMonthlySavingsAmount")),
                 "estimated_savings_pct": _num(d.get("EstimatedSavingsPercentage")), "estimated_roi_pct": _num(d.get("EstimatedROI")),
                 "estimated_utilization_pct": _num(d.get("EstimatedAverageUtilization")),
                 "estimated_sp_cost_usd": _usd(d.get("EstimatedSPCost")), "estimated_on_demand_cost_usd": _usd(d.get("EstimatedOnDemandCost")),
                 "current_average_hourly_on_demand_usd": _num(d.get("CurrentAverageHourlyOnDemandSpend"), "0.001"),
                 "current_minimum_hourly_on_demand_usd": _num(d.get("CurrentMinimumHourlyOnDemandSpend"), "0.001"),
                 "current_maximum_hourly_on_demand_usd": _num(d.get("CurrentMaximumHourlyOnDemandSpend"), "0.001")} for d in details]
        rows.sort(key=lambda r: -(r["estimated_monthly_savings_usd"] or 0))
        return {"summary": {"hourly_commitment_usd": _num(hourly, "0.001"),
                            "monthly_commitment_usd": _usd(hourly * 730) if hourly is not None else None,
                            "estimated_monthly_savings_usd": _usd(s.get("EstimatedMonthlySavingsAmount")),
                            "estimated_savings_pct": _num(s.get("EstimatedSavingsPercentage")), "estimated_roi_pct": _num(s.get("EstimatedROI")),
                            "current_on_demand_spend_usd": _usd(s.get("CurrentOnDemandSpend")),
                            "estimated_total_cost_usd": _usd(s.get("EstimatedTotalCost")),
                            "estimated_on_demand_cost_with_current_commitment_usd": _usd(s.get("EstimatedOnDemandCostWithCurrentCommitment")),
                            "upfront_cost_usd": _usd(_sum(_d(d.get("UpfrontCost")) for d in details)),
                            "recommendation_count": len(rows)} if s else None,
                "generated": meta.get("GenerationTimestamp"), "recommendation_id": meta.get("RecommendationId"),
                "recommendations": rows[:MAX_ROWS], "truncated": len(rows) > MAX_ROWS or more}

    def sp_util(self, period, granularity):
        tp = period_for(period, self.today)
        util = self._get("sp-util", "get_savings_plans_utilization", TimePeriod=tp, Granularity=granularity) or {}
        series = [{"start": r["TimePeriod"]["Start"], "end": r["TimePeriod"]["End"], **_sp_util(r)} for r in util.get("SavingsPlansUtilizationsByTime") or []]
        total = util.get("Total")
        return {"period": tp, "series": series, "total": _sp_util(total) if total else None, "plans": self._sp_plans(tp)}

    def sp_cov(self, period, granularity, group_by):
        tp = period_for(period, self.today)
        series_rows, _, _ = self._paged("sp-cov-series", "get_savings_plans_coverage", "NextToken", "NextToken", "SavingsPlansCoverages",
                                        TimePeriod=tp, Granularity=granularity, MaxResults=500)
        grouped, truncated, _ = self._paged("sp-cov-group", "get_savings_plans_coverage", "NextToken", "NextToken", "SavingsPlansCoverages",
                                            TimePeriod=tp, Granularity="MONTHLY", GroupBy=[{"Type": "DIMENSION", "Key": group_by}], MaxResults=500)
        series = {}
        for r in series_rows:
            s = series.setdefault(r["TimePeriod"]["Start"], {"start": r["TimePeriod"]["Start"], "end": r["TimePeriod"]["End"], "covered": Decimal(0), "on_demand": Decimal(0)})
            s["covered"] += _d(r["Coverage"].get("SpendCoveredBySavingsPlans")) or 0
            s["on_demand"] += _d(r["Coverage"].get("OnDemandCost")) or 0
        groups = {}
        for r in grouped:
            label = _group_label(r.get("Attributes") or {}, group_by)
            g = groups.setdefault(label, [Decimal(0), Decimal(0)])
            g[0] += _d(r["Coverage"].get("SpendCoveredBySavingsPlans")) or 0
            g[1] += _d(r["Coverage"].get("OnDemandCost")) or 0
        rows = [{"group": k, "covered_spend_usd": _usd(c), "on_demand_spend_usd": _usd(o), "total_spend_usd": _usd(c + o),
                 "coverage_pct": _ratio(c, c + o)} for k, (c, o) in groups.items()]
        rows.sort(key=lambda r: -(r["total_spend_usd"] or 0))
        covered = _sum(s["covered"] for s in series.values())
        on_demand = _sum(s["on_demand"] for s in series.values())
        return {"period": tp, "series": [{"start": s["start"], "end": s["end"], "covered_spend_usd": _usd(s["covered"]),
                                          "on_demand_spend_usd": _usd(s["on_demand"]), "coverage_pct": _ratio(s["covered"], s["covered"] + s["on_demand"])}
                                         for s in sorted(series.values(), key=lambda s: s["start"])],
                "total": {"covered_spend_usd": _usd(covered), "on_demand_spend_usd": _usd(on_demand),
                          "coverage_pct": _ratio(covered, (covered or 0) + (on_demand or 0)) if covered is not None else None},
                "groups": rows[:MAX_ROWS], "truncated": truncated or len(rows) > MAX_ROWS}

    # Reservations ---------------------------------------------------------------------------------------------------
    def ri_overview(self):
        months = period_for("6m", self.today)
        util = self._get("ri-util-monthly", "get_reservation_utilization", TimePeriod=months, Granularity="MONTHLY") or {}
        cov = self._get("ri-cov-monthly", "get_reservation_coverage", TimePeriod=months, Granularity="MONTHLY", Metrics=["Hour", "Cost"]) or {}
        coverage = {r["TimePeriod"]["Start"]: (r["TimePeriod"]["End"], _ri_cov((r.get("Total") or {}))) for r in cov.get("CoveragesByTime") or []}
        utilization = {r["TimePeriod"]["Start"]: (r["TimePeriod"]["End"], _ri_util(r.get("Total") or {})) for r in util.get("UtilizationsByTime") or []}
        trend = [{"start": start, "end": (utilization.get(start) or coverage.get(start))[0],
                  **(utilization[start][1] if start in utilization else _ri_util({})), **(coverage[start][1] if start in coverage else {})}
                 for start in sorted(set(coverage) | set(utilization))]
        this_month = self.today.replace(day=1).isoformat()
        cov_total = cov.get("Total")
        return {"period": months, "trend": trend, "month_to_date": next((t for t in trend if t["start"] == this_month), None),
                "last_month": next((t for t in reversed(trend) if t["start"] < this_month), None),
                "total": {**_ri_util(util.get("Total") or {}), **(_ri_cov(cov_total) if cov_total else {})} if util.get("Total") or cov_total else None}

    def _reservations(self, tp, service="all"):
        kwargs = {"TimePeriod": tp, "GroupBy": [{"Type": "DIMENSION", "Key": "SUBSCRIPTION_ID"}]}
        if service != "all":
            kwargs["Filter"] = {"Dimensions": {"Key": "SERVICE", "Values": [ce.RI_SERVICES[service]]}}
        rows, truncated, _ = self._paged(f"ri-subscriptions-{service}", "get_reservation_utilization", "NextPageToken", "NextPageToken",
                                         "UtilizationsByTime", **kwargs)
        out = []
        for period in rows:
            for g in period.get("Groups") or []:
                a = g.get("Attributes") or {}
                out.append({"subscription_id": g.get("Value"), "lease_id": a.get("leaseId"), "account_id": a.get("accountId"),
                            "account_name": a.get("accountName"), "service": a.get("service") or _ri_service_from(a),
                            "instance_type": a.get("instanceType"), "region": a.get("region"), "availability_zone": a.get("availabilityZone"),
                            "platform": a.get("platform"), "tenancy": a.get("tenancy"), "scope": a.get("scope"),
                            "offering_type": a.get("subscriptionType"), "count": _num(a.get("numberOfInstances"), "1"),
                            "start": a.get("startDateTime"), "end": a.get("endDateTime"), "status": a.get("subscriptionStatus"),
                            "days_remaining": _days_until(a.get("endDateTime"), self.today), **_ri_util(g.get("Utilization") or {})})
        if truncated:
            self.c.notes.append(f"Only the first {MAX_PAGES} pages of reservations are listed.")
        out.sort(key=lambda r: ((r.get("status") or "").lower() != "active", r.get("end") or ""))
        return out

    def ri_inventory(self, period):
        tp = period_for(period, self.today)
        rows = self._reservations(tp)
        return {"period": tp, "reservations": rows[:MAX_ROWS], "truncated": len(rows) > MAX_ROWS,
                "totals": {"reservations": len(rows), "active": sum(1 for r in rows if (r.get("status") or "").lower() == "active"),
                           "instances": _num(_sum(_d(r.get("count")) for r in rows), "1")}}

    def ri_util(self, period, granularity, service):
        tp = period_for(period, self.today)
        kwargs = {"TimePeriod": tp, "Granularity": granularity}
        if service != "all":
            kwargs["Filter"] = {"Dimensions": {"Key": "SERVICE", "Values": [ce.RI_SERVICES[service]]}}
        util = self._get(f"ri-util-{service}", "get_reservation_utilization", **kwargs) or {}
        series = [{"start": r["TimePeriod"]["Start"], "end": r["TimePeriod"]["End"], **_ri_util(r.get("Total") or {})}
                  for r in util.get("UtilizationsByTime") or []]
        return {"period": tp, "series": series, "total": _ri_util(util["Total"]) if util.get("Total") else None,
                "reservations": self._reservations(tp, service)[:MAX_ROWS]}

    def ri_cov(self, period, granularity, service, group_by):
        tp = period_for(period, self.today)
        flt = {"Dimensions": {"Key": "SERVICE", "Values": [ce.RI_SERVICES[service]]}}
        series_rows, _, first = self._paged(f"ri-cov-series-{service}", "get_reservation_coverage", "NextPageToken", "NextPageToken",
                                            "CoveragesByTime", TimePeriod=tp, Granularity=granularity, Metrics=["Hour", "Cost"], Filter=flt)
        # Cost Explorer rejects Granularity together with GroupBy here: one period for the whole range.
        grouped, truncated, _ = self._paged(f"ri-cov-group-{service}", "get_reservation_coverage", "NextPageToken", "NextPageToken",
                                            "CoveragesByTime", TimePeriod=tp, Metrics=["Hour", "Cost"], Filter=flt,
                                            GroupBy=[{"Type": "DIMENSION", "Key": group_by}])
        groups = {}
        for period_row in grouped:
            for g in period_row.get("Groups") or []:
                label = _group_label(g.get("Attributes") or {}, group_by)
                acc = groups.setdefault(label, {"reserved": Decimal(0), "on_demand": Decimal(0), "cost": Decimal(0)})
                hours = (g.get("Coverage") or {}).get("CoverageHours") or {}
                acc["reserved"] += _d(hours.get("ReservedHours")) or 0
                acc["on_demand"] += _d(hours.get("OnDemandHours")) or 0
                acc["cost"] += _d(((g.get("Coverage") or {}).get("CoverageCost") or {}).get("OnDemandCost")) or 0
        rows = [{"group": k, "reserved_hours": _num(v["reserved"]), "on_demand_hours": _num(v["on_demand"]),
                 "total_running_hours": _num(v["reserved"] + v["on_demand"]), "coverage_pct": _ratio(v["reserved"], v["reserved"] + v["on_demand"]),
                 "on_demand_cost_usd": _usd(v["cost"])} for k, v in groups.items()]
        rows.sort(key=lambda r: -(r["on_demand_cost_usd"] or 0))
        total = (first or {}).get("Total")
        return {"period": tp, "series": [{"start": r["TimePeriod"]["Start"], "end": r["TimePeriod"]["End"], **_ri_cov(r.get("Total") or {})}
                                         for r in series_rows],
                "total": _ri_cov(total) if total else None, "groups": rows[:MAX_ROWS], "truncated": truncated or len(rows) > MAX_ROWS}

    def ri_recs(self, service, term, payment, lookback, scope, offering_class):
        kwargs = {"Service": ce.RI_SERVICES[service], "TermInYears": term, "PaymentOption": payment, "LookbackPeriodInDays": lookback,
                  "AccountScope": scope, "PageSize": 100}
        if service == "ec2":
            kwargs["ServiceSpecification"] = {"EC2Specification": {"OfferingClass": offering_class}}
        recs, truncated, first = self._paged(f"ri-rec-{service}", "get_reservation_purchase_recommendation", "NextPageToken", "NextPageToken",
                                             "Recommendations", **kwargs)
        rows, summary = [], {}
        for r in recs:
            summary = r.get("RecommendationSummary") or summary
            for d in r.get("RecommendationDetails") or []:
                info = next(iter((d.get("InstanceDetails") or {}).values()), {}) or {}
                rows.append({"account_id": d.get("AccountId"), "family": info.get("Family"),
                             "instance_type": info.get("InstanceType") or info.get("NodeType") or info.get("InstanceClass"),
                             "region": info.get("Region"), "platform": info.get("Platform") or info.get("DatabaseEngine") or info.get("ProductDescription"),
                             "deployment": info.get("DeploymentOption") or info.get("Tenancy"), "size_flexible": info.get("SizeFlexEligible"),
                             "quantity": _num(d.get("RecommendedNumberOfInstancesToPurchase")),
                             "normalized_units": _num(d.get("RecommendedNormalizedUnitsToPurchase")),
                             "average_instances_per_hour": _num(d.get("AverageNumberOfInstancesUsedPerHour")),
                             "minimum_instances_per_hour": _num(d.get("MinimumNumberOfInstancesUsedPerHour")),
                             "maximum_instances_per_hour": _num(d.get("MaximumNumberOfInstancesUsedPerHour")),
                             "average_utilization_pct": _num(d.get("AverageUtilization")),
                             "break_even_months": _num(d.get("EstimatedBreakEvenInMonths"), "0.1"),
                             "upfront_cost_usd": _usd(d.get("UpfrontCost")), "recurring_monthly_cost_usd": _usd(d.get("RecurringStandardMonthlyCost")),
                             "estimated_monthly_on_demand_cost_usd": _usd(d.get("EstimatedMonthlyOnDemandCost")),
                             "estimated_monthly_savings_usd": _usd(d.get("EstimatedMonthlySavingsAmount")),
                             "estimated_savings_pct": _num(d.get("EstimatedMonthlySavingsPercentage"))})
        rows.sort(key=lambda r: -(r["estimated_monthly_savings_usd"] or 0))
        meta = (first or {}).get("Metadata") or {}
        return {"summary": {"estimated_monthly_savings_usd": _usd(summary.get("TotalEstimatedMonthlySavingsAmount")),
                            "estimated_savings_pct": _num(summary.get("TotalEstimatedMonthlySavingsPercentage")),
                            "upfront_cost_usd": _usd(_sum(_d(r["upfront_cost_usd"]) for r in rows)),
                            "recurring_monthly_cost_usd": _usd(_sum(_d(r["recurring_monthly_cost_usd"]) for r in rows)),
                            "recommendation_count": len(rows)} if summary or rows else None,
                "generated": meta.get("GenerationTimestamp"), "recommendation_id": meta.get("RecommendationId"),
                "service_name": ce.RI_SERVICES[service], "recommendations": rows[:MAX_ROWS], "truncated": truncated or len(rows) > MAX_ROWS}


# ---------------------------------------------------------------------- shaping helpers
def _dig(value, path):
    for part in path.split("."):
        value = (value or {}).get(part)
    return value


def _sp_util(row):
    u = (row or {}).get("Utilization") or {}
    s = (row or {}).get("Savings") or {}
    a = (row or {}).get("AmortizedCommitment") or {}
    return {"utilization_pct": _num(u.get("UtilizationPercentage")), "total_commitment_usd": _usd(u.get("TotalCommitment")),
            "used_commitment_usd": _usd(u.get("UsedCommitment")), "unused_commitment_usd": _usd(u.get("UnusedCommitment")),
            "net_savings_usd": _usd(s.get("NetSavings")), "on_demand_equivalent_usd": _usd(s.get("OnDemandCostEquivalent")),
            "amortized_upfront_usd": _usd(a.get("AmortizedUpfrontCommitment")), "amortized_recurring_usd": _usd(a.get("AmortizedRecurringCommitment"))}


def _ri_util(t):
    return {"utilization_pct": _num(t.get("UtilizationPercentage")), "purchased_hours": _num(t.get("PurchasedHours")),
            "used_hours": _num(t.get("TotalActualHours")), "unused_hours": _num(t.get("UnusedHours")),
            "on_demand_cost_of_ri_hours_used_usd": _usd(t.get("OnDemandCostOfRIHoursUsed")), "net_savings_usd": _usd(t.get("NetRISavings")),
            "potential_savings_usd": _usd(t.get("TotalPotentialRISavings")), "realized_savings_usd": _usd(t.get("RealizedSavings")),
            "unrealized_savings_usd": _usd(t.get("UnrealizedSavings")), "amortized_upfront_usd": _usd(t.get("AmortizedUpfrontFee")),
            "amortized_recurring_usd": _usd(t.get("AmortizedRecurringFee")), "total_amortized_fee_usd": _usd(t.get("TotalAmortizedFee")),
            "unused_hours_cost_usd": _usd(t.get("RICostForUnusedHours"))}


def _ri_cov(t):
    hours = t.get("CoverageHours") or {}
    cost = t.get("CoverageCost") or {}
    return {"coverage_pct": _num(hours.get("CoverageHoursPercentage")), "reserved_hours": _num(hours.get("ReservedHours")),
            "on_demand_hours": _num(hours.get("OnDemandHours")), "total_running_hours": _num(hours.get("TotalRunningHours")),
            "on_demand_cost_usd": _usd(cost.get("OnDemandCost"))}


def _group_label(attributes, key):
    wanted = {"INSTANCE_TYPE_FAMILY": ("INSTANCE_TYPE_FAMILY", "instanceTypeFamily"), "INSTANCE_TYPE": ("instanceType", "INSTANCE_TYPE"),
              "LINKED_ACCOUNT": ("LINKED_ACCOUNT_NAME", "LINKED_ACCOUNT", "linkedAccountName", "linkedAccount"),
              "DATABASE_ENGINE": ("databaseEngine", "DATABASE_ENGINE")}.get(key, (key, key.lower()))
    for name in wanted:
        if attributes.get(name):
            value = attributes[name]
            account = attributes.get("LINKED_ACCOUNT") or attributes.get("linkedAccount")
            return f"{value} ({account})" if key == "LINKED_ACCOUNT" and account and account != value else value
    lowered = {k.lower(): v for k, v in attributes.items() if v}
    return lowered.get(key.lower().replace("_", "")) or next(iter(lowered.values()), "(not set)")


def _sp_type(value):
    return {"ComputeSavingsPlans": "Compute", "EC2InstanceSavingsPlans": "EC2 Instance", "SageMakerSavingsPlans": "SageMaker",
            "Compute": "Compute", "EC2Instance": "EC2 Instance", "SageMaker": "SageMaker"}.get(value or "", value)


def _term_seconds(seconds):
    try:
        years = round(int(seconds) / 31_536_000)
    except (TypeError, ValueError):
        return None
    return f"{years}yr" if years else None


def _days_until(end, today):
    if not end:
        return None
    try:
        day = datetime.fromisoformat(str(end).replace("Z", "+00:00")).date()
    except ValueError:
        return None
    return (day - today).days


def _plan_status(start, end, now):
    def parse(value):
        try:
            moment = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        except (TypeError, ValueError):
            return None
        return moment if moment.tzinfo else moment.replace(tzinfo=timezone.utc)
    begins, ends = parse(start), parse(end)
    if ends and ends <= now:
        return "Retired"
    if begins and begins > now:
        return "Queued"
    return "Active" if begins else None


def _ri_service_from(attributes):
    instance = (attributes.get("instanceType") or "").lower()
    return "Amazon Relational Database Service" if instance.startswith("db.") else ("Amazon ElastiCache" if instance.startswith("cache.") else None)


def from_environment(scope, cur=None):
    """Console wired to the same Cost Explorer client, cache and call cap as the Optimize commitments view.

    `cur` is the scoped Athena backend, used to list Savings Plans that Cost Explorer does not report yet."""
    from .. import customer
    base = ce.from_environment(scope)
    return Console(base.ce, base.store, savings_plans=customer.Fresh("savingsplans", "us-east-1"), cur=cur,
                   monthly_usd=base.budget.max_calls * ce.CALL_PRICE_USD, ttl_hours=base.ttl // 3600)


def dashboard(backend, page, params, console=None):
    if page in ANALYZER_PAGES:
        if not isinstance(params, dict):
            raise ValueError("params must be an object")
        console = console or from_environment(backend.scope, cur=backend)
        try:
            return {"status": "ok", "summary": console.analyze(params, backend.scope.accounts) if page == "sp_analyze" else console.analysis(params.get("id"))}
        except ce.BudgetReached as exc:
            raise ValueError(str(exc)) from exc
    selected = validate(page, params)
    console = console or from_environment(backend.scope, cur=backend)
    return {"status": "ok", "summary": console.page(page, selected)}
