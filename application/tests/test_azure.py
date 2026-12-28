"""Azure costs: reading the export, copying it into the lake, the sums and the page. All data here is made up."""
import io
import json
import os
from datetime import date

import pytest

from costlens.ingest import azure_export as ax
from costlens.query import azure_costs as az
from costlens.query.athena import AthenaBackend

from tests.test_ui import app_url, browser, chrome, page, playwright  # noqa: F401 - fixtures

TODAY = date(2026, 12, 18)


# ------------------------------------------------------------------ export columns
def test_pay_as_you_go_and_agreement_columns_map_to_the_same_names():
    payg = ["SubscriptionGuid", "ResourceGroup", "ResourceLocation", "UsageDateTime", "MeterCategory", "MeterSubCategory",
            "MeterName", "UsageQuantity", "PreTaxCost", "InstanceId", "Tags", "Currency", "UnitOfMeasure"]
    agreement = ["date", "costInBillingCurrency", "billingCurrency", "subscriptionId", "subscriptionName", "resourceGroupName",
                 "resourceLocation", "meterCategory", "resourceId", "chargeType", "quantity"]
    one, two = ax.mapping(payg), ax.mapping(agreement)
    assert (one["day"], one["cost"], one["currency"], one["service"], one["resource_id"]) == ("UsageDateTime", "PreTaxCost", "Currency", "MeterCategory", "InstanceId")
    assert (two["day"], two["cost"], two["currency"], two["resource_group"]) == ("date", "costInBillingCurrency", "billingCurrency", "resourceGroupName")


def test_a_run_without_a_cost_column_says_which_columns_it_found():
    with pytest.raises(ax.AzureExportError, match="no cost column; columns found: Date, MeterName"):
        ax.mapping(["Date", "MeterName"])


def test_dates_amounts_and_tags_are_read_exactly():
    assert ax.parse_day("12/03/2026") == "2026-12-03" and ax.parse_day("2026-12-03T00:00:00Z") == "2026-12-03"
    assert ax.parse_day(date(2026, 12, 3)) == "2026-12-03" and ax.parse_day("yesterday") is None
    assert ax.exact(0.1) == "0.1" and ax.exact("1.23456789012345", 10) == "1.2345678901" and ax.exact("0.00000000005", 10) == "0.0000000000"
    assert ax.exact("0.00000000015", 10) == "0.0000000002" and ax.exact("abc") is None and ax.exact(float("nan")) is None
    assert ax.tags_json('"env": "prod","team":"data"') == '{"env": "prod", "team": "data"}' and ax.tags_json("not tags") == "{}"


def test_rows_are_normalised_and_bad_rows_are_never_guessed():
    names = ["UsageDateTime", "PreTaxCost", "Currency", "ResourceGroup", "ResourceLocation", "MeterCategory", "InstanceId"]
    records = [{"UsageDateTime": "12/01/2026", "PreTaxCost": 12.5, "Currency": "inr", "ResourceGroup": "CostLens", "ResourceLocation": "Central India",
                "MeterCategory": "Storage", "InstanceId": "/subscriptions/x/resourceGroups/costlens/providers/Microsoft.Storage/storageAccounts/costlensstrg"},
               {"UsageDateTime": "", "PreTaxCost": 1, "Currency": "INR"}]
    rows = ax.normalise(records, names, "run")
    assert len(rows) == 1
    row = rows[0]
    assert (row["day"], row["billing_period"], row["cost"], row["currency"]) == ("2026-12-01", "2026-12", "12.5000000000", "INR")
    assert (row["resource_group"], row["location"], row["resource_name"], row["tags"]) == ("costlens", "centralindia", "costlensstrg", "{}")
    assert set(row) == set(ax.COLUMNS)
    with pytest.raises(ax.AzureExportError, match="no row of run r2"):
        ax.normalise([{"UsageDateTime": "", "PreTaxCost": 1}], names, "r2")


def test_settings_are_checked():
    good = {"storage_account": "costlensstrg", "container": "costlensstrg", "prefix": "costlensstrg/CUR-costlens/", "bucket": "costlens-lake-azure-123456789012"}
    assert ax.config(json.dumps(good))["prefix"] == "costlensstrg/CUR-costlens/" and ax.config(json.dumps(good))["key_prefix"] == "azure/cost"
    for bad in ({**good, "storage_account": "costlens_strg"}, {**good, "prefix": "../other"}, {**good, "extra": 1}, {**good, "bucket": "B"}):
        with pytest.raises(ax.AzureExportError):
            ax.config(json.dumps(bad))


# ------------------------------------------------------------------ choosing runs and copying
def blob(name, modified, size=10):
    return {"name": name, "modified": modified, "size": size}


