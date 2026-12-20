"""Commitments from AWS Cost Explorer: Savings Plans and Reservations, read-only.

Nothing is re-derived: utilization, coverage and purchase recommendations come straight from the
Cost Explorer APIs. Results are cached in S3 (shared by every tool container) and the number of
Cost Explorer calls per month is capped (each call costs USD 0.01), so the cost stays bounded.
"""
from __future__ import annotations

import json
import os
import time
from datetime import date, datetime, timedelta, timezone

CALL_PRICE_USD = 0.01
SP_OPTIONS = [("COMPUTE_SP", "ONE_YEAR", "NO_UPFRONT"), ("COMPUTE_SP", "THREE_YEARS", "NO_UPFRONT"),
              ("EC2_INSTANCE_SP", "ONE_YEAR", "NO_UPFRONT"), ("EC2_INSTANCE_SP", "THREE_YEARS", "NO_UPFRONT")]
# Cost Explorer service names for reservations, keyed by the CostLens service key that must be in use.
RI_SERVICES = {"ec2": "Amazon Elastic Compute Cloud - Compute", "rds": "Amazon Relational Database Service",
               "elasticache": "Amazon ElastiCache", "opensearch": "Amazon OpenSearch Service", "redshift": "Amazon Redshift",
               "memorydb": "Amazon MemoryDB Service"}
MAX_DETAILS = 25


class CallBudget:
    """Monthly Cost Explorer call counter persisted in S3 next to the cache."""

    def __init__(self, store, monthly_usd):
        self.store, self.max_calls = store, int(monthly_usd / CALL_PRICE_USD)
        self.key = "usage-" + date.today().isoformat()[:7] + ".json"
        self.calls = int((store.get(self.key) or {}).get("calls", 0))

    @property
    def remaining(self):
        return max(0, self.max_calls - self.calls)

    def spend(self, n=1):
        if self.calls + n > self.max_calls:
            raise BudgetReached(f"Cost Explorer call cap reached ({self.calls}/{self.max_calls} calls this month)")
        self.calls += n
        self.store.put(self.key, {"calls": self.calls, "max_calls": self.max_calls, "updated": _now()})


class BudgetReached(RuntimeError):
    pass


class S3Store:
    def __init__(self, s3, bucket, prefix, owner):
        self.s3, self.bucket, self.prefix, self.owner = s3, bucket, prefix, owner

    def get(self, key):
        try:
            body = self.s3.get_object(Bucket=self.bucket, Key=self.prefix + key, ExpectedBucketOwner=self.owner)["Body"].read(5_000_001)
            return json.loads(body)
        except Exception:  # noqa: BLE001 - a missing or unreadable cache entry is simply a cache miss
            return None

    def put(self, key, value):
        self.s3.put_object(Bucket=self.bucket, Key=self.prefix + key, Body=json.dumps(value, default=str).encode(),
                           ContentType="application/json", ServerSideEncryption="AES256", ExpectedBucketOwner=self.owner)


class MemoryStore:
    def __init__(self):
        self.items = {}

    def get(self, key):
        return self.items.get(key)

    def put(self, key, value):
        self.items[key] = json.loads(json.dumps(value, default=str))


class FileStore:
    """Cache on local disk (local runtime): survives restarts and keeps the monthly call count."""

    def __init__(self, directory):
        self.directory = os.path.abspath(directory)

    def _path(self, key):
        if not key or os.path.basename(key) != key or key.startswith("."):
            raise ValueError("invalid cache key")
        return os.path.join(self.directory, key)

    def get(self, key):
        try:
            with open(self._path(key), encoding="utf-8") as handle:
                return json.load(handle)
        except (OSError, ValueError):
            return None

    def put(self, key, value):
        os.makedirs(self.directory, exist_ok=True)
        path = self._path(key)
        temp = f"{path}.{os.getpid()}.tmp"
        with open(temp, "w", encoding="utf-8") as handle:
            json.dump(value, handle, default=str)
        os.replace(temp, path)


