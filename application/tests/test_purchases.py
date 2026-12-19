"""Buying a Savings Plan: checked, limited, confirmed by typing, written down, and never sent twice. No AWS access in tests."""
import json
from datetime import date
from decimal import Decimal

import pytest

from costlens import store
from costlens.workflow import purchases

from .test_server import call, server  # noqa: F401 - fixtures

TODAY = date(2026, 12, 19)
TOKEN = "0a1b2c3d-1111-2222-3333-444455556666"
ORDER = {"plan_type": "COMPUTE_SP", "term": "ONE_YEAR", "payment": "NO_UPFRONT", "hourly_commitment": "0.010"}


class Aws:
    def __init__(self, offerings=("off-1",), fail=None):
        self.offerings, self.fail, self.asked, self.bought = list(offerings), fail, [], []

    def describe_savings_plans_offerings(self, **kw):
        self.asked.append(kw)
        return {"searchResults": [{"offeringId": o, "usageType": u} for o in self.offerings for u in ("a", "b")]}

    def create_savings_plan(self, **kw):
        self.bought.append(kw)
        if self.fail:
            raise self.fail
        return {"savingsPlanId": "sp-123"}


def db(tmp_path):
    return store.connect(tmp_path / "t.sqlite")


def test_an_order_is_exact_and_stays_under_the_limit():
    assert purchases.check(ORDER, TODAY) == {**ORDER}
    assert purchases.totals(purchases.check(ORDER, TODAY)) == {"hours": 8760, "total_usd": "87.60", "upfront_usd": "0.00", "hourly_after_usd": "0.01000", "monthly_after_usd": "7.30"}
    three = purchases.check({"plan_type": "EC2_INSTANCE_SP", "region": "us-east-1", "instance_family": "m5", "term": "THREE_YEARS", "payment": "PARTIAL_UPFRONT", "hourly_commitment": "0.1", "start": "2027-01-01"}, TODAY)
    assert three["hourly_commitment"] == "0.100" and purchases.totals(three) == {"hours": 26280, "total_usd": "2628.00", "upfront_usd": "1314.00", "hourly_after_usd": "0.05000", "monthly_after_usd": "36.50"}
    assert purchases.totals(purchases.check({**ORDER, "payment": "ALL_UPFRONT"}, TODAY))["hourly_after_usd"] == "0.00000"
    for wrong in ({**ORDER, "hourly_commitment": "0.11"}, {**ORDER, "hourly_commitment": 0.01}, {**ORDER, "hourly_commitment": "0.0001"}, {**ORDER, "hourly_commitment": "1e-2"}, {**ORDER, "hourly_commitment": "-1"},
                  {**ORDER, "term": "TEN_YEARS"}, {**ORDER, "region": "us-east-1"}, {**ORDER, "plan_type": "EC2_INSTANCE_SP"}, {**ORDER, "start": "2026-12-19"}, {**ORDER, "start": "2031-01-01"},
                  {**ORDER, "offering_id": "x"}, {"plan_type": "COMPUTE_SP"}, None):
        with pytest.raises(ValueError):
            purchases.check(wrong, TODAY)
    assert purchases.check({**ORDER, "hourly_commitment": "2.5"}, TODAY, Decimal("5"))["hourly_commitment"] == "2.500"  # the operator can raise the limit


def test_the_offering_is_never_guessed_and_the_request_is_exact():
    aws = Aws()
    quote = purchases.quote(aws, ORDER, TODAY)
    assert quote["offering_id"] == "off-1" and quote["limit_usd"] == "0.10" and aws.asked[0] == {"planTypes": ["Compute"], "paymentOptions": ["No Upfront"], "durations": [31536000], "currencies": ["USD"], "maxResults": 1000}
    for offerings in ((), ("off-1", "off-2")):
        with pytest.raises(ValueError):
            purchases.offering(Aws(offerings), purchases.check(ORDER, TODAY))
    later = purchases.check({**ORDER, "payment": "PARTIAL_UPFRONT", "start": "2027-01-01"}, TODAY)
    made = purchases.request(later, "off-1", TOKEN)
    assert (made["commitment"], made["upfrontPaymentAmount"], made["clientToken"], made["purchaseTime"].isoformat()) == ("0.010", "43.80", TOKEN, "2027-01-01T00:00:00+00:00")
    assert set(purchases.request(purchases.check(ORDER, TODAY), "off-1", TOKEN)) == {"savingsPlanOfferingId", "commitment", "clientToken"}


