"""The Azure KPI list: Athena SQL run on DuckDB over a small made-up Azure cost export. All data is made up."""
import re
from datetime import date, timedelta

import pytest

from costlens import clouds
from costlens.ingest import azure_export as ax
from costlens.query import azure_kpi_tracker as akt
from costlens.query import kpi_tracker
from tests.test_azure import SUB, azure_backend
from tests.test_azure_whatif import bind

TODAY = date(2026, 12, 21)
RG = f"/subscriptions/{SUB}/resourceGroups/app/providers"
vm, plan, disk, sa = (lambda n: f"{RG}/Microsoft.Compute/virtualMachines/{n}"), (lambda n: f"{RG}/Microsoft.Web/serverFarms/{n}"), \
    (lambda n: f"{RG}/Microsoft.Compute/disks/{n}"), (lambda n: f"{RG}/Microsoft.Storage/storageAccounts/{n}")
# (service, meter subcategory, meter, resource, rupees a day, pricing model, pay-as-you-go rupees a day)
EXPORT = [
    ("Virtual Machines", "Dv3/DSv3 Series", "D2s v3", vm("old"), "10", "OnDemand", "10"),
    ("Virtual Machines", "Dasv5 Series", "D2as v5", vm("amd"), "20", "OnDemand", "20"),
    ("Virtual Machines", "Dsv5 Series", "D2s v5", vm("reserved"), "0", "Reservation", "50"),
    ("Virtual Machines", "Esv5 Series Windows", "E2s v5", vm("windows"), "40", "OnDemand", "40"),
    ("Virtual Machines", "Dsv5 Series", "D2s v5 Spot", vm("spot"), "2", "Spot", "10"),
    ("Virtual Machines", "Bsv2 Series", "B2s v2", vm("burst"), "5", "OnDemand", "5"),
    ("Azure App Service", "Premium Plan - Linux", "P0v3 App", plan("p0v3"), "50", "OnDemand", "50"),
    ("Azure App Service", "Premium v2 Plan", "P1 v2 App", plan("p1v2"), "25", "OnDemand", "25"),
    ("Azure App Service", "Basic Plan - Linux", "B1", plan("b1"), "5", "OnDemand", "5"),
    ("Storage", "Premium SSD Managed Disks", "P10 LRS Disk", disk("v1"), "6", "OnDemand", "6"),
    ("Storage", "Premium SSD v2", "Premium LRS Provisioned Capacity", disk("v2"), "2", "OnDemand", "2"),
    ("Storage", "Standard HDD Managed Disks", "LRS Snapshots", f"{RG}/Microsoft.Compute/snapshots/s1", "1", "OnDemand", "1"),
    ("Storage", "Tiered Block Blob", "Hot LRS Data Stored", sa("hot"), "3", "OnDemand", "3"),
    ("Storage", "Tiered Block Blob", "Cool RA-GRS Data Stored", sa("cool"), "1", "OnDemand", "1"),
    ("Storage", "Files", "LRS Data Stored", sa("files"), "4", "OnDemand", "4"),
    ("Azure Database for PostgreSQL", "Flexible Server General Purpose Dsv5 Series Compute", "vCore", f"{RG}/Microsoft.DBforPostgreSQL/flexibleServers/pg", "8", "OnDemand", "8"),
    ("SQL Database", "General Purpose - Compute Gen5", "vCore", f"{RG}/Microsoft.Sql/servers/s/databases/one", "12", "OnDemand", "12"),
    ("SQL Database", "General Purpose - Compute Gen5", "vCore", f"{RG}/Microsoft.Sql/servers/s/databases/two", "0", "Reservation", "12"),
]


def rows(export, priced=True):
    for service, detail, meter, resource, rupees, model, payg in export:
        d = date(2026, 11, 1)
        while d <= date(2026, 12, 20):
            raw = {"Date": d.isoformat(), "CostInBillingCurrency": rupees, "BillingCurrencyCode": "INR", "SubscriptionId": SUB, "SubscriptionName": "Sponsorship",
                   "ResourceGroup": "app", "ResourceLocation": "Central India", "MeterCategory": service, "MeterSubCategory": detail, "MeterName": meter,
                   "ResourceId": resource, "ChargeType": "Usage", "Quantity": "24", "UnitOfMeasure": "1 Hour", "Tags": ""}
            if priced:
                raw.update(PricingModel=model, paygCostInBillingCurrency=payg)
            yield raw
            d += timedelta(days=1)


