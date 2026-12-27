"""AI costs, KPIs and Topology for Azure. The Athena SQL runs on DuckDB over a small made-up cost export. All data is made up."""
from datetime import date, timedelta

import pytest

from costlens import clouds
from costlens.query import aicost, azure_aicost
from tests.test_azure import SUB, azure_backend
from tests.test_azure_whatif import COLUMNS, bind

TODAY = date(2026, 12, 21)
RG = f"/subscriptions/{SUB}/resourceGroups/costlens/providers"
AOAI, SEARCH, PLAN = f"{RG}/Microsoft.CognitiveServices/accounts/costlens-ai", f"{RG}/Microsoft.Search/searchServices/search1", f"{RG}/Microsoft.Web/serverFarms/ASP-costlens"


def rows(plan):
    """(service, meter, resource, rupees a day, first day, last day, tags, quantity a day)."""
    for service, meter, resource, rupees, first, last, tags, quantity in plan:
        d = date.fromisoformat(first)
        while d <= date.fromisoformat(last):
            yield {"day": d.isoformat(), "billing_period": d.isoformat()[:7], "subscription_id": SUB, "subscription_name": "Sponsorship", "resource_group": resource.split("/")[4],
                   "location": "centralindia", "service": service, "service_detail": "", "meter": meter, "resource_id": resource, "resource_name": resource.rsplit("/", 1)[-1],
                   "charge_type": "Usage", "publisher_type": "Azure", "cost": rupees, "currency": "INR", "quantity": quantity, "unit": "1K", "tags": tags}
            d += timedelta(days=1)


EXPORT = [("Foundry Models", "gpt-4o-mini Inp regnl Tokens", AOAI, "3", "2026-12-01", "2026-12-20", '{"team": "web"}', "120"),
          ("Foundry Models", "gpt-4o-mini Outp regnl Tokens", AOAI, "9", "2026-12-01", "2026-12-20", '{"team": "web"}', "40"),
          ("Azure Cognitive Search", "Basic Unit", SEARCH, "20", "2026-12-01", "2026-12-20", "{}", "24"),
          ("Azure App Service", "B1 App", PLAN, "50", "2026-12-01", "2026-12-20", '{"team": "web"}', "24")]


def lake_of(plan):
    duckdb, sqlglot = pytest.importorskip("duckdb"), pytest.importorskip("sqlglot")
    db = duckdb.connect()
    db.execute("CREATE SCHEMA costlens_pilot")
    db.execute("CREATE TABLE costlens_pilot.azure_cost (" + ", ".join(f"{c} VARCHAR" for c in COLUMNS) + ")")
    db.executemany("INSERT INTO costlens_pilot.azure_cost VALUES (" + ", ".join("?" for _ in COLUMNS) + ")", [[r[c] for c in COLUMNS] for r in rows(plan)])
    backend = azure_backend()

    def execute(source, sql, params):
        assert source == "azure"
        found = db.execute(sqlglot.transpile(bind(sql, params), read="athena", write="duckdb")[0])
        names = [d[0] for d in found.description]
        return [{n: None if v is None else str(v).lower() if isinstance(v, bool) else str(v) for n, v in zip(names, row)} for row in found.fetchall()], {}
    backend._execute = execute
    return backend


@pytest.fixture
def azure():
    token = clouds.CLOUD.set("azure")
    yield
    clouds.CLOUD.reset(token)


