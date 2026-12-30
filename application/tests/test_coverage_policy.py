"""The coverage policy: a daily check that keeps Savings Plans coverage at a target, with every rail. No AWS access in tests."""
import json
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal

import pytest

from costlens import store
from costlens.workflow import coverage_policy as policy
from costlens.workflow import purchases

from .test_purchases import Aws
from .test_server import call, server  # noqa: F401 - fixtures

DAY = date(2026, 12, 30)
NOW = datetime(2026, 12, 30, 3, 9, tzinfo=timezone.utc)


def plan(kind="Compute", state="active", start="2026-01-10", end="2027-01-10", commitment="0.020"):
    return {"savingsPlanType": kind, "state": state, "start": start + "T00:00:00.000Z", "end": end + "T00:00:00.000Z", "commitment": commitment}


def answer(now=60.0, after=90.0, used=97.0, hourly=0.04):
    return {"status": "SUCCEEDED", "summary": {"current_coverage_pct": now, "estimated_coverage_pct": after, "estimated_utilization_pct": used,
                                                 "hourly_commitment_usd": hourly, "estimated_monthly_savings_usd": 5.5}}


class Console:
    """Stands in for the Commitments console: it starts analyses and gives the answers a test prepared, in order."""

    def __init__(self, answers=(), held=(), refuse=None):
        self.answers, self.asked, self.refuse = list(answers), [], refuse
        self.sp_api = type("Plans", (), {"describe_savings_plans": lambda _self, **kw: {"savingsPlans": list(held)}})()

    def analyze(self, raw):
        if self.refuse:
            raise self.refuse
        self.asked.append(raw)
        return {"analysis_id": f"analysis-{len(self.asked)}"}

    def analysis(self, analysis_id):
        return self.answers[int(analysis_id.rsplit("-", 1)[1]) - 1]


def db(tmp_path):
    return store.connect(tmp_path / "t.sqlite")


def setup(conn, mode="watch", **more):
    raw = {"plan_type": "COMPUTE_SP", "mode": mode, **more}
    return policy.save(conn, "eswanth", raw, policy.check(raw)["settings"]["max_month"] if mode == "buy" else None, "2026-12-30T03:00:00+00:00")


def run(conn, console, aws=None, day=DAY, now=NOW):
    return policy.check_all(conn, console, day, now, buyer=lambda: aws)["COMPUTE_SP"]


def last(conn):
    found = policy.checks(conn)[0]
    return found["result"], found["detail"]


def test_a_policy_has_only_known_parts_and_stays_under_the_limit():
    assert policy.check({"plan_type": "COMPUTE_SP", "mode": "watch"})["settings"] == {
        "target_coverage": 90, "min_utilization": 95, "term": "ONE_YEAR", "payment": "NO_UPFRONT", "max_purchase": "0.100", "max_month": "0.100", "wait_days": 7}
    for bad, said in (({"plan_type": "EC2_INSTANCE_SP", "mode": "watch"}, "Compute Savings Plans or Database"), ({"plan_type": "COMPUTE_SP", "mode": "always"}, "mode"),
                      ({"plan_type": "COMPUTE_SP", "mode": "watch", "max_purchase": "0.5"}, "above the limit"), ({"plan_type": "COMPUTE_SP", "mode": "watch", "target_coverage": 101}, "target coverage"),
                      ({"plan_type": "COMPUTE_SP", "mode": "watch", "min_utilization": "95"}, "minimum estimated utilization"), ({"plan_type": "COMPUTE_SP", "mode": "watch", "wait_days": 3}, "days to wait"),
                      ({"plan_type": "DATABASE_SP", "mode": "watch", "term": "THREE_YEARS"}, "1 year with no upfront"), ({"plan_type": "COMPUTE_SP", "mode": "watch", "sql": "x"}, "unknown part"),
                      ({"plan_type": "COMPUTE_SP", "mode": "watch", "max_month": "1e3"}, "most in a month")):
        with pytest.raises(ValueError, match=said):
            policy.check(bad)


