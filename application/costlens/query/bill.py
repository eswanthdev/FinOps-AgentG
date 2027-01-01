"""From usage to the bill: the steps that add up exactly to the amount billed for one billing month.

Every line of the bill is counted in exactly one step, chosen by a fixed order of rules, and the amount billed is the sum of the
steps before any rounding. A step with nothing in it is left out. Nothing is guessed: where an export lacks a column a rule
needs, the step is not made and `missing` says which column, so the screen can say so.

AWS reads the Cost and Usage Report by its billing period, so one-off (out-of-cycle) bills of the month are in. Azure reads the
charge type and publisher type of the cost export. Google Cloud reads the cost type and the credit columns of the billing export.
Amounts are exact integer nanos of the bill's currency, as text.
"""
from __future__ import annotations

import re
from datetime import date

from ..money import nanos_to_cents_str

MONTH = re.compile(r"\d{4}-(0[1-9]|1[0-2])")
MONTHS = ("January", "February", "March", "April", "May", "June", "July", "August", "September", "October", "November", "December")
STEPS = {
    "aws": (("usage", "Usage"), ("commitments", "Savings Plans and reservations"), ("marketplace", "Marketplace"), ("support", "Support"), ("fees", "Other fees"),
            ("discounts", "Discounts"), ("credits", "Credits"), ("refunds", "Refunds"), ("tax", "Tax")),
    "azure": (("usage", "Usage"), ("marketplace", "Marketplace"), ("purchases", "Reservation and savings plan purchases"), ("unused", "Unused commitments"),
              ("adjustments", "Adjustments"), ("other", "Other charges"), ("refunds", "Refunds"), ("tax", "Tax")),
    "gcp": (("usage", "Usage"), ("credit_commitment", "Committed use discounts"), ("credit_sustained", "Sustained use discounts"), ("credit_promotion", "Free tier and free trial"),
            ("credit_other", "Other credits"), ("adjustments", "Adjustments"), ("rounding", "Rounding"), ("other", "Other charges"), ("tax", "Tax")),
}
# The steps a charge-type view in Ask can show exactly. Usage, Marketplace and Support are told by more than the charge type.
OPENABLE = frozenset({"credits", "tax", "refunds", "discounts", "fees", "commitments", "purchases", "unused", "adjustments"})
NOT_CHARGES = frozenset({"credits", "discounts", "tax"})  # an AWS invoice's sub-total is the charges before these
AWS_COMMITMENT_TYPES = ("SavingsPlanRecurringFee", "SavingsPlanUpfrontFee", "RIFee")
BILL_TYPES = {"Anniversary": "Monthly bill", "Purchase": "One-off purchase", "Refund": "Refund"}
# Every charge type, by name (owner's request, 1 January 2027): each step is also shown split by the export's own charge type. The keys
# are lower case. A type that is not here is shown under the export's own name, never left out and never put with another.
KIND_NAMES = {
    "aws": {"usage": "Usage", "discountedusage": "Usage covered by a reservation", "savingsplancoveredusage": "Usage covered by a Savings Plan, at its on-demand price",
            "savingsplannegation": "Savings Plan offset", "savingsplanrecurringfee": "Savings Plan monthly fee", "savingsplanupfrontfee": "Savings Plan upfront fee",
            "rifee": "Reservation monthly fee", "fee": "Fees", "edpdiscount": "Enterprise discount (EDP)", "privateratediscount": "Private rate discount",
            "bundleddiscount": "Bundled discount", "sppdiscount": "Solution Provider Program discount", "rivolumediscount": "Reservation volume discount",
            "distributordiscount": "Distributor discount", "credit": "Credits", "refund": "Refunds", "tax": "Tax"},
    "azure": {"usage": "Usage", "purchase": "Purchases", "refund": "Refunds", "adjustment": "Adjustments", "roundingadjustment": "Rounding adjustment",
              "unusedreservation": "Unused reservation", "unusedsavingsplan": "Unused savings plan", "tax": "Tax", "": "No charge type"},
    "gcp": {"regular": "Usage", "": "Usage", "tax": "Tax", "adjustment": "Adjustments", "rounding_error": "Rounding"},
}
STEP_KIND_NAMES = {("aws", "usage", "usage"): "Usage at on-demand prices", ("aws", "commitments", "fee"): "Reservation upfront fee", ("aws", "support", "fee"): "Support plan fee"}