def lake_of(export, priced=True):
    duckdb, sqlglot = pytest.importorskip("duckdb"), pytest.importorskip("sqlglot")
    raw = list(rows(export, priced))
    made = ax.normalise(raw, list(raw[0]), "test")
    db = duckdb.connect()
    db.execute("CREATE SCHEMA costlens_pilot")
    db.execute("CREATE TABLE costlens_pilot.azure_cost (" + ", ".join(f"{c} VARCHAR" for c in ax.COLUMNS) + ")")
    db.executemany("INSERT INTO costlens_pilot.azure_cost VALUES (" + ", ".join("?" for _ in ax.COLUMNS) + ")", [[r[c] for c in ax.COLUMNS] for r in made])
    backend = azure_backend()
    backend._describe = lambda source: ({c: "string" for c in ax.COLUMNS}, [])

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


def table(export, priced=True, targets=None, group=""):
    facts = akt.athena_facts(lake_of(export, priced), group, TODAY)
    with clouds.bill("INR"):
        return facts, kpi_tracker.report(facts, targets or {}, TODAY, {}, [], kit=akt)


def test_every_azure_kpi_is_measured_from_azure_names(azure):
    facts, r = table(EXPORT)
    assert facts["priced"] and facts["cloud"] == "azure" and r["status"] == "ok" and r["defaults"] == "Default" and "Azure" in r["source"]
    december = {k["id"]: k["cells"][3] for k in r["groups"][0]["kpis"]}
    shown = {kpi: cell["value"] for kpi, cell in december.items()}
    assert shown == {
        "vm_old": "13%",        # Dv3 10 of 77 a day; Bsv2 is new, the reserved Dsv5 costs nothing
        "vm_spot": "7%",        # 10 of 135 at pay-as-you-go prices
        "vm_amd": "32%",        # Dasv5 20 of the D, E and F v5 machines 62
        "vm_windows": "52%",    # 40 of 77
        "app_old": "31%",       # Premium v2 25 of 80; P0v3 is current, Basic is not old
        "disk_v2": "25%",       # 2 of 8
        "snapshots": None,      # needs a year of bills
        "blob_hot": "75%",      # 3 of 4; Files is not block blob
        "storage_geo": "12%",   # 1 of 8 is RA-GRS (12.5% rounds to even)
        "db_open": "33%",       # one PostgreSQL of three databases
        "compute_od": "71%",    # 125 of 175: the reserved Dsv5 is 50 at pay-as-you-go prices, Spot is left out
        "sql_od": "50%", "opendb_od": "100%", "cosmos_od": None, "redis_od": None,
    }
    assert december["vm_old"]["met"] is False and december["blob_hot"]["met"] is False and december["disk_v2"]["met"] is False
    assert december["vm_old"]["saving"].startswith("₹") and r["groups"][0]["spend"][3].startswith("₹")
    specs = {s["id"]: s for s in r["specs"]}
    assert specs["snapshots"]["missing"].startswith("Needs 12 months") and specs["compute_od"]["missing"] is None
    assert all("AWS" not in s["name"] and "EC2" not in s["formula"] for s in r["specs"])


def test_an_export_without_a_pricing_model_gives_no_commitment_value_never_zero(azure):
    facts, r = table(EXPORT, priced=False)
    december = {k["id"]: k["cells"][3]["value"] for k in r["groups"][0]["kpis"]}
    assert not facts["priced"] and all(december[k] is None for k in akt.COMMITMENTS)
    assert december["vm_old"] == "13%"  # the others do not need it
    specs = {s["id"]: s for s in r["specs"]}
    assert all(specs[k]["missing"] == akt.UNPRICED for k in akt.COMMITMENTS) and specs["vm_old"]["missing"] is None


