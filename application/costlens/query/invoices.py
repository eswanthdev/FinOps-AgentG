"""AWS's invoices for one billing month, beside the bill CostLens reads from the Cost and Usage Report.

Read-only: one AWS operation, invoicing:ListInvoiceSummaries, for the payer account and the month, kept for an hour. Entries that
carry a CommercialInvoiceId are copies issued for a tax authority and are skipped, so no invoice is counted twice.

Two comparisons for each invoice: its total with the report's sum for that invoice number, and its sub-total with the report's
charges before credits, discounts and tax. The same to the cent is a match. Within 10 cents or 0.02% is close, because AWS rounds
each line of an invoice. Anything else is flagged. Without the permission the check is off and says so; nothing is guessed.
"""
from __future__ import annotations

import time
from decimal import ROUND_HALF_EVEN, Decimal, InvalidOperation

CENT, NANOS = Decimal("0.01"), Decimal(1_000_000_000)
CLOSE_AMOUNT, CLOSE_SHARE = Decimal("0.10"), Decimal("0.0002")
KEEP_SECONDS, MAX_PAGES = 3600, 20
KINDS = {"INVOICE": "Invoice", "CREDIT_MEMO": "Credit memo"}
_KEPT: dict = {}


class Off(Exception):
    """The invoices could not be read; the message says why in plain words."""


def _money(value) -> Decimal | None:
    try:
        return Decimal(str(value)) if value not in (None, "") else None
    except InvalidOperation:
        return None


def summaries(client, payer: str, month: str, now=time.monotonic) -> list[dict]:
    """The invoices AWS lists for this payer and billing month, without the tax authority copies."""
    key = (payer, month)
    hit = _KEPT.get(key)
    if hit and now() - hit[0] < KEEP_SECONDS:
        return [dict(x) for x in hit[1]]
    found, token = [], None
    try:
        for _ in range(MAX_PAGES):
            page = client.list_invoice_summaries(Selector={"ResourceType": "ACCOUNT_ID", "Value": payer}, Filter={"BillingPeriod": {"Year": int(month[:4]), "Month": int(month[5:])}},
                                                 **({"NextToken": token} if token else {}))
            for s in page.get("InvoiceSummaries") or []:
                if s.get("CommercialInvoiceId"):  # a copy for a tax authority of an invoice that is listed anyway
                    continue
                base = s.get("BaseCurrencyAmount") or {}
                found.append({"id": str(s.get("InvoiceId") or ""), "type": s.get("InvoiceType") or "", "issued": str(s.get("IssuedDate") or "")[:10], "due": str(s.get("DueDate") or "")[:10],
                              "original": str(s.get("OriginalInvoiceId") or ""), "currency": base.get("CurrencyCode") or "", "total": str(base.get("TotalAmount") or ""),
                              "subtotal": str((base.get("AmountBreakdown") or {}).get("SubTotalAmount") or "")})
            token = page.get("NextToken")
            if not token:
                break
    except Exception as exc:  # noqa: BLE001 - the strip shows without the check, and says the check is off
        code = (getattr(exc, "response", None) or {}).get("Error", {}).get("Code") or type(exc).__name__
        denied = code in ("AccessDeniedException", "AccessDenied", "UnauthorizedOperation")
        raise Off("CostLens has no permission to read this account's invoices (invoicing:ListInvoiceSummaries), so the bill is not compared with them."
                  if denied else f"AWS did not give this month's invoices ({code}), so the bill is not compared with them.") from exc
    _KEPT[key] = (now(), [dict(x) for x in found])
    return found


def compare(invoice, bill_nanos: int) -> dict:
    """One amount of an invoice against the report's sum: match, close or differs, with both amounts in cents."""
    stated, ours = _money(invoice), (Decimal(int(bill_nanos)) / NANOS)
    cents = lambda d: int((d.quantize(CENT, ROUND_HALF_EVEN) * 100).to_integral_value())  # noqa: E731
    if stated is None:
        return {"status": "not_stated", "invoice_cents": None, "bill_cents": cents(ours)}
    gap = abs(stated - ours)
    status = ("match" if cents(stated) == cents(ours) else "close" if gap <= CLOSE_AMOUNT or gap <= CLOSE_SHARE * abs(stated) else "differs")
    return {"status": status, "invoice_cents": cents(stated), "bill_cents": cents(ours), "gap_cents": cents(stated) - cents(ours)}


def client():
    """The AWS invoicing client, in the account CostLens reads. The service has one endpoint, in us-east-1."""
    from .. import customer
    return customer.Fresh("invoicing", "us-east-1")


def check(bill: dict, make_client=None) -> dict:
    """The month's invoices beside the bill. `bill` is the strip's report for AWS; `make_client` gives an AWS invoicing client."""
    ours = {i["id"]: i for i in bill.get("bill_invoices") or []}
    payers = bill.get("payers") or []
    if "bill_invoices" not in bill:
        return {"check": "off", "reason": "This export has no invoice number column, so the bill cannot be compared with AWS's invoices."}
    if len(payers) != 1:
        return {"check": "off", "reason": "The bill does not name one payer account, so its invoices are not read." if not payers else "The bill has more than one payer account, so its invoices are not compared."}
    try:
        listed = summaries((make_client or client)(), payers[0], bill["month"]["key"])
    except Off as exc:
        return {"check": "off", "reason": str(exc)}
    except Exception as exc:  # noqa: BLE001 - no client at all: the strip still shows
        return {"check": "off", "reason": f"This CostLens server cannot reach AWS's invoice service ({type(exc).__name__}), so the bill is not compared with invoices."}
    rows, seen = [], set()
    for inv in listed:
        seen.add(inv["id"])
        mine = ours.get(inv["id"])
        row = {"id": inv["id"], "kind": (mine or {}).get("kind") or KINDS.get(inv["type"], inv["type"]), "issued": inv["issued"], "currency": inv["currency"]}
        if mine is None:
            total = _money(inv["total"])
            row.update(status="not_in_bill", total={"status": "not_in_bill", "invoice_cents": None if total is None else int((total.quantize(CENT, ROUND_HALF_EVEN) * 100).to_integral_value()), "bill_cents": None})
        elif inv["currency"] and inv["currency"] != bill["currency"]:
            row.update(status="other_currency", total={"status": "other_currency", "invoice_cents": None, "bill_cents": mine["total"]["cents"]})
        else:
            row.update(total=compare(inv["total"], int(mine["total"]["nanos"])), subtotal=compare(inv["subtotal"], int(mine["charges"]["nanos"])))
            row["status"] = row["total"]["status"]
        rows.append(row)
    for key, mine in ours.items():
        if key not in seen:  # the report names an invoice AWS did not list for this month
            rows.append({"id": key, "kind": mine["kind"], "issued": "", "currency": bill["currency"], "status": "not_listed",
                         "total": {"status": "not_listed", "invoice_cents": None, "bill_cents": mine["total"]["cents"]}})
    return {"check": "on", "invoices": rows}