def test_ai_costs_read_the_ai_lines_of_the_export_in_rupees(azure):
    facts = azure_aicost.athena_facts(lake_of(EXPORT), 30, TODAY)
    assert facts["cloud"] == "azure" and facts["currency"] == "INR" and facts["owner_key"] == "tag:team" and facts["agents"] == [] and facts["parts"] == []
    assert sum(d["n"] for d in facts["days"]) == 20 * 32 * 10**9  # the App Service plan is not AI
    with clouds.bill(facts["currency"]):
        r = aicost.report(facts, 30, {SUB: "Sponsorship"})
    assert r["status"] == "ok" and r["cloud"] == "azure"
    assert [(t["label"], t["value"]) for t in r["tiles"]] == [("AI cost", "₹640.00"), ("Model tokens", "₹240.00"), ("Reserved model capacity", None), ("Cost with no owner", "₹400.00")]
    assert [(x["name"], x["cost"], x["share"]) for x in r["bill"]["rows"]] == [("Model tokens", "₹240.00", "38%"), ("AI search", "₹400.00", "62%")]  # 62.5% rounds to even
    people = {p["name"]: p for p in r["owners"]["rows"]}
    assert people["costlens-ai"]["owner"] == "web" and people["costlens-ai"]["what"] == "Model calls" and people["search1"]["what"] == "AI search"
    assert people["search1"]["account"] == "Sponsorship" and r["owners"]["teams"] == [{"name": "web", "cost": "₹240.00", "share": "38%"}]
    assert {u["usage"] for u in facts["usage"]} == {"gpt-4o-mini Inp regnl Tokens", "gpt-4o-mini Outp regnl Tokens"} and "$" not in r["lead"]


def test_ai_costs_without_ai_say_so(azure):
    facts = azure_aicost.athena_facts(lake_of(EXPORT[3:]), 30, TODAY)
    assert aicost.report(facts, 30)["status"] == "no_data"


def test_kpi_cards_are_measured_on_the_azure_bill_and_aws_only_ones_are_left_out(azure):
    from costlens.query import azure_kpis, kpis
    plan = [(s, m, r, rupees, "2026-11-01", "2026-12-20", tags, q) for s, m, r, rupees, _, _, tags, q in EXPORT]
    facts = azure_kpis.athena_facts(lake_of(plan), TODAY)
    assert facts["cloud"] == "azure" and facts["tag_key"] == "team" and len(facts["days"]) == 50  # the bare key, as on AWS
    with clouds.bill("INR"):
        r = kpis.report(facts, {"month_pace": "3000"}, TODAY)
    cards = {k["id"]: k for k in r["kpis"]}
    assert set(cards) == {"month_cost", "month_pace", "month_change", "ai_cost", "tagged"} and r["cloud"] == "azure"  # no idle IP, no on-demand prices
    assert cards["month_cost"]["display"] == "₹1,640.00" and cards["ai_cost"]["display"] == "₹640.00" and cards["month_change"]["display"] == "0.0%"
    assert cards["tagged"]["display"] == "75.6%" and "Azure tag" in cards["tagged"]["formula"]  # (82 − 20) ÷ 82 a day has a team
    assert cards["month_pace"]["display"] == "₹2,542.00" and cards["month_pace"]["target_display"] == "₹3,000.00" and cards["month_pace"]["status"] == "met"
    assert "Azure is still adding" in cards["month_pace"]["formula"] and r["bill"] == {"cost": "₹1,640.00", "credits": "₹0.00", "billed": "₹1,640.00"}
    assert kpis.parse_target("month_pace", "₹2,500") == "2500"


def test_the_kpi_page_in_azure_keeps_its_own_targets_and_no_aws_list(monkeypatch, tmp_path):
    from costlens import cloud_app, server
    from costlens.query import kpis
    from costlens.store import connect
    facts = {"days": [{"day": f"2026-12-{d:02d}", **dict.fromkeys(kpis.MEASURES, 82 * 10**9)} for d in range(1, 21)], "tag_key": None, "cloud": "azure", "currency": "INR"}
    monkeypatch.setattr(cloud_app, "kpi_facts", lambda group="", goals=(): (facts, {"rows": []}))
    conn = connect(str(tmp_path / "k.sqlite"))
    conn.execute("INSERT INTO kpi_targets(kpi, target, updated_by, updated_at) VALUES ('month_pace', '500', 'a', 'now'), ('azure:month_pace', '3000', 'a', 'now')")
    targets = {r["kpi"][6:]: r["target"] for r in conn.execute("SELECT kpi, target FROM kpi_targets WHERE kpi LIKE 'azure:%'")}
    assert targets == {"month_pace": "3000"}  # the query the Azure page uses; the dollar target stays with AWS
    assert not hasattr(server, "AZURE_KPI_LIST")  # Azure has its own KPI list now (tests/test_azure_kpi_tracker.py)


