"""Investigating an Azure recommendation: metrics and the Activity Log in the hourly resource read, the evidence the agent reads,
and a whole investigation with a scripted model. All data is made up."""
import json
import re
from datetime import datetime, timezone

import pytest

from costlens import clouds
from costlens.agent import cloud_runtime, cloud_tools
from costlens.agent.investigator import ModelTurn
from costlens.agent.recommendation_playbooks import AZURE_GENERIC, AZURE_PLAN, AZURE_VM, azure_playbook
from costlens.ingest import azure_resources as ar
from costlens.query import azure_evidence as ev
from costlens.query import azure_optimize as ao
from tests.test_azure_optimize import SUB, FakeBackend

RG = f"/subscriptions/{SUB}/resourcegroups/agent2hirenew_group/providers"
PLAN, SITE = f"{RG}/microsoft.web/serverfarms/voiceagentnew", f"{RG}/microsoft.web/sites/agent2hirenew"
VM = f"{RG}/microsoft.compute/virtualmachines/web-1"
NOW = datetime(2026, 12, 23, 10, 0, tzinfo=timezone.utc)


def metric(name, unit, points):
    return {"name": {"value": name}, "unit": unit, "timeseries": [{"data": [{"timeStamp": f"2026-12-{d:02d}T00:00:00Z", **p} for d, p in points]}]}


class Arm:
    """Answers Resource Graph, the metrics of each resource, and the Activity Log, as Azure does."""
    def __init__(self):
        self.urls = []

    def _headers(self):
        return {}

    def post(self, url, body, what):
        item = lambda rid, kind, props, **more: {"id": rid, "name": rid.rsplit("/", 1)[-1], "type": kind, "resourceGroup": "agent2hirenew_group",
                                                 "location": "centralindia", "subscriptionId": SUB, "properties": props, **more}
        return {"data": [item(PLAN, "Microsoft.Web/serverFarms", {"numberOfSites": 1}, sku={"name": "P0v3", "tier": "Premium0V3"}, tags={"Owner": "eswanth"}),
                         item(SITE, "Microsoft.Web/sites", {"state": "Stopped", "serverFarmId": PLAN}),
                         item(VM, "Microsoft.Compute/virtualMachines", {"extended": {"instanceView": {"powerState": {"code": "PowerState/running"}}}})]}

    def get(self, url, what):
        self.urls.append(url)
        assert url.startswith("https://management.azure.com/subscriptions/") and "api-version=" in url
        if "/serverfarms/voiceagentnew/providers/Microsoft.Insights/metrics" in url:
            return {"value": [metric("CpuPercentage", "Percent", [(d, {"average": 1.5, "maximum": 6.0}) for d in range(1, 22)]),
                              metric("MemoryPercentage", "Percent", [(d, {"average": 40.0, "maximum": 52.0}) for d in range(1, 22)]),
                              metric("Unknown", "Count", [(1, {"average": 1})])]}
        if "/sites/agent2hirenew/providers/Microsoft.Insights/metrics" in url:
            return {"value": [metric("Requests", "Count", [(d, {"total": 0.0}) for d in range(1, 22)])]}
        if "/virtualmachines/web-1/providers/Microsoft.Insights/metrics" in url:
            if "metricnames=Percentage%20CPU&" in url:  # alone, the processor is read; the others are refused
                return {"value": [metric("Percentage CPU", "Percent", [(d, {"average": 20.0, "maximum": 80.0}) for d in range(1, 4)])]}
            raise ar.AdvisorError("Azure Monitor metrics could not be read: HTTP 400")
        if "/registries/" in url:
            raise ar.AdvisorError("Azure Monitor metrics could not be read: HTTP 400")
        return None

    def pages(self, url, what):
        self.urls.append(url)
        assert "/providers/Microsoft.Insights/eventtypes/management/values" in url and "%24" not in url.split("?")[0]
        yield {"eventTimestamp": "2026-12-10T08:15:00Z", "operationName": {"value": "Microsoft.Web/sites/stop/action"}, "resourceId": SITE.replace("resourcegroups", "resourceGroups"),
               "caller": "ankith@example.com", "status": {"value": "Succeeded"}}
        yield {"eventTimestamp": "2026-12-09T07:00:00Z", "operationName": {"value": "Microsoft.Web/serverfarms/write"}, "resourceId": PLAN,
               "caller": "eswanth@example.com", "status": {"value": "Succeeded"}}
        yield {"eventTimestamp": "2026-12-09T06:59:00Z", "operationName": {"value": "Microsoft.Web/serverfarms/write"}, "resourceId": PLAN,
               "caller": "x", "status": {"value": "Failed"}}
        yield {"eventTimestamp": "2026-12-08T06:00:00Z", "operationName": {"value": "Microsoft.Web/serverfarms/read"}, "resourceId": PLAN,
               "caller": "x", "status": {"value": "Succeeded"}}


