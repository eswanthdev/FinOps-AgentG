"""CostLens's own KPIs: a few exact daily sums from the bill, with a formula, a target and a trend. The AWS list is in kpi_tracker.py.

Each sum is declared once as a filter on billing fields and rendered for Athena or for the local database. Money stays in integer
nano-USD. Ratios of on-demand prices are never added to savings estimates. A KPI without evidence says so; it never shows zero.
"""
from __future__ import annotations

import calendar
import re
from datetime import date, timedelta
from decimal import ROUND_HALF_EVEN, Decimal, InvalidOperation

from ..money import pct_change
from .athena import _literal, display
from .model import CostQuery, tag_name

MONTHS = 4
USED = ("Usage", "DiscountedUsage", "SavingsPlanCoveredUsage")
AI = r"^(AmazonBedrock|AWSBedrock|AmazonSageMaker|AmazonQ$|AmazonQ(Developer|Business)|(Amazon|AWS)?Kiro)"  # not AmazonQuickSight
TEAM = ("team", "owner", "project", "department", "business_unit", "cost_center", "cost_centre", "costcenter", "app", "application", "component")

# name: (amount, conditions). Amounts: cost = billed line amount, eff = effective cost, od = public on-demand price.
MEASURES = {
    "cost": ("cost", {"not_type": ("Credit",)}),
    "billed": ("cost", {}),
    "ai": ("cost", {"not_type": ("Credit",), "product": AI}),
    "used": ("cost", {"type": USED}),
    "tagged": ("cost", {"type": USED, "tag": True}),
    "rate_paid": ("eff", {"type": (*USED, "SavingsPlanRecurringFee", "RIFee"), "priced": True}),
    "rate_list": ("od", {"type": USED}),
    "idle_ip": ("cost", {"type": USED, "usage": "PublicIPv4:IdleAddress$"}),
}


