"""Budgets & forecasting and Agent runs in the Azure workspace: CostLens budgets on the Azure export, kept apart from AWS. All data is made up."""
from datetime import date, timedelta

import pytest

from costlens import clouds, store
from costlens.workflow import cost_budgets as cb
from costlens.workflow import decisions

SUB = "a54bc50d-aed4-4161-811c-f62db29603ad"
TODAY = date(2026, 12, 23)


@pytest.fixture
def azure():
    token = clouds.CLOUD.set("azure")
    yield
    clouds.CLOUD.reset(token)


def daily(rupees_a_day, days=60):
    """A query answer like the Azure backend's: one bucket a day, in paise."""
    start = TODAY - timedelta(days=days)
    buckets = [(start + timedelta(days=i)).isoformat() for i in range(days)]
    return lambda q: {"status": "ok", "buckets": buckets, "bucket_totals_cents": [rupees_a_day * 100] * days, "series": [], "query": {"group_by": None}}


def test_an_azure_budget_is_actual_cost_and_lives_in_the_azure_workspace(tmp_path):
    conn = store.connect(tmp_path / "t.sqlite")
    spec = cb.clean({"name": "Azure bill", "period": "monthly", "limit": "6000", "filters": {"account": [SUB]}}, "azure")
    assert spec["metric"] == "unblended" and spec["cloud"] == "azure" and spec["limit_nanos"] == 6000 * 10**9
    with pytest.raises(ValueError, match="actual cost"):
        cb.clean({"name": "x", "period": "monthly", "limit": "1", "metric": "amortized"}, "azure")
    with pytest.raises(ValueError, match="actual cost"):
        cb.clean({"name": "x", "period": "monthly", "limit": "1", "credits": "include"}, "azure")
    with pytest.raises(ValueError, match="as an amount"):
        cb.clean({"name": "x", "period": "monthly", "limit": "abc"}, "azure")
    assert "cloud" not in cb.clean({"name": "x", "period": "monthly", "limit": "1"})  # an AWS budget is as before
    aws = cb.save(conn, "amy", {"name": "AWS bill", "period": "monthly", "limit": "100"}, "now")
    made = cb.save(conn, "amy", {"name": "Azure bill", "period": "monthly", "limit": "6000"}, "now", "azure")
    assert [b["name"] for b in cb.stored(conn)] == ["AWS bill"] and [b["name"] for b in cb.stored(conn, "azure")] == ["Azure bill"]
    with pytest.raises(ValueError):
        cb.remove(conn, aws["id"], "amy", "now", "azure")
    with pytest.raises(ValueError, match="no longer exists"):
        cb.save(conn, "amy", {"id": made["id"], "name": "x", "period": "monthly", "limit": "1"}, "now")


def test_the_hourly_azure_check_measures_tells_in_rupees_and_leaves_aws_alone(tmp_path):
    conn = store.connect(tmp_path / "t.sqlite")
    cb.save(conn, "amy", {"name": "AWS bill", "period": "monthly", "limit": "1", "alerts": [{"percent": 50, "on": "actual"}], "emails": ["a@example.com"]}, "now")
    cb.save(conn, "amy", {"name": "Azure bill", "period": "monthly", "limit": "6000", "alerts": [{"percent": 80, "on": "actual"}, {"percent": 100, "on": "forecast"}],
                          "emails": ["amy@example.com"]}, "now", "azure")
    mails = []
    money = lambda cents: f"₹{cents / 100:,.2f}"  # noqa: E731
    done = cb.check_all(conn, daily(230), TODAY, "2026-12-23T10:00:00+00:00", lambda to, s, t: mails.append((to, s, t)) or True, "https://site", cloud="azure", money=money)
    assert done == {"budgets": 1, "alerts": 2, "failed": 0}  # 22 days of 230 rupees is 5,060: past 80%; the month is expected to end near 7,130
    azure = cb.stored(conn, "azure")[0]
    assert azure["measured"]["actual"] == 506000 and azure["measured"]["state"] == "will_exceed" and cb.stored(conn)[0]["measured"] is None  # 22 billed days
    assert [m[0] for m in mails] == ["amy@example.com", "amy@example.com"]
    assert "Limit: ₹6,000.00" in mails[0][2] and "Billed so far: ₹5,060.00" in mails[0][2] and "$" not in mails[0][2]