def check_month(month, today: date) -> str:
    """The billing month asked for, or this month. It is YYYY-MM, not after this month and at most two years back."""
    this = today.isoformat()[:7]
    if month in (None, ""):
        return this
    if not isinstance(month, str) or not MONTH.fullmatch(month) or month > this or int(this[:4]) * 12 + int(this[5:]) - int(month[:4]) * 12 - int(month[5:]) > 24:
        raise ValueError("month must be YYYY-MM, this month or one of the 24 before it")
    return month


def _next(month: str) -> str:
    year, number = int(month[:4]), int(month[5:])
    return f"{year + number // 12}-{number % 12 + 1:02d}"


def previous(month: str) -> str:
    year, number = int(month[:4]), int(month[5:])
    return f"{year - (number == 1)}-{(number - 2) % 12 + 1:02d}"


def aws_step(columns) -> str:
    """The rule order for one line of the Cost and Usage Report. A rule whose column the export lacks is left out."""
    t = "line_item_line_item_type"
    rules = [f"WHEN {t} = 'Tax' THEN 'tax'", f"WHEN {t} = 'Credit' THEN 'credits'", f"WHEN {t} = 'Refund' THEN 'refunds'", f"WHEN {t} LIKE '%Discount' THEN 'discounts'"]
    if "bill_billing_entity" in columns:
        rules.append("WHEN bill_billing_entity = 'AWS Marketplace' THEN 'marketplace'")
    if "line_item_product_code" in columns:
        rules.append("WHEN line_item_product_code LIKE '%Support%' OR line_item_product_code = 'AWSEnterpriseOnRamp' THEN 'support'")
    held = f"{t} IN ({', '.join(repr(x) for x in AWS_COMMITMENT_TYPES)})"
    if "reservation_reservation_a_r_n" in columns:
        held += f" OR ({t} = 'Fee' AND nullif(reservation_reservation_a_r_n, '') IS NOT NULL)"
    rules += [f"WHEN {held} THEN 'commitments'", f"WHEN {t} = 'Fee' THEN 'fees'"]
    return "CASE " + " ".join(rules) + " ELSE 'usage' END"


AZURE_STEP = ("CASE WHEN lower(charge_type) = 'tax' THEN 'tax' WHEN lower(charge_type) = 'refund' THEN 'refunds' "
              "WHEN lower(charge_type) IN ('adjustment', 'roundingadjustment') THEN 'adjustments' "
              "WHEN lower(charge_type) IN ('unusedreservation', 'unusedsavingsplan') THEN 'unused' "
              "WHEN lower(publisher_type) = 'marketplace' THEN 'marketplace' WHEN lower(charge_type) = 'purchase' THEN 'purchases' "
              "WHEN lower(charge_type) IN ('usage', '') THEN 'usage' ELSE 'other' END")
GCP_COST_STEP = {"regular": "usage", "": "usage", "tax": "tax", "adjustment": "adjustments", "rounding_error": "rounding"}


def _steps(found: dict) -> list[dict]:
    return [{"key": key, "nanos": str(v["nanos"]), "in_month": str(v["in_month"]), "kinds": sorted(v["kinds"]),
             "parts": [{"kind": kind, "nanos": str(n)} for kind, n in sorted(v["parts"].items())]} for key, v in found.items()]


def _add(found: dict, key: str, nanos: int, in_month: int, kind: str | None) -> None:
    step = found.setdefault(key, {"nanos": 0, "in_month": 0, "kinds": set(), "parts": {}})
    step["nanos"] += nanos
    step["in_month"] += in_month
    if kind is not None:
        step["kinds"].add(kind)
        step["parts"][kind] = step["parts"].get(kind, 0) + nanos  # the step's amount by the export's own charge type; the parts add up to the step