def test_the_newest_run_of_each_month_is_chosen():
    p = "costlensstrg/CUR-costlens/"
    blobs = [blob(p + "20261101-20261130/old/part_0.parquet", "Mon, 30 Nov 2026 10:00:00 GMT"),
             blob(p + "20261101-20261130/new/part_0.parquet", "Tue, 01 Dec 2026 10:00:00 GMT"),
             blob(p + "20261101-20261130/new/part_1.parquet", "Tue, 01 Dec 2026 10:01:00 GMT"),
             blob(p + "20261101-20261130/new/manifest.json", "Tue, 01 Dec 2026 10:02:00 GMT"),
             blob(p + "20261201-20261231/a/part_0.parquet", "Fri, 18 Dec 2026 08:00:00 GMT"),
             blob("elsewhere/20261201-20261231/a/part_0.parquet", "Fri, 18 Dec 2026 09:00:00 GMT")]
    runs = ax.latest_runs(blobs, p)
    assert sorted(runs) == ["2026-11", "2026-12"]
    assert runs["2026-11"]["run"].endswith("/new") and [b["name"][-14:] for b in runs["2026-11"]["files"]] == ["part_0.parquet", "part_1.parquet"]


class FakeBlobs:
    def __init__(self, files):
        self.files, self.reads = files, []

    def list(self, prefix):
        return [blob(n, m, len(b)) for n, (m, b) in self.files.items() if n.startswith(prefix)]

    def read(self, name):
        self.reads.append(name)
        return self.files[name][1]


class FakeS3:
    def __init__(self):
        self.objects = {}

    def get_object(self, Bucket, Key, ExpectedBucketOwner):
        if Key not in self.objects:
            error = Exception("missing")
            error.response = {"Error": {"Code": "NoSuchKey"}}
            raise error
        return {"Body": io.BytesIO(self.objects[Key])}

    def put_object(self, Bucket, Key, Body, ExpectedBucketOwner, **_):
        assert Bucket == "costlens-lake-azure-123456789012" and ExpectedBucketOwner == "123456789012"
        self.objects[Key] = Body


def csv_export(lines):
    head = "UsageDateTime,PreTaxCost,Currency,ResourceGroup,MeterCategory,InstanceId\n"
    return (head + "".join(lines)).encode()


def test_sync_copies_each_changed_month_once_and_keeps_its_state_outside_the_table():
    pq = pytest.importorskip("pyarrow.parquet")
    p = "costlensstrg/CUR-costlens/"
    files = {p + "20261201-20261231/r1/part_0.csv": ("Fri, 18 Dec 2026 08:00:00 GMT", csv_export([
        "12/01/2026,10.25,INR,costlens,Storage,/s/x/storageAccounts/costlensstrg\n",
        "12/02/2026,0.0000000001,INR,web,Virtual Machines,/s/x/virtualMachines/vm1\n"]))}
    blobs, s3 = FakeBlobs(files), FakeS3()
    settings = ax.config(json.dumps({"storage_account": "costlensstrg", "container": "costlensstrg", "prefix": p, "bucket": "costlens-lake-azure-123456789012"}))
    done = ax.sync(blobs, s3, settings, "123456789012")
    assert done == {"months": 1, "copied": [{"month": "2026-12", "rows": 2, "files": 1}]}
    assert sorted(s3.objects) == ["azure/cost/2026-12.parquet", "azure/state.json"]
    table = pq.read_table(io.BytesIO(s3.objects["azure/cost/2026-12.parquet"]))
    assert table.column_names == list(ax.COLUMNS) and table.column("cost").to_pylist() == ["10.2500000000", "0.0000000001"]
    assert ax.sync(blobs, s3, settings, "123456789012")["copied"] == [] and len(blobs.reads) == 1  # unchanged: nothing read again
    files[p + "20261201-20261231/r2/part_0.csv"] = ("Sat, 19 Dec 2026 08:00:00 GMT", csv_export(["12/03/2026,5,INR,costlens,Storage,/s/x/y/z\n"]))
    assert ax.sync(blobs, s3, settings, "123456789012")["copied"] == [{"month": "2026-12", "rows": 1, "files": 1}]


def test_past_months_run_on_the_daily_export_are_copied_without_touching_the_current_month():
    # backfill-costlens-azure.ps1 re-runs the daily export for each past month; Azure names each run's folder after its
    # dates, so the history lands under the same prefix next to the month-to-date runs
    pytest.importorskip("pyarrow.parquet")
    p = "costlensstrg/CUR-costlens/"
    files = {p + "20261201-20261231/daily/part_0.csv": ("Fri, 18 Dec 2026 08:00:00 GMT", csv_export(["12/01/2026,10,INR,costlens,Storage,/s/x/y/a\n"]))}
    blobs, s3 = FakeBlobs(files), FakeS3()
    settings = ax.config(json.dumps({"storage_account": "costlensstrg", "container": "costlensstrg", "prefix": p, "bucket": "costlens-lake-azure-123456789012"}))
    ax.sync(blobs, s3, settings, "123456789012")
    files[p + "20261101-20261130/h1/part_0.csv"] = ("Sat, 19 Dec 2026 06:00:00 GMT", csv_export([
        "11/01/2026,4,INR,costlens,Storage,/s/x/y/a\n", "11/30/2026,6,INR,web,Virtual Machines,/s/x/y/vm1\n"]))
    files[p + "20261001-20261031/h2/part_0.csv"] = ("Sat, 19 Dec 2026 06:01:00 GMT", csv_export(["10/15/2026,3,INR,costlens,Storage,/s/x/y/a\n"]))
    done = ax.sync(blobs, s3, settings, "123456789012")
    assert done == {"months": 3, "copied": [{"month": "2026-10", "rows": 1, "files": 1}, {"month": "2026-11", "rows": 2, "files": 1}]}
    assert sorted(json.loads(s3.objects["azure/state.json"])) == ["2026-10", "2026-11", "2026-12"]
    assert blobs.reads.count(p + "20261201-20261231/daily/part_0.csv") == 1  # December was not read again


