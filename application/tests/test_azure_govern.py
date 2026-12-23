"""Govern in the Azure workspace: facts from Azure's own records, written policies over them, exceptions, suggestions, costs, the
ledger, and the code check for azurerm. All data is made up; nothing reaches Azure."""
import json
from datetime import date, datetime, timezone
from types import SimpleNamespace

import pytest

from costlens import store
from costlens.agent import authored_rules, azure_policy, code_check, policy_ledger
from costlens.ingest import azure_facts as af
from costlens.query import azure_prices

from .test_server import call, server  # noqa: F401 - fixtures

NOW = datetime(2026, 12, 23, 9, 0, tzinfo=timezone.utc)
SUB = "a54bc50d-aed4-4161-811c-f62db29603ad"
RG = f"/subscriptions/{SUB}/resourcegroups/app/providers"


def item(kind, name, properties=None, tags=None, sku=None, location="centralindia", group="app", **more):
    return {"id": f"/subscriptions/{SUB}/resourceGroups/{group}/providers/{kind}/{name}", "name": name, "type": kind, "resourceGroup": group, "location": location,
            "subscriptionId": SUB, "tags": tags or {}, "sku": sku or {}, "properties": properties or {}, **more}


RAW = [
    item("Microsoft.Compute/virtualMachines", "idle-vm", {"hardwareProfile": {"vmSize": "Standard_B2s"}, "storageProfile": {"osDisk": {"osType": "Linux"}},
         "timeCreated": "2026-10-01T00:00:00Z", "extended": {"instanceView": {"powerState": {"code": "PowerState/deallocated"}}},
         "osProfile": {"adminPassword": "hunter2", "adminUsername": "azureuser"}}, tags={"Owner": "amy@example.com", "Environment": "dev"}),
    item("Microsoft.Compute/disks", "old-disk", {"diskState": "Unattached", "diskSizeGB": 128, "timeCreated": "2026-09-01T00:00:00Z",
         "LastOwnershipUpdateTime": "2026-12-03T00:00:00Z"}, sku={"name": "Premium_LRS"}),
    item("Microsoft.Compute/disks", "os-disk", {"diskState": "Attached", "diskSizeGB": 30, "timeCreated": "2026-10-01T00:00:00Z"}, sku={"name": "Premium_LRS"}),
    item("Microsoft.Web/serverFarms", "plan", {"numberOfSites": 1}, sku={"name": "P0v3", "tier": "Premium0V3"}),
    item("Microsoft.Web/sites", "app", {"state": "Stopped", "serverFarmId": f"/subscriptions/{SUB}/resourceGroups/app/providers/Microsoft.Web/serverfarms/plan", "httpsOnly": True}),
    *[item("Microsoft.Storage/storageAccounts", f"store{n}", {"minimumTlsVersion": "TLS1_2" if n else "TLS1_0", "supportsHttpsTrafficOnly": True,
            "creationTime": "2026-11-01T00:00:00Z", "networkAcls": {"ipRules": [], "virtualNetworkRules": [{"id": "x"}]},
            "primaryEndpoints": {"blob": f"https://store{n}.blob.core.windows.net/"}}, tags={"team": "data"} if n else {}, sku={"name": "Standard_LRS"}) for n in range(6)],
    item("Microsoft.Insights/components", "telemetry", {"InstrumentationKey": "not kept", "ConnectionString": "InstrumentationKey=not kept", "Application_Type": "web"}),
    item("Microsoft.Network/publicIPAddresses", "lonely-ip", {"publicIPAllocationMethod": "Static"}, sku={"name": "Standard"}),
    item("Microsoft.Logic/workflows", "nightly", {"state": "Enabled", "definition": {"actions": {"a": {"type": "Http"}}}}),
]


