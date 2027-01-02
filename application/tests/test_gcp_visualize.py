"""The GCP workspace's Visualize screens: what-if, KPIs, AI costs, topology and the resource facts they read. No call reaches Google."""
from __future__ import annotations

from datetime import date

import pytest

from tests.test_gcp_workspace import PROJECT, TODAY, backend, gcp  # noqa: F401  (gcp is a fixture)

VM = f"//compute.googleapis.com/projects/{PROJECT}/zones/asia-south1-a/instances/web-1"
DISK = f"//compute.googleapis.com/projects/{PROJECT}/zones/asia-south1-a/disks/web-1"
FREE_DISK = f"//compute.googleapis.com/projects/{PROJECT}/zones/asia-south1-a/disks/old-data"
IP = f"//compute.googleapis.com/projects/{PROJECT}/regions/asia-south1/addresses/web-ip"
SNAP = f"//compute.googleapis.com/projects/{PROJECT}/global/snapshots/nightly"


def inventory():
    return {"read_at": "2026-12-24T10:00:00Z", "resources": [
        {"id": VM, "name": "web-1", "type": "compute.googleapis.com/Instance", "location": "asia-south1-a",
         "facts": {"state": "TERMINATED", "machine_type": "e2-micro", "stopped_at": "2026-09-01T10:00:00.000-07:00"}, "refs": [DISK]},
        {"id": DISK, "name": "web-1", "type": "compute.googleapis.com/Disk", "facts": {"users": 1}, "refs": [VM]},
        {"id": FREE_DISK, "name": "old-data", "type": "compute.googleapis.com/Disk", "facts": {"users": 0, "detached_at": "2026-10-25T00:00:00Z"}, "refs": []},
        {"id": IP, "name": "web-ip", "type": "compute.googleapis.com/Address", "facts": {"status": "RESERVED"}, "refs": []},
        {"id": SNAP, "name": "nightly", "type": "compute.googleapis.com/Snapshot", "facts": {"created": "2026-08-01T00:00:00Z"}, "refs": [DISK]},
    ]}


def recorded():
    """The GCP backend, with every query kept and answered with no rows."""
    b, seen = backend(), []

    def execute(source, sql, parameters):
        assert source == "gcp"
        seen.append(sql)
        return [], {"query_execution_id": "q"}
    b._execute = execute
    return b, seen


def test_what_if_reads_the_gcp_export_after_credits(gcp):
    from costlens.query import gcp_whatif
    b, seen = recorded()
    assert gcp_whatif.athena_facts(b, {}, ["web"], "", TODAY, "compute", "VMs", "", 1)["lines"] == []
    gcp_whatif.athena_sections(b, TODAY, PROJECT)
    for sql in seen:
        assert '"gcp_cost"' in sql and "coalesce(sku, '')" in sql and "coalesce(pricing_model, '')" in sql and "credits" in sql
        assert "subscription_id" not in sql and "meter" not in sql and "line_item" not in sql
    with pytest.raises(ValueError, match="Google Cloud"):
        gcp_whatif.athena_facts(b, {}, [], "EC2", TODAY)
    assert gcp_whatif.athena_sections(b, TODAY)["rows"] == []


def test_gcp_lines_are_sorted_into_sections_and_kinds(gcp):
    from costlens.query import sections, whatif
    line = lambda service, sku, resource="": {"service": service, "usage_type": sku, "resource": resource}  # noqa: E731
    assert sections.place("Compute Engine", "E2 Instance Core running in Mumbai", VM) == ("compute", "VMs")
    assert sections.place("Compute Engine", "Balanced PD Capacity in Mumbai", DISK) == ("storage", "Disks")
    assert sections.place("Compute Engine", "Static Ip Charge", IP) == ("network", "IP addresses")
    assert sections.place("Cloud Storage", "Standard Storage Mumbai", "") == ("storage", "Cloud Storage buckets")
    assert sections.place("Vertex AI", "Gemini 2.5 Flash input", "") == ("ai", "AI models")
    assert sections.place("Something New", "x", "")[0] == "other"
    assert whatif.kind(line("Compute Engine", "E2 Instance Core running in Mumbai", VM))["behaves"] == "pause"
    assert whatif.kind(line("Compute Engine", "Balanced PD Capacity", DISK))["name"] == "Disk"
    assert whatif.kind(line("Compute Engine", "Storage PD Snapshot in Mumbai", SNAP))["name"] == "Disk snapshot"
    assert whatif.kind(line("Compute Engine", "Static Ip Charge", IP)) == {"name": "IP address", "behaves": "fixed", "check": whatif.GCP_KINDS[1][3]}
    assert whatif.kind(line("BigQuery", "Analysis", ""))["behaves"] == "use"
    assert whatif._with_type({"service": "Compute Engine", "usage_type": "E2 Instance Core", "resource": VM, "region": "asia-south1"}, "smaller") is None


