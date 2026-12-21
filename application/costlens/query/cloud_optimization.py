"""Optimize page from the live data lake: a simple, read-only list of source recommendations.

Cost Optimization Hub (latest snapshot) and Compute Optimizer (latest exports) are listed as reported.
This view does not re-validate estimates against CUR, so nothing is counted as savings: resource-level
items are "needs evidence", Compute Optimizer items already covered by the Hub are "alternative", and
commitment purchases are "proposal only". Overlapping estimates are never added together.
"""
from __future__ import annotations

from datetime import date, timedelta
from decimal import Decimal

from ..agent.optimize import PHASES, REALISED, _fmt_usd, _totals

MAX_COMMITMENTS = 100
COMMITMENT_ACTIONS = {"PurchaseReservedInstances", "PurchaseSavingsPlans"}
SERVICES = {"Ec2Instance": "AmazonEC2", "Ec2AutoScalingGroup": "AmazonEC2", "EbsVolume": "AmazonEC2",
            "Ec2ReservedInstances": "AmazonEC2", "Ec2InstanceSavingsPlans": "ComputeSavingsPlans",
            "ComputeSavingsPlans": "ComputeSavingsPlans", "RdsDbInstance": "AmazonRDS", "RdsReservedInstances": "AmazonRDS",
            "EcsService": "AmazonECS", "LambdaFunction": "AWSLambda", "ElastiCacheReservedInstances": "AmazonElastiCache"}
CO_TYPES = {"ec2": "Ec2Instance", "ebs": "EbsVolume", "rds": "RdsDbInstance", "lambda": "LambdaFunction",
            "ecs": "EcsService", "autoscaling": "Ec2AutoScalingGroup", "license": "Ec2Instance", "idle": None}


def _nanos(value):
    try:
        return max(0, int((Decimal(str(value)) * 1_000_000_000).to_integral_value())) if value not in (None, "") else 0
    except ArithmeticError:
        return 0


def _resource_id(arn):
    arn = arn or ""
    if arn.startswith("arn:aws:ec2:"):
        return arn.rsplit("/", 1)[-1]
    return arn


def _idle_type(arn):
    if ":volume/" in arn:
        return "EbsVolume"
    if arn.startswith("arn:aws:rds:"):
        return "RdsDbInstance"
    if arn.startswith("arn:aws:ecs:"):
        return "EcsService"
    if arn.startswith("arn:aws:autoscaling:"):
        return "Ec2AutoScalingGroup"
    return "Ec2Instance"


def _risks(action, resource_type, restart, rollback):
    risks = []
    if restart == "true":
        risks.append("Needs a restart: plan a maintenance window.")
    if rollback == "false":
        risks.append("The source says this cannot be rolled back.")
    if action == "MigrateToGraviton":
        risks.append("Graviton is a different CPU architecture: the software must support ARM.")
    if action in ("Stop", "Delete"):
        risks.append("Anything that depends on this resource stops working. Confirm the owner first.")
    if resource_type == "EbsVolume" and action in ("Upgrade", "Rightsize"):
        risks.append("Performance limits change with the volume type: check IOPS and throughput first.")
    if action in COMMITMENT_ACTIONS:
        risks += ["You pay the commitment for the full term, even if usage drops.",
                  "Commitment options overlap each other and any rightsizing in the same account."]
    risks.append("No team tag in CUR: confirm who owns this before any change.")
    return risks


