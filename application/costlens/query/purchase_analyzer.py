"""Savings Plans Purchase Analyzer: what one planned Savings Plan would have done over a look-back period.

AWS does the analysis (Cost Explorer StartCommitmentPurchaseAnalysis and GetCommitmentPurchaseAnalysis). It applies the planned
Savings Plan to every hour of the look-back period, with the plans already owned and without the expiring ones left out. CostLens
checks the choices, asks AWS, and shows AWS's figures unchanged. An analysis buys nothing and changes nothing in AWS.
"""
from __future__ import annotations

import re
from datetime import date, timedelta
from decimal import Decimal, InvalidOperation

TYPES = ("COMPUTE_SP", "EC2_INSTANCE_SP", "SAGEMAKER_SP", "DATABASE_SP")
TERMS = ("ONE_YEAR", "THREE_YEARS")
PAYMENTS = ("NO_UPFRONT", "PARTIAL_UPFRONT", "ALL_UPFRONT")
SCOPES = ("PAYER", "LINKED")
MODES = {"recommended": "MAX_SAVINGS", "coverage": "TARGET_AVERAGE_COVERAGE", "custom": "CUSTOM_COMMITMENT"}
MAX_LOOKBACK_DAYS, MAX_EXCLUDED = 60, 1000
MIN_COMMITMENT, MAX_COMMITMENT = Decimal("0.001"), Decimal("5000")
ANALYSIS_ID = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")
REGION = re.compile(r"[a-z]{2}(-[a-z]+)+-\d")
FAMILY = re.compile(r"[a-z][a-z0-9-]{1,15}")
FIELDS = {"plan_type", "region", "instance_family", "scope", "account_id", "term", "payment", "start", "end", "exclude", "mode", "target_coverage", "hourly_commitment"}
ERRORS = {"NO_USAGE_FOUND": "AWS found no usage that this kind of Savings Plan covers in the look-back period.",
          "INTERNAL_FAILURE": "AWS could not finish the analysis. Run it again.",
          "INVALID_SAVINGS_PLANS_TO_ADD": "AWS does not offer a Savings Plan with these choices. Check the Region and the instance family.",
          "INVALID_SAVINGS_PLANS_TO_EXCLUDE": "One of the Savings Plans to leave out is not an active plan of this account.",
          "INVALID_ACCOUNT_ID": "AWS does not know this linked account under the payer account."}


def _one(raw: dict, key: str, allowed: tuple, default: str) -> str:
    value = raw.get(key) or default
    if not isinstance(value, str) or value not in allowed:
        raise ValueError(f"{key} must be one of " + ", ".join(allowed))
    return value


def _day(value, what: str) -> date:
    try:
        return date.fromisoformat(value) if isinstance(value, str) and re.fullmatch(r"\d{4}-\d\d-\d\d", value) else _fail(what)
    except ValueError:
        _fail(what)


def _fail(what: str):
    raise ValueError(f"{what} must be a date such as 2026-12-01")


