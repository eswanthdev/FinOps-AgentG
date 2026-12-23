"""Optimize for Azure: reading Azure Advisor, and the report beside the Azure cost export. All data here is made up."""
import json
import urllib.error
from datetime import date, datetime, timezone
from types import SimpleNamespace

import pytest

from costlens.ingest import azure_advisor as aa
from costlens.query import azure_optimize as ao
from costlens.query import optimize_lake

SUB = "a54bc50d-aed4-4161-811c-f62db29603ad"
OTHER = "11111111-2222-3333-4444-555555555555"
TODAY = date(2026, 12, 21)
VM = f"/subscriptions/{SUB}/resourceGroups/costlens/providers/Microsoft.Compute/virtualMachines/web-1"
DISK = f"/subscriptions/{SUB}/resourceGroups/costlens/providers/Microsoft.Compute/disks/old-disk"
SECRET = {"tenant_id": "b6ad3b74-02d8-4bab-a4fb-1b6607a159b9", "client_id": "app", "client_secret": "not-a-real-secret"}


def advisor_item(name, resource, solution, savings=None, currency="INR", category="Cost", impacted="Microsoft.Compute/virtualMachines", **ext):
    extended = {k: v for k, v in {"savingsAmount": savings, "savingsCurrency": currency, **ext}.items() if v is not None}
    return {"id": resource + "/providers/Microsoft.Advisor/recommendations/" + name, "name": name, "type": "Microsoft.Advisor/recommendations",
            "properties": {"category": category, "impact": "High", "impactedField": impacted, "impactedValue": resource.rsplit("/", 1)[-1],
                           "lastUpdated": "2026-12-20T05:00:00Z", "recommendationTypeId": "e10b1381-5f0a-47ff-8c7b-37bd13d7c974",
                           "shortDescription": {"problem": "Low use of " + resource.rsplit("/", 1)[-1], "solution": solution},
                           "extendedProperties": extended, "resourceMetadata": {"resourceId": resource},
                           "learnMoreLink": "https://aka.ms/aa_lowusagerec", "potentialBenefits": "Save money"}}


# ------------------------------------------------------------------ reading Advisor
class FakeArmHttp:
    """Answers sign-in, the subscription list and each subscription's recommendations, page by page."""

    def __init__(self, pages, fail=None):
        self.pages, self.fail, self.calls = pages, fail or {}, []

    def __call__(self, url, data=None, headers=None, timeout=60):
        self.calls.append(url)
        if url.startswith("https://login.microsoftonline.com/"):
            assert b"management.azure.com" in data
            return json.dumps({"access_token": "t"}).encode()
        assert headers["Authorization"] == "Bearer t"
        for part, code in self.fail.items():
            if part in url:
                raise urllib.error.HTTPError(url, code, "denied", {}, None)
        for part, body in self.pages.items():
            if part in url:
                return json.dumps(body).encode()
        raise AssertionError("unexpected URL " + url)


def test_advisor_is_read_for_every_subscription_and_only_cost_fields_are_kept():
    http = FakeArmHttp({
        "/subscriptions?api-version": {"value": [{"subscriptionId": SUB.upper(), "displayName": "Sponsorship", "state": "Enabled"},
                                                 {"subscriptionId": OTHER, "displayName": "Old", "state": "Disabled"}]},
        "skiptoken=2": {"value": [advisor_item("00000000-0000-0000-0000-000000000002", DISK, "Delete unattached disk", "50.5", impacted="Microsoft.Compute/disks")]},
        f"/subscriptions/{SUB}/providers/Microsoft.Advisor": {
            "value": [advisor_item("00000000-0000-0000-0000-000000000001", VM, "Right-size or shut down underused virtual machines", "1234.5678",
                                   currentSku="Standard_D4s_v5", targetSku="Standard_D2s_v5", MaxCpuP95="3.1", secretish="x"),
                      advisor_item("00000000-0000-0000-0000-000000000009", VM, "Enable backup", category="HighAvailability")],
            "nextLink": f"https://management.azure.com/subscriptions/{SUB}/providers/Microsoft.Advisor/recommendations?skiptoken=2"}})
    doc = aa.collect(aa.Arm(SECRET, http), datetime(2026, 12, 21, 1, 2, 3, tzinfo=timezone.utc))
    assert doc["subscriptions"] == [{"id": SUB, "name": "Sponsorship"}] and doc["errors"] == []  # a disabled subscription is not read
    assert "%24filter=Category+eq+%27Cost%27" in http.calls[2] and doc["read_at"] == "2026-12-21T01:02:03+00:00"
    vm, disk = sorted(doc["recommendations"], key=lambda r: r["name"])
    assert (vm["savings"], vm["currency"], vm["current"], vm["target"], vm["impact"]) == ("1234.5678", "INR", "Standard_D4s_v5", "Standard_D2s_v5", "High")
    assert vm["details"] == {"MaxCpuP95": "3.1", "currentSku": "Standard_D4s_v5", "targetSku": "Standard_D2s_v5"}  # nothing outside the fixed list
    assert vm["resource_type"] == "microsoft.compute/virtualmachines" and vm["link"] == "https://aka.ms/aa_lowusagerec" and vm["updated"] == "2026-12-20"
    assert disk["savings"] == "50.5000" and disk["resource_name"] == "old-disk"


