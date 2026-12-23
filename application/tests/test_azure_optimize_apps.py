"""Optimize by application on Azure: the Athena SQL run on DuckDB over a made-up Azure cost export. All data is made up."""
from datetime import date, timedelta

import pytest

from costlens import clouds
from costlens.ingest import azure_export as ax
from costlens.query import optimize_apps, virtual_tags
from tests.test_azure import SUB, azure_backend
from tests.test_azure_whatif import bind

START, END = date(2026, 11, 22), date(2026, 12, 22)
ID = lambda group, kind, name: f"/subscriptions/{SUB}/resourceGroups/{group}/providers/{kind}/{name}"  # noqa: E731
PLAN, APP, ACR, SEARCH, AI = (ID("agent2hire_group", "Microsoft.Web/serverFarms", "voiceagent"), ID("agent2hire_group", "Microsoft.Web/sites", "agent2hire"),
                             ID("jawealth-rg", "Microsoft.ContainerRegistry/registries", "jawealthacr"), ID("jawealth-rg", "Microsoft.Search/searchServices", "jw-search"),
                             ID("voice", "Microsoft.CognitiveServices/accounts", "analysis"))
# (resource group, service, resource, rupees a day)
EXPORT = [("agent2hire_group", "Azure App Service", PLAN, "100"), ("agent2hire_group", "Azure App Service", APP, "0"),
          ("jawealth-rg", "Container Registry", ACR, "10"), ("jawealth-rg", "Azure Cognitive Search", SEARCH, "2"), ("voice", "Foundry Models", AI, "16")]
DEFINITION = {"rules": [{"value": "Agent2Hire", "when": [{"field": "resource_group", "op": "is", "values": ["agent2hire_group"]}]},
                        {"value": "JaWealth", "when": [{"field": "resource_group", "op": "is", "values": ["jawealth-rg"]}]}], "default": "Unallocated"}


@pytest.fixture
def lake():
    duckdb, sqlglot = pytest.importorskip("duckdb"), pytest.importorskip("sqlglot")
    raw = []
    for group, service, resource, rupees in EXPORT:
        d = START
        while d < END:
            raw.append({"Date": d.isoformat(), "CostInBillingCurrency": rupees, "BillingCurrencyCode": "INR", "SubscriptionId": SUB, "SubscriptionName": "Sponsorship",
                        "ResourceGroup": group, "ResourceLocation": "Central India", "MeterCategory": service, "MeterSubCategory": "", "MeterName": "m",
                        "ResourceId": resource, "ChargeType": "Usage", "Quantity": "24", "UnitOfMeasure": "1 Hour", "Tags": ""})
            d += timedelta(days=1)
    made = ax.normalise(raw, list(raw[0]), "test")
    db = duckdb.connect()
    db.execute("CREATE SCHEMA costlens_pilot")
    db.execute("CREATE TABLE costlens_pilot.azure_cost (" + ", ".join(f"{c} VARCHAR" for c in ax.COLUMNS) + ")")
    db.executemany("INSERT INTO costlens_pilot.azure_cost VALUES (" + ", ".join("?" for _ in ax.COLUMNS) + ")", [[r[c] for c in ax.COLUMNS] for r in made])
    backend = azure_backend()
    backend._describe = lambda source: ({c: "string" for c in ax.COLUMNS}, [])

    def execute(source, sql, params):
        assert source == "azure" and "line_item" not in sql  # the Azure export, never a CUR column
        found = db.execute(sqlglot.transpile(bind(sql, params), read="athena", write="duckdb")[0])
        names = [d[0] for d in found.description]
        return [{n: None if v is None else str(v) for n, v in zip(names, row)} for row in found.fetchall()], {}
    backend._execute = execute
    token = clouds.CLOUD.set("azure")
    yield backend
    clouds.CLOUD.reset(token)


def rec(rid, resource, saving, kind="resource"):
    return {"id": rid, "kind": kind, "resource_arn": resource.lower(), "resource_key": resource.lower(), "resource_id": resource.rsplit("/", 1)[-1],
            "monthly_savings_usd": saving, "current_monthly_cost_usd": saving, "counted": True}


def test_each_azure_recommendation_falls_in_the_application_its_resource_group_is_billed_in(lake):
    report = {"recommendations": [rec("azrule-plan", PLAN, 3000.0), rec("azrule-acr", ACR, 300.0), rec("azrule-ai", AI, 100.0),
                                  rec("advisor-sub", f"/subscriptions/{SUB}", 50.0, kind="account")]}
    preview = virtual_tags.athena_preview(lake, DEFINITION, START, END)
    found = optimize_apps.athena_places(lake, DEFINITION, report["recommendations"][:3], START, END)
    apps = optimize_apps.applications(report, DEFINITION, preview, found)
    got = {a["name"]: (a["monthly_cost_usd"], a["potential_monthly_savings_usd"], a["recommendation_count"]) for a in apps["applications"]}
    assert got == {"Agent2Hire": (3000.0, 3000.0, 1), "JaWealth": (360.0, 300.0, 1), "Unallocated": (480.0, 100.0, 1)}
    assert [a["name"] for a in apps["applications"]] == ["Agent2Hire", "JaWealth", "Unallocated"]  # the default comes last
    assert apps["apart"]["recommendation_count"] == 1  # about the whole subscription: never guessed into an application
    made_of = optimize_apps.athena_resources(lake, DEFINITION, "JaWealth", START, END)
    assert [(r["resource"].rsplit("/", 1)[-1], r["service"], r["nanos"]) for r in made_of["resources"]] == [
        ("jawealthacr", "Container Registry", 300 * 10**9), ("jw-search", "Azure Cognitive Search", 60 * 10**9)]
    one = optimize_apps.application(report, DEFINITION, preview, found, "JaWealth", made_of)
    assert [r["id"] for r in one["recommendations"]] == ["azrule-acr"]


def test_the_optimize_tool_gives_azure_the_views_by_application(monkeypatch):
    from costlens.agent import cloud_tools
    from costlens.query import azure_optimize
    from tests.test_azure_optimize import sample_report
    backend, report = sample_report()
    monkeypatch.setattr(azure_optimize, "report", lambda b: report)
    seen = []
    monkeypatch.setattr(cloud_tools, "_by_application", lambda b, r, view, virtual, value: seen.append((view, virtual, value)) or {"view": view})
    out = cloud_tools.dispatch(backend, "dashboard_optimization", {"view": "applications", "virtual": {"applications": DEFINITION}})
    assert out["summary"] == {"view": "applications"} and seen[0][0] == "applications"
    with pytest.raises(PermissionError):  # Commitments and Govern are still to come for Azure
        cloud_tools.dispatch(backend, "dashboard_optimization", {"view": "commitments"})


def test_an_azure_decision_is_measured_on_the_cost_export(lake):
    from costlens.workflow import azure_decisions
    found = azure_decisions.athena_costs(lake, [PLAN.lower(), ACR.lower(), "/subscriptions/x/gone", "not-an-id"], date(2026, 12, 1), date(2026, 12, 11))
    assert found == {PLAN.lower(): 1000 * 10**9, ACR.lower(): 100 * 10**9}  # ten days; a resource the bill does not name is left out
    assert azure_decisions.athena_costs(lake, [], START, END) == {}