def inventory():
    """The hourly resource list as azure_resources writes it: facts it worked out, refs between resources, and the Activity Log."""
    from costlens.ingest import azure_resources as ar
    resources = []
    for raw in RAW:
        own = ar.top(raw["id"])
        resources.append({"id": own, "name": raw["name"], "type": raw["type"].lower(), "subscription": SUB, "refs": ar.refs(raw, own), "facts": ar.facts(raw, raw["type"].lower())})
    for r in resources:
        if r["name"] == "store1":
            r["facts"]["lifecycle"] = True
        elif r["type"] == "microsoft.storage/storageaccounts":
            r["facts"]["lifecycle"] = False
    vm = next(r["id"] for r in resources if r["name"] == "idle-vm")
    return {"complete": True, "resources": resources, "subscriptions": [{"id": SUB, "name": "Sponsorship"}],
            "activity": [{"time": "2026-12-01T10:00:00", "resource": vm, "operation": "Microsoft.Compute/virtualMachines/deallocate/action", "kind": "action", "caller": "amy"}]}


class Arm:
    """Azure Monitor for the usage facts: metric definitions, and one figure a day."""
    def __init__(self):
        self.urls = []

    def get(self, url, what):
        self.urls.append(url)
        if "metricDefinitions" in url:
            if "virtualmachines" in url.lower():
                return {"value": [{"name": {"value": "Percentage CPU"}, "unit": "Percent"}, {"name": {"value": "Network In Total"}, "unit": "Bytes"}]}
            return {"value": []}
        if "Percentage%20CPU" in url:
            return {"value": [{"timeseries": [{"data": [{"average": 2.0}, {"average": 4.0}, {}]}]}]}
        if "Network%20In%20Total" in url:
            return {"value": [{"timeseries": [{"data": [{}, {}]}]}]}
        return {}


def facts_doc(specs=(), costs=None):
    return af.build(Arm(), RAW, inventory(), list(specs), costs if costs is not None else {}, NOW)


def by_name(doc):
    return {r["name"]: r for r in doc["resources"]}


# ------------------------------------------------------------------ facts
def test_every_property_becomes_a_fact_and_secrets_never_do():
    vm = by_name(facts_doc())["idle-vm"]
    f = vm["facts"]
    assert vm["kind"] == "virtual_machine" and f["hardware_profile_vm_size"] == "Standard_B2s" and f["vm_size"] == "Standard_B2s" and f["os_type"] == "Linux"
    assert f["time_created_age_days"] == 83 and f["age_days"] == 83 and f["tag_owner"] == "amy@example.com" and f["tags_read"] is True
    assert f["os_profile_admin_username"] == "azureuser" and not any("password" in k for k in f) and "hunter2" not in json.dumps(f)
    store0 = by_name(facts_doc())["store0"]["facts"]
    assert store0["network_acls_ip_rules_count"] == 0 and store0["network_acls_virtual_network_rules_count"] == 1 and store0["minimum_tls_version"] == "TLS1_0"
    assert store0["primary_endpoints_blob"].startswith("https://store0") and store0["sku_name"] == "Standard_LRS" and store0["tag_count"] == 0
    assert "not kept" not in json.dumps(facts_doc()) and by_name(facts_doc())["telemetry"]["facts"]["application_type"] == "web"
    assert by_name(facts_doc())["nightly"]["kind"] == "logic_workflows"  # a type CostLens has no name for still has its facts


def test_the_facts_people_ask_for_are_worked_out():
    doc = by_name(facts_doc())
    vm, old, attached = doc["idle-vm"]["facts"], doc["old-disk"]["facts"], doc["os-disk"]["facts"]
    assert (vm["power_state"], vm["deallocated_days"], vm["stopped_days"], vm["environment"], vm["owner"]) == ("deallocated", 21, 21, "non-production", "amy@example.com")
    assert (old["attached"], old["unattached_days"], attached["attached"], attached["unattached_days"]) == (False, 20, True, 0)
    assert (doc["plan"]["facts"]["apps"], doc["plan"]["facts"]["apps_running"], doc["plan"]["facts"]["apps_stopped"]) == (1, 0, 1)
    assert doc["lonely-ip"]["facts"]["associated"] is False
    assert doc["store1"]["facts"]["has_lifecycle_policy"] is True and doc["store2"]["facts"]["has_lifecycle_policy"] is False
    assert doc["old-disk"]["facts"]["cost_30d"] == 0.0  # the export does not name it in 30 days


