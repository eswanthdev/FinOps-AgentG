"""The AI workload register: sources are proposed, an administrator confirms, and spend is by workload. All data is made up."""
from datetime import date, datetime, timezone
import json
import threading
import urllib.error
import urllib.request

import pytest

from costlens import store
from costlens.ingest import ai_providers as src
from costlens.query import ai_workloads as view
from costlens.workflow import ai_workloads as register

USD = 10**9
NOW = "2026-12-26T12:00:00+00:00"


def _conn(tmp_path):
    conn = store.connect(tmp_path / "t.sqlite")
    cost = lambda project, usd: {"day": "2026-12-20", "model": "claude-sonnet-4-5", "project": project, "kind": "input", "nanos": usd * USD}  # noqa: E731
    src.save(conn, "anthropic", date(2026, 12, 1), date(2026, 12, 27), {"costs": [cost("wrkspc_support-bot", 40), cost("default", 5)], "usage": []}, datetime(2026, 12, 26, 12, tzinfo=timezone.utc))
    return conn


def _found(conn):
    aws = {"cloud": "aws", "who": [{"name": "role/support-bot-prod", "account": "111111111111", "kind": "tokens", "owner": "", "n": 60 * USD, "series": []},
                                   {"name": "search_agent-Ab12Cd34Ef", "account": "111111111111", "kind": "memory", "owner": "", "n": 9 * USD, "series": []},
                                   {"name": "search_agent-Ab12Cd34Ef", "account": "111111111111", "kind": "tools", "owner": "", "n": USD, "series": []}]}
    azure = {"cloud": "azure", "currency": "INR", "who": [{"name": "openai-eu", "account": "sub-1", "kind": "tokens", "owner": "", "n": 700 * USD, "series": []}]}
    return view.provider_sources(conn, date(2026, 12, 26)) + view.cloud_sources(aws, {"111111111111": "Production"}) + view.cloud_sources(azure)


def test_what_is_found_is_proposed_with_a_name_read_from_the_source(tmp_path):
    conn = _conn(tmp_path)
    found = view.report(conn, _found(conn))
    assert found["workloads"] == [] and found["in_workloads"] == []
    assert [(f["source"], f["label"], f["where"], f["suggested"], f["cost"]) for f in found["found"]] == [
        ("azure|sub-1|openai-eu", "openai-eu", "Azure, sub-1, model calls", "Openai eu", "₹700.00"),
        ("aws|111111111111|role/support-bot-prod", "role/support-bot-prod", "AWS, Production, model calls", "Support bot prod", "$60.00"),
        ("anthropic|wrkspc_support-bot", "wrkspc_support-bot", "Anthropic workspace", "Support bot", "$40.00"),
        ("aws|111111111111|search_agent-Ab12Cd34Ef", "search_agent", "AWS, Production, agent runtime", "Search agent", "$10.00"),
        ("anthropic|default", "Anthropic, everything without a workspace or project", "Anthropic", "Anthropic", "$5.00")]
    assert [(t["currency"], t["cost"]) for t in found["not_in_workloads"]] == [("USD", "$115.00"), ("INR", "₹700.00")]  # two bills, never one number


def test_a_confirmed_workload_gathers_its_sources_and_a_source_is_in_one_only(tmp_path):
    conn = _conn(tmp_path)
    saved = register.save(conn, {"name": "Support bot", "owner": "priya@example.com", "purpose": "Answers customer tickets", "serves": "customers",
                                 "sources": ["anthropic|wrkspc_support-bot", "aws|111111111111|role/support-bot-prod"]}, "admin@example.com", NOW)
    found = view.report(conn, _found(conn))
    bot = found["workloads"][0]
    assert (bot["name"], bot["owner"], bot["serves_label"], bot["confirmed_by"], bot["cost"]) == ("Support bot", "priya@example.com", "Customers", "admin@example.com", [{"currency": "USD", "nanos": 100 * USD, "cost": "$100.00"}])
    assert [s["cost"] for s in bot["sources"]] == ["$40.00", "$60.00"] and len(found["found"]) == 3
    assert [(t["currency"], t["cost"]) for t in found["in_workloads"]] == [("USD", "$100.00")] and [t["cost"] for t in found["not_in_workloads"]] == ["$15.00", "₹700.00"]
    with pytest.raises(register.WorkloadError, match="already in the workload Support bot"):
        register.save(conn, {"name": "Search", "sources": ["aws|111111111111|role/support-bot-prod"]}, "a", NOW)
    with pytest.raises(register.WorkloadError, match="Another workload has this name"):
        register.save(conn, {"name": "support BOT", "sources": ["anthropic|default"]}, "a", NOW)
    for bad in ({"name": "", "sources": ["a|b"]}, {"name": "x", "sources": []}, {"name": "x", "sources": ["no-bar"]}, {"name": "x", "serves": "robots", "sources": ["a|b"]}, {"name": "x" * 81, "sources": ["a|b"]},
                {"id": "gone", "name": "x", "sources": ["a|b"]}):
        with pytest.raises(register.WorkloadError):
            register.save(conn, bad, "a", NOW)
    # changing it replaces its sources; one that stopped spending stays listed and says so
    register.save(conn, {"id": saved["id"], "name": "Support bot", "sources": ["anthropic|wrkspc_support-bot", "openai|proj_old"]}, "admin@example.com", NOW)
    again = view.report(conn, _found(conn))["workloads"][0]
    assert [(s["label"], s["where"], s["cost"]) for s in again["sources"]] == [("wrkspc_support-bot", "Anthropic workspace", "$40.00"), ("proj_old", "No spend in the last 30 days", None)] and again["cost"][0]["cost"] == "$40.00"
    assert register.remove(conn, saved["id"]) and not register.remove(conn, saved["id"]) and view.report(conn, _found(conn))["workloads"] == []