def _finding(fid, *, title, account_id, account_name, region, arn, resource_type, action, current, target, claim,
             source, effort, phase, snapshot, lookback, evidence, risks, refreshed):
    resource = _resource_id(arn)
    service = SERVICES.get(resource_type, "Other")
    start = snapshot - timedelta(days=max(1, lookback or 14))
    query = None
    if resource and resource_type in ("Ec2Instance", "EbsVolume", "RdsDbInstance", "LambdaFunction"):
        query = {"start": (snapshot - timedelta(days=30)).isoformat(), "end": (snapshot + timedelta(days=1)).isoformat(),
                 "granularity": "daily", "group_by": "usage_type", "metric": "amortized", "top_n": 8,
                 "filters": {"account": [account_id], "resource": [resource]}}
    limitation = ("Simple list: this estimate is not checked against CUR run-rate, Savings Plan coverage or utilisation."
                  if phase != "proposal" else "Commitment sizing is not recomputed against current on-demand usage.")
    return {
        "id": fid, "title": title, "account": f"{account_name} ({account_id})" if account_name else account_id,
        "account_id": account_id, "resource_id": resource or fid, "resource_arn": arn, "region": region or "",
        "service": service, "resource_type": resource_type, "action": action, "tags": {},
        "owner": "Unknown", "owner_source": "CUR has no cost-allocation tags for ownership",
        "phase": phase, "phase_label": PHASES[phase], "status": "open", "counted": False,
        "claim_nanos": claim, "savings_nanos": 0, "adjusted_nanos": 0, "monthly_savings_display": _fmt_usd(claim),
        "confidence": "low" if phase == "proposal" else "insufficient",
        "confidence_reasons": [f"Estimate reported by {source}; not independently validated in this view."],
        "change": f"{current or '?'} → {target or '?'}", "source": source, "effort": effort or "Unknown",
        "overlaps": [], "evidence": evidence, "time_range": {"start": start.isoformat(), "end": snapshot.isoformat()},
        "calculation": {"formula": f"Monthly estimate as reported by {source} (after discounts where available). Not recomputed.",
                        "steps": [f"Source estimate: {_fmt_usd(claim)} a month", f"Last refreshed by the source: {refreshed or 'unknown'}"]},
        "risks": risks, "limitations": [limitation, "This view uses exported recommendations only; it cannot see live resource state."],
        "action_plan": None, "next_step": "Validate the cost and utilisation with the owner before acting. CostLens makes no AWS changes.",
        "realised": dict(REALISED), "evidence_query": query}


