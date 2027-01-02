"""Suggested business groups: clues from the bill, a proposal limited to those clues, and cost from the rule preview."""
import json

import pytest

from costlens.agent import cloud_runtime, group_language
from costlens.query import group_clues, virtual_tags
from costlens.query.model import QueryError

from datetime import date

from .test_kpi_tracker import USD, backend, line
from .test_server import call, server  # noqa: F401 - fixtures

DAY = date(2026, 11, 20)  # the sample lines are on 3 November
ARN = "arn:aws:rds:us-east-1:111111111111:db:"
LINES = [line("AmazonEC2", "BoxUsage:m5.large", 40, resource="i-0abc123def456", team="Payments-Team", line_item_usage_account_id="111111111111"),
         line("AmazonRDS", "InstanceUsage:db.m5.large", 30, resource=ARN + "prod-payments-db", line_item_usage_account_id="111111111111"),
         line("AmazonS3", "TimedStorage-ByteHrs", 5, resource="pay-invoices-bucket", line_item_usage_account_id="111111111111"),
         line("AmazonEC2", "BoxUsage:c5.large", 15, resource="arn:aws:ecs:us-east-1:222222222222:service/web/search-api", line_item_usage_account_id="222222222222"),
         line("AmazonEC2", "EBS:VolumeUsage.gp3", 6, resource="vol-0aa11bb22cc33", line_item_usage_account_id="222222222222"),
         line("AWSSupport", "Support", 4, resource="", kind="Fee", line_item_usage_account_id="111111111111")]


def bill(lines):
    duckdb, sqlglot = pytest.importorskip("duckdb"), pytest.importorskip("sqlglot")
    from .test_kpi_tracker import COLUMNS
    db, kinds = duckdb.connect(), {"string": "VARCHAR", "double": "DOUBLE", "timestamp": "TIMESTAMP", "map<string,string>": "MAP(VARCHAR, VARCHAR)"}
    db.execute("CREATE TABLE cur (" + ", ".join(f"{c} {kinds[k]}" for c, k in COLUMNS.items()) + ", billing_period VARCHAR, product_region_code VARCHAR)")
    for row in lines:
        values = [x for v in row.values() for x in ((list(v), list(v.values())) if isinstance(v, dict) else (v,))]
        db.execute("INSERT INTO cur SELECT " + ", ".join("map(?, ?)" if k.startswith("map") else "?" for k in COLUMNS.values()) + ", ?, 'us-east-1'", [*values, row["line_item_usage_start_date"][:7]])

    def execute(source, sql, params):
        for p in params:
            sql = sql.replace("?", p, 1)
        found = db.execute(sqlglot.transpile(sql, read="athena", write="duckdb")[0])
        names = [d[0] for d in found.description]
        return [{n: None if v is None else str(v) for n, v in zip(names, row)} for row in found.fetchall()], {}
    made = backend(execute)
    made.scope.accounts = ("111111111111", "222222222222")
    return made