def check(raw, today: date) -> dict:
    """The choices for one analysis, with only known parts, or a ValueError that says what to change."""
    if not isinstance(raw, dict) or set(raw) - FIELDS:
        raise ValueError("unknown choice for the analysis")
    out = {"plan_type": _one(raw, "plan_type", TYPES, "COMPUTE_SP"), "scope": _one(raw, "scope", SCOPES, "PAYER"), "term": _one(raw, "term", TERMS, "ONE_YEAR"),
           "payment": _one(raw, "payment", PAYMENTS, "NO_UPFRONT"), "mode": _one(raw, "mode", tuple(MODES), "recommended")}
    region, family = raw.get("region") or "", raw.get("instance_family") or ""
    if out["plan_type"] == "EC2_INSTANCE_SP":
        if not isinstance(region, str) or not REGION.fullmatch(region) or not isinstance(family, str) or not FAMILY.fullmatch(family):
            raise ValueError("An EC2 Instance Savings Plan needs a Region such as us-east-1 and an instance family such as m5.")
        out["region"], out["instance_family"] = region, family
    elif region or family:
        raise ValueError("Only an EC2 Instance Savings Plan has a Region and an instance family.")
    account = raw.get("account_id") or ""
    if out["scope"] == "LINKED":
        if not isinstance(account, str) or not re.fullmatch(r"\d{12}", account):
            raise ValueError("Choose the linked account: its 12-digit account ID.")
        out["account_id"] = account
    elif account:
        raise ValueError("An account is only chosen for a linked account analysis.")
    end = _day(raw.get("end") or today.isoformat(), "The end of the look-back period")
    start = _day(raw.get("start") or (end - timedelta(days=30)).isoformat(), "The start of the look-back period")
    if not today - timedelta(days=MAX_LOOKBACK_DAYS) <= start < end <= today:
        raise ValueError(f"The look-back period must lie within the last {MAX_LOOKBACK_DAYS} days, and start before it ends.")
    out["start"], out["end"] = start.isoformat(), end.isoformat()
    exclude = raw.get("exclude") or []
    if not isinstance(exclude, list) or len(exclude) > MAX_EXCLUDED or any(not isinstance(i, str) or not ANALYSIS_ID.fullmatch(i) for i in exclude):
        raise ValueError("The Savings Plans to leave out must be Savings Plan IDs.")
    out["exclude"] = sorted(set(exclude))
    if out["mode"] == "coverage":
        target = raw.get("target_coverage")
        if isinstance(target, bool) or not isinstance(target, int) or not 10 <= target <= 100:
            raise ValueError("The target coverage must be a whole number from 10 to 100.")
        out["target_coverage"] = target
    if out["mode"] == "custom":
        try:
            amount = Decimal(str(raw.get("hourly_commitment"))) if not isinstance(raw.get("hourly_commitment"), bool) else None
        except InvalidOperation:
            amount = None
        if amount is None or not amount.is_finite() or not MIN_COMMITMENT <= amount <= MAX_COMMITMENT or amount != amount.quantize(Decimal("0.001")):
            raise ValueError("The hourly commitment must be from $0.001 to $5,000 an hour, with at most three decimals.")
        out["hourly_commitment"] = str(amount)
    return out


def configuration(valid: dict, timed: bool = True) -> dict:
    """The request as Cost Explorer wants it."""
    plan = {"SavingsPlansType": valid["plan_type"], "TermInYears": valid["term"], "PaymentOption": valid["payment"]}
    if valid["plan_type"] == "EC2_INSTANCE_SP":
        plan.update(Region=valid["region"], InstanceFamily=valid["instance_family"])
    if valid["mode"] == "custom":
        plan["SavingsPlansCommitment"] = float(valid["hourly_commitment"])  # the API takes a number; the checked text has at most three decimals
    stamp = (lambda day: day + "T00:00:00Z") if timed else (lambda day: day)
    made = {"AnalysisType": MODES[valid["mode"]], "AccountScope": valid["scope"], "LookBackTimePeriod": {"Start": stamp(valid["start"]), "End": stamp(valid["end"])},
            "SavingsPlansToAdd": [plan]}
    if valid["scope"] == "LINKED":
        made["AccountId"] = valid["account_id"]
    if valid["mode"] == "coverage":
        made["SavingsPlansTargetCoverage"] = valid["target_coverage"]
    if valid["exclude"]:
        made["SavingsPlansToExclude"] = valid["exclude"]
    return {"SavingsPlansPurchaseAnalysisConfiguration": made}


def _number(value, places: str = "0.01"):
    try:
        return float(Decimal(str(value)).quantize(Decimal(places))) if value not in (None, "") else None
    except InvalidOperation:
        return None