def test_decided_savings_in_the_forecast_are_the_workspaces_own(tmp_path):
    conn = store.connect(tmp_path / "t.sqlite")
    import json
    for i, family in enumerate(("ebs_delete", "az_disk_delete")):
        conn.execute("INSERT INTO decisions (recommendation_id, service, family, account, choice, status, data, updated_at) VALUES (?, 's', ?, 'a', 'c', 'approved', ?, 'now')",
                     (f"r{i}", family, json.dumps({"family": family, "saving_nanos": (i + 1) * 10**9})))
    assert decisions.planned(conn)["monthly_nanos"] == 10**9 and decisions.planned(conn, "azure")["monthly_nanos"] == 2 * 10**9


def test_agent_runs_belong_to_the_cloud_of_their_conversation(tmp_path, azure):
    from costlens.agent import session
    conn = store.connect(tmp_path / "t.sqlite")
    azure_chat = session.ensure_conversation(conn, "amy", None, "Azure question")
    token = clouds.CLOUD.set("aws")
    try:
        aws_chat = session.ensure_conversation(conn, "amy", None, "AWS question")
    finally:
        clouds.CLOUD.reset(token)
    for chat, question in ((azure_chat, "Azure question"), (aws_chat, "AWS question"), (None, "no conversation")):
        conn.execute("INSERT INTO agent_runs (user_id, conversation_id, started_at, duration_ms, status, model, turns, tool_calls, input_tokens, output_tokens, repaired, question) "
                     "VALUES ('amy', ?, ?, 10, 'ok', 'm', 1, 0, 5, 5, 0, ?)", (chat, session.utc_now(), question))
    seen = session.runs_summary(conn)
    assert seen["cloud"] == "azure" and len(seen["runs"]) == 1 and seen["last_30_days"]["runs"] == 1
    token = clouds.CLOUD.set("aws")
    try:
        assert session.runs_summary(conn)["last_30_days"]["runs"] == 2  # the AWS one and the one without a conversation
    finally:
        clouds.CLOUD.reset(token)


from .test_server import call, server  # noqa: E402,F401 - fixtures

H = {"X-CostLens-Cloud": "azure"}


def test_the_azure_budget_routes_never_reach_aws_budgets(server, monkeypatch):  # noqa: F811
    from costlens import aws_budgets, cloud_app
    from costlens.agent.orchestrator import Orchestrator
    monkeypatch.setattr(aws_budgets, "backend", lambda: (_ for _ in ()).throw(AssertionError("AWS Budgets read from Azure")))
    monkeypatch.setattr(cloud_app, "enabled", lambda: True)
    monkeypatch.setattr(cloud_app, "azure_currency", lambda: "INR")
    asked = []

    def run_query(self, q):
        asked.append(dict(q))
        return {"result": {"status": "ok", "buckets": [], "bucket_totals_cents": [], "series": []}}
    monkeypatch.setattr(Orchestrator, "run_query", run_query)
    page = call(server, "GET", "/api/budgets", None, H)[1]
    assert page["source"] == "costlens_azure" and page["budgets"] == [] and page["read_only"] is True
    assert call(server, "GET", "/api/budgets/detail?name=x", None, H)[0] == 404
    assert call(server, "POST", "/api/budgets/create", {"name": "x"}, H)[0] == 404
    made = call(server, "POST", "/api/cost-budgets", {"name": "Azure bill", "period": "monthly", "limit": "6000"}, H)[1]
    listed = call(server, "GET", "/api/cost-budgets", None, H)[1]
    assert listed["cloud"] == "azure" and [b["name"] for b in listed["budgets"]] == ["Azure bill"] and listed["budgets"][0]["metric"] == "unblended"
    assert call(server, "GET", "/api/cost-budgets")[1]["budgets"] == []  # not in the AWS workspace
    assert call(server, "POST", "/api/cost-budgets", {"name": "x", "period": "monthly", "limit": "1", "metric": "amortized"}, H)[0] == 400
    assert call(server, "POST", "/api/cost-budgets/delete", {"id": made["id"]})[0] == 400  # AWS cannot remove it
    call(server, "POST", "/api/forecast", {"months": 0, "metric": "amortized", "credits": "include"}, H)
    assert asked and asked[-1]["metric"] == "unblended" and asked[-1]["credits"] == "exclude"
    call(server, "POST", "/api/cost-budgets/suggest", {"group_by": None, "metric": "amortized"}, H)
    assert all(q["metric"] == "unblended" for q in asked[-2:])
    assert call(server, "POST", "/api/cost-budgets/delete", {"id": made["id"]}, H)[1] == {"removed": True}


