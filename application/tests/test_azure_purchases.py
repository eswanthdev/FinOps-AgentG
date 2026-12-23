"""Buying an Azure savings plan: the AWS rails, Azure's own check first, the order number as its alias, never sent twice. No Azure access in tests."""
import io
import json
import urllib.error
from decimal import Decimal

import pytest

from costlens import store
from costlens.workflow import azure_purchases as ap

from .test_server import call, server  # noqa: F401 - fixtures

SUB = "a54bc50d-aed4-4161-811c-f62db29603ad"
TOKEN = "0a1b2c3d-1111-2222-3333-444455556666"
ORDER = {"subscription": SUB, "scope": "Shared", "term": "P1Y", "hourly_commitment": "2.5", "currency": "INR"}
NOW = "2026-12-23T13:00:00+00:00"
CREDS = {"tenant_id": "11111111-2222-3333-4444-555555555555", "client_id": "app", "client_secret": "s"}


class FakeAzure:
    """The two Azure requests a purchase makes, and the sign-in. It records each one."""
    def __init__(self, valid=True, fail=None, state="Succeeded"):
        self.valid, self.fail, self.state, self.calls = valid, fail, state, []

    def __call__(self, method, url, data, headers):
        self.calls.append((method, url, json.loads(data) if data and url.startswith("https://management") else None))
        if "login.microsoftonline.com" in url:
            return json.dumps({"access_token": "t"}).encode()
        if url.endswith("/validate?api-version=2022-11-01"):
            return json.dumps({"benefits": [{"valid": self.valid, "reason": None if self.valid else "Sponsorship offers cannot buy savings plans."}]}).encode()
        if self.fail:
            raise self.fail
        return json.dumps({"properties": {"savingsPlanOrderId": "/providers/Microsoft.BillingBenefits/savingsPlanOrders/abc", "provisioningState": self.state}}).encode()


def refused(code, message):
    return urllib.error.HTTPError("https://management.azure.com/x", code, "no", {}, io.BytesIO(json.dumps({"error": {"code": "InvalidRequest", "message": message}}).encode()))


def test_an_order_is_exact_and_stays_under_the_limit():
    assert ap.check(ORDER, [SUB], "INR") == {**ORDER, "hourly_commitment": "2.500"}
    assert ap.totals(ap.check(ORDER, [SUB], "INR")) == {"hours": 8760, "currency": "INR", "total": "21900.00", "monthly": "1825.00", "billing": "monthly"}
    for wrong in ({**ORDER, "hourly_commitment": "10.5"}, {**ORDER, "hourly_commitment": 2.5}, {**ORDER, "hourly_commitment": "0.0001"}, {**ORDER, "hourly_commitment": "-1"},
                  {**ORDER, "term": "P5Y"}, {**ORDER, "scope": "ResourceGroup"}, {**ORDER, "currency": "USD"}, {**ORDER, "subscription": "other"}, {**ORDER, "extra": 1}, None):
        with pytest.raises(ValueError):
            ap.check(wrong, [SUB], "INR")
    assert ap.limit("USD") == Decimal("0.10") and ap.limit("JPY") is None


def test_the_request_is_a_monthly_compute_savings_plan_on_the_subscription():
    made = ap.body(ap.check({**ORDER, "scope": "Single"}, [SUB], "INR"), TOKEN)
    assert made == {"sku": {"name": "Compute_Savings_Plan"}, "properties": {
        "displayName": "costlens-0a1b2c3d", "billingScopeId": f"/subscriptions/{SUB}", "term": "P1Y", "billingPlan": "P1M", "appliedScopeType": "Single",
        "appliedScopeProperties": {"subscriptionId": f"/subscriptions/{SUB}"}, "commitment": {"grain": "Hourly", "currencyCode": "INR", "amount": 2.5}}}