def test_group_suggestions_read_names_tags_and_resource_groups_of_the_azure_bill(azure):
    from costlens.query import group_clues
    plan = EXPORT + [("Storage", "Hot LRS Data Stored", f"/subscriptions/{SUB}/resourceGroups/payments-prod/providers/Microsoft.Storage/storageAccounts/payfiles", "5",
                      "2026-12-01", "2026-12-20", '{"team": "payments"}', "1")]
    found = group_clues.athena_clues(lake_of(plan), date(2026, 11, 21), TODAY)
    words = {c["value"] for c in found["names"]}
    assert {"costlens", "search1"} <= words or "costlens" in words
    assert not words & {"subscriptions", "resourcegroups", "providers", "microsoft", "serverfarms", "searchservices"}  # where, not whose
    assert {(c["key"], c["value"]) for c in found["tags"]} == {("team", "web"), ("team", "payments")}
    assert [(g["value"], g["resources"]) for g in found["groups"]] == [("costlens", 3), ("payments-prod", 1)]
    title, definition, groups = group_clues.resource_groups(found)
    assert title == "Application" and [g["name"] for g in groups] == ["costlens", "payments-prod"]
    assert groups[1]["rules"] == [{"value": "payments-prod", "when": [{"field": "resource_group", "op": "is", "values": ["payments-prod"]}]}]
    assert group_clues.plain(found)["groups"]  # the tag and name draft works on the Azure clues too


def test_what_belongs_together_in_azure_is_each_resource_group(azure):
    from costlens.agent import cloud_runtime

    class Tools:
        def call(self, name, **arguments):
            if name == "dashboard_group_clues":
                return {"clues": {"names": [], "tags": [], "accounts": [], "groups": [{"value": "costlens", "resources": 3, "nanos": 1640 * 10**9}, {"value": "idle", "resources": 1, "nanos": 10**9}]}}
            assert name == "dashboard_virtual" and [r["value"] for r in arguments["definition"]["rules"]] == ["costlens", "idle"]
            return {"preview": {"total": 1700 * 10**9, "rules": [{"value": "costlens", "nanos": 1640 * 10**9}, {"value": "idle", "nanos": 0}]}}
    found = cloud_runtime.azure_together(Tools())
    assert found["by"] == "groups" and [g["name"] for g in found["groups"]] == ["costlens"] and found["rest"] == 60 * 10**9  # a group with no cost left is dropped

    class Empty(Tools):
        def call(self, name, **arguments):
            return {"clues": {"names": [], "tags": [], "accounts": [], "groups": []}}
    assert cloud_runtime.azure_together(Empty()) == {"clarification": "No resource group has cost in the last 30 days."}


# ------------------------------------------------------------------ Topology
def graph_item(rid, rtype, properties=None, managed_by=None):
    group = rid.split("/")[4]
    return {"id": rid, "name": rid.rsplit("/", 1)[-1], "type": rtype, "resourceGroup": group, "location": "centralindia", "subscriptionId": SUB,
            "managedBy": managed_by, "properties": properties or {}}


VM2, NIC, PIP = f"{RG}/Microsoft.Compute/virtualMachines/web-1", f"{RG}/Microsoft.Network/networkInterfaces/web-1-nic", f"{RG}/Microsoft.Network/publicIPAddresses/web-1-ip"
DISK2, VNET = f"{RG}/Microsoft.Compute/disks/web-1-os", f"/subscriptions/{SUB}/resourceGroups/network/providers/Microsoft.Network/virtualNetworks/main"
SITE = f"{RG}/Microsoft.Web/sites/costlens-web"
GRAPH = [graph_item(VM2, "Microsoft.Compute/virtualMachines", {"networkProfile": {"networkInterfaces": [{"id": NIC}]}, "storageProfile": {"osDisk": {"managedDisk": {"id": DISK2}}}, "password": "not kept"}),
         graph_item(NIC, "Microsoft.Network/networkInterfaces", {"ipConfigurations": [{"id": NIC + "/ipConfigurations/ipconfig1", "properties": {
             "publicIPAddress": {"id": PIP}, "subnet": {"id": VNET + "/subnets/default"}}}], "virtualMachine": {"id": VM2}}),
         graph_item(PIP, "Microsoft.Network/publicIPAddresses", {"ipConfiguration": {"id": NIC + "/ipConfigurations/ipconfig1"}}),
         graph_item(DISK2, "Microsoft.Compute/disks", {}, managed_by=VM2),
         graph_item(VNET, "Microsoft.Network/virtualNetworks", {"subnets": [{"id": VNET + "/subnets/default"}]}),
         graph_item(PLAN, "Microsoft.Web/serverFarms"), graph_item(SITE, "Microsoft.Web/sites", {"serverFarmId": PLAN}),
         graph_item(AOAI, "Microsoft.CognitiveServices/accounts"), graph_item(SEARCH, "Microsoft.Search/searchServices")]