def _aws(backend, month: str) -> dict:
    columns, parts = backend._describe("cur")
    known = set(columns) | set(parts)
    if "billing_period" in known:
        period = f"billing_period = '{month}'"
    elif "bill_billing_period_start_date" in known:
        period = f"substr(CAST(bill_billing_period_start_date AS VARCHAR), 1, 7) = '{month}'"
    else:
        return {"connected": True, "cloud": "aws", "month": month, "available": False, "reason": "This Cost and Usage Report has no billing period column, so its lines cannot be put in a billing month."}
    from .athena import _literal
    text = lambda name: f"coalesce({name}, '')" if name in known else "''"  # noqa: E731
    currency = "coalesce(nullif(line_item_currency_code, ''), 'USD')" if "line_item_currency_code" in known else "'USD'"
    first, after, day = month + "-01", _next(month) + "-01", backend._day()
    sql = (f"SELECT step, kind, invoice, bill_type, payer, currency, CAST(SUM(n) AS VARCHAR) AS nanos, "
           f"CAST(SUM(CASE WHEN d >= '{first}' AND d < '{after}' THEN n ELSE 0 END) AS VARCHAR) AS in_month, count(*) AS lines, max(d) AS through "
           f"FROM (SELECT {aws_step(known)} AS step, line_item_line_item_type AS kind, {text('bill_invoice_id')} AS invoice, {text('bill_bill_type')} AS bill_type, "
           f"{text('bill_payer_account_id')} AS payer, {currency} AS currency, {backend._nanos('line_item_unblended_cost')} AS n, {day} AS d "
           f"FROM {backend._table('cur')} WHERE {period} AND line_item_usage_account_id IN ({','.join('?' for _ in backend.scope.accounts)})) GROUP BY 1, 2, 3, 4, 5, 6")
    rows, evidence = backend._execute("cur", sql, list(map(_literal, backend.scope.accounts)))
    missing = [name for name, column in (("seller", "bill_billing_entity"), ("invoice", "bill_invoice_id"), ("product", "line_item_product_code"),
                                         ("reservation", "reservation_reservation_a_r_n")) if column not in known]
    out = {"connected": True, "cloud": "aws", "month": month, "available": True, "missing": missing, "evidence": [evidence]}
    currencies = sorted({r["currency"] for r in rows})
    if len(currencies) > 1:
        return {**out, "available": False, "reason": "This bill has lines in more than one currency (" + ", ".join(currencies) + "), so they are not added together."}
    steps, invoices, lines = {}, {}, 0
    for r in rows:
        nanos, in_month = int(r["nanos"]), int(r["in_month"])
        _add(steps, r["step"], nanos, in_month, r["kind"] or "")
        lines += int(r["lines"])
        bill = invoices.setdefault(r["invoice"] or "", {"nanos": 0, "charges": 0, "types": set(), "payers": set()})
        bill["nanos"] += nanos
        bill["charges"] += 0 if r["step"] in NOT_CHARGES else nanos
        bill["types"].update({r["bill_type"]} - {""})
        bill["payers"].update({r["payer"]} - {""})
    out.update(currency=currencies[0] if currencies else "USD", lines=lines, through=max((r["through"] or "" for r in rows), default="") or None, steps=_steps(steps),
               payers=sorted({p for b in invoices.values() for p in b["payers"]}))
    if "invoice" not in missing:
        out["invoices"] = [{"id": key, "nanos": str(b["nanos"]), "charges": str(b["charges"]), "types": sorted(b["types"]), "payers": sorted(b["payers"])} for key, b in sorted(invoices.items()) if key]
        out["not_invoiced"] = str(invoices[""]["nanos"]) if "" in invoices else None
    return out


def _azure(backend, month: str) -> dict:
    if "azure" not in backend.scope.tables:
        return {"connected": False, "cloud": "azure", "month": month}
    first, after = month + "-01", _next(month) + "-01"
    currency = getattr(backend, "currency", None)
    if not isinstance(currency, str) or not re.fullmatch(r"[A-Z]{3}", currency):
        raise ValueError("unexpected billing currency in the Azure export")
    sql = (f"SELECT step, kind, CAST(SUM(n) AS VARCHAR) AS nanos, CAST(SUM(CASE WHEN d >= '{first}' AND d < '{after}' THEN n ELSE 0 END) AS VARCHAR) AS in_month, count(*) AS lines, "
           f"max(d) AS through, SUM(CASE WHEN kind <> '' THEN 1 ELSE 0 END) AS typed, SUM(CASE WHEN publisher <> '' THEN 1 ELSE 0 END) AS published "
           f"FROM (SELECT {AZURE_STEP} AS step, coalesce(charge_type, '') AS kind, coalesce(publisher_type, '') AS publisher, {backend._nanos('cost')} AS n, day AS d "
           f"FROM {backend._table('azure')} WHERE billing_period = '{month}' AND currency = '{currency}') GROUP BY 1, 2")
    rows, evidence = backend._execute("azure", sql, [])
    steps, lines = {}, 0
    for r in rows:
        _add(steps, r["step"], int(r["nanos"]), int(r["in_month"]), r["kind"] or "")
        lines += int(r["lines"])
    missing = [name for name, count in (("charge_type", "typed"), ("publisher_type", "published")) if rows and not sum(int(r[count]) for r in rows)]
    return {"connected": True, "cloud": "azure", "month": month, "available": True, "currency": currency, "lines": lines, "missing": missing,
            "through": max((r["through"] or "" for r in rows), default="") or None, "steps": _steps(steps), "evidence": [evidence]}