def chosen(config: dict) -> dict:
    """The choices AWS says an analysis was run with, in the words of check()."""
    c = (config or {}).get("SavingsPlansPurchaseAnalysisConfiguration") or {}
    plan, period = (c.get("SavingsPlansToAdd") or [{}])[0], c.get("LookBackTimePeriod") or {}
    return {"plan_type": plan.get("SavingsPlansType"), "term": plan.get("TermInYears"), "payment": plan.get("PaymentOption"), "region": plan.get("Region") or None,
            "instance_family": plan.get("InstanceFamily") or None, "scope": c.get("AccountScope"), "account_id": c.get("AccountId"),
            "mode": next((k for k, v in MODES.items() if v == c.get("AnalysisType")), None), "target_coverage": c.get("SavingsPlansTargetCoverage"),
            "start": str(period.get("Start") or "")[:10] or None, "end": str(period.get("End") or "")[:10] or None, "excluded": len(c.get("SavingsPlansToExclude") or [])}


def shape(response: dict) -> dict:
    """AWS's answer for the page: where the analysis stands and, when it is done, its figures hour by hour."""
    status = response.get("AnalysisStatus") or "PROCESSING"
    made = {"analysis_id": response.get("AnalysisId"), "status": status, "started": response.get("AnalysisStartedTime"), "completed": response.get("AnalysisCompletionTime"),
            "estimated_completion": response.get("EstimatedCompletionTime"), "chosen": chosen(response.get("CommitmentPurchaseAnalysisConfiguration"))}
    if status == "FAILED":
        code = response.get("ErrorCode") or ""
        return {**made, "error": ERRORS.get(code, "AWS could not finish the analysis."), "error_code": code}
    d = ((response.get("AnalysisDetails") or {}).get("SavingsPlansPurchaseAnalysisDetails") or {}) if status == "SUCCEEDED" else {}
    if not d:
        return made
    hourly = _number(d.get("HourlyCommitmentToPurchase"), "0.001")
    series = [{"start": m.get("StartTime"), "on_demand_usd": _number(m.get("EstimatedOnDemandCost"), "0.0001"), "current_coverage_pct": _number(m.get("CurrentCoverage")),
               "estimated_coverage_pct": _number(m.get("EstimatedCoverage")), "utilization_pct": _number(m.get("EstimatedNewCommitmentUtilization"))}
              for m in d.get("MetricsOverLookbackPeriod") or []]
    series.sort(key=lambda m: m["start"] or "")
    return {**made, "currency": d.get("CurrencyCode") or "USD", "summary": {
        "hourly_commitment_usd": hourly, "existing_hourly_commitment_usd": _number(d.get("ExistingHourlyCommitment"), "0.001"),
        "estimated_monthly_savings_usd": _number(d.get("EstimatedMonthlySavingsAmount")), "estimated_savings_usd": _number(d.get("EstimatedSavingsAmount")),
        "estimated_savings_pct": _number(d.get("EstimatedSavingsPercentage")), "estimated_roi_pct": _number(d.get("EstimatedROI")),
        "current_coverage_pct": _number(d.get("CurrentAverageCoverage")), "estimated_coverage_pct": _number(d.get("EstimatedAverageCoverage")),
        "estimated_utilization_pct": _number(d.get("EstimatedAverageUtilization")), "upfront_cost_usd": _number(d.get("UpfrontCost")),
        "estimated_commitment_cost_usd": _number(d.get("EstimatedCommitmentCost")), "estimated_on_demand_cost_usd": _number(d.get("EstimatedOnDemandCost")),
        "on_demand_cost_with_current_commitment_usd": _number(d.get("EstimatedOnDemandCostWithCurrentCommitment")), "current_on_demand_spend_usd": _number(d.get("CurrentOnDemandSpend")),
        "average_hourly_on_demand_usd": _number(d.get("CurrentAverageHourlyOnDemandSpend"), "0.001"), "minimum_hourly_on_demand_usd": _number(d.get("CurrentMinimumHourlyOnDemandSpend"), "0.001"),
        "maximum_hourly_on_demand_usd": _number(d.get("CurrentMaximumHourlyOnDemandSpend"), "0.001"), "lookback_hours": _number(d.get("LookbackPeriodInHours"), "1"),
        "latest_usage": d.get("LatestUsageTimestamp")}, "series": series}
