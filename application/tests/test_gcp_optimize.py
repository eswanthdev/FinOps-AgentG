"""Optimize for Google Cloud: Google's recommendations and CostLens's own checks, priced from the billing export. No call reaches Google."""
from __future__ import annotations

from datetime import date

from tests.test_gcp_visualize import DISK, FREE_DISK, IP, SNAP, VM, inventory
from tests.test_gcp_workspace import PROJECT, backend

TODAY = date(2026, 12, 24)


class Bill:
    """The GCP backend, answering each query of the report from a few billed resources."""
    def __init__(self, billed):
        self.b, self.sql, self.billed = backend(), [], billed
        self.b._execute = self.execute

    def execute(self, source, sql, parameters):
        assert source == "gcp" and '"gcp_cost"' in sql and "credit_commitment" in sql or "max(substr(day" in sql
        self.sql.append(sql)
        if "AS through" in sql:
            return [{"through": "2026-12-23"}], {}
        if "count(DISTINCT" in sql:
            return [{"service": "Compute Engine", "n": "500000000000", "resources": "4", "projects": "1"}], {}
        return [{"rid": rid, "name": name, "service": "Compute Engine", "n": str(n)} for rid, name, n in self.billed], {}


def numbered(path, number):
    return path.rsplit("/", 1)[0] + "/" + number


BILLED = [(numbered(FREE_DISK, "111"), "old-data", 40_000_000_000), (numbered(IP, "222"), "web-ip", 9_000_000_000),
          (numbered(SNAP, "333"), "nightly", 3_000_000_000), (numbered(DISK, "444"), "web-1", 12_000_000_000)]


def test_own_checks_find_what_costs_money_and_does_nothing():
    from costlens.query import gcp_optimize
    doc = {**inventory(), "project": PROJECT}
    doc["resources"][3]["refs"] = [VM]  # the reserved address points at the stopped VM, as Google lists it
    doc["resources"][3]["facts"]["status"] = "RESERVED"
    bill = Bill(BILLED)
    report = gcp_optimize.Report(bill.b, None, "not read", today=TODAY, inventory=doc).build()
    assert report["state"] == "ok" and report["cloud"] == "gcp" and report["currency"] == "INR"
    by_rule = {r["rule_id"]: r for r in report["recommendations"]}
    assert set(by_rule) == {"gcp-disk-unattached", "gcp-ip-unused", "gcp-snapshot-old", "gcp-vm-stopped-disks"}
    assert by_rule["gcp-disk-unattached"]["monthly_savings_usd"] == 40.0 and "60 days" in by_rule["gcp-disk-unattached"]["logic"]
    assert by_rule["gcp-snapshot-old"]["monthly_savings_usd"] == 3.0 and "145 days" in by_rule["gcp-snapshot-old"]["logic"]
    # the stopped VM's disk; its address is flagged on its own, so it is not counted again with the VM: savings never overlap
    assert by_rule["gcp-vm-stopped-disks"]["monthly_savings_usd"] == 12.0 and by_rule["gcp-ip-unused"]["monthly_savings_usd"] == 9.0
    assert by_rule["gcp-ip-unused"]["counted"] is True and report["totals"]["costlens_rules"] == 4
    assert "free-trial" in report["method"]["Cost"] and "not read" in report["notes"]
    assert report["totals"]["potential_monthly_savings_usd"] == 64.0
    # every one of these is idle: the Idle resources view shows them by kind of service, in rupees, adding up to the same total
    from costlens.query import optimize_lake
    idle = optimize_lake.view(report, "idle")
    assert idle["currency"] == "INR" and idle["idle"]["resource_count"] == 4 and idle["idle"]["potential_monthly_savings_usd"] == 64.0
    assert sum(round(x["potential_monthly_savings_usd"] * 100) for x in idle["idle_sections"]) == 6400