def test_the_resource_list_keeps_only_ids_and_what_each_resource_names():
    from costlens.ingest import azure_resources as ar
    sent = []

    class Arm:
        def post(self, url, body, what):
            sent.append(body)
            assert url == ar.GRAPH and body["subscriptions"] == [SUB] and "properties" in body["query"]
            return {"data": GRAPH[:4], "$skipToken": "next"} if not body["options"].get("$skipToken") else {"data": GRAPH[4:]}
    doc = ar.collect(Arm(), [{"id": SUB, "name": "Sponsorship"}])
    assert len(sent) == 2 and sent[1]["options"]["$skipToken"] == "next" and doc["errors"] == []
    found = {r["name"]: r for r in doc["resources"]}
    assert sorted(found["web-1"]["refs"]) == sorted([NIC.lower(), DISK2.lower()]) and "not kept" not in str(doc)  # names of resources only, never the settings
    assert sorted(found["web-1-nic"]["refs"]) == sorted([PIP.lower(), VNET.lower(), VM2.lower()])  # a subnet belongs to its network
    assert found["web-1-os"]["refs"] == [VM2.lower()] and found["web-1"]["group"] == "costlens" and found["main"]["group"] == "network"
    assert found["web-1"]["type"] == "microsoft.compute/virtualmachines" and found["costlens-web"]["refs"] == [PLAN.lower()]


def test_each_resource_group_is_an_application_and_glue_is_not_drawn():
    from costlens.ingest import azure_resources as ar
    from costlens.query import azure_topology

    class Arm:
        def post(self, url, body, what):
            return {"data": GRAPH}
    inventory = ar.collect(Arm(), [{"id": SUB, "name": "Sponsorship"}])
    cost = {"resources": [{"resource": VM2.lower(), "account": SUB, "nanos": 3000 * 10**9}, {"resource": PLAN.lower(), "account": SUB, "nanos": 1500 * 10**9}]}
    shown = azure_topology.build(SUB, inventory, cost)
    assert len(shown) == 1  # a resource group is one application, like a stack; costlens and network are joined through the network card
    main = shown[0]
    labels = {b["label"]: b for b in main["boxes"]}
    assert main["name"] == "costlens + network" and main["nanos"] == 4500 * 10**9 and "web-1-nic" not in labels and main["resources"] == 9  # glue is not drawn
    assert (labels["web-1"]["kind"], labels["web-1-ip"]["kind"], labels["web-1-os"]["kind"], labels["main"]["kind"]) == ("server", "public address", "disk", "network")
    edges = {tuple(sorted((a.rsplit("/", 1)[-1], b.rsplit("/", 1)[-1]))) for a, b in main["edges"]}
    assert ("web-1", "web-1-ip") in edges and ("web-1", "web-1-os") in edges  # through the network card
    assert main["description"].startswith("An AI service, an app plan, a server") and "1 of them network cards, identities and other glue" in main["description"]
    assert ("asp-costlens", "costlens-web") in edges and labels["costlens-web"]["kind"] == "web app" and labels["ASP-costlens"]["kind"] == "app plan"
    assert labels["costlens-ai"]["kind"] == "AI service" and labels["search1"]["kind"] == "search index"
    assert azure_topology.build("00000000-0000-0000-0000-000000000000", inventory) == []


