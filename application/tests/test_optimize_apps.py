"""Optimize by application, and whether a recommendation is safe to act on."""
from datetime import date, timedelta

import pytest

from costlens.agent import cloud_tools
from costlens.query import optimize_apps, safety, virtual_tags

from .test_group_clues import bill
from .test_kpi_tracker import line
from .test_optimize_v2 import rec, report
from .test_server import call, server  # noqa: F401 - fixtures

DAY, ONE = date(2026, 11, 20), "111111111111"
SHOP = "arn:aws:ec2:us-east-1:111111111111:"
LINES = [line("AmazonEC2", "BoxUsage:t3.small", 40, resource="i-0aa", team="shop", line_item_usage_account_id=ONE),
         line("AmazonEC2", "EBS:VolumeUsage.gp2", 6, resource="vol-0bb", team="shop", line_item_usage_account_id=ONE),
         line("AmazonEC2", "ElasticIP:IdleAddress", 4, resource=SHOP + "elastic-ip/eipalloc-0cc", line_item_usage_account_id=ONE),
         line("AmazonS3", "TimedStorage-ByteHrs", 9, resource="search-index", team="search", line_item_usage_account_id=ONE),
         line("AWSSupport", "Support", 3, resource="", kind="Fee", line_item_usage_account_id=ONE)]
GROUP = {"default": "Unallocated", "rules": [{"value": "Shop", "when": [{"field": "tag:user_team", "op": "is", "values": ["shop"]}]},
                                             {"value": "Search", "when": [{"field": "tag:user_team", "op": "is", "values": ["search"]}]}]}


def one(id, service, resource, saving, counted=True, arn=None, **more):
    return {**rec(id, service, resource, saving), "counted": counted, "resource_id": resource, "resource_arn": arn, "account_id": ONE, "region": "us-east-1", "title": id, "action": "Stop", **more}


def recommended():
    data = report()
    data["recommendations"] = [one("a", "ec2", "i-0aa", 12.0, arn=SHOP + "instance/i-0aa"), one("b", "ec2_other", "vol-0bb", 1.5), one("b2", "ec2_other", "vol-0bb", 0.9, counted=False),
                               one("c", "ec2_other", SHOP + "elastic-ip/eipalloc-0cc", 3.6), one("d", "s3", "search-index", 0.25),
                               one("e", "ec2_other", "USE1-PublicIPv4:IdleAddress | AllocateAddressVPC", None, counted=False, action="Investigate the usage behind this cost"),
                               one("f", "ec2", "i-0gone", 2.0)]
    return data


def read():
    made, start = bill(LINES), DAY - timedelta(days=30)
    return made, optimize_apps.athena_places(made, GROUP, recommended()["recommendations"], start, DAY), virtual_tags.athena_preview(made, GROUP, start, DAY)


def test_a_recommendation_follows_its_resource_into_one_application():
    _, found, preview = read()
    recs = {r["id"]: r for r in recommended()["recommendations"]}
    assert [optimize_apps.place(recs[i], found) for i in "abcdef"] == ["Shop", "Shop", "Unallocated", "Search", None, None]  # an ARN and a short ID name the same server
    made = optimize_apps.applications(recommended(), GROUP, preview, found)
    assert [(r["name"], r["rest"], r["monthly_cost_usd"], r["potential_monthly_savings_usd"], r["recommendation_count"], r["resources_with_recommendations"]) for r in made["applications"]] == [
        ("Shop", False, 46.0, 13.5, 3, 2), ("Search", False, 9.0, 0.25, 1, 1), ("Unallocated", True, 7.0, 3.6, 1, 1)]
    assert (made["apart"]["recommendation_count"], made["apart"]["potential_monthly_savings_usd"], made["left_out"]) == (2, 2.0, 0)
    cents = lambda rows: sum(round(r["potential_monthly_savings_usd"] * 100) for r in rows)
    assert cents([*made["applications"], made["apart"]]) == 1935 == round(sum(r["monthly_savings_usd"] for r in recs.values() if r["counted"]) * 100)  # nothing lost, nothing twice


