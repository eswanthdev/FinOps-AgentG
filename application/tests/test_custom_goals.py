"""Goals people write in their own words: checked, measured on the bill with the KPI tracker, saved and deleted."""
import json

import pytest

from costlens.agent import goal_language
from costlens.query import custom_goals, kpi_tracker

from .test_kpi_tracker import DAY, USD, line, read  # noqa: F401 - the tracker's sample bill
from .test_server import call, server  # noqa: F401 - fixtures

SQL_SERVER = {"name": "No SQL Server on RDS", "measure": "share", "better": "at_most", "target": "0",
              "part": [{"field": "service", "op": "is", "value": "AmazonRDS"}, {"field": "engine", "op": "contains", "value": "SQL Server"}],
              "whole": [{"field": "service", "op": "is", "value": "AmazonRDS"}]}
S3_CAP = {"name": "S3 under $5", "measure": "spend", "better": "at_most", "target": "$5", "part": [{"field": "service", "op": "is", "value": "AmazonS3"}]}


def test_a_goal_is_checked_and_said_back_in_plain_words():
    goal = custom_goals.validate(SQL_SERVER)
    assert goal["target"] == "0" and goal["whole"] == SQL_SERVER["whole"]
    assert custom_goals.describe(goal) == "Spend where service is AmazonRDS and engine contains SQL Server, as a share of spend where service is AmazonRDS: at most 0%."
    assert custom_goals.describe(custom_goals.validate(S3_CAP)) == "Spend where service is AmazonS3: at most $5 a month."
    bad = [{**SQL_SERVER, "part": []}, {**SQL_SERVER, "target": "120"}, {**SQL_SERVER, "target": "-1"}, {**SQL_SERVER, "target": "1.234"}, {**SQL_SERVER, "target": True},
           {**SQL_SERVER, "part": [{"field": "cpu", "op": "is", "value": "high"}]}, {**SQL_SERVER, "part": [{"field": "engine", "op": "like", "value": "%"}]},
           {**SQL_SERVER, "name": "x"}, {**SQL_SERVER, "sql": "DROP TABLE"}, {**S3_CAP, "whole": SQL_SERVER["whole"]}, {**SQL_SERVER, "measure": "count"}]
    for spec in bad:
        with pytest.raises(ValueError):
            custom_goals.validate(spec)


def test_values_are_quoted_never_run():
    test = custom_goals.sums([{"id": 7, "spec": custom_goals.validate({**S3_CAP, "part": [{"field": "usage_type", "op": "contains", "value": "x' OR 1=1 --"}]})}])["g7_part"]
    assert test == "(strpos(lower(coalesce(CAST(usage AS VARCHAR), '')), 'x'' or 1=1 --') > 0)"


def test_written_goals_are_measured_on_the_bill():
    db = lambda engine: {"database_engine": engine, "license_model": "License included", "physical_processor": "Intel Xeon Family"}
    goals = [{"id": 1, "spec": custom_goals.validate(SQL_SERVER)}, {"id": 2, "spec": custom_goals.validate(S3_CAP)}]
    lines = [line("AmazonRDS", "InstanceUsage:db.m5.large", 30, size="db.m5.large", resource="a", product=db("SQL Server SE")),
             line("AmazonRDS", "InstanceUsage:db.m5.large", 70, size="db.m5.large", resource="b", product=db("PostgreSQL")),
             line("AmazonS3", "TimedStorage-ByteHrs", 9, op="StandardStorage", unit="GB-Mo", product={"volume_type": "Standard"})]
    facts, _ = read(lines, "", goals)
    november = next(r for r in facts["rows"] if r["month"] == "2026-11")
    assert (november["g1_part"], november["g1_whole"], november["g2_part"]) == (30 * USD, 100 * USD, 9 * USD)
    r = kpi_tracker.report(facts, {}, DAY, None, goals)
    mine = {s["id"]: s for s in r["specs"] if s.get("custom")}
    assert mine["goal1"]["group"] == "Your goals" and mine["goal1"]["unit"] == "%" and mine["goal2"]["unit"] == "$" and mine["goal1"]["saving"] is None
    cells = {k["id"]: k["cells"] for k in r["groups"][0]["kpis"]}
    at = [m["month"] for m in r["months"]].index("2026-11")
    assert (cells["goal1"][at]["value"], cells["goal1"][at]["met"]) == ("30%", False)
    assert (cells["goal2"][at]["value"], cells["goal2"][at]["met"]) == ("$9.00", False) and cells["goal2"][-1]["value"] == "$9.00"  # the total adds the months


class Turn:
    def __init__(self, content):
        self.content = content


class Client:
    def __init__(self, content):
        self.content, self.asked = content, []

    def create(self, prompt, messages, tools):
        self.asked.append((prompt, messages, tools))
        return Turn(self.content)