def test_topology_in_azure_says_when_the_resource_list_is_not_read_yet(monkeypatch, azure):
    from costlens.agent import cloud_tools
    from costlens.query import azure_topology
    monkeypatch.setattr(azure_topology, "load", lambda: (None, "Azure resources have not been read yet. The jobs function reads them every hour."))
    found = cloud_tools.dispatch(azure_backend(), "dashboard_topology", {})["found"]
    assert found["account"] == SUB and found["accounts"] == [{"id": SUB, "name": "Sponsorship"}] and found["topologies"] == []
    assert found["unknown"] == ["Azure resources have not been read yet. The jobs function reads them every hour."]
    with pytest.raises(PermissionError):
        cloud_tools.dispatch(azure_backend(), "dashboard_topology", {"account": "11111111-2222-3333-4444-555555555555"})


def test_the_jobs_role_may_write_only_the_three_azure_files():
    import pathlib
    text = (pathlib.Path(__file__).resolve().parents[2] / "infrastructure/us-east-1/costlens-app.yaml").read_text()
    policy = text.split("  AzureCopy:")[1].split("  ScheduleRole:")[0].split("  GcpCopy:")[0]
    for key in ("/azure/cost/*", "/azure/state.json", "/azure/advisor/recommendations.json", "/azure/resources/inventory.json"):
        assert key in policy
    assert "/azure/resources/*" not in policy and policy.count("s3:PutObject") == 1


# ------------------------------------------------------------------ the pages, as the server answers them in the Azure workspace
def page_answer(path):
    """What /api/ai-costs, /api/kpis and /api/topology answer in the Azure workspace, made from the data above without DuckDB."""
    from costlens.ingest import azure_resources as ar
    from costlens.query import azure_topology, kpis
    with clouds.bill("INR"):
        if path == "api/ai-costs":
            days = [{"day": f"2026-12-{d:02d}", "kind": k, "idle": False, "n": n * 10**9} for d in range(1, 21) for k, n in (("tokens", 12), ("search", 20))]
            facts = {"days": days, "agents": [], "who": [{"name": "costlens-ai", "account": SUB, "kind": "tokens", "owner": "web", "n": 240 * 10**9, "series": []},
                                                         {"name": "search1", "account": SUB, "kind": "search", "owner": "", "n": 400 * 10**9, "series": []}],
                     "usage": [], "apps": [], "owner_key": "tag:team", "app_key": None, "parts": [], "cloud": "azure", "currency": "INR"}
            return aicost.report(facts, 30, {SUB: "Sponsorship"})
        if path == "api/kpis":
            from costlens.query import kpis
            facts = {"days": [{"day": f"2026-12-{d:02d}", **dict.fromkeys(kpis.MEASURES, 82 * 10**9), "ai": 32 * 10**9, "tagged": 62 * 10**9} for d in range(1, 21)],
                     "tag_key": "team", "cloud": "azure", "currency": "INR"}
            from costlens.query import azure_kpi_tracker as akt
            from costlens.query import kpi_tracker
            month = lambda m: {"group": "All", "month": m, **dict.fromkeys(akt.NAMES, 0), "spend": 1640 * 10**9, "vm": 770 * 10**9, "vm_old": 100 * 10**9,
                               "vm_windows": 400 * 10**9, "blob": 40 * 10**9, "blob_hot": 30 * 10**9}
            tracked = {"rows": [month("2026-11"), month("2026-12")], "oldest": "2026-11-01", "priced": False}
            return {**kpis.report(facts, {}, TODAY), "tracker": kpi_tracker.report(tracked, {}, TODAY, {}, [], kit=akt), "group": "", "can_edit": True}

        class Arm:
            def post(self, url, body, what):
                return {"data": GRAPH}
        shown = azure_topology.build(SUB, ar.collect(Arm(), [{"id": SUB, "name": "Sponsorship"}]), {"resources": [{"resource": VM2.lower(), "account": SUB, "nanos": 3000 * 10**9}]})
        return {"account": SUB, "accounts": [{"id": SUB, "name": "Sponsorship"}], "others": 0, "unknown": [],
                "topologies": [{**{k: t[k] for k in ("name", "description", "resources", "boxes", "edges")}, "display": "₹3,000.00"} for t in shown]}


