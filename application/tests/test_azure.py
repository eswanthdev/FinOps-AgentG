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
def test_the_azure_page_shows_rupees_and_aws_goes_back_to_dollars(page, app_url):  # noqa: F811
    asked = []

    def answer(route):
        period = route.request.url.split("period=")[1]
        asked.append(period)
        route.fulfill(status=200, content_type="application/json", body=json.dumps(az.report(facts(), period, TODAY)))
    page.route("**/api/azure?*", answer)
    page.goto(app_url)
    page.wait_for_load_state("networkidle")
    page.locator("#cloudSwitch").get_by_role("button", name="Azure").click()
    root = page.locator("#azurePage")
    root.get_by_text("₹1,000.00").first.wait_for()
    assert root.locator(".kpi").count() == 4 and root.locator('[data-section="daily"] svg').count() >= 1
    assert "₹" in root.locator('[data-section="daily"]').inner_text() and "$" not in root.locator('[data-section="split"]').inner_text()
    root.get_by_role("button", name="Resource group").click()
    assert root.locator('[data-section="split"] tbody tr').first.inner_text().startswith("web")
    root.get_by_role("button", name="Resource", exact=True).click()
    assert root.locator('[data-section="split"] tbody tr:visible').count() == 5
    root.get_by_role("button", name="Show all 11 resources").click()
    assert root.locator('[data-section="split"] tbody tr:visible').count() == 11
    root.get_by_role("button", name="Last month").click()
    root.locator(".ai-period.active").get_by_text("Last month").wait_for()
    assert asked == ["mtd", "last_month"]
    for width in (1440, 390):
        page.set_viewport_size({"width": width, "height": 900})
        page.wait_for_timeout(300)
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth + 1")
        if os.environ.get("SHOTS"):
            page.screenshot(path=f"{os.environ['SHOTS']}/azure-{width}.png", full_page=True)
    page.set_viewport_size({"width": 1440, "height": 900})
    page.locator("#cloudSwitch").get_by_role("button", name="AWS").click()
    assert page.evaluate("window.CostCharts.money(12345)") == "$123.45"
    assert not page.errors if hasattr(page, "errors") else True
