"""What-if for Azure: the Athena SQL runs on DuckDB over a small made-up cost export, then the same assess() as AWS. All data is made up."""
from datetime import date, datetime, timedelta

import pytest

from costlens import clouds
from costlens.query import azure_whatif, sections, whatif
from tests.test_azure import SUB, azure_backend

TODAY = date(2026, 12, 21)
RG = f"/subscriptions/{SUB}/resourceGroups/costlens/providers"
VM, OLD, DISK = f"{RG}/Microsoft.Compute/virtualMachines/web-1", f"{RG}/Microsoft.Compute/virtualMachines/old-1", f"{RG}/Microsoft.Compute/disks/web-1-os"
PLAN, SEARCH, STORE = f"{RG}/Microsoft.Web/serverFarms/ASP-costlens", f"{RG}/Microsoft.Search/searchServices/search1", f"{RG}/Microsoft.Storage/storageAccounts/costlensstrg"
COLUMNS = ("day", "billing_period", "subscription_id", "subscription_name", "resource_group", "location", "service", "service_detail", "meter", "resource_id",
           "resource_name", "charge_type", "publisher_type", "cost", "currency", "quantity", "unit", "tags")


def days(first, last):
    d = date.fromisoformat(first)
    while d <= date.fromisoformat(last):
        yield d.isoformat()
        d += timedelta(days=1)


def export():
    """(service, meter, resource, rupees a day, first day, last day, currency)."""
    plan = [("Virtual Machines", "D2s v3", VM, "100", "2026-11-21", "2026-12-20", "INR"), ("Storage", "P10 LRS Disk", DISK, "10", "2026-11-21", "2026-12-20", "INR"),
            ("Azure App Service", "B1 App", PLAN, "50", "2026-11-21", "2026-12-20", "INR"), ("Virtual Machines", "B2s", OLD, "40", "2026-11-21", "2026-12-05", "INR"),
            ("Bandwidth", "Standard Data Transfer Out", VM, "1", "2026-11-21", "2026-12-20", "INR"), ("Azure Cognitive Search", "Basic Unit", SEARCH, "20", "2026-11-21", "2026-12-20", "INR"),
            ("Storage", "Hot LRS Data Stored", STORE, "2", "2026-11-21", "2026-12-20", "INR"), ("Storage", "Write Operations", STORE, "0.5", "2026-11-21", "2026-12-19", "INR"),
            ("Virtual Machines", "D2s v3", VM, "7", "2026-12-01", "2026-12-20", "USD")]
    for service, meter, resource, rupees, first, last, currency in plan:
        for day in days(first, last):
            yield {"day": day, "billing_period": day[:7], "subscription_id": SUB, "subscription_name": "Sponsorship", "resource_group": "costlens", "location": "centralindia",
                   "service": service, "service_detail": "", "meter": meter, "resource_id": resource, "resource_name": resource.rsplit("/", 1)[-1], "charge_type": "Usage",
                   "publisher_type": "Azure", "cost": rupees, "currency": currency, "quantity": "1", "unit": "1 Hour", "tags": ""}


def bind(sql, params):
    """Athena puts each parameter in place of a ? outside quotes; a ? inside a quoted regular expression stays."""
    out, quoted, left = [], False, list(params)
    for ch in sql:
        if ch == "'":
            quoted = not quoted
        out.append(left.pop(0) if ch == "?" and not quoted else ch)
    assert not left, "a parameter was not used"
    return "".join(out)


@pytest.fixture
def lake():
    duckdb, sqlglot = pytest.importorskip("duckdb"), pytest.importorskip("sqlglot")
    db = duckdb.connect()
    db.execute("CREATE SCHEMA costlens_pilot")
    db.execute("CREATE TABLE costlens_pilot.azure_cost (" + ", ".join(f"{c} VARCHAR" for c in COLUMNS) + ")")
    db.executemany("INSERT INTO costlens_pilot.azure_cost VALUES (" + ", ".join("?" for _ in COLUMNS) + ")", [[r[c] for c in COLUMNS] for r in export()])
    backend, sent = azure_backend(), []

    def execute(source, sql, params):
        assert source == "azure"
        sent.append(sql)
        sql = bind(sql, params)
        found = db.execute(sqlglot.transpile(sql, read="athena", write="duckdb")[0])
        names = [d[0] for d in found.description]
        return [{n: None if v is None else str(v).lower() if isinstance(v, bool) else str(v) for n, v in zip(names, row)} for row in found.fetchall()], {}
    backend._execute = execute
    backend.sent = sent
    token = clouds.CLOUD.set("azure")
    yield backend
    clouds.CLOUD.reset(token)