def test_a_purchase_needs_the_typed_amount_and_is_sent_once(tmp_path, monkeypatch):
    conn, aws = db(tmp_path), Aws()
    buy = lambda confirm="0.010", token=TOKEN, order=ORDER, client=aws: purchases.buy(conn, client, "eswanth", order, token, confirm, TODAY, "2026-12-19T18:00:00+00:00")
    for confirm in ("", "0.01", "0.011", None):
        with pytest.raises(ValueError, match="type the hourly commitment"):
            buy(confirm)
    with pytest.raises(ValueError):
        buy(token="not-a-token")
    assert aws.bought == [] and purchases.listing(conn) == []
    done = buy()
    assert (done["savings_plan_id"], done["queued"], done["totals"]["total_usd"]) == ("sp-123", False, "87.60") and len(aws.bought) == 1
    with pytest.raises(ValueError, match="already sent"):
        buy()
    assert len(aws.bought) == 1 and [(p["status"], p["savings_plan_id"], p["user"]) for p in purchases.listing(conn)] == [("bought", "sp-123", "eswanth")]
    refused = type("ClientError", (Exception,), {})("no")
    refused.response = {"Error": {"Code": "ValidationException", "Message": "bad offering"}}
    with pytest.raises(ValueError, match="nothing was bought"):
        buy(token=TOKEN.replace("0a", "0b"), client=Aws(fail=refused))
    with pytest.raises(ValueError, match="not known"):
        buy(token=TOKEN.replace("0a", "0c"), client=Aws(fail=TimeoutError("no answer")))
    assert [p["status"] for p in purchases.listing(conn)] == ["unknown", "refused", "bought"]
    monkeypatch.setenv("COSTLENS_BUY_SAVINGS_PLANS", "off")
    with pytest.raises(purchases.NotAllowed):
        buy(token=TOKEN.replace("0a", "0d"))
    monkeypatch.setenv("COSTLENS_BUY_MAX_HOURLY_USD", "nonsense")
    assert purchases.limit() == Decimal("0.10")


def test_only_an_administrator_can_buy_through_the_routes(server, monkeypatch):  # noqa: F811
    from costlens import server as app
    aws = Aws()
    monkeypatch.setattr(app, "savings_plans_client", lambda: aws)
    body = {"order": ORDER, "token": TOKEN, "confirm": "0.010"}
    assert call(server, "POST", "/api/commitments/buy", body)[0] == 403  # no cloud data, so buying is off
    monkeypatch.setattr(app.cloud_app, "enabled", lambda: True)
    monkeypatch.setattr(app, "dashboard_admin", lambda: False)  # signed in, but not as an administrator
    assert call(server, "POST", "/api/commitments/buy", body)[0] == 403 and call(server, "POST", "/api/commitments/quote", {"order": ORDER})[0] == 403  # not an administrator
    listed = call(server, "GET", "/api/commitments/purchases")[1]
    assert (listed["enabled"], listed["can_buy"], listed["limit_usd"], listed["purchases"]) == (True, False, "0.10", [])
    monkeypatch.setattr(app, "dashboard_admin", lambda: True)
    assert call(server, "POST", "/api/commitments/quote", {"order": ORDER})[1]["totals"]["total_usd"] == "87.60"
    assert call(server, "POST", "/api/commitments/buy", {**body, "confirm": "0.01"})[0] == 400 and aws.bought == []
    status, done, _ = call(server, "POST", "/api/commitments/buy", body)
    assert status == 200 and done["savings_plan_id"] == "sp-123" and len(aws.bought) == 1 and aws.bought[0]["commitment"] == "0.010"
    assert call(server, "POST", "/api/commitments/buy", body)[0] == 400 and len(aws.bought) == 1  # the same order is not sent twice
    assert [p["status"] for p in call(server, "GET", "/api/commitments/purchases")[1]["purchases"]] == ["bought"]
    monkeypatch.setenv("COSTLENS_BUY_SAVINGS_PLANS", "off")
    assert call(server, "POST", "/api/commitments/buy", {**body, "token": TOKEN.replace("0a", "0e")})[0] == 403


