"""The Google Cloud workspace: the GCP bill read with the typed queries, the overview's sums, and every other page refused."""
import threading
from datetime import date

import pytest

from costlens.query import gcp_costs as gc
from costlens.query.athena import AthenaBackend

TODAY = date(2026, 12, 24)
PROJECT = "my-shop-123"


@pytest.fixture
def gcp():
    from costlens import clouds
    token = clouds.CLOUD.set("gcp")
    yield
    clouds.CLOUD.reset(token)


class GcpAthena:
    def __init__(self, scope, data=True):
        from tests.test_scoped_athena import Athena
        self.base, self.sql, self.data = Athena(scope), [], data

    def __getattr__(self, name):
        return getattr(self.base, name)

    def start_query_execution(self, **kwargs):
        self.sql.append(kwargs["QueryString"])
        return self.base.start_query_execution(**kwargs)

    def get_query_results(self, **kwargs):
        sql = self.sql[-1]
        if "max(project_name)" in sql:
            columns, rows = ["project", "name", "currency", "lines"], ([[PROJECT, "My Shop", "INR", "10"], ["(no project)", "", "INR", "2"]] if self.data else [])
        elif "map_keys" in sql:
            columns, rows = ["k", "n"], [["team", "3"], ["Bad Key!", "2"]]
        elif "AS period" in sql:
            columns, rows = ["period", "first_day", "data_through", "rows"], [["2026-12", "2026-12-01", "2026-12-23", "40"]]
        else:
            columns, rows = ["bucket", "group_key", "nanos", "invalid_rows", "observed_days"], [["Total", "Compute Engine", "12340000000", "0", "2026-12-01,2026-12-02"]]
        return {"ResultSet": {"ResultSetMetadata": {"ColumnInfo": [{"Name": c} for c in columns]},
                              "Rows": [{"Data": [{"VarCharValue": v} for v in row]} for row in [columns, *rows]]}}


def lake(data=True, gcp_table=True):
    from costlens.query.athena import AthenaScope
    from tests.test_scoped_athena import Glue, scope_dict
    raw = scope_dict()
    if gcp_table:
        raw["tables"]["gcp"], raw["locations"]["gcp"] = "gcp_cost", "s3://costlens-lake-gcp-123456789012/gcp/cost/"
    scope = AthenaScope.from_dict(raw)
    return AthenaBackend(scope, GcpAthena(scope, data), Glue(scope), sleep=lambda _: None)


def backend():
    from costlens.query.gcp_backend import GcpBackend
    return GcpBackend.from_aws(lake(), TODAY)


def test_the_workspace_is_read_from_the_copied_export():
    from costlens.query.gcp_backend import GcpBackend
    b = backend()
    assert b.scope.accounts == ("(no project)", PROJECT) and b.scope.account_names[PROJECT] == "My Shop" and b.currency == "INR"
    assert b.scope.tag_keys == ("team",)  # a label key Athena cannot name safely is left out
    with pytest.raises(LookupError, match="not connected"):
        GcpBackend.from_aws(lake(gcp_table=False), TODAY)
    with pytest.raises(LookupError, match="no cost has been copied"):
        GcpBackend.from_aws(lake(data=False), TODAY)


def test_a_query_reads_only_the_gcp_table_after_credits(gcp):
    b = backend()
    result = b.query({"start": "2026-12-01", "end": "2026-12-24", "granularity": "total", "group_by": "account", "filters": {"account": [PROJECT], "tag:team": ["data"]}})
    sql = b.athena.sql[-1]
    assert result["status"] == "ok" and result["total_display"] == "₹12.34" and result["currency"] == "INR"
    assert '"gcp_cost"' in sql and "line_item" not in sql and "currency <> 'INR'" in sql and "json_parse(labels)" in sql
    assert "CAST(credits AS DECIMAL" not in sql and "nullif(credits, '')" in sql  # after credits by default
    assert result["summary"].startswith("Cost after credits")
    b.query({"start": "2026-12-01", "end": "2026-12-24", "granularity": "total", "group_by": None, "credits": "exclude"})
    assert "credits" not in b.athena.sql[-1].split("FROM")[0]
    assert "no amortized cost" in b.query({"start": "2026-12-01", "end": "2026-12-24", "metric": "amortized", "group_by": None})["reason"]
    with pytest.raises(PermissionError):
        b.query({"start": "2026-12-01", "end": "2026-12-24", "group_by": None, "filters": {"account": ["someone-elses"]}})


def test_gcp_words_and_no_resource_group(gcp):
    from costlens.query.model import CostQuery, QueryError, dimension_label
    assert dimension_label("account") == "Project" and dimension_label("usage_type") == "SKU"
    with pytest.raises(QueryError):
        CostQuery.from_dict({"start": "2026-12-01", "end": "2026-12-18", "group_by": "resource_group"})


