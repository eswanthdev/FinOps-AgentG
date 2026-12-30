"""Buying a Savings Plan: the one place where CostLens spends money in AWS.

A Savings Plan is a commitment for one or three years that cannot be cancelled. So a purchase is made only here, by a person with the
administrator role who typed the hourly amount again to confirm it, below a limit the operator sets, and it is written down before and
after AWS is asked. It is never an agent tool: no model can call this. Money is exact decimal text, as AWS takes it.

Operator settings: COSTLENS_BUY_SAVINGS_PLANS=off switches buying off; COSTLENS_BUY_MAX_HOURLY_USD is the largest hourly commitment of
one purchase (default 0.10, which is about 876 dollars over one year).

One more buyer exists (owner's decision, 30 December 2026): the coverage policy in coverage_policy.py, a scheduled check and never an
agent. An administrator switched it on with a typed confirmation of its monthly cap. Its purchases go through buy_for_policy here, with
the same limit, the same single offering and the same record before and after.
"""
from __future__ import annotations

import json
import os
import re
from datetime import date, datetime, timedelta, timezone
from decimal import ROUND_HALF_EVEN, Decimal, InvalidOperation

TYPES = {"COMPUTE_SP": "Compute", "EC2_INSTANCE_SP": "EC2Instance", "SAGEMAKER_SP": "SageMaker", "DATABASE_SP": "Database"}
TERMS = {"ONE_YEAR": (31_536_000, 8_760), "THREE_YEARS": (94_608_000, 26_280)}  # seconds as AWS counts a term, and its hours
PAYMENTS = {"NO_UPFRONT": "No Upfront", "PARTIAL_UPFRONT": "Partial Upfront", "ALL_UPFRONT": "All Upfront"}
FIELDS = {"plan_type", "region", "instance_family", "term", "payment", "hourly_commitment", "start"}
REGION, FAMILY = re.compile(r"[a-z]{2}(-[a-z]+)+-\d"), re.compile(r"[a-z][a-z0-9-]{1,15}")
TOKEN = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")
DEFAULT_LIMIT, AWS_MINIMUM, CENT = Decimal("0.10"), Decimal("0.001"), Decimal("0.01")
MAX_QUEUE_DAYS = 1095


class NotAllowed(Exception):
    """The purchase is refused before AWS is asked: buying is off, or the person may not buy."""


def enabled() -> bool:
    return os.environ.get("COSTLENS_BUY_SAVINGS_PLANS", "on").strip().lower() not in ("off", "false", "0", "no")


def limit() -> Decimal:
    try:
        found = Decimal(os.environ.get("COSTLENS_BUY_MAX_HOURLY_USD", "").strip() or DEFAULT_LIMIT)
    except InvalidOperation:
        return DEFAULT_LIMIT
    return found if found.is_finite() and found > 0 else DEFAULT_LIMIT


def _one(raw: dict, key: str, allowed) -> str:
    value = raw.get(key)
    if not isinstance(value, str) or value not in allowed:
        raise ValueError(f"{key} must be one of " + ", ".join(allowed))
    return value


def check(raw, today: date, most: Decimal | None = None) -> dict:
    """One order with only known parts, or a ValueError that says what to change. Every choice is made by the person: nothing is filled in."""
    most = limit() if most is None else most
    if not isinstance(raw, dict) or set(raw) - FIELDS:
        raise ValueError("unknown part in the order")
    out = {"plan_type": _one(raw, "plan_type", TYPES), "term": _one(raw, "term", TERMS), "payment": _one(raw, "payment", PAYMENTS)}
    region, family = raw.get("region") or "", raw.get("instance_family") or ""
    if out["plan_type"] == "EC2_INSTANCE_SP":
        if not isinstance(region, str) or not REGION.fullmatch(region) or not isinstance(family, str) or not FAMILY.fullmatch(family):
            raise ValueError("An EC2 Instance Savings Plan needs a Region such as us-east-1 and an instance family such as m5.")
        out["region"], out["instance_family"] = region, family
    elif region or family:
        raise ValueError("Only an EC2 Instance Savings Plan has a Region and an instance family.")
    typed = raw.get("hourly_commitment")
    try:
        amount = Decimal(typed) if isinstance(typed, str) and re.fullmatch(r"\d{1,7}(\.\d{1,3})?", typed.strip()) else None
    except InvalidOperation:
        amount = None
    if amount is None or amount < AWS_MINIMUM:
        raise ValueError("The hourly commitment must be an amount such as 0.250: at least $0.001, with at most three decimals.")
    if amount > most:
        raise ValueError(f"The hourly commitment is above the limit of ${most} an hour that is set for purchases in CostLens.")
    out["hourly_commitment"] = str(amount.quantize(AWS_MINIMUM))
    start = raw.get("start") or ""
    if start:
        try:
            day = date.fromisoformat(start) if isinstance(start, str) and re.fullmatch(r"\d{4}-\d\d-\d\d", start) else None
        except ValueError:
            day = None
        if day is None or not today < day <= today + timedelta(days=MAX_QUEUE_DAYS):
            raise ValueError("A later start must be a date from tomorrow up to three years from now.")
        out["start"] = day.isoformat()
    return out


