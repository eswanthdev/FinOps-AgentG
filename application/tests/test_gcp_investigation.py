"""Investigating a Google Cloud recommendation: the evidence the agent reads (Google's resource list, Cloud Monitoring's figures, the audit
records and the bill), and a whole investigation and a follow-up question with a scripted model. All data is made up."""
from datetime import date

import pytest

from costlens import clouds
from costlens.agent import cloud_runtime, cloud_tools
from costlens.agent.investigator import ModelTurn
from costlens.agent.recommendation_playbooks import GCP_CLUSTER, GCP_DISK, GCP_GENERIC, GCP_PROJECT, GCP_SQL, GCP_VM, gcp_playbook
from costlens.query import gcp_evidence as ev
from costlens.query import gcp_optimize as go
from tests.test_gcp_rules import BILL, C, N, P, PROJECT, RESOURCES, lake

CLUSTER, DISK = f"//container.googleapis.com/{P}/zones/us-east4-a/clusters/shop", f"{C}/zones/us-central1-a/disks/old-data"
VM, SQL = f"{C}/zones/us-central1-f/instances/batch-1", f"//cloudsql.googleapis.com/{P}/instances/orders-dev"
ACTIVITY = [
    {"id": "a3", "time": "2026-12-26T11:00:00Z", "operation": "v1.compute.instances.detachDisk", "resource": f"projects/{PROJECT}/zones/us-central1-a/disks/old-data", "caller": "ankith@example.com"},
    {"id": "a2", "time": "2026-12-24T09:34:53Z", "operation": "google.container.v1.ClusterManager.CreateCluster", "resource": f"projects/{PROJECT}/zones/us-east4-a/clusters/shop", "caller": "eswanth@example.com"},
    {"id": "a1", "time": "2026-12-23T12:39:41Z", "operation": "v1.compute.disks.insert", "resource": f"projects/{PROJECT}/zones/us-central1-a/disks/old-data", "caller": "eswanth@example.com"},
    {"id": "a0", "time": "2026-12-23T12:00:00Z", "operation": "v1.compute.disks.insert", "resource": f"projects/{PROJECT}/zones/us-central1-a/disks/other", "caller": "x@example.com"},
]
DOC = {"read_at": "2026-12-27T06:00:00Z", "project": PROJECT, "resources": RESOURCES, "activity": ACTIVITY}


@pytest.fixture
def gcp(monkeypatch):
    monkeypatch.setenv("COSTLENS_REFERENCE_DATE", "2026-12-27")
    monkeypatch.delenv("COSTLENS_MODEL_TIERS", raising=False)
    token = clouds.CLOUD.set("gcp")
    with clouds.bill("INR"):
        yield
    clouds.CLOUD.reset(token)


def built(monkeypatch):
    from costlens.query import gcp_topology
    backend = lake(BILL)
    report = go.Report(backend, {"read_at": DOC["read_at"], "project": PROJECT, "recommendations": [], "errors": []}, today=date(2026, 12, 27), inventory=DOC).build()
    monkeypatch.setattr(go, "report", lambda b: report)
    monkeypatch.setattr(gcp_topology, "load", lambda *a, **k: (DOC, None))
    return backend, report


def test_the_facts_say_what_uses_it_how_busy_it_was_and_who_made_it():
    cluster = ev.facts(DOC, CLUSTER)
    assert cluster["exists"] and cluster["kind"] == "GKE cluster" and cluster["environment"] == "non-production" and cluster["cloud"] == "gcp"
    assert [u["name"] for u in cluster["used_by"]] == ["gke-shop-pool-a", "gke-shop-pool-b"] and cluster["settings"]["pools"][0]["autoscaling"] is False
    assert cluster["created_by"] == "eswanth@example.com on 24 December at 09:34 UTC, created the cluster" and "load_note" in cluster
    disk = ev.facts(DOC, DISK)
    assert disk["created_by"].startswith("eswanth@example.com on 23 December at 12:39 UTC") and disk["last_changed_by"].startswith("ankith@example.com on 26 December at 11:00 UTC")
    assert len(disk["changes"]) == 2 and disk["owner"] == ""  # the other disk's record is not this one's
    vm = ev.facts(DOC, VM)
    assert vm["kind"] == "server" and vm["state"] == "RUNNING" and vm["load"] == {"cpu_average": "2.0%", "cpu_busiest_5_minutes": "9.0%", "busiest": "minute", "cpu_name": "Processor",
                                                                                  "speed": "measured on 20 days", "memory": "Not measured by Cloud Monitoring without the Ops Agent."}
    sql = ev.facts(DOC, SQL)
    assert sql["kind"] == "Cloud SQL instance" and sql["type"] == "db-custom-2-7680" and sql["load"]["operations"] == "3 connections at the most"
    # Google's own recommendations name the project by number: the same resource is found
    assert ev.facts(DOC, f"//compute.googleapis.com/projects/{N}/zones/us-central1-f/instances/batch-1")["state"] == "RUNNING"
    gone = ev.facts(DOC, f"{C}/zones/us-central1-a/disks/deleted-long-ago")
    assert gone["exists"] is False and "no longer lists" in gone["note"]
    whole = ev.facts(DOC, f"//cloudresourcemanager.googleapis.com/projects/{PROJECT}#gcp-prometheus-samples")
    assert whole["kind"] == "project" and whole["name"] == PROJECT and "whole project" in whole["note"]
    assert ev.facts(None, DISK, "Not read yet.") == {"status": "unavailable", "reason": "Not read yet."}
    with pytest.raises(ValueError):
        ev.facts(DOC, "old-data' OR 1=1")