def test_one_unreadable_subscription_is_noted_and_the_others_are_read():
    http = FakeArmHttp({"/subscriptions?api-version": {"value": [{"subscriptionId": SUB}, {"subscriptionId": OTHER}]},
                        f"/subscriptions/{SUB}/providers": {"value": [advisor_item("00000000-0000-0000-0000-000000000001", VM, "Right-size", "10")]}},
                       fail={f"/subscriptions/{OTHER}/providers": 403})
    doc = aa.collect(aa.Arm(SECRET, http))
    assert len(doc["recommendations"]) == 1
    assert doc["errors"] == [f"Advisor recommendations of subscription {OTHER} could not be read: HTTP 403 (the CostLens reader identity needs the Reader role on the subscription)"]


def test_paging_stays_inside_resource_manager_and_sign_in_failures_say_nothing_else():
    http = FakeArmHttp({"/subscriptions?api-version": {"value": [], "nextLink": "https://example.com/steal"}})
    with pytest.raises(aa.AdvisorError, match="outside Resource Manager"):
        aa.subscriptions(aa.Arm(SECRET, http))

    def refuse(url, data=None, headers=None, timeout=60):
        raise urllib.error.HTTPError(url, 401, "client secret not-a-real-secret is wrong", {}, None)
    with pytest.raises(aa.AdvisorError) as caught:
        aa.subscriptions(aa.Arm(SECRET, refuse))
    assert str(caught.value) == "Azure sign-in failed for the CostLens reader identity" and "not-a-real-secret" not in str(caught.value)
    with pytest.raises(aa.AdvisorError):
        aa.Arm({**SECRET, "tenant_id": "x"})


def test_links_outside_microsoft_documentation_are_dropped():
    assert aa._link("https://learn.microsoft.com/azure/advisor/x") and aa._link("https://aka.ms/x")
    assert aa._link("http://aka.ms/x") is None and aa._link("https://evil.example/aka.ms") is None and aa._link(None) is None


def test_the_jobs_function_reads_advisor_after_the_cost_copy_and_either_can_fail(monkeypatch, tmp_path):
    from costlens import jobs
    from costlens.ingest import azure_export
    order = []
    monkeypatch.setattr(azure_export, "enabled", lambda: True)
    monkeypatch.setattr(azure_export, "run", lambda: order.append("azure") or {"months": 0})

    def advisor():
        order.append("advisor")
        raise aa.AdvisorError("the CostLens reader identity sees no subscription; give it the Reader role on the subscription")
    monkeypatch.setattr(aa, "run", advisor)
    monkeypatch.setattr("costlens.lake.refresh", lambda: {"tables": [], "accounts": [], "tag_keys": []})
    monkeypatch.setattr("costlens.workflow.cli.run", lambda *a, **k: {})
    monkeypatch.setenv("COSTLENS_WORKER_CONFIG", "{}")
    result = jobs.run(str(tmp_path / "x.sqlite"))
    assert order == ["azure", "advisor"] and "azure" in result["done"]
    assert result["failed"]["azure_advisor"].startswith("AdvisorError: the CostLens reader identity sees no subscription")