def test_usage_facts_are_read_only_for_saved_policies_and_only_when_the_resource_is_old_enough():
    spec = {"service": "virtual_machine", "any_of": [[{"field": "percentage_cpu_average_14d", "op": "lt", "value": "5"}],
                                                     [{"field": "network_in_total_total_7d", "op": "eq", "value": "0"}], [{"field": "percentage_cpu_maximum_365d", "op": "lt", "value": "1"}]]}
    doc = af.build(Arm(), RAW, inventory(), [spec], None, NOW)
    vm = by_name(doc)["idle-vm"]["facts"]
    assert vm["percentage_cpu_average_14d"] == 3.0 and vm["network_in_total_total_7d"] == 0 and "percentage_cpu_maximum_365d" not in vm
    assert doc["metrics"]["virtual_machine"][0] == {"fact": "percentage_cpu", "name": "Percentage CPU", "unit": "Percent"}
    young = af.build(Arm(), [dict(RAW[0], properties={**RAW[0]["properties"], "timeCreated": "2026-12-20T00:00:00Z"})], inventory(), [spec], None, NOW)
    assert "percentage_cpu_average_14d" not in young["resources"][0]["facts"]  # three days old: no figure for 14 days
    assert "cost_30d" not in young["resources"][0]["facts"]  # the cost export could not be read


# ------------------------------------------------------------------ policies
def db(tmp_path):
    return store.connect(tmp_path / "t.sqlite")


def save(conn, text, spec):
    key = azure_policy.key_for(spec)
    authored_rules.save(conn, text, key)
    return key


def test_a_policy_decides_every_resource_of_its_kind_and_stays_out_of_aws(tmp_path):
    conn, doc = db(tmp_path), facts_doc()
    tls = save(conn, "Storage accounts must require TLS 1.2", {"service": "storage_account", "any_of": [[{"field": "minimum_tls_version", "op": "ne", "value": "TLS1_2"}]]})
    tags = save(conn, "Every resource needs a team tag", {"service": "any_resource", "any_of": [[{"field": "tag_team", "op": "missing", "value": "true"}]]})
    idle = save(conn, "Deallocated machines older than 14 days", {"service": "virtual_machine", "any_of": [[{"field": "deallocated_days", "op": "gt", "value": "14"}]]})
    cpu = save(conn, "Quiet machines", {"service": "virtual_machine", "any_of": [[{"field": "percentage_cpu_average_14d", "op": "lt", "value": "5"}]]})
    assert tls.startswith("az1:")
    found = {r["rule_key"]: r for r in azure_policy.results(conn, doc, detail=True)}
    assert (found[tls]["checked"], found[tls]["failed"], found[tls]["passed"]) == (6, ["store0 (app, centralindia)"], 5)
    assert found[tls]["failed_items"][0]["id"].endswith("/microsoft.storage/storageaccounts/store0") and found[tls]["failed_items"][0]["account"] == SUB
    assert found[tags]["checked"] == len(RAW) and found[tags]["passed"] == 5 and {r["kind"] for r in found[tags]["resources"]} >= {"disk", "virtual_machine"}
    assert found[idle]["failed"] == ["idle-vm (app, centralindia)"]
    owner = save(conn, "Resources without an owner", {"service": "any_resource", "any_of": [[{"field": "has_owner", "op": "eq", "value": "false"}]]})
    by_owner = next(r for r in azure_policy.results(conn, doc) if r["rule_key"] == owner)
    assert (by_owner["checked"], len(by_owner["failed"]), by_owner["passed"], by_owner["unknown"]) == (len(RAW), 8, len(RAW) - 8, 0)
    assert found[cpu]["unknown"] == 1 and "next hourly read" in found[cpu]["limitation"]  # usage is read from the next hour
    assert authored_rules.results(conn, {}) == []  # AWS never checks an Azure policy
    assert azure_policy.results(conn, None, why="not read yet")[0]["status"] == "awaiting_evidence"