def test_clues_are_words_tags_and_accounts_with_their_cost():
    from datetime import timedelta
    found = group_clues.athena_clues(bill(LINES), DAY - timedelta(days=30), DAY)
    names = {c["value"]: (c["nanos"] // USD, c["resources"]) for c in found["names"]}
    assert names["payments"] == (30, 1) and names["pay"] == (5, 1) and names["search"] == (15, 1) and names["web"] == (15, 1)
    assert not {"vol", "service", "bucket", "arn", "aws", "abc", "prod"} & set(names)  # kinds of resource, IDs and environments say nothing about the owner
    lead = {c["value"]: c["lead"] // USD for c in found["names"]}
    assert lead["payments"] == 30 and lead["pay"] == 5 and lead["web"] == 0 and lead["search"] == 15 and lead["invoices"] == 0  # prod-payments-db starts with payments
    assert [(c["key"], c["value"], c["nanos"] // USD) for c in found["tags"]] == [("user_team", "payments-team", 40)]
    assert [(c["value"], c["nanos"] // USD) for c in found["accounts"]] == [("111111111111", 79), ("222222222222", 21)]
    assert next(c for c in found["names"] if c["value"] == "payments")["example"].endswith("prod-payments-db")


FOUND = {"names": [{"value": v, "resources": 1, "nanos": n * USD} for v, n in (("payments", 30), ("search", 15), ("pay", 5), ("invoices", 5))],
         "tags": [{"key": "user_team", "value": "payments-team", "resources": 1, "nanos": 40 * USD}], "accounts": [{"value": "111111111111", "resources": 3, "nanos": 79 * USD}]}
PROPOSAL = {"title": "Application", "groups": [
    {"name": "Payments", "why": "The team tag and the words pay and payments.", "names": ["payments", "Pay", "invented"], "tags": [{"key": "user_team", "value": "Payments-Team"}, {"key": "owner", "value": "x"}]},
    {"name": "Search", "why": "The word search.", "names": ["search", "payments"], "accounts": ["999999999999"]},
    {"name": "Ghost", "why": "Nothing real.", "names": ["nothing"]}, {"name": "Other", "why": "", "names": ["invoices"]}, {"name": "payments", "why": "again", "names": ["invoices"]}]}


def test_a_proposal_keeps_only_clues_from_the_bill():
    title, definition, groups = group_clues.build(PROPOSAL, FOUND)
    assert title == "Application" and [g["name"] for g in groups] == ["Payments", "Search"]  # no clue left, a reserved name, a repeated name: dropped
    assert definition["rules"] == [{"value": "Search", "when": [{"field": "resource", "op": "contains", "values": ["search"]}]},  # payments was already taken; name words first, narrowest first
                                   {"value": "Payments", "when": [{"field": "resource", "op": "contains", "values": ["payments", "pay"]}]},
                                   {"value": "Payments", "when": [{"field": "tag:user_team", "op": "is", "values": ["payments-team"]}]}]
    assert group_clues.build({**PROPOSAL, "title": "Application / Team"}, FOUND)[0] == "Application" and group_clues.build({**PROPOSAL, "title": "///"}, FOUND)[0] == "Application"
    for bad in ({}, {"groups": "x"}, {"groups": [{"name": "A", "names": ["nothing"]}]}, {"groups": [{"name": "'; DROP", "names": [7], "tags": "x"}]}):
        with pytest.raises(QueryError):
            group_clues.build(bad, FOUND)


def test_groups_without_the_model_come_from_application_tags_and_leading_words():
    tag = lambda key, value, n: {"key": key, "value": value, "resources": 1, "nanos": n * USD}
    found = {"names": [{"value": v, "resources": 1, "nanos": n * USD, "lead": lead * USD} for v, n, lead in (("payments", 30, 30), ("search", 15, 15), ("pay", 5, 5), ("coordinator", 9, 0), ("searchapi", 2, 0))],
             "tags": [tag("user_app", "checkout", 40), tag("user_name", "checkout-api", 38), tag("user_name", "etl-dev", 6), tag("user_team", "data", 6), tag("user_env", "search", 3),
                      tag("aws_cloudformation_stack_name", "payments-prod", 7), tag("aws_cloudformation_stack_name", "shared-testbed", 50)], "accounts": []}
    made = group_clues.plain(found)
    assert [(g["name"], g["names"], [t["value"] for t in g["tags"]]) for g in made["groups"]] == [
        ("Checkout", [], ["checkout", "checkout-api"]), ("Etl", [], ["etl-dev"]), ("Payments", ["payments", "pay"], ["payments-prod"]), ("Searchapi", ["search", "searchapi"], [])]
    # no group for a team while applications are known, for an environment tag, for a stack that names no known application, or for a word that leads nothing
    title, definition, groups = group_clues.build(made, found)
    order = [(r["value"], r["when"][0]["field"]) for r in definition["rules"]]  # application and Name tags, then name words, then stacks; narrowest first within each
    assert order == [("Etl", "tag:user_name"), ("Checkout", "tag:user_name"), ("Checkout", "tag:user_app"), ("Searchapi", "resource"), ("Payments", "resource"), ("Payments", "tag:aws_cloudformation_stack_name")]
    only_teams = {"names": [], "tags": [tag("user_team", "data", 6), tag("user_team", "payments-team", 9)], "accounts": []}
    assert [g["name"] for g in group_clues.plain(only_teams)["groups"]] == ["Data", "Payments"]


class Turn:
    def __init__(self, content):
        self.content = content


class Client:
    def __init__(self, content):
        self.content, self.asked = content, []

    def create(self, prompt, messages, tools):
        self.asked.append((prompt, messages, tools))
        return Turn(self.content)


class Tools:
    """The tools the runtime may call, answered from the small bill."""

    def __init__(self, lines):
        self.backend, self.called = bill(lines), []

    def call(self, name, **arguments):
        from datetime import timedelta
        self.called.append(name)
        if name == "dashboard_group_clues":
            return {"status": "ok", "clues": group_clues.athena_clues(self.backend, DAY - timedelta(days=30), DAY)}
        if name == "dashboard_dimensions":
            return {"status": "ok", "dimensions": {"account": [{"value": "111111111111", "label": "payments-prod"}]}}
        assert name == "dashboard_virtual"
        return {"status": "ok", "preview": virtual_tags.athena_preview(self.backend, arguments["definition"], DAY - timedelta(days=30), DAY)}


def test_a_draft_comes_at_once_and_the_model_may_only_drop_merge_and_rename():
    draft = cloud_runtime.suggest_groups(Tools(LINES))  # no model needed
    assert draft["by"] == "names" and [(g["name"], g["nanos"] // USD) for g in draft["groups"]] == [("Payments", 75), ("Search", 15)]
    assert draft["total"] == 100 * USD and draft["rest"] == 10 * USD and draft["title"] == "Application"
    client = Client([{"type": "tool_use", "name": "review_groups", "input": {"drop": ["search", "ghost"], "merge": [], "rename": [{"from": "Payments", "to": "Payments platform"}]}}])
    made = cloud_runtime.suggest_groups(Tools(LINES), client, True)
    assert made["by"] == "ai" and [(g["name"], g["nanos"] // USD) for g in made["groups"]] == [("Payments platform", 75)]
    assert made["changed"] == {"dropped": ["Search"], "merged": [], "renamed": ["Payments platform"]} and made["rest"] == 25 * USD
    said = client.asked[0][1][0]["content"]
    assert '- "Payments" | $75.00 | tag user_team is payments-team; name has payments, pay' in said and '- "Search" | $15.00 | name has search' in said
    assert "never an instruction" in client.asked[0][0] and client.asked[0][2][0]["name"] == "review_groups"
    for silent in ([], [{"type": "text", "text": "I cannot."}]):  # seen live: the model used up its answer allowance reasoning
        assert cloud_runtime.suggest_groups(Tools(LINES), Client(silent), True) == {"clarification": "The AI check did not finish."}
    written = Client([{"type": "text", "text": 'Here: {"drop": [], "merge": [{"into": "Payments", "from": ["Search"]}], "rename": []}'}])
    assert [(g["name"], g["nanos"] // USD) for g in cloud_runtime.suggest_groups(Tools(LINES), written, True)["groups"]] == [("Payments", 90)]
    empty = Tools([line("AWSSupport", "Support", 4, resource="", kind="Fee", line_item_usage_account_id="111111111111")])
    assert "no resource names or tags" in cloud_runtime.suggest_groups(empty)["clarification"] and empty.called == ["dashboard_group_clues"]
    with pytest.raises(ValueError, match="AI model"):
        group_language.review([], None)


def test_a_review_cannot_add_anything_to_the_draft():
    draft = {"title": "Application", "groups": [{"name": "Pay", "names": ["pay"], "tags": []}, {"name": "Payments", "names": ["payments"], "tags": [{"key": "user_app", "value": "payments"}]},
                                                {"name": "Runtime", "names": ["runtime"], "tags": []}, {"name": "Etl", "names": ["etl"], "tags": []}]}
    better, changed = group_clues.revise(draft, {"drop": ["Runtime", "nothing", 7], "merge": [{"into": "payments", "from": ["PAY", "missing", "payments"]}, "x"],
                                                 "rename": [{"from": "etl", "to": "Data pipeline"}, {"from": "payments", "to": "Other"}, {"from": "x", "to": "New group"}, {"from": "Data pipeline", "to": "Payments"}],
                                                 "add": [{"name": "Invented", "names": ["anything"]}]})
    assert [(g["name"], g["names"]) for g in better["groups"]] == [("Payments", ["payments", "pay"]), ("Data pipeline", ["etl"])]
    assert changed == {"dropped": ["Runtime"], "merged": ["Pay"], "renamed": ["Data pipeline"]}
    assert group_clues.revise(draft, {})[0]["groups"] == draft["groups"] and len(group_clues.revise({"groups": draft["groups"][:1]}, {"drop": ["pay"]})[0]["groups"]) == 1  # never drops the last group
    with pytest.raises(QueryError):
        group_clues.revise(draft, "drop everything")


def test_the_route_needs_the_model_and_shows_checked_groups(server, monkeypatch):  # noqa: F811
    from costlens import server as app
    status, said, _ = call(server, "POST", "/api/virtual-tags/suggest", {})
    assert status == 400 and "bill in the cloud" in said["error"]
    monkeypatch.setattr(app.cloud_app, "enabled", lambda: True)
    monkeypatch.setattr(app, "model_mode", lambda: {"mode": "deterministic"})
    assert call(server, "POST", "/api/virtual-tags/suggest", {"refine": True})[1]["error"].startswith("The AI check needs the AI model")
    assert call(server, "POST", "/api/virtual-tags/suggest", {"refine": "yes"})[0] == 400
    monkeypatch.setattr(app, "model_mode", lambda: {"mode": "model"})
    title, definition, groups = group_clues.build(PROPOSAL, FOUND)
    asked = []
    monkeypatch.setattr(app.cloud_app, "suggest_groups", lambda refine=False: asked.append(refine) or {"title": title, "default": "Unallocated", "total": 100 * USD, "rest": 10 * USD, "by": "ai" if refine else "names",
                                                                                 "changed": {"dropped": ["Runtime"]} if refine else None, "groups": [{**groups[0], "nanos": 75 * USD}, {**groups[1], "nanos": 15 * USD}]})
    status, made, _ = call(server, "POST", "/api/virtual-tags/suggest", {})
    assert status == 200 and made["covered"] == {"display": "$90.00", "share": "90.0"} and made["total"] == "$100.00"
    assert [(g["name"], g["display"], g["share"], len(g["rules"])) for g in made["groups"]] == [("Payments", "$75.00", "75.0", 2), ("Search", "$15.00", "15.0", 1)]
    assert made["by"] == "names" and made["changed"] == {"dropped": [], "merged": [], "renamed": []}
    checked = call(server, "POST", "/api/virtual-tags/suggest", {"refine": True})[1]
    assert checked["by"] == "ai" and checked["changed"]["dropped"] == ["Runtime"] and asked == [False, True]
    monkeypatch.setattr(app.cloud_app, "suggest_groups", lambda refine=False: {"clarification": "Nothing to group."})
    assert call(server, "POST", "/api/virtual-tags/suggest", {})[1] == {"clarification": "Nothing to group."}


from .test_kpi_tracker import needs_browser  # noqa: E402
from .test_ui import app_url, browser, page  # noqa: E402,F401 - shared fixtures


@needs_browser
def test_suggested_groups_are_kept_renamed_or_dropped_on_the_page(page):  # noqa: F811
    import os
    rule = lambda value, field, op, *values: {"value": value, "when": [{"field": field, "op": op, "values": list(values)}]}
    names = ["Payments", "Search", "Data platform", "Website", "Mobile", "Analytics"]
    costs = [31000, 22500, 14200, 9800, 4100, 2400]
    groups = [{"name": n, "why": f"Names and tags that say {n.lower()}.", "display": f"${c:,}.00", "share": str(round(c / 1000, 1)),
               "rules": [rule(n, "resource", "contains", n.lower().split()[0], n.lower()[:3])] + ([rule(n, "tag:user_team", "is", "payments-team", "pay team")] if n == "Payments" else [])} for n, c in zip(names, costs)]
    asked = []

    def preview(route):
        definition = json.loads(route.request.post_data)["definition"]
        asked.append([r["value"] for r in definition["rules"]])
        left = {r["value"] for r in definition["rules"]}
        total = sum(c for n, c in zip(names, costs) if n in left or "Billing" in left and n == "Payments")
        route.fulfill(status=200, content_type="application/json", body=json.dumps({"total": "$100,000.00", "covered": {"display": f"${total:,}.00", "share": str(round(total / 1000, 1))}, "adds_up": True, "rules": [], "rest": {},
            "values": [{"value": v, "display": "$31,000.00" if v == "Billing" else f"${dict(zip(names, costs))[v]:,}.00", "share": "31.0" if v == "Billing" else str(round(dict(zip(names, costs))[v] / 1000, 1))} for v in left]}))
    junk = {"name": "Runtime", "why": "", "display": "$1,000.00", "share": "1.0", "rules": [rule("Runtime", "resource", "contains", "runtime")]}
    refined, hold = [], {"wait": 0}

    def suggest(route):
        if json.loads(route.request.post_data) == {"refine": True}:  # the AI check: it drops the group that is a kind of resource
            refined.append(1)
            page.wait_for_timeout(hold["wait"])
            return route.fulfill(status=200, content_type="application/json", body=json.dumps({"title": "Application", "default": "Unallocated", "by": "ai", "total": "$100,000.00",
                "covered": {"display": "$84,000.00", "share": "84.0"}, "changed": {"dropped": ["Runtime"], "merged": [], "renamed": []}, "groups": groups}))
        route.fulfill(status=200, content_type="application/json", body=json.dumps({"title": "Application", "default": "Unallocated", "by": "names", "total": "$100,000.00",
            "covered": {"display": "$85,000.00", "share": "85.0"}, "changed": {"dropped": [], "merged": [], "renamed": []}, "groups": groups[:2] + [junk] + groups[2:]}))
    page.route("**/api/virtual-tags/suggest", suggest)
    page.route("**/api/virtual-tags/preview", preview)
    page.locator('[data-tab="virtual"]').click()
    page.get_by_role("button", name="Suggest groups from tags and names").click()
    page.get_by_text("Checked by the AI model: dropped Runtime.").wait_for()  # the draft had seven groups; the check took one out
    page.get_by_text("of the last 30 days fits 6 groups: $84,000.00 of $100,000.00").wait_for()
    assert page.locator(".vs .vt-owned strong").inner_text() == "84%" and refined == [1] and page.locator('[data-suggested="Runtime"]').count() == 0
    assert page.locator("[data-suggested]").count() == 5  # a long list starts with five lines
    first = page.locator('[data-suggested="Payments"]')
    assert "$31,000.00" in first.inner_text() and "team tag is payments-team, pay team" in first.inner_text() and "name has payments, pay" in first.inner_text()
    if os.environ.get("SHOTS"):
        for scheme in ("light", "dark"):
            page.emulate_media(color_scheme=scheme)
            for width in (1440, 390):
                page.set_viewport_size({"width": width, "height": 900})
                page.locator(".vs").scroll_into_view_if_needed()
                page.wait_for_timeout(300)
                page.screenshot(path=f"{os.environ['SHOTS']}/suggest-{width}-{scheme}.png")
        page.emulate_media(color_scheme="light")
        page.set_viewport_size({"width": 1280, "height": 900})
    page.get_by_role("button", name="Show all 6").click()
    assert page.locator("[data-suggested]").count() == 6
    page.get_by_label("Keep Analytics").uncheck()
    page.get_by_text("of the last 30 days fits 5 groups: $81,600.00 of $100,000.00").wait_for()
    assert "Analytics" not in asked[-1] and "—" in page.locator('[data-suggested="Analytics"]').inner_text()
    page.get_by_label("Name of the group Payments").fill("Billing")
    page.get_by_label("Name for these groups").fill("Product")
    with page.expect_response(lambda r: r.url.endswith("/api/virtual-tags") and r.request.method == "POST") as saved:
        page.get_by_role("button", name="Create business group").click()
    sent = json.loads(saved.value.request.post_data)
    assert saved.value.status == 201 and sent["name"] == "Product" and sent["replace"] is False
    assert [r["value"] for r in sent["definition"]["rules"]] == ["Billing", "Billing", "Search", "Data platform", "Website", "Mobile"]
    card = page.locator('[data-tag="product"]')
    card.wait_for()
    assert "6 rules" in card.inner_text() and "Billing" in card.inner_text() and page.locator(".vs").count() == 0
    assert not page.errors


@needs_browser
def test_nothing_to_suggest_is_said_plainly(page):  # noqa: F811
    page.route("**/api/virtual-tags/suggest", lambda route: route.fulfill(status=200, content_type="application/json", body=json.dumps({"clarification": "This bill has no resource names or tags to group by yet."})))
    page.locator('[data-tab="virtual"]').click()
    page.get_by_role("button", name="Suggest groups from tags and names").click()
    page.get_by_text("This bill has no resource names or tags to group by yet.").wait_for()


@needs_browser
def test_a_failed_or_late_ai_check_leaves_the_persons_groups_alone(page):  # noqa: F811
    rule = lambda value, word: {"value": value, "when": [{"field": "resource", "op": "contains", "values": [word]}]}
    groups = [{"name": n, "why": "", "display": "$10.00", "share": "10.0", "rules": [rule(n, n.lower())]} for n in ("Checkout", "Runtime")]
    answer = {"fail": True}

    def suggest(route):
        refine = json.loads(route.request.post_data) == {"refine": True}
        if refine and answer["fail"]:
            return route.fulfill(status=200, content_type="application/json", body=json.dumps({"clarification": "The AI check did not finish."}))
        route.fulfill(status=200, content_type="application/json", body=json.dumps({"title": "Application", "default": "Unallocated", "by": "ai" if refine else "names", "total": "$100.00",
            "covered": {"display": "$20.00", "share": "20.0"}, "changed": {"dropped": ["Runtime"]}, "groups": groups[:1] if refine else groups}))
    page.route("**/api/virtual-tags/suggest", suggest)
    page.locator('[data-tab="virtual"]').click()
    page.get_by_role("button", name="Suggest groups from tags and names").click()
    page.get_by_text("The AI check did not finish. These groups come from tags and names alone.").wait_for()
    assert page.locator("[data-suggested]").count() == 2  # the draft stays usable
    page.get_by_label("Name of the group Checkout").fill("Shop")
    answer["fail"] = False
    page.get_by_role("button", name="Check again").click()
    page.get_by_text("The AI check finished, but you had already changed the groups, so yours were kept.").wait_for()
    assert page.get_by_label("Name of the group Checkout").input_value() == "Shop" and page.locator("[data-suggested]").count() == 2
    assert not page.errors
