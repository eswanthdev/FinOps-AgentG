"""Equivalent-scope reconciliation; differences are recorded, never adjusted away."""
from datetime import date
from .economics import period
from ..money import parse_usd_to_nanos
from ..query import engine
from ..query.model import CostQuery


def reconcile(client, account, start, end, metric, local_total):
    period(start, end)
    if metric not in ("unblended", "amortized"):
        raise ValueError("Use the same unblended or amortized USD definition in both sources.")
    ce_metric = {"unblended": "UnblendedCost", "amortized": "AmortizedCost"}[metric]
    response = client.get_cost_and_usage(TimePeriod={"Start": start, "End": end}, Granularity="MONTHLY", Metrics=[ce_metric],
                    Filter={"Dimensions": {"Key": "LINKED_ACCOUNT", "Values": [account]}})
    if response.get("NextPageToken"):
        raise ValueError("Unexpected paginated reconciliation totals.")
    rows = response.get("ResultsByTime", [])
    if not rows or any(r["Total"][ce_metric].get("Unit") != "USD" for r in rows):
        raise ValueError("Cost Explorer did not return complete USD totals.")
    total = sum(parse_usd_to_nanos(r["Total"][ce_metric]["Amount"]) for r in rows)
    return dict(account_id=account, start=start, end=end, metric=metric, currency="USD", cost_explorer_nanos=total,
                export_nanos=local_total, difference_nanos=local_total-total, matched=local_total == total,
                cost_explorer_estimated=any(r.get("Estimated", True) for r in rows),
                scope="Linked account, all services, regions and charge types; exclusive end date.")


def local_total(conn, account, start, end, metric):
    from .savings import complete_coverage
    if not complete_coverage(engine.coverage(conn, date.fromisoformat(start), date.fromisoformat(end)), date.fromisoformat(start), date.fromisoformat(end)):
        raise ValueError("Export coverage is incomplete for reconciliation.")
    query = CostQuery.from_dict(dict(start=start, end=end, metric=metric, group_by=None, filters={"account": [account]}))
    where, args = engine._where(query, query.start, query.end)
    if metric == "amortized" and engine._unsupported_amortized(conn, where, args):
        raise ValueError("Amortization inputs are incomplete.")
    return engine._window_total(conn, query, query.start, query.end)
