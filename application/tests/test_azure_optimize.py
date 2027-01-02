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

    def __init__(self, services=None, resources=None, through="2026-12-20", meters=None, billed=None, days=None, tokens=None):
        self.tokens = tokens or []  # token lines of Azure OpenAI and Foundry resources
        self.billed, self.days = billed or [], days  # rows of the general bill checks; the days of the window that have cost
        self.scope = SimpleNamespace(accounts=(SUB,), account_names={SUB: "Sponsorship"}, reference_date=TODAY.isoformat(), workspace_id="w", max_rows=500)
        self.currency, self.other_currencies, self.sql = "INR", [], []
        self.through = through
        self.meter_rows = meters or {}  # resource -> (stored, retention, ingest, ingest_gb)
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
        if "UNNEST(ARRAY[" in sql:
            return [dict(r) for r in self.billed], {}
        if "LIKE '%token%'" in sql:
            return [dict(r) for r in self.tokens], {}
        if sql.startswith("SELECT DISTINCT substr(day"):
            return [{"d": d} for d in (self.days or [])], {}
        if "AS stored" in sql:
            wanted = {p.strip("'") for p in parameters}
            return [{"rid": r, "stored": m[0], "retention": m[1], "ingest": m[2], "ingest_gb": m[3]} for r, m in self.meter_rows.items() if r in wanted], {}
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
    policy = text.split("  AzureCopy:")[1].split("  ScheduleRole:")[0].split("  GcpCopy:")[0]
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
    assert rows["virtual_machines"]["checked_by"] == rows["log_analytics"]["checked_by"] == ["Azure Advisor", "CostLens"]
    assert report["sources"]["azure_resources"] == "2026-12-21" and len(report["checks"]) == len(ao.MEASURED | set(ao.TOKEN_RULES.values()) | set(ao.bill_checks_on()))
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
    assert ar.facts(vm, "microsoft.compute/virtualmachines") == {"power": "deallocated", "spot": False}
    disk = {"sku": {"name": "Premium_LRS"}, "properties": {"diskState": "Unattached", "diskSizeGB": 128, "timeCreated": "2025-01-02T03:04:05Z", "encryption": {"type": "x"}}}
    assert ar.facts(disk, "microsoft.compute/disks") == {"state": "Unattached", "size_gb": 128, "created": "2025-01-02", "sku": "Premium_LRS"}
    assert ar.facts({"properties": {"ipConfiguration": None}}, "microsoft.network/publicipaddresses") == {"attached": False}
    assert ar.facts({"properties": {"numberOfSites": 0}, "sku": {"name": "P1v3", "tier": "PremiumV3"}}, "microsoft.web/serverfarms") == {"sites": 0, "sku": "P1v3", "tier": "PremiumV3"}
    lb = {"properties": {"backendAddressPools": [{"properties": {"backendIPConfigurations": []}}, {"properties": {"loadBalancerBackendAddresses": [{"name": "a"}]}}]}}
    assert ar.facts(lb, "microsoft.network/loadbalancers") == {"backends": 1}
    assert ar.facts({"properties": {"state": "Stopped<script>"}}, "microsoft.web/sites") == {"state": "Stoppedscript"}
    assert ar.facts({"properties": {"secret": "x"}}, "microsoft.keyvault/vaults") == {} and "sku" in ar.QUERY


# ------------------------------------------------------------------ checks from the customer's Azure optimization sheet
SHEET = {k: f"{RG}/{v}" for k, v in {
    "win": "microsoft.compute/virtualmachines/win-app", "win_ahb": "microsoft.compute/virtualmachines/win-ahb", "devvm": "microsoft.compute/virtualmachines/dev-1",
    "devsa": "microsoft.storage/storageaccounts/devdata", "nolc": "microsoft.storage/storageaccounts/logs", "lc": "microsoft.storage/storageaccounts/kept",
    "srv": "microsoft.sql/servers/sql1", "db1": "microsoft.sql/servers/sql1/databases/a", "db2": "microsoft.sql/servers/sql1/databases/b",
    "db3": "microsoft.sql/servers/sql1/databases/c", "mi": "microsoft.sql/managedinstances/mi-dev", "cosmos": "microsoft.documentdb/databaseaccounts/cdb-dev",
    "la": "microsoft.operationalinsights/workspaces/logs-ws", "la_small": "microsoft.operationalinsights/workspaces/small-ws"}.items()}


