"""The SaaS workspace: each vendor's reader against the shape of its billing API, FOCUS files, keeping days, and what the pages show."""
import gzip
import io
import json
import threading
import urllib.error
import urllib.parse
import urllib.request
from datetime import date, datetime, timedelta, timezone

import pytest

from costlens import clouds
from costlens.ingest import saas as src
from costlens.query import saas as view
from costlens.store import connect

NOW = datetime(2026, 12, 25, 10, tzinfo=timezone.utc)


class Answer(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *_):
        return False


def opener_for(pages: dict, seen: list):
    """Answers by path (the host and path for other hosts); a list answers in turn; bytes are sent as they are."""
    def opener(request, timeout=None):
        url = urllib.parse.urlsplit(request.full_url)
        seen.append((request.get_method(), url.netloc + url.path, urllib.parse.parse_qs(url.query), dict(request.header_items()), request.data))
        found = pages.get(url.path, pages.get(url.netloc + url.path, 404))
        doc = found.pop(0) if isinstance(found, list) else found
        if isinstance(doc, int):
            raise urllib.error.HTTPError(request.full_url, doc, "no", {}, io.BytesIO(b"{}"))
        return Answer(doc if isinstance(doc, bytes) else json.dumps(doc).encode())
    return opener


FOCUS = """\ufeffChargePeriodStart,ChargePeriodEnd,ChargeCategory,ServiceName,SkuMeter,ResourceName,ConsumedQuantity,ConsumedUnit,BilledCost,ListCost,BillingCurrency,CommitmentDiscountId
2026-12-20T00:00:00Z,2026-12-21T00:00:00Z,Usage,Delivery,Bandwidth Europe,www,1000,GB,80.5,100,EUR,
2026-12-20T00:00:00Z,2026-12-21T00:00:00Z,Usage,Delivery,Bandwidth Europe,www,500,GB,40.25,50,EUR,
2026-12-21T00:00:00Z,2026-12-22T00:00:00Z,Usage,Compute,Edge compute,api,10,hours,5,,EUR,cd-1
2026-12-21T00:00:00Z,2026-12-22T00:00:00Z,Tax,Tax,VAT,,,,20,,EUR,
2026-12-21T00:00:00Z,2026-12-22T00:00:00Z,Credit,Delivery,Promotional credit,,,,-10,,EUR,
"""


def test_focus_rows_keep_meters_quantities_and_what_paid_and_leave_taxes_out():
    rows = src.from_focus(FOCUS)
    assert len(rows) == 4
    assert rows[0] == {"day": "2026-12-20", "product": "Delivery", "meter": "Bandwidth Europe", "resource": "www", "unit": "GB", "quantity": 1000.0,
                       "nanos": 80_500_000_000, "list_nanos": 100_000_000_000, "currency": "EUR", "paid_from": ""}
    assert rows[2]["paid_from"] == "commitment" and rows[3]["paid_from"] == "credit" and rows[3]["nanos"] == -10 * 10**9


def test_elastic_reads_each_deployment_by_day_from_v1_when_v2_is_not_there():
    items = {"costs": {"total": 3.1, "dimensions": []},
             "resources": [{"kind": "elasticsearch", "name": "aws.es.datahot.i3", "sku": "x", "hours": 24, "instance_count": 2, "price": 2.5}],
             "data_transfer_and_storage": [{"name": "Data inter-node", "type": "data_internode", "quantity": {"value": 12, "formatted_value": "12.5 GB"}, "cost": 0.4},
                                           {"name": "Snapshot API requests", "type": "storage_api", "quantity": {"value": 9000, "formatted_value": "9,000 requests"}, "cost": 0.2}]}
    seen = []
    opener = opener_for({"/api/v2/billing/organizations/org-1/costs/instances": 404,
                         "/api/v1/billing/costs/org-1/deployments": {"deployments": [{"deployment_id": "d1", "deployment_name": "logs-prod"}]},
                         "/api/v1/billing/costs/org-1/deployments/d1/items": items}, seen)
    rows = src.elastic({"organization_id": "org-1", "api_key": "k"}, date(2026, 12, 23), date(2026, 12, 25), opener)
    assert len(rows) == 6 and {r["day"] for r in rows} == {"2026-12-23", "2026-12-24"}
    cap = next(r for r in rows if r["unit"] == "hours")
    assert cap["meter"] == "Capacity: aws.es.datahot.i3" and cap["resource"] == "logs-prod" and cap["nanos"] == 2_500_000_000
    internode = next(r for r in rows if r["meter"] == "Data inter-node")
    assert (internode["quantity"], internode["unit"]) == (12.5, "GB")
    assert next(r for r in rows if r["meter"] == "Snapshot API requests")["quantity"] == 9000
    assert seen[0][3]["Authorization"] == "ApiKey k" and seen[-1][2]["from"] == ["2026-12-24T00:00:00Z"]


