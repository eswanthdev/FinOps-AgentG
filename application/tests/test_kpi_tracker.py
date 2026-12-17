"""The AWS KPI list: the right billing lines in each sum, the published formulas, and goals that people set. All amounts are invented."""
import json
from datetime import date
from types import SimpleNamespace

import pytest

from costlens.query import kpi_tracker, kpis
from costlens.query.athena import AthenaBackend
from tests.test_ui import app_url, browser, page, pytestmark as needs_browser

DAY = date(2026, 12, 16)
USD = 1_000_000_000
COLUMNS = {**dict.fromkeys(("line_item_product_code", "line_item_usage_type", "line_item_operation", "product_instance_type", "line_item_line_item_type", "line_item_resource_id", "pricing_unit",
                            "product_servicecode", "savings_plan_savings_plan_a_r_n", "reservation_reservation_a_r_n", "savings_plan_offering_type", "line_item_currency_code", "line_item_usage_account_id"), "string"),
           **dict.fromkeys(("pricing_public_on_demand_cost", "line_item_unblended_cost", "savings_plan_savings_plan_effective_cost", "savings_plan_total_commitment_to_date", "savings_plan_used_commitment",
                            "reservation_effective_cost", "line_item_usage_amount"), "double"),
           "product": "map<string,string>", "resource_tags": "map<string,string>", "line_item_usage_start_date": "timestamp"}


def backend(execute):
    made = object.__new__(AthenaBackend)
    made.scope = SimpleNamespace(accounts=("1",), tag_keys=("user_team",), tables={"cur": "cur"}, max_rows=1000)
    made._tables, made.virtual, made._table, made._execute = {"cur": (COLUMNS, ["billing_period"])}, {}, lambda source: "cur", execute
    return made


def line(code, usage, cost, day="2026-11-03", kind="Usage", op="RunInstances", size="", resource="r", unit="Hrs", listed=None, quantity=1, product=None, team=None, **more):
    return {**dict.fromkeys(COLUMNS), "line_item_product_code": code, "product_servicecode": code, "line_item_usage_type": usage, "line_item_operation": op, "product_instance_type": size, "line_item_line_item_type": kind,
            "line_item_resource_id": resource, "pricing_unit": unit, "product": product or {}, "resource_tags": {"user_team": team} if team else {}, "pricing_public_on_demand_cost": cost if listed is None else listed,
            "line_item_unblended_cost": cost, "line_item_usage_amount": quantity, "line_item_usage_start_date": day + " 05:00:00", "line_item_usage_account_id": "1", **more}


def read(lines, group=""):
    """Runs the Athena query on a small table."""
    duckdb, sqlglot = pytest.importorskip("duckdb"), pytest.importorskip("sqlglot")
    db, kinds = duckdb.connect(), {"string": "VARCHAR", "double": "DOUBLE", "timestamp": "TIMESTAMP", "map<string,string>": "MAP(VARCHAR, VARCHAR)"}
    db.execute("CREATE TABLE cur (" + ", ".join(f"{c} {kinds[k]}" for c, k in COLUMNS.items()) + ", billing_period VARCHAR)")
    for row in lines:
        values = [x for v in row.values() for x in ((list(v), list(v.values())) if isinstance(v, dict) else (v,))]
        db.execute("INSERT INTO cur SELECT " + ", ".join("map(?, ?)" if k.startswith("map") else "?" for k in COLUMNS.values()) + ", ?", [*values, row["line_item_usage_start_date"][:7]])

    def execute(source, sql, params):
        for p in params:  # Athena parameters are SQL literals
            sql = sql.replace("?", p, 1)
        found = db.execute(sqlglot.transpile(sql, read="athena", write="duckdb")[0])
        names = [d[0] for d in found.description]
        return [{n: None if v is None else str(v) for n, v in zip(names, row)} for row in found.fetchall()], {}
    facts = kpi_tracker.athena_facts(backend(execute), group, DAY)
    return facts, {(r["group"], r["month"]): {k: v / USD for k, v in r.items() if k in kpi_tracker.SUMS or k in ("gp2_saving", "snap_old")} | {k: r[k] for k in kpi_tracker.COUNTS} for r in facts["rows"]}


INTEL, AMD, ARM = ({"physical_processor": p, "operating_system": "Linux"} for p in ("Intel Xeon Family", "AMD EPYC 7571", "AWS Graviton2 Processor"))