def sheet_res(key, kind, facts, refs=()):
    rid = SHEET[key]
    return {"id": rid, "name": rid.rsplit("/", 1)[-1], "type": kind, "group": "app", "location": "centralindia", "subscription": SUB, "refs": list(refs), "facts": facts}


def sheet_report():
    db = {"vcore": True, "serverless": False, "pool": False, "license": "LicenseIncluded", "sku": "GP_Gen5_2"}
    inventory = {"read_at": "2026-12-21T09:00:00+00:00", "resources": [
        sheet_res("win", "microsoft.compute/virtualmachines", {"power": "running", "os": "Windows", "size": "Standard_D4s_v5", "spot": False}),
        sheet_res("win_ahb", "microsoft.compute/virtualmachines", {"power": "running", "os": "Windows", "license": "Windows_Server", "spot": False}),
        sheet_res("devvm", "microsoft.compute/virtualmachines", {"power": "running", "os": "Linux", "env": "nonprod", "spot": False}),
        sheet_res("devsa", "microsoft.storage/storageaccounts", {"sku": "Standard_RAGRS", "kind": "StorageV2", "env": "nonprod", "lifecycle": True}),
        sheet_res("nolc", "microsoft.storage/storageaccounts", {"sku": "Standard_LRS", "kind": "StorageV2", "lifecycle": False, "tier": "Hot"}),
        sheet_res("lc", "microsoft.storage/storageaccounts", {"sku": "Standard_LRS", "kind": "StorageV2", "lifecycle": True}),
        sheet_res("db1", "microsoft.sql/servers/databases", {**db, "env": "nonprod", "backup": "Geo"}),
        sheet_res("db2", "microsoft.sql/servers/databases", {**db, "license": "BasePrice"}),
        sheet_res("db3", "microsoft.sql/servers/databases", {**db, "license": "BasePrice"}),
        sheet_res("srv", "microsoft.sql/servers", {}),
        sheet_res("mi", "microsoft.sql/managedinstances", {"tier": "GeneralPurpose", "license": "BasePrice", "env": "nonprod"}),
        sheet_res("cosmos", "microsoft.documentdb/databaseaccounts", {"regions": 3, "env": "nonprod"}),
        sheet_res("la", "microsoft.operationalinsights/workspaces", {"retention": 90, "sku": "PerGB2018", "cap": 50}),
        sheet_res("la_small", "microsoft.operationalinsights/workspaces", {"retention": 31, "sku": "PerGB2018", "env": "nonprod"})]}
    cost = lambda key, service, rupees: (SHEET[key], service, str(rupees * 10**9))
    resources = [cost("win", "Virtual Machines", 8000), cost("win_ahb", "Virtual Machines", 6000), cost("devvm", "Virtual Machines", 1680),
                 cost("devsa", "Storage", 900), cost("nolc", "Storage", 500), cost("lc", "Storage", 400), cost("db1", "SQL Database", 3000),
                 cost("db2", "SQL Database", 3000), cost("db3", "SQL Database", 3000), cost("mi", "SQL Managed Instance", 16800),
                 cost("cosmos", "Azure Cosmos DB", 6000), cost("la", "Log Analytics", 60000), cost("la_small", "Log Analytics", 100)]
    meters = {SHEET["devsa"]: ("800000000000", "0", "0", "0"), SHEET["nolc"]: ("450000000000", "0", "0", "0"),
              SHEET["la"]: ("0", "7000000000000", "50000000000000", "4500"), SHEET["la_small"]: ("0", "0", "100000000000", "30")}
    return ao.Report(FakeBackend(resources=resources, meters=meters), None, inventory=inventory).build()


