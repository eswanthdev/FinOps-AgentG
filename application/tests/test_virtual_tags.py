"""Virtual tags: every line has one group, totals never change, and typed text never becomes SQL."""
import copy
from datetime import date
from decimal import Decimal

import pytest

from costlens import cloud_app, dashboards
from costlens.agent.cloud_tools import dispatch
from costlens.agent.dashboard_plan import plan
from costlens.agent.interpreter import Vocabulary
from costlens.query import engine, kpis, virtual_tags as vt
from costlens.query.model import CostQuery, QueryError
from tests.test_scoped_athena import QUERY, backend
from tests.test_ui import app_url, browser, page, pytestmark as needs_browser

TEAM = {"default": "Nobody", "rules": [
    {"value": "Data", "when": [{"field": "service", "op": "is", "values": ["amazons3", "AmazonRDS"]}]},
    {"value": "Compute", "when": [{"field": "service", "op": "starts", "values": ["AmazonEC2"]}, {"field": "region", "op": "contains", "values": ["east", "west"]}]},
    {"value": "Data", "when": [{"field": "usage_type", "op": "ends", "values": ["Bytes"]}]}]}


@pytest.fixture
def db(fresh_conn):
    """A few lines made here, so that each rule has something to match."""
    fresh_conn.execute("INSERT INTO deliveries (id, source_uri, export_name, billing_period, execution_id, export_timestamp, fingerprint, status, data_through, ingested_at) "
                       "VALUES (1, 'test', 'test', '2026-12', 'e1', '2026-12-06T00:00:00Z', 'f', 'active', '2026-12-05', '2026-12-06T00:00:00Z')")
    lines = [("AmazonS3", "Requests", "us-east-1", "Usage", 5), ("AmazonEC2", "BoxUsage:t3.nano", "us-east-1", "Usage", 7), ("AmazonEC2", "BoxUsage:t3.nano", "eu-central-1", "Usage", 11),
             ("AmazonEC2", "DataTransfer-Out-Bytes", "eu-central-1", "Usage", 13), ("AWSLambda", "Request", "", "Usage", 17), ("AWSLambda", "Credit", "", "Credit", -3)]
    for n, (service, usage, region, kind, nanos) in enumerate(lines):
        fresh_conn.execute("""INSERT INTO line_items (delivery_id, billing_period, line_item_id, payer_account_id, account_id, line_item_type, usage_date, service, usage_type, operation,
            resource_id, region, usage_amount, unblended_nanos, on_demand_nanos, amortized_nanos, resource_tags) VALUES (1,'2026-12',?,'1','1',?,'2026-12-05',?,?,'','',?,'1',?,0,?,'{}')""",
                           (str(n), kind, service, usage, region, nanos * 10**9, nanos * 10**9))
    return fresh_conn


@pytest.fixture
def team():
    token = vt.CURRENT.set({"team": vt.validate(TEAM)})
    yield
    vt.CURRENT.reset(token)


def bill(conn, **more):
    first, last = conn.execute("SELECT min(usage_date), max(usage_date) FROM line_items").fetchone()
    start, end = date.fromisoformat(first), date.fromordinal(date.fromisoformat(last).toordinal() + 1)
    return engine.run(conn, CostQuery.from_dict({"start": start.isoformat(), "end": end.isoformat(), "granularity": "total", "top_n": 20, **more}))


def test_groups_add_up_to_the_same_total(db, team):
    by_service, by_team = bill(db, group_by="service"), bill(db, group_by="vtag:team")
    assert by_team["total"] == by_service["total"] and by_team["group_label"] == "Team"
    groups = {s["key"]: s["total"] for s in by_team["series"]}
    assert groups == {"Data": "18.00", "Compute": "7.00", "Nobody": "25.00"}
    parts = [bill(db, filters={"vtag:team": [name]})["total"] for name in groups]
    assert sum(map(Decimal, parts)) == Decimal(by_team["total"])