def inventory():
    return ar.collect(Arm(), [{"id": SUB, "name": "Sponsorship"}], NOW)


def test_the_hourly_read_keeps_30_days_of_azure_monitor_load_and_the_activity_log():
    arm = Arm()
    doc = ar.collect(arm, [{"id": SUB, "name": "Sponsorship"}], NOW)
    by = {r["name"]: r for r in doc["resources"]}
    plan = by["voiceagentnew"]
    assert set(plan["metrics"]) == {"CpuPercentage", "MemoryPercentage"} and plan["metrics"]["CpuPercentage"]["days"][0] == ["2026-12-01", 1.5, 6.0, None]
    assert plan["facts"] == {"sites": 1, "sku": "P0v3", "tier": "Premium0V3", "owner": "eswanth"}
    assert by["agent2hirenew"]["metrics"]["Requests"]["days"][-1] == ["2026-12-21", None, None, 0.0]
    assert set(by["web-1"]["metrics"]) == {"Percentage CPU"} and not any("metrics of" in e for e in doc["errors"])  # read one by one after a refusal
    # only successful changes, newest first, by top-level resource; a failed write and a read are left out
    assert [(e["kind"], e["resource"], e["caller"]) for e in doc["activity"]] == [("action", SITE, "ankith@example.com"), ("changed", PLAN, "eswanth@example.com")]
    metric_urls = [u for u in arm.urls if "Microsoft.Insights/metrics" in u]
    assert len(metric_urls) == 3 + 4 and all("interval=P1D" in u and "aggregation=Average,Maximum,Total" in u for u in metric_urls)
    assert "metricnames=CpuPercentage,MemoryPercentage,HttpQueueLength" in next(u for u in metric_urls if "serverfarms" in u)
    assert "metricnames=Percentage%20CPU,Available%20Memory%20Bytes" in next(u for u in metric_urls if "virtualmachines" in u)
    assert ar.owner({"Owner": "eswanth <script>"}) == "eswanth script" and ar.owner({"cost": "x"}) is None


def test_the_facts_say_what_uses_it_how_busy_it_was_and_who_changed_it():
    doc = inventory()
    plan = ev.facts(doc, PLAN)
    assert plan["exists"] and plan["state"] is None and plan["type"] == "P0v3" and plan["owner"] == "eswanth" and plan["environment"] == "not tagged"
    assert plan["used_by"] == [{"name": "agent2hirenew", "kind": "microsoft.web/sites", "state": "Stopped"}]
    assert plan["load"]["cpu_average"] == "1.5%" and plan["load"]["cpu_busiest_5_minutes"] == "6.0%" and plan["load"]["busiest"] == "minute"
    assert plan["load"]["memory"] == "Memory in use: 40.0% on average, 52.0% at the busiest." and len(plan["load"]["daily_cpu"]) == 21
    assert plan["last_changed_by"] == "eswanth@example.com on 9 December at 07:00 UTC, Microsoft.Web/serverfarms/write" and plan["changes"][0]["on"] == "9 December at 07:00 UTC"
    site = ev.facts(doc, SITE)
    assert site["state"] == "Stopped" and site["load"]["operations"] == "0.00 requests in 30 days" and site["changes"][0]["by"] == "ankith@example.com"
    assert site["uses"][0]["name"] == "voiceagentnew"
    gone = ev.facts(doc, f"{RG}/microsoft.web/serverfarms/old")
    assert gone["exists"] is False and "no longer lists" in gone["note"]
    assert ev.facts(None, PLAN, "Azure resources have not been read yet.") == {"status": "unavailable", "reason": "Azure resources have not been read yet."}
    with pytest.raises(ValueError):
        ev.facts(doc, "web-1' OR 1=1")


def test_the_bill_of_one_resource_comes_from_the_export_by_day_and_meter():
    from tests.test_azure_kpi_tracker import EXPORT, lake_of
    backend = lake_of(EXPORT)
    plan = next(row[3] for row in EXPORT if row[2] == "P0v3 App").lower()
    with clouds.bill("INR"):
        out = ev.usage(backend, plan, 30)
    n = out["days_billed"]  # the made-up export runs from 1 November, so every day of the window is billed
    assert out["billed"] and out["last_day"] == "2026-12-20" and len(out["daily"]) == n and 25 <= n <= 31
    assert out["total_cost_display"] == f"₹{50 * n:,}.00" and out["average_day_display"] == "₹50.00" and out["by_meter"][0]["meter"] == "P0v3 App"
    assert out["by_meter"][0]["quantity"] == str(24 * n) and out["daily"][-1] == ["2026-12-20", "₹50.00"]
    with clouds.bill("INR"):
        assert ev.usage(backend, f"{RG}/microsoft.web/serverfarms/none", 30) == {"status": "ok", "billed": False, "note": "The Azure cost export shows no cost for this resource in the last 30 days."}
    with pytest.raises(ValueError):
        ev.usage(backend, plan, 365)


