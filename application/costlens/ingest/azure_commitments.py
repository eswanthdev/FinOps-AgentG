"""Read Azure reservations and savings plans, their use, and Azure's recommendations to buy, for the Commitments page.

Read each hour by the jobs function, as the same read-only identity, and kept in the resource list file next to the resources
(azure_resources). Only GET requests inside Resource Manager:
- savings plans and reservations the identity can see, with Azure's own 1, 7 and 30 day utilization
  (owned reservations and savings plans are not under the subscription: the identity sees them only with a reader role on them)
- their daily utilization for the last 90 days (Cost Management benefit utilization summaries)
- Azure's savings plan recommendations for each subscription, each term and each look-back period, with every commitment amount
  Azure simulated (the Purchase Analyzer reads these)
- Azure's reservation recommendations for each subscription and look-back period
Nothing is bought, exchanged or changed. Amounts stay exact decimal text with their currency.
"""
from __future__ import annotations

import re
import urllib.parse
from datetime import datetime, timedelta, timezone

from .azure_advisor import ARM, AdvisorError
from .azure_export import exact

TERMS = ("P1Y", "P3Y")
LOOKBACKS = ("Last7Days", "Last30Days", "Last60Days")
UTIL_DAYS = 90
MAX_ITEMS, MAX_DETAILS, MAX_RECS = 200, 120, 300
_SAFE = re.compile(r"[^\w .,:/()+@&'-]")


def _text(value, size=120):
    return _SAFE.sub("", str(value)).strip()[:size] or None if isinstance(value, (str, int)) and not isinstance(value, bool) else None


def _money(value):
    """{"amount", "currency"} from Azure's two ways of writing money: a number, or {value|amount, currency|currencyCode}."""
    if isinstance(value, dict):
        return {"amount": exact(value.get("value", value.get("amount"))), "currency": _text(value.get("currency") or value.get("currencyCode"), 3)}
    return {"amount": exact(value), "currency": None}


def _pct(value):
    found = exact(value)
    return found if found is not None and -1 <= float(found) <= 1000 else None


def _util(props: dict) -> dict:
    """Azure's own utilization of a reservation or savings plan: {"1d", "7d", "30d"} percent, and the trend."""
    out = {}
    for a in ((props.get("utilization") or {}).get("aggregates") or [])[:6]:
        if isinstance(a, dict) and str(a.get("grainUnit", "")).lower() == "days" and a.get("grain") in (1, 7, 30, 1.0, 7.0, 30.0):
            out[f"{int(a['grain'])}d"] = _pct(a.get("value"))
    return {"utilization": out, "trend": _text((props.get("utilization") or {}).get("trend"), 10)}


def _order(item_id: str, kind: str) -> str | None:
    m = re.search(r"/providers/microsoft\.(capacity/reservationorders|billingbenefits/savingsplanorders)/([0-9a-f-]{36})", str(item_id).lower())
    return m[2] if m and (kind == "reservation") == m[1].startswith("capacity") else None


def savings_plan(item: dict) -> dict:
    p, sku = item.get("properties") or {}, item.get("sku") or {}
    commitment = p.get("commitment") or {}
    scope = p.get("appliedScopeProperties") or {}
    return {"kind": "savings_plan", "id": _text(item.get("id"), 300), "order": _order(item.get("id"), "savings_plan"), "name": _text(p.get("displayName") or item.get("name")),
            "plan": _text(sku.get("name"), 60), "term": _text(p.get("term"), 4), "billing": _text(p.get("billingPlan"), 20),
            "status": _text(p.get("displayProvisioningState") or p.get("provisioningState"), 30), "scope": _text(p.get("userFriendlyAppliedScopeType") or p.get("appliedScopeType"), 30),
            "scope_name": _text(scope.get("displayName") or scope.get("subscriptionId")), "hourly": {"amount": exact(commitment.get("amount")), "currency": _text(commitment.get("currencyCode"), 3)},
            "start": _text(p.get("benefitStartTime") or p.get("effectiveDateTime"), 25), "end": _text(p.get("expiryDateTime"), 25),
            "renew": p.get("renew") is True, **_util(p)}