def test_the_bill_of_one_resource_by_day_and_sku(gcp):
    backend = lake(BILL)
    node = ev.usage(backend, f"{C}/zones/us-east4-a/instances/gke-shop-pool-a", 30, DOC)  # billed under two names for one VM
    assert node["billed"] and node["total_cost_display"] == "₹201.00" and [s["sku"] for s in node["by_sku"]] == ["E2 Instance Core running in Virginia", "Network Inter Zone Data Transfer Out"]
    assert node["daily"] == [["2026-12-26", "₹201.00"]] and node["days_billed"] == 1
    assert ev.usage(backend, DISK, 30, DOC)["total_cost_display"] == "₹11.00"  # the bill says …/disk/111
    assert ev.usage(backend, SQL, 30, DOC)["total_cost_display"] == "₹360.00"
    whole = ev.usage(backend, f"//cloudresourcemanager.googleapis.com/projects/{PROJECT}#gcp-prometheus-samples", 30, DOC)
    assert whole["total_cost_display"] == "₹103.49" and whole["by_sku"][0]["sku"] == "Prometheus Samples Ingested"
    assert ev.usage(backend, f"{C}/zones/z/disks/none", 30, DOC) == {"status": "ok", "billed": False, "note": "The billing export shows no cost for this resource in the last 30 days."}
    with pytest.raises(ValueError):
        ev.usage(backend, DISK, 365, DOC)


def test_the_playbook_follows_the_kind_of_google_resource():
    assert gcp_playbook(CLUSTER) is GCP_CLUSTER and gcp_playbook(VM) is GCP_VM and gcp_playbook(DISK) is GCP_DISK and gcp_playbook(SQL) is GCP_SQL
    assert gcp_playbook(f"//cloudresourcemanager.googleapis.com/projects/{PROJECT}#gcp-log-volume") is GCP_PROJECT
    assert gcp_playbook(f"//run.googleapis.com/{P}/locations/us-central1/services/api-dev") is GCP_GENERIC and "Already gone" in GCP_VM["verdict"]


def test_the_tools_read_google_cloud_only_and_the_detail_names_the_check(monkeypatch, gcp):
    backend, report = built(monkeypatch)
    rec = next(r for r in report["recommendations"] if r["rule_id"] == "gcp-disk-unattached")
    out = cloud_tools.dispatch(backend, "recommendation_detail", {"recommendation_id": rec["id"]})
    assert out["status"] == "ok" and out["recommendation"]["monthly_savings_display"] == "₹11.00" and "monthly_savings_usd" not in out["recommendation"]
    assert out["recommendation"]["rule"]["title"] == "Persistent disk attached to no VM" and out["currency"] == "INR" and out["recommendation"]["learn_more"].startswith("https://cloud.google.com/")
    assert cloud_tools.dispatch(backend, "gcp_resource_facts", {"resource": DISK})["exists"] is True
    assert cloud_tools.dispatch(backend, "gcp_resource_usage", {"resource": DISK, "days": 30})["total_cost_display"] == "₹11.00"
    assert cloud_tools.gcp_recommendation_detail(backend, "gcprule-missing")["status"] == "not_found"

    class Aws:
        source = "cur"
    with pytest.raises(PermissionError):
        cloud_tools.dispatch(Aws(), "gcp_resource_facts", {"resource": DISK})
    with pytest.raises(PermissionError):
        cloud_tools.dispatch(backend, "azure_resource_facts", {"resource": DISK})


class Tools:
    """The agent's tools as the local runtime gives them in the Google Cloud workspace."""
    def __init__(self, backend):
        self.backend, self.calls = backend, []

    def initialize(self):
        return {}

    def call(self, name, **arguments):
        self.calls.append((name, arguments))
        return cloud_tools.dispatch(self.backend, name, dict(arguments))