def _gcp(backend, month: str) -> dict:
    if "gcp" not in backend.scope.tables:
        return {"connected": False, "cloud": "gcp", "month": month}
    currency = getattr(backend, "currency", None)
    if not isinstance(currency, str) or not re.fullmatch(r"[A-Z]{3}", currency):
        raise ValueError("unexpected billing currency in the Google Cloud export")
    kinds = ("credit_commitment", "credit_sustained", "credit_promotion")
    amount = lambda name: backend._nanos(f"coalesce(nullif({name}, ''), '0')")  # noqa: E731
    sql = (f"SELECT coalesce(cost_type, '') AS kind, CAST(SUM({amount('cost')}) AS VARCHAR) AS cost, CAST(SUM({amount('credits')}) AS VARCHAR) AS credits, "
           + ", ".join(f"CAST(SUM({amount(k)}) AS VARCHAR) AS {k}" for k in kinds)
           + f", count(*) AS lines, max(day) AS through FROM {backend._table('gcp')} WHERE billing_period = '{month}' AND currency = '{currency}' GROUP BY 1")
    rows, evidence = backend._execute("gcp", sql, [])
    steps, lines = {}, 0
    for r in rows:
        cost, credits = int(r["cost"]), int(r["credits"])
        _add(steps, GCP_COST_STEP.get(r["kind"].lower(), "other"), cost, cost, r["kind"])
        named = 0
        for k in kinds:
            _add(steps, k, int(r[k]), int(r[k]), None)
            named += int(r[k])
        _add(steps, "credit_other", credits - named, credits - named, None)  # whatever Google's total holds beyond the three kinds, so the steps add up
        lines += int(r["lines"])
    return {"connected": True, "cloud": "gcp", "month": month, "available": True, "currency": currency, "lines": lines, "missing": [],
            "through": max((r["through"] or "" for r in rows), default="") or None, "steps": _steps(steps), "evidence": [evidence]}


def athena_facts(backend, month: str) -> dict:
    """The sums behind the strip for the cloud this backend reads. One query, in the backend's fixed scope."""
    if not MONTH.fullmatch(month):
        raise ValueError("month must be YYYY-MM")
    return {"azure": _azure, "gcp": _gcp}.get(getattr(backend, "source", "cur"), _aws)(backend, month)


# ------------------------------------------------------------------------------------------------------------------ what is shown
def _amount(nanos: int) -> dict:
    cents = nanos_to_cents_str(nanos)
    return {"nanos": str(nanos), "cents": int(cents.replace(".", "")) if cents not in ("0.00", "-0.00") else 0}


def label(month: str) -> str:
    return f"{MONTHS[int(month[5:]) - 1]} {month[:4]}"