def test_each_workspace_agent_is_given_its_own_remembered_map(monkeypatch):
    """The architecture memory holds the AWS accounts and the Azure subscriptions; each question carries only its workspace's map."""
    from costlens import cloud_app
    from costlens.agent import session
    from costlens.workflow import architecture
    sent = []

    class Asked(Exception):
        pass

    class Client:
        def invoke(self, op, **payload):
            sent.append(payload)
            raise Asked
    monkeypatch.setattr(session, "tokens_this_month", lambda conn: 0)
    monkeypatch.setattr(session, "monthly_token_cap", lambda: 1)
    monkeypatch.setattr(session, "list_memories", lambda conn, user: [])
    monkeypatch.setattr(architecture, "brief", lambda conn, cloud="aws", money=None: "Remembered AWS map: shop-api in 123456789012" if cloud == "aws"
                        else f"Remembered Azure map: costlens in {SUB}, {money(4500 * 10**9) if money else ''}")
    monkeypatch.setattr(cloud_app, "azure_currency", lambda: "INR")
    monkeypatch.setattr(cloud_app, "Client", Client)
    for cloud in ("azure", "aws"):
        token = clouds.CLOUD.set(cloud)
        try:
            with pytest.raises(Asked):
                cloud_app.ask(None, "What is in my resource group costlens?", None, 1, None, [])
        finally:
            clouds.CLOUD.reset(token)
    assert sent[0]["architecture"] == f"Remembered Azure map: costlens in {SUB}, ₹4,500.00" and sent[1]["architecture"].startswith("Remembered AWS map")


def test_an_azure_subscription_map_is_remembered_apart_from_the_aws_accounts(tmp_path):
    from costlens import store
    from costlens.ingest import azure_resources as ar
    from costlens.query import azure_topology
    from costlens.workflow import architecture

    class Arm:
        def post(self, url, body, what):
            return {"data": GRAPH}
    inventory = ar.collect(Arm(), [{"id": SUB, "name": "Sponsorship"}])
    cost = {"resources": [{"resource": VM2.lower(), "account": SUB, "nanos": 3000 * 10**9}]}
    conn = store.connect(tmp_path / "t.sqlite")
    aws = {"account": "123456789012", "accounts": [], "topologies": [{"name": "shop", "description": "A shop", "nanos": 10**9, "members": [
        {"end": "arn:aws:ec2:us-east-1:123456789012:instance/i-1", "kind": "server", "label": "web"}], "links": []}]}
    architecture.remember(conn, aws, "2026-12-23T10:00:00+00:00")
    found = {"account": SUB, "accounts": [{"id": SUB, "name": "Sponsorship"}], "topologies": azure_topology.build(SUB, inventory, cost)}
    done = architecture.remember(conn, found, "2026-12-23T10:00:00+00:00")
    assert done["first"] and done["applications"] == 1 and done["resources"] > 5
    assert architecture.latest(conn, None)["account"] == "123456789012"  # the AWS workspace sees its own account first
    token = clouds.CLOUD.set("azure")
    try:
        mine = architecture.latest(conn, None)
        assert mine["account"] == SUB and mine["memory"]["scans"] == 1 and architecture.latest(conn, "123456789012") is None
    finally:
        clouds.CLOUD.reset(token)
    said = architecture.brief(conn, "azure", lambda nanos: f"₹{nanos / 1e9:,.2f}")
    assert said.startswith(f"Subscription {SUB}, mapped 2026-12-23 10:00 UTC: 1 applications (one for each resource group).")
    assert "about ₹3,000.00 in the last 30 days" in said and "123456789012" not in said
    assert "Subscription" not in architecture.brief(conn) and "shop" in architecture.brief(conn)
    # a day later a resource is gone: the next map says so
    smaller = {**found, "topologies": azure_topology.build(SUB, {**inventory, "resources": [r for r in inventory["resources"] if r["name"] != "web-1-os"]}, cost)}
    assert architecture.remember(conn, smaller, "2026-12-24T10:00:00+00:00")["gone"] == 1