def test_the_sheets_checks_find_licences_non_production_hours_redundancy_and_log_settings():
    report = sheet_report()
    got = {(r["rule_id"], r["resource_id"]): r for r in report["recommendations"]}
    assert set(got) == {("az-vm-hybrid-benefit", "win-app"), ("az-vm-nonprod-hours", "dev-1"), ("az-storage-grs-nonprod", "devdata"),
                        ("az-storage-no-lifecycle", "logs"), ("az-sql-serverless-nonprod", "a"), ("az-sql-hybrid-benefit", "a"),
                        ("az-sql-backup-local-nonprod", "a"), ("az-sql-elastic-pool", "sql1"), ("az-sqlmi-stop-nonprod", "mi-dev"),
                        ("az-cosmos-regions-nonprod", "cdb-dev"), ("az-la-retention", "logs-ws"), ("az-la-commitment-tier", "logs-ws"),
                        ("az-la-no-cap-nonprod", "small-ws")}
    saved = {k[0]: r["monthly_savings_usd"] for k, r in got.items()}
    assert saved["az-vm-nonprod-hours"] == 1080.0                    # 108 of 168 hours of 1,680
    assert saved["az-storage-grs-nonprod"] == 400.0                  # half of its data stored cost, not of its operations
    assert saved["az-sqlmi-stop-nonprod"] == 10800.0 and saved["az-cosmos-regions-nonprod"] == 4000.0  # two of three regions
    assert saved["az-la-retention"] == 7000.0                       # its retention meter only
    assert {k for k, v in saved.items() if v is None} == {"az-vm-hybrid-benefit", "az-storage-no-lifecycle", "az-sql-serverless-nonprod", "az-sql-hybrid-benefit",
                                                         "az-sql-backup-local-nonprod", "az-sql-elastic-pool", "az-la-commitment-tier", "az-la-no-cap-nonprod"}
    assert "about 150 GB a day" in got[("az-la-commitment-tier", "logs-ws")]["logic"]
    assert got[("az-storage-no-lifecycle", "logs")]["current_monthly_cost_usd"] == 450.0  # its data stored cost
    assert got[("az-sql-elastic-pool", "sql1")]["current_monthly_cost_usd"] == 9000.0   # the three databases together
    assert all(r["learn_more"].startswith("https://learn.microsoft.com/") for r in got.values())
    # a database counts once: of its three findings, the counted one is the largest, and none has an amount, so none is counted
    a = [r for r in report["recommendations"] if r["resource_key"] == SHEET["db1"]]
    assert len(a) == 3 and not any(r["counted"] for r in a)


