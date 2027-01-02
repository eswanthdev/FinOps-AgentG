"""Showback and chargeback: the month's bill by the groups of a business group, adding up exactly to the amount billed."""
import json
from datetime import date

import pytest

from costlens import store
from costlens.query import bill, showback
from costlens.query.model import QueryError

from .test_bill import ACCOUNT, aws, cur
from .test_server import call, server  # noqa: F401 - fixtures

TODAY = date(2026, 12, 17)
TEAMS = {"rules": [{"value": "Shop", "when": [{"field": "service", "op": "is", "values": ["AmazonEC2"]}]},
                   {"value": "Data", "when": [{"field": "service", "op": "is", "values": ["AmazonS3"]}]},
                   {"value": "Empty", "when": [{"field": "service", "op": "is", "values": ["AmazonNothing"]}]}], "default": "Unallocated"}
KNOWN = {"teams": TEAMS}
SETTINGS = {"group": "teams", "split": "spend", "unallocated": "share", "percents": {}}
NOVEMBER = [cur("Usage", 600.0), cur("SavingsPlanCoveredUsage", 50.0), cur("SavingsPlanNegation", -50.0), cur("EdpDiscount", -60.0), cur("Credit", -40.0),  # Shop: 500 direct
            cur("Usage", 300.0, product="AmazonS3"), cur("PrivateRateDiscount", -50.0, product="AmazonS3"),                                            # Data: 250 direct
            cur("Fee", 100.0, product="AWSSupportBusiness"), cur("Tax", 33.0), cur("Tax", 17.0, product="AmazonS3"),                                   # shared: support 100, tax 50
            cur("Usage", 25.0, product="AmazonRDS"), cur("Usage", 0.000000001, product="AmazonSQS"),                                                   # no rule: unallocated
            cur("Usage", 999.0, account="222222222222"), cur("Usage", 70.0, day="2026-10-31", month="2026-10")]
OCTOBER = [cur("Usage", 400.0, day="2026-10-10"), cur("Usage", 100.0, day="2026-10-10", product="AmazonS3")]


def made(rows=NOVEMBER, settings=SETTINGS, month="2026-11", before=None):
    facts = json.loads(json.dumps(showback.athena_facts(aws(rows), month, TEAMS)))  # as it crosses the runtime
    earlier = json.loads(json.dumps(showback.athena_facts(aws(before), bill.previous(month), TEAMS))) if before else None
    return showback.report(facts, TEAMS, settings, month, TODAY, earlier), facts


def by_group(report, what="total"):
    return {r["group"]: r[what]["cents"] for r in report["rows"]}


def test_each_group_keeps_what_landed_on_it_and_shared_costs_follow_direct_spend():
    report, facts = made()
    assert by_group(report, "direct") == {"Shop": 50000, "Data": 25000, "Empty": 0}  # the discounts and the credit stay with the group they landed on
    assert {p["key"]: p["cents"] for p in report["pool"]} == {"support": 10000, "tax": 5000, "unallocated": 2500}
    assert by_group(report, "shared") == {"Shop": 11667, "Data": 5833, "Empty": 0} and by_group(report) == {"Shop": 61667, "Data": 30833, "Empty": 0}
    shop = report["rows"][0]
    assert shop["group"] == "Shop" and {s["key"]: s["cents"] for s in shop["steps"]} == {"usage": 60000, "discounts": -6000, "credits": -4000}
    assert {s["key"]: s["cents"] for s in shop["shares"]} == {"support": 6667, "tax": 3333, "unallocated": 1667}
    assert report["apart"] == [] and report["billed"]["cents"] == 92500 and facts["lines"] == 12  # another account and another month are not counted
    assert report["status"] == "ok" and report["adds_up"] and report["month"] == {"key": "2026-11", "label": "November 2026", "so_far": False}