def test_sections_count_what_still_runs_a_month_in_rupees(lake):
    facts = azure_whatif.athena_sections(lake, TODAY)
    assert facts["latest"] == "2026-12-19 23" and facts["currency"] == "INR"  # the newest day may not be complete yet
    rows = {r["place"]: (r["items"], r["now"]) for r in facts["rows"]}
    month = lambda rupees_a_day: (rupees_a_day * 730 * 10**9 * 2 + 24) // 48  # noqa: E731 - every line here runs all day, every day; rounded half up
    assert rows["compute/Virtual machines"] == (1, month(100)) and rows["compute/App Service plans"] == (1, month(50))  # old-1 stopped on 5 December
    assert rows["storage/Disks"] == (1, month(10)) and rows["ai/AI search services"] == (1, month(20)) and rows["network/Data transfer"] == (1, month(1))
    assert rows["storage/Storage accounts"][0] == 1 and len(rows) == 6  # the dollar lines are left out
    token = clouds.CURRENCY.set("INR")
    try:
        overview = sections.overview(facts["rows"], facts["latest"])
    finally:
        clouds.CURRENCY.reset(token)
    compute = next(s for s in overview["sections"] if s["id"] == "compute")
    assert compute["now"] == "₹4,562.50" and overview["total"].startswith("₹") and compute["kinds"][0]["name"] == "Virtual machines"
    assert all("line_item" not in q and '"costlens_pilot"."azure_cost"' in q for q in lake.sent)


def test_a_section_lists_its_items_and_a_stopped_machine_is_not_counted(lake):
    facts = azure_whatif.athena_facts(lake, {}, [], "", TODAY, "compute")
    names = {whatif.item_name(x) for x in facts["lines"]}
    assert names == {"web-1", "ASP-costlens", "old-1"} and facts["running_items"] == 2 and facts["ended_items"] == 1
    vm = next(x for x in facts["lines"] if x["resource"] == VM)
    assert (vm["first"], vm["last"], vm["hours"], vm["usage_type"], vm["region"], vm["account"]) == ("2026-11-21 00", "2026-12-20 23", 720, "D2s v3", "centralindia", SUB)
    assert sum(n for _, n in vm["week"]) == vm["nanos"] == 3000 * 10**9 and len(vm["week"]) == 168
    assert whatif.kind(vm)["name"] == "Virtual machine" and whatif.measure(vm, facts["latest"])["running"]
    assert not whatif.measure(next(x for x in facts["lines"] if x["resource"] == OLD), facts["latest"])["running"]
    found = azure_whatif.athena_facts(lake, {}, ["costlensstrg"], "", TODAY, "storage", "", "costlens")
    assert {whatif.kind(x)["name"] for x in found["lines"] if x["resource"] == STORE} == {"Stored data", "Storage use"}


def assess(lake, scenario, section="compute"):
    facts = azure_whatif.athena_facts(lake, {}, [], "", TODAY, section)
    token = clouds.CURRENCY.set("INR")
    try:
        return whatif.assess(facts, whatif.validate({"section": section, **scenario}), datetime(2026, 12, 21, 12), {}, {SUB: "Sponsorship"})
    finally:
        clouds.CURRENCY.reset(token)