def reservation(item: dict) -> dict:
    p, sku = item.get("properties") or {}, item.get("sku") or {}
    scope = p.get("appliedScopeProperties") or {}
    return {"kind": "reservation", "id": _text(item.get("id"), 300), "order": _order(item.get("id"), "reservation"), "name": _text(p.get("displayName") or item.get("name")),
            "sku": _text(sku.get("name"), 60), "resource_type": _text(p.get("reservedResourceType"), 40), "location": _text(item.get("location"), 40),
            "quantity": p.get("quantity") if isinstance(p.get("quantity"), int) and not isinstance(p.get("quantity"), bool) else None,
            "term": _text(p.get("term"), 4), "billing": _text(p.get("billingPlan"), 20), "flexibility": _text(p.get("instanceFlexibility"), 10),
            "status": _text(p.get("displayProvisioningState") or p.get("provisioningState"), 30), "scope": _text(p.get("userFriendlyAppliedScopeType") or p.get("appliedScopeType"), 30),
            "scope_name": _text(scope.get("displayName") or scope.get("subscriptionId")),
            "start": _text(p.get("benefitStartTime") or p.get("effectiveDateTime"), 25), "end": _text(p.get("expiryDateTime") or p.get("expiryDate"), 25),
            "renew": p.get("renew") is True, **_util(p)}


def _details(d: dict) -> dict:
    return {"hourly": exact(d.get("commitmentAmount")), "utilization": _pct(d.get("averageUtilizationPercentage")), "coverage": _pct(d.get("coveragePercentage")),
            "benefit_cost": exact(d.get("benefitCost")), "overage_cost": exact(d.get("overageCost")), "wastage_cost": exact(d.get("wastageCost")),
            "total_cost": exact(d.get("totalCost")), "savings": exact(d.get("savingsAmount")), "savings_pct": _pct(d.get("savingsPercentage"))}


def benefit_recommendation(item: dict, subscription: str) -> dict | None:
    p = item.get("properties") or {}
    if not isinstance(p.get("recommendationDetails"), dict):
        return None
    every = sorted((_details(d) for d in ((p.get("allRecommendationDetails") or {}).get("value") or [])[:MAX_DETAILS] if isinstance(d, dict)),
                   key=lambda d: float(d["hourly"] or 0))
    return {"subscription": subscription, "scope": _text(p.get("scope"), 20), "term": _text(p.get("term"), 4), "lookback": _text(p.get("lookBackPeriod"), 12),
            "plan": _text(p.get("armSkuName"), 60), "currency": _text(p.get("currencyCode"), 3), "cost_without": exact(p.get("costWithoutBenefit")),
            "first_day": _text(p.get("firstConsumptionDate"), 25), "last_day": _text(p.get("lastConsumptionDate"), 25), "hours": p.get("totalHours") if isinstance(p.get("totalHours"), int) else None,
            "recommended": _details(p["recommendationDetails"]), "all": [d for d in every if d["hourly"] is not None]}


def reservation_recommendation(item: dict, subscription: str, lookback: str) -> dict | None:
    p = item.get("properties") or {}
    without, with_ri, saving = _money(p.get("costWithNoReservedInstances")), _money(p.get("totalCostWithReservedInstances")), _money(p.get("netSavings"))
    if saving["amount"] is None:
        return None
    currency = without["currency"] or with_ri["currency"] or saving["currency"] or _text(p.get("currencyCode") or p.get("currency"), 3)
    quantity = p.get("recommendedQuantity")
    return {"subscription": subscription, "lookback": lookback, "term": _text(p.get("term"), 4), "scope": _text(p.get("scope"), 20),
            "resource_type": _text(p.get("resourceType"), 40), "sku": _text(p.get("skuName") or p.get("normalizedSize"), 60), "location": _text(p.get("location"), 40),
            "quantity": exact(quantity) if isinstance(quantity, (int, float, str)) and not isinstance(quantity, bool) else None,
            "cost_without": without["amount"], "cost_with": with_ri["amount"], "savings": saving["amount"], "currency": currency,
            "first_day": _text(p.get("firstUsageDate"), 25), "flexibility_group": _text(p.get("instanceFlexibilityGroup"), 60)}


