"""Reproducible savings assessments over a local or remote evidence provider."""
from datetime import date, timedelta
from fractions import Fraction
from typing import Protocol
import re

from . import storage
from ..agent.verify import BaselineWorker, AttributionWorker, VerificationWorker
from ..query import engine
from ..store import transaction
from ..ingest.cur2 import period_bounds


class EvidenceProvider(Protocol):
    def window(self, start: date, end: date) -> dict: ...
    def measure(self, account: str, resource: str, start: date, end: date) -> dict: ...
    def unused(self, account: str, start: date, end: date) -> int: ...
    def coverage(self, start: date, end: date) -> dict: ...


class LocalEvidence:
    def __init__(self, conn):
        self.conn = conn
        self.worker = BaselineWorker(conn, {})

    def window(self, start, end):
        return self.worker._after(start, end)

    def measure(self, account, resource, start, end):
        result = self.worker._measure(account, resource, start, end)
        result["covered"] = bool(self.conn.execute("SELECT 1 FROM line_items WHERE account_id=? AND resource_id=? AND usage_date>=? AND usage_date<? AND line_item_type IN ('DiscountedUsage','SavingsPlanCoveredUsage') LIMIT 1",
                                 (account, resource, start.isoformat(), end.isoformat())).fetchone())
        return result

    def unused(self, account, start, end):
        missing = self.conn.execute("SELECT 1 FROM line_items WHERE account_id=? AND line_item_type IN ('SavingsPlanRecurringFee','RIFee') AND usage_date>=? AND usage_date<? AND amortized_nanos IS NULL LIMIT 1",
                                    (account, start.isoformat(), end.isoformat())).fetchone()
        if missing:
            raise ValueError("Commitment amortization evidence is incomplete.")
        return self.conn.execute("SELECT COALESCE(SUM(amortized_nanos),0) FROM line_items WHERE account_id=? "
                                 "AND line_item_type IN ('SavingsPlanRecurringFee','RIFee') AND usage_date>=? AND usage_date<?",
                                 (account, start.isoformat(), end.isoformat())).fetchone()[0]

    def coverage(self, start, end):
        return engine.coverage(self.conn, start, end)


class RemoteEvidence:
    def __init__(self, call):
        self.call = call

    def _call(self, operation, **arguments):
        result = self.call(operation, **arguments)
        if result.get("status") != "ok":
            raise ValueError(result.get("reason", "Billing evidence is unavailable."))
        return result

    def coverage(self, start, end):
        return self._call("billing_coverage", start=start.isoformat(), end=end.isoformat())

    def window(self, start, end):
        # Query only a bounded measurement interval, even before data arrives.
        end = min(end, start+timedelta(days=31), date.today())
        if end <= start:
            return dict(end=start, days=0, final=False)
        result = self.coverage(start, end)
        through = max((date.fromisoformat(p["data_through"]) for p in result.get("periods", []) if p.get("data_through")), default=start-timedelta(days=1))
        end = min(end, through+timedelta(days=1))
        return dict(end=end, days=max(0, (end-start).days), final=bool(result.get("periods")) and all(p.get("status") == "final" for p in result["periods"]))

    def measure(self, account, resource, start, end):
        result = self._call("measure_resource", account=account, resource=resource, start=start.isoformat(), end=end.isoformat())
        result["usage"] = Fraction(result["usage"])
        return result

    def unused(self, account, start, end):
        result = self._call("measure_commitment", account=account, start=start.isoformat(), end=end.isoformat())
        return int(result["unused_nanos"])


def compatible_usage(before, after):
    def dimension(value):
        if re.search(r"EBS:VolumeUsage\.(gp2|gp3)$", value):
            return "ebs-gib-month"
        if "BoxUsage:" in value:
            return "ec2-instance-hours"
        if "InstanceUsage:" in value or "Multi-AZUsage:" in value:
            return "rds-instance-hours"
        return value
    a, b = {dimension(v) for v in before}, {dimension(v) for v in after}
    return len(a) == 1 and (not b or b == a)


