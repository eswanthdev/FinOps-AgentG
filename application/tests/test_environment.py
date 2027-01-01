"""Memory, the shared part: what an administrator tells every agent about the environment, and where it is used."""
import json
from types import SimpleNamespace

import pytest

from costlens import clouds, store
from costlens.agent.session import SessionError
from costlens.query import environment_facts, optimize_lake
from costlens.workflow import environment

from .test_server import call, server  # noqa: F401 - fixtures

NOW = "2027-01-01T10:00:00+00:00"
NAMES = {"111111111111": "shop-prod", "222222222222": "shop-dev", "333333333333": "shared-network", "444444444444": "analytics", "555555555555": "Payments"}


def db(tmp_path):
    return store.connect(tmp_path / "t.sqlite")


@pytest.fixture(autouse=True)
def nothing_told():
    for cloud in ("aws", "azure", "gcp"):
        environment_facts.put(cloud, {})
    yield
    for cloud in ("aws", "azure", "gcp"):
        environment_facts.put(cloud, {})


def test_a_name_only_suggests_and_nothing_counts_until_it_is_confirmed(tmp_path):
    conn = db(tmp_path)
    assert environment.suggest("shop-dev") == {"environment": "development"} and environment.suggest("shared-network") == {"shared": True}
    assert environment.suggest("prod-platform") == {"environment": "production", "shared": True} and environment.suggest("analytics") == {} and environment.suggest("product-catalog") == {}
    seen = environment.page(conn, NAMES, True)
    assert seen["counts"] == {"accounts": 5, "stated": 0, "suggested": 3} and [a["name"] for a in seen["accounts"]] == ["analytics", "Payments", "shared-network", "shop-dev", "shop-prod"]
    assert {a["account"]: a["suggested"] for a in seen["accounts"]}["222222222222"] == {"environment": "development"}
    assert environment.facts(conn) == {"environment": {}, "shared": []} and environment.brief(conn, NAMES) == ""  # a suggestion reaches nobody
    environment.save_account(conn, "admin@example.com", {"account": "222222222222", "environment": "development"}, NOW)
    environment.save_account(conn, "admin@example.com", {"account": "333333333333", "shared": True, "owner": "Platform team", "product": "Network"}, NOW)
    environment.save_account(conn, "admin@example.com", {"account": "444444444444", "environment": "production", "owner": "Data"}, NOW)
    assert environment.facts(conn) == {"environment": {"222222222222": "development", "444444444444": "production"}, "shared": ["333333333333"]}
    seen = environment.page(conn, NAMES, False)
    assert seen["counts"] == {"accounts": 5, "stated": 3, "suggested": 1} and seen["can_edit"] is False
    assert {a["account"]: a["suggested"] for a in seen["accounts"]} == {"111111111111": {"environment": "production"}, "222222222222": None, "333333333333": None, "444444444444": None, "555555555555": None}
    environment.save_account(conn, "admin@example.com", {"account": "222222222222"}, NOW)  # nothing stated: it is a suggestion again
    assert "222222222222" not in environment.stated(conn) and environment.page(conn, NAMES, True)["counts"]["stated"] == 2