# ------------------------------------------------------------------ the report
class FakeBackend:
    """The Azure backend's scope and three kinds of query, answered by what they ask for."""
    source = "azure"

    def __init__(self, services=None, resources=None, through="2026-12-20"):
        self.scope = SimpleNamespace(accounts=(SUB,), account_names={SUB: "Sponsorship"}, reference_date=TODAY.isoformat(), workspace_id="w")
        self.currency, self.other_currencies, self.sql = "INR", [], []
        self.through = through
        self.service_rows = services if services is not None else [
            ("Virtual Machines", "4000000000000", "3", "1"), ("Storage", "900000000000", "5", "1"), ("Bandwidth", "1000000", "1", "1"),
            ("Log Analytics", "250000000000", "1", "1")]
        self.resource_rows = resources if resources is not None else [(VM.lower(), "Virtual Machines", "3000000000000"), (VM.lower(), "Bandwidth", "5000000000"),
                                                                      (DISK.lower(), "Storage", "400000000000")]

    @staticmethod
    def _table(source):
        assert source == "azure"
        return '"costlens"."azure_cost"'

    @staticmethod
    def _nanos(column):
        return f"nanos({column})"

    def _execute(self, source, sql, parameters):
        assert source == "azure" and "'INR'" in parameters and f"'{SUB}'" in parameters  # every query is scoped and in one currency
        self.sql.append(sql)
        if "AS through" in sql:
            return [{"through": self.through}], {}
        if "AS rid" in sql:
            wanted = {p.strip("'") for p in parameters}
            return [{"rid": r, "service": s, "n": n} for r, s, n in self.resource_rows if r in wanted], {}
        return [{"service": s, "n": n, "resources": r, "subs": u} for s, n, r, u in self.service_rows], {}


def advisor_doc(*items, errors=()):
    return {"version": 1, "read_at": "2026-12-21T01:00:00+00:00", "subscriptions": [{"id": SUB, "name": "Sponsorship"}], "errors": list(errors),
            "recommendations": [aa.normalise(i, SUB if f"/subscriptions/{SUB}/" in i["id"] else OTHER) for i in items]}


def sample_report():
    doc = advisor_doc(
        advisor_item("00000000-0000-0000-0000-000000000001", VM, "Right-size or shut down underused virtual machines", "1200", currentSku="Standard_D4s_v5", targetSku="Standard_D2s_v5"),
        advisor_item("00000000-0000-0000-0000-000000000002", VM, "Shut down the virtual machine", "2500"),
        advisor_item("00000000-0000-0000-0000-000000000003", DISK, "Delete unattached disk", "300", impacted="Microsoft.Compute/disks"),
        advisor_item("00000000-0000-0000-0000-000000000004", DISK, "Use Standard SSD", "12", currency="USD", impacted="Microsoft.Compute/disks"),
        advisor_item("00000000-0000-0000-0000-000000000005", f"/subscriptions/{SUB}", "Buy virtual machine reserved instances to save money over pay-as-you-go costs",
                     "800", impacted="Microsoft.Subscriptions/subscriptions", reservedResourceType="VirtualMachines", term="P1Y"),
        advisor_item("00000000-0000-0000-0000-000000000006", f"/subscriptions/{SUB}", "Consider a compute savings plan", "650",
                     impacted="Microsoft.Subscriptions/subscriptions", term="P3Y"),
        advisor_item("00000000-0000-0000-0000-000000000007", f"/subscriptions/{OTHER}/resourceGroups/x/providers/Microsoft.Compute/virtualMachines/y", "Right-size", "99"))
    return FakeBackend(), ao.Report(FakeBackend(), doc).build()


def test_each_resource_counts_once_and_commitments_and_other_currencies_are_never_added():
    _, report = sample_report()
    assert report["state"] == "ok" and report["cloud"] == "azure" and report["currency"] == "INR" and report["version"] == 2
    assert report["window"] == {"start": "2026-11-21", "end": "2026-12-20"}
    recs = {r["id"][-1]: r for r in report["recommendations"]}
    assert set(recs) == set("123456")  # the other subscription has no cost here
    assert [recs[k]["counted"] for k in "123456"] == [False, True, True, False, False, False]
    assert recs["4"]["monthly_savings_usd"] is None and "12.00 USD a month. The bill is in INR, so it is not counted" in recs["4"]["savings_note"]
    assert recs["5"]["kind"] == recs["6"]["kind"] == "commitment" and recs["5"]["service"] == "virtual_machines" and recs["6"]["service"] == "savings_plan_compute"
    assert recs["1"]["current_monthly_cost_usd"] == 3005.0 and recs["1"]["recommended"] == "Standard_D2s_v5" and recs["5"]["recommended"] == "Term P1Y"
    assert recs["1"]["account"] == "Sponsorship" and recs["1"]["resource_id"] == "web-1" and recs["1"]["source_type"] == "azure_native"
    assert report["totals"]["potential_monthly_savings_usd"] == 2800.0 and report["totals"]["recommendation_count"] == 6
    assert report["totals"]["commitments"] == {"best_single_savings_plan_usd": 650.0, "reservations_usd": 800.0}
    assert "1 Advisor recommendations are for subscriptions without cost in this workspace and are left out." in report["notes"]