def test_the_blob_client_signs_in_once_and_reads_every_listing_page():
    calls = []

    def http(url, data=None, headers=None, timeout=60):
        calls.append((url, data is not None, (headers or {}).get("Authorization")))
        if "login.microsoftonline.com" in url:
            assert b"scope=https%3A%2F%2Fstorage.azure.com%2F.default" in data and b"grant_type=client_credentials" in data
            return json.dumps({"access_token": "token"}).encode()
        if "marker=" not in url:
            return (b"<EnumerationResults><Blobs><Blob><Name>a/1.csv</Name><Properties><Content-Length>3</Content-Length>"
                    b"<Last-Modified>Fri, 18 Dec 2026 08:00:00 GMT</Last-Modified></Properties></Blob></Blobs><NextMarker>m2</NextMarker></EnumerationResults>")
        return b"<EnumerationResults><Blobs><Blob><Name>a/2.csv</Name><Properties><Content-Length>4</Content-Length></Properties></Blob></Blobs><NextMarker/></EnumerationResults>"

    client = ax.AzureBlobs("costlensstrg", "costlensstrg", {"tenant_id": "b6ad3b74-02d8-4bab-a4fb-1b6607a159b9", "client_id": "c", "client_secret": "s"}, http)
    assert [b["name"] for b in client.list("a/")] == ["a/1.csv", "a/2.csv"]
    assert sum(1 for c in calls if "login" in c[0]) == 1 and all(c[2] == "Bearer token" for c in calls if "blob.core" in c[0])
    with pytest.raises(ax.AzureExportError, match="tenant ID"):
        ax.AzureBlobs("a12", "abc", {"tenant_id": "x", "client_id": "c", "client_secret": "s"})


def test_a_failed_sign_in_never_repeats_the_response():
    def http(url, data=None, headers=None, timeout=60):
        raise RuntimeError("AADSTS7000215 invalid secret s3cr3t")
    client = ax.AzureBlobs("costlensstrg", "costlensstrg", {"tenant_id": "b6ad3b74-02d8-4bab-a4fb-1b6607a159b9", "client_id": "c", "client_secret": "s3cr3t"}, http)
    with pytest.raises(ax.AzureExportError) as caught:
        client.list("")
    assert "s3cr3t" not in str(caught.value) and "sign-in failed" in str(caught.value)


# ------------------------------------------------------------------ sums and the page
def test_windows_compare_like_with_like():
    w = az.windows("mtd", TODAY)
    assert (w["start"], w["end"], w["compare_start"], w["compare_end"]) == (date(2026, 12, 1), date(2026, 12, 19), date(2026, 11, 1), date(2026, 11, 19))
    w = az.windows("last_month", TODAY)
    assert (w["start"], w["end"], w["compare_start"]) == (date(2026, 11, 1), date(2026, 12, 1), date(2026, 10, 1))
    assert az.windows("mtd", date(2026, 3, 31))["compare_end"] == date(2026, 3, 1)  # February has fewer days
    with pytest.raises(ValueError):
        az.check_period("forever")


def test_money_uses_indian_grouping_for_rupees_and_never_shows_a_real_amount_as_zero():
    assert az.money(123_456_789_000_000, "INR") == "₹1,23,456.79" and az.money(1_234_560_000_000, "USD") == "$1,234.56"
    assert az.money(1_000, "INR") == "<₹0.01" and az.money(0, "INR") == "₹0.00" and az.money(-2_500_000_000, "INR") == "-₹2.50"
    assert az.money(10**18, "INR") == "₹1,00,00,00,000.00"


def facts():
    n = lambda rupees: str(int(rupees * 10**9))  # noqa: E731
    groups = [["service", "Virtual Machines", n(600), n(400)], ["service", "Storage", n(300), n(350)], ["service", "Bandwidth", n(100), "0"],
              ["resource_group", "web", n(700), n(500)], ["resource_group", "costlens", n(300), n(250)]]
    groups += [["resource", f"vm{i}", n(10), "0"] for i in range(12)]
    return {"connected": True, "currency": "INR", "currencies": [["INR", n(1000), n(750), "2026-12-17"], ["USD", n(2), "0", "2026-12-05"]],
            "daily": [["2026-12-01", "Virtual Machines", n(300)], ["2026-12-01", "Storage", n(150)], ["2026-12-17", "Virtual Machines", n(300)],
                      ["2026-12-17", "Storage", n(150)], ["2026-12-17", "Other", n(100)]],
            "groups": groups, "resources": [["vm1", "/s/x/virtualMachines/vm1", "web", "Virtual Machines", "centralindia", n(600), "2026-12-17"]]}


