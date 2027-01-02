"""AI budgets for a person, a workload and a team: the month so far, where it is heading, and each alert level told once. Made-up data."""
from datetime import date, datetime, timezone
import json

import pytest

from costlens import store
from costlens.ingest import ai_providers as src
from costlens.query import ai_workloads as view
from costlens.workflow import ai_budgets as budgets
from costlens.workflow import ai_workloads as register

USD = 10**9
TODAY = date(2026, 12, 10)  # day 10 of a 31-day month
NOW = "2026-12-10T12:00:00+00:00"


def _conn(tmp_path):
    conn = store.connect(tmp_path / "t.sqlite")
    cost = lambda day, project, usd: {"day": day, "model": "claude-sonnet-4-5", "project": project, "kind": "input", "nanos": usd * USD}  # noqa: E731
    src.save(conn, "anthropic", date(2026, 11, 1), date(2026, 12, 11), {"costs": [cost("2026-12-03", "wrkspc_bot", 100), cost("2026-11-28", "wrkspc_bot", 999)], "usage": []},
             datetime(2026, 12, 10, 12, tzinfo=timezone.utc))
    conn.executemany("INSERT INTO ai_tool_seats (provider, user, plan) VALUES (?, ?, '')", [("cursor", "Priya@example.com"), ("cursor", "ravi@example.com")])
    conn.execute("INSERT INTO ai_tool_summary (provider, seat_price_nanos) VALUES ('cursor', ?)", (40 * USD,))
    conn.executemany("INSERT INTO ai_user_spend (provider, day, user, nanos) VALUES ('cursor', ?, 'priya@example.com', ?)", [("2026-12-05", 20 * USD), ("2026-11-30", 500 * USD)])
    conn.commit()
    return conn


def _found(conn):
    azure = {"cloud": "azure", "currency": "INR", "who": [{"name": "openai-eu", "account": "sub-1", "kind": "tokens", "owner": "", "n": 0,
                                                           "series": [["2026-11-30", 900 * USD], ["2026-12-04", 300 * USD]]}], "usage": [], "days": []}
    return view.month_sources(conn, [("azure", azure), ("gcp", None)], TODAY)


def test_this_months_sources_leave_last_month_out_and_a_cloud_that_fails_is_said(tmp_path):
    conn = _conn(tmp_path)
    found, down = _found(conn)
    assert sorted((f["source"], f["nanos"]) for f in found) == [("anthropic|wrkspc_bot", 100 * USD), ("azure|sub-1|openai-eu", 300 * USD)] and down == ["Google Cloud"]


def test_a_person_a_workload_and_a_team_each_measured_and_headed(tmp_path):
    conn = _conn(tmp_path)
    found, _ = _found(conn)
    bot = register.save(conn, {"name": "Support bot", "owner": "priya@example.com", "sources": ["anthropic|wrkspc_bot", "azure|sub-1|openai-eu"]}, "admin", NOW)
    register.save_people(conn, "email,team\npriya@example.com,Support\nravi@example.com,Platform")
    spent = budgets.spend(conn, found, TODAY)
    # Priya: a $40 seat for the month and $20 beyond it this month (November's $500 is not this month)
    person = budgets.measure(budgets.clean({"name": "Priya", "kind": "person", "target": "Priya@Example.com", "limit": "100"}), spent, TODAY)
    assert (person["fixed"], person["usage"], person["actual"], person["expected"], person["elapsed"], person["days"]) == (40 * USD, 20 * USD, 60 * USD, 102 * USD, 10, 31)
    assert person["reaches"] == "2026-12-30" and not person["reached"]  # $60 of $100 with $2 a day: the limit is met on day 30
    # the workload: $100 of dollars counts; the rupees stand beside it and are never converted
    work = budgets.measure(budgets.clean({"name": "Bot", "kind": "workload", "target": bot["id"], "limit": "250"}), spent, TODAY)
    assert (work["actual"], work["expected"], work["other"]) == (100 * USD, 310 * USD, {"INR": 300 * USD})
    rupees = budgets.measure(budgets.clean({"name": "Bot in rupees", "kind": "workload", "target": bot["id"], "limit": "250", "currency": "INR"}), spent, TODAY)
    assert (rupees["actual"], rupees["reached"], rupees["other"]) == (300 * USD, True, {"USD": 100 * USD})
    # the Support team: Priya and the workload she owns
    team = budgets.measure(budgets.clean({"name": "Support", "kind": "team", "target": "Support", "limit": "1000"}), spent, TODAY)
    assert (team["fixed"], team["usage"], team["actual"]) == (40 * USD, 120 * USD, 160 * USD)
    assert budgets.measure(budgets.clean({"name": "Nobody", "kind": "team", "target": "Sales", "limit": "5"}), spent, TODAY)["actual"] == 0