def test_the_statements_add_up_to_the_bill_to_the_last_nano_and_match_the_strip():
    report, _ = made()
    assert sum(int(r["total"]["nanos"]) for r in report["rows"]) + sum(int(a["nanos"]) for a in report["apart"]) == int(report["billed"]["nanos"]) == 925_000_000_001
    strip = bill.report(json.loads(json.dumps(bill.athena_facts(aws(NOVEMBER), "2026-11"))), "2026-11", TODAY)
    assert strip["billed"]["nanos"] == report["billed"]["nanos"]  # the same amount as From usage to the bill
    assert showback.split(10, {"a": 1, "b": 1, "c": 1}) == {"a": 4, "b": 3, "c": 3} and showback.split(-10, {"a": 1, "b": 1, "c": 1}) == {"a": -4, "b": -3, "c": -3}
    assert showback.split(7, {"a": 0, "b": 0}) is None and showback.split(0, {"a": 2, "b": 1}) == {"a": 0, "b": 0}
    for amount in (1, 999, 10**12 + 7, -(10**9) - 1):
        for weights in ({"a": 3, "b": 2, "c": 2}, {"a": 61667, "b": 30833, "c": 0}, {"a": 1}):
            assert sum(showback.split(amount, weights).values()) == amount


def test_an_account_marked_shared_in_memory_is_a_shared_cost():
    rows = NOVEMBER + [cur("Usage", 90.0, account="333333333333"), cur("Usage", 30.0, product="AmazonS3", account="333333333333"), cur("Tax", 6.0, account="333333333333")]
    backend = aws(rows)
    backend.scope.accounts = (ACCOUNT, "333333333333")
    facts = json.loads(json.dumps(showback.athena_facts(backend, "2026-11", TEAMS, ["333333333333"])))
    report = showback.report(facts, TEAMS, SETTINGS, "2026-11", TODAY)
    assert by_group(report, "direct") == {"Shop": 50000, "Data": 25000, "Empty": 0}  # the shared account's servers and storage are not Shop's or Data's
    assert {p["key"]: p["cents"] for p in report["pool"]} == {"support": 10000, "tax": 5600, "shared_accounts": 12000, "unallocated": 2500}
    assert {s["key"]: s["cents"] for s in report["rows"][0]["shares"]} == {"support": 6667, "tax": 3733, "shared_accounts": 8000, "unallocated": 1667}
    assert report["adds_up"] and report["billed"]["cents"] == 105100 and "the accounts marked as shared in Memory" in report["how"][1]
    same = showback.report(json.loads(json.dumps(showback.athena_facts(backend, "2026-11", TEAMS))), TEAMS, SETTINGS, "2026-11", TODAY)
    assert by_group(same, "direct") == {"Shop": 59000, "Data": 28000, "Empty": 0} and same["billed"] == report["billed"]  # not marked: it stays with the groups
    for bad in (["1; DROP"], "333333333333", [1], ["x"] * 501):
        with pytest.raises(ValueError):
            showback.athena_facts(backend, "2026-11", TEAMS, bad)


def test_even_fixed_and_kept_apart():
    even, _ = made(settings={**SETTINGS, "split": "even"})
    assert by_group(even, "shared") == {"Shop": 5833, "Data": 5833, "Empty": 5833} and even["adds_up"]
    fixed, _ = made(settings={**SETTINGS, "split": "fixed", "percents": {"Shop": 2500, "Data": 7500, "Empty": 0}})
    assert by_group(fixed, "shared") == {"Shop": 4375, "Data": 13125, "Empty": 0} and fixed["settings"]["percents"] == {"Shop": "25", "Data": "75", "Empty": "0"}
    kept, _ = made(settings={**SETTINGS, "unallocated": "keep"})
    assert [(a["label"], a["cents"]) for a in kept["apart"]] == [("Unallocated", 2500)] and by_group(kept, "shared") == {"Shop": 10000, "Data": 5000, "Empty": 0} and kept["adds_up"]