def test_the_report_adds_up_only_what_the_sums_hold():
    r = az.report(facts(), "mtd", TODAY)
    assert r["status"] == "ok" and r["currency"] == "INR" and r["total"] == "₹1,000.00"
    assert [k["value"] for k in r["kpis"]] == ["₹1,000.00", "₹750.00", "₹58.82", "₹1,823.53"]
    assert r["kpis"][1]["sub"] == "+33.3%" and r["kpis"][3]["sub"].startswith("17 of 31 days")
    assert len(r["daily"]["buckets"]) == 17 and [s["name"] for s in r["daily"]["series"]] == ["Virtual Machines", "Storage", "Other"]
    assert r["daily"]["bucket_totals_cents"][0] == 45000 and r["daily"]["bucket_totals_cents"][16] == 55000
    service = r["breakdowns"]["service"]["rows"]
    assert [(x["name"], x["cost"], x["share_pct"], x["change_pct"]) for x in service] == [
        ("Virtual Machines", "₹600.00", "60.0", "50.0"), ("Storage", "₹300.00", "30.0", "-14.3"), ("Bandwidth", "₹100.00", "10.0", None)]
    resources = r["breakdowns"]["resource"]["rows"]
    assert len(resources) == 11 and resources[-1]["name"] == "Other" and resources[-1]["cost"] == "₹20.00"  # ten, then the rest
    assert any("USD" in note for note in r["notes"]) and any("before credits" in note for note in r["notes"])
    assert r["resources"][0]["name"] == "vm1" and r["resources"][0]["share_pct"] == "60.0"


def test_not_connected_and_empty_periods_say_so():
    assert az.report({"connected": False}, "mtd", TODAY)["status"] == "not_connected"
    empty = az.report({"connected": True, "currencies": []}, "last_month", TODAY)
    assert empty["status"] == "no_data" and "last month" in empty["reason"]
    quiet = az.report({"connected": True, "currency": "INR", "currencies": [["INR", "0", "5", None]]}, "mtd", TODAY)
    assert quiet["status"] == "no_data" and "longer period" in quiet["reason"]


class FakeBackend:
    """The scoped backend's surface the Azure sums use; it records every query."""

    def __init__(self, tables):
        self.scope = type("Scope", (), {"tables": tables})()
        self.sql = []

    def _table(self, source):
        assert source == "azure"
        return '"costlens_lake"."azure_cost"'

    _nanos = staticmethod(AthenaBackend._nanos)

    def _execute(self, source, sql, parameters):
        assert source == "azure" and parameters == []
        self.sql.append(sql)
        if "count(*) AS lines" in sql:
            return [{"currency": "INR", "through": "2026-12-17", "cur": "1000000000000", "prev": "0", "lines": "5"}], {"query_execution_id": "q1"}
        if "row_number()" in sql:
            return [{"dim": "service", "k": "Storage", "cur": "1000000000000", "prev": "0"}], {"query_execution_id": "q3"}
        if "resource_name, resource_id" in sql:
            return [], {"query_execution_id": "q4"}
        return [{"day": "2026-12-17", "service": "Storage", "n": "1000000000000"}], {"query_execution_id": "q2"}


def test_the_athena_sums_read_only_the_azure_table_in_one_currency():
    assert az.athena_facts(FakeBackend({"cur": "cur"}), "mtd", TODAY) == {"connected": False}
    backend = FakeBackend({"cur": "cur", "azure": "azure_cost"})
    found = az.athena_facts(backend, "mtd", TODAY)
    assert found["currency"] == "INR" and found["daily"] == [["2026-12-17", "Storage", "1000000000000"]] and len(found["evidence"]) == 4
    assert len(backend.sql) == 4 and all('"costlens_lake"."azure_cost"' in q and "line_item" not in q and '"cur"' not in q for q in backend.sql)
    assert all("currency = 'INR'" in q for q in backend.sql[1:]) and all("day >= '2026-11-01'" in q or "day >= '2026-12-01'" in q for q in backend.sql)
    report = az.report(found, "mtd", TODAY)
    assert report["status"] == "ok" and report["total"] == "₹1,000.00"


# ------------------------------------------------------------------ the server and the page
def test_the_endpoint_checks_the_period_and_works_without_the_lake(tmp_path):
    from tests.test_server import call
    from costlens.server import serve
    import threading
    httpd = serve(str(tmp_path / "t.sqlite"), "127.0.0.1", 0)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    try:
        port = httpd.server_address[1]
        status, body, _ = call(port, "GET", "/api/azure?period=mtd")
        assert status == 200 and body["status"] == "not_connected"
        status, body, _ = call(port, "GET", "/api/azure?period=forever")
        assert status == 400
    finally:
        httpd.shutdown()
        httpd.server_close()


