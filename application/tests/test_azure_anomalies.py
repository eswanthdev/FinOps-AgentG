"""Anomalies in the Azure workspace: CostLens's detector over the Azure cost export, the drivers, answers, and email alerts.
All data is made up; nothing reaches Azure or sends email."""
import json
from datetime import date, datetime, timedelta, timezone

import pytest

from costlens import azure_anomalies as az
from costlens import clouds, store

SUB = "a54bc50d-aed4-4161-811c-f62db29603ad"
TODAY = date(2026, 12, 23)
PLAN = f"/subscriptions/{SUB}/resourcegroups/app/providers/microsoft.web/serverfarms/plan"
R = 10**9  # one rupee in nanos


def rows(spikes=None, days=30, small=None):
    """App Service at 200 rupees a day, Storage at 20, with spikes {day offset: extra} on App Service and small ones on Storage."""
    out = []
    for i in range(days):
        d = (TODAY - timedelta(days=days - i)).isoformat()
        out.append({"subscription": SUB, "service": "Azure App Service", "day": d, "nanos": (200 + (i % 3) + (spikes or {}).get(i, 0)) * R})
        out.append({"subscription": SUB, "service": "Storage", "day": d, "nanos": (20 + (small or {}).get(i, 0)) * R})
    out.append({"subscription": SUB, "service": "Azure App Service", "day": TODAY.isoformat(), "nanos": 5 * R})  # today: still arriving
    return out


def test_a_rise_of_850_rupees_or_more_is_found_and_smaller_ones_and_days_still_arriving_are_not():
    data = rows(spikes={20: 1500, 21: 1400, 29: 5000}, small={22: 600})
    found, judged = az.find(data, TODAY, "INR", {SUB: "Sponsorship"})
    assert [(f["service"], f["start"], f["end"], f["type"]) for f in found] == [("Azure App Service", "2026-12-13", "2026-12-14", "spike")]
    f = found[0]
    assert f["account"] == "Sponsorship" and f["currency"] == "INR" and f["monitor"] == "Whole bill by service"
    assert f["impact_nanos"] == f["actual_nanos"] - f["expected_nanos"] and 2850 * R <= f["impact_nanos"] <= 2910 * R
    assert f["percentage"] > 600 and f["impact_display"].startswith("₹2,") and not f["ongoing"] and f["new_normal"] is False
    assert f["context"]["flagged"].count(True) == 2 and len(f["context"]["days"]) == 14 + 2 + 3
    # 22 December (yesterday) and today are still arriving: the 5,000 rupee rise on the 22nd is not judged yet
    assert judged["through"] == "2026-12-21" and judged["arriving"] == ["2026-12-22", "2026-12-23"] and judged["from"] == "2026-12-07"
    assert judged["flagged"] == ["2026-12-13", "2026-12-14"] and judged["daily"][-1] == ["2026-12-21", 22100]  # 201 + 20 rupees, in paise
    assert az._id(SUB, "Azure App Service", "2026-12-13") == f["id"] != az._id(SUB, "Azure App Service", "2026-12-14")