def test_buying_by_itself_needs_the_monthly_cap_typed_again(tmp_path, monkeypatch):
    conn, raw = db(tmp_path), {"plan_type": "COMPUTE_SP", "mode": "buy", "max_purchase": "0.020", "max_month": "0.050"}
    for typed in (None, "", "0.05", "0.020"):
        with pytest.raises(ValueError, match="type the most it may add in a month exactly: 0.050"):
            policy.save(conn, "eswanth", raw, typed, "t")
    assert not policy.active(conn)
    policy.save(conn, "eswanth", {**raw, "mode": "watch"}, None, "t")  # watching needs no confirmation
    policy.save(conn, "eswanth", raw, "0.050", "t")
    kept = policy.listing(conn)
    assert [(p["plan_type"], p["mode"], p["updated_by"]) for p in kept] == [("COMPUTE_SP", "buy", "eswanth"), ("DATABASE_SP", "off", "")] and policy.active(conn)
    monkeypatch.setenv("COSTLENS_BUY_SAVINGS_PLANS", "off")
    with pytest.raises(purchases.NotAllowed):
        policy.save(conn, "eswanth", raw, "0.050", "t")


def test_watching_says_what_it_would_buy_and_buys_nothing(tmp_path):
    conn, console, aws = db(tmp_path), Console([answer()]), Aws()
    setup(conn)
    assert run(conn, console, aws) == "analysis started" and policy.checks(conn) == []
    assert console.asked == [{"plan_type": "COMPUTE_SP", "term": "ONE_YEAR", "payment": "NO_UPFRONT", "start": "2026-11-30", "end": "2026-12-30", "mode": "coverage", "target_coverage": 90}]
    assert run(conn, console, aws) == "would_buy"
    result, d = last(conn)
    assert (result, d["amount"], d["analysed"], d["coverage_now"], d["coverage_with"], d["utilization_with"], d["capped_by"], d["totals"]["total_usd"]) == ("would_buy", "0.040", "0.040", 60.0, 90.0, 97.0, None, "350.40")
    assert aws.bought == [] and purchases.listing(conn) == []
    assert run(conn, console, aws) == "checked today" and len(console.asked) == 1  # one check a day
    assert run(conn, Console([answer()]), aws, DAY + timedelta(days=1), NOW + timedelta(days=1)) == "analysis started"


def test_buying_stays_under_every_cap_and_is_written_down(tmp_path):
    conn, console, aws = db(tmp_path), Console([answer(hourly=0.09)]), Aws()
    setup(conn, "buy", max_purchase="0.030", max_month="0.050")
    run(conn, console, aws)
    assert run(conn, console, aws) == "bought"
    result, d = last(conn)
    assert (d["amount"], d["analysed"], d["capped_by"], d["savings_plan_id"]) == ("0.030", "0.090", "purchase", "sp-123")
    assert [b["commitment"] for b in aws.bought] == ["0.030"] and "purchaseTime" not in aws.bought[0]
    bought = purchases.listing(conn)[0]
    assert (bought["user"], bought["status"], bought["order"]["plan_type"]) == ("coverage policy (switched on by eswanth)", "bought", "COMPUTE_SP")
    assert policy.bought_this_month(conn, "COMPUTE_SP", DAY) == Decimal("0.030") and policy.bought_this_month(conn, "DATABASE_SP", DAY) == 0
    # the next day the new plan is in the inventory, so the policy waits a week before it measures again
    held = [plan(start="2026-12-30", commitment="0.030")]
    assert run(conn, Console([answer()], held), aws, DAY + timedelta(days=1), NOW + timedelta(days=1)) == "waiting"
    assert last(conn)[1]["ready"] == "2027-01-07" and len(aws.bought) == 1
    # a week later it measures only the days since the purchase; the month's cap is new in January
    later = Console([answer(hourly=0.09)], held)
    assert run(conn, later, aws, date(2027, 1, 7), NOW + timedelta(days=8)) == "analysis started" and later.asked[0]["start"] == "2026-12-31"
    assert run(conn, later, aws, date(2027, 1, 7), NOW + timedelta(days=8)) == "bought" and len(aws.bought) == 2


def test_the_monthly_cap_lowers_and_then_stops_purchases(tmp_path):
    conn, aws = db(tmp_path), Aws()
    setup(conn, "buy", max_purchase="0.030", max_month="0.040")
    purchases.buy_for_policy(conn, aws, {"plan_type": "COMPUTE_SP", "term": "ONE_YEAR", "payment": "NO_UPFRONT", "hourly_commitment": "0.030"}, "0a1b2c3d-1111-2222-3333-444455556666", "eswanth", DAY, "2026-12-05T00:00:00+00:00")
    console = Console([answer(hourly=0.09)])
    run(conn, console, aws)
    assert run(conn, console, aws) == "bought" and last(conn)[1]["amount"] == "0.010" and last(conn)[1]["capped_by"] == "month"
    conn.execute("UPDATE sp_policies SET state_json = '{}'")
    spent = Console([answer()])
    assert run(conn, spent, aws) == "capped" and spent.asked == []  # no analysis is paid for when nothing may be bought