def test_each_alert_level_is_told_once_a_month(tmp_path):
    conn = _conn(tmp_path)
    found, _ = _found(conn)
    budgets.save(conn, {"name": "Priya", "kind": "person", "target": "priya@example.com", "limit": "70", "emails": ["lead@example.com", "Priya@example.com"]}, "admin", NOW)
    sent = []
    done = budgets.check_all(conn, found, TODAY, NOW, lambda to, subject, text: sent.append((to, subject, text)) or True, "https://costlens.example")
    # $60 of $70 is 86%: the 80% level; heading for $102: over 100%
    assert done == {"budgets": 1, "alerts": 2, "sent": 4} and {s[0] for s in sent} == {"lead@example.com", "priya@example.com"}
    subject, text = next((s[1], s[2]) for s in sent if "80%" in s[1])
    assert subject == "CostLens AI budget Priya: spend so far reached 80% of the limit" and "Spent so far: $60.00, of which seats $40.00" in text and "Nothing is stopped" in text
    assert budgets.check_all(conn, found, TODAY, NOW, lambda *a: sent.append(a) or True)["alerts"] == 0 and len(sent) == 4  # told once
    # a new month starts again: only the $40 seat so far, 57% of the limit, so nothing is due yet
    assert budgets.check_all(conn, [], date(2027, 1, 2), NOW, lambda *a: True)["alerts"] == 0
    assert budgets.kept(conn)[budgets.stored(conn)[0]["id"]]["measured"]["period_start"] == "2027-01-01"


def test_what_a_budget_may_hold():
    for bad in ({"name": "", "kind": "person", "target": "a@b.co", "limit": "1"}, {"name": "x", "kind": "robot", "target": "a", "limit": "1"},
                {"name": "x", "kind": "person", "target": "not-an-email", "limit": "1"}, {"name": "x", "kind": "team", "target": "T", "limit": "0"},
                {"name": "x", "kind": "team", "target": "T", "limit": "1.234"}, {"name": "x", "kind": "team", "target": "T", "limit": "5", "currency": "XYZ"},
                {"name": "x", "kind": "team", "target": "T", "limit": "5", "alerts": []}, {"name": "x", "kind": "team", "target": "T", "limit": "5", "emails": ["nope"]},
                {"name": "x", "kind": "team", "target": "T", "limit": "5", "cap": True}):
        with pytest.raises(budgets.BudgetError):
            budgets.clean(bad)
    assert budgets.clean({"name": "x", "kind": "team", "target": "T", "limit": "5"})["alerts"] == budgets.DEFAULT_ALERTS


def test_the_routes_set_list_and_remove(tmp_path, monkeypatch):
    import threading
    import urllib.request
    from costlens import server
    from costlens.workflow import workspace_access
    assert workspace_access.needed("/api/ai-providers/budgets", "aws") == ("ai",)
    monkeypatch.setattr("tempfile.tempdir", str(tmp_path))
    httpd = server.serve(str(tmp_path / "s.sqlite"), "127.0.0.1", 0)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{httpd.server_address[1]}"
    try:
        def post(path, body):
            req = urllib.request.Request(base + path, data=json.dumps(body).encode(), headers={"Content-Type": "application/json", "Origin": base}, method="POST")
            with urllib.request.urlopen(req) as r:
                return json.loads(r.read())
        made = post("/api/ai-providers/budgets", {"name": "Support", "kind": "team", "target": "Support", "limit": "500"})
        with urllib.request.urlopen(base + "/api/ai-providers/budgets") as r:
            doc = json.loads(r.read())
        row = doc["budgets"][0]
        assert doc["can_edit"] and (row["id"], row["written"]["limit"], row["written"]["actual"], row["pct"], row["label"]) == (made["id"], "$500.00", "$0.00", 0, "Support")
        assert post("/api/ai-providers/budgets/remove", {"id": made["id"]}) == {"removed": True}
        with urllib.request.urlopen(base + "/api/ai-providers/budgets?sample=1") as r:
            assert json.loads(r.read())["sample"] is True
    finally:
        httpd.shutdown()