def test_ec2_lines_land_in_the_right_sums():
    _, r = read([line("AmazonEC2", "BoxUsage:t2.nano", 10, size="t2.nano", product=INTEL), line("AmazonEC2", "BoxUsage:m5a.large", 20, size="m5a.large", product=AMD),
                 line("AmazonEC2", "BoxUsage:t4g.nano", 30, size="t4g.nano", product=ARM), line("AmazonEC2", "SpotUsage:m5.large", 4, listed=10, size="m5.large", product=INTEL),
                 line("AmazonEC2", "BoxUsage:m5.large", 8, size="m5.large", product={**INTEL, "operating_system": "Windows"}),
                 line("AmazonEC2", "DataTransfer-Out-Bytes", 99, size="", op="RunInstances"), line("AmazonEC2", "BoxUsage:m5.large", 99, size="m5.large", kind="Credit", product=INTEL)])
    r = r["All", "2026-11"]
    assert (r["ec2"], r["old"], r["spot"], r["spot_open"]) == (72, 38, 10, 68)  # AWS counts t2, m5 and m5a as previous. Spot counts at its on-demand price
    assert (r["graviton"], r["graviton_intel"], r["graviton_amd"], r["graviton_base"]) == (30, 10, 20, 60)  # Windows and Spot are no candidates
    assert (r["amd"], r["amd_open"], r["amd_base"]) == (20, 18, 38)
    assert r["spend"] == 171 and (r["compute"], r["compute_od"]) == (78, 68)


def test_commitments_count_at_on_demand_prices():
    arn = {"savings_plan_savings_plan_a_r_n": "arn:sp", "savings_plan_savings_plan_effective_cost": 6.0}
    _, r = read([line("AmazonEC2", "BoxUsage:m5.large", 10, kind="SavingsPlanCoveredUsage", size="m5.large", product=INTEL, savings_plan_offering_type="ComputeSavingsPlans", **arn),
                 line("AmazonEC2", "BoxUsage:c5.large", 10, kind="SavingsPlanCoveredUsage", size="c5.large", resource="r2", product=INTEL, savings_plan_offering_type="EC2InstanceSavingsPlans", **arn),
                 line("AWSLambda", "Lambda-GB-Second", 5, op="Invoke"), line("AWSLambda", "Lambda-GB-Second-ARM", 5, op="Invoke"),
                 line("AmazonDynamoDB", "WriteCapacityUnit-Hrs", 7, op="CommittedThroughput"), line("AmazonDynamoDB", "TimedStorage-ByteHrs", 7, op="StandardStorage")])
    r = r["All", "2026-11"]
    assert (r["compute"], r["compute_od"], r["compute_od_cost"]) == (30, 10, 10)
    assert (r["spot_open"], r["graviton_intel"]) == (10, 6)  # an EC2 Instance Savings Plan ties the instance to its family
    assert (r["lambda"], r["lambda_g"], r["lambda_open"], r["dynamodb"], r["dynamodb_od"]) == (10, 5, 5, 7, 7)


def test_databases_storage_and_snapshots():
    db = lambda engine, terms, chip=INTEL: {**chip, "database_engine": engine, "license_model": terms}
    disk = lambda name, gb, cost, kind, **more: line("AmazonEC2", f"EBS:VolumeUsage.{kind}", cost, op="CreateVolume", resource=name, unit="GB-Mo", quantity=gb, product={"volume_api_name": kind}, **more)
    snap = lambda name, day, cost: line("AmazonEC2", "EBS:SnapshotUsage", cost, day=day, op="CreateSnapshot", resource=name, unit="GB-Mo")
    _, r = read([line("AmazonRDS", "InstanceUsage:db.m5.large", 10, size="db.m5.large", resource="a", product=db("PostgreSQL", "No license required")), line("AmazonRDS", "InstanceUsage:db.m6g.large", 10, size="db.m6g.large", resource="b", product=db("MySQL", "No license required", ARM)),
                 line("AmazonRDS", "InstanceUsage:db.m5.large", 40, size="db.m5.large", resource="c", product=db("Oracle", "License included")),
                 line("AmazonElastiCache", "NodeUsage:cache.m5.large", 3, size="cache.m5.large"), line("AmazonElastiCache", "NodeUsage:cache.m6g.large", 5, size="cache.m6g.large"),
                 line("AmazonES", "ESInstance:m5.large.search", 4, size="m5.large.search"), line("AmazonES", "ESInstance:m6g.large.search", 6, size="m6g.large.search"),
                 disk("v1", 100, 10, "gp2"), disk("v2", 2000, 200, "gp2"), disk("v3", 100, 8, "gp3"),
                 line("AmazonS3", "TimedStorage-ByteHrs", 9, op="StandardStorage", unit="GB-Mo", product={"volume_type": "Standard"}), line("AmazonS3", "TimedStorage-SIA-ByteHrs", 1, op="StandardIAStorage", unit="GB-Mo", product={"volume_type": "Standard - Infrequent Access"}),
                 line("AmazonS3", "Requests-Tier1", 9, op="PutObject", unit="Requests"), snap("s1", "2025-10-05", 2), snap("s1", "2026-11-05", 2), snap("s2", "2026-11-05", 6)])
    november = r["All", "2026-11"]
    assert {k: november[k] for k in ("rds", "rds_g", "rds_g_base", "rds_g_open", "rds_oracle", "rds_sql", "rds_free", "rds_count")} == {"rds": 60, "rds_g": 10, "rds_g_base": 20, "rds_g_open": 10, "rds_oracle": 40, "rds_sql": 0, "rds_free": 2, "rds_count": 3}
    assert (november["cache_g"], november["cache_g_base"], november["cache_g_open"], november["search_g"], november["search_g_base"]) == (5, 8, 3, 6, 10)
    assert (november["s3"], november["s3_std"], november["gp"], november["gp3"], november["snap"], november["snap_old"]) == (10, 9, 218, 8, 8, 2)
    # v1: 20% of $10. v2: 20% of $200 less the gp3 price of its 6,000 IOPS and 62.5 units of throughput, at $0.08 for a GB
    assert november["gp2_saving"] == pytest.approx(2 + 40 - .08 * (62.5 + .06 * 3000), abs=1e-6)