def _how(facts: dict) -> list[str]:
    cloud, missing = facts["cloud"], facts.get("missing") or []
    close = "The steps are added before rounding, so the amounts shown to the cent can differ from the total by a cent."
    if cloud == "aws":
        said = ["Each line of the Cost and Usage Report for this billing period is counted in exactly one step, by the first rule it meets: tax, credit, refund, discount, "
                "sold by AWS Marketplace, a support plan, a Savings Plan or reservation fee, any other fee, and usage for all the rest.",
                "The month is AWS's billing period, so one-off bills of the month are included. Amounts are unblended cost. Usage covered by a Savings Plan counts as usage at "
                "its on-demand price and the plan's own offset brings it back to zero, so the plan's cost shows once, under Savings Plans and reservations.", close]
        said += [text for name, text in (
            ("seller", "This export has no seller column, so Marketplace charges cannot be told apart and are counted in the other steps."),
            ("product", "This export has no product code column, so support plans cannot be told apart and are counted in the other steps."),
            ("reservation", "This export has no reservation column, so a reservation's upfront fee is counted under Other fees."),
            ("invoice", "This export has no invoice number column, so the bill cannot be compared with AWS's invoices.")) if name in missing]
        said.append("Every charge type shows each step split by AWS's own line item type, so each discount is named: the Enterprise discount (EDP), private rate, "
                    "bundled and any other. The types of a step add up to the step. A type CostLens has no name for is shown under AWS's name.")
        return said
    if cloud == "azure":
        said = ["Each line of the Azure cost export for this billing month is counted in exactly one step, by the first rule it meets: tax, refund, adjustment, unused "
                "reservation or savings plan, published by Marketplace, a purchase, and usage for all the rest. The export holds actual cost.", close]
        if "charge_type" in missing:
            said.append("This export has no charge type on its lines, so purchases, refunds, adjustments and tax cannot be told apart. Every line is shown as one step.")
        if "publisher_type" in missing:
            said.append("This export has no publisher type on its lines, so Marketplace charges cannot be told apart.")
        if "charge_type" not in missing:
            said.append("Every charge type shows each step split by the export's own charge type. The types of a step add up to the step.")
        return said
    return ["Each line of the Google Cloud billing export for this invoice month has a cost and the credits taken off it. Cost is counted by its cost type: usage, adjustment, "
            "rounding or tax. Each kind of credit is its own step: committed use discounts, sustained use discounts, free tier and free trial, and all other credits.", close]


def _parts(cloud: str, step: dict) -> list[dict]:
    """One step split by charge type, the largest amount first. Types that differ only in letter case are one; a part of nothing is left out."""
    sums, said = {}, {}
    for p in step.get("parts") or []:
        low = p["kind"].lower()
        sums[low] = sums.get(low, 0) + int(p["nanos"])
        said.setdefault(low, p["kind"])
    return [{"kind": said[low], "label": STEP_KIND_NAMES.get((cloud, step["key"], low)) or KIND_NAMES[cloud].get(low) or said[low], **_amount(n)}
            for low, n in sorted(sums.items(), key=lambda x: (-abs(x[1]), x[0])) if n]


def report(facts: dict, month: str, today: date) -> dict:
    """The strip, worked out from the sums. Every amount on it comes from facts."""
    this = today.isoformat()[:7]
    shown = {"key": month, "label": label(month), "so_far": month == this}
    base = {"month": shown, "months": [{"key": m, "label": label(m), "name": "This month" if m == this else "Last month"} for m in (this, previous(this))]}
    if not facts.get("connected"):
        return {"status": "not_connected", **base}
    if not facts.get("available"):
        return {"status": "unavailable", "reason": facts.get("reason") or "", "cloud": facts["cloud"], **base}
    if not facts.get("lines"):
        return {"status": "no_data", "cloud": facts["cloud"], "reason": f"No bill lines for {shown['label']} have arrived yet.", **base}
    cloud, found = facts["cloud"], {s["key"]: s for s in facts["steps"]}
    shared = {}
    for s in facts["steps"]:
        for kind in s["kinds"]:
            shared[kind] = shared.get(kind, 0) + 1
    plain = "charge_type" in (facts.get("missing") or [])
    steps, total = [], 0
    for key, name in STEPS[cloud]:
        s = found.get(key)
        if not s or not int(s["nanos"]):  # a step with nothing in it is left out
            continue
        total += int(s["nanos"])
        exact = (cloud != "gcp" and key in OPENABLE and s["kinds"] and all(k and shared[k] == 1 for k in s["kinds"]) and s["in_month"] == s["nanos"])
        steps.append({"key": key, "label": "All charges" if plain and key == "usage" else name, **_amount(int(s["nanos"])), "parts": [] if plain else _parts(cloud, s),
                      "open": {"line_item_type": s["kinds"], "start": month + "-01", "end": _next(month) + "-01"} if exact else None})
    out = {"status": "ok", "cloud": cloud, "currency": facts["currency"], "through": facts.get("through"), "steps": steps, "billed": _amount(total), "how": _how(facts), **base}
    if cloud == "aws" and "invoices" in facts:
        out["bill_invoices"] = [{"id": i["id"], "kind": BILL_TYPES.get(i["types"][0], i["types"][0]) if len(i["types"]) == 1 else "", "payers": i["payers"],
                                 "total": _amount(int(i["nanos"])), "charges": _amount(int(i["charges"]))} for i in facts["invoices"]]
        out["not_invoiced"] = _amount(int(facts["not_invoiced"])) if facts.get("not_invoiced") is not None else None
        out["payers"] = facts.get("payers") or []
    return out