def test_the_resource_list_keeps_environment_tags_sql_databases_and_lifecycle_policies():
    assert ar.environment({"Environment": "UAT"}) == "nonprod" and ar.environment({"env": "Production"}) == "prod"
    assert ar.environment({"owner": "dev-team"}) is None and ar.environment({"env": "weird<>"}) is None
    db = {"sku": {"name": "GP_S_Gen5_2", "tier": "GeneralPurpose"}, "kind": "v12.0,user,vcore,serverless", "tags": {"env": "dev"},
          "properties": {"licenseType": "LicenseIncluded", "requestedBackupStorageRedundancy": "Geo", "elasticPoolId": None}}
    assert ar.facts(db, "microsoft.sql/servers/databases") == {"sku": "GP_S_Gen5_2", "tier": "GeneralPurpose", "license": "LicenseIncluded", "pool": False,
                                                               "serverless": True, "vcore": True, "backup": "Geo", "env": "nonprod"}
    ws = {"properties": {"retentionInDays": 90, "sku": {"name": "PerGB2018"}, "workspaceCapping": {"dailyQuotaGb": -1}}}
    assert ar.facts(ws, "microsoft.operationalinsights/workspaces") == {"retention": 90, "sku": "PerGB2018"}

    class Arm:
        def __init__(self):
            self.urls = []

        def post(self, url, body, what):
            return {"data": [
                {"id": f"/subscriptions/{SUB}/resourceGroups/app/providers/Microsoft.Sql/servers/s1/databases/db1", "name": "db1", "type": "Microsoft.Sql/servers/databases",
                 "resourceGroup": "app", "location": "centralindia", "subscriptionId": SUB, "sku": {"name": "GP_Gen5_2"}, "properties": {}},
                {"id": f"/subscriptions/{SUB}/resourceGroups/app/providers/Microsoft.Sql/servers/s1/databases/master", "name": "master",
                 "type": "Microsoft.Sql/servers/databases", "subscriptionId": SUB, "properties": {}},
                {"id": f"/subscriptions/{SUB}/resourceGroups/app/providers/Microsoft.Storage/storageAccounts/a1", "name": "a1", "type": "Microsoft.Storage/storageAccounts",
                 "subscriptionId": SUB, "kind": "StorageV2", "sku": {"name": "Standard_LRS"}, "properties": {}},
                {"id": f"/subscriptions/{SUB}/resourceGroups/app/providers/Microsoft.Storage/storageAccounts/a2", "name": "a2", "type": "Microsoft.Storage/storageAccounts",
                 "subscriptionId": SUB, "kind": "StorageV2", "properties": {}}]}

        def get(self, url, what):
            self.urls.append(url)
            return {"properties": {"policy": {"rules": [{"name": "cool"}]}}} if "/a1/" in url else None
    arm = Arm()
    doc = ar.collect(arm, [{"id": SUB, "name": "Sponsorship"}], datetime(2026, 12, 21, tzinfo=timezone.utc))
    by = {r["name"]: r for r in doc["resources"]}
    assert set(by) == {"db1", "a1", "a2"} and by["db1"]["id"].endswith("/servers/s1/databases/db1")  # master is free and left out
    assert doc["complete"] is True  # one page, read in full: a resource missing from it is gone
    assert by["a1"]["facts"]["lifecycle"] is True and by["a2"]["facts"]["lifecycle"] is False
    policies = [u for u in arm.urls if "managementPolicies/default" in u]
    assert len(policies) == 2 and all(u.startswith("https://management.azure.com/subscriptions/") for u in arm.urls)


def test_each_sheet_finding_opens_the_decision_that_fits_it():
    from costlens.workflow import decisions
    chosen = {r["rule_id"]: decisions.options(r)["recommended_choice"] for r in sheet_report()["recommendations"]}
    assert chosen == {"az-vm-hybrid-benefit": "hybrid_benefit", "az-vm-nonprod-hours": "auto_shutdown", "az-storage-grs-nonprod": "redundancy",
                      "az-storage-no-lifecycle": "lifecycle", "az-sql-serverless-nonprod": "serverless", "az-sql-hybrid-benefit": "hybrid_benefit",
                      "az-sql-backup-local-nonprod": "backup_local", "az-sqlmi-stop-nonprod": "stop_schedule", "az-sql-elastic-pool": "elastic_pool",
                      "az-cosmos-regions-nonprod": "recommended", "az-la-retention": "recommended", "az-la-commitment-tier": "recommended",
                      "az-la-no-cap-nonprod": "recommended"}


# ------------------------------------------------------------------ checks that read Azure Monitor's figures
def days(n, average=None, busiest=None, total=None):
    return [[f"2026-12-{d:02d}", average, busiest, total] for d in range(22 - n, 22)]


