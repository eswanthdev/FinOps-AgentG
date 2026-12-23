"""Buying an Azure savings plan: the one place where CostLens spends money in Azure, the Azure side of purchases.py.

A savings plan is a commitment for one or three years that cannot be cancelled. The rails are those of the AWS purchase: only a person
with the administrator role, who typed the hourly amount again to confirm it, below a limit the operator sets, written down before and
after Azure is asked, and never an agent tool. Azure checks the order first (BillingBenefits validate); the purchase is a savings plan
order alias named after the order's number, so the same order sent twice is the same purchase in Azure.

It signs in as its own identity, not the read-only one: an Entra ID app with the right to buy savings plans on the billing
subscription, whose secret the operator keeps in AWS Secrets Manager (COSTLENS_AZURE_BUYER_SECRET names it). Without it, buying is
not set up and the page says how. Operator settings: COSTLENS_BUY_AZURE_SAVINGS_PLANS=off switches buying off;
COSTLENS_BUY_AZURE_MAX_HOURLY is the largest hourly commitment of one purchase, in the order's currency (default 0.10 in dollars,
euros or pounds, 10 in rupees: each about 900 dollars over one year).
"""
from __future__ import annotations

import json
import os
import re
import urllib.error
import urllib.parse
import urllib.request
from datetime import date
from decimal import ROUND_HALF_EVEN, Decimal, InvalidOperation

ARM = "https://management.azure.com"
API = "api-version=2022-11-01"
TERMS = {"P1Y": 8_760, "P3Y": 26_280}
SCOPES = ("Shared", "Single")
FIELDS = {"subscription", "scope", "term", "hourly_commitment", "currency"}
DEFAULT_LIMITS = {"USD": Decimal("0.10"), "EUR": Decimal("0.10"), "GBP": Decimal("0.10"), "INR": Decimal("10")}
GUID = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")
MINIMUM, CENT = Decimal("0.001"), Decimal("0.01")
SETUP = ("Buying is not set up for Azure. It needs its own Azure identity that may buy savings plans on the billing subscription "
         "(the read-only one cannot), with its secret in AWS Secrets Manager and the AzureBuyerSecretName setting of the costlens stack.")


class NotAllowed(Exception):
    """The purchase is refused before Azure is asked."""


def enabled() -> bool:
    return os.environ.get("COSTLENS_BUY_AZURE_SAVINGS_PLANS", "on").strip().lower() not in ("off", "false", "0", "no")


def configured() -> bool:
    return bool(os.environ.get("COSTLENS_AZURE_BUYER_SECRET", "").strip())


def limit(currency: str) -> Decimal | None:
    """The largest hourly commitment of one purchase in this currency; None when no limit is set for it (then nothing can be bought in it)."""
    raw = os.environ.get("COSTLENS_BUY_AZURE_MAX_HOURLY", "").strip()
    if raw:
        try:
            found = Decimal(raw)
        except InvalidOperation:
            found = None
        if found is not None and found.is_finite() and found > 0:
            return found
    return DEFAULT_LIMITS.get(currency)


def check(raw, subscriptions: list[str], currency: str) -> dict:
    """One order with only known parts, or a ValueError that says what to change. Every choice is made by the person."""
    if not isinstance(raw, dict) or set(raw) - FIELDS:
        raise ValueError("unknown part in the order")
    sub = raw.get("subscription")
    if not isinstance(sub, str) or sub.lower() not in [s.lower() for s in subscriptions]:
        raise ValueError("Choose the subscription that is billed for the savings plan, from this workspace.")
    scope, term, cur = raw.get("scope"), raw.get("term"), raw.get("currency")
    if scope not in SCOPES:
        raise ValueError("The scope must be Shared (every subscription of the billing account) or Single (this subscription only).")
    if term not in TERMS:
        raise ValueError("The term must be P1Y or P3Y.")
    if cur != currency:
        raise ValueError(f"The commitment is in the bill's currency, {currency}.")
    typed = raw.get("hourly_commitment")
    amount = Decimal(typed.strip()) if isinstance(typed, str) and re.fullmatch(r"\s*\d{1,7}(\.\d{1,3})?\s*", typed) else None
    if amount is None or amount < MINIMUM:
        raise ValueError("The hourly commitment must be an amount such as 0.250: at least 0.001, with at most three decimals.")
    most = limit(currency)
    if most is None:
        raise ValueError(f"No purchase limit is set for {currency}, so nothing can be bought in it here.")
    if amount > most:
        raise ValueError(f"The hourly commitment is above the limit of {most} {currency} an hour that is set for purchases in CostLens.")
    return {"subscription": sub.lower(), "scope": scope, "term": term, "currency": currency, "hourly_commitment": str(amount.quantize(MINIMUM))}


