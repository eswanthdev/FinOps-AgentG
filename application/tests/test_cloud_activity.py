"""Who did what in Azure and Google Cloud, from the copies of their activity logs. No call reaches a cloud. All data is made up."""
from datetime import date, datetime, timezone

import pytest

from costlens import clouds
from costlens.query import audit, cloud_activity

TODAY = date(2026, 12, 27)
SUB = "a54bc50d-aed4-4161-811c-f62db29603ad"
RG = f"/subscriptions/{SUB}/resourceGroups/shop/providers"
AZURE = {"read_at": "2026-12-27T10:00:00+00:00", "activity": [
    {"time": "2026-12-26T09:00:00", "resource": f"{RG}/Microsoft.Compute/virtualMachines/web-1", "operation": "Microsoft.Compute/virtualMachines/deallocate/action", "kind": "action", "caller": "asha@example.com"},
    {"time": "2026-12-25T08:00:00", "resource": f"{RG}/Microsoft.Compute/virtualMachines/web-1", "operation": "Microsoft.Compute/virtualMachines/write", "kind": "changed", "caller": "asha@example.com"},
    {"time": "2026-12-24T07:00:00", "resource": f"{RG}/Microsoft.Compute/disks/old-data", "operation": "Microsoft.Compute/disks/delete", "kind": "deleted", "caller": "0b1c2d3e-0000-4000-8000-123456789abc"},
    {"time": "2026-12-23T07:00:00", "resource": f"{RG}/Microsoft.Storage/storageAccounts/files", "operation": "Microsoft.Storage/storageAccounts/listKeys/action", "kind": "action", "caller": "asha@example.com"},
    {"time": "2026-12-23T06:00:00", "resource": f"{RG}/Microsoft.Web/sites/shop", "operation": "Microsoft.Web/sites/publishxml/action", "kind": "action", "caller": "asha@example.com"},
    {"time": "2026-12-23T05:00:00", "resource": f"{RG}/Microsoft.Storage/storageAccounts/files", "operation": "Microsoft.Authorization/policies/auditIfNotExists/action", "kind": "action", "caller": "asha@example.com"},
    {"time": "2026-12-22T07:00:00", "resource": f"/subscriptions/{SUB}/resourceGroups/shop/providers/Microsoft.Resources/deployments/release-7", "operation": "Microsoft.Resources/deployments/write", "kind": "changed", "caller": "ravi@example.com"}]}
PROJECT = "my-shop-123"
GCP = {"read_at": "2026-12-27T10:00:00+00:00", "activity": [
    {"id": "e1", "time": "2026-12-26T09:00:00", "operation": "v1.compute.instances.stop", "service": "compute.googleapis.com", "resource": f"projects/{PROJECT}/zones/asia-south1-a/instances/web-1",
     "caller": "asha@example.com", "agent": "google-cloud-sdk gcloud/510.0.0", "location": "asia-south1-a", "failed": ""},
    {"id": "e2", "time": "2026-12-25T09:00:00", "operation": "v1.compute.instances.insert", "service": "compute.googleapis.com", "resource": f"projects/{PROJECT}/zones/asia-south1-a/instances/web-1",
     "caller": "deployer@my-shop-123.iam.gserviceaccount.com", "agent": "Terraform/1.9 terraform-provider-google", "location": "asia-south1-a", "failed": ""},
    {"id": "e3", "time": "2026-12-24T09:00:00", "operation": "storage.buckets.delete", "service": "storage.googleapis.com", "resource": "projects/_/buckets/old-files", "caller": "ravi@example.com",
     "agent": "Mozilla/5.0 Cloud Console", "location": "us", "failed": "Bucket is not empty"},
    {"id": "e4", "time": "2026-12-23T09:00:00", "operation": "google.iam.admin.v1.CreateServiceAccount", "service": "iam.googleapis.com", "resource": f"projects/{PROJECT}/serviceAccounts/x", "caller": "ravi@example.com", "agent": "", "location": "", "failed": ""},
    {"id": "n1", "time": "2026-12-23T08:30:00", "operation": "google.cloud.bigquery.v2.JobService.InsertJob", "service": "bigquery.googleapis.com", "resource": f"projects/{PROJECT}/jobs/j1", "caller": "costlens-reader@my-shop-123.iam.gserviceaccount.com", "agent": "", "location": "", "failed": ""},
    {"id": "n2", "time": "2026-12-23T08:20:00", "operation": "iam.serviceAccounts.actAs", "service": "iam.googleapis.com", "resource": f"projects/{PROJECT}/serviceAccounts/x", "caller": "ravi@example.com", "agent": "", "location": "", "failed": ""},
    {"id": "e5", "time": "2026-12-23T08:00:00", "operation": "v1.compute.instances.setLabels", "service": "compute.googleapis.com", "resource": f"projects/{PROJECT}/zones/asia-south1-a/instances/web-1", "caller": "asha@example.com", "agent": "", "location": "", "failed": ""}]}