def test_one_application_lists_its_recommendations_and_what_it_is_made_of():
    made, found, preview = read()
    start = DAY - timedelta(days=30)
    shop = optimize_apps.application(recommended(), GROUP, preview, found, "Shop", optimize_apps.athena_resources(made, GROUP, "Shop", start, DAY))
    assert [r["id"] for r in shop["recommendations"]] == ["a", "b", "b2"] and shop["total_recommendations"] == 3 and shop["application"]["potential_monthly_savings_usd"] == 13.5
    assert [(r["name"], r["service"], r["monthly_cost_usd"], r["recommendation_count"], r["potential_monthly_savings_usd"]) for r in shop["resources"]] == [
        ("i-0aa", "AmazonEC2", 40.0, 1, 12.0), ("vol-0bb", "AmazonEC2", 6.0, 2, 1.5)] and not shop["more_resources"]
    apart = optimize_apps.application(recommended(), GROUP, preview, found, None)
    assert [r["id"] for r in apart["recommendations"]] == ["f", "e"] and apart["resources"] == [] and apart["application"]["monthly_cost_usd"] is None
    with pytest.raises(ValueError):
        optimize_apps.application(recommended(), GROUP, preview, found, "Nobody")
    names = {"arn:aws:elasticloadbalancing:eu-central-1:1:loadbalancer/app/shop-LoadB-7loGAX/82f91929ba837bf7": "shop-LoadB-7loGAX", "arn:aws:bedrock-agentcore:eu-central-1:1:runtime/shop_coordinator-LWrSx": "shop_coordinator-LWrSx",
             "i-0aa": "i-0aa", "arn:aws:lambda:us-east-1:1:function:Shop-Web": "Shop-Web", "search-index": "search-index"}
    assert {r: optimize_apps.shown(r) for r in names} == names  # the name people know, in their own spelling


def test_the_tool_gives_the_applications_of_one_business_group(monkeypatch):
    made = bill(LINES)
    made.scope.reference_date, made.scope.workspace_id = DAY.isoformat(), "w"
    monkeypatch.setattr(cloud_tools, "_live_report", lambda backend: recommended())
    monkeypatch.setattr(cloud_tools, "_REPORTS", {})
    listed = cloud_tools.dispatch(made, "dashboard_optimization", {"view": "applications", "virtual": {"app": GROUP}})["summary"]
    assert (listed["view"], listed["group"], listed["rest"], [a["name"] for a in listed["applications"]]) == ("applications", "app", "Unallocated", ["Shop", "Search", "Unallocated"])
    shop = cloud_tools.dispatch(made, "dashboard_optimization", {"view": "application", "virtual": {"app": GROUP}, "value": "Shop"})["summary"]
    assert shop["application"]["name"] == "Shop" and len(shop["recommendations"]) == 3 and len(shop["resources"]) == 2
    assert cloud_tools.dispatch(made, "dashboard_optimization", {"view": "unplaced", "virtual": {"app": GROUP}})["summary"]["total_recommendations"] == 2
    for wrong in ({"view": "application", "virtual": {"app": GROUP}, "value": "Nobody"}, {"view": "applications"}, {"view": "overview", "virtual": {"app": GROUP}},
                  {"view": "applications", "virtual": {"app": {"rules": [{"value": "x", "when": [{"field": "resource", "op": "like", "values": ["'; DROP"]}]}]}}}):
        with pytest.raises(Exception):  # an unknown application, no group, a group where none belongs, a rule that is not a rule
            cloud_tools.dispatch(made, "dashboard_optimization", wrong)


