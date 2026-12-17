import json

from .test_ui import app_url, browser, page, pytestmark  # noqa: F401 - shared fixtures


def test_missing_data_is_explained_without_a_chart(page):  # noqa: F811
    page.fill("#question", "Carbon emissions per region")
    page.click("#sendBtn")
    page.wait_for_selector("[data-plan='unavailable']")
    assert page.locator(".dash").count() == 0
    assert not page.errors


def test_roles_change_the_suggested_questions(page):  # noqa: F811
    page.get_by_role("button", name="Engineering", exact=True).click()
    assert page.locator("#starterSuggestions button").first.inner_text().endswith("Open the Engineering dashboard")
    assert page.locator("#starterSuggestions button").nth(1).inner_text().startswith("EC2 cost")
    assert page.get_by_role("button", name="Engineering", exact=True).get_attribute("aria-pressed") == "true"
    assert not page.errors


def test_the_month_is_drawn_day_by_day(page):  # noqa: F811
    days, cents = [f"2026-12-{d:02d}" for d in range(1, 17)], [100] * 15 + [40]
    asked = []

    def answer(route):
        q = json.loads(route.request.post_data)["query"]
        asked.append(q)
        one = {"key": "AmazonEC2", "name": "AmazonEC2", "total": "15.40", "total_display": "$15.40", "values_cents": cents}
        result = {"status": "ok", "query": q, "buckets": days, "series": [one], "bucket_totals_cents": cents, "bucket_totals_nanos": [str(c * 10**7) for c in cents], "total_display": "$15.40", "days_with_data": 16}
        if q["kind"] == "variance":
            result = {"status": "ok", "query": q, "delta_pct": "54.0", "current": {"total": "15.40", "total_display": "$15.40", "days": 16}, "baseline": {"total": "10.00", "total_display": "$10.00", "days": 16},
                      "rows": [{"key": "AmazonEC2", "name": "AmazonEC2", "delta_cents": 540, "delta_display": "$5.40"}]}
        route.fulfill(status=200, content_type="application/json", body=json.dumps({"result": result}))
    page.route("**/api/query", answer)
    page.evaluate("""() => { const s = window.CostLensUI.state.status; s.reference_date = "2026-12-17"; s.data_through = "2026-12-16";
        document.getElementById("glance").hidden = false; window.CostLensDashboard.glance(document.getElementById("glance"), window.CostLens.ask); }""")
    page.locator(".days").wait_for()
    page.locator("#glance", has_text="About $31 by the end of the month").wait_for()  # the sentence arrives after the days
    assert page.locator("button.day").count() == 16 and page.locator(".day.ahead").count() == 15
    assert page.locator("button.day").last.get_attribute("aria-label") == "16 December: $0.40" and "About $31 by the end of the month" in page.locator("#glance").inner_text()
    for width in (390, 1300):
        page.set_viewport_size({"width": width, "height": 900})
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth + 1")
    assert not page.errors


def test_the_typeface_comes_from_the_app_itself(app_url):  # noqa: F811
    from urllib.request import urlopen
    with urlopen(app_url + "/static/onest.woff2") as r:
        assert r.headers["Content-Type"] == "font/woff2" and "immutable" in r.headers["Cache-Control"] and r.read(4) == b"wOF2"