def test_services_are_placed_in_the_same_sections_as_aws_and_tiny_costs_are_left_out():
    _, report = sample_report()
    rows = {r["key"]: r for r in report["services"]}
    assert "bandwidth" not in rows  # a hundredth of a paisa, and nothing to recommend
    assert (rows["virtual_machines"]["section"], rows["storage"]["section"], rows["log_analytics"]["section"]) == ("compute", "storage", "monitoring")
    assert rows["virtual_machines"]["monthly_cost_usd"] == 4000.0 and rows["virtual_machines"]["has_logic"] and rows["storage"]["has_logic"]
    assert rows["savings_plan_compute"]["monthly_cost_usd"] is None and rows["savings_plan_compute"]["section"] == "compute"
    assert ao.section_of("Azure Database for PostgreSQL") == "databases" and ao.section_of("Azure OpenAI") == "ai" and ao.section_of("Key Vault") == "security"
    assert ao.section_of("Container Registry") == "storage" and ao.section_of("Azure Front Door Service") == "network" and ao.section_of("Logic Apps") == "other"
    overview = optimize_lake.view(report, "overview")
    assert overview["cloud"] == "azure" and overview["currency"] == "INR"
    compute = next(s for s in overview["sections"] if s["id"] == "compute")
    assert compute["potential_monthly_savings_usd"] == 2500.0 and [s["key"] for s in compute["services"]] == ["virtual_machines", "savings_plan_compute"]
    assert [r["id"][-1] for r in overview["top_recommendations"]] == ["2", "3"]
    storage = optimize_lake.view(report, "section:storage")
    assert [r["id"][-1] for r in storage["recommendations"]] == ["3", "4"]
    service = optimize_lake.view(report, "service:virtual_machines")
    assert service["service"]["recommendation_count"] == 3 and service["rules_evaluated"] == []


def test_without_advisor_or_cost_the_report_says_why():
    report = ao.Report(FakeBackend(), None, "Azure Advisor has not been read yet. The jobs function reads it every hour.").build()
    assert report["state"] == "ok" and report["recommendations"] == [] and report["totals"]["commitments"] is None
    assert report["notes"] == ["Azure Advisor has not been read yet. The jobs function reads it every hour."]
    assert ao.Report(FakeBackend(through=None), None).build() == {"state": "no_data", "reason": "No Azure cost in the last 60 days."}
    errors = ao.Report(FakeBackend(), advisor_doc(errors=["Advisor recommendations of subscription x could not be read: HTTP 403"])).build()
    assert errors["notes"] == ["Advisor recommendations of subscription x could not be read: HTTP 403"]


def test_advisor_file_is_read_from_the_lake_bucket_of_this_installation(monkeypatch):
    monkeypatch.setenv("COSTLENS_LAKE", "costlens-lake")
    monkeypatch.setenv("COSTLENS_ACCOUNT", "123456789012")
    ao._DOC.clear()

    class S3:
        def get_object(self, Bucket, Key, ExpectedBucketOwner):
            assert (Bucket, Key, ExpectedBucketOwner) == ("costlens-lake-azure-123456789012", "azure/advisor/recommendations.json", "123456789012")
            error = Exception("missing")
            error.response = {"Error": {"Code": "NoSuchKey"}}
            raise error
    assert ao.load(S3()) == (None, "Azure Advisor has not been read yet. The jobs function reads it every hour.")
    ao._DOC.clear()
    monkeypatch.setenv("COSTLENS_LAKE", "../x")
    assert ao.load(S3())[0] is None and ao.bucket() is None
    ao._DOC.clear()


def test_the_azure_workspace_gets_optimize_views_and_not_the_aws_modules(monkeypatch):
    from costlens.agent.cloud_tools import dispatch
    backend, report = sample_report()
    backend.scope.workspace_id = "w"
    monkeypatch.setattr(ao, "report", lambda b: report)
    result = dispatch(backend, "dashboard_optimization", {"view": "section:compute"})
    assert result["status"] == "ok" and result["summary"]["section"]["id"] == "compute" and result["summary"]["currency"] == "INR"
    for view in ("actions", "commitments", "governance"):
        with pytest.raises(PermissionError, match="not available for Azure"):
            dispatch(backend, "dashboard_optimization", {"view": view})
    monkeypatch.setattr(ao, "report", lambda b: {"state": "no_data", "reason": "No Azure cost in the last 60 days."})
    assert dispatch(backend, "dashboard_optimization", {"view": "overview"}) == {"status": "unavailable", "reason": "No Azure cost in the last 60 days."}