def test_the_preview_shows_every_rule_and_reconciles(db):
    first, last = map(date.fromisoformat, db.execute("SELECT min(usage_date), max(usage_date) FROM line_items").fetchone())
    everything = {"rules": [{"value": "A", "when": [{"field": "service", "op": "starts", "values": ["a"]}]}, {"value": "B", "when": [{"field": "service", "op": "is", "values": ["AmazonEC2"]}]}]}
    seen = vt.local_preview(db, vt.validate(everything), first, date.fromordinal(last.toordinal() + 1))
    assert seen["adds_up"] and seen["total"] and seen["rules"][1]["nanos"] == 0 and seen["rules"][1]["earlier"] > 0  # B never wins: A took it


@pytest.mark.parametrize("wrong", [
    {}, {"rules": []}, {"rules": [{"value": "A", "when": []}]}, {"rules": [{"value": "", "when": TEAM["rules"][0]["when"]}]},
    {"rules": [{"value": "A", "when": [{"field": "1=1 --", "op": "is", "values": ["x"]}]}]}, {"rules": [{"value": "A", "when": [{"field": "tag:a') OR 1=1 --", "op": "is", "values": ["x"]}]}]},
    {"rules": [{"value": "A", "when": [{"field": "service", "op": "regex", "values": ["x"]}]}]}, {"rules": [{"value": "A", "when": [{"field": "service", "op": "is", "values": []}]}]},
    {"rules": [{"value": "A\n", "when": [{"field": "service", "op": ["is"], "values": ["x"]}]}]}, {"rules": TEAM["rules"] * 20}, {**TEAM, "default": "Other"}])
def test_unclear_rules_are_refused(wrong):
    with pytest.raises(QueryError):
        vt.validate(wrong)


def test_hostile_text_stays_text(backend, db):
    hostile = "x'); DROP TABLE line_items; --"
    definition = vt.validate({"default": "it's ? other", "rules": [{"value": hostile, "when": [{"field": "service", "op": "contains", "values": [hostile]}]}]})
    made = backend.with_virtual({"team": definition})
    assert made.query({**QUERY, "group_by": "vtag:team"})["status"] == "ok"
    sql = backend.athena.requests[-1]["QueryString"]
    assert "x''); DROP TABLE line_items; --" in sql and hostile not in sql
    before = db.execute("SELECT count(*) FROM line_items").fetchone()[0]
    token = vt.CURRENT.set({"team": definition})
    assert {s["key"] for s in bill(db, group_by="vtag:team")["series"]} == {"it's ? other"}
    vt.CURRENT.reset(token)
    assert db.execute("SELECT count(*) FROM line_items").fetchone()[0] == before


def test_the_cloud_tool_gets_the_rules_with_the_query(backend):
    asked = {"query": {**QUERY, "group_by": "vtag:team", "filters": {"vtag:team": ["Data"]}}, "virtual": {"team": TEAM}}
    dispatch(backend, "dashboard_query", asked)
    request = backend.athena.requests[-1]
    assert request["QueryString"].count("ELSE 'Nobody' END") >= 2 and "'Data'" in request["ExecutionParameters"]
    assert not backend.virtual
    sent = len(backend.athena.requests)
    assert backend.query(asked["query"])["status"] == "insufficient_data" and len(backend.athena.requests) == sent  # a tag nobody defined is never queried


def test_a_changed_rule_is_not_answered_from_memory(monkeypatch, team):
    calls = []
    monkeypatch.setattr(cloud_app, "_QUERIES", {})
    monkeypatch.setattr(cloud_app, "_query", lambda q, used=None: calls.append(used) or {"status": "ok"})
    raw = {"start": "2026-06-01", "end": "2026-06-30", "group_by": "vtag:team"}
    cloud_app.query(raw), cloud_app.query(raw)
    vt.CURRENT.set({"team": vt.validate({**TEAM, "default": "Rest"})})
    cloud_app.query(raw)
    assert [c["team"]["default"] for c in calls] == ["Nobody", "Rest"]