def complete_coverage(coverage, start, end):
    by_month = {p.get("period"): p for p in coverage.get("periods", [])}
    day = start
    while day < end:
        period = day.strftime("%Y-%m")
        row = by_month.get(period, {})
        bound = min(end, period_bounds(period)[1])
        if (row.get("status") not in ("final", "in_progress") or row.get("newer_delivery_rejected")
                or not row.get("data_through") or date.fromisoformat(row["data_through"]) < bound-timedelta(days=1)):
            return False
        day = bound
    return True


def assess(action, provider, configuration, *, previous=None, following=None, already_claimed_daily=0):
    def result(state, reason, **extra):
        return dict(state=state, reason=reason, realised_nanos=None, monthly_nanos=None,
                    evidence_hash=action["evidence_hash"], methodology="usage-normalized-v1", **extra)
    change = action.get("implementation")
    if not change:
        return result("waiting", "An engineer must record implementation first.")
    start = date.fromisoformat(change["date"])
    before_start = max(start-timedelta(days=14), previous or date.min)
    base_days = (start-before_start).days
    if base_days < 1:
        return result("cannot_verify", "Overlapping changes leave no independent baseline.")
    try:
        window = provider.window(start, following or date.max)
        if window["days"] < 7:
            return result("waiting", "At least seven days of subsequent billing evidence are required.")
        coverage = provider.coverage(before_start, window["end"])
        if not complete_coverage(coverage, before_start, window["end"]):
            return result("cannot_verify", "Billing coverage is incomplete or a newer delivery failed validation.")
        before = provider.measure(action["account_id"], action["resource_id"], before_start, start)
        after = provider.measure(action["account_id"], action["resource_id"], start, window["end"])
        if before["unsupported"] or after["unsupported"] or not before["usage"] or before["days_with_usage"] < min(14, max(base_days, 7)):
            return result("cannot_verify", "The baseline or amortization evidence is insufficient.")
        full_credit = action["action"] in ("Stop", "Delete")
        if not after["usage"] and not full_credit:
            return result("cannot_verify", "Resource usage cannot be followed after the change.")
        if not compatible_usage(before["usage_types"], after["usage_types"]):
            return result("cannot_verify", "Usage dimensions cannot be compared without mixing independent quantities.")
        split = AttributionWorker(None, {})._split(before, after, base_days, window["days"])
        credit = split["total_change"] if full_credit else split["rate_effect"]
        deduction, commitment_claims = 0, {}
        if before["covered"]:
            before_daily = provider.unused(action["account_id"], before_start, start)//base_days
            for offset in range(window["days"]):
                day = start+timedelta(days=offset)
                claimed = already_claimed_daily.get(day.isoformat(), 0) if isinstance(already_claimed_daily, dict) else already_claimed_daily
                growth = max(0, provider.unused(action["account_id"], day, day+timedelta(days=1))-before_daily-claimed)
                amount = min(growth, max(0, credit-deduction))
                commitment_claims[day.isoformat()] = amount
                deduction += amount
        realised = credit-deduction
        monthly = realised*730//(window["days"]*24)
        expected = str(action.get("recommended", "")).split(",")[0].split(" ")[0]
        facts = (configuration or {}).get("facts", {})
        from .resources import missing_reason
        stamps = (configuration or {}).get("fact_observed_at", {})
        def current_after(field):
            observed = stamps.get(field, (configuration or {}).get("observed_at"))
            return bool(observed and observed[:10] >= change["date"] and
                        not missing_reason(configuration or {}, [field]))
        confirmed = bool(expected and any(str(facts.get(k)) == expected and current_after(k)
                                         for k in ("volume_type", "instance_type", "instance_class")))
        if full_credit:
            confirmed = bool((action["action"] == "Stop" and facts.get("state") == "stopped" and current_after("state")) or
                             (action["action"] == "Delete" and facts.get("deletion_confirmed") is True and current_after("deletion_confirmed")))
        final = bool(window["final"] and confirmed and all(p.get("status") == "final" for p in coverage["periods"]))
        state = VerificationWorker(None, {})._judge(action.get("estimate_nanos") or 0, monthly, confirmed, final)
        return dict(state=state, reason="Measured from dated billing and configuration evidence." if final else
                    "Provisional: final billing and matching post-change configuration are both required.",
                    realised_nanos=realised, monthly_nanos=monthly, rate_effect_nanos=split["rate_effect"],
                    usage_effect_nanos=split["usage_effect"], commitment_effect_nanos=-deduction,
                    credits_refunds_nanos=after["credit_nanos"], commitment_claimed_daily=deduction//window["days"],
                    commitment_claims=commitment_claims,
                    baseline=dict(start=before_start.isoformat(), end=start.isoformat()),
                    measured=dict(start=start.isoformat(), end=window["end"].isoformat()),
                    configuration_confirmed=confirmed, final_billing=window["final"],
                    evidence_hash=action["evidence_hash"], methodology="usage-normalized-v1",
                    calculation=dict(baseline_cost_nanos=before["cost_nanos"], subsequent_cost_nanos=after["cost_nanos"],
                                     baseline_usage=str(before["usage"]), subsequent_usage=str(after["usage"]),
                                     baseline_days=base_days, subsequent_days=window["days"], expected_old_rate_nanos=split["expected_old_rate"],
                                     billing_generation=coverage),
                    limitation="Concurrent pricing, architecture and workload changes may also affect measured costs.")
    except (ValueError, KeyError) as exc:
        return result("cannot_verify", str(exc))