def test_datadog_keeps_what_the_commitment_covered_apart_from_on_demand():
    doc = {"data": [{"attributes": {"date": "2026-12-24T00:00:00+00:00", "org_name": "acme", "charges": [
        {"product_name": "logs_indexed_15day", "charge_type": "committed", "cost": 40.0},
        {"product_name": "logs_indexed_15day", "charge_type": "on_demand", "cost": 12.5},
        {"product_name": "logs_indexed_15day", "charge_type": "total", "cost": 52.5}]}}]}
    seen = []
    rows = src.datadog({"site": "datadoghq.eu", "api_key": "a", "app_key": "b"}, date(2026, 12, 1), date(2026, 12, 25), opener_for({"/api/v2/usage/estimated_cost": doc}, seen))
    assert [(r["paid_from"], r["nanos"]) for r in rows] == [("commitment", 40 * 10**9), ("on demand", 12_500_000_000)]
    assert seen[0][1] == "api.datadoghq.eu/api/v2/usage/estimated_cost" and seen[0][2]["end_date"] == ["2026-12-24"]
    assert seen[0][3]["Dd-api-key"] == "a"
    with pytest.raises(src.VendorError):
        src.datadog({"site": "evil.example/x?", "api_key": "a", "app_key": "b"}, date(2026, 12, 1), date(2026, 12, 25), opener_for({}, []))


def test_snowflake_runs_one_fixed_query_waits_for_it_and_reads_every_partition():
    meta = {"rowType": [{"name": n} for n in ("USAGE_DATE", "ACCOUNT_NAME", "RATING_TYPE", "SERVICE_TYPE", "USAGE_TYPE", "USAGE", "CURRENCY",
                                                "USAGE_IN_CURRENCY", "BALANCE_SOURCE")], "partitionInfo": [{}, {}]}
    seen = []
    opener = opener_for({"/api/v2/statements": {"statementHandle": "h1", "message": "Asynchronous execution in progress."},
                         "/api/v2/statements/h1": [{"statementHandle": "h1", "resultSetMetaData": meta,
                                                    "data": [["2026-12-24", "PROD", "compute", "WAREHOUSE_METERING", "compute", "10.5", "USD", "31.50", "capacity"]]},
                                                   {"data": [["2026-12-24", "PROD", "data_transfer", "DATA_TRANSFER", "data transfer", "0.2", "USD", "4.00", "overage"]]}]}, seen)
    rows = src.snowflake({"account": "acme-prod", "token": "t", "warehouse": "WH"}, date(2026, 12, 20), date(2026, 12, 25), opener, sleep=lambda s: None)
    assert [(r["product"], r["meter"], r["unit"], r["quantity"], r["nanos"], r["paid_from"]) for r in rows] == [
        ("compute", "warehouse metering", "credits", 10.5, 31_500_000_000, "commitment"), ("data transfer", "data transfer", "TB", 0.2, 4 * 10**9, "on demand")]
    body = json.loads(seen[0][4])
    assert "USAGE_IN_CURRENCY_DAILY" in body["statement"] and "'2026-12-20'" in body["statement"] and body["warehouse"] == "WH"
    assert seen[0][3]["X-snowflake-authorization-token-type"] == "PROGRAMMATIC_ACCESS_TOKEN" and seen[-1][2]["partition"] == ["1"]
    with pytest.raises(src.VendorError):
        src.snowflake({"account": "x.example.com/evil?", "token": "t"}, date(2026, 12, 20), date(2026, 12, 25), opener_for({}, []))