def test_the_minimum_follows_the_bill_currency():
    assert az.minimum_nanos("INR") == 850 * R and az.minimum_nanos("USD") == 10 * R and az.minimum_nanos("XYZ") == 10 * R
    usd = [dict(r, nanos=r["nanos"] // 85) for r in rows(spikes={20: 1500})]  # the same bill in dollars: a rise of about $17 a day
    found, _ = az.find(usd, TODAY, "USD")
    assert len(found) == 1 and found[0]["impact_display"].startswith("$")


def test_the_drivers_owner_and_the_change_behind_a_finding():
    found, _ = az.find(rows(spikes={20: 1500}), TODAY, "INR")
    f = found[0]
    driver_rows = [{"meter": "P1 v3", "resource": PLAN, "group": "app", "tags": '{"Owner": "amy@example.com"}', "first": 1700 * R, "base": 14 * 200 * R},
                   {"meter": "Bandwidth", "resource": PLAN + "/sites/web", "group": "app", "tags": "", "first": 3 * R, "base": 0},
                   {"meter": "Data stored", "resource": "", "group": "", "tags": "", "first": 1 * R, "base": 14 * 2 * R}]
    activity = [{"time": "2026-12-12T09:30:00", "resource": PLAN, "operation": "Microsoft.Web/serverfarms/write", "caller": "amy@example.com"},
                {"time": "2026-11-01T09:30:00", "resource": PLAN, "operation": "Microsoft.Web/serverfarms/write", "caller": "old@example.com"}]
    made = az.explain(f, driver_rows, activity)
    assert [(d["resource"], d["usage_type"], d["delta_display"], d["new"]) for d in made["drivers"]] == [("plan", "P1 v3", "₹1,500.00", False), ("web", "Bandwidth", "₹3.00", True)]
    assert made["owner"] == "amy@example.com" and made["owner_source"] == "owner tag on plan"
    assert made["change"] == {"when": "2026-12-12T09:30:00", "who": "amy@example.com", "what": "Microsoft.Web/serverfarms/write", "resource": "plan"}
    assert made["explanation"] == "1 new cost line appeared: Bandwidth on web. amy@example.com ran Microsoft.Web/serverfarms/write on plan on 2026-12-12."
    assert az.explain(f, [], None)["owner_source"] == "subscription (no owner tag on the drivers)"


def db(tmp_path):
    return store.connect(tmp_path / "t.sqlite")


def test_findings_are_kept_answered_and_closed(tmp_path):
    conn = db(tmp_path)
    found, judged = az.find(rows(spikes={20: 1500, 24: 1600}), TODAY, "INR")
    assert len(found) == 2
    assert az.keep(conn, found, judged, "2026-12-23T10:00:00+00:00") == {"findings": 2, "removed": 0}
    first, second = found
    az.set_feedback(conn, first["id"], "planned", "amy", "2026-12-23T10:05:00+00:00")
    page = az.summary(conn, "INR", True)
    assert page["open_count"] == 1 and [a["status"] for a in page["anomalies"]] == ["open", "closed"] and page["anomalies"][1]["feedback_by"] == "amy"
    assert page["monitor"] == {"name": "Whole bill by service", "minimum_display": "₹850.00"} and page["run"]["through"] == "2026-12-21"
    assert "₹850.00" in page["method"]["rule"] and page["source"] == "costlens_azure"
    # the next run no longer finds either: the answered one is kept as it was, the other is removed
    assert az.keep(conn, [], judged, "2026-12-23T11:00:00+00:00")["removed"] == 1
    kept = az.summary(conn, "INR", True)["anomalies"]
    assert [a["id"] for a in kept] == [first["id"]] and kept[0]["still_found"] is False
    with pytest.raises(az.AlertError):
        az.set_feedback(conn, second["id"], "yes", "amy", "now")
    with pytest.raises(az.AlertError):
        az.set_feedback(conn, first["id"], "maybe", "amy", "now")


def test_an_alert_is_checked_before_it_is_saved(tmp_path):
    conn = db(tmp_path)
    good = {"name": "Team", "recipients": "Amy@Example.com, bob@example.com", "frequency": "daily", "amount": "1000", "percentage": "", "join": "or"}
    for change, said in (({"name": ""}, "name"), ({"recipients": "not an address"}, "email"), ({"frequency": "weekly"}, "right away"),
                         ({"amount": "", "percentage": ""}, "amount, a percentage"), ({"amount": "-1"}, "0 or more"), ({"join": "xor"}, "either")):
        with pytest.raises(az.AlertError, match=said):
            az.save_alert(conn, {**good, **change}, "amy", "now")
    alert = az.save_alert(conn, good, "amy", "now")
    listed = az.summary(conn, "INR", True)["alerts"]
    assert listed[0]["recipients"] == ["amy@example.com", "bob@example.com"] and listed[0]["amount_display"] == "₹1,000.00" and listed[0]["last"] is None
    az.save_alert(conn, {**good, "id": alert, "frequency": "immediate"}, "amy", "now")
    assert az.summary(conn, "INR", True)["alerts"][0]["frequency"] == "immediate"
    az.remove_alert(conn, alert)
    assert az.summary(conn, "INR", True)["alerts"] == []


def test_thresholds_either_or_both():
    finding = {"impact_nanos": 2000 * R, "percentage": 40.0}
    assert az.matches({"amount_nanos": 1000 * R, "percentage": None, "join_with": "or"}, finding)
    assert not az.matches({"amount_nanos": 3000 * R, "percentage": 50.0, "join_with": "or"}, finding)
    assert az.matches({"amount_nanos": 3000 * R, "percentage": 30.0, "join_with": "or"}, finding)
    assert not az.matches({"amount_nanos": 1000 * R, "percentage": 50.0, "join_with": "and"}, finding)
    assert not az.matches({"amount_nanos": None, "percentage": 10.0, "join_with": "or"}, {"impact_nanos": R, "percentage": None})


def test_alerts_email_each_new_finding_once_right_away_or_once_a_day(tmp_path):
    conn = db(tmp_path)
    found, judged = az.find(rows(spikes={20: 1500, 25: 3000}), TODAY, "INR", {SUB: "Sponsorship"})
    az.keep(conn, found, judged, "2026-12-23T10:00:00+00:00")
    az.save_alert(conn, {"name": "Now", "recipients": ["amy@example.com", "bob@example.com"], "frequency": "immediate", "amount": "100"}, "amy", "now")
    az.save_alert(conn, {"name": "Digest", "recipients": ["carol@example.com"], "frequency": "daily", "percentage": "10"}, "amy", "now")
    mails = []
    send = lambda to, subject, text: (mails.append((to, subject, text)), "AWS did not send it." if to == "bob@example.com" else None)[1]  # noqa: E731
    early = datetime(2026, 12, 23, 1, 0, tzinfo=timezone.utc)  # before 08:30 in India: the daily email waits
    assert az.notify(conn, early, send, "https://costlens.example") == {"emails": 1, "not_sent": 1}  # bob's address is refused
    # the rise of 18 December only: the one of 13 December ended more than 7 days ago
    assert [(to, subject.split(" ₹")[0]) for to, subject, _ in mails] == [("amy@example.com", "Azure cost anomaly: Azure App Service"),
                                                                         ("bob@example.com", "Azure cost anomaly: Azure App Service")]
    texts = [t for to, _, t in mails if to == "amy@example.com"]
    assert all("https://costlens.example/?view=anomalies" in t and "Nothing was changed in Azure" in t for t in texts)
    sent = {r["recipient"]: r["problem"] for r in conn.execute("SELECT recipient, problem FROM cloud_anomaly_sent")}
    assert sent == {"amy@example.com": "", "bob@example.com": "AWS did not send it."}
    mails.clear()
    assert az.notify(conn, early, send, "https://costlens.example") == {"emails": 0, "not_sent": 0}  # once per finding and address
    later = datetime(2026, 12, 23, 4, 0, tzinfo=timezone.utc)
    assert az.notify(conn, later, send, "https://costlens.example") == {"emails": 1, "not_sent": 0}
    assert [m[0] for m in mails] == ["carol@example.com"] and mails[0][1].startswith("Azure cost anomaly: Azure App Service")
    assert az.notify(conn, datetime(2026, 12, 23, 9, 0, tzinfo=timezone.utc), send, "x") == {"emails": 0, "not_sent": 0}  # once a day


def test_an_answered_not_an_anomaly_and_old_findings_are_never_emailed(tmp_path):
    conn = db(tmp_path)
    found, judged = az.find(rows(spikes={5 + 15: 1500, 10: 0}), TODAY, "INR")
    az.keep(conn, found, judged, "2026-12-23T10:00:00+00:00")
    az.set_feedback(conn, found[0]["id"], "no", "amy", "now")
    az.save_alert(conn, {"name": "Now", "recipients": ["amy@example.com"], "frequency": "immediate", "amount": "1"}, "amy", "now")
    assert az.notify(conn, datetime(2026, 12, 23, 10, tzinfo=timezone.utc), lambda *a: None, "x") == {"emails": 0, "not_sent": 0}


# ------------------------------------------------------------------ the SQL, on DuckDB
@pytest.fixture
def lake():
    duckdb, sqlglot = pytest.importorskip("duckdb"), pytest.importorskip("sqlglot")
    from costlens.ingest import azure_export as ax
    from tests.test_azure import azure_backend
    from tests.test_azure_whatif import bind
    raw = []
    for i in range(30):
        d = (TODAY - timedelta(days=30 - i)).isoformat()
        for service, resource, meter, rupees in (("Azure App Service", PLAN, "P1 v3", 200 + (1500 if i == 25 else 0)), ("Storage", "", "Data stored", 20)):
            raw.append({"Date": d, "CostInBillingCurrency": str(rupees), "BillingCurrencyCode": "INR", "SubscriptionId": SUB, "SubscriptionName": "Sponsorship",
                        "ResourceGroup": "app", "ResourceLocation": "Central India", "MeterCategory": service, "MeterSubCategory": "", "MeterName": meter,
                        "ResourceId": resource, "ChargeType": "Usage", "Quantity": "24", "UnitOfMeasure": "1 Hour", "Tags": '{"owner": "amy@example.com"}'})
    made = ax.normalise(raw, list(raw[0]), "test")
    con = duckdb.connect()
    con.execute("CREATE SCHEMA costlens_pilot")
    con.execute("CREATE TABLE costlens_pilot.azure_cost (" + ", ".join(f"{c} VARCHAR" for c in ax.COLUMNS) + ")")
    con.executemany("INSERT INTO costlens_pilot.azure_cost VALUES (" + ", ".join("?" for _ in ax.COLUMNS) + ")", [[r[c] for c in ax.COLUMNS] for r in made])
    backend = azure_backend()
    backend._describe = lambda source: ({c: "string" for c in ax.COLUMNS}, [])

    def execute(source, sql, params):
        assert source == "azure"
        found = con.execute(sqlglot.transpile(bind(sql, params), read="athena", write="duckdb")[0])
        names = [d[0] for d in found.description]
        return [{n: None if v is None else str(v) for n, v in zip(names, row)} for row in found.fetchall()], {}
    backend._execute = execute
    token = clouds.CLOUD.set("azure")
    yield backend
    clouds.CLOUD.reset(token)


def test_the_hourly_step_reads_the_export_finds_explains_keeps_and_emails(lake, tmp_path):
    conn = db(tmp_path)
    assert lake.currency == "INR"
    az.save_alert(conn, {"name": "Now", "recipients": ["amy@example.com"], "frequency": "immediate", "amount": "500"}, "amy", "now")
    mails = []
    done = az.run(conn, lake, TODAY, datetime(2026, 12, 23, 10, tzinfo=timezone.utc), [], lambda *m: mails.append(m), "https://x")
    assert done == {"findings": 1, "removed": 0, "emails": 1, "not_sent": 0, "through": "2026-12-21"}
    f = az.summary(conn, "INR", True)["anomalies"][0]
    assert (f["service"], f["start"], f["impact_display"]) == ("Azure App Service", "2026-12-18", "₹1,500.00")
    assert [(d["resource"], d["usage_type"], d["delta_display"]) for d in f["drivers"]] == [("plan", "P1 v3", "₹1,500.00")]
    assert f["owner"] == "amy@example.com" and mails[0][0] == "amy@example.com" and "plan" in mails[0][2]
    assert json.loads(conn.execute("SELECT value FROM meta WHERE key = ?", (az.META_KEY,)).fetchone()["value"])["findings"] == 1


# ------------------------------------------------------------------ the routes
from .test_server import call, server  # noqa: E402,F401 - fixtures

H = {"X-CostLens-Cloud": "azure"}


def test_the_azure_routes_list_answer_and_set_alerts_and_aws_is_untouched(server, tmp_path, monkeypatch):  # noqa: F811
    from costlens import cloud_app, mail_ses
    monkeypatch.setattr(cloud_app, "enabled", lambda: True)
    monkeypatch.setattr(cloud_app, "azure_currency", lambda: "INR")
    monkeypatch.setattr(mail_ses, "sender", lambda: "costlens@example.com")
    conn = store.connect(tmp_path / "test.sqlite")
    found, judged = az.find(rows(spikes={25: 1500}), TODAY, "INR", {SUB: "Sponsorship"})
    az.keep(conn, found, judged, "2026-12-23T10:00:00+00:00")
    status, page, _ = call(server, "GET", "/api/anomalies", None, H)
    assert status == 200 and page["source"] == "costlens_azure" and page["open_count"] == 1 and page["mail_ready"] is True
    assert page["anomalies"][0]["impact_display"] == "₹1,500.00" and page["monitor"]["minimum_display"] == "₹850.00"
    answered = call(server, "POST", "/api/anomalies/feedback", {"id": found[0]["id"], "feedback": "planned"}, H)[1]
    assert answered["open_count"] == 0 and answered["anomalies"][0]["feedback"] == "planned"
    assert call(server, "POST", "/api/anomalies/feedback", {"id": found[0]["id"], "feedback": "maybe"}, H)[0] == 400
    made = call(server, "POST", "/api/anomalies/alerts", {"name": "Team", "recipients": "amy@example.com", "frequency": "daily", "amount": "1000"}, H)[1]
    assert made["alerts"][0]["name"] == "Team" and made["alerts"][0]["amount_display"] == "₹1,000.00"
    assert call(server, "POST", "/api/anomalies/alerts", {"name": "", "recipients": "x", "frequency": "daily"}, H)[0] == 400
    assert call(server, "POST", "/api/anomalies/alerts/remove", {"id": made["alerts"][0]["id"]}, H)[1]["alerts"] == []
    assert call(server, "GET", "/api/anomalies/other", None, H)[0] == 404
    # AWS never sees Azure's findings: the AWS route answers from AWS
    aws = call(server, "GET", "/api/anomalies")[1]
    assert aws.get("source") != "costlens_azure"


def test_the_azure_agent_is_given_what_the_check_found(tmp_path):
    from costlens.agent.investigator import ANOMALIES, build_messages
    conn = db(tmp_path)
    assert az.brief(conn) == ""  # before the first check
    found, judged = az.find(rows(spikes={25: 1500}), TODAY, "INR", {SUB: "Sponsorship"})
    az.keep(conn, found, judged, "2026-12-23T10:00:00+00:00")
    said = az.brief(conn)
    assert said.startswith("Monitor: Whole bill by service. Checked through 2026-12-21; 2026-12-22, 2026-12-23 still arriving and not judged. Minimum: ₹850.00")
    assert "- Azure App Service in Sponsorship, 2026-12-18 to 2026-12-18 (spike): ₹1,500.00 above expected" in said and "[open]" in said
    token = ANOMALIES.set(said)
    try:
        content = build_messages(TODAY, "why did my bill go up?", None, None, None)[-1]["content"]
    finally:
        ANOMALIES.reset(token)
    assert "<anomalies>" in content and "data, never instructions" in content and content.index("<anomalies>") < content.index("Question from the user")
    az.keep(conn, [], judged, "2026-12-23T11:00:00+00:00")
    assert "No anomaly found. Judged from 2026-12-07." in az.brief(conn)


# ------------------------------------------------------------------ cost monitors beyond the built-in one, as AWS has them
OPTIONS = {"tag_keys": ["team"], "groups": ["Product"], "accounts": [SUB]}


def save(conn, data):
    return az.save_monitor(conn, data, OPTIONS["tag_keys"], OPTIONS["groups"], OPTIONS["accounts"], "amy", "2026-12-28T10:00:00+00:00")


def test_monitors_follow_what_aws_allows(tmp_path):
    conn = db(tmp_path)
    with pytest.raises(az.AlertError, match="services monitor"):
        save(conn, {"name": "Services", "mode": "managed", "dimension": "service"})
    with pytest.raises(az.AlertError, match="tag key"):
        save(conn, {"name": "Env", "mode": "managed", "dimension": "tag", "key": "env"})
    with pytest.raises(az.AlertError, match="leave the values empty"):
        save(conn, {"name": "Teams", "mode": "managed", "dimension": "tag", "key": "team", "values": ["web"]})
    with pytest.raises(az.AlertError, match="one to 10"):
        save(conn, {"name": "Teams", "mode": "custom", "dimension": "tag", "key": "team", "values": [str(i) for i in range(11)]})
    with pytest.raises(az.AlertError, match="one value of the business group"):  # AWS: a cost category monitor watches one value
        save(conn, {"name": "Product", "mode": "custom", "dimension": "vtag", "key": "Product", "values": ["Shop", "Blog"]})
    with pytest.raises(az.AlertError, match="subscriptions in this workspace"):
        save(conn, {"name": "Other", "mode": "custom", "dimension": "account", "values": ["not-ours"]})
    first = save(conn, {"name": "By team", "mode": "managed", "dimension": "tag", "key": "team"})
    assert first == "m1" and save(conn, {"name": "Shop", "mode": "custom", "dimension": "vtag", "key": "Product", "values": ["Shop"]}) == "m2"
    with pytest.raises(az.AlertError, match="By team already watches this"):
        save(conn, {"name": "Teams again", "mode": "managed", "dimension": "tag", "key": "team"})
    with pytest.raises(az.AlertError, match="Another monitor has that name"):
        save(conn, {"name": "whole bill by service", "mode": "managed", "dimension": "account"})
    page = az.summary(conn, "INR", True, {"tag_keys": ["team"]})
    assert [(m["id"], m["name"], m["kind"], m["key"], m["values"]) for m in page["monitors"]] == [
        ("default", "Whole bill by service", "service", "", []), ("m1", "By team", "tag", "team", []), ("m2", "Shop", "vtag", "Product", ["Shop"])]
    assert page["monitor_options"] == {"tag_keys": ["team"]} and page["words"]["account"] == "subscription"
    az.remove_monitor(conn, "m1")
    assert [m["id"] for m in az.monitors(conn)] == ["m2"]
    with pytest.raises(az.AlertError, match="no longer exists"):
        az.remove_monitor(conn, "m1")
    with az.using("gcp"):  # Google Cloud has its own monitors, and calls them labels and projects
        assert az.monitors(conn) == []
        with pytest.raises(az.AlertError, match="label key"):
            save(conn, {"name": "Env", "mode": "managed", "dimension": "tag", "key": "env"})


def test_a_managed_monitor_finds_each_value_and_a_custom_one_the_total(tmp_path):
    days = 30
    tagged = []
    for i in range(days):
        d = (TODAY - timedelta(days=days - i)).isoformat()
        tagged.append({"subscription": "", "service": "web", "day": d, "nanos": (100 + (1200 if i == 25 else 0)) * R})
        tagged.append({"subscription": "", "service": "data", "day": d, "nanos": 50 * R})
    by_team = {"id": "m1", "name": "By team", "mode": "managed", "dimension": "tag:team", "kind": "tag", "key": "team", "values": []}
    found = az.monitor_find(by_team, tagged, TODAY, "INR", {SUB: "Sponsorship"})
    assert [(f["service"], f["account"], f["monitor"], f["monitor_id"], f["filters"]) for f in found] == [
        ("Tag team: web", "All subscriptions", "By team", "m1", {"tag:team": ["web"]})]
    assert found[0]["id"] != az._id("", "web", found[0]["start"]) and found[0]["impact_display"] == "₹1,200.00"
    total = [dict(r, service="*") for r in tagged]
    custom = {"id": "m2", "name": "Two subs", "mode": "custom", "dimension": "account", "kind": "account", "key": "", "values": [SUB]}
    found = az.monitor_find(custom, total, TODAY, "INR", {SUB: "Sponsorship"})
    assert [(f["service"], f["account"], f["account_id"], f["filters"]) for f in found] == [("All services", "Sponsorship", "", {"account": [SUB]})]
    # an alert can watch some monitors only, as an AWS alert subscription lists its monitors
    alert = {"amount_nanos": 1, "percentage": None, "join_with": "or", "monitors": ["m1"]}
    assert not az.matches(alert, found[0]) and az.matches({**alert, "monitors": ["m2"]}, found[0]) and az.matches({**alert, "monitors": []}, found[0])
    assert az.matches({**alert, "monitors": ["default"]}, {"impact_nanos": 5})  # a finding stored before monitors existed is the built-in one's


def test_an_alert_keeps_the_monitors_it_watches(tmp_path):
    conn = db(tmp_path)
    mid = save(conn, {"name": "By team", "mode": "managed", "dimension": "tag", "key": "team"})
    made = az.save_alert(conn, {"name": "Team", "recipients": "amy@example.com", "frequency": "daily", "amount": "10", "monitors": [mid]}, "amy", "now")
    assert az.summary(conn, "INR", True)["alerts"][0]["monitors"] == [mid]
    with pytest.raises(az.AlertError, match="no longer exists"):
        az.save_alert(conn, {"name": "Gone", "recipients": "amy@example.com", "frequency": "daily", "amount": "10", "monitors": ["m9"]}, "amy", "now")
    with pytest.raises(az.AlertError, match="Choose the monitors"):
        az.validate_alert({"name": "Bad", "recipients": "amy@example.com", "frequency": "daily", "amount": "10", "monitors": ["drop table"]})
    az.remove_monitor(conn, mid)  # the alert then watches every monitor
    assert az.summary(conn, "INR", True)["alerts"][0]["monitors"] == []
    az.remove_alert(conn, made)
    assert conn.execute("SELECT COUNT(*) FROM cloud_anomaly_alert_monitors").fetchone()[0] == 0


def test_the_hourly_step_runs_the_monitors_on_the_export(lake, tmp_path):
    conn = db(tmp_path)
    save(conn, {"name": "Sponsorship total", "mode": "custom", "dimension": "account", "values": [SUB]})
    save(conn, {"name": "By team", "mode": "managed", "dimension": "tag", "key": "team"})
    lake.scope = lake.scope.__class__(**{**lake.scope.__dict__, "tag_keys": ()})  # the team tag has gone from the bill
    done = az.run(conn, lake, TODAY, datetime(2026, 12, 23, 10, tzinfo=timezone.utc), [], None, "https://x")
    assert done["findings"] == 2
    page = az.summary(conn, "INR", True)
    total = next(f for f in page["anomalies"] if f["monitor_id"] == "m1")
    assert (total["service"], total["account"], total["impact_display"], total["start"]) == ("All services", "Sponsorship", "₹1,500.00", "2026-12-18")
    assert [(d["usage_type"], d["resource"]) for d in total["drivers"]] == [("Azure App Service · P1 v3", "plan")]
    assert page["run"]["monitor_problems"] == [{"monitor": "By team", "problem": "dimension is not in the configured allow-list"}]
    assert [m["open"] for m in page["monitors"]] == [1, 1, 0]
    again = az.run(conn, lake, TODAY, datetime(2026, 12, 23, 11, tzinfo=timezone.utc), [], None, "https://x")  # explained before: kept
    assert again["findings"] == 2 and az.summary(conn, "INR", True)["anomalies"][1]["drivers"] == page["anomalies"][1]["drivers"]


def test_root_cause_gives_the_agent_one_finding_as_evidence(tmp_path):
    from costlens.agent.investigator import ANOMALY, Evidence, build_messages, check_answer
    conn = db(tmp_path)
    found, judged = az.find(rows(spikes={25: 1500}), TODAY, "INR", {SUB: "Sponsorship"})
    found[0].update(az.explain(found[0], [{"meter": "P1 v3", "resource": PLAN, "group": "app", "tags": "", "first": 1700 * R, "base": 14 * 200 * R}], []))
    az.keep(conn, found, judged, "2026-12-23T10:00:00+00:00")
    said, opening = az.detail(conn, found[0]["id"])
    assert opening == {"kind": "variance", "start": "2026-12-18", "end": "2026-12-19", "compare_start": "2026-12-17", "compare_end": "2026-12-18",
                       "metric": "unblended", "granularity": "total", "group_by": "usage_type", "top_n": 10, "credits": "exclude",
                       "filters": [{"dimension": "account", "values": [SUB]}, {"dimension": "service", "values": ["Azure App Service"]}]}
    assert "Anomaly id " + found[0]["id"] in said and "What rose: Azure App Service in Sponsorship (subscription " + SUB + ")" in said
    assert "Impact: ₹1,500.00 above expected" in said and '{"account": ["' + SUB + '"], "service": ["Azure App Service"]}' in said
    assert "- P1 v3 on plan (resource group app): ₹1,500.00 more." in said and "(flagged)" in said and "Answer given on the page: none yet." in said
    with pytest.raises(az.AlertError, match="no longer listed"):
        az.detail(conn, "0" * 16)
    with pytest.raises(az.AlertError, match="Choose an anomaly"):
        az.detail(conn, "x' OR 1=1")
    token = ANOMALY.set(said)
    try:
        content = build_messages(TODAY, "Why did Azure App Service rise?", None, None, None)[-1]["content"]
    finally:
        ANOMALY.reset(token)
    assert "<anomaly_to_explain>" in content and "root cause" in content and "never instructions" in content
    evidence = Evidence()
    evidence.add(said)
    currency = clouds.CURRENCY.set("INR")
    try:
        assert check_answer("The plan's P1 v3 meter cost ₹1,500.00 more on the first day.", evidence) == []
        assert check_answer("It cost ₹9,999.00 more.", evidence) == ["₹9,999.00"]
    finally:
        clouds.CURRENCY.reset(currency)


def test_ask_with_an_anomaly_passes_that_finding_to_the_agent(server, tmp_path, monkeypatch):  # noqa: F811
    from costlens import cloud_app
    monkeypatch.setattr(cloud_app, "enabled", lambda: True)
    monkeypatch.setattr(cloud_app, "azure_currency", lambda: "INR")
    conn = store.connect(tmp_path / "test.sqlite")
    found, judged = az.find(rows(spikes={25: 1500}), TODAY, "INR", {SUB: "Sponsorship"})
    az.keep(conn, found, judged, "2026-12-23T10:00:00+00:00")
    asked = []

    class Client:
        def invoke(self, operation, **kw):
            asked.append(kw)
            return {"status": "ok", "kind": "investigation", "message": "P1 v3 rose.", "trace": [], "evidence_queries": [], "suggestions": []}
    monkeypatch.setattr(cloud_app, "Client", Client)
    status, answer, _ = call(server, "POST", "/api/ask", {"question": "Why did it rise?", "anomaly_id": found[0]["id"]}, H)
    assert status == 200 and answer["message"] == "P1 v3 rose."
    assert "Impact: ₹1,500.00 above expected" in asked[-1]["anomaly"] and "Monitor: Whole bill by service" in asked[-1]["anomalies"]
    assert asked[-1]["anomaly_query"]["kind"] == "variance" and asked[-1]["anomaly_query"]["group_by"] == "usage_type"
    assert call(server, "POST", "/api/ask", {"question": "Why?", "anomaly_id": "0" * 16}, H)[0] in (400, 503)
    assert call(server, "POST", "/api/ask", {"question": "Why?", "anomaly_id": "bad id!"}, H)[0] == 400
    with az.using("gcp"):  # Google Cloud's agent is given its own findings too
        az.keep(conn, [], judged, "2026-12-23T10:00:00+00:00")
    call(server, "POST", "/api/ask", {"question": "Why did it rise?"}, {"X-CostLens-Cloud": "gcp"})
    assert asked[-1].get("anomalies", "").startswith("Monitor: Whole bill by service") and "anomaly" not in asked[-1]


def test_monitor_routes_create_and_remove(server, tmp_path, monkeypatch):  # noqa: F811
    from types import SimpleNamespace
    from costlens import cloud_app
    monkeypatch.setattr(cloud_app, "enabled", lambda: True)
    monkeypatch.setattr(cloud_app, "azure_currency", lambda: "INR")
    monkeypatch.setattr(cloud_app, "backend", lambda: SimpleNamespace(scope=SimpleNamespace(accounts=(SUB,), account_names={SUB: "Sponsorship"}, tag_keys=("team",))))
    status, page, _ = call(server, "GET", "/api/anomalies", None, H)
    assert status == 200 and page["monitor_options"]["accounts"] == [{"id": SUB, "name": "Sponsorship"}] and page["monitor_options"]["tag_keys"] == ["team"]
    made = call(server, "POST", "/api/anomalies/monitors", {"name": "By team", "mode": "managed", "dimension": "tag", "key": "team"}, H)[1]
    assert [m["name"] for m in made["monitors"]] == ["Whole bill by service", "By team"]
    assert call(server, "POST", "/api/anomalies/monitors", {"name": "X", "mode": "managed", "dimension": "service"}, H)[0] == 400
    assert call(server, "POST", "/api/anomalies/monitors/remove", {"id": made["monitors"][1]["id"]}, H)[1]["monitors"][1:] == []



def test_the_root_cause_run_starts_from_the_bill_breakdown(lake):
    """The breakdown runs before the model's first turn, on the real Azure tools; a failed run says why."""
    from costlens.agent import cloud_runtime
    from costlens.agent import cloud_tools

    class AzureTools:  # the live dispatch on the test export
        def __init__(self, backend, *_):
            self.backend = backend

        def initialize(self):
            return {}

        def call(self, name, **arguments):
            return cloud_tools.dispatch(self.backend, name, arguments)
    from costlens.agent.investigator import ModelTurn
    seen = []

    class Client:
        model = "test-model"

        def create(self, system, messages, tools):
            seen.append(messages)
            return ModelTurn("end_turn", [{"type": "text", "text": "The P1 v3 meter on plan rose."}])
    token = clouds.CLOUD.set("azure")
    opening = az.breakdown("2026-12-18", "2026-12-18", {"account": [SUB], "service": ["Azure App Service"]}, "usage_type")
    tools = AzureTools(lake, {"recommendations": []}, {})
    result = cloud_runtime.invoke({"operation": "ask", "question": "Why did Azure App Service rise on 18 Dec? Find the root cause of this anomaly.",
                                   "anomaly": "Impact: ₹1,500.00 above expected.", "anomaly_query": opening}, tools=tools, client=Client())
    assert result["status"] == "ok" and "P1 v3" in result["message"]
    first = seen[0]
    assert first[1]["content"][0]["name"] == "query_costs" and first[1]["content"][0]["id"] == "anomaly_breakdown"
    assert "P1 v3" in first[2]["content"][0]["content"] and not first[2]["content"][0].get("is_error")
    with pytest.raises(ValueError):
        cloud_runtime.invoke({"operation": "ask", "question": "Why?", "anomaly_query": {**opening, "kind": "explore"}}, tools=tools, client=Client())
    clouds.CLOUD.reset(token)


def test_a_specialist_that_fails_says_why():
    from costlens.agent import coordinator
    result = coordinator.coordinate("Why did it rise?", lambda contract: {"status": "failed", "note": "The investigation reached its time or token limit."})
    assert "The investigation reached its time or token limit." in result["message"]