def test_the_step_runs_with_the_ai_group():
    from costlens import jobs
    assert jobs.group_of("ai_budgets") == "ai"


from tests.test_ui import app_url, browser, page, pytestmark as needs_browser  # noqa: E402,F401


@needs_browser
def test_an_administrator_sets_a_budget_on_the_page(page, tmp_path):  # noqa: F811
    import os
    conn = _conn(tmp_path)
    found, _ = _found(conn)
    bot = register.save(conn, {"name": "Support bot", "owner": "priya@example.com", "sources": ["anthropic|wrkspc_bot"]}, "admin", NOW)
    register.save_people(conn, "email,team\npriya@example.com,Support")

    def answer(route):
        request = route.request
        try:
            if request.method == "POST":
                body = json.loads(request.post_data)
                done = {"removed": budgets.remove(conn, body["id"])} if request.url.endswith("/remove") else budgets.save(conn, body, "admin", NOW)
                return route.fulfill(status=200, content_type="application/json", body=json.dumps({"id": done.get("id"), **done} if "removed" not in done else done))
            from costlens import clouds
            from costlens.query.money_text import money
            spent, rows = budgets.spend(conn, found, TODAY), []
            for b in budgets.stored(conn):
                m = budgets.measure(b, spent, TODAY)
                with clouds.bill(b["currency"]):
                    written = {k: money(m[k]) for k in ("limit", "actual", "fixed", "usage", "expected")}
                rows.append({**b, "kind_label": budgets.KINDS[b["kind"]], "label": "Support bot" if b["kind"] == "workload" else b["target"], "limit_amount": str(b["limit_nanos"] // 10**9),
                             "measured": m, "written": written, "other": [], "pct": round(m["actual"] * 100 / m["limit"]), "expected_pct": round(m["expected"] * 100 / m["limit"]), "told": []})
            route.fulfill(status=200, content_type="application/json", body=json.dumps({"budgets": rows, "can_edit": True, "down": [], "today": TODAY.isoformat(),
                "choices": {"person": ["priya@example.com", "ravi@example.com"], "workload": [{"id": bot["id"], "name": "Support bot"}], "team": ["Support"]},
                "currencies": list(budgets.CURRENCIES), "defaults": budgets.DEFAULT_ALERTS}))
        except Exception as exc:
            route.fulfill(status=400, content_type="application/json", body=json.dumps({"error": str(exc)}))
    page.route("**/api/ai-providers/budgets**", answer)
    page.evaluate("window.CostLensWorkspaces.enter('ai')")
    page.wait_for_load_state("networkidle")
    page.locator('#k8sNav [data-ai="budgets"]').click()
    root = page.locator("#aiWorkspacePage")
    root.get_by_role("button", name="Set a budget").click()
    form = root.locator(".aiw-form")
    form.get_by_label("Name").fill("Support bot")
    assert form.get_by_label("Which").locator("option").all_inner_texts() == ["Support bot"]
    form.get_by_label("Monthly limit").fill("120")
    form.get_by_label("Email to").fill("lead@example.com")
    form.get_by_role("button", name="Set the budget").click()
    card = root.locator(".aib-card")
    card.wait_for()
    assert "$100.00" in card.inner_text() and "of $120.00 this month" in card.inner_text() and "Heading for $310.00" in card.inner_text()
    assert "At this pace it passes the limit on 12 Dec 2026." in card.inner_text()
    root.get_by_role("button", name="Set a budget").click()
    form = root.locator(".aiw-form")
    form.get_by_label("Name").fill("Priya")
    form.get_by_label("For").select_option("person")
    form.get_by_label("Which").select_option("priya@example.com")
    form.get_by_label("Monthly limit").fill("200")
    form.get_by_role("button", name="Set the budget").click()
    root.locator(".aib-card").nth(1).wait_for()
    assert "Seats $40.00 of it." in root.locator(".aib-card").nth(1).inner_text()
    if os.environ.get("SHOTS"):
        page.set_viewport_size({"width": 1440, "height": 1000}); page.screenshot(path=f"{os.environ['SHOTS']}/b_1440.png")
        page.emulate_media(color_scheme="dark"); page.set_viewport_size({"width": 390, "height": 844}); page.wait_for_timeout(300); page.screenshot(path=f"{os.environ['SHOTS']}/b_390_dark.png", full_page=True)
    for width in (390, 1440):
        page.set_viewport_size({"width": width, "height": 900})
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth + 1")
    assert not page.errors