def test_no_agent_tool_can_buy():
    from costlens.agent import cloud_tools
    from costlens.workflow import tools as workflow_tools
    names = set(cloud_tools.NAMES) | set(workflow_tools.FIELDS)
    assert not [n for n in names if "purchase" in n or "buy" in n or "create_savings" in n]
    assert "create_savings_plan" not in open(cloud_tools.__file__).read() and "purchases" not in open(cloud_tools.__file__).read()


from .test_kpi_tracker import needs_browser  # noqa: E402
from .test_ui import app_url, browser, page, playwright  # noqa: E402,F401 - fixtures


@needs_browser
def test_buying_on_the_page_takes_a_review_and_a_typed_amount(page):  # noqa: F811
    import os
    state, sent = {"can_buy": False, "purchases": []}, []
    valid = purchases.check({**ORDER, "payment": "PARTIAL_UPFRONT"}, TODAY)

    def routes(route):
        url, method = route.request.url, route.request.method
        if url.endswith("/purchases"):
            body = {"enabled": True, "limit_usd": "0.10", **state}
        elif url.endswith("/quote"):
            body = {"order": valid, "offering_id": "off-1", "totals": purchases.totals(valid), "limit_usd": "0.10"}
        else:
            sent.append(json.loads(route.request.post_data))
            state["purchases"] = [{"token": TOKEN, "user": "eswanth", "order": valid, "totals": purchases.totals(valid), "status": "bought", "savings_plan_id": "sp-123", "error": "", "created_at": "2026-12-19T18:00:00+00:00"}]
            body = {"savings_plan_id": "sp-123", "order": valid, "totals": purchases.totals(valid), "queued": False}
        route.fulfill(status=200, content_type="application/json", body=json.dumps(body))
    page.route("**/api/commitments?*", lambda route: route.fulfill(status=200, content_type="application/json", body=json.dumps({"page": "sp_overview", "params": {}, "plans": [], "totals": {}, "apis": [], "notes": []})))
    for path in ("purchases", "quote", "buy"):
        page.route("**/api/commitments/" + path, routes)
    page.evaluate("window.CostLensUI.showView('commitments')")
    root = page.locator("#commitmentsPage")
    root.get_by_role("button", name="Purchase Savings Plans").click()
    root.get_by_text("Only an administrator can buy a Savings Plan.").wait_for()
    assert root.get_by_role("button", name="Review the order").count() == 0 and "Nothing was ordered through CostLens yet." in root.inner_text()
    state["can_buy"] = True
    root.get_by_role("button", name="Overview").click()
    root.get_by_role("button", name="Purchase Savings Plans").click()
    root.locator('select[aria-label="Payment option"]').select_option("PARTIAL_UPFRONT")
    root.locator('input[aria-label="Hourly commitment ($)"]').fill("0.010")
    root.get_by_role("button", name="Review the order").click()
    root.get_by_text("A Savings Plan cannot be cancelled.").wait_for()
    text = root.locator(".cm-order").inner_text()
    assert "$87.60 for 8,760 hours" in text and "$43.80" in text and "$0.00500 an hour, about $3.65 a month" in text and "as soon as AWS accepts it" in text
    buy = root.get_by_role("button", name="Buy Savings Plan")
    assert buy.is_disabled() and sent == []
    typed = root.locator('input[aria-label="Type the hourly commitment to confirm"]')
    typed.fill("0.01")
    assert buy.is_disabled()  # the amount has to be typed exactly
    typed.fill("0.010")
    if os.environ.get("SHOTS"):
        page.set_viewport_size({"width": 1440, "height": 1300}); page.screenshot(path=os.environ["SHOTS"] + "/buy-review-wide.png")
        page.set_viewport_size({"width": 390, "height": 1300}); page.emulate_media(color_scheme="dark"); page.screenshot(path=os.environ["SHOTS"] + "/buy-review-phone-dark.png"); page.emulate_media(color_scheme="light")
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth + 1")
    buy.click()
    root.get_by_text("The Savings Plan is bought").wait_for()
    assert len(sent) == 1 and sent[0]["confirm"] == "0.010" and sent[0]["order"] == valid and purchases.TOKEN.fullmatch(sent[0]["token"])
    assert "sp-123" in root.inner_text() and "Bought" in root.locator("table").inner_text() and "undefined" not in root.inner_text() and not page.errors