def test_the_jobs_role_may_write_only_advisors_one_file():
    import pathlib
    text = (pathlib.Path(__file__).resolve().parents[2] / "infrastructure/us-east-1/costlens-app.yaml").read_text()
    policy = text.split("  AzureCopy:")[1].split("  ScheduleRole:")[0]
    assert "/azure/advisor/recommendations.json" in policy and "/azure/advisor/*" not in policy and policy.count("s3:PutObject") == 1


# ------------------------------------------------------------------ CostLens's own checks on the Azure resource list
from costlens.ingest import azure_resources as ar  # noqa: E402

RG = f"/subscriptions/{SUB}/resourcegroups/app/providers"
IDS = {k: f"{RG}/{v}" for k, v in {
    "disk": "microsoft.compute/disks/spare", "ip": "microsoft.network/publicipaddresses/old-ip", "stopped": "microsoft.compute/virtualmachines/halted",
    "dealloc": "microsoft.compute/virtualmachines/parked", "parked_disk": "microsoft.compute/disks/parked-os", "snap": "microsoft.compute/snapshots/2025-backup",
    "new_snap": "microsoft.compute/snapshots/fresh", "plan": "microsoft.web/serverfarms/empty", "plan2": "microsoft.web/serverfarms/sleepy",
    "site": "microsoft.web/sites/sleepy-app", "lb": "microsoft.network/loadbalancers/lonely", "free_ip": "microsoft.network/publicipaddresses/free",
    "busy": "microsoft.compute/virtualmachines/busy"}.items()}


def res(key, facts, refs=()):
    rid = IDS[key]
    return {"id": rid, "name": rid.rsplit("/", 1)[-1], "type": "/".join(rid.split("/")[6:8]), "group": "app", "location": "centralindia",
            "subscription": SUB, "refs": list(refs), "facts": facts}


INVENTORY = {"read_at": "2026-12-21T09:00:00+00:00", "resources": [
    res("disk", {"state": "Unattached", "size_gb": 128, "sku": "Premium_LRS"}), res("ip", {"attached": False}), res("free_ip", {"attached": False}),
    res("stopped", {"power": "stopped"}), res("dealloc", {"power": "deallocated"}, [IDS["parked_disk"]]), res("parked_disk", {"state": "Reserved"}),
    res("snap", {"created": "2025-06-01"}), res("new_snap", {"created": "2026-12-01"}), res("plan", {"sites": 0, "sku": "P1v3"}),
    res("plan2", {"sites": 1}), res("site", {"state": "Stopped"}, [IDS["plan2"]]), res("lb", {"backends": 0, "sku": "Standard"}),
    res("busy", {"power": "running"})]}


def checks_report(inventory=INVENTORY):
    costs = [(IDS[k], s, n) for k, s, n in [("disk", "Storage", "900000000000"), ("ip", "Virtual Network", "300000000000"), ("stopped", "Virtual Machines", "5000000000000"),
                                            ("parked_disk", "Storage", "700000000000"), ("snap", "Storage", "200000000000"), ("new_snap", "Storage", "50000000000"),
                                            ("plan", "Azure App Service", "8000000000000"), ("plan2", "Azure App Service", "4000000000000"),
                                            ("lb", "Load Balancer", "1500000000000"), ("busy", "Virtual Machines", "9000000000000")]]
    backend = FakeBackend(resources=costs + [(DISK.lower(), "Storage", "400000000000")])
    doc = advisor_doc(advisor_item("00000000-0000-0000-0000-000000000003", IDS["disk"], "Delete unattached disk", "500", impacted="Microsoft.Compute/disks"))
    return ao.Report(backend, doc, inventory=inventory).build()