def test_azure_operations_become_plain_changes_and_reads_are_left_out():
    found = cloud_activity.events(AZURE, "azure")
    assert [(e["who"], e["did"], e["what"][0], e["verb"]) for e in found] == [
        ("asha@example.com", "stopped (deallocated) the virtual machine", "web-1", "stopped"), ("asha@example.com", "created or changed the virtual machine", "web-1", "changed_or_created"),
        ("an application (0b1c2d3e)", "deleted the disk", "old-data", "deleted"), ("ravi@example.com", "ran the deployment", "release-7", "deployed")]  # listing keys, a publish profile and a policy audit change nothing
    assert found[0]["person"] and not found[2]["person"] and found[0]["account"] == SUB and found[0]["region"] == "resource group shop"


def test_google_methods_become_plain_changes_with_the_program_that_made_them():
    found = cloud_activity.events(GCP, "gcp")
    assert [(e["who"], e["did"], e["how"]) for e in found] == [
        ("asha@example.com", "stopped the instance", "the gcloud command line"), ("service account deployer", "created the instance", "Terraform"), ("ravi@example.com", "deleted the bucket", "the Google Cloud console"),
        ("ravi@example.com", "created the service account", "the Google Cloud API"), ("asha@example.com", "set the labels of the instance", "the Google Cloud API")]
    assert found[2]["failed"] == "Bucket is not empty" and found[1]["account"] == PROJECT and not found[1]["person"]


@pytest.mark.parametrize("cloud, doc, filters, expected", [
    ("azure", AZURE, {"kind": "deleted"}, ["deleted the disk"]), ("azure", AZURE, {"kind": "stopped", "thing": "server"}, ["stopped (deallocated) the virtual machine"]),
    ("azure", AZURE, {"kind": "changed", "who": "ravi"}, ["ran the deployment"]), ("azure", AZURE, {"kind": "created", "names": ["web-1"]}, ["created or changed the virtual machine"]),
    ("gcp", GCP, {"kind": "created", "thing": "server"}, ["created the instance"]), ("gcp", GCP, {"kind": "deleted", "thing": "bucket"}, ["deleted the bucket"]),
    ("gcp", GCP, {"kind": "changed", "names": ["web-1"], "start": "2026-12-26"}, ["stopped the instance"]), ("gcp", GCP, {"kind": "logins"}, [])])
def test_the_filters_of_the_aws_page_work_on_both_logs(cloud, doc, filters, expected):
    found = cloud_activity.search(doc, cloud, filters, TODAY)
    assert [c["did"] for c in audit.group(found)] == expected and found["hits"] == len(expected)
    with pytest.raises(Exception, match="unknown activity filter"):
        cloud_activity.search(doc, cloud, {"sql": "x"}, TODAY)


@pytest.mark.parametrize("cloud, doc, question, lead", [
    ("azure", AZURE, "who deleted the disk old-data?", "An application (0b1c2d3e) deleted the disk old-data on 24 December at 07:00 UTC."),
    ("gcp", GCP, "who stopped web-1?", "Asha@example.com stopped the instance web-1 on 26 December at 09:00 UTC, through the gcloud command line."),
    ("gcp", GCP, "who logged in this week?", "Sign-ins are not in the Google Cloud Admin Activity audit log, so they cannot be shown here.")])
def test_a_question_is_answered_from_the_clouds_own_log(cloud, doc, question, lead, fresh_conn, monkeypatch):
    from costlens import cloud_app
    from costlens.agent.interpreter import Vocabulary
    from costlens.agent.orchestrator import Orchestrator
    from costlens.query import azure_topology, gcp_topology
    monkeypatch.setattr(cloud_app, "enabled", lambda: True)
    monkeypatch.setattr(cloud_app, "vocabulary", lambda: Vocabulary(services=[], accounts={}, regions=[], usage_types=[], tags={}) if True else None)
    monkeypatch.setattr(azure_topology, "load", lambda: (AZURE, None))
    monkeypatch.setattr(gcp_topology, "load", lambda: (GCP, None))
    monkeypatch.setattr("costlens.agent.orchestrator.date", type("D", (date,), {"today": classmethod(lambda cls: TODAY)}))
    token = clouds.CLOUD.set(cloud)
    try:
        r = Orchestrator(fresh_conn).activity({"question": question, "save": False})
        nothing = Orchestrator(fresh_conn).activity({"question": "who deleted the load balancer?", "save": False})
    finally:
        clouds.CLOUD.reset(token)
    assert r["status"] == "ok" and r["lead"] == lead and r["talk"] is False and "read every hour" in r["coverage"] and "AWS" not in r["lead"] + r["coverage"]
    assert nothing["changes"] == [] and nothing["lead"].startswith("I found no matching change")