def test_every_tool_but_the_bill_is_refused_and_the_data_page_says_gcp(gcp):
    from costlens.agent.cloud_tools import dispatch
    from costlens.query import cloud_dashboard
    b = backend()
    for name, arguments in (("list_opportunities", {"account": ""}), ("dashboard_governance", {}), ("dashboard_azure", {"period": "mtd"}),
                            ("dashboard_stopped", {}), ("dashboard_checks", {"items": [], "action": "stop"}), ("dashboard_prices", {"wanted": []})):
        with pytest.raises(PermissionError, match="not available for Google Cloud"):
            dispatch(b, name, arguments)
    status = cloud_dashboard.status(b)
    assert [s["key"] for s in status["sources"]] == ["gcp_cost"] and status["cloud"] == "gcp" and status["currency"] == "INR"
    assert "Nothing is written to Google Cloud" in status["permissions"]["detail"]
    aws = cloud_dashboard.status(lake())
    assert {s["key"]: s["purpose"] for s in aws["sources"]}["gcp_cost"] == "Google Cloud billing, shown only in the GCP workspace"


class FakeBackend:
    def __init__(self, tables):
        self.scope = type("Scope", (), {"tables": tables})()
        self.sql = []

    def _table(self, source):
        assert source == "gcp"
        return '"costlens_lake"."gcp_cost"'

    _nanos = staticmethod(AthenaBackend._nanos)

    def _execute(self, source, sql, parameters):
        assert source == "gcp" and parameters == []
        self.sql.append(sql)
        if "count(*) AS lines" in sql:
            return [{"currency": "INR", "through": "2026-12-23", "cur": "800000000000", "prev": "500000000000", "gross": "1000000000000",
                     "credit_promotion": "-150000000000", "credit_sustained": "-50000000000", "credit_commitment": "0", "credit_other": "0",
                     "lines": "5"}], {"query_execution_id": "q1"}
        if "row_number()" in sql:
            return [{"dim": "project", "k": "My Shop", "cur": "800000000000", "prev": "500000000000"}], {"query_execution_id": "q3"}
        if "resource_name, resource_id" in sql:
            return [{"resource_name": "web-1", "resource_id": "//compute.googleapis.com/x/web-1", "project": "My Shop", "service": "Compute Engine",
                     "location": "asia-south1", "n": "600000000000", "last_day": "2026-12-23"}], {"query_execution_id": "q4"}
        return [{"day": "2026-12-23", "service": "Compute Engine", "n": "800000000000"}], {"query_execution_id": "q2"}


def test_the_overview_sums_net_of_credits_and_names_the_credits():
    assert gc.athena_facts(FakeBackend({"cur": "cur"}), "mtd", TODAY) == {"connected": False}
    b = FakeBackend({"cur": "cur", "gcp": "gcp_cost"})
    facts = gc.athena_facts(b, "mtd", TODAY)
    assert all('"gcp_cost"' in q and "azure" not in q and "line_item" not in q for q in b.sql)
    report = gc.report(facts, "mtd", TODAY)
    assert report["status"] == "ok" and report["total"] == "₹800.00" and report["gross"] == "₹1,000.00"
    credit = next(k for k in report["kpis"] if k["label"] == "Credits")
    assert credit["value"] == "₹200.00" and "free trial" in credit["sub"]
    assert report["credits"][0] == {"name": "Free trial and free tier", "amount": "₹150.00"}
    assert report["resources"][0]["project"] == "My Shop" and report["breakdowns"]["project"]["rows"][0]["name"] == "My Shop"
    assert gc.report({"connected": False}, "mtd", TODAY)["status"] == "not_connected"


def test_the_server_refuses_every_page_not_built_for_gcp(tmp_path):
    from costlens.server import serve
    from tests.test_server import call
    httpd = serve(str(tmp_path / "t.sqlite"), "127.0.0.1", 0)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    try:
        port, gcp_header = httpd.server_address[1], {"X-CostLens-Cloud": "gcp"}
        for path in ("/api/kpi-goals", "/api/budgets/detail", "/api/azure?period=mtd", "/api/activity"):
            status, body, _ = call(port, "GET", path, headers=gcp_header)
            assert status == 404 and "not available for Google Cloud" in body["error"], path
        status, body, _ = call(port, "GET", "/api/gcp?period=mtd", headers=gcp_header)
        assert status == 200 and body["status"] == "not_connected"
        assert call(port, "GET", "/api/gcp?period=forever", headers=gcp_header)[0] == 400
    finally:
        httpd.shutdown()
        httpd.server_close()