def test_memory_is_separate_per_workspace(tmp_path):
    from costlens.agent import session
    conn = store.connect(tmp_path / "t.sqlite")
    old = session.add_memory(conn, "amy", "I care about production accounts first")  # made in AWS, as every note before the split
    token = clouds.CLOUD.set("azure")
    try:
        mine = session.add_memory(conn, "amy", "JaWealth lives in the jawealth-rg resource group")
        assert [m["text"] for m in session.list_memories(conn, "amy")] == ["JaWealth lives in the jawealth-rg resource group"]
        assert session.delete_memory(conn, "amy", old["id"]) is False  # not a note of this workspace
    finally:
        clouds.CLOUD.reset(token)
    assert [m["id"] for m in session.list_memories(conn, "amy")] == [old["id"]]
    assert session.delete_memory(conn, "amy", mine["id"]) is False and session.delete_memory(conn, "amy", old["id"]) is True


def test_each_hourly_step_keeps_its_last_outcome(tmp_path):
    from costlens.workflow import azure_sources
    conn = store.connect(tmp_path / "t.sqlite")
    azure_sources.remember_run(conn, {"azure": {"months": 1}, "azure_govern": {"policies": 4}}, {}, "2026-12-23T18:00:00+00:00")
    azure_sources.remember_run(conn, {"azure": {"months": 1}}, {"azure_govern": "KeyError"}, "2026-12-23T19:00:00+00:00")
    found = {s["step"]: s for s in azure_sources.steps(conn)}
    assert found["azure"]["state"] == "ok" and found["azure"]["ok_at"] == "2026-12-23T19:00:00+00:00"
    assert found["azure_govern"]["state"] == "failing" and found["azure_govern"]["error"] == "KeyError" and found["azure_govern"]["ok_at"] == "2026-12-23T18:00:00+00:00"
    assert found["azure_budgets"]["state"] == "not_run"
    azure_sources.remember_run(conn, {"azure_govern": {"policies": 4}}, {}, "2026-12-23T20:00:00+00:00")
    assert {s["step"]: s for s in azure_sources.steps(conn)}["azure_govern"]["state"] == "ok"


def test_the_sources_say_what_was_read_and_what_is_missing(monkeypatch):
    from datetime import datetime, timezone
    from costlens.query import azure_optimize
    from costlens.workflow import azure_sources
    monkeypatch.setenv("COSTLENS_ACCOUNT", "123456789012")
    monkeypatch.setattr(azure_optimize, "bucket", lambda: "lake")
    files = {"azure/state.json": {"2026-12": {"files": 1, "modified": "Wed, 23 Dec 2026 09:47:55 GMT"}},
             "azure/resources/inventory.json": {"resources": [{}, {}], "subscriptions": [{}], "complete": True, "activity": [{}], "errors": [],
                                                "commitments": {"errors": ["Azure reservations could not be read: HTTP 403"]}}}

    class S3:
        def get_object(self, Bucket, Key, ExpectedBucketOwner):
            if Key not in files:
                raise type("E", (Exception,), {"response": {"Error": {"Code": "NoSuchKey"}}})()
            return {"Body": __import__("io").BytesIO(__import__("json").dumps(files[Key]).encode()), "LastModified": datetime(2026, 12, 23, 10, tzinfo=timezone.utc)}
    found = {s["source"]: s for s in azure_sources.sources(S3())}
    assert found["Cost export copy"]["holds"] == "2026-12: 1 file, written by Azure Wed, 23 Dec 2026 09:47:55 GMT"
    assert found["Resource list"]["holds"] == "2 resources in 1 subscription, read in full; 1 Activity Log changes"
    assert found["Reservations and savings plans"]["errors"] == ["Azure reservations could not be read: HTTP 403"]
    assert found["Azure Advisor"]["problem"].startswith("Not written yet") and found["Facts for written policies"]["written_at"] is None


def test_the_sources_route_is_azure_only(server, monkeypatch):  # noqa: F811
    from costlens import cloud_app
    from costlens.workflow import azure_sources
    monkeypatch.setattr(cloud_app, "enabled", lambda: True)
    monkeypatch.setattr(azure_sources, "sources", lambda s3=None: [{"source": "Cost export copy"}])
    got = call(server, "GET", "/api/azure/sources", None, H)[1]
    assert got["cloud"] == "azure" and got["sources"] == [{"source": "Cost export copy"}] and len(got["steps"]) == len(azure_sources.AZURE_STEPS)
    assert call(server, "GET", "/api/azure/sources")[0] == 404