@pytest.mark.parametrize("cloud, doc, question, total, note", [
    ("azure", AZURE, "who created the resources in my azure subscription?", 1, "Azure's log does not tell"),  # azure and subscription name no resource: every write is listed
    ("azure", AZURE, "what changed today?", 4, "Nothing matched in the days you asked about"),  # nothing today: the 30 days the copy holds
    ("gcp", GCP, "who created the most expensive resources in google cloud", 2, None),
    ("gcp", GCP, "who created nothing-9?", 0, None)])  # a name that is in no record stays a name
def test_plain_words_are_not_taken_for_names_and_an_empty_period_is_widened(cloud, doc, question, total, note, fresh_conn, monkeypatch):
    from costlens import cloud_app
    from costlens.agent.interpreter import Vocabulary
    from costlens.agent.orchestrator import Orchestrator
    from costlens.query import azure_topology, gcp_topology
    monkeypatch.setattr(cloud_app, "enabled", lambda: True)
    monkeypatch.setattr(cloud_app, "vocabulary", lambda: Vocabulary(services=[], accounts={}, regions=[], usage_types=[], tags={}))
    monkeypatch.setattr(azure_topology, "load", lambda: (AZURE, None))
    monkeypatch.setattr(gcp_topology, "load", lambda: (GCP, None))
    monkeypatch.setattr("costlens.agent.orchestrator.date", type("D", (date,), {"today": classmethod(lambda cls: TODAY)}))
    token = clouds.CLOUD.set(cloud)
    try:
        r = Orchestrator(fresh_conn).activity({"question": question, "save": False})
    finally:
        clouds.CLOUD.reset(token)
    assert r["total"] == total and (note is None or any(n.startswith(note) for n in r["notes"]))


@pytest.mark.parametrize("question", ["resources created by whom", "tell me the creator of the storage account", "which resources were created by monika", "show created by for all resources"])
def test_more_ways_to_ask_who_made_something(question):
    from costlens.agent import audit as reader
    from costlens.agent.interpreter import Vocabulary
    assert reader.read(question, Vocabulary(services=[], accounts={}, regions=[], usage_types=[], tags={}), TODAY, {})["filters"]["kind"] == "created"
    assert reader.read("what is the cost of resources created by team web", Vocabulary(services=[], accounts={}, regions=[], usage_types=[], tags={}), TODAY, {}) is None  # a cost question stays one


def test_the_google_audit_log_is_read_with_one_filter_and_keeps_no_request():
    from costlens.ingest import gcp_resources

    class Google:
        def __init__(self):
            self.asked = []

        def call(self, url, body):
            self.asked.append((url, dict(body)))
            if "pageToken" in body:
                return {"entries": []}
            entry = lambda method, **more: {"insertId": method, "timestamp": "2026-12-26T09:00:00.123Z", "resource": {"labels": {"zone": "asia-south1-a"}},  # noqa: E731
                                            "protoPayload": {"methodName": method, "serviceName": more.pop("service", "compute.googleapis.com"), "resourceName": "projects/p/zones/z/instances/web-1",
                                                             "authenticationInfo": {"principalEmail": "asha@example.com"}, "requestMetadata": {"callerSuppliedUserAgent": "gcloud", "callerIp": "1.2.3.4"},
                                                             "request": {"secret": "x"}}, **more}
            return {"nextPageToken": "next", "entries": [entry("v1.compute.instances.insert", operation={"first": True}), entry("v1.compute.instances.insert", operation={"last": True}),
                                                       entry("io.k8s.core.v1.pods.create", service="k8s.io")]}
    google = Google()
    found = gcp_resources.activity(google, "p", datetime(2026, 12, 27, tzinfo=timezone.utc))
    assert found == [{"id": "v1.compute.instances.insert", "time": "2026-12-26T09:00:00", "operation": "v1.compute.instances.insert", "service": "compute.googleapis.com", "resource": "projects/p/zones/z/instances/web-1",
                      "caller": "asha@example.com", "agent": "gcloud", "location": "asia-south1-a", "failed": ""}]
    url, body = google.asked[0]
    assert url == "https://logging.googleapis.com/v2/entries:list" and body["resourceNames"] == ["projects/p"]
    assert body["filter"] == 'logName="projects/p/logs/cloudaudit.googleapis.com%2Factivity" AND timestamp>="2026-11-27T00:00:00Z" AND NOT protoPayload.serviceName="k8s.io"' and len(google.asked) == 2