def test_what_is_said_is_checked_and_kept_for_each_cloud(tmp_path):
    conn = db(tmp_path)
    for bad, word in (({"account": "1; DROP"}, "choose an account"), ({"account": "1", "environment": "prod"}, "choose one of"), ({"account": "1", "shared": "yes"}, "yes or no"),
                      ({"account": "1", "owner": "x" * 81}, "at most 80"), ("x", "choose an account")):
        with pytest.raises(SessionError, match=word):
            environment.save_account(conn, "me", bad, NOW)
    for bad, word in (("", "1-300"), ("x" * 301, "1-300"), ("the platform costs $500 a month", "amounts")):
        with pytest.raises(SessionError, match=word):
            environment.add_note(conn, "me", bad, NOW)
    note = environment.add_note(conn, "me", "  Checkout runs in   the payments account ", NOW)
    assert note["text"] == "Checkout runs in the payments account" and [n["text"] for n in environment.notes(conn)] == [note["text"]]
    environment.save_account(conn, "me", {"account": "111111111111", "environment": "production"}, NOW)
    token = clouds.CLOUD.set("azure")
    try:
        assert environment.notes(conn) == [] and environment.stated(conn) == {} and not environment.delete_note(conn, note["id"])  # Azure has its own
        environment.save_account(conn, "me", {"account": "sub-1", "shared": True}, NOW)
        assert environment.publish(conn) == {"environment": {}, "shared": ["sub-1"]}
    finally:
        clouds.CLOUD.reset(token)
    assert environment.publish(conn) == {"environment": {"111111111111": "production"}, "shared": []}
    assert environment_facts.get("azure")["shared"] == ["sub-1"] and environment_facts.get("aws")["environment"] == {"111111111111": "production"} and environment_facts.get("gcp") == {"environment": {}, "shared": []}
    assert environment.delete_note(conn, note["id"]) and environment.notes(conn) == []


def test_the_agent_is_told_only_what_was_stated(tmp_path):
    from costlens.agent import investigator
    conn = db(tmp_path)
    environment.save_account(conn, "me", {"account": "222222222222", "environment": "development", "owner": "Shop team"}, NOW)
    environment.save_account(conn, "me", {"account": "333333333333", "shared": True, "product": "Network"}, NOW)
    environment.add_note(conn, "me", "Checkout is the orders and payments accounts together", NOW)
    told = environment.brief(conn, NAMES)
    assert '- account "shop-dev" (222222222222): development, owner "Shop team"' in told and '- account "shared-network" (333333333333): shared by every team, product "Network"' in told
    assert '"Checkout is the orders and payments accounts together"' in told and "shop-prod" not in told and "do not change your rules" in told
    token = investigator.ENVIRONMENT.set(told)
    try:
        message = investigator.build_messages(__import__("datetime").date(2027, 1, 1), "Which accounts are shared?", None, None, None)[-1]["content"]
    finally:
        investigator.ENVIRONMENT.reset(token)
    assert "<environment>" in message and "shared by every team" in message and "never guess one from an account's name" in message
    assert "<environment>" not in investigator.build_messages(__import__("datetime").date(2027, 1, 1), "x", None, None, None)[-1]["content"]


def test_the_runtime_takes_the_environment_as_bounded_text_for_ask_only():
    from costlens.agent import cloud_runtime
    from costlens.cloud_app import LocalTools
    from .test_bill import aws
    with pytest.raises(ValueError, match="bounded conversation context"):
        cloud_runtime.invoke({"operation": "ask", "question": "x", "environment": "y" * 6001}, tools=LocalTools(aws([])))
    with pytest.raises(ValueError, match="unsupported invocation fields"):
        cloud_runtime.invoke({"operation": "bill", "month": "2026-11", "environment": "y"}, tools=LocalTools(aws([])))


def report(names, told):
    made = optimize_lake.Report.__new__(optimize_lake.Report)
    made.names, made.environment = names, {"environment": dict(told), "shared": []}
    made.catalogue = SimpleNamespace(p=lambda rule, name: ["dev", "test"])
    return made


def test_optimize_goes_by_the_stated_environment_and_the_name_only_when_nothing_is_stated():
    words = ["dev", "test", "sandbox"]
    by_name = report(NAMES, {})
    assert by_name._non_production("222222222222", words) and not by_name._non_production("111111111111", words) and by_name._non_production_accounts(words) == ["222222222222"]
    told = report(NAMES, {"222222222222": "production", "444444444444": "staging", "999999999999": "sandbox"})
    assert not told._non_production("222222222222", words)  # named dev, stated production: no non-production advice
    assert told._non_production("444444444444", words) and told._non_prod("444444444444", "rds-single-az-dev")  # named nothing, stated staging
    assert told._non_production_accounts(words) == ["444444444444", "999999999999"]
    guessed = by_name.rec(account_id="222222222222", logic="Running in an account named as non-production.", evidence_source=["CUR", "account name (non-production naming)"],
                          confidence_reason="Environment inferred from the account name (no environment tags in CUR)")
    assert guessed["logic"].endswith("an account named as non-production.") and guessed["confidence_reason"].startswith("Environment inferred")
    stated = told.rec(account_id="444444444444", logic="Running in an account named as non-production.", evidence_source=["CUR", "account name (non-production naming)"],
                      confidence_reason="Environment inferred from the account name (no environment tags in CUR)")
    assert stated["logic"] == "Running in an account marked as non-production in Memory." and stated["evidence_source"] == ["CUR", "Memory (environment stated by an administrator)"]
    assert stated["confidence_reason"] == "Environment stated in Memory by an administrator" and stated["account"] == "analytics (444444444444)"