def _usd(value: Decimal) -> str:
    return str(value.quantize(CENT, ROUND_HALF_EVEN))


def totals(valid: dict) -> dict:
    """What the order commits to, in exact amounts: over the whole term, due at the start, and each hour after."""
    hours, amount = TERMS[valid["term"]][1], Decimal(valid["hourly_commitment"])
    total = amount * hours
    upfront = {"NO_UPFRONT": Decimal(0), "PARTIAL_UPFRONT": total / 2, "ALL_UPFRONT": total}[valid["payment"]]
    each_hour = (total - upfront) / hours
    return {"hours": hours, "total_usd": _usd(total), "upfront_usd": _usd(upfront), "hourly_after_usd": str(each_hour.quantize(Decimal("0.00001"), ROUND_HALF_EVEN)),
            "monthly_after_usd": _usd(each_hour * 730)}


def offering(client, valid: dict) -> str:
    """The one AWS offering that fits the order. No fit, or more than one, is refused: a purchase never guesses."""
    asked = {"planTypes": [TYPES[valid["plan_type"]]], "paymentOptions": [PAYMENTS[valid["payment"]]], "durations": [TERMS[valid["term"]][0]], "currencies": ["USD"], "maxResults": 1000}
    if valid["plan_type"] == "EC2_INSTANCE_SP":
        asked["filters"] = [{"name": "region", "values": [valid["region"]]}, {"name": "instanceFamily", "values": [valid["instance_family"]]}]
    found, token = set(), None
    for _ in range(5):
        page = client.describe_savings_plans_offerings(**asked, **({"nextToken": token} if token else {}))
        found |= {r["offeringId"] for r in page.get("searchResults") or [] if r.get("offeringId")}
        token = page.get("nextToken")
        if not token or len(found) > 1:
            break
    if len(found) != 1:
        raise ValueError("AWS does not offer a Savings Plan with these choices." if not found else "AWS has more than one Savings Plan for these choices, so CostLens cannot tell which one you mean. Buy this one in the AWS console.")
    return found.pop()


def quote(client, raw, today: date) -> dict:
    valid = check(raw, today)
    return {"order": valid, "offering_id": offering(client, valid), "totals": totals(valid), "limit_usd": str(limit())}


def request(valid: dict, offering_id: str, token: str) -> dict:
    """The purchase as AWS takes it."""
    made = {"savingsPlanOfferingId": offering_id, "commitment": valid["hourly_commitment"], "clientToken": token}
    if valid["payment"] == "PARTIAL_UPFRONT":
        made["upfrontPaymentAmount"] = totals(valid)["upfront_usd"]  # half of the whole commitment, as the AWS console charges it
    if valid.get("start"):
        made["purchaseTime"] = datetime.fromisoformat(valid["start"]).replace(tzinfo=timezone.utc)
    return made


def record(conn, token: str, user: str, valid: dict, offering_id: str, now: str) -> bool:
    """Writes the order down before AWS is asked. False when this order was already written down: it is never sent twice."""
    made = conn.execute("INSERT OR IGNORE INTO sp_purchases(token, user_id, order_json, offering_id, status, created_at) VALUES (?,?,?,?,?,?)",
                        (token, user, json.dumps(valid, sort_keys=True), offering_id, "asked", now))
    conn.commit()
    return made.rowcount == 1


def settle(conn, token: str, status: str, plan_id: str = "", error: str = "") -> None:
    conn.execute("UPDATE sp_purchases SET status = ?, savings_plan_id = ?, error = ? WHERE token = ?", (status, plan_id, error[:500], token))
    conn.commit()


