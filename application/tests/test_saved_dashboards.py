"""Saved dashboards keep the whole view, follow the calendar and stay private until shared."""
import json
from datetime import date

import pytest

from costlens import dashboards
from costlens.agent.dashboard_plan import plan
from costlens.agent.interpreter import Vocabulary
from tests.test_ui import app_url, browser, page, pytestmark as needs_browser

DAY = date(2026, 12, 15)
VOCAB = Vocabulary(["AmazonEC2", "AmazonS3"], {"111111111111": "Main"}, ["us-east-1"], ["BoxUsage:t3.nano"],
                   {"user_env": ["Production", "dev", "prod"], "user_team": ["Search", "payments", "search"]})


def view(question="EC2 cost by account and region last month"):
    found = plan(question, VOCAB, DAY)
    return {k: found[k] for k in ("title", "query", "asked", "subject", "second")}


def test_a_saved_dashboard_keeps_its_tiles_and_moves_with_the_calendar(fresh_conn):
    saved = dashboards.save(fresh_conn, "ann", view(), DAY)
    assert saved["period"] == "Last month" and saved["follow"] and not saved["shared"]
    now = dashboards.open_(fresh_conn, "ann", saved["id"], DAY)
    later = dashboards.open_(fresh_conn, "ann", saved["id"], date(2027, 2, 3))
    assert (now["query"]["start"], now["query"]["end"]) == ("2026-11-01", "2026-12-01")
    assert (later["query"]["start"], later["query"]["end"]) == ("2027-01-01", "2027-02-01")
    assert [w["title"] for w in now["widgets"]] == [w["title"] for w in plan("EC2 cost by account and region last month", VOCAB, DAY)["widgets"]]
    assert later["query"]["filters"] == {"service": ["AmazonEC2"]} and len(later["widgets"]) == 4


@pytest.mark.parametrize("start, end, period", [("2026-12-01", "2026-12-15", "mtd"), ("2026-11-01", "2026-12-01", "months:1"), ("2026-09-01", "2026-12-01", "months:3"),
                                                ("2026-12-08", "2026-12-15", "days:7"), ("2026-10-03", "2026-10-09", "fixed")])
def test_the_period_is_recognised(start, end, period):
    dates = date.fromisoformat(start), date.fromisoformat(end)
    assert dashboards.detect(*dates, DAY) == period
    assert dashboards.resolve(period, DAY) == (None if period == "fixed" else dates)


def test_this_month_on_the_first_day_shows_the_last_whole_month():
    assert dashboards.resolve("mtd", date(2027, 1, 1)) == (date(2026, 12, 1), date(2027, 1, 1))


def test_only_the_owner_sees_and_changes_a_private_dashboard(fresh_conn):
    identity = dashboards.save(fresh_conn, "ann", view(), DAY)["id"]
    assert dashboards.listing(fresh_conn, "bob", DAY) == []
    with pytest.raises(ValueError):
        dashboards.open_(fresh_conn, "bob", identity, DAY)
    dashboards.change(fresh_conn, "ann", identity, {"shared": True}, DAY)
    assert [(d["id"], d["mine"]) for d in dashboards.listing(fresh_conn, "bob", DAY)] == [(identity, False)]
    for act in (lambda: dashboards.change(fresh_conn, "bob", identity, {"title": "Mine"}, DAY), lambda: dashboards.remove(fresh_conn, "bob", identity)):
        with pytest.raises(PermissionError):
            act()
    dashboards.remove(fresh_conn, "carol", identity, admin=True)
    assert dashboards.listing(fresh_conn, "ann", DAY) == []


def test_dates_can_be_fixed_and_released(fresh_conn):
    identity = dashboards.save(fresh_conn, "ann", view(), DAY)["id"]
    dashboards.change(fresh_conn, "ann", identity, {"follow": False}, DAY)
    assert dashboards.open_(fresh_conn, "ann", identity, date(2027, 2, 3))["query"]["start"] == "2026-11-01"
    assert dashboards.change(fresh_conn, "ann", identity, {"follow": True}, date(2027, 2, 3))["start"] == "2027-01-01"
    with pytest.raises(ValueError):
        dashboards.change(fresh_conn, "ann", identity, {"owner": "bob"}, DAY)


def test_a_tag_works_whatever_prefix_and_spelling_the_bill_uses():
    by_team = plan("cost by team this month", VOCAB, DAY)
    assert by_team["query"]["group_by"] == "tag:user_team" and by_team["notes"] == []
    prod = plan("prod cost this month", VOCAB, DAY)
    assert sorted(prod["query"]["filters"]["tag:user_env"]) == ["Production", "prod"]
    assert sorted(plan("cost of the search team this month", VOCAB, DAY)["query"]["filters"]["tag:user_team"]) == ["Search", "search"]


def test_a_missing_environment_or_cost_category_is_stated_not_replaced():
    bare = Vocabulary(VOCAB.services, VOCAB.accounts, VOCAB.regions, VOCAB.usage_types, {})
    assert plan("prod cost this month", bare, DAY)["status"] == "not_in_bill"
    assert plan("cost by cost category this month", VOCAB, DAY)["status"] == "unavailable"
    assert any("heatmap" in n for n in plan("heatmap of cost by region this month", VOCAB, DAY)["notes"])


def test_the_model_can_name_a_tag_without_knowing_its_prefix():
    from types import SimpleNamespace
    from costlens.agent.cloud_tools import dispatch
    seen = {}
    backend = SimpleNamespace(scope=SimpleNamespace(tag_keys=("user_team",)), query=lambda raw: seen.update(raw) or {"status": "ok"})
    dispatch(backend, "query_costs", {"start": "2026-12-01", "end": "2026-12-15", "kind": "explore", "metric": "unblended", "granularity": "total", "top_n": 8, "compare_start": "", "compare_end": "", "credits": "exclude", "group_by": "tag:team", "filters": [{"dimension": "tag:user:team", "values": ["search"]}]})
    assert seen["group_by"] == "tag:user_team" and seen["filters"] == {"tag:user_team": ["search"]}


@needs_browser
def test_save_share_link_and_remove_in_the_browser(page, app_url):
    page.context.grant_permissions(["clipboard-read", "clipboard-write"])
    body = {"title": "EC2 this week", "query": {"start": "2026-12-01", "end": "2026-12-03"}, "asked": None, "subject": "", "second": "region"}
    made = page.evaluate("b => window.CostLensUI.api('/api/dashboards', {method:'POST', body:b})", body)
    page.locator('.nav-item[data-view="dashboards"]').click()
    page.get_by_role("button", name="EC2 this week", exact=True).wait_for()
    page.get_by_role("button", name="Share", exact=True).click()
    page.get_by_text("Shared by you", exact=True).wait_for()
    page.get_by_role("button", name="Rename", exact=True).click()
    page.get_by_label("Dashboard name").fill("EC2 weekly")
    page.get_by_role("button", name="Save name", exact=True).click()
    page.get_by_role("button", name="EC2 weekly", exact=True).click()
    page.locator(".dash-title", has_text="EC2 weekly").wait_for()
    assert page.url.endswith(f"/?d={made['id']}")
    page.goto(app_url + f"/?d={made['id']}")  # the link alone opens it
    page.locator(".dash-title", has_text="EC2 weekly").wait_for()
    page.get_by_role("button", name="← All saved dashboards").click()
    assert page.url.rstrip("/") == app_url
    page.get_by_role("button", name="Remove", exact=True).click()
    page.get_by_text("No saved dashboards yet.", exact=True).wait_for()
    page.set_viewport_size({"width": 390, "height": 844})
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth + 1")
    assert not page.errors