def test_the_safety_check_reads_google_s_resource_list():
    from costlens.query import gcp_safety
    doc, today = inventory(), date(2026, 12, 24)
    assert gcp_safety.check(VM, "web-1", "stop", doc, today)["verdict"] == "ok"
    assert gcp_safety.check(DISK, "web-1", "delete", doc, today)["verdict"] == "care"  # its VM is stopped
    free = gcp_safety.check(FREE_DISK, "old-data", "delete", doc, today)
    assert free["verdict"] == "care" and "free for 60 days" in free["headline"]
    assert gcp_safety.check(IP, "web-ip", "delete", doc, today)["verdict"] == "ok"
    assert gcp_safety.check(f"//compute.googleapis.com/projects/{PROJECT}/zones/z/instances/123", "gone-vm", "stop", doc, today)["verdict"] == "gone"
    # the bill names a VM by its number; the resource list by its name: found by kind and name when only one matches
    assert gcp_safety.find(doc, f"//compute.googleapis.com/projects/{PROJECT}/zones/asia-south1-a/instances/4455", "web-1")["id"] == VM
    assert gcp_safety.find(doc, f"//compute.googleapis.com/projects/{PROJECT}/zones/asia-south1-a/disks/9", "web-1")["id"] == DISK
    assert gcp_safety.check(VM, "web-1", "stop", None, today)["verdict"] == "unknown"
    checks = gcp_safety.what_if([{"id": "a", "name": "web-1", "resource": VM}], "stop", doc, today)
    assert checks[0]["id"] == "a" and checks[0]["chain"] == []


def test_stopped_vms_and_what_their_parts_cost():
    from costlens.query import gcp_safety
    cost = {"resources": [{"project": PROJECT, "name": "web-1", "resource": f"//compute.googleapis.com/projects/{PROJECT}/zones/asia-south1-a/disks/7", "nanos": 40_000_000_000}]}
    doc = inventory()
    doc["resources"][3]["refs"] = [VM]
    found = gcp_safety.stopped_machines(doc, cost)
    assert len(found) == 1 and found[0]["name"] == "web-1" and found[0]["since"] == "2026-09-01" and found[0]["account"] == PROJECT
    assert found[0]["disks"] == 1 and found[0]["addresses"] == 1 and found[0]["nanos"] == 40_000_000_000
    assert [p["kind"] for p in found[0]["parts"]] == ["Disk", "Static IP address"]
    assert gcp_safety.stopped_machines(None, cost) == []


class FakeGoogle:
    def __init__(self):
        self.calls = []

    def get(self, url, **params):
        self.calls.append(url)
        link = "https://www.googleapis.com/compute/v1/projects/p-123/zones/asia-south1-a/"
        if url.endswith("/aggregated/instances"):
            return {"items": {"zones/asia-south1-a": {"instances": [{"selfLink": link + "instances/web-1", "status": "TERMINATED", "machineType": link + "machineTypes/e2-micro",
                                                                      "lastStopTimestamp": "2026-09-01T10:00:00Z", "disks": [{"source": link + "disks/web-1"}],
                                                                      "networkInterfaces": [{"accessConfigs": [{"natIP": "34.1.2.3"}]}]}]}}}
        if url.endswith("/aggregated/disks"):
            return {"items": {"zones/asia-south1-a": {"disks": [{"selfLink": link + "disks/web-1", "sizeGb": "10", "users": [link + "instances/web-1"]}]}}}
        if url.endswith("/aggregated/addresses"):
            return {"items": {"regions/asia-south1": {}}}
        if url.endswith("/global/snapshots"):
            return {"items": [{"selfLink": "https://www.googleapis.com/compute/v1/projects/p-123/global/snapshots/s1", "storageBytes": "2147483648",
                               "sourceDisk": link + "disks/web-1", "creationTimestamp": "2026-08-01T00:00:00Z"}]}
        raise AssertionError(url)