def test_an_exception_holds_and_the_ledger_keeps_each_workspace_apart(tmp_path):
    conn, doc = db(tmp_path), facts_doc()
    key = save(conn, "Unattached disks", {"service": "disk", "any_of": [[{"field": "attached", "op": "eq", "value": "false"}]]})
    rules = azure_policy.results(conn, doc, detail=True)
    policy_ledger.record(conn, rules, None, NOW, cloud="azure")
    disk = rules[0]["failed_items"][0]
    authored_rules.add_exception(conn, key, disk, "amy", "kept for a restore test", "2027-01-10", "eswanth", date(2026, 12, 23))
    again = azure_policy.results(conn, doc, detail=True, today=date(2026, 12, 23))
    assert again[0]["failed"] == [] and again[0]["excepted"][0]["owner"] == "amy"
    fixed = facts_doc()
    next(r for r in fixed["resources"] if r["name"] == "old-disk")["facts"]["attached"] = True
    authored_rules.end_exception(conn, conn.execute("SELECT id FROM gov_rule_exceptions").fetchone()[0])
    assert policy_ledger.record(conn, azure_policy.results(conn, fixed, detail=True), None, datetime(2026, 12, 24, tzinfo=timezone.utc), cloud="azure") == 1
    azure_view, aws_view = policy_ledger.view(conn, cloud="azure"), policy_ledger.view(conn)
    assert azure_view["fixed"] == 1 and [line["change"] for line in azure_view["lines"]] == ["fixed"] and aws_view["lines"] == [] and aws_view["trend"] == []
    assert [t["non_compliant"] for t in azure_view["trend"]] == [1, 0]


def test_the_model_is_told_the_kinds_and_facts_that_exist():
    told = {}

    class Model:
        def create(self, system, messages, tools):
            told["system"] = system
            return SimpleNamespace(content=[{"type": "tool_use", "name": "define_policy",
                                             "input": {"service": "logic_workflows", "any_of": [[{"field": "state", "op": "eq", "value": "Disabled"}]]}}])
    spec = azure_policy.translate("Flag disabled logic apps", Model(), facts_doc())
    assert spec["service"] == "logic_workflows"
    assert "- storage_account (storage accounts; 6; Azure type microsoft.storage/storageaccounts): " in told["system"] and "minimum_tls_version=TLS1_0" in told["system"]
    assert "usage metrics of virtual_machine: percentage_cpu, network_in_total" in told["system"] and "key_vault" in told["system"]
    with pytest.raises(ValueError):
        azure_policy.validate({"service": "vm", "any_of": [[{"field": "x", "op": "eq", "value": "1"}]]})


def test_suggestions_come_from_the_azure_habits(tmp_path):
    conn = db(tmp_path)
    found = azure_policy.suggestions(conn, facts_doc())
    offers = {o["instruction"]: o for o in found["suggestions"]}
    tls = offers["Mark storage accounts that allow a TLS version older than 1.2 as non-compliant"]
    assert tls["key"].startswith("az1:") and tls["outliers"][0]["text"] == "store0 (app, centralindia)" and tls["share"] == 83
    assert "Mark storage accounts without the tag team as non-compliant" in offers and "6 storage accounts" in found["read"]


def test_ask_adds_exact_amounts_not_rounded_ones(tmp_path):
    conn = db(tmp_path)
    costs = {next(r["id"] for r in facts_doc()["resources"] if r["name"] == name): 1_004_000_000 for name in ("old-disk", "os-disk", "idle-vm")}
    doc = facts_doc(costs=costs)
    assert by_name(doc)["old-disk"]["facts"]["cost_30d"] == 1.0 and by_name(doc)["old-disk"]["cost_nanos"] == 1_004_000_000
    save(conn, "Every resource needs a team tag", {"service": "any_resource", "any_of": [[{"field": "tag_team", "op": "missing", "value": "true"}]]})
    said = azure_policy.ask("what does that cost", conn, doc, lambda n: f"₹{n / 1e9:,.3f}")["message"]
    assert "₹3.012" in said  # three times 1.004, not three times 1.00


