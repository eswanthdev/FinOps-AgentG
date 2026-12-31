"""Coverage policy: CostLens keeps the Savings Plans coverage of an account at a target (owner's decision, 30 December 2026).

Once a day, for each kind of plan with a policy that is not off, CostLens asks AWS's Purchase Analyzer what hourly commitment
reaches the target coverage, and buys it only when every rail holds:

- Only the wide plans: Compute and Database Savings Plans. Never a reservation, never an EC2 Instance plan.
- Watch first. In watch mode the check writes down what it would buy and buys nothing.
- Buying is switched on by an administrator who types the monthly cap again. Their name is kept with every purchase.
- A minimum estimated utilization: an amount is bought only when an AWS analysis of that amount, or of a larger one, gives the
  new plan at least that utilization. A smaller commitment is never used less than a larger one, so a capped amount keeps the proof.
- Caps: the largest single purchase, the most added in a calendar month, and the operator's limit for any purchase in CostLens.
- One purchase a day at most for each kind of plan, and none until a week of data exists in which the plans held did not change.
  The look-back period starts the day after the last plan started or ended, so a new plan is in every hour that is measured and
  the same gap is never bought twice.
- A purchase whose outcome AWS did not tell stops the policy until the inventory shows what happened.
- Waste first (owner's decision, 31 December 2026): what the open Optimize recommendations would remove of the use this kind of plan
  pays for is held back from the amount, whole (query/waste_first.py). When the open fixes are as large as the amount, nothing is
  bought, and when they cannot be read, nothing is bought that day.

The purchase itself is made in purchases.py, the one place that buys. Nothing here is an agent tool, and every figure in a check
comes from AWS's analysis. Money is exact decimal text.
"""
from __future__ import annotations

import json
import re
import uuid
from datetime import date, datetime, timedelta
from decimal import ROUND_FLOOR, Decimal, InvalidOperation

from . import purchases

PLANS = {"COMPUTE_SP": ("Compute", "EC2Instance"), "DATABASE_SP": ("Database",)}  # the plans whose start or end changes what this policy measures
MODES = ("off", "watch", "buy")
DEFAULTS = {"target_coverage": 90, "min_utilization": 95, "term": "ONE_YEAR", "payment": "NO_UPFRONT", "wait_days": 7}
FIELDS = {"plan_type", "mode", "target_coverage", "min_utilization", "term", "payment", "max_purchase", "max_month", "wait_days"}
STEP = Decimal("0.001")
LOOKBACK_DAYS, MAX_ROUNDS, GIVE_UP_HOURS, UNKNOWN_DAYS, ENDING_DAYS = 30, 3, 6, 2, 30
COUNTED = ("bought", "queued", "unknown", "asked")  # orders that may have become a commitment
AMOUNT = re.compile(r"\d{1,4}(\.\d{1,3})?")


def _whole(raw: dict, key: str, low: int, high: int, what: str) -> int:
    value = raw.get(key, DEFAULTS[key])
    if isinstance(value, bool) or not isinstance(value, int) or not low <= value <= high:
        raise ValueError(f"{what} must be a whole number from {low} to {high}.")
    return value


def _amount(raw: dict, key: str, what: str, default: Decimal) -> Decimal:
    typed = raw.get(key)
    if typed in (None, ""):
        return default.quantize(STEP, ROUND_FLOOR)
    try:
        found = Decimal(typed.strip()) if isinstance(typed, str) and AMOUNT.fullmatch(typed.strip()) else None
    except InvalidOperation:
        found = None
    if found is None or found < STEP:
        raise ValueError(f"{what} must be an amount such as 0.050: at least $0.001 an hour, with at most three decimals.")
    return found.quantize(STEP)