def report_with_the_stopped_plan():
    doc = inventory()
    backend = FakeBackend(resources=[(PLAN, "Azure App Service", "3397250000000")])
    return backend, ao.Report(backend, None, inventory=doc).build(), doc


def test_the_recommendation_detail_names_the_check_and_shows_rupees(monkeypatch):
    backend, report, _ = report_with_the_stopped_plan()
    backend.show = lambda nanos: "₹" + f"{nanos / 1e9:,.2f}"
    monkeypatch.setattr(ao, "report", lambda b: report)
    rec = next(r for r in report["recommendations"] if r["rule_id"] == "az-plan-stopped")
    out = cloud_tools.azure_recommendation_detail(backend, rec["id"])
    assert out["status"] == "ok" and out["recommendation"]["monthly_savings_display"] == "₹3,397.25" and "monthly_savings_usd" not in out["recommendation"]
    assert out["recommendation"]["rule"]["title"] == "App Service plan whose apps are all stopped" and out["currency"] == "INR"
    assert out["recommendation"]["learn_more"].startswith("https://learn.microsoft.com/")
    assert cloud_tools.azure_recommendation_detail(backend, "azrule-missing")["status"] == "not_found"
    assert {"azure_resource_facts", "azure_resource_usage", "recommendation_detail"} <= cloud_tools.AZURE_TOOLS


def test_azure_tools_read_azure_only(monkeypatch):
    class AwsBackend:
        source = "cur"
    with pytest.raises(PermissionError):
        cloud_tools.dispatch(AwsBackend(), "azure_resource_facts", {"resource": PLAN})


def test_the_playbook_follows_the_kind_of_azure_resource():
    assert azure_playbook(PLAN) is AZURE_PLAN and azure_playbook(VM) is AZURE_VM and azure_playbook(f"{RG}/microsoft.keyvault/vaults/kv") is AZURE_GENERIC
    assert "billed for every hour" in " ".join(AZURE_PLAN["checks"]) and "Already gone" in AZURE_PLAN["verdict"]


class AzureTools:
    """The agent's tools as the local runtime gives them in the Azure workspace."""
    def __init__(self, backend, report, doc):
        self.backend, self.report, self.doc, self.calls = backend, report, doc, []

    def initialize(self):
        return {}

    def call(self, name, **arguments):
        self.calls.append((name, arguments))
        if name == "recommendation_detail":
            return cloud_tools.azure_recommendation_detail(self.backend, arguments["recommendation_id"])
        if name == "azure_resource_facts":
            return ev.facts(self.doc, arguments["resource"])
        if name == "azure_resource_usage":
            return {"status": "ok", "billed": True, "total_cost_display": "₹3,397.25", "daily": [["2026-12-21", "₹158.53"]], "tags": {}}
        raise AssertionError(name)


@pytest.fixture
def azure():
    token, money = clouds.CLOUD.set("azure"), clouds.CURRENCY.set("INR")
    yield
    clouds.CURRENCY.reset(money)
    clouds.CLOUD.reset(token)


def test_a_whole_azure_investigation_reads_azure_evidence_and_gives_a_verdict(monkeypatch, azure):
    monkeypatch.setenv("COSTLENS_REFERENCE_DATE", "2026-12-23")
    monkeypatch.delenv("COSTLENS_MODEL_TIERS", raising=False)
    backend, report, doc = report_with_the_stopped_plan()
    backend.show = lambda nanos: "₹" + f"{nanos / 1e9:,.2f}"
    monkeypatch.setattr(ao, "report", lambda b: report)
    rec = next(r for r in report["recommendations"] if r["rule_id"] == "az-plan-stopped")
    seen = {}

    class Client:
        model = "test-model"

        def create(self, system, messages, tools):
            seen["tools"], seen["system"], seen["task"] = {t["name"] for t in tools}, system, messages[0]["content"]
            seen["turns"] = seen.get("turns", 0) + 1
            if seen["turns"] == 1:  # the agent looks at the app on the plan too, as it did live
                return ModelTurn("tool_use", [{"type": "tool_use", "id": "app", "name": "azure_resource_facts", "input": {"resource": SITE}}])
            return ModelTurn("end_turn", [{"type": "text", "text": (
                "Verdict: Go ahead\nConfidence: high\nSummary: The plan costs ₹3,397.25 a month while its only app is stopped.\n"
                "Evidence:\n- agent2hirenew is stopped and served 0.00 requests in 30 days.\n- Processor 1.5% on average.\n"
                "Not known:\n- Nothing\nNext steps:\n- Ask eswanth, then delete the app and the plan.")}])

    tools = AzureTools(backend, report, doc)
    result = cloud_runtime.invoke({"operation": "investigate_recommendation", "recommendation_id": rec["id"]}, tools=tools, client=Client())
    assert result["status"] == "ok" and result["verdict"] == "Go ahead" and result["confidence"] == "high" and result["playbook"] == "App Service plan"
    assert seen["tools"] == {"recommendation_detail", "azure_resource_facts", "azure_resource_usage", "query_costs"}
    assert "Microsoft Azure" in seen["system"] and "recommendation investigator" in seen["system"] and rec["id"] in seen["task"]
    assert "facts from Azure" in seen["task"] and "billed for every hour" in seen["task"]
    assert [n for n, _ in tools.calls][:3] == ["recommendation_detail", "azure_resource_facts", "azure_resource_usage"]
    assert ("azure_resource_usage", {"resource": PLAN, "days": 30}) in tools.calls
    facts = result["facts"]
    assert ("azure_resource_facts", {"resource": SITE}) in tools.calls  # the app was looked up after the plan
    assert facts["resource"] == PLAN and facts["used_by"][0]["state"] == "Stopped" and facts["billed_30_days"] == "₹3,397.25" and facts["owner"] == "eswanth"
    assert "measured" not in facts and result["recommendation"]["rule_id"] == "az-plan-stopped"