def test_a_whole_google_cloud_investigation_reads_googles_evidence_and_gives_a_verdict(monkeypatch, gcp):
    backend, report = built(monkeypatch)
    rec = next(r for r in report["recommendations"] if r["rule_id"] == "gcp-gke-no-autoscaling")
    seen = {}

    class Client:
        model = "test-model"

        def create(self, system, messages, tools):
            seen["tools"], seen["system"], seen["task"] = {t["name"] for t in tools}, system, messages[0]["content"]
            seen["turns"] = seen.get("turns", 0) + 1
            if seen["turns"] == 1:  # the agent looks at one node too
                return ModelTurn("tool_use", [{"type": "tool_use", "id": "node", "name": "gcp_resource_facts", "input": {"resource": f"{C}/zones/us-east4-a/instances/gke-shop-pool-a"}}])
            return ModelTurn("end_turn", [{"type": "text", "text": (
                "Verdict: Check first\nConfidence: medium\nSummary: The cluster has one node pool with no autoscaler and costs ₹1,002.00 in 30 days.\n"
                "Evidence:\n- 2 nodes run; node gke-shop-pool-a used 10.0% of its processor on average over 20 days.\n- eswanth@example.com created it on 24 December at 09:34 UTC.\n"
                "Not known:\n- Whether the pods fit on one node.\nNext steps:\n- Ask eswanth@example.com, then turn on the cluster autoscaler.")}])

    tools = Tools(backend)
    result = cloud_runtime.invoke({"operation": "investigate_recommendation", "recommendation_id": rec["id"]}, tools=tools, client=Client())
    assert result["status"] == "ok" and result["verdict"] == "Check first" and result["confidence"] == "medium" and result["playbook"] == "GKE cluster"
    assert seen["tools"] == {"recommendation_detail", "gcp_resource_facts", "gcp_resource_usage", "query_costs"}
    assert "Google Cloud" in seen["system"] and "recommendation investigator" in seen["system"] and rec["id"] in seen["task"]
    assert "facts from Google Cloud" in seen["task"] and "cluster autoscaler" in seen["task"]
    assert [n for n, _ in tools.calls][:3] == ["recommendation_detail", "gcp_resource_facts", "gcp_resource_usage"] and ("gcp_resource_usage", {"resource": CLUSTER, "days": 30}) in tools.calls
    facts = result["facts"]
    assert facts["resource"] == CLUSTER and facts["kind"] == "GKE cluster" and facts["billed_30_days"] == "₹600.00" and facts["created_by"].startswith("eswanth@example.com")
    assert "measured" not in facts and "labels" not in facts and result["recommendation"]["rule_id"] == "gcp-gke-no-autoscaling"


def test_a_google_cloud_investigation_with_a_made_up_amount_is_rejected(monkeypatch, gcp):
    backend, report = built(monkeypatch)
    rec = next(r for r in report["recommendations"] if r["rule_id"] == "gcp-disk-unattached")
    turns = iter([ModelTurn("end_turn", [{"type": "text", "text": "Verdict: Go ahead\nSaves ₹9,999.00 a month."}])] * 3)

    class Client:
        model = "test-model"

        def create(self, system, messages, tools):
            return next(turns)
    result = cloud_runtime.invoke({"operation": "investigate_recommendation", "recommendation_id": rec["id"]}, tools=Tools(backend), client=Client())
    assert result["status"] != "ok" and "9,999" not in (result.get("message") or "")


def test_a_question_about_a_google_cloud_recommendation_is_answered_from_googles_facts(monkeypatch, gcp):
    backend, report = built(monkeypatch)
    rec = next(r for r in report["recommendations"] if r["rule_id"] == "gcp-disk-unattached")
    seen = {}

    class Client:
        model = "test-model"

        def create(self, system, messages, tools):
            seen["system"], seen["tools"] = system, {t["name"] for t in tools}
            return ModelTurn("end_turn", [{"type": "text", "text": "eswanth@example.com created the disk on 23 December at 12:39 UTC. ankith@example.com detached it on 26 December at 11:00 UTC."}])
    tools = Tools(backend)
    result = cloud_runtime.invoke({"operation": "recommendation_ask", "recommendation_id": rec["id"], "question": "Who created this disk?", "investigation": "Verdict: Go ahead", "history": []},
                                  tools=tools, client=Client())
    assert result["status"] == "ok" and "eswanth@example.com created the disk" in result["message"]
    assert "careful Google Cloud engineer" in seen["system"] and {"gcp_resource_facts", "gcp_resource_usage"} <= seen["tools"]
    assert ("gcp_resource_facts", {"resource": DISK}) in tools.calls


def test_the_server_lets_the_google_cloud_workspace_investigate():
    from costlens import server
    assert {"/api/recommendations/investigate", "/api/recommendations/ask", "/api/recommendations/outcome"} <= server.GCP_PATHS