class LayeredStore:
    """Read the local file first, then S3; write the file and, best effort, S3."""

    def __init__(self, local, shared):
        self.local, self.shared = local, shared

    def get(self, key):
        value = self.local.get(key)
        return value if value is not None else self.shared.get(key)

    def put(self, key, value):
        self.local.put(key, value)
        try:
            self.shared.put(key, value)
        except Exception:  # noqa: BLE001 - the local copy is authoritative for this process
            pass


def local_cache_dir():
    configured = os.environ.get("COSTLENS_CE_CACHE_DIR", "").strip()
    if configured:
        return configured
    if os.environ.get("COSTLENS_RUNTIME", "").strip().lower() == "local":
        return os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))), "var", "ce-cache")
    return ""


def _now():
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def _f(value):
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


class Commitments:
    def __init__(self, ce, store, *, monthly_usd=10.0, ttl_hours=24, accounts=()):
        self.ce, self.store, self.ttl = ce, store, ttl_hours * 3600
        self.budget = CallBudget(store, monthly_usd)
        self.accounts = tuple(accounts)
        self.notes = []

    def _call(self, name, operation, **kwargs):
        """Cached Cost Explorer call. Stale cache is returned when the monthly cap is reached."""
        cached = self.store.get("ce-" + name + ".json")
        if cached and time.time() - cached.get("_fetched_epoch", 0) < self.ttl:
            return cached["value"], cached["_fetched"]
        try:
            self.budget.spend()
        except BudgetReached as exc:
            self.notes.append(str(exc) + ("; showing cached data from " + cached["_fetched"] if cached else "; no cached data"))
            return (cached["value"], cached["_fetched"]) if cached else (None, None)
        value = getattr(self.ce, operation)(**kwargs)
        value.pop("ResponseMetadata", None)
        self.store.put("ce-" + name + ".json", {"value": value, "_fetched": _now(), "_fetched_epoch": time.time()})
        return value, _now()

    def _safe(self, name, operation, **kwargs):
        try:
            return self._call(name, operation, **kwargs)
        except Exception as exc:  # noqa: BLE001 - one unavailable API must not hide the others
            code = (getattr(exc, "response", None) or {}).get("Error", {}).get("Code", type(exc).__name__)
            self.notes.append(f"{operation}: {code}")
            return None, None

    def build(self, services_in_use, today=None):
        today = today or date.today()
        period = {"Start": (today - timedelta(days=30)).isoformat(), "End": today.isoformat()}
        sp = self.savings_plans(period)
        ri = self.reservations(period, services_in_use)
        return {"savings_plans": sp, "reservations": ri, "period": period, "notes": list(dict.fromkeys(self.notes)),
                "cost_explorer": {"calls_this_month": self.budget.calls, "monthly_call_cap": self.budget.max_calls,
                                  "monthly_cap_usd": round(self.budget.max_calls * CALL_PRICE_USD, 2), "cache_hours": self.ttl // 3600}}

    # ------------------------------------------------------------------ Savings Plans
    def savings_plans(self, period):
        util, fetched = self._safe("sp-utilization", "get_savings_plans_utilization", TimePeriod=period)
        cov, _ = self._safe("sp-coverage", "get_savings_plans_coverage", TimePeriod=period, Granularity="MONTHLY")
        total = (util or {}).get("Total", {})
        coverage_rows = (cov or {}).get("SavingsPlansCoverages", [])
        covered = sum(_f(r["Coverage"].get("SpendCoveredBySavingsPlans")) or 0 for r in coverage_rows)
        on_demand = sum(_f(r["Coverage"].get("OnDemandCost")) or 0 for r in coverage_rows)
        current = {
            "utilization_pct": _f(total.get("Utilization", {}).get("UtilizationPercentage")),
            "commitment_usd": _f(total.get("Utilization", {}).get("TotalCommitment")),
            "used_usd": _f(total.get("Utilization", {}).get("UsedCommitment")),
            "unused_usd": _f(total.get("Utilization", {}).get("UnusedCommitment")),
            "net_savings_usd": _f(total.get("Savings", {}).get("NetSavings")),
            "on_demand_equivalent_usd": _f(total.get("Savings", {}).get("OnDemandCostEquivalent")),
            "coverage_pct": round(covered / (covered + on_demand) * 100, 1) if covered + on_demand else None,
            "covered_spend_usd": round(covered, 2), "on_demand_spend_usd": round(on_demand, 2), "fetched": fetched,
        } if util or cov else None
        options = []
        for plan, term, payment in SP_OPTIONS:
            rec, fetched = self._safe(f"sp-rec-{plan}-{term}-{payment}", "get_savings_plans_purchase_recommendation",
                                      SavingsPlansType=plan, TermInYears=term, PaymentOption=payment, LookbackPeriodInDays="THIRTY_DAYS")
            body = (rec or {}).get("SavingsPlansPurchaseRecommendation", {})
            summary = body.get("SavingsPlansPurchaseRecommendationSummary") or {}
            if not rec:
                continue
            details = sorted(body.get("SavingsPlansPurchaseRecommendationDetails", []),
                             key=lambda d: -(_f(d.get("EstimatedMonthlySavingsAmount")) or 0))[:MAX_DETAILS]
            options.append({
                "plan_type": plan, "term": term, "payment_option": payment, "fetched": fetched,
                "hourly_commitment_usd": _f(summary.get("HourlyCommitmentToPurchase")),
                "estimated_monthly_savings_usd": _f(summary.get("EstimatedMonthlySavingsAmount")),
                "estimated_savings_pct": _f(summary.get("EstimatedSavingsPercentage")),
                "estimated_roi_pct": _f(summary.get("EstimatedROI")),
                "current_on_demand_spend_usd": _f(summary.get("CurrentOnDemandSpend")),
                "estimated_total_cost_usd": _f(summary.get("EstimatedTotalCost")),
                "details": [{"account_id": d.get("AccountId"), "instance_family": d.get("SavingsPlansDetails", {}).get("InstanceFamily"),
                             "region": d.get("SavingsPlansDetails", {}).get("Region"),
                             "hourly_commitment_usd": _f(d.get("HourlyCommitmentToPurchase")),
                             "estimated_monthly_savings_usd": _f(d.get("EstimatedMonthlySavingsAmount")),
                             "estimated_savings_pct": _f(d.get("EstimatedSavingsPercentage")),
                             "estimated_utilization_pct": _f(d.get("EstimatedAverageUtilization"))} for d in details],
                "recommendation_source": "AWS Cost Explorer (GetSavingsPlansPurchaseRecommendation)",
                "evidence_source": "Cost Explorer usage, 30-day lookback",
                "logic": "AWS recommendation; CostLens does not recompute it. Options overlap: choose one plan per workload."})
        return {"current": current, "purchase_options": options,
                "policy": self.split_policy(options)}

    @staticmethod
    def split_policy(options):
        """The catalogue's split (EC2 Instance SP for 40% of EC2, Compute SP for the rest) shown next to AWS's figures."""
        by = {(o["plan_type"], o["term"]): o for o in options}
        ec2 = by.get(("EC2_INSTANCE_SP", "ONE_YEAR"))
        compute = by.get(("COMPUTE_SP", "ONE_YEAR"))
        if not ec2 or not compute:
            return None
        return {"rule_id": "ec2-savings-plan-split", "recommendation_source": "CostLens rule (AWS_cost_Optimization catalogue)",
                "statement": "Cover 40% of EC2 with EC2 Instance Savings Plans and the remaining compute (60% of EC2, Lambda, Fargate) with Compute Savings Plans.",
                "aws_ec2_instance_sp_hourly_usd": ec2["hourly_commitment_usd"], "aws_compute_sp_hourly_usd": compute["hourly_commitment_usd"],
                "logic": "Shown for review only. AWS sizes each plan type independently; the two recommendations overlap and must not be added. "
                         "CostLens does not compute a split commitment because Cost Explorer does not return per-workload coverage for a mixed purchase."}

    # ------------------------------------------------------------------ Reservations
    def reservations(self, period, services_in_use):
        util, fetched = self._safe("ri-utilization", "get_reservation_utilization", TimePeriod=period)
        total = (util or {}).get("Total", {})
        current = {"utilization_pct": _f(total.get("UtilizationPercentage")), "purchased_hours": _f(total.get("PurchasedHours")),
                   "unused_hours": _f(total.get("UnusedHours")), "net_savings_usd": _f(total.get("NetRISavings")),
                   "fetched": fetched} if util else None
        services = []
        for key, name in RI_SERVICES.items():
            if key not in services_in_use:
                continue
            cov, cov_fetched = self._safe(f"ri-coverage-{key}", "get_reservation_coverage", TimePeriod=period, Metrics=["Hour", "Cost"],
                                          Filter={"Dimensions": {"Key": "SERVICE", "Values": [name]}})
            hours = (cov or {}).get("Total", {}).get("CoverageHours", {})
            cost = (cov or {}).get("Total", {}).get("CoverageCost", {})
            rec, rec_fetched = self._safe(f"ri-rec-{key}", "get_reservation_purchase_recommendation", Service=name,
                                          LookbackPeriodInDays="THIRTY_DAYS", TermInYears="ONE_YEAR", PaymentOption="NO_UPFRONT")
            details = []
            summary = {}
            for r in (rec or {}).get("Recommendations", []):
                summary = r.get("RecommendationSummary", summary)
                for d in r.get("RecommendationDetails", []):
                    info = d.get("InstanceDetails", {})
                    detail = next(iter(info.values()), {}) if info else {}
                    details.append({"account_id": d.get("AccountId"), "instance_type": detail.get("InstanceType") or detail.get("NodeType"),
                                    "region": detail.get("Region"), "platform": detail.get("Platform") or detail.get("DatabaseEngine") or detail.get("ProductDescription"),
                                    "quantity": _f(d.get("RecommendedNumberOfInstancesToPurchase")),
                                    "estimated_monthly_savings_usd": _f(d.get("EstimatedMonthlySavingsAmount")),
                                    "estimated_savings_pct": _f(d.get("EstimatedMonthlySavingsPercentage")),
                                    "upfront_cost_usd": _f(d.get("UpfrontCost")),
                                    "average_utilization_pct": _f(d.get("AverageUtilization"))})
            details.sort(key=lambda d: -(d["estimated_monthly_savings_usd"] or 0))
            coverage_pct = _f(hours.get("CoverageHoursPercentage"))
            services.append({
                "service_key": key, "service": name, "coverage_pct": coverage_pct,
                "on_demand_hours": _f(hours.get("OnDemandHours")), "reserved_hours": _f(hours.get("ReservedHours")),
                "on_demand_cost_usd": _f(cost.get("OnDemandCost")), "fetched": cov_fetched or rec_fetched,
                "estimated_monthly_savings_usd": _f(summary.get("TotalEstimatedMonthlySavingsAmount")),
                "estimated_savings_pct": _f(summary.get("TotalEstimatedMonthlySavingsPercentage")),
                "recommendations": details[:MAX_DETAILS], "recommendation_count": len(details),
                "recommendation_source": "AWS Cost Explorer (GetReservationPurchaseRecommendation, 1 year, no upfront, 30-day lookback)",
                "coverage_source": "AWS Cost Explorer (GetReservationCoverage, last 30 days)"})
        return {"current": current, "services": services}


def from_environment(scope):
    import boto3
    from botocore.config import Config
    bucket, _, prefix = scope.results_uri[len("s3://"):].partition("/")
    store = S3Store(boto3.client("s3", region_name=scope.region), bucket, prefix + "ce-cache/", scope.account_id)
    if local_cache_dir():
        store = LayeredStore(FileStore(local_cache_dir()), store)
    from .. import customer
    ce = customer.Fresh("ce", "us-east-1", Config(connect_timeout=5, read_timeout=30, retries={"max_attempts": 2}))
    return Commitments(ce, store, monthly_usd=float(os.environ.get("COSTLENS_CE_MONTHLY_USD", "10")),
                       ttl_hours=int(os.environ.get("COSTLENS_CE_CACHE_HOURS", "24")), accounts=scope.accounts)