def test_the_action_decides_which_check_fits():
    acts = {"Idle": "delete", "Stop or terminate": "delete", "Release the address or associate it with a running resource": "delete", "MigrateToGraviton": "type", "Rightsize": "type",
            "OVER_PROVISIONED": "type", "Migrate storage to gp3": "type", "Expire noncurrent versions": None, "Investigate whether the gateway is idle or can be consolidated": None, "PurchaseSavingsPlans": None}
    assert {a: safety.action({"action": a}) for a in acts} == acts
    server_, address = safety.item(one("a", "ec2", "i-0aa", 1, arn=SHOP + "instance/i-0aa")), safety.item(one("c", "ec2_other", SHOP + "elastic-ip/eipalloc-0cc", 1))
    assert (server_["resource"], server_["account"], server_["region"], server_["code"]) == ("i-0aa", ONE, "us-east-1", "AmazonEC2") and address["resource"].endswith("elastic-ip/eipalloc-0cc")
    assert safety.item(one("e", "ec2_other", "USE1-PublicIPv4:IdleAddress | AllocateAddressVPC", None)) is None and safety.item({**one("x", "ec2", "i-1", 1), "region": ""}) is None
    plan = safety.plan(recommended()["recommendations"])
    assert [i["id"] for i in plan["wanted"]["delete"]] == ["a", "b", "b2", "c", "d", "f"] and plan["why"] == {"e": safety.A_LOOK}


def test_go_ahead_only_with_a_clean_check_or_a_persons_word():
    r, ok = one("a", "ec2_other", "vol-0bb", 1), {"verdict": "ok", "headline": "Nothing is attached to it.", "facts": ["Nothing read or wrote it in the last 14 days."], "steps": ["Take a snapshot first."], "unknown": []}
    said = lambda *a, **k: (lambda v: (v["verdict"], v["label"], v["by"]))(safety.verdict(*a, **k))
    assert said(r, ok) == ("go", "Go ahead", "check") and safety.verdict(r, ok)["steps"] == ["Take a snapshot first."]
    assert said(r, {**ok, "unknown": ["Could not read its snapshots (AccessDenied)."]}) == ("check", "Check first", "check")  # a check made in part is not a clean check
    assert said({**r, "rollback_possible": "false"}, ok)[0] == "check" and "cannot be undone" in safety.verdict({**r, "rollback_possible": "false"}, ok)["reason"]
    assert said(r, {"verdict": "stop", "headline": "shop-web sends traffic to it."}) == ("keep", "Keep as it is", "check")
    assert said(r, {"verdict": "care", "headline": "It is running but nearly idle."})[0] == said(r, {"verdict": "unknown", "headline": "It could not be checked in AWS."})[0] == "check"
    assert said(r, {"verdict": "gone", "headline": "It no longer exists in AWS."})[1] == "Already gone"
    assert said(r) == ("check", "Check first", "none") and safety.verdict(r)["reason"] == safety.NO_CHECK  # never go without a check
    keep, waste = {"outcome": "keep_justified", "note": "Needed at month-end."}, {"outcome": "confirmed_waste", "note": ""}
    assert said(r, ok, keep) == ("keep", "Keep as it is", "person") and "month-end" in safety.verdict(r, ok, keep)["reason"]
    assert said(r, None, waste) == said(r, {"verdict": "care", "headline": "Nearly idle."}, waste) == ("go", "Go ahead", "person")
    assert said(r, {"verdict": "stop", "headline": "In use."}, waste)[0] == "keep"  # what AWS shows now counts more than what was said before
    many = safety.verdicts([r, one("e", "ec2", "x y", None)], {}, None, {"e": safety.NO_RESOURCE}, read=False)
    assert (many["a"]["reason"], many["e"]["reason"]) == (safety.NOT_READ, safety.NO_RESOURCE)


def test_the_tool_checks_live_once_and_only_inside_the_workspace(monkeypatch):
    from costlens.query import dependencies
    made, asked = bill(LINES), []
    made.scope.workspace_id = "w"
    data = recommended()
    data["recommendations"].append({**one("z", "ec2", "i-0zz", 5), "account_id": "999999999999"})
    monkeypatch.setattr(cloud_tools, "_live_report", lambda backend: data)
    monkeypatch.setattr(cloud_tools, "_SAFE", {})
    monkeypatch.setattr(cloud_tools, "_read_clients", lambda: None)
    without = cloud_tools.dispatch(made, "dashboard_safety", {"ids": ["a", "e"]})
    assert without["read"] is False and without["checks"] == {} and without["why"] == {"e": safety.A_LOOK}
    monkeypatch.setattr(cloud_tools, "_read_clients", lambda: "clients")
    monkeypatch.setattr(dependencies, "check", lambda clients, item, action: asked.append((item["resource"], action)) or
                        {"id": item["id"], "name": item["name"], "verdict": "ok", "headline": "Nothing uses it.", "facts": [], "steps": [], "unknown": [], "chain": [{"kind": "x"}]})
    found = cloud_tools.dispatch(made, "dashboard_safety", {"ids": ["a", "c", "e", "z", "nobody"]})
    assert sorted(asked) == [(SHOP + "elastic-ip/eipalloc-0cc", "delete"), ("i-0aa", "delete")] and set(found["checks"]) == {"a", "c"} and "chain" not in found["checks"]["a"]
    assert [k["id"] for k in found["known"]] == ["a", "c", "e"]  # another account's recommendation is not answered
    cloud_tools.dispatch(made, "dashboard_safety", {"ids": ["a"]})
    assert len(asked) == 2  # kept for fifteen minutes
    for wrong in ([], ["a"] * 13, [1], "a"):
        with pytest.raises(ValueError):
            cloud_tools.dispatch(made, "dashboard_safety", {"ids": wrong})