def test_costlens_checks_find_idle_azure_resources_and_save_their_own_cost():
    report = checks_report()
    ours = {r["rule_id"]: r for r in report["recommendations"] if r["source_type"] == "costlens_rule"}
    assert set(ours) == {"az-disk-unattached", "az-ip-unattached", "az-vm-stopped", "az-vm-deallocated-disks", "az-snapshot-old", "az-plan-empty", "az-plan-stopped", "az-lb-empty"}
    assert ours["az-vm-stopped"]["monthly_savings_usd"] == 5000.0 and ours["az-vm-stopped"]["service"] == "virtual_machines"
    assert ours["az-vm-deallocated-disks"]["monthly_savings_usd"] == 700.0 and ours["az-vm-deallocated-disks"]["service"] == "storage"  # the disks, not the machine
    assert ours["az-plan-stopped"]["logic"].startswith("1 app on the plan, all stopped: sleepy-app.") and ours["az-plan-empty"]["confidence"] == "high"
    assert ours["az-snapshot-old"]["resource_id"] == "2025-backup" and ours["az-lb-empty"]["section"] == "network"
    assert all(r["account"] == "Sponsorship" and r["evidence_source"] == ["Azure Resource Graph", "Azure cost export"] for r in ours.values())
    # the free address costs nothing, the fresh snapshot is young, the running machine is busy: no recommendation
    assert not {r["resource_arn"] for r in ours.values()} & {IDS["free_ip"], IDS["new_snap"], IDS["busy"]}
    # Advisor and CostLens both name the disk: it counts once, with the larger saving (CostLens's 900 over Advisor's 500)
    disk = [r for r in report["recommendations"] if r["resource_key"] == IDS["disk"]]
    assert sorted((r["source_type"], r["counted"]) for r in disk) == [("azure_native", False), ("costlens_rule", True)]
    assert report["totals"]["costlens_rules"] == 8 and report["totals"]["azure_advisor"] == 1
    assert report["totals"]["potential_monthly_savings_usd"] == 900 + 300 + 5000 + 700 + 200 + 8000 + 4000 + 1500
    rows = {r["key"]: r for r in report["services"]}
    assert rows["virtual_machines"]["checked_by"] == ["Azure Advisor", "CostLens"] and rows["log_analytics"]["checked_by"] == ["Azure Advisor"]
    assert report["sources"]["azure_resources"] == "2026-12-21" and len(report["checks"]) == len(ao.RULES)
    service = optimize_lake.view(report, "service:virtual_machines")
    assert {r["rule_id"] for r in service["recommendations"] if r.get("rule_id")} == {"az-vm-stopped"}


def test_a_deallocated_machine_that_ran_this_month_is_left_alone_and_a_missing_list_is_noted():
    ran = {**INVENTORY, "resources": [res("dealloc", {"power": "deallocated"}, [IDS["parked_disk"]]), res("parked_disk", {"state": "Reserved"})]}
    backend = FakeBackend(resources=[(IDS["dealloc"], "Virtual Machines", "100000000000"), (IDS["parked_disk"], "Storage", "700000000000")])
    assert ao.Report(backend, None, inventory=ran).build()["recommendations"] == []
    report = ao.Report(FakeBackend(), None, "Advisor missing.", inventory=None, inventory_why="Azure resources have not been read yet.").build()
    assert "Azure resources have not been read yet. CostLens's own Azure checks wait for it." in report["notes"]


def test_only_fixed_small_facts_are_kept_from_resource_graph():
    vm = {"properties": {"extended": {"instanceView": {"powerState": {"code": "PowerState/deallocated"}}}, "osProfile": {"adminPassword": "x"}}}
    assert ar.facts(vm, "microsoft.compute/virtualmachines") == {"power": "deallocated"}
    disk = {"sku": {"name": "Premium_LRS"}, "properties": {"diskState": "Unattached", "diskSizeGB": 128, "timeCreated": "2025-01-02T03:04:05Z", "encryption": {"type": "x"}}}
    assert ar.facts(disk, "microsoft.compute/disks") == {"state": "Unattached", "size_gb": 128, "created": "2025-01-02", "sku": "Premium_LRS"}
    assert ar.facts({"properties": {"ipConfiguration": None}}, "microsoft.network/publicipaddresses") == {"attached": False}
    assert ar.facts({"properties": {"numberOfSites": 0}, "sku": {"name": "P1v3", "tier": "PremiumV3"}}, "microsoft.web/serverfarms") == {"sites": 0, "sku": "P1v3", "tier": "PremiumV3"}
    lb = {"properties": {"backendAddressPools": [{"properties": {"backendIPConfigurations": []}}, {"properties": {"loadBalancerBackendAddresses": [{"name": "a"}]}}]}}
    assert ar.facts(lb, "microsoft.network/loadbalancers") == {"backends": 1}
    assert ar.facts({"properties": {"state": "Stopped<script>"}}, "microsoft.web/sites") == {"state": "Stoppedscript"}
    assert ar.facts({"properties": {"secret": "x"}}, "microsoft.keyvault/vaults") == {} and "sku" in ar.QUERY
