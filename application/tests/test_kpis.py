"""KPIs: exact sums, honest gaps, and the same meaning in Athena and the local database."""
from datetime import date
from types import SimpleNamespace

import pytest

from costlens.query import kpis
from costlens.query.athena import AthenaBackend
from tests.test_ui import app_url, browser, page, pytestmark as needs_browser

DAY = date(2026, 12, 6)
USD = 1_000_000_000


def day(d, **sums):
    return {"day": d, **dict.fromkeys(kpis.MEASURES, 0), **{k: v * USD for k, v in sums.items()}}


def cards(days, targets=None, key="user_team", today=DAY):
    found = kpis.report({"days": days, "tag_key": key}, targets or {}, today)
    return found, {k["id"]: k for k in found["kpis"]}


DECEMBER = [day(f"2026-12-0{n}", cost=10, used=8, tagged=2, rate_paid=6, rate_list=8, covered=3, uncovered=1, ec2=4, spot=1, graviton=2, old=0, gp2=1, gp3=3, s3=2,
                s3_standard=1, idle_ip=1, ai=5) for n in range(1, 6)]


def test_each_kpi_follows_its_formula():
    report, k = cards([*[day(f"2026-11-{n:02d}", cost=8) for n in range(1, 31)], *DECEMBER, day("2026-12-06", cost=999)])
    assert report["data_through"] == "2026-12-05" and report["bill"]["cost"] == "$50.00"  # today is still being billed
    shown = {name: c["display"] for name, c in k.items()}
    assert shown == {"month_cost": "$50.00", "month_pace": "$310.00", "month_change": "25.0%", "ai_cost": "$25.00", "tagged": "25.0%", "savings_rate": "25.0%",
                     "coverage": "75.0%", "spot": "25.0%", "graviton": "50.0%", "old": "0.0%", "gp3": "75.0%", "s3_standard": "50.0%", "idle_ip": "$5.00"}
    assert k["coverage"]["status"] == "met" and k["tagged"]["status"] == "missed" and k["idle_ip"]["status"] == "missed" and k["month_pace"]["status"] == "no_target"


def test_missing_evidence_is_never_zero():
    _, k = cards([day("2026-12-01", cost=1), day("2026-12-02", cost=1)], key=None)
    for name in ("month_pace", "month_change", "tagged", "savings_rate", "coverage", "spot", "graviton", "old", "gp3", "s3_standard"):
        assert k[name]["status"] == "no_data" and k[name]["display"] is None and k[name]["reason"], name
    assert cards([])[0]["status"] == "no_data"


def test_a_finished_month_is_compared_with_the_whole_month_before():
    october = [day(f"2026-10-{n:02d}", cost=1) for n in range(1, 32)]
    november = [day(f"2026-11-{n:02d}", cost=2) for n in range(1, 31)]
    _, k = cards(october + november, today=date(2026, 12, 1))
    assert k["month_change"]["display"] == "93.5%"  # 60 against 31, not 30


def test_targets_replace_defaults_and_can_be_removed():
    _, k = cards(DECEMBER, {"tagged": "20", "month_pace": "300", "coverage": None})
    assert (k["tagged"]["status"], k["month_pace"]["status"], k["coverage"]["status"]) == ("met", "missed", "no_target")
    assert kpis.parse_target("month_pace", "$1,250.50") == "1250.5" and kpis.parse_target("tagged", " 80% ") == "80" and kpis.parse_target("tagged", "") is None
    for kpi, raw in (("tagged", "lots"), ("tagged", "NaN"), ("month_pace", "-5"), ("month_cost", "5"), ("nope", "5")):
        with pytest.raises(ValueError):
            kpis.parse_target(kpi, raw)


def test_instance_families_are_told_apart():
    import re
    assert all(re.search(kpis.GRAVITON, t) for t in ("t4g.nano", "m7gd.large", "c6gn.xlarge", "im4gn.large", "a1.large", "x2gd.metal"))
    assert not any(re.search(kpis.GRAVITON, t) for t in ("t3.nano", "g4dn.xlarge", "g5.xlarge", "m6i.2xlarge", "p4de.24xlarge", "i4i.large"))
    assert re.search(kpis.OLD, "t2.nano") and not re.search(kpis.OLD, "t3.nano")


def test_the_athena_query_is_scoped_and_holds_no_user_text():
    backend = object.__new__(AthenaBackend)
    backend.scope = SimpleNamespace(accounts=("123456789012",), tag_keys=("Name", "user_team"), tables={"cur": "db.cur"}, max_rows=1000)
    backend._tables = {"cur": ({"resource_tags": "map<string,string>", "cost_analytics_effective_cost": "double", "savings_plan_savings_plan_effective_cost": "double"}, ["billing_period"])}
    backend.virtual = {}
    backend._table = lambda source: '"db"."cur"'
    sent = {}
    backend._execute = lambda source, sql, params: (sent.update(sql=sql, params=params), ([{"day": "2026-12-01", "other_currency": "0", **dict.fromkeys(kpis.MEASURES, "7")}], {}))[1]
    facts = kpis.athena_facts(backend, DAY)
    assert facts["tag_key"] == "user_team" and facts["days"][0]["cost"] == 7
    assert "element_at(resource_tags, 'user_team')" in sent["sql"] and "'123456789012'" in sent["params"] and "'2026-09-01'" in sent["params"]
    assert "cost_analytics_effective_cost" in sent["sql"] and "GROUP BY 1" in sent["sql"]


@needs_browser
def test_targets_are_set_on_the_page(page):
    page.route("**/api/kpis", lambda route: route.fulfill(status=200, content_type="application/json", body=__import__("json").dumps(
        {**cards(DECEMBER, TARGETS)[0], "can_edit": True})))
    page.locator('[data-tab="kpis"]').click()
    assert page.locator(".nav-item.active").inner_text() == "Visualize" and page.locator(".section-tab.active").inner_text() == "KPI dashboard"
    tagged = page.locator('[data-kpi="tagged"]')
    tagged.get_by_text("Off target", exact=True).wait_for()
    tagged.get_by_role("button", name="Change the target for Cost with an owner").click()
    tagged.get_by_label("Target for Cost with an owner in percent").fill("20")
    with page.expect_response("**/api/kpis/tagged") as saved:
        tagged.get_by_role("button", name="Save", exact=True).click()
    assert saved.value.json() == {"kpi": "tagged", "target": "20"}
    page.set_viewport_size({"width": 390, "height": 844})
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth + 1") and not page.errors
    page.evaluate("window.CostLensUI.showView('optimize')")
    assert page.locator("#visualizeTabs").is_hidden()


TARGETS = {}


def test_the_month_end_leaves_out_the_day_that_is_still_filling():
    billed = [day(f"2026-12-{n:02d}", cost=10) for n in range(1, 6)] + [{**day("2026-12-06", cost=0), "cost": 3 * USD}]
    assert cards(billed, today=date(2026, 12, 7))[1]["month_pace"]["display"] == "$310.00"
    assert cards(billed, today=date(2026, 12, 7))[1]["month_cost"]["display"] == "$53.00"
    november = [day(f"2026-11-{n:02d}", cost=2) for n in range(1, 31)]
    assert cards(november, today=date(2026, 12, 1))[1]["month_pace"]["display"] == "$60.00"