def test_mongodb_asks_for_a_focus_report_of_each_invoice_and_reads_the_days_asked():
    csv = FOCUS.replace("2026-12-20", "2026-11-30").encode()
    seen = []
    opener = opener_for({"/api/oauth/token": {"access_token": "tok"},
                         "/api/atlas/v2/orgs/o1/associatedInvoices": [{"associatedInvoices": [{"invoiceId": "i1"}]}, {"associatedInvoices": []}],
                         "/api/atlas/v2/orgs/o1/invoices/i1/reports": {"reportId": "r1", "state": "PENDING"},
                         "/api/atlas/v2/orgs/o1/invoices/i1/reports/r1": [{"state": "RUNNING"}, {"state": "SUCCEEDED", "downloadUrl": "https://files.example/r1.csv"}],
                         "files.example/r1.csv": gzip.compress(csv)}, seen)
    rows = src.mongodb({"org_id": "o1", "client_id": "c", "client_secret": "s"}, date(2026, 11, 30), date(2026, 12, 22), opener, sleep=lambda s: None)
    assert {r["day"] for r in rows} == {"2026-11-30", "2026-12-21"} and len(rows) == 4
    assert seen[0][3]["Authorization"].startswith("Basic ") and json.loads(seen[2][4]) == {"reportType": "FOCUS", "reportFormat": "CSV", "formatSpecVersion": "1.3"}
    download = next(s for s in seen if s[1] == "files.example/r1.csv")
    assert "Authorization" not in download[3]  # the signed link gets no key


def test_reading_once_a_day_and_keeping_errors_without_the_key(tmp_path):
    conn = connect(tmp_path / "s.sqlite")
    calls = []
    def reader(creds, start, end):
        calls.append((start, end))
        return [src._row("2026-12-24", "p", "m", "r", "GB", 1, 2, "USD")]
    src.refresh(conn, NOW, vendors=["elastic"], readers={"elastic": reader}, keys={"elastic": {"organization_id": "o"}})
    src.refresh(conn, NOW + timedelta(hours=5), vendors=["elastic"], readers={"elastic": reader}, keys={"elastic": {"organization_id": "o"}})
    src.refresh(conn, NOW + timedelta(hours=21), vendors=["elastic"], readers={"elastic": reader}, keys={"elastic": {"organization_id": "o"}})
    assert [(e - s).days for s, e in calls] == [90, 7]  # the first read goes back 90 days, the next a day later 7 (Elastic)
    def refused(creds, start, end):
        raise src.VendorError("the key was refused")
    src.refresh(conn, NOW, vendors=["datadog"], readers={"datadog": refused}, keys={"datadog": {}})
    with clouds.bill("USD"):
        states = {v["vendor"]: v for v in view.status(conn)}
    assert states["elastic"]["state"] == "ok" and states["datadog"]["state"] == "error" and states["datadog"]["error"] == "the key was refused"


def test_upload_names_the_vendor_replaces_its_days_and_refuses_what_is_not_focus(tmp_path):
    conn = connect(tmp_path / "u.sqlite")
    done = src.upload(conn, "Fastly CDN", FOCUS, NOW)
    assert done["vendor"] == "file-fastly-cdn" and done["rows"] == 3  # the two bandwidth lines of one day and meter add up
    again = src.upload(conn, "Fastly CDN", FOCUS.split("\n2026-12-21")[0], NOW)  # one day only: that day is replaced, the other kept
    assert again["rows"] == 1 and conn.execute("SELECT COUNT(*) FROM saas_costs WHERE vendor = 'file-fastly-cdn'").fetchone()[0] == 3
    with pytest.raises(src.VendorError, match="no FOCUS rows"):
        src.upload(conn, "Other", "a,b\n1,2\n", NOW)
    with pytest.raises(src.VendorError, match="5 MB"):
        src.upload(conn, "Big", "x" * (src.MAX_UPLOAD + 1), NOW)


