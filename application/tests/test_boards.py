"""Ready-made dashboards, chart types and the month end: same queries, same totals, and no amount that the bill does not hold."""
import json
import re
from datetime import date

import pytest

from costlens import dashboards
from costlens.agent import boards
from costlens.agent.dashboard_plan import from_query, plan
from costlens.agent.interpreter import Vocabulary
from costlens.query import kpis
from costlens.query.model import DIMENSIONS, CostQuery
from tests.test_scoped_athena import QUERY, backend
from tests.test_ui import app_url, browser, page, pytestmark as needs_browser

DAY = date(2026, 12, 15)
VOCAB = Vocabulary(["AmazonEC2", "AmazonBedrock", "AmazonBedrockAgentCore"], {"1": "Main"}, ["us-east-1"], ["BoxUsage:t3.nano"], {"user_env": ["prod"]}, {"team": ["Search"]})
BARE = Vocabulary(["AmazonEC2"], {}, [], [], {})


def splits(found):
    return [w["query"]["group_by"] for w in found["widgets"] if w["type"] == "ranked" and "query" in w]


@pytest.mark.parametrize("key", list(boards.BOARDS))
def test_every_board_is_valid_and_small(key):
    found = boards.board(key, VOCAB, DAY)
    assert found["status"] == "ok" and sum("query" in w for w in found["widgets"]) <= 7
    for w in found["widgets"]:
        assert "query" not in w or CostQuery.from_dict(w["query"])
    assert len({w["id"] for w in found["widgets"]}) == len(found["widgets"])


def test_a_board_uses_the_virtual_tag_and_says_what_is_missing():
    found = boards.board("product", VOCAB, DAY)
    assert found["query"]["group_by"] == "vtag:team" and splits(found) == ["tag:user_env", "service"] and "App" in found["notes"][0]
    assert boards.board("product", BARE, DAY)["query"]["group_by"] == "service"
    assert boards.board("ai", BARE, DAY)["status"] == "not_in_bill"
    with pytest.raises(ValueError):
        boards.board("nope", VOCAB, DAY)


def test_model_tiles_leave_out_services_without_models():
    tiles = {w["query"]["group_by"]: w for w in boards.board("ai", VOCAB, DAY)["widgets"] if w["type"] == "ranked" and "query" in w}
    assert tiles["model"]["query"]["filters"] == {"service": ["AmazonBedrock"]} and tiles["model"]["title"] == "Bedrock model calls by model"
    assert len(tiles["usage_type"]["query"]["filters"]["service"]) == 2
    assert plan("bedrock cost by model this month", VOCAB, DAY)["query"]["group_by"] == "model"
    assert plan("cost by pricing model this month", VOCAB, DAY)["query"]["group_by"] == "line_item_type"


def test_a_month_end_tile_only_in_the_current_month():
    ids = lambda q: [w["id"] for w in from_query(q, today=DAY)["widgets"]]
    assert "pace" in ids({"start": "2026-12-01", "end": "2026-12-15"})
    assert "pace" not in ids({"start": "2026-11-01", "end": "2026-12-01"}) and "pace" not in ids({"start": "2026-12-02", "end": "2026-12-15"})


def test_asked_chart_types_and_unknown_ones():
    assert plan("heatmap of cost by service this month", VOCAB, DAY)["looks"] == {"trend": "heatmap"}
    assert plan("treemap of cost by service this month", VOCAB, DAY)["looks"] == {"ranked": "treemap"}
    found = from_query({"start": "2026-12-01", "end": "2026-12-15"}, today=DAY, more=["region", "region", "service", "x; DROP", 5], looks={"trend": "heatmap", "ranked": "<b>", "other": "table"})
    assert found["more"] == ["region"] and found["looks"] == {"trend": "heatmap"}


def test_tiles_and_chart_types_are_saved(fresh_conn):
    asked = {"title": "Mine", "query": {"start": "2026-12-01", "end": "2026-12-15"}, "second": "account", "more": ["region"], "looks": {"change": "waterfall"}}
    opened = dashboards.open_(fresh_conn, "ann", dashboards.save(fresh_conn, "ann", asked, DAY)["id"], date(2027, 1, 20))
    assert splits(opened) == ["account", "region"] and opened["looks"] == {"change": "waterfall"} and opened["query"]["start"] == "2027-01-01"


def test_the_target_is_drawn_only_on_the_same_basis(fresh_conn):
    fresh_conn.execute("INSERT INTO kpi_targets(kpi, target, updated_by, updated_at) VALUES ('month_pace', '100', 'ann', '2026-12-15')")
    whole = {"start": "2026-12-01", "end": "2026-12-15", "credits": "exclude"}
    target = lambda **more: kpis.month_target(fresh_conn, from_query({**whole, **more}, today=DAY))
    assert target() == "100" and target(credits="include") is None and target(metric="amortized") is None and target(filters={"service": ["AmazonEC2"]}) is None


NAMES = {"arn:aws:bedrock:us-east-1:1:inference-profile/us.amazon.ergo-1.0": "amazon.ergo-1.0", "arn:aws:bedrock:eu-central-1:1:inference-profile/global.amazon.ergo-1.0": "amazon.ergo-1.0",
         "arn:aws:bedrock:us-east-1::foundation-model/amazon.nova-lite-v1:0": "amazon.nova-lite-v1:0", "arn:aws:bedrock:us-east-1:1:application-inference-profile/abc": "abc",
         "arn:aws:bedrock-agentcore:eu-central-1:1:runtime/x": "Not a model call", "i-123": "Not a model call", "": "Not a model call"}