def test_stopping_a_machine_saves_its_month_and_a_plan_cannot_be_stopped(lake):
    vm = whatif.item_id({"account": SUB, "service": "Virtual Machines", "resource": VM, "usage_type": ""})
    plan = whatif.item_id({"account": SUB, "service": "Azure App Service", "resource": PLAN, "usage_type": ""})
    r = assess(lake, {"action": "stop", "items": [vm], "label": "web-1"})
    assert r["state"] == "ok" and r["totals"]["now"] == "₹3,041.67" and r["totals"]["saving"] == "₹3,041.67" and r["totals"]["after"] == "₹0.00"
    assert "deallocate" in r["checks"][0]["text"] and r["regions"] == [] and r["items"][0]["account"] == "Sponsorship"
    r = assess(lake, {"action": "stop", "items": [plan], "label": "ASP-costlens"})
    assert r["state"] == "misfit" and "cannot be paused" in r["lead"]
    r = assess(lake, {"action": "delete", "items": [plan], "label": "ASP-costlens"})
    assert r["totals"]["saving"] == "₹1,520.83" and "only scaling it down or deleting it saves money" in r["checks"][0]["text"]
    r = assess(lake, {"action": "hours", "items": [vm], "label": "web-1", "off": {"night": True, "weekend": True, "start": 20, "end": 8}, "zone": 330})
    assert r["state"] == "ok" and r["totals"]["after"] == "₹1,086.31"  # off 108 of 168 hours a week
    stopped = assess(lake, {"action": "stop", "items": [whatif.item_id({"account": SUB, "service": "Virtual Machines", "resource": OLD, "usage_type": ""})], "label": "old-1"})
    assert stopped["state"] == "ended" and stopped["lead"].endswith("The last charge was on 5 December.")  # a day, with no hour: the export is daily


def test_naming_a_kind_of_cost_is_refused_and_a_bad_section_is_too(lake):
    with pytest.raises(ValueError, match="not available for Azure"):
        azure_whatif.athena_facts(lake, {}, [], "Load balancers", TODAY)
    with pytest.raises(ValueError, match="invalid section"):
        azure_whatif.athena_facts(lake, {}, [], "", TODAY, "nowhere")


def test_the_azure_rules_place_resources_and_services(monkeypatch):
    token = clouds.CLOUD.set("azure")
    try:
        assert sections.place("Virtual Machines", "D2s v3", VM) == ("compute", "Virtual machines")
        assert sections.place("Bandwidth", "Data Transfer Out", VM) == ("network", "Data transfer")
        assert sections.place("Foundry Models", "gpt-4o tokens", "") == ("ai", "Foundry Models")
        assert sections.place("Container Registry", "Basic Registry Unit", f"{RG}/Microsoft.ContainerRegistry/registries/acr1") == ("storage", "Container registries")
        assert sections.place("Logic Apps", "Actions", "") == ("other", "Logic Apps")
        assert sections.named("compute", [], "is it safe to stop the vms") == "Virtual machines"
    finally:
        clouds.CLOUD.reset(token)
    assert sections.place("AmazonEC2", "BoxUsage:t3.micro", "i-0abc") == ("compute", "Servers")  # AWS keeps its own rules


def test_the_azure_workspace_gets_what_if_from_the_export_and_no_aws_check(monkeypatch):
    from costlens.agent import cloud_tools
    from costlens.agent.orchestrator import Orchestrator
    backend = azure_backend()
    calls = []
    monkeypatch.setattr(azure_whatif, "athena_sections", lambda b, today, account="": calls.append(("sections", account)) or {"rows": [], "latest": None, "evidence": [], "currency": "INR"})
    monkeypatch.setattr(azure_whatif, "athena_facts", lambda b, *a: calls.append(("facts", a[4])) or {"lines": [], "latest": None, "seen": 0, "evidence": [], "currency": "INR"})
    cloud_tools._REPORTS.clear()
    token = clouds.CLOUD.set("azure")
    try:
        made = cloud_tools.dispatch(backend, "dashboard_sections", {"account": SUB})
        assert made["accounts"] == [{"id": SUB, "name": "Sponsorship", "billed": True}]
        cloud_tools.dispatch(backend, "dashboard_whatif", {"filters": {}, "words": [], "topic": "", "section": "storage"})
        assert calls == [("sections", SUB), ("facts", "storage")]
        for name in ("dashboard_stopped", "dashboard_checks", "dashboard_prices", "dashboard_names", "dashboard_audit"):
            with pytest.raises(PermissionError, match="not available for Azure"):
                cloud_tools.dispatch(backend, name, {})
        orch = Orchestrator.__new__(Orchestrator)
        assert orch.stopped_servers() == {"status": "unavailable", "servers": []}
        assert orch._what_if_checks({"topic": ""}, {}, {"items": []})["status"] == "unavailable"
    finally:
        clouds.CLOUD.reset(token)
        cloud_tools._REPORTS.clear()