def test_nothing_to_split_by_is_said_and_kept_apart():
    report, _ = made([cur("Fee", 100.0, product="AWSSupportBusiness"), cur("Usage", 5.0, product="AmazonRDS"), cur("Credit", -3.0)])
    assert by_group(report) == {"Shop": -300, "Data": 0, "Empty": 0}  # a credit alone gives no spend to split by
    assert [(a["label"], a["cents"]) for a in report["apart"]] == [("Support (not shared)", 10000), ("Unallocated (not shared)", 500)]
    assert report["adds_up"] and report["billed"]["cents"] == 10200 and "nothing to split the shared costs by" in " ".join(report["how"])


def test_the_change_is_against_the_month_before_with_the_same_split():
    report, _ = made(before=OCTOBER + NOVEMBER)
    rows = {r["group"]: r["change"]["cents"] for r in report["rows"]}
    assert rows == {"Shop": 61667 - 47000, "Data": 30833 - 10000, "Empty": 0}  # October had no shared cost
    assert made()[0]["rows"][0]["change"] is None  # without the month before, no change is claimed
    empty, _ = made([cur("Usage", 1.0, day="2026-10-31", month="2026-10")])
    assert empty["status"] == "no_data" and "November 2026" in empty["reason"]


def test_settings_are_checked_and_saved_per_cloud(tmp_path):
    conn = store.connect(tmp_path / "t.sqlite")
    assert showback.load(conn, KNOWN) == SETTINGS and showback.load(conn, {})["group"] == ""
    good = {"group": "teams", "split": "fixed", "unallocated": "keep", "percents": {"Shop": "60", "Data": "39.5", "Empty": 0.5}}
    for bad, word in (({**good, "percents": {"Shop": "60", "Data": "40"}}, "every group"), ({**good, "percents": {"Shop": "60", "Data": "30", "Empty": "5"}}, "add up to 95%"),
                      ({**good, "percents": {"Shop": "60", "Data": "39.555", "Empty": "0.445"}}, "two decimals"), ({**good, "percents": {"Shop": "-60", "Data": "160", "Empty": "0"}}, "0 to 100"),
                      ({**good, "group": "nobody"}, "business groups"), ({**good, "split": "magic"}, "how shared costs"), ("x", "not understood")):
        with pytest.raises(QueryError, match=word):
            showback.check_settings(bad, KNOWN)
    with pytest.raises(QueryError, match="0 to 100"):
        showback.check_settings(good, KNOWN)  # a percentage is whole numbers or text, never a float
    good["percents"]["Empty"] = "0.5"
    saved = showback.save(conn, "me", good, KNOWN, "2026-12-17T00:00:00+00:00")
    assert saved["percents"] == {"Shop": 6000, "Data": 3950, "Empty": 50} and showback.load(conn, KNOWN) == saved
    assert showback.load(conn, {"other": TEAMS})["group"] == "other"  # the business group was removed: the defaults, on one that exists


def test_a_month_is_closed_once_after_it_ends_and_then_no_longer_changes(tmp_path):
    conn = store.connect(tmp_path / "t.sqlite")
    report, _ = made()
    with pytest.raises(QueryError, match="after it has ended"):
        showback.close(conn, "me", made(month="2026-12")[0] | {"status": "ok", "adds_up": True, "month": {"key": "2026-12", "label": "December 2026"}}, TODAY, "now")
    with pytest.raises(QueryError, match="could not be read in full"):
        showback.close(conn, "me", {**report, "adds_up": False}, TODAY, "now")
    kept = showback.close(conn, "me", report, TODAY, "2026-12-17T09:00:00+00:00")
    assert kept["closed"] == {"by": "me", "at": "2026-12-17T09:00:00+00:00"} and kept["rows"] == report["rows"] and "splits" not in kept
    with pytest.raises(QueryError, match="already closed"):
        showback.close(conn, "me", report, TODAY, "later")
    assert showback.closed(conn, "2026-11")["billed"] == report["billed"] and showback.closed(conn, "2026-10") is None
    showback.reopen(conn, "2026-11")
    assert showback.closed(conn, "2026-11") is None
    with pytest.raises(QueryError, match="not closed"):
        showback.reopen(conn, "2026-11")