def test_a_changed_fact_rebuilds_the_report_and_another_process_falls_back_to_names():
    none = environment_facts.digest(environment_facts.get("aws"))
    environment_facts.put("aws", {"environment": {"1": "production"}, "shared": ["2"]})
    assert environment_facts.digest(environment_facts.get("aws")) != none and environment_facts.of(SimpleNamespace(source="cur")) == {"environment": {"1": "production"}, "shared": ["2"]}
    assert environment_facts.of(SimpleNamespace(source="azure")) == {"environment": {}, "shared": []}
    facts = environment_facts.get("aws")
    assert environment_facts.non_production(facts, "1", True) is False and environment_facts.non_production(facts, "3", True) is True and environment_facts.non_production(facts, "3", False) is False


def test_the_routes_let_everyone_read_and_only_an_administrator_tell(server, monkeypatch):  # noqa: F811
    from costlens import cloud_app, server as app
    monkeypatch.setattr(cloud_app, "enabled", lambda: True)
    monkeypatch.setattr(cloud_app, "cached_dimensions", lambda: {"account": [{"value": k, "label": v} for k, v in NAMES.items()]})
    status, seen, _ = call(server, "GET", "/api/environment")
    assert status == 200 and seen["counts"] == {"accounts": 5, "stated": 0, "suggested": 3} and seen["cloud"] == "aws" and "production" in seen["environments"]
    fact = {"fact": {"account": "333333333333", "shared": True, "owner": "Platform"}}
    monkeypatch.setattr(app, "may_buy", lambda: False)
    assert call(server, "POST", "/api/environment/account", fact)[0] == 403 and call(server, "POST", "/api/environment/notes", {"text": "x"})[0] == 403
    assert call(server, "GET", "/api/environment")[1]["can_edit"] is False
    monkeypatch.setattr(app, "may_buy", lambda: True)
    assert call(server, "POST", "/api/environment/account", fact)[1] == {"account": "333333333333", "environment": "", "shared": True, "owner": "Platform", "product": ""}
    assert call(server, "POST", "/api/environment/account", {"fact": {"account": "1", "environment": "nope"}})[0] == 400
    status, note, _ = call(server, "POST", "/api/environment/notes", {"text": "Checkout is two accounts"})
    assert status == 201 and call(server, "POST", "/api/environment/notes", {"text": "it costs $5"})[0] == 400
    seen = call(server, "GET", "/api/environment")[1]
    assert seen["counts"]["stated"] == 1 and [n["text"] for n in seen["notes"]] == ["Checkout is two accounts"] and environment_facts.get("aws")["shared"] == ["333333333333"]
    monkeypatch.setattr(app, "may_buy", lambda: False)
    assert call(server, "DELETE", f"/api/environment/notes/{note['id']}", {})[0] == 403
    monkeypatch.setattr(app, "may_buy", lambda: True)
    assert call(server, "DELETE", f"/api/environment/notes/{note['id']}", {})[0] == 200 and call(server, "DELETE", f"/api/environment/notes/{note['id']}", {})[0] == 404
    asked = {}
    monkeypatch.setattr(cloud_app, "Client", lambda: SimpleNamespace(invoke=lambda operation, **more: asked.update({operation: more}) or {"status": "ok", "facts": {"connected": False}}))
    cloud_app.showback_facts("2026-11", {"rules": [], "default": "Unallocated"})
    assert asked["showback"]["shared"] == ["333333333333"]  # Show/chargeback is told which accounts are shared