@pytest.mark.skipif(not chrome, reason="needs a browser")
def test_the_azure_workspace_shows_rupees_without_an_overview_tab_and_aws_goes_back_to_dollars(page, app_url):  # noqa: F811
    from tests.test_cloud_switch_ui import open_workspace, serve_azure
    seen = []
    serve_azure(page, seen)
    page.goto(app_url)
    page.wait_for_load_state("networkidle")
    open_workspace(page, "Azure")
    page.wait_for_load_state("networkidle")
    assert page.locator("#visualizeTabs").get_by_role("button", name="Overview").count() == 0  # Ask has the month at a glance
    assert page.evaluate("window.CostCharts.money(12345)") == "₹123.45"
    for width in (1440, 390):
        page.set_viewport_size({"width": width, "height": 900})
        page.wait_for_timeout(300)
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth + 1")
        if os.environ.get("SHOTS"):
            page.screenshot(path=f"{os.environ['SHOTS']}/azure-{width}.png", full_page=True)
    page.set_viewport_size({"width": 1440, "height": 900})
    open_workspace(page, "AWS")
    page.wait_for_load_state("networkidle")
    assert page.evaluate("window.CostCharts.money(12345)") == "$123.45"


# ------------------------------------------------------------------ the Azure workspace: the AWS pages over the Azure export
SUB = "a54bc50d-aed4-4161-811c-f62db29603ad"


@pytest.fixture
def azure():
    """The request is about Azure, as when the browser sends X-CostLens-Cloud: azure."""
    from costlens import clouds
    token = clouds.CLOUD.set("azure")
    yield
    clouds.CLOUD.reset(token)


class AzureAthena:
    """Answers the Azure backend's queries by what they ask for; records every query."""

    def __init__(self, scope, subscriptions=True):
        from tests.test_scoped_athena import Athena
        self.base, self.sql, self.subscriptions = Athena(scope), [], subscriptions

    def __getattr__(self, name):
        return getattr(self.base, name)

    def start_query_execution(self, **kwargs):
        self.sql.append(kwargs["QueryString"])
        return self.base.start_query_execution(**kwargs)

    def get_query_results(self, **kwargs):
        sql = self.sql[-1]
        if "max(subscription_name)" in sql:
            columns, rows = ["subscription_id", "name", "currency", "lines"], ([[SUB, "Sponsorship", "INR", "10"], [SUB, "Sponsorship", "USD", "1"]] if self.subscriptions else [])
        elif "map_keys" in sql:
            columns, rows = ["k", "n"], [["team", "3"], ["cost center!", "2"]]
        elif "AS dimension" in sql:
            columns, rows = ["dimension", "value"], [["service", "Storage"], ["account", SUB], ["resource_group", "web"], ["tag:team", "data"]]
        elif "AS period" in sql:
            columns, rows = ["period", "first_day", "data_through", "rows"], [["2026-12", "2026-12-01", "2026-12-17", "40"]]
        elif "substr(day, 1, 7) AS bucket" in sql:  # by month, as the Cost explorer asks
            columns = ["bucket", "group_key", "nanos", "invalid_rows", "observed_days"]
            split = sql.split("AS bucket,", 1)[1].split("AS group_key", 1)[0]
            names = ["Azure App Service", "Foundry Models"] if "service" in split else ["web", "costlens"] if "resource_group" in split else ["Total", None]
            rows = [[month, name, str(int(rupees * 10**9)), "0", f"{month}-01,{month}-02"] for month, amounts in (("2026-11", (500, 200)), ("2026-12", (700, 300)))
                    for name, rupees in zip(names, amounts) if name]
        else:
            columns, rows = ["bucket", "group_key", "nanos", "invalid_rows", "observed_days"], [["Total", "web", "12340000000", "0", "2026-12-01,2026-12-02"]]
        return {"ResultSet": {"ResultSetMetadata": {"ColumnInfo": [{"Name": c} for c in columns]},
                              "Rows": [{"Data": [{"VarCharValue": v} for v in row]} for row in [columns, *rows]]}}


def lake(subscriptions=True):
    from costlens.query.athena import AthenaBackend, AthenaScope
    from tests.test_scoped_athena import Glue, scope_dict
    raw = scope_dict()
    raw["tables"]["azure"], raw["locations"]["azure"] = "azure_cost", "s3://costlens-lake-azure-123456789012/azure/cost/"
    scope = AthenaScope.from_dict(raw)
    return AthenaBackend(scope, AzureAthena(scope, subscriptions), Glue(scope), sleep=lambda _: None)


def azure_backend():
    from costlens.query.azure_backend import AzureBackend
    return AzureBackend.from_aws(lake(), TODAY)