def test_the_file_for_finance_has_every_line_and_no_formula():
    report, _ = made(settings={**SETTINGS, "unallocated": "keep"})
    report["rows"][0]["group"] = '=cmd,"x"'
    lines = showback.csv(report).split("\r\n")
    assert lines[0] == "Month,Group,Direct,Of which AI,Support share,Tax share,Shared accounts share,Unallocated share,Total,Currency"
    assert lines[1] == '2026-11,"\'=cmd,""x""",500.00,0.00,66.67,33.33,0.00,0.00,600.00,USD' and lines[2] == "2026-11,Data,250.00,0.00,33.33,16.67,0.00,0.00,300.00,USD"
    assert lines[4:7] == ["2026-11,Unallocated,,,,,,,25.00,USD", "2026-11,Billed,,,,,,,925.00,USD", ""]


def test_ai_is_a_line_of_its_own_inside_a_groups_direct_cost():
    ai_teams = {"rules": [{"value": "Shop", "when": [{"field": "service", "op": "is", "values": ["AmazonEC2", "AmazonBedrock"]}]}], "default": "Unallocated"}
    rows = [cur("Usage", 600.0), cur("Usage", 120.0, product="AmazonBedrock"), cur("Credit", -20.0, product="AmazonBedrock"), cur("Usage", 9.0, product="AmazonSageMaker"), cur("Usage", 5.0, product="AmazonQuickSight")]
    facts = json.loads(json.dumps(showback.athena_facts(aws(rows), "2026-11", ai_teams)))
    report = showback.report(facts, ai_teams, SETTINGS, "2026-11", TODAY)
    shop = report["rows"][0]
    # Bedrock's usage less the credit on its own lines; it is inside the direct cost, which does not change
    assert (shop["direct"]["cents"], shop["ai"]["cents"]) == (70000, 10000) and report["adds_up"]
    assert (report["ai"]["billed"]["cents"], report["ai"]["in_groups"]["cents"]) == (10900, 10000)  # SageMaker is AI on the bill but in no group; QuickSight is not AI
    assert showback.csv(report).split("\r\n")[1].split(",")[:4] == ["2026-11", "Shop", "700.00", "100.00"] and showback.csv(report).split("\r\n")[-2].split(",")[3] == "109.00"
    plain, _ = made()
    assert plain["ai"] is None and plain["rows"][0]["ai"] is None  # a bill without AI has no such line


def other(kind, table, key, rows):
    from types import SimpleNamespace
    from .test_bill import AZURE, GCP, lake
    columns = (*(AZURE if key == "azure" else GCP), "service")
    backend = lake(kind, table, columns, rows)
    backend.scope, backend.currency, backend.virtual = SimpleNamespace(accounts=("a",), tables={key: table}, tag_keys=()), "INR", {}
    backend._describe = lambda source: (list(columns), [])
    return backend


GROUPS = {"rules": [{"value": "Shop", "when": [{"field": "service", "op": "is", "values": ["Virtual Machines", "Compute Engine"]}]},
                    {"value": "Data", "when": [{"field": "service", "op": "is", "values": ["Storage", "Cloud Storage"]}]}], "default": "Unallocated"}