def check(raw) -> dict:
    """One policy with only known parts, or a ValueError that says what to change."""
    if not isinstance(raw, dict) or set(raw) - FIELDS:
        raise ValueError("unknown part in the policy")
    plan, mode = raw.get("plan_type"), raw.get("mode")
    if plan not in PLANS:
        raise ValueError("A coverage policy is for Compute Savings Plans or Database Savings Plans.")
    if mode not in MODES:
        raise ValueError("mode must be one of " + ", ".join(MODES))
    term, payment = raw.get("term") or DEFAULTS["term"], raw.get("payment") or DEFAULTS["payment"]
    if term not in purchases.TERMS or payment not in purchases.PAYMENTS:
        raise ValueError("Choose a term and a payment option.")
    if plan == "DATABASE_SP" and (term, payment) != ("ONE_YEAR", "NO_UPFRONT"):
        raise ValueError("The policy buys a Database Savings Plan for 1 year with no upfront payment.")
    most = purchases.limit()
    one = _amount(raw, "max_purchase", "The largest purchase", most)
    if one > most:
        raise ValueError(f"The largest purchase is above the limit of ${most} an hour that is set for purchases in CostLens.")
    return {"plan_type": plan, "mode": mode, "settings": {
        "target_coverage": _whole(raw, "target_coverage", 10, 100, "The target coverage"), "min_utilization": _whole(raw, "min_utilization", 50, 100, "The minimum estimated utilization"),
        "term": term, "payment": payment, "max_purchase": str(one), "max_month": str(_amount(raw, "max_month", "The most in a month", one)),
        "wait_days": _whole(raw, "wait_days", 7, 30, "The days to wait")}}


def save(conn, user: str, raw, confirm, now: str) -> dict:
    """Keeps one policy. Switching buying on, or changing a policy that buys, needs the monthly cap typed again."""
    valid = check(raw)
    if valid["mode"] == "buy":
        if not purchases.enabled():
            raise purchases.NotAllowed("Buying is switched off in CostLens.")
        if not isinstance(confirm, str) or confirm.strip() != valid["settings"]["max_month"]:
            raise ValueError(f"To let CostLens buy by itself, type the most it may add in a month exactly: {valid['settings']['max_month']}")
    conn.execute("INSERT INTO sp_policies(plan_type, mode, settings_json, state_json, updated_by, updated_at) VALUES (?,?,?,?,?,?) "
                 "ON CONFLICT(plan_type) DO UPDATE SET mode = excluded.mode, settings_json = excluded.settings_json, state_json = excluded.state_json, "
                 "updated_by = excluded.updated_by, updated_at = excluded.updated_at",
                 (valid["plan_type"], valid["mode"], json.dumps(valid["settings"], sort_keys=True), "{}", user, now))  # a new check starts with the new settings
    conn.commit()
    return valid


def _defaults() -> dict:
    most = str(purchases.limit().quantize(STEP, ROUND_FLOOR))
    return {**DEFAULTS, "max_purchase": most, "max_month": most}


def listing(conn) -> list[dict]:
    """Both policies as they stand; one that was never saved is off, with the defaults."""
    kept = {r["plan_type"]: r for r in conn.execute("SELECT * FROM sp_policies").fetchall()}
    out = []
    for plan in PLANS:
        r = kept.get(plan)
        state = json.loads(r["state_json"]) if r else {}
        out.append({"plan_type": plan, "mode": r["mode"] if r else "off", "settings": json.loads(r["settings_json"]) if r else _defaults(),
                    "updated_by": r["updated_by"] if r else "", "updated_at": r["updated_at"] if r else "", "analysis_running": bool(state.get("analysis_id")),
                    "checked_day": state.get("day") or ""})
    return out


def checks(conn, limit: int = 60) -> list[dict]:
    rows = conn.execute("SELECT * FROM sp_policy_checks ORDER BY id DESC LIMIT ?", (limit,)).fetchall()
    return [{"plan_type": r["plan_type"], "day": r["day"], "result": r["result"], "detail": json.loads(r["detail_json"]), "token": r["token"], "created_at": r["created_at"]} for r in rows]


def active(conn) -> bool:
    return conn.execute("SELECT 1 FROM sp_policies WHERE mode <> 'off' LIMIT 1").fetchone() is not None


# ---------------------------------------------------------------------------------------------------------------- the daily check
def _text(value: Decimal) -> str:
    return str(value.quantize(STEP, ROUND_FLOOR))


def _dec(value) -> Decimal | None:
    try:
        return Decimal(str(value)) if value is not None and not isinstance(value, bool) else None
    except InvalidOperation:
        return None


def _day(value) -> date | None:
    try:
        return date.fromisoformat(str(value)[:10])
    except ValueError:
        return None


def inventory(client) -> list[dict]:
    """Every Savings Plan AWS lists for the account, read fresh: kind, state, first and last day, hourly commitment."""
    found, token = [], None
    for _ in range(20):
        page = client.describe_savings_plans(maxResults=100, **({"nextToken": token} if token else {}))
        found += [{"kind": p.get("savingsPlanType"), "state": (p.get("state") or "").lower(), "start": _day(p.get("start")), "end": _day(p.get("end")),
                   "commitment": _dec(p.get("commitment")) or Decimal(0)} for p in page.get("savingsPlans") or []]
        token = page.get("nextToken")
        if not token:
            return found
    raise ValueError("AWS lists more Savings Plans than CostLens reads in one check.")