def test_saved_items_belong_to_their_own_cloud(tmp_path):
    from costlens import clouds
    from costlens.store import connect
    conn = connect(str(tmp_path / "s.sqlite"))
    items = [{"id": 1}, {"id": 2}, {"id": 3}]
    for cloud, item in (("azure", 2), ("gcp", 3)):
        token = clouds.CLOUD.set(cloud)
        try:
            clouds.mark(conn, "report", item)
        finally:
            clouds.CLOUD.reset(token)
    seen = {}
    for cloud in clouds.CLOUDS:
        token = clouds.CLOUD.set(cloud)
        try:
            seen[cloud] = [i["id"] for i in clouds.keep(conn, "report", items)]
        finally:
            clouds.CLOUD.reset(token)
    assert seen == {"aws": [1], "azure": [2], "gcp": [3]}


def test_the_gcp_agent_reads_only_the_gcp_bill_in_googles_words(gcp, monkeypatch):
    from costlens.agent import cloud_runtime
    from costlens.agent.cloud_tools import dispatch, gcp_specs
    specs = {s["name"]: s for s in gcp_specs()}
    assert set(specs) == {"query_costs", "data_coverage"} and "project" in specs["query_costs"]["description"]
    assert "resource_group" not in specs["query_costs"]["input_schema"]["properties"]["group_by"]["enum"]
    prompt = cloud_runtime.gcp_prompt(cloud_runtime.GCP)
    assert "Google Cloud, never AWS or Azure" in prompt and "FinOps tool for AWS" not in prompt
    b = backend()
    found = dispatch(b, "query_costs", {"kind": "explore", "start": "2026-12-01", "end": "2026-12-24", "metric": "unblended", "granularity": "total",
                                        "group_by": "account", "filters": [], "top_n": 8, "compare_start": "", "compare_end": "", "credits": "exclude"})
    assert found["status"] == "ok" and '"gcp_cost"' in b.athena.sql[-1]
    seen = {}

    def investigate(conn, client, question, previous, **kw):
        seen.update(specs=[s["name"] for s in kw["tool_specs"]], prompt=kw["system_prompt"])
        return {"status": "ok", "answer": "x", "trace": [], "tokens": 0, "input_tokens": 0, "output_tokens": 0, "turns": 1}
    monkeypatch.setattr(cloud_runtime, "investigate", investigate)
    result = cloud_runtime._invoke({"operation": "ask", "question": "Cost by project last month"}, tools=type("T", (), {"initialize": lambda self: None})(), client=type("C", (), {"model": "m"})())
    assert seen["specs"] == ["query_costs", "data_coverage"] and "Google Cloud specialist" in seen["prompt"]
    assert "Google Cloud" in result["mode"]["label"]


def test_dashboards_and_groups_use_googles_words(gcp):
    from costlens.agent import boards, dashboard_plan
    from costlens.query import virtual_tags
    assert virtual_tags.fields()["account"] == "Project ID" and "resource_group" not in virtual_tags.fields()
    assert [b["id"] for b in boards.listing("gcp")] == list(boards.GCP_BOARDS) and "project" in boards.listing("gcp")[1]["text"]
    assert dashboard_plan._dimensions("cost by project last month", dashboard_plan.Vocabulary([], {}, [], [], {}), []) == ["account"]
    assert dashboard_plan._dimensions("cost by sku last month", dashboard_plan.Vocabulary([], {}, [], [], {}), []) == ["usage_type"]
    assert "GCP" not in (dashboard_plan._other_cloud("aws cost last month") or "") and "AWS button" in dashboard_plan._other_cloud("aws cost last month")


def test_before_the_first_export_rows_the_workspace_opens_and_says_it_is_waiting(tmp_path, monkeypatch):
    from costlens import cloud_app
    from costlens.query.gcp_backend import NO_DATA
    from costlens.server import serve
    from tests.test_server import call

    def waiting(*_, **__):
        raise cloud_app.CloudUnavailable(NO_DATA)
    monkeypatch.setattr(cloud_app, "enabled", lambda: True)
    monkeypatch.setattr(cloud_app, "status", waiting)
    monkeypatch.setattr(cloud_app, "gcp_facts", waiting)
    monkeypatch.setattr(cloud_app, "gcp_currency", lambda: None)
    httpd = serve(str(tmp_path / "t.sqlite"), "127.0.0.1", 0)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    try:
        port, gcp_header = httpd.server_address[1], {"X-CostLens-Cloud": "gcp"}
        status, body, _ = call(port, "GET", "/api/status", headers=gcp_header)
        assert status == 200 and body["state"] == "waiting" and body["periods"] == [] and "no cost has been copied" in body["waiting"]
        status, body, _ = call(port, "GET", "/api/gcp?period=mtd", headers=gcp_header)
        assert status == 200 and body["status"] == "no_data" and "have arrived" in body["reason"]
    finally:
        httpd.shutdown()
        httpd.server_close()