def test_azure_shares_tax_and_each_group_keeps_its_own_lines():
    from costlens.query.azure_backend import AzureBackend
    from .test_bill import az
    rows = [{**az("Usage", "Azure", "600"), "service": "Virtual Machines"}, {**az("Refund", "Azure", "-100"), "service": "Virtual Machines"}, {**az("Usage", "Marketplace", "200"), "service": "Storage"},
            {**az("UnusedReservation", "Azure", "50"), "service": "Storage"}, {**az("Tax", "Azure", "90"), "service": "Virtual Machines"}, {**az("Usage", "Azure", "30"), "service": "Other"},
            {**az("Usage", "Azure", "999", currency="USD"), "service": "Storage"}, {**az("Usage", "Azure", "77", day="2026-11-30"), "service": "Storage"}]
    facts = json.loads(json.dumps(showback.athena_facts(other(AzureBackend, "azure_cost", "azure", rows), "2026-12", GROUPS)))
    report = showback.report(facts, GROUPS, SETTINGS, "2026-12", TODAY)
    assert by_group(report, "direct") == {"Shop": 50000, "Data": 25000} and {p["key"]: p["cents"] for p in report["pool"]} == {"tax": 9000, "unallocated": 3000}
    assert by_group(report) == {"Shop": 58000, "Data": 29000} and report["billed"]["cents"] == 87000 and report["adds_up"] and report["currency"] == "INR" and report["cloud"] == "azure"
    assert {s["label"]: s["cents"] for s in report["rows"][1]["steps"]} == {"Marketplace": 20000, "Unused commitments": 5000}
    strip = bill.report(json.loads(json.dumps(bill.athena_facts(other(AzureBackend, "azure_cost", "azure", rows), "2026-12"))), "2026-12", TODAY)
    assert strip["billed"]["nanos"] == report["billed"]["nanos"] and "cost export" in report["how"][0] and "the tax of the whole bill" in report["how"][1]
    assert showback.csv(report).split("\r\n")[:2] == ["Month,Group,Direct,Of which AI,Tax share,Shared accounts share,Unallocated share,Total,Currency", "2026-12,Shop,500.00,0.00,60.00,0.00,20.00,580.00,INR"]


def test_google_cloud_keeps_each_groups_credits_and_shares_tax():
    from costlens.query.gcp_backend import GcpBackend
    from .test_bill import g
    rows = [{**g("regular", "700", "-200", commitment="-150", promotion="-40"), "service": "Compute Engine"}, {**g("regular", "250"), "service": "Cloud Storage"},
            {**g("tax", "75"), "service": "Compute Engine"}, {**g("regular", "40", "-15", sustained="-15"), "service": "BigQuery"}, {**g("rounding_error", "0.004"), "service": "Invoice"},
            {**g("regular", "5", day="2026-12-31", month="2027-01"), "service": "Cloud Storage"}]
    facts = json.loads(json.dumps(showback.athena_facts(other(GcpBackend, "gcp_cost", "gcp", rows), "2026-12", GROUPS)))
    report = showback.report(facts, GROUPS, SETTINGS, "2026-12", TODAY)
    assert by_group(report, "direct") == {"Shop": 50000, "Data": 25000}  # the committed use discount and the other credits stay with the group they landed on
    assert {s["key"]: s["cents"] for s in report["rows"][0]["steps"]} == {"usage": 70000, "credit_commitment": -15000, "credit_promotion": -4000, "credit_other": -1000}
    assert {p["key"]: p["cents"] for p in report["pool"]} == {"tax": 7500, "unallocated": 2500} and by_group(report) == {"Shop": 56667, "Data": 28333}
    strip = bill.report(json.loads(json.dumps(bill.athena_facts(other(GcpBackend, "gcp_cost", "gcp", rows), "2026-12"))), "2026-12", TODAY)
    assert strip["billed"]["nanos"] == report["billed"]["nanos"] == "850004000000" and report["adds_up"] and report["cloud"] == "gcp"
    gone = other(GcpBackend, "gcp_cost", "gcp", rows)
    gone.scope.tables = {}
    assert showback.report(showback.athena_facts(gone, "2026-12", GROUPS), GROUPS, SETTINGS, "2026-12", TODAY)["status"] == "not_connected"