def test_words_become_a_checked_goal_or_a_question_back():
    client = Client([{"type": "tool_use", "name": "define_goal", "input": SQL_SERVER}])
    assert goal_language.translate("RDS should not run SQL Server", client) == custom_goals.validate(SQL_SERVER)
    assert "engine" in client.asked[0][0] and client.asked[0][2][0]["name"] == "define_goal"
    with pytest.raises(ValueError, match="CPU use is not on the bill"):
        goal_language.translate("keep CPU under 50%", Client([{"type": "text", "text": "CPU use is not on the bill."}]))
    with pytest.raises(ValueError):  # what the model sends is checked like anything else
        goal_language.translate("x", Client([{"type": "tool_use", "name": "define_goal", "input": {**SQL_SERVER, "target": "500"}}]))
    with pytest.raises(ValueError, match="AI model"):
        goal_language.translate("x", None)
    as_text = "Here is the goal:\n```json\n" + json.dumps(SQL_SERVER, indent=2) + "\n```"  # seen on the live site
    assert goal_language.translate("RDS should not run SQL Server", Client([{"type": "text", "text": as_text}])) == custom_goals.validate(SQL_SERVER)
    with pytest.raises(ValueError, match="target"):  # written out or not, it is checked
        goal_language.translate("x", Client([{"type": "text", "text": json.dumps({**SQL_SERVER, "target": "500"})}]))
    assert "define_goal" in client.asked[0][0] and "Never write the goal out" in client.asked[0][0]


def test_goals_are_saved_listed_and_deleted(server, monkeypatch):  # noqa: F811
    status, found, _ = call(server, "POST", "/api/kpi-goals/draft", {"words": "RDS should not run SQL Server"})
    assert status == 400 and "AI model" in found["error"]  # no model here
    status, saved, _ = call(server, "POST", "/api/kpi-goals", {"goal": SQL_SERVER, "words": "RDS should not run SQL Server"})
    assert status == 201 and saved["goal"]["name"] == "No SQL Server on RDS"
    assert call(server, "POST", "/api/kpi-goals", {"goal": {**SQL_SERVER, "target": "500"}, "words": "x"})[0] == 400
    status, page, _ = call(server, "GET", "/api/kpis")
    mine = [s for s in page["tracker"]["specs"] if s.get("custom")]
    assert status == 200 and [(s["name"], s["words"], s["goal"]) for s in mine] == [("No SQL Server on RDS", "RDS should not run SQL Server", "0")]
    assert not any("Graviton" in s["name"] for s in page["tracker"]["specs"])
    status, changed, _ = call(server, "POST", f"/api/kpi-goals/{saved['id']}", {"target": "12.5"})
    assert status == 200 and changed["target"] == "12.5" and changed["goal"]["part"] == SQL_SERVER["part"]
    assert call(server, "POST", f"/api/kpi-goals/{saved['id']}", {"target": "500"})[0] == 400
    assert call(server, "POST", f"/api/kpi-goals/{saved['id']}", {"target": "5", "part": []})[0] == 400  # only the target can change
    assert call(server, "POST", "/api/kpi-goals/999", {"target": "5"})[0] == 404
    assert [s["goal"] for s in call(server, "GET", "/api/kpis")[1]["tracker"]["specs"] if s.get("custom")] == ["12.5"]
    status, _, _ = call(server, "DELETE", f"/api/kpi-goals/{saved['id']}", {})
    assert status == 200 and not [s for s in call(server, "GET", "/api/kpis")[1]["tracker"]["specs"] if s.get("custom")]
    assert call(server, "DELETE", f"/api/kpi-goals/{saved['id']}", {})[0] == 404


from .test_kpi_tracker import ROWS, needs_browser  # noqa: E402
from .test_ui import app_url, browser, page, pytestmark  # noqa: E402,F401 - shared fixtures