def totals(valid: dict) -> dict:
    hours, amount = TERMS[valid["term"]], Decimal(valid["hourly_commitment"])
    money = lambda v: str(v.quantize(CENT, ROUND_HALF_EVEN))  # noqa: E731
    return {"hours": hours, "currency": valid["currency"], "total": money(amount * hours), "monthly": money(amount * 730), "billing": "monthly"}


def body(valid: dict, token: str) -> dict:
    """The savings plan as Azure takes it: billed monthly to the subscription."""
    sub = f"/subscriptions/{valid['subscription']}"
    props = {"displayName": f"costlens-{token[:8]}", "billingScopeId": sub, "term": valid["term"], "billingPlan": "P1M", "appliedScopeType": valid["scope"],
             "commitment": {"grain": "Hourly", "currencyCode": valid["currency"], "amount": float(Decimal(valid["hourly_commitment"]))}}
    if valid["scope"] == "Single":
        props["appliedScopeProperties"] = {"subscriptionId": sub}
    return {"sku": {"name": "Compute_Savings_Plan"}, "properties": props}


class Buyer:
    """The buying identity's few requests to Resource Manager: check an order, and place it. Nothing else."""

    def __init__(self, credentials: dict, http=None):
        if not all(isinstance(credentials.get(k), str) and credentials[k] for k in ("tenant_id", "client_id", "client_secret")):
            raise ValueError("The Azure buying secret must hold tenant_id, client_id and client_secret.")
        if not GUID.fullmatch(credentials["tenant_id"].lower()):
            raise ValueError("The Azure tenant ID of the buying identity is not valid.")
        self.credentials, self.http, self._token = credentials, http or _send, None

    def _headers(self) -> dict:
        if self._token is None:
            form = urllib.parse.urlencode({"grant_type": "client_credentials", "client_id": self.credentials["client_id"],
                                           "client_secret": self.credentials["client_secret"], "scope": ARM + "/.default"})
            try:
                self._token = json.loads(self.http("POST", f"https://login.microsoftonline.com/{self.credentials['tenant_id']}/oauth2/v2.0/token",
                                                   form.encode(), {"Content-Type": "application/x-www-form-urlencoded"}))["access_token"]
            except Exception as exc:  # noqa: BLE001 - the answer may repeat request details; say only what failed
                raise ValueError("Azure sign-in failed for the CostLens buying identity.") from exc
        return {"Authorization": "Bearer " + self._token, "Content-Type": "application/json", "Accept": "application/json"}

    def validate(self, order: dict) -> None:
        found = json.loads(self.http("POST", f"{ARM}/providers/Microsoft.BillingBenefits/validate?{API}", json.dumps({"benefits": [order]}).encode(), self._headers()))
        said = ((found or {}).get("benefits") or [{}])[0]
        if said.get("valid") is not True:
            raise ValueError("Azure does not accept this savings plan: " + str(said.get("reason") or said.get("reasonCode") or "no reason given")[:300])

    def purchase(self, alias: str, order: dict) -> dict:
        return json.loads(self.http("PUT", f"{ARM}/providers/Microsoft.BillingBenefits/savingsPlanOrderAliases/{alias}?{API}", json.dumps(order).encode(), self._headers()) or b"{}")


def _send(method, url, data, headers, timeout=30):
    if not url.startswith((ARM + "/", "https://login.microsoftonline.com/")):
        raise ValueError("not an Azure address")
    with urllib.request.urlopen(urllib.request.Request(url, data=data, headers=headers, method=method), timeout=timeout) as response:  # noqa: S310 - fixed Azure endpoints
        return response.read()


def _azure_said(exc: urllib.error.HTTPError) -> str:
    try:
        error = json.loads(exc.read() or b"{}").get("error") or {}
    except Exception:  # noqa: BLE001
        error = {}
    return f"HTTP {exc.code} {str(error.get('code') or '')}: {str(error.get('message') or '')[:300]}".strip()