def changes(found: list[dict], kinds: tuple, today: date) -> dict:
    """What the plans held say about the measuring: the last day they changed, any plan still to start, and those ending soon."""
    mine = [p for p in found if p["kind"] in kinds]
    days = [p["start"] for p in mine if p["state"] in ("active", "payment-pending") and p["start"]]
    days += [p["end"] for p in mine if p["state"] in ("retired", "returned", "active") and p["end"]]
    ending = [p for p in mine if p["state"] == "active" and p["end"] and today <= p["end"] <= today + timedelta(days=ENDING_DAYS)]
    return {"last": max((d for d in days if d <= today), default=None), "queued": [p for p in mine if p["state"] == "queued"],
            "ending": {"plans": len(ending), "hourly": _text(sum((p["commitment"] for p in ending), Decimal(0))), "first": min(p["end"] for p in ending).isoformat()} if ending else None}


def _orders(conn, plan: str) -> list[dict]:
    return [o for o in purchases.by_policy(conn) if o["order"].get("plan_type") == plan]


def bought_this_month(conn, plan: str, today: date) -> Decimal:
    return sum((Decimal(o["order"]["hourly_commitment"]) for o in _orders(conn, plan) if o["status"] in COUNTED and o["created_at"][:7] == today.isoformat()[:7]), Decimal(0))


def _finish(conn, plan: str, today: date, result: str, detail: dict, now: str, token: str = "") -> str:
    conn.execute("INSERT INTO sp_policy_checks(plan_type, day, result, detail_json, token, created_at) VALUES (?,?,?,?,?,?)",
                 (plan, today.isoformat(), result, json.dumps(detail, sort_keys=True), token, now))
    conn.execute("UPDATE sp_policies SET state_json = ? WHERE plan_type = ?", (json.dumps({"day": today.isoformat()}), plan))
    conn.commit()
    return result


def _keep(conn, plan: str, state: dict) -> None:
    conn.execute("UPDATE sp_policies SET state_json = ? WHERE plan_type = ?", (json.dumps(state, sort_keys=True), plan))
    conn.commit()


def _said(exc: Exception) -> str:
    return str(exc)[:300] if isinstance(exc, (ValueError, purchases.NotAllowed)) else type(exc).__name__


def _ask(console, plan: str, s: dict, start: str, end: str, amount: str | None) -> str:
    raw = {"plan_type": plan, "term": s["term"], "payment": s["payment"], "start": start, "end": end}
    raw.update({"mode": "custom", "hourly_commitment": amount} if amount else {"mode": "coverage", "target_coverage": s["target_coverage"]})
    found = console.analyze(raw).get("analysis_id")
    if not found:
        raise ValueError("AWS started no analysis.")
    return found


def _start(conn, console, sp_client, plan: str, s: dict, today: date, now: datetime) -> str:
    stamp, base = now.isoformat(timespec="seconds"), {"target": s["target_coverage"], "floor": s["min_utilization"]}
    recent = [o for o in _orders(conn, plan) if o["status"] in ("unknown", "asked") and (_day(o["created_at"]) or today) >= today - timedelta(days=UNKNOWN_DAYS)]
    if recent:
        return _finish(conn, plan, today, "stopped", {**base, "message": "AWS did not say whether the last purchase went through. Look at Inventory. The policy checks again when the inventory shows what happened."}, stamp)
    try:
        held = changes(inventory(sp_client), PLANS[plan], today)
    except Exception as exc:  # noqa: BLE001 - without the inventory nothing is measured and nothing is bought
        return _finish(conn, plan, today, "stopped", {**base, "message": "CostLens could not read the Savings Plans this account holds, so it did not check. " + _said(exc)}, stamp)
    base["ending"] = held["ending"]
    if held["queued"]:
        return _finish(conn, plan, today, "waiting", {**base, "message": "A Savings Plan is queued to start on a later date. The policy waits until it has started."}, stamp)
    start = max(today - timedelta(days=LOOKBACK_DAYS), held["last"] + timedelta(days=1) if held["last"] else date.min)
    if (today - start).days < s["wait_days"]:
        ready = start + timedelta(days=s["wait_days"])
        return _finish(conn, plan, today, "waiting", {**base, "changed": held["last"].isoformat(), "ready": ready.isoformat(),
                                                      "message": f"The plans held changed on {held['last'].isoformat()}. The policy measures again from {ready.isoformat()}, when {s['wait_days']} days of use with these plans exist."}, stamp)
    left = Decimal(s["max_month"]) - bought_this_month(conn, plan, today)
    if left < STEP:
        return _finish(conn, plan, today, "capped", {**base, "message": f"The policy already added ${s['max_month']} an hour this month, which is its monthly cap."}, stamp)
    try:
        asked = _ask(console, plan, s, start.isoformat(), today.isoformat(), None)
    except Exception as exc:  # noqa: BLE001 - AWS or the Cost Explorer request limit said no; tomorrow's check asks again
        return _finish(conn, plan, today, "failed", {**base, "message": "AWS did not start the analysis. " + _said(exc)}, stamp)
    _keep(conn, plan, {"day": today.isoformat(), "analysis_id": asked, "round": 1, "started": stamp, "start": start.isoformat(), "end": today.isoformat(), "ids": [asked], "tried": [], "ending": held["ending"]})
    return "analysis started"