def test_ask_answers_from_the_facts_and_the_policies(tmp_path):
    conn, doc = db(tmp_path), facts_doc()
    money = lambda n: f"₹{n / 1e9:,.2f}"  # noqa: E731
    owner = azure_policy.ask("Which resources have no owner?", conn, doc, money)
    assert owner["message"].startswith(f"8 of {len(RAW)} Azure resources have no owner tag")  # the VM's Owner and five team tags count
    save(conn, "Unattached disks", {"service": "disk", "any_of": [[{"field": "attached", "op": "eq", "value": "false"}]]})
    assert azure_policy.ask("what breaks a policy", conn, doc, money)["items"] == ["Unattached disks: 1 non-compliant, 1 compliant, 0 not known"]
    assert azure_policy.ask("what does that cost", conn, doc, money)["message"].startswith("The 1 resource that breaks a written policy cost ₹0.00")
    assert azure_policy.ask("draw me a chart", conn, doc, money)["state"] == "other"


# ------------------------------------------------------------------ the routes
@pytest.fixture
def azure_site(server, monkeypatch):  # noqa: F811
    from costlens import server as app
    from costlens.query import azure_policy_costs
    doc = facts_doc()
    backend = SimpleNamespace(scope=SimpleNamespace(reference_date="2026-12-22", accounts=(SUB,), max_rows=1000), currency="INR")
    monkeypatch.setattr(app.cloud_app, "enabled", lambda: True)
    monkeypatch.setattr(app.cloud_app, "azure_currency", lambda: "INR")
    monkeypatch.setattr(app.cloud_app, "azure_backend", lambda: backend)
    monkeypatch.setattr(azure_policy, "load", lambda s3=None: (doc, None))
    specs = {"Storage accounts must require TLS 1.2": {"service": "storage_account", "any_of": [[{"field": "minimum_tls_version", "op": "ne", "value": "TLS1_2"}]]}}
    monkeypatch.setattr(app.cloud_app, "compile_policy", lambda text: specs[text] if text in specs else (_ for _ in ()).throw(ValueError("Which resource do you mean?")))
    monkeypatch.setattr(azure_policy_costs, "costs", lambda backend, asked, start, end, definition=None: {
        "costs": [{"nanos": 250 * 10**9, "groups": {"Data": 250 * 10**9}} if a["id"].endswith("store0") else None for a in asked], "left_out": 0})
    monkeypatch.setattr(azure_policy_costs, "days", lambda backend, asked, start, end: [None for _ in asked])
    return server


H = {"X-CostLens-Cloud": "azure"}


def test_the_azure_govern_routes_write_check_except_and_remove(azure_site):
    status, page, _ = call(azure_site, "GET", "/api/govern", None, H)
    assert status == 200 and page["state"] == "ok" and page["cloud"] == "azure" and page["authored_rules"] == [] and page["violations"] == []
    assert call(azure_site, "POST", "/api/govern/rules", {"instruction": "Make it nice"}, H)[1]["error"] == "Which resource do you mean?"
    saved = call(azure_site, "POST", "/api/govern/rules", {"instruction": "Storage accounts must require TLS 1.2"}, H)[1]["authored_rules"][0]
    assert saved["rule_key"].startswith("az1:") and saved["failed"] == ["store0 (app, centralindia)"]
    costs = call(azure_site, "GET", "/api/govern/costs", None, H)[1]
    assert costs["state"] == "ok" and costs["total"]["display"] == "₹250.00" and costs["rules"][saved["rule_key"]]["display"] == "₹250.00"
    item = saved["failed_items"][0]
    excepted = call(azure_site, "POST", "/api/govern/rules/exception", {"rule_key": saved["rule_key"], "id": item["id"], "account": item["account"], "region": item["region"],
                                                                         "owner": "amy", "reason": "legacy client", "expires_on": "2027-01-15"}, H)[1]["authored_rules"][0]
    assert excepted["failed"] == [] and excepted["excepted"][0]["reason"] == "legacy client"
    assert call(azure_site, "GET", "/api/govern/ledger", None, H)[1]["state"] == "ok"
    assert call(azure_site, "POST", "/api/govern/ask", {"question": "Which resources break a policy?"}, H)[1]["kind"] == "govern"
    assert call(azure_site, "POST", "/api/govern/rules/remove", {"rule_key": "v1:{}"}, H)[0] == 400  # an AWS policy is not removed from Azure
    assert call(azure_site, "POST", "/api/govern/rules/remove", {"rule_key": saved["rule_key"]}, H)[1]["authored_rules"] == []