def listing(conn) -> list[dict]:
    rows = conn.execute("SELECT * FROM sp_purchases ORDER BY id DESC LIMIT 100").fetchall()
    return [{"token": r["token"], "user": r["user_id"], "order": json.loads(r["order_json"]), "totals": totals(json.loads(r["order_json"])), "status": r["status"],
             "savings_plan_id": r["savings_plan_id"], "error": r["error"], "created_at": r["created_at"]} for r in rows]


POLICY_USER = "coverage policy"


def _send(conn, client, user: str, valid: dict, token: str, now: str) -> dict:
    """Writes the order down, asks AWS once, and writes down what AWS said."""
    offering_id = offering(client, valid)
    if not record(conn, token, user, valid, offering_id, now):
        raise ValueError("This order was already sent. Look at the purchases below before you order again.")
    try:
        plan_id = client.create_savings_plan(**request(valid, offering_id, token)).get("savingsPlanId") or ""
    except Exception as exc:  # noqa: BLE001 - AWS says why; the order is marked as not bought
        error = (getattr(exc, "response", None) or {}).get("Error", {})
        said = f"{error.get('Code') or type(exc).__name__}: {str(error.get('Message') or exc)[:300]}"
        if not error:  # no answer from AWS: nobody knows whether the purchase went through
            settle(conn, token, "unknown", error=said)
            raise ValueError("AWS did not answer, so it is not known whether the Savings Plan was bought. Look at Inventory in a few minutes before you order again. " + said) from exc
        settle(conn, token, "refused", error=said)
        raise ValueError("AWS did not accept the purchase, so nothing was bought. " + said) from exc
    settle(conn, token, "queued" if valid.get("start") else "bought", plan_id)
    return {"savings_plan_id": plan_id, "order": valid, "totals": totals(valid), "queued": bool(valid.get("start"))}


def buy(conn, client, user: str, raw, token, confirm, today: date, now: str) -> dict:
    """Buys one Savings Plan. The order is checked again here, the offering is looked up again, and the typed amount must match."""
    if not enabled():
        raise NotAllowed("Buying is switched off in CostLens.")
    if not isinstance(token, str) or not TOKEN.fullmatch(token):
        raise ValueError("The order has no valid number. Review it again.")
    valid = check(raw, today)
    if not isinstance(confirm, str) or confirm.strip() != valid["hourly_commitment"]:
        raise ValueError(f"To confirm, type the hourly commitment exactly: {valid['hourly_commitment']}")
    return _send(conn, client, user, valid, token, now)


def buy_for_policy(conn, client, raw, token, approved_by: str, today: date, now: str) -> dict:
    """One purchase of the coverage policy. The order passes the same check and limit as a person's order, and it starts now, never
    on a later date. The confirmation is the one the administrator typed when switching the policy on; their name is kept with the order."""
    if not enabled():
        raise NotAllowed("Buying is switched off in CostLens.")
    if not isinstance(token, str) or not TOKEN.fullmatch(token):
        raise ValueError("The order has no valid number.")
    if not isinstance(approved_by, str) or not approved_by.strip():
        raise NotAllowed("No administrator switched this policy on.")
    valid = check(raw, today)
    if valid.get("start") or valid["plan_type"] not in ("COMPUTE_SP", "DATABASE_SP"):
        raise NotAllowed("The coverage policy buys only Compute and Database Savings Plans that start now.")
    return _send(conn, client, f"{POLICY_USER} (switched on by {approved_by.strip()[:120]})", valid, token, now)


def by_policy(conn) -> list[dict]:
    """Every order the coverage policy made, newest first."""
    rows = conn.execute("SELECT * FROM sp_purchases WHERE user_id LIKE ? ORDER BY id DESC LIMIT 500", (POLICY_USER + "%",)).fetchall()
    return [{"token": r["token"], "order": json.loads(r["order_json"]), "status": r["status"], "savings_plan_id": r["savings_plan_id"], "error": r["error"], "created_at": r["created_at"]} for r in rows]


def client():
    from .. import customer
    if customer.account():
        raise ValueError("Buying is turned off here: CostLens only reads this customer's account.")
    import boto3
    from botocore.config import Config
    return boto3.client("savingsplans", region_name="us-east-1", config=Config(connect_timeout=5, read_timeout=20, retries={"max_attempts": 1}))  # one try: a purchase is never repeated blindly