def _decide(conn, console, buyer, policy: dict, state: dict, today: date, now: datetime, waste=None) -> str:
    plan, s, stamp = policy["plan_type"], policy["settings"], now.isoformat(timespec="seconds")
    base = {"target": s["target_coverage"], "floor": s["min_utilization"], "lookback": [state.get("start"), state.get("end")], "analyses": state.get("ids") or [], "tried": state.get("tried") or [], "ending": state.get("ending")}
    try:
        found = console.analysis(state["analysis_id"])
    except Exception as exc:  # noqa: BLE001
        return _finish(conn, plan, today, "failed", {**base, "message": "AWS did not give the analysis. " + _said(exc)}, stamp)
    if found.get("status") not in ("SUCCEEDED", "FAILED"):
        started = datetime.fromisoformat(state["started"])
        if now - started > timedelta(hours=GIVE_UP_HOURS):
            return _finish(conn, plan, today, "failed", {**base, "message": f"AWS did not finish the analysis in {GIVE_UP_HOURS} hours."}, stamp)
        return "analysis running"
    if found["status"] == "FAILED":
        nothing = found.get("error_code") == "NO_USAGE_FOUND"
        return _finish(conn, plan, today, "nothing" if nothing else "failed", {**base, "message": found.get("error") or "AWS could not finish the analysis."}, stamp)
    m = found.get("summary") or {}
    first = state.get("round", 1) == 1
    now_pct, with_pct, used = _dec(m.get("current_coverage_pct")), _dec(m.get("estimated_coverage_pct")), _dec(m.get("estimated_utilization_pct"))
    analysed = Decimal(state["asked"]) if state.get("asked") else _dec(m.get("hourly_commitment_usd"))
    base.update({"coverage_now": float(now_pct) if now_pct is not None else None, "coverage_with": float(with_pct) if with_pct is not None else None,
                 "utilization_with": float(used) if used is not None else None, "analysed": _text(analysed) if analysed else None, "monthly_savings": m.get("estimated_monthly_savings_usd")})
    if first and now_pct is not None and now_pct >= s["target_coverage"]:
        return _finish(conn, plan, today, "met", {**base, "message": f"Coverage is {now_pct}%, at or above the target of {s['target_coverage']}%."}, stamp)
    if analysed is None or analysed < STEP:
        return _finish(conn, plan, today, "met" if first else "floor", {**base, "message": "AWS's analysis gives no amount to buy for this target."}, stamp)
    if used is None:
        return _finish(conn, plan, today, "failed", {**base, "message": "AWS's analysis gave no estimated utilization for the new plan, so nothing was bought."}, stamp)
    if used < s["min_utilization"]:
        tried = base["tried"] + [{"amount": _text(analysed), "utilization": float(used)}]
        smaller = min((analysed * used / s["min_utilization"]).quantize(STEP, ROUND_FLOOR), analysed - STEP)
        if state.get("round", 1) >= MAX_ROUNDS or smaller < STEP:
            return _finish(conn, plan, today, "floor", {**base, "tried": tried, "message": f"No amount reached the minimum estimated utilization of {s['min_utilization']}%: ${_text(analysed)} an hour has an estimated utilization of {used}%. Use in this account moves too much for this minimum."}, stamp)
        try:
            asked = _ask(console, plan, s, state["start"], state["end"], _text(smaller))
        except Exception as exc:  # noqa: BLE001
            return _finish(conn, plan, today, "failed", {**base, "tried": tried, "message": "AWS did not start the analysis of a smaller amount. " + _said(exc)}, stamp)
        _keep(conn, plan, {**state, "analysis_id": asked, "round": state.get("round", 1) + 1, "started": stamp, "asked": _text(smaller), "ids": base["analyses"] + [asked], "tried": tried})
        return "analysis of a smaller amount started"
    held = Decimal(0)
    if waste is not None:  # waste first: use that open fixes would remove is not committed to
        try:
            held = max(Decimal(waste(plan)), Decimal(0))
        except Exception as exc:  # noqa: BLE001 - without the open fixes the amount is not known to be safe
            return _finish(conn, plan, today, "failed", {**base, "message": "CostLens could not read the open Optimize recommendations, so it bought nothing. " + _said(exc)}, stamp)
    wanted = analysed - held
    base["open_fixes_hourly"] = _text(held)
    if held and wanted < STEP:
        return _finish(conn, plan, today, "fix_first", {**base, "message": f"Open Optimize recommendations would remove up to ${_text(held)} an hour of the use this plan pays for, as much as the ${_text(analysed)} an hour AWS's analysis gives. Nothing was bought. Fix them, or decide to keep those resources, and the policy measures again."}, stamp)
    caps = {"purchase": Decimal(s["max_purchase"]), "month": Decimal(s["max_month"]) - bought_this_month(conn, plan, today), "limit": purchases.limit()}
    amount = min(wanted, *caps.values()).quantize(STEP, ROUND_FLOOR)
    capped = next((name for name, value in caps.items() if value < wanted and value.quantize(STEP, ROUND_FLOOR) == amount), None)
    base.update({"amount": _text(amount), "capped_by": capped})
    if amount < STEP:
        return _finish(conn, plan, today, "capped", {**base, "message": f"The policy already added ${s['max_month']} an hour this month, which is its monthly cap."}, stamp)
    less = f", after holding back ${_text(held)} an hour that open Optimize recommendations would remove" if held else ""
    order = {"plan_type": plan, "term": s["term"], "payment": s["payment"], "hourly_commitment": _text(amount)}
    base["totals"] = purchases.totals(purchases.check(order, today))
    if policy["mode"] != "buy":
        return _finish(conn, plan, today, "would_buy", {**base, "message": f"The policy would buy ${_text(amount)} an hour{less}. It only watches, so nothing was bought."}, stamp)
    token = str(uuid.uuid5(uuid.NAMESPACE_URL, f"costlens-coverage-policy/{plan}/{today.isoformat()}"))  # one purchase a day for each kind of plan, whatever happens
    try:
        bought = purchases.buy_for_policy(conn, buyer(), order, token, policy["updated_by"], today, stamp)
    except purchases.NotAllowed as exc:
        return _finish(conn, plan, today, "stopped", {**base, "message": str(exc)[:300]}, stamp)
    except Exception as exc:  # noqa: BLE001 - the order's own record says how far it got
        row = conn.execute("SELECT status FROM sp_purchases WHERE token = ?", (token,)).fetchone()
        result = row["status"] if row and row["status"] in ("refused", "unknown") else "stopped"
        return _finish(conn, plan, today, result, {**base, "message": _said(exc)}, stamp, token if row else "")
    return _finish(conn, plan, today, "bought", {**base, "savings_plan_id": bought["savings_plan_id"], "message": f"The policy bought ${_text(amount)} an hour{less}."}, stamp, token)


def check_all(conn, console, today: date, now: datetime, sp_client=None, buyer=None, waste=None) -> dict:
    """One pass over every policy that is not off: start today's analysis, or read the one that is running and act on it.
    waste(plan_type) gives the hourly amount open Optimize recommendations would remove; the daily job always passes it."""
    done = {}
    for policy in listing(conn):
        if policy["mode"] == "off":
            continue
        plan = policy["plan_type"]
        state = json.loads(conn.execute("SELECT state_json FROM sp_policies WHERE plan_type = ?", (plan,)).fetchone()["state_json"])
        if state.get("analysis_id"):
            done[plan] = _decide(conn, console, buyer or purchases.client, policy, state, today, now, waste)
        elif state.get("day") == today.isoformat():
            done[plan] = "checked today"
        else:
            done[plan] = _start(conn, console, sp_client or console.sp_api, plan, policy["settings"], today, now)
    return done