def test_an_amount_used_too_little_is_made_smaller_or_not_bought(tmp_path):
    conn, aws = db(tmp_path), Aws()
    setup(conn, "buy")
    console = Console([answer(used=80.0, hourly=0.05), answer(now=60.0, after=84.0, used=96.0, hourly=0.042)])
    assert [run(conn, console, aws) for _ in range(3)] == ["analysis started", "analysis of a smaller amount started", "bought"]
    assert console.asked[1]["mode"] == "custom" and console.asked[1]["hourly_commitment"] == "0.042" and console.asked[1]["start"] == console.asked[0]["start"]
    result, d = last(conn)
    assert (d["amount"], d["utilization_with"], d["tried"], len(d["analyses"])) == ("0.042", 96.0, [{"amount": "0.050", "utilization": 80.0}], 2)
    conn.execute("UPDATE sp_policies SET state_json = '{}'")
    never = Console([answer(used=50.0, hourly=0.05), answer(used=60.0), answer(used=70.0)])
    assert [run(conn, never, aws) for _ in range(4)][-1] == "floor" and len(never.asked) == 3 and len(aws.bought) == 1
    assert "No amount reached the minimum estimated utilization of 95%" in last(conn)[1]["message"]


def test_nothing_is_bought_when_the_target_is_met_or_aws_gives_no_answer(tmp_path):
    conn, aws = db(tmp_path), Aws()
    setup(conn, "buy")
    for console, result in ((Console([answer(now=93.0, hourly=0.0)]), "met"), (Console([{"status": "FAILED", "error_code": "NO_USAGE_FOUND", "error": "AWS found no usage"}]), "nothing"),
                            (Console([{"status": "FAILED", "error_code": "INTERNAL_FAILURE", "error": "AWS could not finish"}]), "failed"), (Console([answer(used=None)]), "failed"),
                            (Console(held=[plan(state="queued", start="2027-02-01")]), "waiting"), (Console(refuse=ValueError("The monthly limit of Cost Explorer requests is reached.")), "failed")):
        conn.execute("UPDATE sp_policies SET state_json = '{}'")
        run(conn, console, aws)
        if not policy.checks(conn) or policy.checks(conn)[0]["result"] != result:
            run(conn, console, aws)
        assert last(conn)[0] == result
    conn.execute("UPDATE sp_policies SET state_json = '{}'")
    slow = Console([{"status": "PROCESSING"}])
    assert [run(conn, slow, aws), run(conn, slow, aws), run(conn, slow, aws, now=NOW + timedelta(hours=7))] == ["analysis started", "analysis running", "failed"]
    assert aws.bought == [] and purchases.listing(conn) == []


def test_an_unknown_outcome_stops_the_policy_until_the_inventory_tells(tmp_path, monkeypatch):
    conn = db(tmp_path)
    setup(conn, "buy")
    console = Console([answer()])
    run(conn, console, Aws(fail=TimeoutError("no answer")))
    assert run(conn, console, Aws(fail=TimeoutError("no answer"))) == "unknown" and purchases.listing(conn)[0]["status"] == "unknown"
    again, aws = Console([answer()]), Aws()
    assert run(conn, again, aws, DAY + timedelta(days=1), NOW + timedelta(days=1)) == "stopped" and again.asked == [] and aws.bought == []
    assert run(conn, again, aws, DAY + timedelta(days=3), NOW + timedelta(days=3)) == "analysis started"  # the inventory decides from here
    conn.execute("UPDATE sp_policies SET state_json = '{}'")
    off = Console([answer()])
    run(conn, off, aws, DAY + timedelta(days=4), NOW + timedelta(days=4))
    monkeypatch.setenv("COSTLENS_BUY_SAVINGS_PLANS", "off")  # the operator switched buying off after the policy was set
    assert run(conn, off, aws, DAY + timedelta(days=4), NOW + timedelta(days=4)) == "stopped" and aws.bought == []