def test_the_routes_list_save_and_remove(tmp_path, monkeypatch):
    from costlens import server
    from costlens.workflow import workspace_access
    assert workspace_access.needed("/api/ai-providers/workloads", "aws") == ("ai",)
    monkeypatch.setattr("tempfile.tempdir", str(tmp_path))
    httpd = server.serve(str(tmp_path / "s.sqlite"), "127.0.0.1", 0)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{httpd.server_address[1]}"
    try:
        def post(path, body):
            req = urllib.request.Request(base + path, data=json.dumps(body).encode(), headers={"Content-Type": "application/json", "Origin": base}, method="POST")
            with urllib.request.urlopen(req) as r:
                return json.loads(r.read())
        saved = post("/api/ai-providers/workloads", {"name": "Support bot", "serves": "customers", "sources": ["anthropic|wrkspc_x"]})
        with urllib.request.urlopen(base + "/api/ai-providers/workloads") as r:
            doc = json.loads(r.read())
        assert doc["can_edit"] is True and [w["name"] for w in doc["workloads"]] == ["Support bot"] and doc["down"] == []
        with pytest.raises(urllib.error.HTTPError) as refused:
            post("/api/ai-providers/workloads", {"name": "Support bot", "sources": ["anthropic|other"]})
        assert refused.value.code == 400 and "Another workload has this name" in refused.value.read().decode()
        assert post("/api/ai-providers/workloads/remove", {"id": saved["id"]}) == {"removed": True}
        with urllib.request.urlopen(base + "/api/ai-providers/workloads?sample=1") as r:
            sample = json.loads(r.read())
        assert sample["sample"] is True and sample["can_edit"] is False and sample["workloads"] == [] and sample["found"]
    finally:
        httpd.shutdown()


from tests.test_ui import app_url, browser, page, pytestmark as needs_browser  # noqa: E402,F401


