"""Google Cloud commitments: what is held, coverage from the bill, Google's recommendations, and buying with every rail. No call reaches Google."""
from __future__ import annotations

import sqlite3
from datetime import date

import pytest

from tests.test_gcp_workspace import PROJECT, backend

TODAY = date(2026, 12, 24)
TOKEN = "0f8e9d2c-1111-4222-8333-944455556666"


def held_doc():
    return {"read_at": "2026-12-24T10:00:00Z", "project": PROJECT, "errors": [], "commitments": [
        {"name": "old", "region": "asia-south1", "status": "EXPIRED", "plan": "TWELVE_MONTH", "type": "GENERAL_PURPOSE_E2", "end": "2026-01-01T00:00:00Z", "resources": []},
        {"name": "web", "region": "asia-south1", "status": "ACTIVE", "plan": "THIRTY_SIX_MONTH", "type": "GENERAL_PURPOSE_E2", "auto_renew": False,
         "start": "2024-02-01T00:00:00Z", "end": "2027-02-01T00:00:00Z", "resources": [{"type": "VCPU", "amount": "4"}, {"type": "MEMORY", "amount": "16384"}]}]}


def bill():
    b, seen = backend(), []

    def execute(source, sql, parameters):
        assert source == "gcp" and '"gcp_cost"' in sql and "credit_commitment" in sql
        seen.append(sql)
        return [{"period": "2026-12", "series": "E2", "eligible": "1000000000000", "covered": "400000000000", "fees": "250000000000"}], {}
    b._execute = execute
    return b, seen


def test_the_pages_read_what_is_held_and_the_bill():
    from costlens.query import gcp_commitments as gc
    b, seen = bill()
    recs = {"recommendations": [{"recommender": "google.compute.commitment.UsageCommitmentRecommender", "state": "ACTIVE", "savings": "1200",
                                 "currency": "INR", "period": "31536000s", "description": "Purchase a 1 year commitment of 4 vCPUs", "location": "asia-south1"}]}
    over = gc.page(b, held_doc(), recs, "cud_overview", {}, TODAY)
    assert over["active"] == 1 and over["vcpu"] == 4 and over["expiring"][0]["name"] == "web" and over["expiring"][0]["days_left"] == 39
    assert over["coverage"]["total"] == {"key": "total", "covered": 400.0, "on_demand": 600.0, "fees": 250.0, "coverage_pct": 40.0}
    assert over["best"]["savings_month"] == round(1200 * 30 / 365, 2) and over["recommendations"] == 1
    inv = gc.page(b, held_doc(), None, "cud_inventory", {}, TODAY)
    assert [r["name"] for r in inv["items"]] == ["web", "old"] and inv["items"][0]["memory_gb"] == "16" and inv["items"][0]["plan"] == "3 years"
    cov = gc.page(b, held_doc(), None, "cud_cov", gc.validate("cud_cov", {"period": "7d"}), TODAY)
    assert cov["period"] == {"start": "2026-12-18", "end": "2026-12-24"} and cov["series"][0]["key"] == "E2"
    assert gc.page(b, None, None, "cud_overview", {}, TODAY)["why"]
    with pytest.raises(ValueError):
        gc.validate("cud_cov", {"period": "1y"})
    with pytest.raises(ValueError):
        gc.validate("sp_overview", {})


class FakeGoogle:
    def __init__(self, status="UP", create=None):
        self.calls, self.status, self.answer = [], status, create or {"status": "RUNNING", "name": "operation-1"}

    def get(self, url, **params):
        self.calls.append(("GET", url))
        return {"status": self.status, "quotas": [{"metric": "COMMITTED_E2_CPUS", "limit": 24, "usage": 4}, {"metric": "CPUS", "limit": 24, "usage": 1}]}

    def call(self, url, body=None):
        self.calls.append(("POST", url, body))
        if isinstance(self.answer, Exception):
            raise self.answer
        return self.answer


def db():
    from costlens.store import connect
    conn = connect(":memory:")
    conn.row_factory = sqlite3.Row
    return conn


ORDER = {"project": PROJECT, "region": "asia-south1", "plan": "TWELVE_MONTH", "type": "GENERAL_PURPOSE_E2", "vcpu": "2", "memory_gb": "8"}


def test_every_choice_is_checked_before_google_is_asked(monkeypatch):
    from costlens.workflow import gcp_purchases as gp
    monkeypatch.delenv("COSTLENS_BUY_GCP_MAX_VCPU", raising=False)
    assert gp.check(ORDER, [PROJECT]) == {**ORDER}
    for bad in ({**ORDER, "project": "someone-else"}, {**ORDER, "region": "Mumbai"}, {**ORDER, "plan": "FIVE_YEAR"}, {**ORDER, "type": "GPU"},
                {**ORDER, "vcpu": "0"}, {**ORDER, "vcpu": "2.5"}, {**ORDER, "memory_gb": "8.3"}, {**ORDER, "extra": "x"}, {**ORDER, "project": "(no project)"}):
        with pytest.raises(ValueError):
            gp.check(bad, [PROJECT, "(no project)"])
    assert gp.limit() is None  # the owner set no limit for Google Cloud
    monkeypatch.setenv("COSTLENS_BUY_GCP_MAX_VCPU", "1")
    with pytest.raises(ValueError, match="limit of 1 vCPUs"):
        gp.check(ORDER, [PROJECT])
    body = gp.body(gp.check({**ORDER, "vcpu": "1"}, [PROJECT]), TOKEN)
    assert body["name"] == "costlens-0f8e9d2c" and body["resources"] == [{"type": "VCPU", "amount": "1"}, {"type": "MEMORY", "amount": "8192"}]