def measured_report():
    M = {k: f"{RG}/{v}" for k, v in {
        "big": "microsoft.web/serverfarms/big-plan", "big_app": "microsoft.web/sites/big-app", "busy": "microsoft.web/serverfarms/busy-plan",
        "busy_app": "microsoft.web/sites/busy-app", "wide": "microsoft.web/serverfarms/wide-plan", "wide_app": "microsoft.web/sites/wide-app",
        "idle_vm": "microsoft.compute/virtualmachines/idle", "acr": "microsoft.containerregistry/registries/oldimages",
        "acr_used": "microsoft.containerregistry/registries/builds", "sql": "microsoft.sql/servers/s9/databases/quiet",
        "cosmos": "microsoft.documentdb/databaseaccounts/roomy", "young": "microsoft.web/serverfarms/new-plan", "young_app": "microsoft.web/sites/new-app"}.items()}
    one = lambda key, kind, facts, metrics, refs=(): {"id": M[key], "name": M[key].rsplit("/", 1)[-1], "type": kind, "group": "app", "location": "centralindia",  # noqa: E731
                                                      "subscription": SUB, "refs": list(refs), "facts": facts, "metrics": metrics}
    plan = "microsoft.web/serverfarms"
    cpu = lambda avg, top, n=30: {"CpuPercentage": {"unit": "Percent", "days": days(n, avg, top)}, "MemoryPercentage": {"unit": "Percent", "days": days(n, 30.0, 40.0)}}  # noqa: E731
    inventory = {"read_at": "2026-12-21T09:00:00+00:00", "resources": [
        one("big", plan, {"sites": 1, "sku": "P2v3"}, cpu(4.0, 25.0)), one("big_app", "microsoft.web/sites", {"state": "Running"}, {}, [M["big"]]),
        one("busy", plan, {"sites": 1, "sku": "P1v3"}, cpu(3.9, 53.0)), one("busy_app", "microsoft.web/sites", {"state": "Running"}, {}, [M["busy"]]),
        one("wide", plan, {"sites": 1, "sku": "P0v3", "workers": 3}, cpu(12.0, 45.0)), one("wide_app", "microsoft.web/sites", {"state": "Running"}, {}, [M["wide"]]),
        one("young", plan, {"sites": 1, "sku": "P2v3"}, cpu(1.0, 5.0, n=7)), one("young_app", "microsoft.web/sites", {"state": "Running"}, {}, [M["young"]]),
        one("idle_vm", "microsoft.compute/virtualmachines", {"power": "running"}, {"Percentage CPU": {"unit": "Percent", "days": days(30, 1.2, 9.0)}}),
        one("acr", "microsoft.containerregistry/registries", {}, {"TotalPullCount": {"unit": "Count", "days": days(31, 0.0, 0.0, 0.0)},
                                                                  "TotalPushCount": {"unit": "Count", "days": days(31, 0.0, 0.0, 0.0)}}),
        one("acr_used", "microsoft.containerregistry/registries", {}, {"TotalPullCount": {"unit": "Count", "days": days(31, 1.0, 3.0, 40.0)}}),
        one("sql", "microsoft.sql/servers/databases", {"vcore": True, "serverless": False}, {"cpu_percent": {"unit": "Percent", "days": days(30, 2.0, 11.0)}}),
        one("cosmos", "microsoft.documentdb/databaseaccounts", {"serverless": False}, {"NormalizedRUConsumption": {"unit": "Percent", "days": days(30, 4.0, 18.0)}})]}
    cost = lambda key, service, rupees: (M[key], service, str(rupees * 10**9))  # noqa: E731
    resources = [cost("big", "Azure App Service", 12000), cost("busy", "Azure App Service", 6000), cost("wide", "Azure App Service", 9000),
                 cost("young", "Azure App Service", 12000), cost("idle_vm", "Virtual Machines", 7000), cost("acr", "Container Registry", 285),
                 cost("acr_used", "Container Registry", 285), cost("sql", "SQL Database", 4000), cost("cosmos", "Azure Cosmos DB", 5000)]
    return M, ao.Report(FakeBackend(resources=resources), None, inventory=inventory).build()


def test_checks_read_azure_monitor_and_count_only_well_measured_figures():
    M, report = measured_report()
    got = {r["rule_id"]: r for r in report["recommendations"]}
    assert {(k, r["resource_id"]) for k, r in got.items()} == {("az-plan-underused", "big-plan"), ("az-plan-scale-in", "wide-plan"), ("az-vm-underused", "idle"),
                                                              ("az-registry-unused", "oldimages"), ("az-sql-underused", "quiet"), ("az-cosmos-ru-low", "roomy")}
    assert got["az-plan-underused"]["monthly_savings_usd"] == 6000.0 and "processor 4.0% on average and 25.0% at the busiest minute" in got["az-plan-underused"]["logic"]
    assert got["az-plan-scale-in"]["monthly_savings_usd"] == 3000.0  # one of three instances
    assert got["az-vm-underused"]["monthly_savings_usd"] == 3500.0 and got["az-sql-underused"]["monthly_savings_usd"] == 2000.0
    assert got["az-registry-unused"]["monthly_savings_usd"] == 285.0 and "31 days measured" in got["az-registry-unused"]["logic"]
    assert got["az-cosmos-ru-low"]["monthly_savings_usd"] is None and "18.0%" in got["az-cosmos-ru-low"]["savings_note"]
    # busy-plan peaks at 53%, P0v3 has no smaller size, new-plan has only 7 days of figures, builds is pulled from: no finding
    assert not {"busy-plan", "new-plan", "builds"} & {r["resource_id"] for r in report["recommendations"]}
    assert ao.SMALLER.match("P1v3") and ao.SMALLER.match("B2") and not ao.SMALLER.match("P0v3") and not ao.SMALLER.match("B1") and not ao.SMALLER.match("P1v2")