@needs_browser
def test_an_administrator_confirms_a_workload_on_the_page(page, tmp_path):  # noqa: F811
    import os
    conn = _conn(tmp_path)
    today, apps = date(2026, 12, 26), view.cloud_apps({"cloud": "aws", "apps": [{"app": "support", "service": "AmazonEC2", "n": 50 * USD}]})

    def answer(route):
        request = route.request
        try:
            if request.method == "POST":
                body = json.loads(request.post_data)
                done = ({"removed": register.remove(conn, body["id"])} if request.url.endswith("/remove") else {"people": register.save_people(conn, body["people"])} if request.url.endswith("/people")
                        else register.save(conn, body, "admin@example.com", NOW))
                return route.fulfill(status=200, content_type="application/json", body=json.dumps(done))
            report = view.report(conn, _found(conn), apps, today)
            route.fulfill(status=200, content_type="application/json", body=json.dumps({**report, "teams": view.teams(conn, report["workloads"], today), "down": ["Google Cloud"], "can_edit": True}))
        except register.WorkloadError as exc:
            route.fulfill(status=400, content_type="application/json", body=json.dumps({"error": str(exc)}))
        except Exception as exc:  # said on the page, so a fault here is not a silent wait
            route.fulfill(status=500, content_type="application/json", body=json.dumps({"error": repr(exc)}))
    page.route("**/api/ai-providers/workloads**", answer)
    page.evaluate("window.CostLensWorkspaces.enter('ai')")
    page.wait_for_load_state("networkidle")
    page.locator('#k8sNav [data-ai="workloads"]').click()
    root = page.locator("#aiWorkspacePage")
    root.locator('tr[data-source="anthropic|wrkspc_support-bot"]').wait_for()
    assert page.locator("#topbarTitle").inner_text() == "Workloads" and "Google Cloud could not be read just now" in root.inner_text()
    assert "In no workload yet" in root.inner_text() and "$115.00 and ₹700.00" in root.inner_text() and "None yet. Make the first one" in root.inner_text()
    root.locator('tr[data-source="anthropic|wrkspc_support-bot"]').get_by_role("button", name="Make a workload").click()
    form = root.locator(".aiw-form")
    assert form.get_by_label("Name").input_value() == "Support bot"  # the name read from the source, for the administrator to correct
    form.get_by_label("Owner").fill("priya@example.com")
    form.get_by_label("Serves").select_option("customers")
    if os.environ.get("SHOTS"):
        page.set_viewport_size({"width": 1440, "height": 1000}); page.screenshot(path=f"{os.environ['SHOTS']}/w_form_1440.png")
    form.get_by_role("button", name="Confirm the workload").click()
    row = root.locator("tr[data-workload]")
    row.wait_for()
    assert [t.replace("\n", " | ") for t in row.locator("td").all_inner_texts()[:6]] == ["Support bot | Made of wrkspc_support-bot", "priya@example.com", "Customers", "$40.00", "Not stated", "No tickets given"]
    # a second source joins it from the list below
    root.locator('tr[data-source="aws|111111111111|role/support-bot-prod"]').get_by_label("Add role/support-bot-prod to a workload").select_option(label="Support bot")
    assert root.locator(".aiw-sources li").count() == 2
    form = root.locator(".aiw-form")
    form.locator(".aiw-check input").check()  # the cloud application around it, at its cost on the bill
    form.get_by_label("People and other cost a month").fill("250")
    form.get_by_label("Tickets in the last 30 days").fill("400")
    form.get_by_role("button", name="Save").click()
    root.locator("tr[data-workload] td", has_text="$100.00").first.wait_for()
    row = root.locator("tr[data-workload]")
    assert row.locator('[data-cell="whole"]').inner_text().split("\n") == ["$400.00", "AI is 25% of it"]
    assert row.locator('[data-cell="ticket"]').inner_text().split("\n") == ["$1.00", "400 tickets; AI alone $0.25"]
    # who is in which team: one pasted list, and the workload's owner puts its cost with her team
    teams = root.locator('[data-section="teams"]')
    teams.locator("summary").click()
    teams.get_by_label("People and their teams").fill("email,team,cost centre\npriya@example.com,Support,CC-10")
    teams.get_by_role("button", name="Save the list").click()
    teams.locator('tr[data-team="Support"]').wait_for()
    assert teams.locator('tr[data-team="Support"] td').all_inner_texts() == ["Support", "0", "", "", "Support bot", "$100.00"]
    teams.get_by_role("button", name="Cost centre").click()
    assert teams.locator('tr[data-team="CC-10"] td').last.inner_text() == "$100.00"
    assert root.locator("tr[data-source]").count() == 3 and "$15.00 and ₹700.00" in root.inner_text()
    if os.environ.get("SHOTS"):
        page.screenshot(path=f"{os.environ['SHOTS']}/w_1440.png")
        page.emulate_media(color_scheme="dark"); page.set_viewport_size({"width": 390, "height": 844}); page.wait_for_timeout(300); page.screenshot(path=f"{os.environ['SHOTS']}/w_390_dark.png", full_page=True)
    for width in (390, 1440):
        page.set_viewport_size({"width": width, "height": 900})
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth + 1")
    remove = root.locator("tr[data-workload]").get_by_role("button", name="Remove")
    remove.click()  # asks once more on the button itself
    assert root.locator("tr[data-workload]").count() == 1
    root.locator("tr[data-workload]").get_by_role("button", name="Remove it?").click()
    root.locator('tr[data-source="anthropic|wrkspc_support-bot"]').wait_for()
    assert root.locator("tr[data-workload]").count() == 0 and not page.errors


