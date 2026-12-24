"""The savings logbook in the Google Cloud workspace: choices per kind of resource, confirmed from Google's list, measured on the bill."""
from __future__ import annotations

from datetime import date, datetime, timezone

from tests.test_gcp_visualize import FREE_DISK, VM, inventory


def db():
    from costlens.store import connect
    return connect(":memory:")


def rec(rid, arn, name, rule="gcp-disk-unattached", title="Persistent disk attached to no VM"):
    return {"id": rid, "service": "compute_engine", "rule_id": rule, "title": title, "action": title, "resource_arn": arn, "resource_id": name,
            "account_id": "central-diode-518611-f5", "region": "asia-south1-a", "monthly_savings_usd": 40.0, "current_monthly_cost_usd": 40.0}


def test_gcp_choices_and_the_logbook_are_their_own():
    from costlens.workflow import decisions as d
    disk = d.options(rec("gcprule-gcp-disk-unattached-1", FREE_DISK, "old-data"))
    assert disk["family"] == "gcp_disk" and disk["cloud"] == "gcp" and disk["recommended_choice"] == "snapshot_delete"
    vm = d.options(rec("gcprec-1", VM, "web-1", rule="", title="VM larger than its load"))
    assert vm["family"] == "gcp_vm" and vm["recommended_choice"] == "rightsize"
    assert d.options({"id": "gcprec-2", "service": "cloud_sql", "type_id": "google.cloudsql.instance.IdleRecommender", "title": "Idle Cloud SQL instance"})["family"] == "gcp_sql"
    assert set(d.families("gcp")) == {"gcp_vm", "gcp_disk", "gcp_snapshot", "gcp_ip", "gcp_sql", "gcp_other", "k8s_workload", "k8s_volume", "k8s_cluster"} and "az_vm" not in d.families("gcp")


def test_a_done_delete_is_confirmed_when_google_no_longer_lists_it_and_measured_after_30_days():
    from costlens.workflow import decisions as d
    from costlens.workflow import gcp_decisions as gd
    conn = db()
    r = rec("gcprule-gcp-disk-unattached-1", FREE_DISK, "old-data")
    saved = d.decide(conn, r, {"recommendation_id": r["id"], "service": r["service"], "choice": "snapshot_delete"}, "admin", True, date(2026, 11, 1), "2026-11-01T10:00:00+00:00")
    assert saved["status"] == "approved"
    d.done(conn, r["id"], "admin", "2026-11-02", date(2026, 11, 2), "2026-11-02T10:00:00+00:00")
    now = datetime(2026, 12, 24, 10, tzinfo=timezone.utc)
    doc = {**inventory(), "read_at": "2026-12-24T09:30:00+00:00", "errors": []}
    doc["resources"] = [x for x in doc["resources"] if x["id"] != FREE_DISK]
    asked = []
    count = gd.check_all(conn, doc, lambda resources, start, end: asked.append(resources) or {FREE_DISK: 1_000_000_000}, date(2026, 12, 23), now)
    assert count == {"confirmed": 1, "came_back": 0, "measured": 1} and asked[0][0]["name"] == "old-data"
    row = d.get(conn, r["id"])
    assert row["status"] == "measured" and row["measured_nanos"] == 39_000_000_000
    assert d.listing(conn, date(2026, 12, 24), "gcp")[0]["recommendation_id"] == r["id"] and d.listing(conn, date(2026, 12, 24), "azure") == []