# ------------------------------------------------------------------ is it safe to do: Azure's own records
from costlens.query import azure_safety, safety  # noqa: E402

PLAN2, APP2 = f"{RG}/microsoft.web/serverfarms/p", f"{RG}/microsoft.web/sites/a"


def safe_doc(app_state="Stopped", requests=0.0, stop_day=None, disk_state="Unattached"):
    events = [{"time": f"{stop_day}T12:25:00", "resource": APP2, "operation": "Microsoft.Web/sites/stop/action", "kind": "action", "caller": "amrutha@example.com"}] if stop_day else []
    return {"read_at": "2026-12-23T11:00:00+00:00", "activity": events, "resources": [
        {"id": PLAN2, "name": "p", "type": "microsoft.web/serverfarms", "refs": [], "facts": {"sku": "P0v3"}, "metrics": {"CpuPercentage": {"days": days(20, 2.0, 9.0)}}},
        {"id": APP2, "name": "a", "type": "microsoft.web/sites", "refs": [PLAN2], "facts": {"state": app_state},
         "metrics": {"Requests": {"days": [*days(31, 0.0, 0.0, 0.0)[:-10], *[[f"2026-12-{d:02d}", 0.0, 0.0, requests] for d in range(12, 22)]]}}},
        {"id": DISK.lower(), "name": "old-disk", "type": "microsoft.compute/disks", "refs": [], "facts": {"state": disk_state}},
        {"id": SHEET["win"], "name": "win-app", "type": "microsoft.compute/virtualmachines", "refs": [], "facts": {"power": "running"}}]}


def answer(rule, doc, resource=PLAN2, outcome=None):
    rec = {"id": "azrule-x", "rule_id": rule, "resource_key": resource, "kind": "resource"}
    return safety.verdicts([rec], azure_safety.checks([rec], doc, TODAY), {"azrule-x": outcome} if outcome else None)["azrule-x"]


def test_a_plan_with_stopped_unused_apps_is_safe_and_one_used_lately_is_checked_first():
    assert answer("az-plan-stopped", safe_doc())["verdict"] == "go"
    used = answer("az-plan-stopped", safe_doc(requests=40.0))
    assert used["verdict"] == "check" and "served 400 requests in the last 14 days, the last on 2026-12-21" in used["reason"]
    stopped = answer("az-plan-stopped", safe_doc(stop_day="2026-12-15"))
    assert stopped["verdict"] == "check" and "amrutha@example.com stopped an app on it on 15 December at 12:25 UTC" in stopped["reason"]
    running = answer("az-plan-stopped", safe_doc(app_state="Running"))
    assert running["verdict"] == "keep" and "a on this plan is running now" in running["reason"]
    assert any("app a uses it and is stopped" in f for f in answer("az-plan-stopped", safe_doc())["facts"])
    assert answer("az-plan-stopped", safe_doc(), outcome={"outcome": "keep_justified", "note": "demo next week"})["verdict"] == "keep"