def test_the_list_by_subscription_names_each_group(azure):
    facts, r = table(EXPORT, group="account")
    assert [g["name"] for g in r["groups"]] == [SUB] and len(r["months"]) == 4


def test_the_savings_never_count_the_same_spending_twice(azure):
    facts, r = table(EXPORT)
    by = {s[0]: s[7] for s in akt.SPECS}
    assert by["vm_old"] == by["vm_amd"] == by["compute_od"] == by["app_old"] and by["blob_hot"] == by["storage_geo"] and by["db_open"] == by["sql_od"]
    assert set(akt.GOALS) == set(akt.IDS) and set(akt.IDS).isdisjoint({"old", "spot", "amd", "gp3", "s3_standard"} - {"snapshots"})


@pytest.mark.parametrize("text, old", [("dv3/dsv3 series d2s v3", True), ("av2 series windows a2 v2", True), ("d series d2", True), ("fsv2 series f4s v2", True),
                                       ("dasv5 series d2as v5", False), ("dsv6 series d4s v6", False), ("bsv2 series b2s v2", False), ("msv2 series m32ms v2", False), ("bs series b2s", False)])
def test_older_vm_series(text, old):
    assert bool(re.search(akt.OLD_VM, text) and not re.search(akt.NEW_LINE, text)) is old


@pytest.mark.parametrize("text, amd, arm", [("dasv5 series d2as v5", True, False), ("dav4/dasv4 series", True, False), ("eadsv5 series", True, False),
                                            ("dsv5 series d2s v5", False, False), ("esv5 series windows e2s v5", False, False), ("dpsv5 series d2ps v5", False, True)])
def test_amd_and_arm_series(text, amd, arm):
    assert bool(re.search(akt.AMD, text)) is amd and bool(re.search(akt.ARM, text)) is arm


@pytest.mark.parametrize("meter, geo", [("hot lrs data stored", False), ("cool ra-grs data stored", True), ("gzrs data stored", True), ("zrs data stored", False)])
def test_geo_redundant_meters(meter, geo):
    assert bool(re.search(akt.GEO, meter)) is geo


def test_the_export_keeps_the_pricing_model_and_pay_as_you_go_cost():
    raw = [{"Date": "2026-12-01", "CostInBillingCurrency": "0", "PricingModel": "Reservation", "paygCostInBillingCurrency": "50.5", "BillingCurrencyCode": "INR"},
           {"Date": "2026-12-01", "Cost": "2", "PricingModel": "Spot", "PayGPrice": "0.5", "Quantity": "4", "BillingCurrencyCode": "INR"},
           {"Date": "2026-12-01", "Cost": "3", "BillingCurrencyCode": "INR"}]
    first = ax.normalise(raw[:1], list(raw[0]), "t")[0]
    assert (first["pricing_model"], first["payg_cost"]) == ("Reservation", "50.5000000000")
    second = ax.normalise(raw[1:2], list(raw[1]), "t")[0]
    assert (second["pricing_model"], second["payg_cost"]) == ("Spot", "2.0000000000")
    third = ax.normalise(raw[2:], list(raw[2]), "t")[0]
    assert (third["pricing_model"], third["payg_cost"]) == ("", "")


def test_azure_goals_are_kept_apart_and_parsed_as_percent():
    from costlens.query import kpis
    assert kpis.parse_target("vm_old", "15%") == "15" and kpis.parse_target("compute_od", 40) == "40"


def test_a_bill_that_starts_this_month_is_scored_on_this_month_so_far(azure):
    december = [(*row[:6], row[6]) for row in EXPORT]
    facts = akt.athena_facts(lake_of(december), "", TODAY)
    facts["rows"] = [r for r in facts["rows"] if r["month"] == "2026-12"]  # as if the export started in December
    with clouds.bill("INR"):
        r = kpi_tracker.report(facts, {}, TODAY, {}, [], kit=akt)
    assert r["summary"]["month"] == "2026-12" and r["summary"]["missed"] >= 1
    whole, _ = table(EXPORT)
    assert whole["rows"] and kpi_tracker.report(whole, {}, TODAY, {}, [], kit=akt)["summary"]["month"] == "2026-11"