def test_a_suggestion_is_accepted_in_the_azure_workspace(azure_site):
    found = call(azure_site, "GET", "/api/govern/suggestions?costs=1", None, H)[1]
    tls = next(o for o in found["suggestions"] if "TLS" in o["instruction"])
    assert tls["cost_display"] == "₹250.00" and tls["unpriced"] == 0
    rules = call(azure_site, "POST", "/api/govern/suggestions/accept", {"key": tls["key"]}, H)[1]["authored_rules"]
    assert rules[0]["rule_key"] == tls["key"] and rules[0]["failed"] == ["store0 (app, centralindia)"]


# ------------------------------------------------------------------ the code check
AZURERM = '''
resource "azurerm_storage_account" "logs" {
  name                     = "logs"
  location                 = "Central India"
  resource_group_name      = "app"
  account_tier             = "Standard"
  account_replication_type = "GRS"
  min_tls_version          = "TLS1_0"
  tags = { Team = "data" }
}
resource "azurerm_linux_virtual_machine" "web" {
  name     = "web"
  location = "centralindia"
  size     = "Standard_B2s"
  os_disk { storage_account_type = "Premium_LRS" }
}
resource "azurerm_managed_disk" "data" {
  name                 = "data"
  location             = "centralindia"
  storage_account_type = "Premium_LRS"
  disk_size_gb         = 100
}
resource "aws_ebs_volume" "old" {
  availability_zone = "us-east-1a"
  size              = 10
  type              = "gp2"
}
'''