def test_the_routes_take_a_known_group_and_add_what_people_recorded(server, monkeypatch):  # noqa: F811
    from costlens import server as app
    assert call(server, "POST", "/api/recommendations/safety", {"ids": ["a"]})[0] == 501  # no cloud data here
    monkeypatch.setattr(app.cloud_app, "enabled", lambda: True)
    assert call(server, "POST", "/api/virtual-tags", {"name": "App", "definition": GROUP})[0] in (200, 201)
    asked = []
    monkeypatch.setattr(app.cloud_app, "optimization", lambda view="overview", group="", value="": asked.append((view, group, value)) or {"state": "ok", "view": view})
    assert call(server, "GET", "/api/optimize?view=applications&group=app")[0] == 200 and call(server, "GET", "/api/optimize?view=application&group=app&value=Shop")[0] == 200
    assert call(server, "GET", "/api/optimize?view=unplaced&group=app")[0] == 200 and asked == [("applications", "app", ""), ("application", "app", "Shop"), ("unplaced", "app", "")]
    for wrong in ("view=applications", "view=applications&group=nobody", "view=application&group=app", "view=application&group=app&value=Nobody", "view=applications&group=app&value=Shop"):
        assert call(server, "GET", "/api/optimize?" + wrong)[0] == 400
    assert call(server, "POST", "/api/recommendations/outcome", {"recommendation_id": "a", "outcome": "keep_justified", "note": "Needed at month-end.", "service": "ec2"})[0] == 200
    answer = lambda operation, **more: {"status": "ok", "read": True, "why": {"e|x": safety.NO_RESOURCE}, "known": [{"id": i} for i in more["ids"]],
                                        "checks": {"a": {"verdict": "ok", "headline": "Nothing uses it.", "facts": [], "steps": [], "unknown": []}}}
    monkeypatch.setattr(app.cloud_app, "Client", lambda: type("Runtime", (), {"invoke": staticmethod(answer)})())
    status, made, _ = call(server, "POST", "/api/recommendations/safety", {"ids": ["a", "e|x"]})
    assert status == 200 and made["verdicts"]["a"]["label"] == "Keep as it is" and "month-end" in made["verdicts"]["a"]["reason"] and made["verdicts"]["e|x"]["verdict"] == "check"
    assert call(server, "POST", "/api/recommendations/safety", {"ids": []})[0] == 400 and call(server, "POST", "/api/recommendations/safety", {"ids": ["a"] * 13})[0] == 400


from .test_kpi_tracker import needs_browser  # noqa: E402
from .test_ui import app_url, browser, page, playwright  # noqa: E402,F401 - fixtures

VERDICTS = {"a": {"verdict": "go", "label": "Go ahead", "reason": "A person confirmed this is waste.", "by": "person", "facts": [], "steps": [], "unknown": []},
            "b": {"verdict": "check", "label": "Check first", "reason": "It is running but nearly idle. No load balancer sends traffic to it.", "by": "check", "facts": ["In 14 days the processor stayed below 2%."],
                  "steps": ["Stop it for a week before you delete it."], "unknown": ["Could not read its snapshots (AccessDenied)."]},
            "b2": {"verdict": "keep", "label": "Keep as it is", "reason": "You cannot delete it now: it is attached to shop-web.", "by": "check", "facts": [], "steps": [], "unknown": []}}