def test_compute_facts_link_vms_disks_and_snapshots():
    from costlens.ingest import gcp_resources
    assert gcp_resources.asset_id("https://www.googleapis.com/compute/v1/projects/p-123/zones/z/disks/d") == "//compute.googleapis.com/projects/p-123/zones/z/disks/d"
    assert gcp_resources.asset_id("https://example.com/x") is None
    google = FakeGoogle()
    found = gcp_resources.compute_facts(google, "p-123")
    vm = found["//compute.googleapis.com/projects/p-123/zones/asia-south1-a/instances/web-1"]
    assert vm["facts"]["state"] == "TERMINATED" and vm["facts"]["machine_type"] == "e2-micro" and vm["refs"] == ["//compute.googleapis.com/projects/p-123/zones/asia-south1-a/disks/web-1"]
    snap = found["//compute.googleapis.com/projects/p-123/global/snapshots/s1"]
    assert snap["facts"]["size_gb"] == "2" and snap["refs"] == ["//compute.googleapis.com/projects/p-123/zones/asia-south1-a/disks/web-1"]
    assert all(c.startswith("https://compute.googleapis.com/compute/v1/projects/p-123/") for c in google.calls)


def test_kpis_and_ai_costs_read_only_the_gcp_table(gcp):
    from costlens.query import gcp_aicost, gcp_kpis
    b, seen = recorded()
    gcp_kpis.athena_facts(b, TODAY)
    gcp_aicost.athena_facts(b, 30, TODAY)
    assert len(seen) >= 2
    for sql in seen:
        assert '"gcp_cost"' in sql and "line_item" not in sql and "subscription_id" not in sql


def test_the_server_offers_what_if_in_gcp_and_the_screen_lists_it():
    from costlens import server
    assert {"/api/whatif", "/api/whatif/sections", "/api/whatif/stopped"} <= server.GCP_PATHS
    from pathlib import Path
    app = (Path(server.__file__).parent / "web" / "app.js").read_text()
    views = app.split("const GCP_VIEWS = [", 1)[1].split("]", 1)[0]
    assert all(f'"{v}"' in views for v in ("whatif", "kpis", "topology")) and '"aicost"' not in views  # AI costs: a page of the AI providers workspace
    assert '"azure"' not in views


def test_topology_groups_a_project_by_label_and_prices_by_name():
    from costlens.query import gcp_topology
    doc = inventory()
    doc["resources"][0]["labels"] = {"app": "shop"}
    cost = {"resources": [{"project": PROJECT, "name": "web-1", "resource": f"//compute.googleapis.com/projects/{PROJECT}/zones/asia-south1-a/instances/4455", "nanos": 9_000_000_000}]}
    found = gcp_topology.build(PROJECT, doc, cost)
    names = {t["name"] for t in found}
    assert "shop" in names and any(n.startswith("Unlabelled in ") for n in names)
    assert gcp_topology.build("other-project", doc, cost) == []


def test_goals_in_your_own_words_are_measured_on_the_gcp_bill(gcp):
    from costlens.query import custom_goals, gcp_kpi_tracker
    spot = {"name": "30% of Compute Engine on Spot", "measure": "share", "part": [{"field": "service", "op": "is", "value": "Compute Engine"}, {"field": "pricing", "op": "is", "value": "Spot"}],
            "whole": [{"field": "service", "op": "is", "value": "Compute Engine"}], "better": "at_least", "target": "30"}
    b, seen = recorded()
    facts = gcp_kpi_tracker.athena_facts(b, "", TODAY, [{"id": 7, "spec": custom_goals.validate(spot, "gcp")}])
    sql = seen[0]
    assert "lower(coalesce(CAST(svc AS VARCHAR), '')) = 'compute engine' AND lower(coalesce(CAST(pm AS VARCHAR), '')) = 'spot'" in sql and "AS g7_part" in sql and "AS g7_whole" in sql
    assert "lower(coalesce(pricing_model, '')) AS pm" in sql and facts["rows"] == []
    with pytest.raises(ValueError, match="Use only these fields"):
        custom_goals.validate({**spot, "part": [{"field": "subcategory", "op": "is", "value": "x"}]}, "gcp")
