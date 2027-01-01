"""The first screen of Ask is a cost explorer: dates, daily or monthly, group by, filters, a chart and a table."""
import json
import os

from playwright.sync_api import expect

from .test_ui import app_url, browser, page, pytestmark  # noqa: F401 - shared fixtures


def months_result(q):
    buckets = ["2026-07", "2026-08", "2026-09", "2026-10", "2026-11", "2026-12"]
    names = ["AmazonEC2", "AmazonS3", "AWSELB", "AmazonRDS", "AmazonVPC", "AWSLambda", "AmazonCloudWatch"]
    series = [{"key": n, "name": n, "values_cents": [100 * (7 - i)] * 6, "total": f"{6 * (7 - i)}.00", "total_display": f"${6 * (7 - i)}.00", "share_pct": "10.0", "other_count": None}
              for i, n in enumerate(names)]
    totals = [sum(s["values_cents"][k] for s in series) for k in range(6)]
    return {"status": "ok", "kind": "explore", "query": q, "buckets": buckets if q["granularity"] == "monthly" else ["2026-12-01", "2026-12-02"],
            "series": series, "bucket_totals_cents": totals, "bucket_totals_nanos": [str(c * 10**7) for c in totals], "total_display": "$168.00", "range_label": "1 Jul – 18 Dec 2026", "metric_label": "Unblended cost",
            "comparison": {"label": "1 Jan – 30 Jun 2026", "total_display": "$120.00", "change_pct": "40.0"}, "warnings": [], "group_label": "Service"}


def test_cost_explorer_is_the_first_screen(page):  # noqa: F811
    asked = []

    def answer(route):
        q = json.loads(route.request.post_data)["query"]
        asked.append(q)
        route.fulfill(status=200, content_type="application/json", body=json.dumps({"result": months_result(q)}))
    page.route("**/api/query", answer)
    page.evaluate("""() => { localStorage.removeItem("costlens-explorer"); const s = window.CostLensUI.state.status; s.reference_date = "2026-12-18"; s.data_through = "2026-12-17";
        window.CostLensUI.state.dims = { service: [{ value: "AmazonEC2", label: "AmazonEC2" }, { value: "AmazonS3", label: "AmazonS3" }], region: [{ value: "us-east-1", label: "us-east-1" }], tags: { team: ["web"] } };
    }""")
    page.get_by_role("button", name="Cost explorer", exact=True).click()
    assert page.locator("#view-explorer").is_visible() and page.locator("#topbarTitle").inner_text() == "Cost explorer"
    box = page.locator("#explorerPage .explorer")
    box.get_by_text("$168.00").first.wait_for()
    assert "null" not in box.locator(".explorer-head").inner_text()  # an empty part is left out, never written as "null"
    q = asked[-1]
    assert (q["start"], q["end"], q["granularity"], q["group_by"], q["kind"]) == ("2026-07-01", "2026-12-19", "monthly", "service", "explore")
    assert box.locator("svg").count() >= 1 and page.locator("#glance .explorer").count() == 0  # its own tab; Ask keeps its summary
    assert box.locator("tbody tr").count() == 5 and box.locator("thead th").count() == 9  # five lines first; name, six months, total, share
    box.get_by_role("button", name="Show all 7").click()
    assert box.locator("tbody tr").count() == 7
    assert "▲ 40% vs 1 Jan – 30 Jun 2026" in box.locator(".explorer-sums").inner_text()
    if os.environ.get("SHOTS"):
        for width in (1440, 390):
            page.set_viewport_size({"width": width, "height": 900})
            for scheme in ("light", "dark"):
                page.emulate_media(color_scheme=scheme)
                page.wait_for_timeout(300)
                page.screenshot(path=f"{os.environ['SHOTS']}/explorer-{width}-{scheme}.png")
        page.set_viewport_size({"width": 1300, "height": 900})
    box.get_by_role("button", name="Daily").click()
    expect(box.locator("thead th")).to_have_count(3)  # by day: name, total, share
    assert asked[-1]["granularity"] == "daily"
    box.get_by_label("Dates").select_option("mtd")
    expect(box).not_to_have_class("explorer loading")
    box.get_by_role("button", name="EC2").first.click()  # a row opens that service by usage type
    page.locator(".explorer .chip", has_text="Service: EC2").wait_for()
    assert asked[-1]["filters"] == {"service": ["AmazonEC2"]} and asked[-1]["group_by"] == "usage_type" and asked[-1]["start"] == "2026-12-01"
    box.get_by_label("Filter", exact=True).select_option("region")
    box.locator(".explorer-values select").select_option("us-east-1")
    page.locator(".explorer .chip", has_text="Region: us-east-1").wait_for()
    assert asked[-1]["filters"] == {"service": ["AmazonEC2"], "region": ["us-east-1"]}
    assert json.loads(page.evaluate("localStorage.getItem('costlens-explorer')"))["range"] == "mtd"  # remembered for next time
    box.get_by_role("button", name="Clear filters").click()
    expect(page.locator(".explorer .chip")).to_have_count(0)
    assert asked[-1]["filters"] == {}
    for width in (390, 1300):
        page.set_viewport_size({"width": width, "height": 900})
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth + 1")
    box.get_by_role("button", name="Ask about this").click()  # the view as a question, in Ask
    page.locator("#view-chat").wait_for()
    assert page.locator("#visualizeTabs [data-tab=chat]").get_attribute("aria-current") == "page"
    assert not page.errors