def test_the_tool_and_the_runtime_operation_read_showback():
    from costlens.agent import cloud_runtime, cloud_tools, telemetry
    from costlens.cloud_app import LocalTools
    assert "dashboard_showback" in cloud_tools.NAMES and "dashboard_showback" in telemetry._TOOLS
    assert "dashboard_showback" in cloud_tools.AZURE_TOOLS and "dashboard_showback" in cloud_tools.GCP_TOOLS
    got = cloud_runtime.invoke({"operation": "showback", "month": "2026-11", "definition": TEAMS}, tools=LocalTools(aws(NOVEMBER)))
    assert got["status"] == "ok" and {r["group"] for r in got["result"]["facts"]["rows"]} == {"Shop", "Data", "Unallocated"}
    with pytest.raises(ValueError):
        cloud_runtime.invoke({"operation": "showback", "month": "2026-11", "definition": TEAMS, "sql": "x"}, tools=LocalTools(aws(NOVEMBER)))
    bad = cloud_runtime.invoke({"operation": "showback", "month": "2026-11", "definition": {"rules": [{"value": "x", "when": [{"field": "service; DROP", "op": "is", "values": ["a"]}]}]}}, tools=LocalTools(aws(NOVEMBER)))
    assert bad["result"]["status"] == "rejected" and "facts" not in json.dumps(bad)  # a definition that is not a business group reaches no query
    backend = aws(NOVEMBER)
    showback.athena_facts(backend, "2026-11", TEAMS)
    assert len(backend.asked) == 1 and "billing_period = '2026-11'" in backend.asked[0][0] and backend.asked[0][1] == [f"'{ACCOUNT}'"]  # one query, in the fixed scope


def test_the_routes_give_the_page_the_file_and_close_a_month_for_an_administrator_only(server, monkeypatch):  # noqa: F811
    from costlens import cloud_app, server as app
    facts = {m: json.loads(json.dumps(showback.athena_facts(aws(NOVEMBER + OCTOBER), m, TEAMS))) for m in ("2026-11", "2026-10")}
    asked = []
    monkeypatch.setattr(cloud_app, "enabled", lambda: True)
    monkeypatch.setattr(cloud_app, "showback_facts", lambda month, definition: asked.append(month) or facts.get(month) or {**facts["2026-11"], "rows": [], "lines": 0})
    monkeypatch.setattr(app, "date", type("Day", (date,), {"today": classmethod(lambda cls: TODAY)}))
    assert call(server, "GET", "/api/showback?month=2026-11")[1]["status"] == "no_groups"  # without a business group nothing has an owner
    assert call(server, "POST", "/api/virtual-tags", {"name": "Teams", "definition": TEAMS})[0] == 201
    status, found, _ = call(server, "GET", "/api/showback?month=2026-11")
    assert status == 200 and found["status"] == "ok" and found["group"] == "teams" and found["groups"] == [{"key": "teams", "name": "Teams"}] and found["adds_up"]
    assert {r["group"]: r["total"]["cents"] for r in found["rows"]} == {"Shop": 61667, "Data": 30833, "Empty": 0} and found["rows"][0]["change"]["cents"] == 14667
    assert [m["name"] for m in found["months"]] == ["This month", "Last month"] and asked == ["2026-10", "2026-11"]
    assert call(server, "GET", "/api/showback?month=2026-11")[1]["billed"] == found["billed"] and asked == ["2026-10", "2026-11"]  # kept five minutes
    assert call(server, "GET", "/api/showback?month=2031-01")[0] == 400 and call(server, "GET", "/api/showback?month=2026-11&group=x;y")[0] == 400
    status, text, _ = call(server, "GET", "/api/showback.csv?month=2026-11")
    assert status == 200 and text.decode().split("\r\n")[1] == "2026-11,Shop,500.00,0.00,66.67,33.33,0.00,16.67,616.67,USD"
    even = {"settings": {"group": "teams", "split": "even", "unallocated": "keep"}}
    monkeypatch.setattr(app, "may_buy", lambda: False)  # signed in, but not as an administrator
    assert call(server, "POST", "/api/showback/settings", even)[0] == 403 and call(server, "POST", "/api/showback/close", {"month": "2026-11"})[0] == 403
    assert call(server, "GET", "/api/showback?month=2026-11")[1]["can_edit"] is False
    monkeypatch.setattr(app, "may_buy", lambda: True)
    assert call(server, "POST", "/api/showback/settings", {"settings": {**even["settings"], "split": "fixed", "percents": {"Shop": "50"}}})[0] == 400
    assert call(server, "POST", "/api/showback/settings", even)[1]["settings"]["split"] == "even"
    changed = call(server, "GET", "/api/showback?month=2026-11")[1]
    assert {r["group"]: r["shared"]["cents"] for r in changed["rows"]} == {"Shop": 5000, "Data": 5000, "Empty": 5000} and [a["cents"] for a in changed["apart"]] == [2500]
    assert call(server, "POST", "/api/showback/close", {"month": "2026-12"})[0] == 400  # this month has not ended
    status, kept, _ = call(server, "POST", "/api/showback/close", {"month": "2026-11"})
    assert status == 200 and kept["closed"]["at"] and kept["rows"] == changed["rows"] and kept["can_edit"] is True
    assert call(server, "POST", "/api/showback/settings", {"settings": {"group": "teams", "split": "spend", "unallocated": "share"}})[0] == 200
    after = call(server, "GET", "/api/showback?month=2026-11")[1]
    assert after["rows"] == changed["rows"] and after["closed"] == kept["closed"]  # a closed month no longer follows the settings
    assert call(server, "POST", "/api/showback/close", {"month": "2026-11"})[0] == 400
    assert call(server, "POST", "/api/showback/reopen", {"month": "2026-11"})[1].get("closed") is None