def test_plans_that_started_or_ended_move_the_start_of_the_measuring():
    held = policy.inventory(type("Plans", (), {"describe_savings_plans": lambda self, **kw: {"savingsPlans": [
        plan(start="2026-12-20", end="2027-12-20"), plan("EC2Instance", "retired", "2025-12-22", "2026-12-22"), plan("Database", start="2026-12-29"), plan("Compute", "active", "2026-01-05", "2027-01-05", "0.015")]}})())
    found = policy.changes(held, policy.PLANS["COMPUTE_SP"], DAY)
    assert (found["last"], found["queued"], found["ending"]) == (date(2026, 12, 22), [], {"plans": 1, "hourly": "0.015", "first": "2027-01-05"})
    assert policy.changes(held, policy.PLANS["DATABASE_SP"], DAY)["last"] == date(2026, 12, 29)


def test_the_policy_buys_only_wide_plans_that_start_now(tmp_path):
    conn, aws, token = db(tmp_path), Aws(), "0a1b2c3d-1111-2222-3333-444455556666"
    order = {"plan_type": "COMPUTE_SP", "term": "ONE_YEAR", "payment": "NO_UPFRONT", "hourly_commitment": "0.010"}
    for bad in ({**order, "plan_type": "EC2_INSTANCE_SP", "region": "us-east-1", "instance_family": "m5"}, {**order, "plan_type": "SAGEMAKER_SP"}, {**order, "start": "2027-02-01"}):
        with pytest.raises(purchases.NotAllowed):
            purchases.buy_for_policy(conn, aws, bad, token, "eswanth", DAY, "t")
    with pytest.raises(purchases.NotAllowed):
        purchases.buy_for_policy(conn, aws, order, token, "", DAY, "t")
    with pytest.raises(ValueError, match="above the limit"):
        purchases.buy_for_policy(conn, aws, {**order, "hourly_commitment": "0.500"}, token, "eswanth", DAY, "t")
    assert aws.bought == []


def test_only_an_administrator_sets_the_policy_through_the_routes(server, monkeypatch):  # noqa: F811
    from costlens import server as app
    body = {"policy": {"plan_type": "COMPUTE_SP", "mode": "buy", "max_month": "0.050", "max_purchase": "0.050"}, "confirm": "0.050"}
    monkeypatch.setattr(app.cloud_app, "enabled", lambda: True)
    monkeypatch.setattr(app, "may_buy", lambda: False)
    assert call(server, "POST", "/api/commitments/policy", body)[0] == 403
    listed = call(server, "GET", "/api/commitments/policy")[1]
    assert (listed["can_buy"], [p["mode"] for p in listed["policies"]], listed["checks"]) == (False, ["off", "off"], [])
    monkeypatch.setattr(app, "may_buy", lambda: True)
    assert call(server, "POST", "/api/commitments/policy", {**body, "confirm": "0.05"})[0] == 400
    status, saved, _ = call(server, "POST", "/api/commitments/policy", body)
    assert status == 200 and [(p["mode"], p["settings"]["max_month"]) for p in saved["policies"]][0] == ("buy", "0.050")
    assert json.dumps(saved["policies"][0]["settings"], sort_keys=True) == json.dumps(policy.check(body["policy"])["settings"], sort_keys=True)


def test_the_policy_is_not_an_agent_tool_and_is_a_daily_job():
    from costlens import jobs
    from costlens.agent import cloud_tools
    from costlens.workflow import tools as workflow_tools
    assert not [n for n in set(cloud_tools.NAMES) | set(workflow_tools.FIELDS) if "policy" in n and "coverage" in n]
    assert "coverage_policy" not in open(cloud_tools.__file__).read() and jobs.group_of("coverage_policy") == "aws"


from .test_kpi_tracker import needs_browser  # noqa: E402
from .test_ui import app_url, browser, page, playwright  # noqa: E402,F401 - fixtures