@needs_browser
def test_applications_on_the_page(page):  # noqa: F811
    import json
    import os
    from urllib.parse import parse_qs, urlparse
    from costlens.query import optimize_lake
    from .test_optimize_sections import full
    made, found, preview = read()
    data = recommended()
    data["window"], data["totals"] = {"start": "2026-10-21", "end": "2026-11-19"}, {**full()["totals"], "potential_monthly_savings_usd": 19.35, "recommendation_count": 7}
    for r in data["recommendations"]:
        r.update(account=f"Shop account ({ONE})", confidence="medium", risk="medium", effort="Low", title={"a": "Idle server: shop-web", "b": "Disk on gp2: vol-0bb"}.get(r["id"], "Finding " + r["id"]))
    base = {**optimize_lake.common(data), "group": "app", "rest": "Unallocated"}
    asked, checked = [], []

    def answer(route):
        q = parse_qs(urlparse(route.request.url).query)
        view, value = q["view"][0], (q.get("value") or [None])[0]
        asked.append((view, (q.get("group") or [""])[0], value))
        if view == "applications":
            body = {**base, "view": view, **optimize_apps.applications(data, GROUP, preview, found)}
        elif view in ("application", "unplaced"):
            body = {**base, "view": view, **optimize_apps.application(data, GROUP, preview, found, value, optimize_apps.athena_resources(made, GROUP, value, DAY - timedelta(days=30), DAY) if value else None)}
        else:
            body = optimize_lake.view(full(), view)
        route.fulfill(status=200, content_type="application/json", body=json.dumps(body))

    def safe(route):
        ids = json.loads(route.request.post_data)["ids"]
        again = ids == ["b"] and any("b" in before for before in checked)  # asked again after a person recorded a decision
        checked.append(ids)
        kept = {**VERDICTS["b2"], "reason": "A person marked this as needed.", "by": "person"}
        route.fulfill(status=200, content_type="application/json", body=json.dumps({"verdicts": {i: kept if again else VERDICTS[i] for i in ids if i in VERDICTS}}))
    page.route("**/api/optimize?view=*", answer)
    page.route("**/api/recommendations/safety", safe)
    page.route("**/api/virtual-tags", lambda route: route.fulfill(status=200, content_type="application/json", body=json.dumps({"tags": [{"key": "app", **GROUP}, {"key": "team", **GROUP}], "fields": {}, "operators": {}, "can_edit": True})))
    page.reload()
    page.wait_for_selector(".data-card .dc-head")
    root = page.locator("#optimizePage")
    page.evaluate("window.CostLensUI.showView('optimize')")
    root.locator(".opt-section-card").first.wait_for()
    root.get_by_role("button", name="By application").click()
    root.locator('.opt-app[data-app="Shop"]').wait_for()
    assert root.locator(".opt-app b").all_inner_texts() == ["Shop", "Search", "Unallocated", "In no application"] and "Save $13.50" in root.locator('.opt-app[data-app="Shop"]').inner_text()
    assert "3 recommendations for 2 resources" in root.inner_text() and root.locator(".opt-hero strong").inner_text() == "$19.35" and root.locator(".opt-group select").input_value() == "app"
    root.locator('.opt-app[data-app="Shop"]').click()
    root.get_by_text("You could save in Shop").wait_for()
    root.locator(".opt-safe-keep").wait_for()
    assert root.locator("tr[data-rec] .opt-safe").all_inner_texts() == ["Go ahead", "Check first", "Keep as it is"] and sorted(i for ids in checked for i in ids) == ["a", "b", "b2", "e"]  # each one is asked once: a and b were already answered on the first page
    sums = root.locator(".opt-safe-sum").all_inner_texts()
    assert "Safe to do now" in sums[0] and "$12.00" in sums[0] and "$1.50" in sums[1]  # b2 is not counted, so it is in neither amount
    assert root.locator(".opt-res b").all_inner_texts() == ["i-0aa", "vol-0bb"] and "Save $12.00" in root.locator(".opt-res").first.inner_text()
    root.locator('tr[data-rec="b"]').click()
    box = root.locator(".opt-safe-box")
    assert "Stop it for a week" in box.inner_text() and "Could not read its snapshots" in box.inner_text() and "Nothing was changed" in box.inner_text()
    # a recommendation can be investigated and decided wherever it is shown, and the decision changes the answer at once
    assert "Open this service's tab" not in root.inner_text() and "Investigations need a connected AWS account." in root.locator(".opt-detail").inner_text()
    def tagged(route):  # the resource carries an owner tag: it is offered, and can be changed
        found = route.fetch().json()
        route.fulfill(json={**found, "tag_owner": {"tag": "owner", "value": "priya@example.com", "email": "priya@example.com"}})
    page.route("**/api/decisions/options", tagged)
    root.get_by_text("Record your decision").click()
    fields = root.locator(".dec-fields")
    fields.wait_for()  # no note or planned date on the way to approval (29 December 2026)
    if not root.locator(".dec-choice.risky input:checked").count():
        assert fields.locator("textarea").count() == 0
    assert fields.get_by_label("Planned date").count() == 0 and "Planned for" not in fields.inner_text()
    assert fields.get_by_label("Owner email").input_value() == "priya@example.com" and 'From the resource\'s "owner" tag' in fields.inner_text()
    owner = fields.get_by_label("Owner email")
    owner.fill("")
    owner.press_sequentially("eswanth@example.com")  # typed key by key: the cursor stays in the field (29 December 2026)
    assert owner.input_value() == "eswanth@example.com" and page.evaluate("document.activeElement.getAttribute('aria-label')") == "Owner email"
    owner.fill("")  # the Keep test below names no owner
    root.locator('.dec-choice input[value="keep"]').check()  # the choices fit the resource; Keep needs a reason
    root.locator('.dec-fields textarea').fill("Needed at month-end.")
    root.get_by_role("button", name="Save decision").click()
    root.locator('tr[data-rec="b"] .opt-safe-keep').wait_for()
    assert checked[-1] == ["b"] and "A person marked this as needed." in root.locator('tr[data-rec="b"] .opt-safe-cell').inner_text()
    assert root.locator(".opt-safe-box").count() == 1 and "A person marked this as needed." in box.inner_text()  # the open recommendation shows the new answer too
    assert "$0.00" in root.locator(".opt-safe-sum").nth(1).inner_text() and "$1.50 is in use: keep it" in root.locator(".opt-safe-sum").nth(1).inner_text()
    root.get_by_role("button", name="In no application").click()
    root.get_by_text("You could save outside the applications").wait_for()
    assert root.locator("tr[data-rec]").count() == 2 and asked[-1] == ("unplaced", "app", None) and ("application", "app", "Shop") in asked and asked.count(("applications", "app", None)) == 1
    root.get_by_role("button", name="By kind of service").click()
    root.locator(".opt-section-card").first.wait_for()
    for name, width in (("phone", 390), ("wide", 1440)):
        page.set_viewport_size({"width": width, "height": 1000})
        for app in ("", "Shop"):
            page.evaluate("window.CostLensUI.showView('optimize')")
            root.get_by_role("button", name="By application").click()
            root.locator('.opt-app[data-app="Shop"]').wait_for()
            if app:
                root.locator('.opt-app[data-app="Shop"]').click()
                root.locator(".opt-safe-keep").first.wait_for()
            assert page.evaluate("document.documentElement.scrollWidth <= innerWidth + 1"), (name, app)
            text = root.inner_text()
            assert "null" not in text and "undefined" not in text and "NaN" not in text
            if os.environ.get("SHOTS"):
                for scheme in ("light", "dark"):
                    page.emulate_media(color_scheme=scheme)
                    page.wait_for_timeout(250)
                    page.screenshot(path=f"{os.environ['SHOTS']}/apps-{name}-{app or 'list'}-{scheme}.png", full_page=True)
                page.emulate_media(color_scheme="light")
            root.get_by_role("button", name="By kind of service").click()
            root.locator(".opt-section-card").first.wait_for()
    assert not page.errors