def test_azurerm_code_is_read_into_the_same_facts_and_checked_by_azure_policies_only():
    rows, _ = code_check.read({"main.tf": AZURERM})
    by = {r["resource_id"]: r for r in rows}
    logs, web, data = by["azurerm_storage_account.logs"], by["azurerm_linux_virtual_machine.web"], by["azurerm_managed_disk.data"]
    assert (logs["service"], logs["sku_name"], logs["minimum_tls_version"], logs["region"], logs["tag_team"], logs["has_lifecycle_policy"]) == \
        ("storage_account", "Standard_GRS", "TLS1_0", "centralindia", "data", False)
    assert (web["vm_size"], web["os_type"], web["storage_profile_os_disk_managed_disk_storage_account_type"]) == ("Standard_B2s", "Linux", "Premium_LRS")
    rules = [{"key": azure_policy.key_for(s), "text": t, "spec": s} for t, s in (
        ("TLS 1.2", {"service": "storage_account", "any_of": [[{"field": "minimum_tls_version", "op": "ne", "value": "TLS1_2"}]]}),
        ("Team tag", {"service": "any_resource", "any_of": [[{"field": "tag_team", "op": "missing", "value": "true"}]]}),
        ("Quiet machines", {"service": "virtual_machine", "any_of": [[{"field": "percentage_cpu_average_14d", "op": "lt", "value": "5"}]]}))]
    rules.append({"key": "v1:x", "text": "gp2", "spec": {"service": "ebs", "any_of": [[{"field": "volume_type", "op": "eq", "value": "gp2"}]]}})
    prices = {code_check._key(a): {"azure_vm": "0.0416", "azure_disk": "19.71"}.get(a["what"]) for a in code_check.asks(rows, "us-east-1")}
    prices.update({code_check._key({"what": "ebs", "region": "us-east-1", "size": s}): "0.10" if s == "gp2" else "0.08" for s in ("gp2", "gp3")})
    made = code_check.evaluate(rows, rules, prices, "us-east-1", lambda n: f"${n / 1e9:,.2f}")
    got = {i["id"]: i for i in made["resources"]}
    assert [b["text"] for b in got["azurerm_storage_account.logs"]["breaches"]] == ["TLS 1.2"]
    assert [b["text"] for b in got["azurerm_linux_virtual_machine.web"]["breaches"]] == ["Team tag"] and got["azurerm_linux_virtual_machine.web"]["later"][0]["text"] == "Quiet machines"
    assert [b["text"] for b in got["aws_ebs_volume.old"]["breaches"]] == ["gp2"]  # the AWS policy only; no Azure tag policy on AWS code
    assert got["azurerm_linux_virtual_machine.web"]["monthly_display"] == "$30.37" and got["azurerm_managed_disk.data"]["monthly_display"] == "$19.71"
    assert got["azurerm_storage_account.logs"]["price_note"] == "depends on usage"
    assert {"what": "azure_disk", "region": "centralindia", "size": "P10 LRS"} in code_check.asks(rows, "us-east-1")
    ip, _ = code_check.read({"ip.tf": 'resource "azurerm_public_ip" "a" {\n  location = "centralindia"\n  sku = "Standard"\n}\n'})
    assert code_check.asks(ip, "us-east-1") == [{"what": "azure_ip", "region": "centralindia", "size": "Standard"}]  # not AWS's address price
    found = code_check.pull_request([], rows, rules, {}, prices, "us-east-1", lambda n: f"${n / 1e9:,.2f}")
    assert "list prices (AWS and Azure, in US dollars)" in code_check.comment(found)


def test_azure_retail_prices_are_picked_exactly_or_not_at_all():
    assert [azure_prices.disk_tier(s, n) for s, n in (("Premium_LRS", 100), ("StandardSSD_LRS", 4), ("Standard_LRS", 10), ("UltraSSD_LRS", 100))] == ["P10 LRS", "E1 LRS", "S4 LRS", None]
    pages = {"Virtual Machines": [{"skuName": "B2s", "productName": "Virtual Machines BS Series", "unitOfMeasure": "1 Hour", "retailPrice": 0.0416, "type": "Consumption"},
                                  {"skuName": "B2s Spot", "productName": "Virtual Machines BS Series", "unitOfMeasure": "1 Hour", "retailPrice": 0.009, "type": "Consumption"},
                                  {"skuName": "B2s", "productName": "Virtual Machines BS Series Windows", "unitOfMeasure": "1 Hour", "retailPrice": 0.0496, "type": "Consumption"}],
             "Storage": [{"skuName": "P10 LRS", "meterName": "P10 LRS Disk", "unitOfMeasure": "1/Month", "retailPrice": 19.71},
                         {"skuName": "P10 LRS", "meterName": "P10 LRS Disk Mount", "unitOfMeasure": "1/Month", "retailPrice": 1.0}]}
    asked = []

    def get(url):
        asked.append(url)
        return {"Items": next(v for k, v in pages.items() if k.replace(" ", "+") in url or k.replace(" ", "%20") in url)}
    azure_prices._CACHE.clear()
    found = azure_prices.prices([{"what": "azure_vm", "region": "centralindia", "size": "Standard_B2s", "os": "linux"},
                                 {"what": "azure_vm", "region": "centralindia", "size": "Standard_B2s", "os": "windows"},
                                 {"what": "azure_disk", "region": "centralindia", "size": "P10 LRS"},
                                 {"what": "azure_vm", "region": "centralindia", "size": "Bad'Size", "os": "linux"}], get)
    assert found == ["0.0416", "0.0496", "19.71", None] and all("currencyCode=USD" in u for u in asked) and len(asked) == 3