def test_an_azure_investigation_with_a_made_up_amount_is_rejected(monkeypatch, azure):
    monkeypatch.setenv("COSTLENS_REFERENCE_DATE", "2026-12-23")
    monkeypatch.delenv("COSTLENS_MODEL_TIERS", raising=False)
    backend, report, doc = report_with_the_stopped_plan()
    backend.show = lambda nanos: "₹" + f"{nanos / 1e9:,.2f}"
    monkeypatch.setattr(ao, "report", lambda b: report)
    rec = next(r for r in report["recommendations"] if r["rule_id"] == "az-plan-stopped")
    turns = iter([ModelTurn("end_turn", [{"type": "text", "text": "Verdict: Go ahead\nSaves ₹9,999.00 a month."}])] * 3)

    class Client:
        def create(self, system, messages, tools):
            return next(turns)

    result = cloud_runtime.invoke({"operation": "investigate_recommendation", "recommendation_id": rec["id"]}, tools=AzureTools(backend, report, doc), client=Client())
    assert result["status"] == "failed" and result["reason"] == "rejected"


def test_a_question_about_an_azure_recommendation_reads_the_azure_facts(monkeypatch, azure):
    monkeypatch.setenv("COSTLENS_REFERENCE_DATE", "2026-12-23")
    monkeypatch.delenv("COSTLENS_MODEL_TIERS", raising=False)
    backend, report, doc = report_with_the_stopped_plan()
    backend.show = lambda nanos: "₹" + f"{nanos / 1e9:,.2f}"
    monkeypatch.setattr(ao, "report", lambda b: report)
    rec = next(r for r in report["recommendations"] if r["rule_id"] == "az-plan-stopped")
    seen = {}

    class Client:
        model = "m"

        def create(self, system, messages, tools):
            seen["tools"], seen["system"] = {t["name"] for t in tools}, system
            return ModelTurn("end_turn", [{"type": "text", "text": "ankith@example.com stopped agent2hirenew on 10 December. No owner tag names anyone else."}])

    tools = AzureTools(backend, report, doc)
    result = cloud_runtime.invoke({"operation": "recommendation_ask", "recommendation_id": rec["id"], "question": "Who stopped the app?",
                                   "investigation": "Verdict: Go ahead", "history": []}, tools=tools, client=Client())
    assert result["status"] == "ok" and "ankith@example.com" in result["message"]
    assert "azure_resource_facts" in seen["tools"] and "check_resource" not in seen["tools"] and "audit_events" not in seen["tools"]
    assert "careful Azure engineer" in seen["system"] and ("azure_resource_facts", {"resource": PLAN}) in tools.calls


def test_the_facts_tool_reads_the_resource_list_through_the_real_tool_path(monkeypatch):
    from costlens.query import azure_topology
    doc = inventory()
    monkeypatch.setattr(azure_topology, "load", lambda s3=None: (doc, None))

    class AzureBackend:
        source = "azure"
        scope = None
    out = cloud_tools.dispatch(AzureBackend(), "azure_resource_facts", {"resource": PLAN.replace("serverfarms", "serverFarms")})
    assert out["status"] == "ok" and out["exists"] and out["used_by"][0]["name"] == "agent2hirenew"
    monkeypatch.setattr(azure_topology, "load", lambda s3=None: (None, "Azure resources have not been read yet."))
    assert cloud_tools.dispatch(AzureBackend(), "azure_resource_facts", {"resource": PLAN})["reason"] == "Azure resources have not been read yet."