from .test_kpi_tracker import needs_browser  # noqa: E402
from .test_ui import app_url, browser, page, playwright  # noqa: E402,F401 - fixtures


@needs_browser
def test_the_page_opens_with_the_month_and_each_group_at_390_and_1440(page):  # noqa: F811
    import os
    months = [{"key": "2026-12", "label": "December 2026", "name": "This month"}, {"key": "2026-11", "label": "November 2026", "name": "Last month"}]
    base = {"can_edit": True, "groups": [{"key": "teams", "name": "Teams"}, {"key": "apps", "name": "Apps"}], "months": months}
    november = {**made(before=OCTOBER + NOVEMBER)[0], **base}
    state, asked, posted = {"closed": None}, [], []

    def route(r):
        url = r.request.url.split("/api/showback")[1]
        if r.request.method == "POST":
            posted.append((url, json.loads(r.request.post_data)))
            if url == "/close":
                state["closed"] = {"by": "owner@example.com", "at": "2026-12-17T09:00:00+00:00"}
            if url == "/reopen":
                state["closed"] = None
            return r.fulfill(status=200, content_type="application/json", body=json.dumps({"settings": {}}))
        asked.append(url)
        found = november if "2026-11" in url else {**november, "month": {"key": "2026-12", "label": "December 2026", "so_far": True}}
        if state["closed"] and "2026-11" in url:
            found = {**found, "closed": state["closed"]}
        r.fulfill(status=200, content_type="application/json", body=json.dumps(found))
    page.route("**/api/showback**", route)
    page.locator("#visualizeTabs").get_by_role("button", name="Show/chargeback").click()
    root = page.locator("#showbackPage")
    root.locator(".sb-table").wait_for()
    text = root.inner_text()
    assert "December 2026 so far" in text and "$925.00" in text and "Billed so far" in text and "Close" not in text  # this month cannot be closed
    root.get_by_role("button", name="Last month").click()
    root.get_by_role("button", name="Close November 2026 as chargeback").wait_for()
    text = root.inner_text()
    assert "Shared costs: support $100.00, tax $50.00, unallocated $25.00. Split: in proportion to each group's direct spend." in text
    assert [r.get_attribute("data-group") for r in root.locator("tbody tr[data-group]").all()] == ["Shop", "Data", "Empty"]  # the largest first
    assert root.locator("tr[data-group='Shop'] td").all_inner_texts() == ["$500.00", "$116.67", "$616.67", "+$146.67"]
    root.get_by_role("button", name="Shop").click()  # a group opens into its steps and its shares
    detail = root.locator("tr.sb-detail").inner_text()
    assert "Discounts" in detail and "-$60.00" in detail and "Support" in detail and "$66.67" in detail and root.get_by_role("button", name="Shop").get_attribute("aria-expanded") == "true"
    assert root.get_by_role("link", name="Download for finance").get_attribute("href") == "/api/showback.csv?month=2026-11&group=teams"
    for width, scheme in ((1440, "light"), (390, "dark"), (390, "light"), (1440, "dark")):
        page.set_viewport_size({"width": width, "height": 1200}); page.emulate_media(color_scheme=scheme)
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth + 1")
        if os.environ.get("SHOTS"):
            page.locator("#view-showback").screenshot(path=f"{os.environ['SHOTS']}/showback-{width}-{scheme}.png")
    page.set_viewport_size({"width": 1440, "height": 1200}); page.emulate_media(color_scheme="light")
    root.get_by_role("button", name="Settings").click()
    root.get_by_label("How shared costs are split").select_option("fixed")
    root.get_by_label("Percentage for Shop").fill("60"); root.get_by_label("Percentage for Data").fill("40"); root.get_by_label("Percentage for Empty").fill("0")
    root.get_by_role("button", name="Save for everybody").click()
    page.wait_for_function("() => !document.querySelector('#showbackPage .sb-settings')")
    assert posted == [("/settings", {"settings": {"group": "teams", "split": "fixed", "unallocated": "share", "percents": {"Shop": "60", "Data": "40", "Empty": "0"}}})]
    root.get_by_role("button", name="Last month").click()
    root.get_by_role("button", name="Close November 2026 as chargeback").click()
    root.get_by_role("heading", name="Chargeback", exact=True).wait_for()
    text = root.inner_text()
    assert "closed on 17 Dec 2026 by owner@example.com. These amounts no longer change." in text and "Settings" not in text and posted[-1] == ("/close", {"month": "2026-11"})
    assert root.get_by_role("link", name="Download for finance").get_attribute("href") == "/api/showback.csv?month=2026-11"
    if os.environ.get("SHOTS"):
        page.locator("#view-showback").screenshot(path=f"{os.environ['SHOTS']}/chargeback-1440-light.png")
    root.get_by_role("button", name="Reopen this month").click()
    root.get_by_role("heading", name="Show/chargeback").wait_for()
    assert "undefined" not in root.inner_text() and "NaN" not in root.inner_text() and page.errors == []


