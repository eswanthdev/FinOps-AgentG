"""Transparent hourly commitment sensitivity; does not make purchase decisions."""
from decimal import Decimal
from .economics import number


def simulate(evidence, demand_change_pct, new_hourly_usd, discount_pct, selected_changes=()):
    """Hourly demand is residual eligible on-demand-equivalent USD after existing coverage.

    Selected changes must contain independently validated hourly demand reductions;
    monthly savings estimates cannot safely substitute for eligible demand.
    """
    change = Decimal(str(demand_change_pct))
    if not change.is_finite() or not -100 <= change <= 500:
        raise ValueError("Demand change must be between -100 and 500 percent.")
    commitment = number(new_hourly_usd)
    discount = number(discount_pct)
    if discount >= 100:
        raise ValueError("Discount must be below 100 percent.")
    hours = evidence.get("residual_hourly_demand_usd")
    if not evidence.get("as_of") or not isinstance(hours, list) or not hours or not evidence.get("existing_commitments_accounted"):
        return {"status": "insufficient_data", "reason": "Hourly eligible residual demand, existing coverage and dated rate evidence are required."}
    if len(hours) > 24*93:
        raise ValueError("Scenario history is limited to 93 days.")
    reductions, groups = [Decimal(0)]*len(hours), set()
    for item in selected_changes:
        if not item.get("validated") or item.get("conflict_group") in groups:
            raise ValueError("Changes need validated, non-overlapping hourly demand reductions.")
        groups.add(item.get("conflict_group"))
        values = item.get("hourly_reduction_usd")
        if not isinstance(values, list) or len(values) != len(hours):
            return {"status": "insufficient_data", "reason": "Selected changes lack matching hourly eligible-demand evidence."}
        reductions = [a+number(b) for a, b in zip(reductions, values)]
    rate = 1-discount/100
    totals = dict(residual=Decimal(0), baseline=Decimal(0), cost=Decimal(0), unused=Decimal(0))
    for demand, reduction in zip(hours, reductions):
        baseline = number(demand)
        if reduction > baseline:
            raise ValueError("Demand reductions exceed observed eligible demand.")
        residual = (baseline-reduction)*(1+change/100)
        covered = min(residual, commitment/rate)
        cost = commitment + residual-covered
        totals["residual"] += residual
        totals["baseline"] += baseline
        totals["cost"] += cost
        totals["unused"] += max(Decimal(0), commitment-covered*rate)
    return dict(status="ok", source="CostLens sensitivity estimate", as_of=evidence["as_of"], hours=len(hours),
                demand_change_pct=str(change), hourly_commitment_usd=str(commitment), discount_pct=str(discount),
                residual_demand_usd=str(totals["residual"]), scenario_cost_usd=str(totals["cost"]),
                commitment_savings_usd=str(totals["residual"]-totals["cost"]), unused_commitment_usd=str(totals["unused"]),
                assumptions=["Historical hourly shape is preserved.", "One supplied effective discount applies to eligible residual usage.",
                             "This sensitivity estimate is not an AWS purchase recommendation or a forecast."])