def test_a_name_used_twice_is_not_priced_and_nothing_cheap_is_claimed():
    from costlens.query import gcp_optimize
    doc = {**inventory(), "project": PROJECT}
    twice = Bill([(numbered(FREE_DISK, "1"), "old-data", 40_000_000_000), (numbered(FREE_DISK, "2"), "old-data", 1_000_000_000),
                  (numbered(SNAP, "3"), "nightly", 1)])
    report = gcp_optimize.Report(twice.b, None, today=TODAY, inventory=doc).build()
    assert not report["recommendations"]


def test_google_recommendations_are_counted_in_the_bill_currency():
    from costlens.query import gcp_optimize
    recs = {"read_at": "2026-12-24T09:00:00Z", "project": PROJECT, "errors": [], "recommendations": [
        {"id": "projects/1/locations/asia-south1-a/recommenders/x/recommendations/a", "recommender": "google.compute.disk.IdleResourceRecommender",
         "state": "ACTIVE", "category": "COST", "savings": "30", "currency": "INR", "period": "2592000s", "priority": "P4",
         "description": "Save cost by snapshotting and then deleting idle persistent disk 'old-data'.", "location": "asia-south1-a",
         "resources": ["//compute.googleapis.com/projects/720947642775/zones/asia-south1-a/disks/old-data"]},
        {"id": "b", "recommender": "google.compute.commitment.UsageCommitmentRecommender", "state": "ACTIVE", "savings": "600", "currency": "INR",
         "period": "31536000s", "location": "asia-south1", "resources": []},
        {"id": "c", "recommender": "google.compute.instance.IdleResourceRecommender", "state": "DISMISSED", "savings": "99", "currency": "INR"},
        {"id": "d", "recommender": "google.compute.address.IdleResourceRecommender", "state": "ACTIVE", "savings": "5", "currency": "USD", "period": "2592000s",
         "resources": ["//compute.googleapis.com/projects/720947642775/regions/asia-south1/addresses/web-ip"]}]}
    report = gcp_optimize.Report(Bill(BILLED).b, recs, today=TODAY).build()
    found = {r["type_id"].rsplit(".", 2)[-2]: r for r in report["recommendations"]}
    disk = found["disk"]
    assert disk["source_type"] == "gcp_native" and disk["monthly_savings_usd"] == 30.0 and disk["current_monthly_cost_usd"] == 40.0 and disk["counted"]
    commitment = found["commitment"]
    assert commitment["kind"] == "commitment" and commitment["monthly_savings_usd"] == round(600 * 2592000 / 31536000, 2) and not commitment["counted"]
    assert found["address"]["monthly_savings_usd"] is None and "USD" in found["address"]["savings_note"]
    assert len(report["recommendations"]) == 3 and report["totals"]["potential_monthly_savings_usd"] == 30.0
    assert report["totals"]["commitments"]["reservations_usd"] == commitment["monthly_savings_usd"]
    # Google's idle disk and idle address are idle resources; the commitment is not
    from costlens.query import optimize_lake
    idle = optimize_lake.view(report, "idle")
    assert sorted(r["type_id"].rsplit(".", 2)[-2] for r in idle["recommendations"]) == ["address", "disk"] and idle["idle"]["potential_monthly_savings_usd"] == 30.0


def test_optimize_screens_and_safety_in_the_gcp_workspace(gcp):  # noqa: F811
    from costlens.query import gcp_safety
    doc = inventory()
    checks = gcp_safety.checks([{"id": "x", "rule_id": "gcp-disk-unattached", "resource_arn": FREE_DISK, "resource_id": "old-data"},
                                {"id": "y", "rule_id": "gcp-vm-stopped-disks", "resource_arn": VM, "resource_id": "web-1"},
                                {"id": "z", "type_id": "google.compute.instance.MachineTypeRecommender", "resource_arn": VM, "resource_id": "web-1"}], doc, TODAY)
    assert checks["x"]["verdict"] == "care" and checks["y"]["verdict"] == "care" and "snapshot" in checks["y"]["headline"]
    assert "machine type" in checks["z"]["headline"]
    from costlens import server
    assert {"/api/optimize", "/api/recommendations/safety"} <= server.GCP_PATHS


from tests.test_gcp_workspace import gcp  # noqa: E402,F401  (fixture)