def test_buying_needs_the_typed_vcpus_records_before_and_after_and_is_never_sent_twice(monkeypatch):
    from costlens.workflow import gcp_purchases as gp
    monkeypatch.delenv("COSTLENS_BUY_GCP_MAX_VCPU", raising=False)
    conn, google = db(), FakeGoogle()
    buyer = gp.Buyer(google)
    quote = gp.quote(buyer, ORDER, [PROJECT])
    assert quote["checked_by_google"]["quotas"] == [{"metric": "COMMITTED_E2_CPUS", "limit": 24, "usage": 4}] and quote["summary"]["series"] == "E2"
    assert not [c for c in google.calls if c[0] == "POST"]
    with pytest.raises(ValueError, match="type the number of vCPUs exactly: 2"):
        gp.buy(conn, buyer, "admin", ORDER, TOKEN, "3", [PROJECT], "2026-12-24T10:00:00+00:00")
    with pytest.raises(ValueError, match="valid number"):
        gp.buy(conn, buyer, "admin", ORDER, "not-a-token", "2", [PROJECT], "now")
    done = gp.buy(conn, buyer, "admin", ORDER, TOKEN, "2", [PROJECT], "2026-12-24T10:00:00+00:00")
    assert done["status"] == "pending" and done["commitment"] == "costlens-0f8e9d2c"
    post = [c for c in google.calls if c[0] == "POST"]
    assert len(post) == 1 and post[0][1].endswith(f"/projects/{PROJECT}/regions/asia-south1/commitments?requestId={TOKEN}")
    assert gp.listing(conn)[0]["status"] == "pending" and gp.listing(conn)[0]["user"] == "admin"
    with pytest.raises(ValueError, match="already sent"):
        gp.buy(conn, buyer, "admin", ORDER, TOKEN, "2", [PROJECT], "later")
    assert len([c for c in google.calls if c[0] == "POST"]) == 1


def test_google_refusals_and_silence_are_written_down(monkeypatch):
    from costlens.ingest.gcp_export import GcpCallError
    from costlens.workflow import gcp_purchases as gp
    monkeypatch.delenv("COSTLENS_BUY_GCP_MAX_VCPU", raising=False)
    conn = db()
    with pytest.raises(ValueError, match="did not accept"):
        gp.buy(conn, gp.Buyer(FakeGoogle(create=GcpCallError(403, "compute", "QUOTA_EXCEEDED: no commitment quota"))), "admin", ORDER, TOKEN, "2", [PROJECT], "t")
    assert gp.listing(conn)[0]["status"] == "refused" and "QUOTA" in gp.listing(conn)[0]["error"]
    other = TOKEN.replace("6666", "7777")
    with pytest.raises(ValueError, match="not known"):
        gp.buy(conn, gp.Buyer(FakeGoogle(create=GcpCallError(503, "compute", "backend"))), "admin", ORDER, other, "2", [PROJECT], "t")
    assert gp.listing(conn)[0]["status"] == "unknown"
    with pytest.raises(ValueError, match="is down"):
        gp.quote(gp.Buyer(FakeGoogle(status="DOWN")), ORDER, [PROJECT])
    monkeypatch.setenv("COSTLENS_BUY_GCP_COMMITMENTS", "off")
    with pytest.raises(gp.NotAllowed):
        gp.buy(conn, gp.Buyer(FakeGoogle()), "admin", ORDER, TOKEN.replace("6666", "8888"), "2", [PROJECT], "t")


def test_the_buyer_is_set_up_only_by_the_operator(monkeypatch):
    from costlens.workflow import gcp_purchases as gp
    monkeypatch.delenv("COSTLENS_GCP_BUY", raising=False)
    assert not gp.configured()
    with pytest.raises(gp.NotAllowed, match="not set up"):
        gp.buyer()
    monkeypatch.setenv("COSTLENS_GCP_BUY", '{"project": "p-12345", "audience": "//iam.googleapis.com/projects/720947642775/locations/global/workloadIdentityPools/costlens/providers/costlens-aws", "buyer": "costlens-buyer@p-12345.iam.gserviceaccount.com"}')
    assert gp.configured() and gp.buyer().google.email == "costlens-buyer@p-12345.iam.gserviceaccount.com"
    monkeypatch.setenv("COSTLENS_GCP_BUY", '{"project": "p", "audience": "a", "buyer": "b", "key": "x"}')
    assert not gp.configured()


def test_buying_is_never_an_agent_tool_and_only_the_web_function_has_the_buyer():
    from pathlib import Path
    from costlens.agent import cloud_tools
    assert not any("purchase" in t or "buy" in t for t in cloud_tools.GCP_TOOLS)
    template = (Path(__file__).resolve().parents[2] / "infrastructure" / "us-east-1" / "costlens-app.yaml").read_text()
    assert template.count("COSTLENS_GCP_BUY:") == 1
    web = template.split("\n  Web:\n", 1)[1].split("\n  Jobs:", 1)[0]
    assert "COSTLENS_GCP_BUY:" in web  # the web function only, where an administrator's purchase runs