def test_total_cost_cost_per_ticket_and_spend_by_team(tmp_path):
    conn = _conn(tmp_path)
    today = date(2026, 12, 26)
    apps = view.cloud_apps({"cloud": "aws", "apps": [{"app": "support", "service": "AmazonEC2", "n": 30 * USD}, {"app": "support", "service": "AmazonRDS", "n": 20 * USD}, {"app": "shop", "service": "AmazonEC2", "n": 7 * USD}]})
    assert [(a["app"], a["nanos"]) for a in sorted(apps, key=lambda a: a["app"])] == [("aws|shop", 7 * USD), ("aws|support", 50 * USD)]
    base = {"name": "Support bot", "owner": "Priya@Example.com", "serves": "customers", "sources": ["anthropic|wrkspc_support-bot", "aws|111111111111|role/support-bot-prod"]}
    saved = register.save(conn, {**base, "apps": ["aws|support"], "people_amount": "250.50", "people_currency": "USD", "tickets": 400}, "admin", NOW)
    bot = view.report(conn, _found(conn), apps, today)["workloads"][0]
    # $100 of AI, $50 of cloud around it as the bill has it, $250.50 of people as typed: the tokens are a quarter of the whole
    assert (bot["cost"][0]["cost"], bot["around"][0]["cost"], bot["people"][0]["cost"], bot["total"][0]["cost"], bot["ai_share"]) == ("$100.00", "$50.00", "$250.50", "$400.50", "25%")
    assert (bot["tickets"], bot["tickets_basis"], bot["per_ticket"][0]["cost"], bot["per_ticket_total"][0]["cost"]) == (400, "typed on 2026-12-26 for the last 30 days", "$0.25", "$1.00")
    found = view.report(conn, _found(conn), apps, today)
    assert [(a["label"], a["taken"]) for a in found["apps"]] == [("support", True), ("shop", False)]
    with pytest.raises(register.WorkloadError, match="already around the workload Support bot"):
        register.save(conn, {"name": "Shop search", "sources": ["anthropic|default"], "apps": ["aws|support"]}, "admin", NOW)
    # a count for each day wins over the typed number, and only the days inside the 30 days count
    register.save(conn, {**base, "id": saved["id"], "tickets": 400, "tickets_csv": "day,tickets\n2026-12-20,30\n2026-12-21,20\n2026-10-01,999\n"}, "admin", NOW)
    bot = view.report(conn, _found(conn), apps, today)["workloads"][0]
    assert (bot["tickets"], bot["tickets_basis"], bot["per_ticket"][0]["cost"], bot["total"], bot["per_ticket_total"]) == (50, "2 of the last 30 days in the ticket file", "$2.00", [], [])
    for bad in ({"tickets": 0}, {"tickets": 1.5}, {"people_amount": "abc"}, {"people_amount": "1.234"}, {"people_currency": "XYZ", "people_amount": "1"}, {"apps": ["nobar"]},
                {"tickets_csv": "2026-12-20,x"}, {"tickets_csv": "2026-12-20,1\n2026-12-20,2"}, {"tickets_csv": "day,tickets\n"}):
        with pytest.raises(register.WorkloadError):
            register.save(conn, {**base, "id": saved["id"], **bad}, "admin", NOW)
    register.save(conn, {"name": "Shop search", "owner": "platform", "sources": ["azure|sub-1|openai-eu"]}, "admin", NOW)

    # one map of people to teams; seats at the seat price, what a tool says a person spent, and the workloads a team owns
    assert register.save_people(conn, "email,team,cost centre\npriya@example.com,Support,CC-10\nRavi@example.com,Platform,CC-20\nmeena@example.com;Platform;CC-20\n") == 3
    conn.executemany("INSERT INTO ai_tool_seats (provider, user, plan) VALUES (?, ?, '')", [("github_copilot", "priya@example.com"), ("github_copilot", "ravi@example.com"), ("cursor", "Ravi@example.com"), ("cursor", "stranger@example.com")])
    conn.executemany("INSERT INTO ai_tool_summary (provider, seat_price_nanos) VALUES (?, ?)", [("github_copilot", 19 * USD), ("cursor", 40 * USD)])
    conn.execute("INSERT INTO ai_user_spend (provider, day, user, nanos) VALUES ('cursor', '2026-12-20', 'ravi@example.com', ?)", (6 * USD,))
    conn.commit()
    by = view.teams(conn, view.report(conn, _found(conn), apps, today)["workloads"], today)
    rows = {t["name"]: t for t in by["teams"]}
    assert (rows["Support"]["people"], rows["Support"]["seats"], rows["Support"]["workloads"], [c["cost"] for c in rows["Support"]["total"]]) == (1, "$19.00", ["Support bot"], ["$119.00"])
    # the Platform team owns a workload billed in rupees: its dollars and its rupees stand side by side
    assert (rows["Platform"]["people"], rows["Platform"]["seats"], rows["Platform"]["usage"], [c["cost"] for c in rows["Platform"]["total"]]) == (1, "$59.00", "$6.00", ["$65.00", "₹700.00"])
    assert rows[None]["people"] == 1 and rows[None]["seats"] == "$40.00" and by["unmapped"] == ["stranger@example.com"] and [t["name"] for t in by["teams"]][-1] is None
    assert {c["name"]: [x["cost"] for x in c["total"]] for c in by["cost_centres"]} == {"CC-10": ["$119.00"], "CC-20": ["$65.00", "₹700.00"], None: ["$40.00"]}
    for bad in ("not-an-email,Team", "a@b.c,", 5):
        with pytest.raises(register.WorkloadError):
            register.save_people(conn, bad)