def test_versions_are_kept_and_tags_in_use_stay(fresh_conn):
    assert vt.save(fresh_conn, "ann", "Cost Centre", TEAM, "2026-12-15", False) == {"key": "cost_centre", "version": 1}
    with pytest.raises(QueryError):
        vt.save(fresh_conn, "ann", "cost centre", TEAM, "2026-12-15", False)
    assert vt.save(fresh_conn, "bob", "Cost centre", {**TEAM, "default": "Rest"}, "2026-12-16", True)["version"] == 2
    assert vt.load(fresh_conn)["cost_centre"]["default"] == "Rest" and fresh_conn.execute("SELECT count(*) FROM virtual_tag_versions").fetchone()[0] == 2
    vocab = Vocabulary(["AmazonEC2"], {}, ["us-east-1"], [], {"user_team": ["x"]}, {"cost_centre": ["Data", "Compute", "Rest"]})
    found = plan("cost by cost centre this month", vocab, date(2026, 12, 15))
    assert found["query"]["group_by"] == "vtag:cost_centre"
    saved = dashboards.save(fresh_conn, "ann", {k: found[k] for k in ("title", "query", "asked", "subject", "second")}, date(2026, 12, 15))
    with pytest.raises(QueryError):
        vt.remove(fresh_conn, "cost_centre")
    dashboards.remove(fresh_conn, "ann", saved["id"])
    vt.remove(fresh_conn, "cost_centre")
    assert vt.load(fresh_conn) == {} and vt.save(fresh_conn, "ann", "Cost centre", TEAM, "2026-12-17", False)["version"] == 3  # history goes on


def test_questions_prefer_the_virtual_tag():
    vocab = Vocabulary(["AmazonEC2"], {}, ["us-east-1"], [], {"user_team": ["Search"]}, {"team": ["Payments", "Search"]})
    assert plan("cost by team last month", vocab, date(2026, 12, 15))["query"]["group_by"] == "vtag:team"
    assert plan("payments cost by service last month", vocab, date(2026, 12, 15))["query"]["filters"] == {"vtag:team": ["Payments"]}


def test_the_owner_kpi_counts_the_virtual_team(db, team):
    facts = kpis.local_facts(db, date(2026, 12, 6))
    assert facts["tag_key"] == "vtag:team" and 0 < sum(d["tagged"] for d in facts["days"]) < sum(d["used"] for d in facts["days"])


def test_a_fraction_of_a_cent_meets_a_zero_target():
    days = [{"day": "2026-12-01", **dict.fromkeys(kpis.MEASURES, 0), "cost": 10**9, "idle_ip": 300_000}]
    card = next(k for k in kpis.report({"days": days, "tag_key": None}, {"idle_ip": "0"}, date(2026, 12, 2))["kpis"] if k["id"] == "idle_ip")
    assert (card["display"], card["status"]) == ("$0.00", "met")


@needs_browser
def test_make_a_virtual_tag_and_use_it(page):
    page.locator('.nav-item[data-view="virtual"]').click()
    page.get_by_role("button", name="New virtual tag").click()
    page.get_by_label("Virtual tag name").fill("Squad")
    page.get_by_label("Rule 1 group").fill("Servers")
    page.get_by_label("Rule 1 values").fill("AmazonEC2")
    page.get_by_role("button", name="+ Add rule").click()
    page.get_by_label("Rule 2 group").fill("Storage")
    page.get_by_label("Rule 2 comparison").select_option("contains")
    page.get_by_label("Rule 2 values").fill("s3, backup")
    page.get_by_role("button", name="Preview").click()
    page.get_by_text("The groups add up to the total cost").wait_for()
    assert page.locator("#vtPreview tbody tr").count() == 3
    page.set_viewport_size({"width": 390, "height": 844})
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth + 1")
    page.set_viewport_size({"width": 1280, "height": 900})
    page.get_by_role("button", name="Save", exact=True).click()
    card = page.locator('[data-tag="squad"]')
    card.get_by_text("Servers", exact=True).wait_for()
    with page.expect_response("**/api/dashboard/plan") as planned:
        card.get_by_role("button", name="Show cost").click()
    assert planned.value.json()["query"]["group_by"] == "vtag:squad"
    page.locator('.nav-item[data-view="virtual"]').click()
    card.get_by_role("button", name="Remove Squad").click()
    page.get_by_text("No virtual tags yet.").wait_for()
    assert not page.errors