def test_the_model_comes_from_the_resource(fresh_conn, backend):
    for resource, name in NAMES.items():
        assert fresh_conn.execute(f"SELECT {DIMENSIONS['model']} FROM (SELECT ? AS resource_id)", (resource,)).fetchone()[0] == name
    sql = backend._dimension("model")
    matches, strip = re.findall(r"'(\^[^']+)'", sql)
    for resource, name in NAMES.items():
        assert (re.sub(strip, "", re.search("[^/]+$", resource).group()) if re.search(matches, resource) else "Not a model call") == name
    assert backend._dimension("caller") == "'Not recorded'"  # an older export without the column
    backend._describe = lambda source: ({"line_item_iam_principal": "string"}, [])
    assert "split_part(line_item_iam_principal, '/', 2)" in backend._dimension("caller")


DAYS = [f"2026-12-{n:02d}" for n in range(1, 15)]


def result(query):
    """A small answer in the shape of /api/query."""
    groups = [("AmazonEC2", "60.00"), ("AmazonS3", "30.00"), ("AmazonRDS", "10.00")]
    if query["kind"] == "variance":
        rows = [("AmazonEC2", 4000, 6000), ("AmazonS3", 3500, 3000), ("AmazonRDS", 500, 1000)]
        money = lambda c: f"{'-' if c < 0 else ''}${abs(c) / 100:.2f}"
        side = lambda n: {"label": "2026-12-01 to 2026-12-14", "days": 14, "total": f"{n / 100:.2f}", "total_display": money(n), "per_day_display": "$1.00"}
        return {"status": "ok", "kind": "variance", "query": query, "group_label": "Service", "baseline": side(8000), "current": side(10000), "delta_display": "+$20.00", "delta_pct": "25.0",
                "rows": [{"key": k, "name": k, "base_display": money(a), "current_display": money(b), "base_cents": a, "current_cents": b, "delta_cents": b - a, "delta_display": money(b - a), "other_count": None} for k, a, b in rows]}
    buckets = DAYS if query["granularity"] == "daily" else ["total"]
    series = [{"key": k, "name": k, "total": t, "total_display": "$" + t, "share_pct": t.split(".")[0] + ".0", "other_count": None,
               "values_cents": [round(float(t) * 100 / len(buckets))] * len(buckets)} for k, t in groups]
    return {"status": "ok", "kind": "explore", "query": query, "title": "Cost", "group_label": "Service", "chart": "stacked", "buckets": buckets, "series": series, "total": "100.00", "total_display": "$100.00",
            "bucket_totals_cents": [sum(s["values_cents"][i] for s in series) for i in range(len(buckets))],
            "bucket_totals_nanos": [str(sum(s["values_cents"][i] for s in series) * 10**7) for i in range(len(buckets))], "days_with_data": 14, "daily_average_display": "$7.14",
            "effective_start": "2026-12-01", "effective_end": "2026-12-15", "coverage": {"periods": []}, "warnings": []}


@needs_browser
def test_chart_types_splits_and_the_month_end(page):
    page.evaluate("window.CostLensUI.state.status = Object.assign(window.CostLensUI.state.status || {}, { reference_date: '2026-12-15', data_through: '2026-12-14' })")
    page.route("**/api/query", lambda r: r.fulfill(status=200, content_type="application/json", body=json.dumps({"result": result(r.request.post_data_json["query"])})))

    def planned(route):
        body = route.request.post_data_json
        found = boards.board(body["board"], VOCAB, DAY) if "board" in body else from_query(body["query"], body["title"], body["asked"], body["subject"], body.get("second"), DAY, body.get("more"), body.get("looks"))
        route.fulfill(status=200, content_type="application/json", body=json.dumps({**found, "target": "150"}))
    page.route("**/api/dashboard/plan", planned)
    page.locator('.nav-item[data-view="dashboards"]').click()
    page.locator('[data-board="finops"]').click()
    page.get_by_text("Dashboard ready.").wait_for()
    tile = lambda name: page.locator(f'[data-widget="{name}"]')
    assert tile("trend").locator("rect.heat").count() == 3 * 14
    assert tile("change").locator("line.join").count() == 4  # before, three changes, now
    tile("pace").get_by_text("above the target of $150.00").wait_for()
    assert tile("pace").locator("line.target").count() == 1 and "≈ $221" in tile("pace").inner_text()
    tile("ranked").get_by_label("Chart type for Cost by service").select_option("treemap")
    areas = tile("ranked").locator("rect:not(.hit)").evaluate_all("r => r.map(x => (+x.getAttribute('width') + 2) * (+x.getAttribute('height') + 2))")
    assert [round(a / sum(areas), 2) for a in areas] == [0.6, 0.3, 0.1]
    tile("ranked").get_by_label("Chart type for Cost by service").select_option("table")
    tile("ranked").get_by_text("$100.00").wait_for()
    tile("more1").get_by_role("button", name="Remove").click()
    tile("more3").wait_for(state="detached")
    page.get_by_text("Dashboard ready.").wait_for()
    assert tile("ranked").locator("table").count() == 1  # the chosen types stay when the board changes
    page.set_viewport_size({"width": 390, "height": 844})
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth + 1") and not page.errors