def test_groups_are_split_by_tag():
    facts, r = read([line("AmazonEC2", "BoxUsage:t2.nano", 10, size="t2.nano", product=INTEL, team="Shop"), line("AmazonEC2", "BoxUsage:t4g.nano", 30, size="t4g.nano", product=ARM)], "tag:user_team")
    assert r["Shop", "2026-11"]["old"] == 10 and r["(untagged)", "2026-11"]["graviton"] == 30 and facts["oldest"] == "2026-11-03"


def test_the_query_is_scoped_and_holds_no_user_text():
    sent = {}
    kpi_tracker.athena_facts(backend(lambda source, sql, params: (sent.update(sql=sql, params=params), ([], {}))[1]), "tag:user_team", DAY)
    assert sent["params"].count("'1'") >= 2 and "'2025-09-01'" in sent["params"] and sent["sql"].count("?") == len(sent["params"]) and len(sent["sql"]) < 200_000


# ------------------------------------------------------------------ formulas and goals
def row(month, **sums):
    return {"group": "All", "month": month, **dict.fromkeys(kpi_tracker.NAMES, 0), **{k: v if k in kpi_tracker.COUNTS else v * USD for k, v in sums.items()}}


ROWS = [row(m, spend=100, ec2=50, old=10, spot_open=40, graviton=1, graviton_base=10, graviton_intel=9, gp=10, gp3=2, gp2_saving=2, snap=4, snap_old=1, s3=4, s3_std=2, rds=10, rds_od=10, rds_od_cost=10, rds_free=1, rds_count=2, rds_oracle=10,
            compute=50, compute_od=50, compute_od_cost=50) for m in ("2026-10", "2026-11", "2026-12")]


def made(goals=None, oldest="2025-01-01", rows=ROWS):
    r = kpi_tracker.report({"rows": rows, "oldest": oldest}, goals or {}, DAY)
    return r, {k["id"]: k["cells"] for k in r["groups"][0]["kpis"]} if r["groups"] else {}


def test_values_goals_and_savings_follow_the_published_formulas():
    r, k = made()
    assert [m["month"] for m in r["months"]] == ["2026-09", "2026-10", "2026-11", "2026-12"] and [m["partial"] for m in r["months"]] == [False, False, False, True]
    assert r["groups"][0]["spend"] == ["$0.00", "$100.00", "$100.00", "$100.00", "$300.00"]
    november = {name: (c[2]["value"], c[2]["met"], c[2]["saving"]) for name, c in k.items() if c[2]["value"]}
    assert november == {"old": ("20%", False, "$0.05"), "spot": ("0%", False, "$2.20"), "graviton": ("10%", False, "$0.18"), "gp3": ("20%", False, "$0.60"), "snapshots": ("25%", True, "$0.00"), "s3_standard": ("50%", True, "$0.00"),
                        "rds_open": ("50%", False, "$0.38"), "compute_od": ("100%", False, "$7.00"), "rds_od": ("100%", False, "$1.00")}
    assert k["spot"][4]["saving"] == "$6.60" and k["amd"][2]["value"] is None and k["old"][0]["value"] is None
    assert r["groups"][0]["savings"] == ["$0.00", "$8.60", "$8.60", "$8.60", "$25.80"]  # compute 7.00, gp3 0.60, databases 1.00: the rest is the same cost again
    assert r["summary"] == {"month": "2026-11", "met": 2, "missed": 7, "unused": 10}