def summary(backend, account=""):
    accounts = backend._account_scope(account)
    findings, notes = [], []
    snapshot = None
    if "cost-optimization-hub" in backend.scope.tables:
        rows, _ = backend._coh(accounts, backend.scope.max_rows)
        if len(rows) >= backend.scope.max_rows:
            notes.append(f"Only the {backend.scope.max_rows} largest Cost Optimization Hub estimates were read.")
        snapshot = date.fromisoformat(rows[0]["snapshot_date"]) if rows else None
        commitments = 0
        for r in rows:
            commitment = r["action_type"] in COMMITMENT_ACTIONS
            if commitment:
                commitments += 1
                if commitments > MAX_COMMITMENTS:
                    continue
            claim = _nanos(r["estimated_monthly_savings_after_discount"])
            current = r["current_resource_summary"]
            target = r["recommended_resource_summary"]
            title = (f"{r['action_type']}: {target}" if commitment else f"{r['action_type']} {current} → {target}")
            findings.append(_finding(
                "coh-" + r["recommendation_id"], title=title, account_id=r["account_id"], account_name=r["account_name"],
                region=r["region"], arn=r["resource_arn"] if not commitment else "", resource_type=r["current_resource_type"],
                action=r["action_type"], current=current, target=target, claim=claim,
                source="Cost Optimization Hub" + (f" ({r['recommendation_source']})" if r.get("recommendation_source") else ""),
                effort=r["implementation_effort"], phase="proposal" if commitment else "needs_evidence", snapshot=snapshot,
                lookback=None, refreshed=r["last_refresh_timestamp"],
                risks=_risks(r["action_type"], r["current_resource_type"], r["restart_needed"], r["rollback_possible"]),
                evidence=[{"label": "Recommendation", "value": r["recommendation_id"]},
                          {"label": "Resource", "value": r["resource_arn"] or "Account-level purchase"},
                          {"label": "Estimated monthly savings (after discounts)", "value": _fmt_usd(claim)},
                          {"label": "Estimated savings %", "value": f"{r['estimated_savings_percentage_after_discount'] or '?'}%"},
                          {"label": "Restart needed", "value": r["restart_needed"] or "unknown"},
                          {"label": "Rollback possible", "value": r["rollback_possible"] or "unknown"},
                          {"label": "Snapshot", "value": r["snapshot_date"]}]))
        if commitments > MAX_COMMITMENTS:
            notes.append(f"{commitments} commitment purchase options overlap (terms and payment options for the same usage). "
                         f"The {MAX_COMMITMENTS} largest are listed; they are never added together.")
    covered = {f["resource_arn"]: f for f in findings if f["resource_arn"]}
    co = backend._compute_optimizer(accounts, backend.scope.max_rows)
    if co:
        for r in co[0]:
            arn = r["resource_arn"] or ""
            kind = r["resource_type"]
            claim = _nanos(r["estimated_monthly_savings"])
            if not arn or claim == 0:
                continue
            resource_type = CO_TYPES.get(kind) or _idle_type(arn)
            refreshed = (r["last_refresh"] or "")[:10]
            other = covered.get(arn)
            phase = "alternative" if other else "needs_evidence"
            finding = _finding(
                f"co-{kind}-{_resource_id(arn)}", title=f"{kind.upper() if len(kind) <= 3 else kind.title()} {r['finding']}: "
                f"{r['current_configuration'] or '?'} → {r['recommended_configuration'] or '?'}",
                account_id=r["account_id"], account_name=backend.scope.account_names.get(r["account_id"], ""),
                region=arn.split(":")[3] if arn.count(":") >= 4 else "", arn=arn, resource_type=resource_type, action=r["finding"],
                current=r["current_configuration"], target=r["recommended_configuration"], claim=claim,
                source=f"Compute Optimizer ({kind})", effort=None, phase=phase,
                snapshot=date.fromisoformat(refreshed) if refreshed else (snapshot or date.today()), lookback=None, refreshed=r["last_refresh"],
                risks=_risks("", resource_type, "", ""),
                evidence=[{"label": "Resource", "value": arn}, {"label": "Finding", "value": r["finding"] or "?"},
                          {"label": "Estimated monthly savings", "value": _fmt_usd(claim) + (f" {r['currency_code']}" if r["currency_code"] not in (None, "", "USD") else "")},
                          {"label": "Export refreshed", "value": r["last_refresh"] or "unknown"}])
            if other:
                finding["overlaps"], other["overlaps"] = [other["id"]], other["overlaps"] + [finding["id"]]
            findings.append(finding)
    if not findings:
        return {"state": "no_data", "reason": "No recommendations in the registered Cost Optimization Hub or Compute Optimizer exports."}
    proposals = [f for f in findings if f["phase"] == "proposal"]
    if proposals:
        largest = max(proposals, key=lambda f: f["claim_nanos"])
        largest["adjusted_nanos"] = largest["claim_nanos"]  # the KPI shows the largest single option, never a sum
    findings.sort(key=lambda f: (f["phase"] == "proposal", -f["claim_nanos"], f["id"]))
    snapshot = snapshot or date.today()
    age = (date.fromisoformat(backend.scope.reference_date) - snapshot).days
    if age > 3:
        notes.append(f"The Cost Optimization Hub snapshot is {age} days old.")
    resource_level = sum(1 for f in findings if f["phase"] != "proposal")
    return {
        "state": "ok", "validation_mode": "source_list", "opportunities": findings, "totals": _totals(findings), "source_snapshot_as_of": snapshot.isoformat(),
        "window": {"start": (snapshot - timedelta(days=14)).isoformat(), "end": snapshot.isoformat()},
        "snapshot": {"execution_id": f"coh-{snapshot.isoformat()}", "notes": notes, "state": "ok" if age <= 3 else "stale"},
        "verification": {"results": [], "method": {"Realised savings": "Not measured in this view. Record changes and compare CUR before and after."}},
        "workflow_read_only": True,
        "data_quality": [
            {"check": "Validation mode", "state": "warn", "detail": "Simple list: source estimates are not re-validated against CUR, so none are counted."},
            {"check": "Cost Optimization Hub", "state": "ok" if age <= 3 else "warn", "detail": f"Snapshot {snapshot.isoformat()} ({age} days old)"},
            {"check": "Compute Optimizer", "state": "ok" if co else "warn",
             "detail": f"{len(co[0])} recommendations from the latest exports" if co else "No exports registered"},
            {"check": "Overlaps", "state": "ok", "detail": f"{sum(1 for f in findings if f['phase'] == 'alternative')} Compute Optimizer items duplicate a Hub recommendation"},
            {"check": "Listed", "state": "ok", "detail": f"{resource_level} resource-level items and {len(proposals)} commitment options"}],
        "method": {"Sources": "Cost Optimization Hub latest daily snapshot and the latest Compute Optimizer export per account and region.",
                   "Counting": "Nothing is counted: estimates are unvalidated, alternatives overlap, and commitments compete with rightsizing.",
                   "Commitments": "The KPI shows the largest single commitment option. Options are never added together.",
                   "Changes": "CostLens never changes resources. A Savings Plan is bought only when an administrator confirms it on the Commitments page."}}