@needs_browser
def test_write_a_goal_on_the_goals_tab(page):  # noqa: F811
    import os
    from costlens.query import kpis
    saved, sent = [], []

    def answer(route):
        own = kpis.report({"days": [{"day": "2026-12-01", **dict.fromkeys(kpis.MEASURES, USD)}], "tag_key": None}, {}, DAY)
        written = [{"id": 5, "spec": custom_goals.validate(g), "words": "RDS should not run SQL Server"} for g in saved]
        rows = [{**r, "g5_part": 3 * USD, "g5_whole": 10 * USD} for r in ROWS]
        route.fulfill(status=200, content_type="application/json", body=json.dumps({**own, "tracker": kpi_tracker.report({"rows": rows, "oldest": "2025-01-01"}, {}, DAY, None, written), "group": "", "can_edit": True}))

    def draft(route):
        sent.append(json.loads(route.request.post_data))
        route.fulfill(status=200, content_type="application/json", body=json.dumps({"goal": custom_goals.validate(SQL_SERVER), "sentence": custom_goals.describe(custom_goals.validate(SQL_SERVER))}))

    def keep(route):
        body = json.loads(route.request.post_data)
        saved.append(body["goal"])
        route.fulfill(status=201, content_type="application/json", body=json.dumps({"id": 5, **body}))

    def change(route):
        body = json.loads(route.request.post_data)
        if route.request.method == "POST":
            targets.append(body)
            saved[0] = {**saved[0], "target": body["target"]}
            route.fulfill(status=200, content_type="application/json", body=json.dumps({"id": 5, "target": body["target"]}))
        else:
            saved.clear()
            route.fulfill(status=200, content_type="application/json", body=json.dumps({"deleted": 5}))
    targets = []
    page.route("**/api/kpis", answer)
    page.route("**/api/kpi-goals/draft", draft)
    page.route("**/api/kpi-goals", keep)
    page.route("**/api/kpi-goals/5", change)
    page.locator('[data-tab="kpis"]').click()
    page.get_by_text("goals met in Nov").wait_for()
    page.get_by_role("tab", name="Goals").click()
    page.get_by_text("No goals of your own yet.").wait_for()
    page.get_by_label("Write a goal in plain words").fill("RDS should not run SQL Server")
    page.get_by_role("button", name="Create goal").click()
    page.get_by_text("as a share of spend where service is AmazonRDS: at most 0%").wait_for()
    assert sent == [{"words": "RDS should not run SQL Server"}]
    page.get_by_role("button", name="Save goal").click()
    mine = page.locator("[data-written='5']")
    mine.wait_for()
    assert "No SQL Server on RDS" in mine.inner_text() and "Written as: RDS should not run SQL Server" in mine.inner_text() and "goal not met" in mine.inner_text()
    if os.environ.get("SHOTS"):
        for width in (1440, 390):
            page.set_viewport_size({"width": width, "height": 900})
            page.wait_for_timeout(300)
            page.screenshot(path=f"{os.environ['SHOTS']}/goals-{width}.png")
            section = page.locator("section.kg", has=page.get_by_role("heading", name="Optimization KPIs"))
            section.locator('[data-goal="goal5"]').scroll_into_view_if_needed()
            page.wait_for_timeout(200)
            page.screenshot(path=f"{os.environ['SHOTS']}/goal-row-{width}.png")
        page.set_viewport_size({"width": 1280, "height": 900})
    listed = page.locator("section.kg", has=page.get_by_role("heading", name="Optimization KPIs")).locator('[data-goal="goal5"]')
    assert "No SQL Server on RDS" in listed.inner_text() and "Nov: 30%. Your goal." in listed.inner_text() and "Saving rate" not in listed.inner_text()
    assert listed.get_by_label("No SQL Server on RDS goal in percent").input_value() == "0"
    listed.get_by_label("No SQL Server on RDS goal in percent").fill("40")
    listed.get_by_label("No SQL Server on RDS goal in percent").press("Enter")
    page.get_by_text("Spend where service is AmazonRDS and engine contains SQL Server, as a share of spend where service is AmazonRDS: at most 40%.").first.wait_for()
    assert targets == [{"target": "40"}]
    page.get_by_text("Nov: 30%, goal met").wait_for()  # reloaded: the new target is met
    assert page.locator('[data-goal="goal5"] input[type="range"]').input_value() == "40"
    page.get_by_role("tab", name="Month by month").click()
    row = page.locator('[data-kpi="goal5"]')
    assert row.locator(".kt-goal").inner_text() == "≤ 40%" and "30%" in row.inner_text()
    assert page.get_by_text("Your goals", exact=True).count() >= 1
    page.get_by_role("tab", name="Goals").click()
    page.get_by_role("button", name="Delete the goal No SQL Server on RDS").click()
    page.get_by_role("button", name="Delete No SQL Server on RDS for everybody?").click()
    page.get_by_text("No goals of your own yet.").wait_for()
    assert not page.errors


def test_words_reach_the_model_through_the_cloud_path(monkeypatch):
    """The same path the live site takes: application -> runtime -> model -> checked goal."""
    from costlens import cloud_app
    from costlens.agent import cloud_runtime
    monkeypatch.setattr(cloud_app, "local_runtime", lambda: True)
    monkeypatch.setattr(cloud_app, "local_backend", lambda: None)
    monkeypatch.setattr(cloud_runtime, "make_client", lambda: Client([{"type": "tool_use", "name": "define_goal", "input": SQL_SERVER}]))
    assert cloud_app.compile_goal("RDS should not run SQL Server") == {"goal": custom_goals.validate(SQL_SERVER)}
    monkeypatch.setattr(cloud_runtime, "make_client", lambda: Client([{"type": "text", "text": "CPU use is not on the bill."}]))
    assert cloud_app.compile_goal("keep CPU low") == {"clarification": "CPU use is not on the bill."}


def test_a_new_target_reuses_the_sums_from_the_bill():
    from costlens import cloud_app
    low, high = custom_goals.validate(SQL_SERVER), custom_goals.validate({**SQL_SERVER, "target": "40"})
    assert cloud_app._measured(low) == cloud_app._measured(high) and custom_goals.sums([{"id": 1, "spec": cloud_app._measured(high)}]) == custom_goals.sums([{"id": 1, "spec": high}])