def test_people_set_their_own_goals():
    _, k = made({"spot": "0", "old": "20", "compute_od": None})
    assert k["spot"][2]["met"] and k["old"][2]["met"] and (k["compute_od"][2]["met"], k["compute_od"][2]["saving"], k["compute_od"][2]["value"]) == (None, None, "100%")
    assert [kpis.parse_target("spot", x) for x in ("15", "15%", 15, "0", "100")] == ["15", "15", "15", "0", "100"]
    for bad in ("101", "-1", "1.5", "", None, True, "ten"):
        with pytest.raises(ValueError):
            kpis.parse_target("spot", bad)


def test_old_snapshots_need_a_year_of_bills():
    r, k = made(oldest="2026-06-01")
    assert all(c["value"] is None for c in k["snapshots"]) and next(s for s in r["specs"] if s["id"] == "snapshots")["missing"] == "Needs 12 months of bills. Yours start in 2026-06."
    assert made(rows=[])[0]["status"] == "no_data"


def test_a_share_of_less_than_a_cent_is_not_shown():
    _, k = made(rows=[{**row("2026-11", spend=1), "gp": 900, "gp3": 900}])
    assert k["gp3"][2] == {"value": None, "met": None, "saving": None, "note": "Costs less than 1 cent, too little for a percentage"} and "note" not in k["old"][2]


def test_the_list_is_the_one_aws_publishes():
    assert len(kpi_tracker.SPECS) == 19 and len(kpi_tracker.GOALS) == 19 and not set(kpi_tracker.IDS) & set(kpis.IDS)
    assert kpi_tracker.GOALS | {"rds_open": "75", "s3_standard": "65", "gp3": "50", "compute_od": "30"} == kpi_tracker.GOALS
    for spec in kpi_tracker.SPECS:
        assert {*spec[5], *(name for name, _ in spec[6])} <= set(kpi_tracker.NAMES), spec[0]


@needs_browser
def test_tracker_and_goals_pages(page):
    saved, asked = {}, []

    def answer(route):
        asked.append(route.request.url.split("/api/")[1])
        own = kpis.report({"days": [{"day": "2026-12-01", **dict.fromkeys(kpis.MEASURES, USD)}], "tag_key": None}, {}, DAY)
        route.fulfill(status=200, content_type="application/json", body=json.dumps({**own, "tracker": made(saved)[0], "group": "account" if "account" in route.request.url else "", "can_edit": True}))
    page.route("**/api/kpis", answer)
    page.route("**/api/kpis?*", answer)
    page.locator('[data-tab="kpis"]').click()
    page.get_by_text("goals met in Nov").wait_for()
    rows = page.locator(".km-row")
    states = [rows.nth(i).get_attribute("data-met") for i in range(rows.count())]
    assert states == sorted(states) and {"true", "false"} == set(states)  # what misses its goal comes first
    page.locator('[data-score="spot"] summary').click()
    assert "Saving rate: 55%" in page.locator('[data-score="spot"]').inner_text()
    page.get_by_role("tab", name="Month by month").click()
    spot = page.locator('[data-kpi="spot"]')
    spot.get_by_role("button", name="EC2 Spot").click()
    page.get_by_text("55% of cost not on Spot").wait_for()
    assert spot.locator(".kt-goal").inner_text() == "≥ 10%" and page.locator('[data-kpi="s3_standard"] td.met').count() == 4
    assert page.locator(".kt-save tr").last.inner_text().split("\t")[-1] == "$25.80"
    page.get_by_role("tab", name="Goals").click()
    assert page.locator("[data-goal]").count() == 19
    with page.expect_response("**/api/kpis/spot") as sent:
        page.get_by_label("EC2 Spot goal in percent").fill("0")
        page.keyboard.press("Tab")
    assert sent.value.json() == {"kpi": "spot", "target": "0"} and page.get_by_label("EC2 Spot goal", exact=True).input_value() == "0"
    saved["spot"] = "0"
    page.set_viewport_size({"width": 390, "height": 844})
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth + 1")
    page.get_by_role("tab", name="Month by month").click()
    page.locator('[data-kpi="spot"] td.met').first.wait_for()
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth + 1")
    page.get_by_label("Group by").select_option("account")
    page.locator(".kt-one").wait_for()
    assert asked[-1] == "kpis?group=account"
    page.get_by_role("tab", name="Goals").click()
    page.get_by_role("button", name="Back to AWS defaults").click()
    with page.expect_response(lambda x: x.url.endswith("/api/kpis") and x.request.method == "POST"):
        page.get_by_role("button", name="Reset all goals for everybody?").click()
    assert not page.errors