def refresh(conn, context, provider):
    rows = [r for r in storage.objects(conn, "action", context) if r.get("implementation")]
    rows.sort(key=lambda r: (r["implementation"]["date"], r["id"]))
    resources = storage.objects(conn, "resource", context)
    claimed, outcomes, pending = {}, [], []
    for row in rows:
        day = row["implementation"]["date"]
        peers = [r for r in rows if (r["account_id"], r["resource_id"]) == (row["account_id"], row["resource_id"]) and r["id"] != row["id"]]
        earlier = max((date.fromisoformat(r["implementation"]["date"]) for r in peers if r["implementation"]["date"] < day), default=None)
        later = min((date.fromisoformat(r["implementation"]["date"]) for r in peers if r["implementation"]["date"] >= day), default=None)
        configuration = next((r for r in resources if (r["account_id"], r["resource_id"]) == (row["account_id"], row["resource_id"])), None)
        ledger = claimed.setdefault(row["account_id"], {})
        assessment = assess(row, provider, configuration, previous=earlier, following=later, already_claimed_daily=ledger)
        for date_key, amount in assessment.get("commitment_claims", {}).items():
            ledger[date_key] = ledger.get(date_key, 0)+amount
        pending.append((row, assessment))
        outcomes.append(assessment)
    # No network calls occur under the write lock. A concurrent edit aborts the batch.
    with transaction(conn):
        for row, assessment in pending:
            if storage.get(conn, "action", row["id"])["version"] != row["version"]:
                raise storage.Conflict("An action changed during measurement; retry verification.")
        for row, assessment in pending:
            _persist(conn, row, assessment)
    return outcomes


def _persist(conn, row, assessment):
    if assessment != row.get("verification"):
        identity = storage.digest([row["id"], assessment])[:32]
        if not storage.get(conn, "assessment", identity):
            storage.put(conn, "assessment", identity, {**assessment, "action_id": row["id"], "account_id": row["account_id"], "team": row["team"]}, "savings-verifier")
        row["verification"] = assessment
        if row["status"] == "implemented":
            row["status"] = "measuring"
        storage.put(conn, "action", row["id"], row, "savings-verifier", row["version"])