@needs_browser
def test_the_policy_page_shows_the_last_check_and_asks_for_the_cap_before_it_buys(page):  # noqa: F811
    import os
    detail = {"target": 90, "floor": 95, "coverage_now": 61.5, "coverage_with": 90.0, "utilization_with": 97.2, "amount": "0.040", "analysed": "0.040", "totals": {"total_usd": "350.40"},
              "message": "The policy would buy $0.040 an hour. It only watches, so nothing was bought.", "ending": {"plans": 1, "hourly": "0.015", "first": "2027-01-05"}}
    info = {"enabled": True, "can_buy": True, "limit_usd": "0.10", "policies": [
        {"plan_type": "COMPUTE_SP", "mode": "watch", "settings": policy.check({"plan_type": "COMPUTE_SP", "mode": "watch"})["settings"], "updated_by": "eswanth", "updated_at": "t", "analysis_running": False, "checked_day": "2026-12-30"},
        {"plan_type": "DATABASE_SP", "mode": "off", "settings": policy.check({"plan_type": "DATABASE_SP", "mode": "off"})["settings"], "updated_by": "", "updated_at": "", "analysis_running": False, "checked_day": ""}],
        "checks": [{"plan_type": "COMPUTE_SP", "day": "2026-12-30", "result": "would_buy", "detail": detail, "token": "", "created_at": "2026-12-30T04:09:00+00:00"}]}
    sent = []

    def routes(route):
        if route.request.method == "POST":
            sent.append(json.loads(route.request.post_data))
            if sent[-1]["confirm"] != sent[-1]["policy"]["max_month"]:
                return route.fulfill(status=400, content_type="application/json", body=json.dumps({"error": "To let CostLens buy by itself, type the most it may add in a month exactly: 0.050"}))
            info["policies"][0].update(mode="buy", settings={**info["policies"][0]["settings"], "max_month": "0.050"})
        route.fulfill(status=200, content_type="application/json", body=json.dumps(info))
    page.route("**/api/commitments?*", lambda route: route.fulfill(status=200, content_type="application/json", body=json.dumps({"page": "sp_overview", "params": {}, "plans": [], "totals": {}, "apis": [], "notes": []})))
    page.route("**/api/commitments/policy", routes)
    page.evaluate("window.CostLensUI.showView('commitments')")
    root = page.locator("#commitmentsPage")
    root.get_by_role("button", name="Coverage policy").click()
    root.get_by_text("What the checks found").wait_for()
    text = root.inner_text()
    assert "61.5%" in text and "target 90%" in text and "Would buy" in text and "$0.040 an hour" in text and "$350.40 over the term" in text and "1 plan of $0.015 an hour ends within 30 days" in text
    first = root.locator(".card").first
    assert first.locator('input[aria-label^="Type the most added in a month"]').count() == 0  # watching needs no typed cap
    first.locator('select[aria-label="Mode"]').select_option("buy")
    first.locator('input[aria-label="Most added in a month ($ an hour)"]').fill("0.050")
    first.locator('select[aria-label="Term"]').select_option("ONE_YEAR")  # redraws with the new cap
    root.get_by_text("A Savings Plan cannot be cancelled.").wait_for()
    assert "up to $0.050 an hour in a month, which is $438.00 over the term" in root.inner_text()
    first = root.locator(".card").first
    if os.environ.get("SHOTS"):
        page.set_viewport_size({"width": 1440, "height": 1500}); page.screenshot(path=os.environ["SHOTS"] + "/policy-wide.png", full_page=True)
        page.set_viewport_size({"width": 390, "height": 1500}); page.emulate_media(color_scheme="dark"); page.screenshot(path=os.environ["SHOTS"] + "/policy-phone-dark.png", full_page=True); page.emulate_media(color_scheme="light")
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth + 1")
    first.get_by_role("button", name="Save and let CostLens buy").click()
    root.get_by_text("type the most it may add in a month exactly").wait_for()
    first = root.locator(".card").first
    first.locator('input[aria-label^="Type the most added in a month"]').fill("0.050")
    first.get_by_role("button", name="Save and let CostLens buy").click()
    root.get_by_text("Buys by itself, switched on by eswanth").wait_for()
    assert [s["confirm"] for s in sent] == ["", "0.050"] and sent[1]["policy"] == {"plan_type": "COMPUTE_SP", "mode": "buy", "target_coverage": 90, "min_utilization": 95, "term": "ONE_YEAR", "payment": "NO_UPFRONT",
                                                                                 "max_purchase": "0.100", "max_month": "0.050", "wait_days": 7}
    assert "undefined" not in root.inner_text() and "NaN" not in root.inner_text()
    assert [e for e in page.errors if "400" not in e] == []  # the refused save is the only error, and it was meant