def _list(arm, url, what, errors, limit=MAX_ITEMS):
    out = []
    try:
        for item in arm.pages(url, what):
            if isinstance(item, dict):
                out.append(item)
            if len(out) >= limit:
                break
    except AdvisorError as exc:
        errors.append(str(exc))
        return None
    return out


def collect(arm, subs: list[dict], now: datetime | None = None) -> dict:
    """Everything the Commitments page reads. A part that cannot be read is None, with the reason in errors."""
    now = now or datetime.now(timezone.utc)
    errors: list[str] = []
    plans = _list(arm, f"{ARM}/providers/Microsoft.BillingBenefits/savingsPlans?api-version=2022-11-01", "Azure savings plans", errors)
    held = _list(arm, f"{ARM}/providers/Microsoft.Capacity/reservations?api-version=2022-11-01", "Azure reservations", errors)
    owned = {"savings_plans": None if plans is None else [savings_plan(i) for i in plans], "reservations": None if held is None else [reservation(i) for i in held]}
    since = (now - timedelta(days=UTIL_DAYS)).date().isoformat()
    daily = []
    for kind, path in (("savings_plans", "Microsoft.BillingBenefits/savingsPlanOrders"), ("reservations", "Microsoft.Capacity/reservationorders")):
        for order in sorted({b["order"] for b in owned[kind] or [] if b["order"]})[:50]:
            query = urllib.parse.urlencode({"api-version": "2023-11-01", "grainParameter": "Daily", "$filter": f"properties/usageDate ge {since}"})
            found = _list(arm, f"{ARM}/providers/{path}/{order}/providers/Microsoft.CostManagement/benefitUtilizationSummaries?{query}",
                          f"Daily utilization of {kind.replace('_', ' ')[:-1]} order {order}", errors, limit=400)
            for s in found or []:
                p = s.get("properties") or {}
                daily.append({"kind": kind[:-1], "order": order, "benefit": _text(str(p.get("benefitId") or "").rsplit("/", 1)[-1], 40), "day": _text(p.get("usageDate"), 10),
                              "average": _pct(p.get("avgUtilizationPercentage")), "minimum": _pct(p.get("minUtilizationPercentage")), "maximum": _pct(p.get("maxUtilizationPercentage"))})
    sp_recs, ri_recs, read = [], [], []
    for sub in subs[:20]:
        sid = sub["id"]
        for term in TERMS:
            for lookback in LOOKBACKS:
                query = urllib.parse.urlencode({"api-version": "2023-11-01", "$filter": f"properties/lookBackPeriod eq '{lookback}' AND properties/term eq '{term}'",
                                                "$expand": "properties/allRecommendationDetails"})
                for item in _list(arm, f"{ARM}/subscriptions/{sid}/providers/Microsoft.CostManagement/benefitRecommendations?{query}",
                                  f"Azure savings plan recommendations ({term}, {lookback}) of subscription {sid}", errors, limit=5) or []:
                    found = benefit_recommendation(item, sid)
                    if found:
                        sp_recs.append(found)
        for lookback in LOOKBACKS:
            asked = {"Last7Days": "Last07Days"}.get(lookback, lookback)  # the reservation API writes seven days with a zero
            query = urllib.parse.urlencode({"api-version": "2023-05-01", "$filter": f"properties/scope eq 'Single' AND properties/lookBackPeriod eq '{asked}'"})
            for item in _list(arm, f"{ARM}/subscriptions/{sid}/providers/Microsoft.Consumption/reservationRecommendations?{query}",
                              f"Azure reservation recommendations ({lookback}) of subscription {sid}", errors, limit=MAX_RECS) or []:
                found = reservation_recommendation(item, sid, lookback)
                if found:
                    ri_recs.append(found)
        read.append(sid)
    return {"read_at": now.replace(microsecond=0).isoformat(), **owned, "daily": daily[:5000], "savings_plan_recommendations": sp_recs,
            "reservation_recommendations": ri_recs[:MAX_RECS * 3], "subscriptions": read, "errors": errors[:40]}