def test_view_keeps_currencies_apart_and_shows_meters_by_kind_with_unit_prices(tmp_path):
    conn = connect(tmp_path / "v.sqlite")
    rows = []
    for i in range(14):
        d = date(2026, 12, 25) - timedelta(days=i)
        rows += [src._row(d, "data transfer and storage", "Data inter-node", "logs-prod", "GB", 100, 3.2 if i >= 7 else 6.4, "USD"),
                 src._row(d, "elasticsearch", "Capacity: hot", "logs-prod", "hours", 24, 10, "USD")]
    src.save(conn, "elastic", "Elastic Cloud", "api", date(2026, 12, 1), date(2026, 12, 26), rows, NOW)
    src.upload(conn, "Fastly", FOCUS, NOW)
    with clouds.bill("USD"):
        v = view.view(conn, 30, date(2026, 12, 25))
        e = view.view(conn, 30, date(2026, 12, 25), "elastic")
    assert [t["currency"] for t in v["totals"]] == ["USD", "EUR"] and v["totals"][1]["total"].startswith("€")
    transfer = next(k for k in v["kinds"] if k["kind"] == "data transfer")
    assert [x["name"] for x in transfer["vendors"]] == ["Elastic Cloud"]  # the EUR vendor is not added into the USD view
    internode = next(m for m in v["meters"] if m["meter"] == "Data inter-node")
    assert internode["quantity"] == 1400 and internode["unit_price"] == "$0.048" and internode["kind"] == "data transfer"
    moved = {m["meter"]: m["text"] for m in v["movers"]}
    assert "the 7 days before" in moved["Data inter-node"] and "new this week" in moved["Bandwidth Europe"]
    assert [s["name"] for s in e["chart"]["series"]] == ["Capacity: hot", "Data inter-node"]
    assert view.kind("data transfer and storage", "Snapshot storage size", "GB-month") == "storage"
    assert view.kind("data transfer and storage", "Snapshot API requests", "requests") == "requests"
    assert view.kind("Datadog", "logs_indexed_15day") == "ingest" and view.kind("Datadog", "infra_host") == "compute"


def test_the_routes_answer_with_nothing_connected_and_with_the_sample_that_never_touches_real_data(tmp_path, monkeypatch):
    monkeypatch.setattr("tempfile.tempdir", str(tmp_path))
    from costlens.server import serve
    httpd = serve(str(tmp_path / "real.sqlite"), "127.0.0.1", 0)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{httpd.server_address[1]}"
    try:
        with urllib.request.urlopen(base + "/api/saas?days=30") as r:
            doc = json.loads(r.read())
        assert not doc["view"]["has_data"] and {v["state"] for v in doc["vendors"]} == {"not_connected"}
        with urllib.request.urlopen(base + "/api/saas?days=30&sample=1") as r:
            doc = json.loads(r.read())
        assert doc["sample"] and doc["view"]["has_data"] and {v["name"] for v in doc["view"]["vendors"]} == {"Snowflake", "Datadog", "Fastly", "Elastic Cloud", "MongoDB Atlas"}
        assert doc["view"]["on_demand"] and any(k["kind"] == "data transfer" for k in doc["view"]["kinds"])
        with urllib.request.urlopen(base + "/api/saas?days=30&vendor=elastic&sample=1") as r:
            assert json.loads(r.read())["view"]["movers"][0]["meter"] == "Data inter-node"
        with pytest.raises(urllib.error.HTTPError) as bad:
            urllib.request.urlopen(base + "/api/saas?vendor=../x")
        assert bad.value.code == 400
        request = urllib.request.Request(base + "/api/saas/upload", data=json.dumps({"name": "Fastly", "csv": FOCUS}).encode(),
                                         headers={"Content-Type": "application/json"}, method="POST")
        with urllib.request.urlopen(request) as r:
            assert json.loads(r.read())["uploaded"]["vendor"] == "file-fastly"
        real = connect(tmp_path / "real.sqlite")
        assert {r[0] for r in real.execute("SELECT DISTINCT vendor FROM saas_costs")} == {"file-fastly"}  # the sample stayed in its own file
        import costlens.server as server_module
        server_module._HOME.clear()  # the first page is kept five minutes, across tests too
        with urllib.request.urlopen(base + "/api/home") as r:
            assert next(d for d in json.loads(r.read())["workspaces"] if d["workspace"] == "saas")["state"] == "connected"
    finally:
        httpd.shutdown()