def test_the_azure_workspace_is_read_from_the_copied_export():
    from costlens.query.azure_backend import NO_DATA, NOT_CONNECTED, AzureBackend
    from costlens.query.athena import AthenaBackend
    from tests.test_scoped_athena import Athena, Glue, scope_dict
    from costlens.query.athena import AthenaScope
    b = azure_backend()
    assert b.scope.accounts == (SUB,) and b.scope.account_names == {SUB: "Sponsorship"} and b.currency == "INR"
    assert b.scope.tag_keys == ("team",) and b.other_currencies == ["USD"]  # a key Athena cannot name safely is left out
    scope = AthenaScope.from_dict(scope_dict())
    with pytest.raises(LookupError, match=NOT_CONNECTED):
        AzureBackend.from_aws(AthenaBackend(scope, Athena(scope), Glue(scope)), TODAY)
    with pytest.raises(LookupError, match="no Azure cost has been copied"):
        AzureBackend.from_aws(lake(subscriptions=False), TODAY)
    assert "no Azure cost" in NO_DATA


def test_an_azure_query_reads_only_the_azure_table_in_rupees(azure):
    b = azure_backend()
    result = b.query({"start": "2026-12-01", "end": "2026-12-18", "granularity": "total", "group_by": "resource_group",
                      "filters": {"account": [SUB], "tag:team": ["data"]}})
    sql = b.athena.sql[-1]
    assert result["status"] == "ok" and result["total_display"] == "₹12.34" and result["currency"] == "INR"
    assert '"azure_cost"' in sql and "line_item" not in sql and "resource_group" in sql and "currency <> 'INR'" in sql
    assert "json_parse(tags)" in sql and "day >= ?" in sql and "subscription_id IN (?)" in sql
    parameters = b.athena.requests[-1]["ExecutionParameters"]
    assert f"'{SUB}'" in parameters and "'data'" in parameters  # values are parameters, never SQL
    assert b.query({"start": "2026-12-01", "end": "2026-12-18", "metric": "amortized", "group_by": None})["reason"].startswith("The Azure cost export holds actual cost only")
    with pytest.raises(PermissionError):
        b.query({"start": "2026-12-01", "end": "2026-12-18", "group_by": None, "filters": {"account": ["00000000-0000-0000-0000-000000000000"]}})


def test_resource_group_is_an_azure_split_only(azure):
    from costlens import clouds
    from costlens.query.model import CostQuery, QueryError, dimension_label
    assert CostQuery.from_dict({"start": "2026-12-01", "end": "2026-12-18", "group_by": "resource_group"}).group_by == "resource_group"
    assert dimension_label("account") == "Subscription" and dimension_label("region") == "Location"
    token = clouds.CLOUD.set("aws")
    try:
        with pytest.raises(QueryError):
            CostQuery.from_dict({"start": "2026-12-01", "end": "2026-12-18", "group_by": "resource_group"})
        assert dimension_label("account") == "Account"
    finally:
        clouds.CLOUD.reset(token)


def test_aws_tools_are_refused_for_azure_and_the_data_page_keeps_clouds_apart(azure):
    from costlens.agent.cloud_tools import dispatch
    from costlens.query import cloud_dashboard
    b = azure_backend()
    for name, arguments in (("list_opportunities", {"account": ""}), ("dashboard_optimization", {"view": "commitments"}), ("dashboard_stopped", {}), ("storage_metrics", {"account": "", "bucket": ""})):
        with pytest.raises(PermissionError, match="not available for Azure"):
            dispatch(b, name, arguments)
    assert dispatch(b, "query_costs", {"kind": "explore", "start": "2026-12-01", "end": "2026-12-18", "metric": "unblended", "granularity": "total",
                                       "group_by": "service", "filters": [], "top_n": 8, "compare_start": "", "compare_end": "", "credits": "exclude"})["status"] == "ok"
    status = cloud_dashboard.status(b)
    assert [s["key"] for s in status["sources"]] == ["azure_cost"] and status["cloud"] == "azure" and status["currency"] == "INR"
    assert status["accounts"] == [{"id": SUB, "name": "Sponsorship"}] and "Nothing is written to Azure" in status["permissions"]["detail"]
    aws = cloud_dashboard.status(lake())  # the AWS data page names the Azure export, as shown only in the Azure workspace
    listed = {s["key"]: s["purpose"] for s in aws["sources"]}
    assert listed["azure_cost"] == "Azure billing, shown only in the Azure workspace" and aws["cloud"] == "aws"
    dims = cloud_dashboard.dimensions(b)
    assert set(dims) == {"service", "account", "region", "resource_group", "usage_type", "line_item_type", "tags"}


def test_the_answer_check_accepts_the_workspaces_currency_only():
    from costlens import clouds
    from costlens.agent.investigator import Evidence, check_answer
    evidence = Evidence()
    evidence.add('{"total_display": "₹1,23,456.78", "change_pct": "12.5"}')
    token = clouds.CURRENCY.set("INR")
    try:
        assert check_answer("Azure cost was ₹1,23,456.78 this month, up 12.5%.", evidence) == []
        assert check_answer("Azure cost was ₹1,23,456.79.", evidence) == ["₹1,23,456.79"]  # a changed amount is still rejected
        assert check_answer("About $1,500.", evidence) == ["$1,500"]
    finally:
        clouds.CURRENCY.reset(token)
    assert "₹" in check_answer("Cost was ₹1,23,456.78.", evidence)  # an AWS answer never names rupees