def test_azure_and_google_cloud_name_their_ai_lines_too():
    from costlens.query.azure_backend import AzureBackend
    from costlens.query.gcp_backend import GcpBackend
    from .test_bill import az, g as gc
    ai_groups = {"rules": [{"value": "Shop", "when": [{"field": "service", "op": "is", "values": ["Virtual Machines", "Azure OpenAI", "Compute Engine", "Vertex AI"]}]}], "default": "Unallocated"}
    rows = [{**az("Usage", "Azure", "600"), "service": "Virtual Machines"}, {**az("Usage", "Azure", "150"), "service": "Azure OpenAI"}]
    report = showback.report(json.loads(json.dumps(showback.athena_facts(other(AzureBackend, "azure_cost", "azure", rows), "2026-12", ai_groups))), ai_groups, SETTINGS, "2026-12", TODAY)
    assert (report["rows"][0]["direct"]["cents"], report["rows"][0]["ai"]["cents"], report["ai"]["billed"]["cents"]) == (75000, 15000, 15000)
    rows = [{**gc("regular", "400"), "service": "Compute Engine"}, {**gc("regular", "90", "-10", other="-10"), "service": "Vertex AI"}]
    report = showback.report(json.loads(json.dumps(showback.athena_facts(other(GcpBackend, "gcp_cost", "gcp", rows), "2026-12", ai_groups))), ai_groups, SETTINGS, "2026-12", TODAY)
    assert (report["rows"][0]["direct"]["cents"], report["rows"][0]["ai"]["cents"]) == (48000, 8000)  # the credit on the Vertex AI line stays with it