def test_a_purchase_is_checked_by_azure_needs_the_typed_amount_and_is_sent_once(tmp_path, monkeypatch):
    conn, azure = store.connect(tmp_path / "t.sqlite"), FakeAzure()
    buy = lambda confirm="2.500", token=TOKEN, http=azure: ap.buy(conn, ap.Buyer(CREDS, http), "eswanth", ORDER, token, confirm, [SUB], "INR", NOW)  # noqa: E731
    for confirm in ("", "2.5", "2.51", None):
        with pytest.raises(ValueError, match="type the hourly commitment"):
            buy(confirm)
    assert not [c for c in azure.calls if c[0] == "PUT"] and ap.listing(conn) == []
    done = buy()
    puts = [c for c in azure.calls if c[0] == "PUT"]
    assert done["status"] == "bought" and done["order_id"].endswith("/abc") and len(puts) == 1
    assert puts[0][1] == f"https://management.azure.com/providers/Microsoft.BillingBenefits/savingsPlanOrderAliases/costlens-{TOKEN}?api-version=2022-11-01"
    assert [c[0] for c in azure.calls if "management" in c[1]] == ["POST", "PUT"]  # Azure checked it just before
    with pytest.raises(ValueError, match="already sent"):
        buy()
    assert len([c for c in azure.calls if c[0] == "PUT"]) == 1
    with pytest.raises(ValueError, match="Sponsorship offers cannot buy"):
        buy(token=TOKEN.replace("0a", "0b"), http=FakeAzure(valid=False))
    with pytest.raises(ValueError, match="nothing was bought"):
        buy(token=TOKEN.replace("0a", "0c"), http=FakeAzure(fail=refused(400, "The commitment is below the minimum.")))
    with pytest.raises(ValueError, match="not known"):
        buy(token=TOKEN.replace("0a", "0d"), http=FakeAzure(fail=refused(503, "busy")))
    with pytest.raises(ValueError, match="not known"):
        buy(token=TOKEN.replace("0a", "0e"), http=FakeAzure(fail=TimeoutError("no answer")))
    assert buy(token=TOKEN.replace("0a", "0f"), http=FakeAzure(state="Creating"))["status"] == "pending"
    assert [p["status"] for p in ap.listing(conn)] == ["pending", "unknown", "unknown", "refused", "bought"]  # the one Azure refused before its check is not written down
    monkeypatch.setenv("COSTLENS_BUY_AZURE_SAVINGS_PLANS", "off")
    with pytest.raises(ap.NotAllowed):
        buy(token=TOKEN.replace("0a", "1a"))


def test_only_an_administrator_can_buy_through_the_azure_routes(server, monkeypatch):  # noqa: F811
    from types import SimpleNamespace
    from costlens import server as app
    azure = FakeAzure()
    backend = SimpleNamespace(scope=SimpleNamespace(accounts=(SUB,)), currency="INR")
    monkeypatch.setattr(app.cloud_app, "azure_backend", lambda: backend)
    monkeypatch.setattr(app.cloud_app, "azure_currency", lambda: "INR")
    head = {"X-CostLens-Cloud": "azure"}
    body = {"order": ORDER, "token": TOKEN, "confirm": "2.500"}
    assert call(server, "POST", "/api/commitments/buy", body, head)[0] in (403, 503)  # no cloud data, so nothing is bought
    monkeypatch.setattr(app.cloud_app, "enabled", lambda: True)
    listed = call(server, "GET", "/api/commitments/purchases", None, head)[1]
    assert (listed["configured"], listed["currency"], listed["limit"], listed["purchases"]) == (False, "INR", "10", [])
    monkeypatch.setattr(app, "may_buy", lambda: True)
    status, said, _ = call(server, "POST", "/api/commitments/quote", {"order": ORDER}, head)
    assert status == 403 and "not set up" in said["error"]  # no buying identity yet
    monkeypatch.setenv("COSTLENS_AZURE_BUYER_SECRET", "costlens/azure-buyer")
    monkeypatch.setattr(ap, "buyer", lambda: ap.Buyer(CREDS, azure))
    monkeypatch.setattr(app, "may_buy", lambda: False)
    assert call(server, "POST", "/api/commitments/quote", {"order": ORDER}, head)[0] == 403 and call(server, "POST", "/api/commitments/buy", body, head)[0] == 403
    monkeypatch.setattr(app, "may_buy", lambda: True)
    assert call(server, "POST", "/api/commitments/quote", {"order": ORDER}, head)[1]["totals"]["total"] == "21900.00"
    assert call(server, "POST", "/api/commitments/buy", {**body, "confirm": "2.5"}, head)[0] == 400 and not [c for c in azure.calls if c[0] == "PUT"]
    status, done, _ = call(server, "POST", "/api/commitments/buy", body, head)
    assert status == 200 and done["status"] == "bought" and len([c for c in azure.calls if c[0] == "PUT"]) == 1
    assert call(server, "POST", "/api/commitments/buy", body, head)[0] == 400  # the same order is not sent twice
    assert [p["status"] for p in call(server, "GET", "/api/commitments/purchases", None, head)[1]["purchases"]] == ["bought"]
    assert call(server, "GET", "/api/commitments/purchases")[1]["purchases"] == []  # the AWS list stays apart


def test_no_agent_tool_can_buy_in_azure():
    from costlens.agent import cloud_tools
    text = open(cloud_tools.__file__).read()
    assert "azure_purchases" not in text and "savingsPlanOrderAliases" not in text
    reader = open(__import__("costlens.ingest.azure_advisor", fromlist=["x"]).__file__).read()
    assert "PUT" not in reader  # the read-only identity's client cannot place an order