def test_an_azure_question_goes_to_the_azure_specialist_only(azure, monkeypatch):
    from costlens import clouds
    from costlens.agent.cloud_runtime import invoke
    from costlens.agent.investigator import ModelTurn
    monkeypatch.setenv("COSTLENS_REFERENCE_DATE", "2026-12-18")
    asked = []

    class Tools:
        def initialize(self):
            return {}

        def call(self, tool, **arguments):
            asked.append((tool, arguments))
            return {"status": "ok", "total_display": "₹12.34"}
    turns = iter([ModelTurn("tool_use", [{"type": "tool_use", "id": "t", "name": "query_costs", "input": {"group_by": "resource_group"}}]),
                  ModelTurn("end_turn", [{"type": "text", "text": "Azure cost last month was ₹12.34."}])])
    seen = {}

    class Client:
        def create(self, system, messages, tools):
            seen.update(system=system, tools={t["name"] for t in tools}, groups=next(t for t in tools if t["name"] == "query_costs")["input_schema"]["properties"]["group_by"]["enum"])
            return next(turns)
    token = clouds.CURRENCY.set("INR")
    try:
        result = invoke({"question": "Cost by resource group and how can I save money?"}, tools=Tools(), client=Client())
    finally:
        clouds.CURRENCY.reset(token)
    assert result["status"] == "ok" and "₹12.34" in result["message"] and "Azure" in result["mode"]["label"]
    assert seen["tools"] == {"query_costs", "data_coverage"} and "resource_group" in seen["groups"]  # no AWS savings tools
    assert "Microsoft Azure, never AWS" in seen["system"] and "INR" in seen["system"]
    assert [a["agent"] for a in result["agents"]] == ["visualize"] and asked[0][0] == "query_costs"


def test_saved_items_stay_in_the_cloud_they_were_made_in(fresh_conn):
    from costlens import clouds, dashboards
    from costlens.agent import session
    from costlens.query import virtual_tags
    rule = {"rules": [{"value": "Data", "when": [{"field": "service", "op": "is", "values": ["Storage"]}]}]}
    made = {}
    for cloud in ("aws", "azure"):
        token = clouds.CLOUD.set(cloud)
        try:
            made[cloud] = {"chat": session.ensure_conversation(fresh_conn, "u", None, f"{cloud} question"),
                           "board": dashboards.save(fresh_conn, "u", {"title": f"{cloud} board", "query": {"start": "2026-12-01", "end": "2026-12-18", "group_by": "service"}}, TODAY)["id"]}
            virtual_tags.save(fresh_conn, "u", f"{cloud} teams", rule, "2026-12-18T00:00:00Z", False)
        finally:
            clouds.CLOUD.reset(token)
    for cloud, other in (("aws", "azure"), ("azure", "aws")):
        token = clouds.CLOUD.set(cloud)
        try:
            assert [c["title"] for c in session.list_conversations(fresh_conn, "u")] == [f"{cloud} question"]
            assert [d["title"] for d in dashboards.listing(fresh_conn, "u", TODAY)] == [f"{cloud} board"]
            assert list(virtual_tags.load(fresh_conn)) == [f"{cloud}_teams"]
            assert session.get_conversation(fresh_conn, "u", made[other]["chat"]) is None  # the other cloud's chat cannot be opened here
            assert session.ensure_conversation(fresh_conn, "u", made[other]["chat"], "next") != made[other]["chat"]  # nor continued
            with pytest.raises(ValueError):
                dashboards.open_(fresh_conn, "u", made[other]["board"], TODAY)
        finally:
            clouds.CLOUD.reset(token)
    token = clouds.CLOUD.set("azure")
    try:
        with pytest.raises(Exception, match="AWS workspace already has a business group called aws_teams"):
            virtual_tags.save(fresh_conn, "u", "aws teams", rule, "2026-12-18T00:00:00Z", True)
        assert "resource_group" in virtual_tags.fields() and virtual_tags.fields()["account"] == "Subscription ID"
    finally:
        clouds.CLOUD.reset(token)


def test_the_planner_reads_azure_words_and_azure_has_its_own_boards(azure):
    from costlens.agent import boards
    from costlens.agent.dashboard_plan import _dimensions
    from costlens.agent.interpreter import Vocabulary
    vocab = Vocabulary(["Virtual Machines", "Storage", "Azure OpenAI"], {SUB: "Sponsorship"}, ["centralindia"], [], {}, {})
    assert _dimensions("cost by resource group last month", vocab, []) == ["resource_group"]
    assert _dimensions("cost by subscription and location", vocab, []) == ["account", "region"]
    assert _dimensions("top 10 resources by cost", vocab, []) == ["resource"]
    assert [b["title"] for b in boards.listing("azure")][-1] == "AI services" and boards.listing("aws")[-1]["title"] == "AI and Bedrock"
    plan = boards.board("finops", vocab, TODAY)
    assert plan["query"]["group_by"] == "service"
    assert boards.board("ai", vocab, TODAY)["query"]["filters"] == {"service": ["Azure OpenAI"]}