def _checked(buyer: Buyer, order: dict) -> None:
    """Azure's own check of the order. Nothing is bought when it does not answer yes."""
    try:
        buyer.validate(order)
    except urllib.error.HTTPError as exc:
        raise ValueError("Azure did not check the order, so nothing was bought: " + _azure_said(exc)) from exc
    except (urllib.error.URLError, OSError) as exc:
        raise ValueError("Azure did not answer the check, so nothing was bought. Try again in a minute.") from exc


def quote(buyer: Buyer, raw, subscriptions: list[str], currency: str) -> dict:
    valid = check(raw, subscriptions, currency)
    _checked(buyer, body(valid, "0" * 8))
    return {"order": valid, "totals": totals(valid), "limit": str(limit(currency)), "checked_by_azure": True}


def record(conn, token: str, user: str, valid: dict, now: str) -> bool:
    made = conn.execute("INSERT OR IGNORE INTO azure_sp_purchases(token, user_id, order_json, status, created_at) VALUES (?,?,?,?,?)",
                        (token, user, json.dumps(valid, sort_keys=True), "asked", now))
    conn.commit()
    return made.rowcount == 1


def settle(conn, token: str, status: str, order_id: str = "", error: str = "") -> None:
    conn.execute("UPDATE azure_sp_purchases SET status = ?, order_id = ?, error = ? WHERE token = ?", (status, order_id[:200], error[:500], token))
    conn.commit()


def listing(conn) -> list[dict]:
    rows = conn.execute("SELECT * FROM azure_sp_purchases ORDER BY id DESC LIMIT 100").fetchall()
    return [{"token": r["token"], "user": r["user_id"], "order": json.loads(r["order_json"]), "totals": totals(json.loads(r["order_json"])), "status": r["status"],
             "order_id": r["order_id"], "error": r["error"], "created_at": r["created_at"]} for r in rows]


def buy(conn, buyer: Buyer, user: str, raw, token, confirm, subscriptions: list[str], currency: str, now: str) -> dict:
    """Buys one savings plan. The order is checked again here and by Azure, and the typed amount must match."""
    if not enabled():
        raise NotAllowed("Buying is switched off in CostLens.")
    if not isinstance(token, str) or not GUID.fullmatch(token):
        raise ValueError("The order has no valid number. Review it again.")
    valid = check(raw, subscriptions, currency)
    if not isinstance(confirm, str) or confirm.strip() != valid["hourly_commitment"]:
        raise ValueError(f"To confirm, type the hourly commitment exactly: {valid['hourly_commitment']}")
    order = body(valid, token)
    _checked(buyer, order)
    if not record(conn, token, user, valid, now):
        raise ValueError("This order was already sent. Look at the purchases below before you order again.")
    try:
        found = buyer.purchase(f"costlens-{token}", order)
    except urllib.error.HTTPError as exc:
        said = _azure_said(exc)
        if exc.code >= 500 or exc.code == 409:  # Azure may have made it: nobody knows yet
            settle(conn, token, "unknown", error=said)
            raise ValueError("Azure did not finish the answer, so it is not known whether the savings plan was bought. Look at Inventory in a few minutes before you order again. " + said) from exc
        settle(conn, token, "refused", error=said)
        raise ValueError("Azure did not accept the purchase, so nothing was bought. " + said) from exc
    except Exception as exc:  # noqa: BLE001 - no answer: nobody knows whether the purchase went through
        settle(conn, token, "unknown", error=type(exc).__name__)
        raise ValueError("Azure did not answer, so it is not known whether the savings plan was bought. Look at Inventory in a few minutes before you order again.") from exc
    props = (found or {}).get("properties") or {}
    order_id = str(props.get("savingsPlanOrderId") or "")
    state = str(props.get("provisioningState") or "").lower()
    status = "bought" if state in ("succeeded", "created") else "failed" if state in ("failed", "cancelled") else "pending"
    settle(conn, token, status, order_id, "" if status != "failed" else f"Azure says the order {state}.")
    if status == "failed":
        raise ValueError(f"Azure says the order {state}, so nothing was bought.")
    return {"order_id": order_id, "order": valid, "totals": totals(valid), "status": status}


def buyer() -> Buyer:
    """The buying identity, from its secret. Only the web function, and only for an administrator's purchase, asks for it."""
    if not configured():
        raise NotAllowed(SETUP)
    import boto3
    secret = boto3.client("secretsmanager").get_secret_value(SecretId=os.environ["COSTLENS_AZURE_BUYER_SECRET"])["SecretString"]
    return Buyer(json.loads(secret))