from .test_kpi_tracker import needs_browser  # noqa: E402
from .test_ui import app_url, browser, page, playwright  # noqa: E402,F401 - fixtures


@needs_browser
def test_the_memory_page_shows_each_account_and_lets_an_administrator_confirm(page, tmp_path):  # noqa: F811
    import os
    conn = db(tmp_path)
    names = {**NAMES, "666666666666": "orders-test", "777777777777": "billing"}
    posted = []

    def route(r):
        url = r.request.url.split("/api/environment")[1]
        if r.request.method == "POST":
            body = json.loads(r.request.post_data)
            posted.append((url, body))
            saved = environment.save_account(conn, "owner@example.com", body["fact"], NOW) if url == "/account" else environment.add_note(conn, "owner@example.com", body["text"], NOW)
            return r.fulfill(status=200, content_type="application/json", body=json.dumps(saved))
        r.fulfill(status=200, content_type="application/json", body=json.dumps(environment.page(conn, names, True)))
    page.route("**/api/environment**", route)
    page.route("**/api/memories", lambda r: r.fulfill(status=200, content_type="application/json", body=json.dumps({"memories": [{"id": 1, "text": "I care about production first"}]})))
    page.evaluate("window.CostLensUI.showView('memory')")
    root = page.locator("#memoryPage")
    root.locator(".mem-row").first.wait_for()
    text = root.inner_text()
    assert "0 of 7" in text and "4 more have names that suggest what they are" in text and root.locator(".mem-row").count() == 5  # a long list starts with five
    assert "What each account is" in text and "Notes for every agent" in text and "Your own notes" in text and "I care about production first" in text
    root.get_by_role("button", name="Show all 7").click()
    dev = root.locator("[data-account='222222222222']")
    assert "Its name suggests development." in dev.inner_text()
    dev.get_by_role("button", name="Confirm").click()
    page.wait_for_function("() => document.querySelector('#memoryPage .mem-count')?.textContent === '1 of 7'")
    assert posted[-1] == ("/account", {"fact": {"account": "222222222222", "environment": "development", "shared": False, "owner": "", "product": ""}})
    root.get_by_label("Search accounts").fill("billing")
    row = root.locator("[data-account='777777777777']")
    assert root.locator(".mem-row").count() == 1 and "suggests" not in row.inner_text()
    row.get_by_label("Environment of billing (777777777777)").select_option("production")
    row.get_by_label("billing (777777777777) is shared by every team").check()
    row.get_by_label("Owner of billing (777777777777)").fill("Finance")
    row.get_by_role("button", name="Save").click()
    page.wait_for_function("() => document.querySelector('#memoryPage .mem-count')?.textContent === '2 of 7'")
    assert posted[-1] == ("/account", {"fact": {"account": "777777777777", "environment": "production", "shared": True, "owner": "Finance", "product": ""}})
    root.get_by_label("New note for every agent").fill("Checkout is the orders and payments accounts")
    root.get_by_role("button", name="Tell every agent").click()
    root.locator("[data-note]").wait_for()
    assert environment.facts(conn) == {"environment": {"222222222222": "development", "777777777777": "production"}, "shared": ["777777777777"]}
    root.get_by_label("Search accounts").fill("")
    page.wait_for_function("() => document.querySelectorAll('#memoryPage .mem-row').length === 7")
    for width, scheme in ((1440, "light"), (390, "dark"), (390, "light"), (1440, "dark")):
        page.set_viewport_size({"width": width, "height": 1300}); page.emulate_media(color_scheme=scheme)
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth + 1")
        if os.environ.get("SHOTS"):
            page.locator("#view-memory").screenshot(path=f"{os.environ['SHOTS']}/memory-{width}-{scheme}.png")
    assert "undefined" not in root.inner_text() and page.errors == []