def test_the_server_reads_the_cloud_from_each_request(tmp_path):
    import threading
    from costlens.server import serve
    from tests.test_server import call
    httpd = serve(str(tmp_path / "t.sqlite"), "127.0.0.1", 0)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    try:
        port = httpd.server_address[1]
        assert call(port, "GET", "/api/status")[0] == 200
        status, body, _ = call(port, "GET", "/api/status", headers={"X-CostLens-Cloud": "azure"})
        assert status == 503 and "needs the cloud backend" in body["error"]  # never AWS data in the Azure workspace
        status, body, _ = call(port, "GET", "/api/status", headers={"X-CostLens-Cloud": "gcp"})
        assert status == 503 and "needs the cloud backend" in body["error"]  # never AWS data in the GCP workspace either
        assert call(port, "GET", "/api/status", headers={"X-CostLens-Cloud": "oracle"})[0] == 400
    finally:
        httpd.shutdown()
        httpd.server_close()


def test_each_cloud_keeps_its_own_cached_status(monkeypatch):
    from costlens import cloud_app, clouds
    monkeypatch.setattr(cloud_app, "_STATUS", {})
    class Client:
        def invoke(self, operation, **arguments):
            return {"status": "ok", "data_status": {"cloud": clouds.current()}}
    monkeypatch.setattr(cloud_app, "Client", Client)
    assert cloud_app.status()["cloud"] == "aws"
    token = clouds.CLOUD.set("azure")
    try:
        assert cloud_app.status()["cloud"] == "azure"  # not the AWS status kept a moment ago
    finally:
        clouds.CLOUD.reset(token)
    assert cloud_app.status()["cloud"] == "aws"


def csv_two(lines):
    head = "UsageDateTime,PreTaxCost,Currency,SubscriptionGuid,SubscriptionName,ResourceGroup,MeterCategory,InstanceId\n"
    return (head + "".join(lines)).encode()


def test_two_subscriptions_exported_to_two_folders_both_land_in_the_month_without_counting_one_twice():
    pq = pytest.importorskip("pyarrow.parquet")
    a, b = "costlensstrg/CUR-costlens/", "costlensstrg/CUR-credits/"
    sponsorship, credits = "a54bc50d-aed4-4161-811c-f62db29603ad", "11111111-2222-3333-4444-555555555555"
    files = {a + "20261201-20261231/r1/part_0.csv": ("Fri, 18 Dec 2026 08:00:00 GMT", csv_two([f"12/01/2026,10,INR,{sponsorship},Sponsorship,costlens,Storage,/s/x/y/a\n"]))}
    blobs, s3 = FakeBlobs(files), FakeS3()
    one = ax.config(json.dumps({"storage_account": "costlensstrg", "container": "costlensstrg", "prefix": a, "bucket": "costlens-lake-azure-123456789012"}))
    assert one["prefixes"] == [a] and one["prefix"] == a
    ax.sync(blobs, s3, one, "123456789012")
    first_mark = json.loads(s3.objects["azure/state.json"])["2026-12"]
    both = ax.config(json.dumps({"storage_account": "costlensstrg", "container": "costlensstrg", "prefix": f"{a}, {b}", "bucket": "costlens-lake-azure-123456789012"}))
    assert both["prefixes"] == [a, b]
    assert ax.sync(blobs, s3, both, "123456789012")["copied"] == []  # the second folder is still empty: the month is not copied again
    assert json.loads(s3.objects["azure/state.json"])["2026-12"] == first_mark
    files[b + "20261201-20261231/q1/part_0.csv"] = ("Sat, 19 Dec 2026 08:00:00 GMT", csv_two([
        f"12/02/2026,7,INR,{credits},Credits,aks-rg,Azure Kubernetes Service,/s/x/y/aks\n",
        f"12/02/2026,99,INR,{sponsorship},Sponsorship,costlens,Storage,/s/x/y/a\n"]))  # this export also holds Sponsorship, and is newer
    done = ax.sync(blobs, s3, both, "123456789012")
    assert done == {"months": 1, "copied": [{"month": "2026-12", "rows": 2, "files": 2}]}
    table = pq.read_table(io.BytesIO(s3.objects["azure/cost/2026-12.parquet"])).to_pylist()
    assert sorted((r["subscription_id"], r["cost"]) for r in table) == [(credits, "7.0000000000"), (sponsorship, "99.0000000000")]  # Sponsorship once, from the newer run
    for bad in (f"{a},{a}", "costlensstrg, costlensstrg/CUR-x", ",".join(f"p{i}" for i in range(11)), f"{a},../x"):
        with pytest.raises(ax.AzureExportError):
            ax.config(json.dumps({"storage_account": "costlensstrg", "container": "costlensstrg", "prefix": bad, "bucket": "costlens-lake-azure-123456789012"}))