def test_azure_what_if_questions_are_answered_from_the_screen_only(monkeypatch):
    from costlens.agent import cloud_runtime
    seen = {}

    def answer(question, context, history, tools, client=None, **options):
        seen.update(options, question=question)
        return {"status": "ok", "message": "It depends."}
    monkeypatch.setattr(cloud_runtime, "answer_what_if", answer)
    class Tools:
        def initialize(self):
            pass
    token = clouds.CLOUD.set("azure")
    try:
        result = cloud_runtime.invoke({"operation": "whatif_ask", "question": "Is it safe to stop web-1?", "context": {"change": "stop"}, "history": []}, tools=Tools())
        assert result["message"] == "It depends." and seen["live"] is False and seen["backend"] is cloud_runtime.ScreenTools and "Azure engineer" in seen["prompt"]
        with pytest.raises(PermissionError, match="activity records come from AWS"):
            cloud_runtime.invoke({"operation": "audit_ask", "question": "Who made web-1?", "context": {}, "history": []}, tools=Tools())
    finally:
        clouds.CLOUD.reset(token)
    screen = cloud_runtime.ScreenTools(object(), {"change": "stop"})
    assert screen.call("what_if_result") == {"status": "ok", "change": "stop"}
    with pytest.raises(PermissionError):
        screen.call("check_resource", resource="x", account="y", region="z", action="stop")


# ------------------------------------------------------------------ the page, with lines made in Python (no DuckDB needed)
def lines():
    """The export above as azure_whatif.athena_facts returns it: one line per resource and meter, each day spread over its hours."""
    found = {}
    for r in export():
        if r["currency"] != "INR":
            continue
        key = (r["resource_id"], r["service"], r["meter"])
        x = found.setdefault(key, {"resource": r["resource_id"], "service": r["service"], "usage_type": r["meter"], "operation": "", "region": "centralindia", "account": SUB,
                                   "covered": False, "nanos": 0, "first": r["day"] + " 00", "last": "", "hours": 0, "week": {}})
        n = int(float(r["cost"]) * 10**9)
        x.update(nanos=x["nanos"] + n, last=r["day"] + " 23", hours=x["hours"] + 24)
        slot = date.fromisoformat(r["day"]).weekday() * 24
        for h in range(24):
            x["week"][slot + h] = x["week"].get(slot + h, 0) + n // 24 + (h < n % 24)
    return [{**x, "week": [list(p) for p in x["week"].items()]} for x in found.values()]


LATEST = "2026-12-19 23"


def page_sections():
    groups = {}
    for x in lines():
        m = whatif.measure(x, LATEST)
        if m["running"]:
            g = groups.setdefault("/".join(sections.place(x["service"], x["usage_type"], x["resource"])), {"items": set(), "now": 0})
            g["items"].add(whatif.item_id(x))
            g["now"] += m["now"]
    found = sections.overview([{"place": p, "items": len(g["items"]), "now": g["now"]} for p, g in groups.items()], LATEST)
    return {**found, "account": "", "accounts": [{"id": SUB, "name": "Sponsorship", "billed": True}], "live": True, "cloud": "azure"}


def page_whatif(scenario):
    scenario = whatif.validate(scenario)
    where = lambda x: sections.place(x["service"], x["usage_type"], x["resource"])  # noqa: E731
    picked = [x for x in lines() if not scenario["section"] or where(x)[0] == scenario["section"] and (not scenario["kind"] or where(x)[1] == scenario["kind"])]
    facts = {"lines": picked, "latest": LATEST, "seen": len(picked), "running_items": 0, "ended_items": 0, "currency": "INR"}
    return whatif.assess(facts, scenario, datetime(2026, 12, 21, 12), {}, {SUB: "Sponsorship"})


def answer(path, body):
    """The Azure What-if calls of the page, as the server answers them in the Azure workspace."""
    c, m = clouds.CLOUD.set("azure"), clouds.CURRENCY.set("INR")
    try:
        return page_sections() if path == "api/whatif/sections" else page_whatif(body["scenario"])
    finally:
        clouds.CURRENCY.reset(m)
        clouds.CLOUD.reset(c)