def _window(today: date) -> tuple[date, date]:
    n = today.year * 12 + today.month - MONTHS
    return date(n // 12, n % 12 + 1, 1), today


def team_key(keys) -> str | None:
    return next((k for name in TEAM for k in keys if tag_name(k) == name), None)


def owner_tag(known: dict) -> str | None:
    """The business group that names an owner, if there is one. It counts before an AWS tag."""
    return next((name for name in TEAM if name in known), None)


def athena_facts(backend, today: date) -> dict:
    """One scan of at most four months, one row per day."""
    start, end = _window(today)
    if start == end:
        end = date.fromordinal(end.toordinal() + 1)
    where, params = backend._where(CostQuery(start=start, end=end, group_by=None))
    columns, made = backend._describe("cur")[0], owner_tag(backend.virtual)
    key = "vtag:" + made if made else team_key(backend.scope.tag_keys)
    owned = (f"{backend._dimension(key)} <> {_literal(backend.virtual[made]['default'])}" if made else
             f"nullif({backend._dimension('tag:' + key)}, '') IS NOT NULL" if key else "false")
    effective = backend._workflow_amortized()
    if "cost_analytics_effective_cost" in columns:
        effective = f"coalesce(CAST(cost_analytics_effective_cost AS DECIMAL(28,10)), {effective})"
    amounts = {"cost": "line_item_unblended_cost", "eff": effective, "od": "pricing_public_on_demand_cost"}

    def condition(c):
        out = []
        for field, op in (("type", "IN"), ("not_type", "NOT IN")):
            if field in c:
                out.append(f"line_item_line_item_type {op} ({','.join(map(_literal, c[field]))})")
        for field, column in (("product", "line_item_product_code"), ("usage", "line_item_usage_type"), ("instance", "product_instance_type")):
            if field in c:
                out.append(f"regexp_like(coalesce({column}, ''), {_literal(c[field])})")
        if c.get("priced"):
            out.append("(pricing_public_on_demand_cost IS NOT NULL OR line_item_line_item_type IN ('SavingsPlanRecurringFee','RIFee'))")
        if c.get("tag"):
            out.append(owned)
        return " AND ".join(out) or "true"
    sums = ", ".join(f"CAST(coalesce(SUM(CASE WHEN {condition(c)} THEN {backend._nanos(f'coalesce({amounts[a]}, 0)')} END), 0) AS VARCHAR) AS {name}"
                     for name, (a, c) in MEASURES.items())
    rows, evidence = backend._execute("cur", f"SELECT {backend._day()} AS day, count_if(coalesce(line_item_currency_code, 'USD') <> 'USD') AS other_currency, {sums} "
                                             f"FROM {backend._table('cur')} WHERE {where} GROUP BY 1 ORDER BY 1 LIMIT 200", params)
    if any(int(r["other_currency"]) for r in rows):
        raise ValueError("KPIs need a bill in US dollars.")
    return {"days": [{"day": r["day"], **{m: int(r[m]) for m in MEASURES}} for r in rows], "tag_key": key, "evidence": [evidence]}


def local_facts(conn, today: date) -> dict:
    """The same sums from the local database."""
    from . import engine, virtual_tags
    start, end = _window(today)
    if start == end:
        end = date.fromordinal(end.toordinal() + 1)
    where, params = engine._where(CostQuery(start=start, end=end, group_by=None), start, end)
    made = owner_tag(virtual_tags.CURRENT.get())
    key, days = "vtag:" + made if made else team_key(engine.dimension_values(conn)["tags"]), {}
    owned = (f"{engine._dim_expr(key)[0]} <> {_literal(virtual_tags.CURRENT.get()[made]['default'])}" if made else
             f"coalesce({virtual_tags.local_column('tag:' + key)}, '') <> ''" if key else "0")
    for r in conn.execute("SELECT usage_date AS day, service, usage_type, line_item_type, " + owned + " AS owned, SUM(unblended_nanos) AS cost, "
                          f"SUM(coalesce(amortized_nanos, unblended_nanos)) AS eff, SUM(on_demand_nanos) AS od FROM line_items WHERE {where} GROUP BY 1,2,3,4,5", params):
        day = days.setdefault(r["day"], dict.fromkeys(MEASURES, 0))
        instance = r["usage_type"].rsplit(":", 1)[-1]
        tagged = bool(r["owned"])
        for name, (amount, c) in MEASURES.items():
            if (("type" not in c or r["line_item_type"] in c["type"]) and r["line_item_type"] not in c.get("not_type", ()) and (not c.get("tag") or tagged)
                    and all(re.search(c[f], v) for f, v in (("product", r["service"]), ("usage", r["usage_type"]), ("instance", instance)) if f in c)):
                day[name] += r[amount]
    return {"days": [{"day": d, **v} for d, v in sorted(days.items())], "tag_key": key, "evidence": []}


# id, name, group, unit, better, default target, formula, why there is no value
SPECS = [
    ("month_cost", "Cost so far", "Spend", "usd", None, None, "All charges this month before AWS credits are taken off.", "No billed days yet."),
    ("month_pace", "Month at this pace", "Spend", "usd", "max", None, "Average cost per full day × days in the month. Yesterday is left out, because AWS is still adding to it. Set your monthly budget as the target.", "Needs at least 3 full days."),
    ("month_change", "Change on last month", "Spend", "pct", "max", None, "(Cost so far − the same days last month) ÷ the same days last month. Finished months are compared as whole months.", "There is no bill for the same days last month yet."),
    ("ai_cost", "AI spend", "Spend", "usd", "max", None, "Amazon Bedrock, Bedrock AgentCore, SageMaker, Amazon Q and Kiro charges this month, before credits.", "No billed days yet."),
    ("tagged", "Cost with an owner", "Allocation and waste", "pct", "min", "80", "Cost of usage with an owner, from a business group such as Team or an AWS tag, ÷ cost of all usage. Tax, fees and credits are left out.", "No AWS tag such as team is active in the bill yet. Make a business group called Team to fill this now."),
    ("idle_ip", "Unused public IP addresses", "Allocation and waste", "usd", "max", "0", "Charges this month for public IPv4 addresses attached to nothing.", "No billed days yet."),
    ("savings_rate", "Saved against on-demand prices", "Rates", "pct", "min", None, "1 − effective cost ÷ the same usage at public on-demand prices. Unused commitments count as cost.", "No usage with a public price."),
]
IDS = {s[0]: s for s in SPECS}
# Azure (azure_kpis.py): two KPIs need AWS evidence; the others are worded for the Azure bill.
AZURE_HIDDEN = {"idle_ip", "savings_rate"}
AZURE_TEXT = {
    "month_cost": ("All charges this month in the Azure cost export (actual cost).", None),
    "month_pace": ("Average cost per full day × days in the month. Yesterday is left out, because Azure is still adding to it. Set your monthly budget as the target.", None),
    "ai_cost": ("Azure OpenAI, Microsoft Foundry, Azure AI services, Machine Learning and AI Search charges this month.", None),
    "tagged": ("Cost with an owner, from a business group such as Team or an Azure tag, ÷ all cost.",
               "No Azure tag such as team is on the bill yet. Make a business group called Team to fill this now."),
}
# Google Cloud (gcp_kpis.py): every KPI has a GCP measure. Cost is before Google's credits; billed is what is paid after them.
GCP_TEXT = {
    "month_cost": ("All charges this month in the Google Cloud billing export, before credits.", None),
    "month_pace": ("Average cost per full day × days in the month, before credits. Yesterday is left out, because Google is still adding to it. Set your monthly budget as the target.", None),
    "ai_cost": ("Vertex AI, Gemini and other Google AI services this month, before credits.", None),
    "tagged": ("Cost with an owner, from a business group such as Team or a Google label, ÷ cost of all usage. Tax and adjustments are left out.",
               "No Google label such as team is on the bill yet. Make a business group called Team to fill this now."),
    "idle_ip": ("Charges this month for static external IP addresses reserved but not used.", None),
    "savings_rate": ("1 − cost after credits ÷ the same usage at Google's list prices. Free tier, sustained use and committed use discounts all count.",
                     "No usage with a list price: the export has no cost at list for these days."),
}
RATIOS = {"tagged": ("tagged", "used")}
# What opens behind a KPI: grouping and filters of a normal dashboard.
BEHIND = {
    "month_cost": ("service", {}), "month_pace": ("service", {}), "month_change": ("service", {}),
    "ai_cost": ("usage_type", {"service": ["AmazonBedrock", "AmazonBedrockAgentCore", "AmazonSageMaker", "AmazonQ"]}),
    "savings_rate": ("line_item_type", {}), "idle_ip": ("usage_type", {"service": ["AmazonVPC"]}),
}


def _value(kpi: str, days: list[dict], last: int, before: list[dict], year: int, month: int, tag_key, today: date) -> Decimal | int | None:
    """Percent as Decimal, money as nano-USD, or None when the bill cannot answer."""
    if not days:
        return None
    total = lambda name, rows=days: sum(r[name] for r in rows)
    ratio = lambda part, whole: Decimal(part) * 100 / Decimal(whole) if whole > 0 else None
    if kpi == "month_cost":
        return total("cost")
    if kpi == "month_pace":
        length = calendar.monthrange(year, month)[1]
        if len(days) == length:
            return total("cost")  # a finished month needs no estimate
        full = [r for r in days if r["day"] < (today - timedelta(days=1)).isoformat()]  # AWS is still adding to yesterday
        if len(full) < 3:
            return None
        return int((Decimal(total("cost", full)) / len(full) * length).quantize(Decimal(1), rounding=ROUND_HALF_EVEN))
    if kpi == "month_change":
        whole = last == calendar.monthrange(year, month)[1]  # a finished month is compared with the whole month before it
        same = [r for r in before if whole or int(r["day"][8:]) <= last]
        change = pct_change(total("cost"), sum(r["cost"] for r in same)) if same else None
        return Decimal(change) if change is not None else None
    if kpi == "ai_cost":
        return total("ai")
    if kpi == "idle_ip":
        return total("idle_ip")
    if kpi == "tagged" and not tag_key:
        return None
    if kpi == "savings_rate":
        paid = ratio(total("rate_paid"), total("rate_list"))
        return None if paid is None else 100 - paid
    return ratio(*(total(m) for m in RATIOS[kpi]))


def _show(unit: str, value) -> str:
    if unit == "usd":
        from ..clouds import CURRENCY
        if CURRENCY.get() != "USD":  # the Azure bill's currency, set for the request with clouds.bill
            from .azure_costs import money
            return money(value, CURRENCY.get())
        return display(value)
    return f"{value.quantize(Decimal('0.1'), rounding=ROUND_HALF_EVEN) + 0:,}%"


def parse_target(kpi: str, raw) -> str | None:
    """A target as typed by a person: dollars or percent. None removes the target."""
    from . import azure_kpi_tracker, gcp_kpi_tracker, kpi_tracker
    if kpi in kpi_tracker.IDS or kpi in azure_kpi_tracker.IDS or kpi in gcp_kpi_tracker.IDS:
        text = str(raw).strip().rstrip("%").strip() if isinstance(raw, (str, int)) and not isinstance(raw, bool) else ""
        if not re.fullmatch(r"\d{1,3}", text) or int(text) > 100:
            raise ValueError("Give the goal as a whole number from 0 to 100.")
        return str(int(text))
    if kpi not in IDS or IDS[kpi][4] is None:
        raise ValueError("This KPI has no target.")
    if raw is None or isinstance(raw, str) and not raw.strip():
        return None
    try:
        value = Decimal(str(raw).strip().lstrip("$₹€£").rstrip("%").replace(",", ""))
    except InvalidOperation:
        value = None
    limit = Decimal(1_000_000_000) if IDS[kpi][3] == "usd" else Decimal(1000)
    if value is None or not value.is_finite() or not -limit <= value <= limit or IDS[kpi][3] == "usd" and value < 0:
        raise ValueError("Give the target as a plain number, for example 80.")
    return format(value.quantize(Decimal("0.01")).normalize(), "f")


def report(facts: dict, targets: dict[str, str | None], today: date) -> dict:
    """Cards for the current month, or for the last month with data when this one has no billed day."""
    months: dict[str, list[dict]] = {}
    for row in facts["days"]:
        if row["day"] < today.isoformat():  # today is still being billed
            months.setdefault(row["day"][:7], []).append(row)
    names = sorted(months)
    if not names:
        return {"status": "no_data", "reason": "There are no billed days in the last four months.", "kpis": []}
    current = names[-1]
    cards, azure, gcp = [], facts.get("cloud") == "azure", facts.get("cloud") == "gcp"
    for kpi, title, group, unit, better, default, formula, missing in SPECS:
        if azure:
            if kpi in AZURE_HIDDEN:
                continue
            formula, missing = AZURE_TEXT.get(kpi, (formula, None))[0], AZURE_TEXT.get(kpi, (None, None))[1] or missing
        if gcp:
            formula, missing = GCP_TEXT.get(kpi, (formula, None))[0], GCP_TEXT.get(kpi, (None, None))[1] or missing
        trend = []
        for name in names:
            days, (year, month) = months[name], map(int, name.split("-"))
            earlier = f"{year - (month == 1)}-{(month - 2) % 12 + 1:02d}"
            value = _value(kpi, days, int(days[-1]["day"][8:]), months.get(earlier, []), year, month, facts["tag_key"], today)
            trend.append({"month": name, "value": value})
        value = trend[-1]["value"]
        target = targets.get(kpi, default) if better else None
        goal = None if target is None else Decimal(target) * (1_000_000_000 if unit == "usd" else 1)
        if unit == "usd" and value is not None and goal is not None:  # compare what is shown: a fraction of a cent is not over a $0.00 target
            value, goal = (int((Decimal(v) / 10_000_000).quantize(Decimal(1), rounding=ROUND_HALF_EVEN)) * 10_000_000 for v in (value, goal))
        status = "no_data" if value is None else "no_target" if goal is None else "met" if (value >= goal if better == "min" else value <= goal) else "missed"
        top = max([abs(t["value"]) for t in trend if t["value"] is not None] or [0])
        key = facts["tag_key"]
        group_by, filters = (key if key.startswith("vtag:") else "tag:" + key, {}) if kpi == "tagged" and key else BEHIND.get(kpi, ("service", {}))
        if gcp and kpi in ("ai_cost", "idle_ip", "savings_rate"):  # the AWS service codes behind these mean nothing on a Google bill
            group_by, filters = {"ai_cost": "service", "idle_ip": "usage_type", "savings_rate": "operation"}[kpi], {}
        cards.append({"id": kpi, "title": title, "group": group, "unit": unit, "better": better, "status": status, "formula": formula,
                      "display": None if value is None else _show(unit, value), "reason": missing if value is None else None,
                      "target": target, "target_display": None if goal is None else _show(unit, int(goal) if unit == "usd" else goal),
                      "default_target": default, "changed_target": kpi in targets,
                      "trend": [{"month": t["month"], "display": None if t["value"] is None else _show(unit, t["value"]),
                                 "level": 0 if t["value"] is None or not top else int(abs(t["value"]) * 100 / top)} for t in trend],
                      "behind": {"group_by": group_by, "filters": filters, "asked": "change" if kpi == "month_change" else None}})
    days, (year, month) = months[current], map(int, current.split("-"))
    cost, billed = sum(r["cost"] for r in days), sum(r["billed"] for r in days)
    return {"status": "ok", "month": current, "start": days[0]["day"], "data_through": days[-1]["day"], "billed_days": len(days), "kpis": cards, "cloud": facts.get("cloud") or "aws",
            "tag": tag_name(facts["tag_key"].removeprefix("vtag:")) if facts["tag_key"] else None, "bill": {"cost": _show("usd", cost), "credits": _show("usd", billed - cost), "billed": _show("usd", billed)}}


def month_target(conn, plan: dict) -> str | None:
    """The KPI target for a month, in USD, when a dashboard shows exactly what that KPI measures: the whole bill, unblended, before credits."""
    q = plan.get("query") or {}
    if q.get("filters") or q.get("credits") != "exclude" or q.get("metric") != "unblended":
        return None
    row = conn.execute("SELECT target FROM kpi_targets WHERE kpi='month_pace'").fetchone()
    return row["target"] if row else None