def test_other_azure_findings_get_the_answer_that_fits_them():
    assert answer("az-disk-unattached", safe_doc(), DISK)["verdict"] == "go"
    assert answer("az-disk-unattached", safe_doc(disk_state="Attached"), DISK)["verdict"] == "keep"
    gone = answer("az-plan-empty", safe_doc(), f"{RG}/microsoft.web/serverfarms/deleted")
    assert gone["verdict"] == "gone" and "Azure no longer lists it" in gone["reason"]
    licence = answer("az-vm-hybrid-benefit", safe_doc(), SHEET["win"])
    assert licence["verdict"] == "check" and "Count them first" in licence["reason"]
    assert answer("az-registry-unused", {"read_at": "x", "resources": [{"id": SHEET["la"], "name": "r", "type": "microsoft.containerregistry/registries", "refs": [],
                                                                      "facts": {}, "metrics": {"TotalPullCount": {"days": days(20, 0.0, 0.0, 0.0)}}}]}, SHEET["la"])["verdict"] == "check"
    assert answer("az-plan-empty", None)["verdict"] == "check"


def test_the_safety_tool_answers_for_azure_from_the_resource_list(monkeypatch):
    from costlens.agent import cloud_tools
    from costlens.query import azure_topology
    backend, report = sample_report()
    monkeypatch.setattr(ao, "report", lambda b: report)
    monkeypatch.setattr(azure_topology, "load", lambda s3=None: (safe_doc(), None))
    ids = [r["id"] for r in report["recommendations"] if r["resource_key"] == DISK.lower()]
    out = cloud_tools._safety(backend, ids)
    verdicts = {report_title(report, i): c["verdict"] for i, c in out["checks"].items()}
    assert out["status"] == "ok" and out["read"] and verdicts == {"Delete unattached disk": "ok", "Use Standard SSD": "care"}
    assert "dashboard_safety" in cloud_tools.AZURE_TOOLS


def report_title(report, rec_id):
    return next(r["title"] for r in report["recommendations"] if r["id"] == rec_id)


def test_a_resource_list_that_failed_is_not_complete():
    from costlens.ingest import azure_advisor as aa
    from costlens.ingest import azure_resources as ar

    class Broken:
        def post(self, url, body, what):
            raise aa.AdvisorError("The Azure resource list could not be read (HTTP 429).")
    doc = ar.collect(Broken(), [{"id": SUB, "name": "Sponsorship"}], datetime(2026, 12, 21, tzinfo=timezone.utc))
    assert doc["complete"] is False and doc["resources"] == []


def test_an_azure_openai_model_without_cache_or_batch_and_with_short_answers_is_found():
    rid = f"/subscriptions/{SUB}/resourceGroups/ai/providers/Microsoft.CognitiveServices/accounts/chat".lower()
    line = lambda meter, n, q: {"subscription_id": SUB, "rid": rid, "location": "eastus", "service": "Foundry Models", "meter": meter, "unit": "1K",  # noqa: E731
                                "n": str(n), "q": str(q), "days": 30, "weekend": str(n * 8 // 30), "working": str(n - n * 8 // 30)}
    days = [f"2026-11-{d:02d}" for d in range(21, 31)] + [f"2026-12-{d:02d}" for d in range(1, 21)]
    backend = FakeBackend(days=days, tokens=[line("gpt 4o 1120 Inp regnl Tokens", 40_000 * 10**9, 200_000), line("gpt 4o 1120 Outp regnl Tokens", 10_000 * 10**9, 10_000)])
    report = ao.Report(backend, None, inventory={"resources": [], "complete": True, "read_at": "2026-12-21"}).build()
    found = {(r["rule_id"], r["id"].split("-")[-2]): r for r in report["recommendations"] if r["rule_id"] in ao.TOKEN_RULES.values()}
    assert set(found) == {("az-openai-batch-caching", "caching"), ("az-openai-batch-caching", "batch"), ("az-openai-premium-short", "premium")}
    premium = found[("az-openai-premium-short", "premium")]
    assert premium["current"] == "gpt 4o 1120" and premium["monthly_savings_usd"] is None and "4.8% of its 210.0 million tokens" in premium["logic"]
    assert found[("az-openai-batch-caching", "caching")]["action"].startswith("Put the fixed part of the prompt first")
    assert not any("token lines could not be run" in n for n in report["notes"])
