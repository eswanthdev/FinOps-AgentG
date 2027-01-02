"""Optimize by kind of service: everything is in one section, and the sections add up to the report."""
import json

import pytest

from costlens.query import optimization_rules, optimize_ai, optimize_lake, optimize_sections, sections
from tests.ai_pages import open_ai_cloud
from tests.test_optimize_v2 import rec, report
from tests.test_ui import app_url, browser, page, playwright  # noqa: F401 - shared fixtures
from tests.test_ui import chrome

needs_browser = pytest.mark.skipif(not chrome, reason="needs a browser")


def full():
    data = report()
    data["window"] = {"start": "2026-11-17", "end": "2026-12-16"}
    data["totals"] = {"potential_monthly_savings_usd": 103.58, "recommendation_count": 5, "aws_native": 1, "costlens_rules": 4, "monthly_cost_usd": 154.75,
                      "commitments": {"best_single_savings_plan_usd": 0, "reservations_usd": 6.13}}
    data["services"] = [{"key": "ec2", "label": "EC2", "monthly_cost_usd": 100.1, "has_logic": True},
                        {"key": "ec2_other", "label": "EC2-Other", "monthly_cost_usd": 14.62, "has_logic": True, "components": [
                            {"key": "ebs_volumes", "label": "EBS volumes", "monthly_cost_usd": 1.92, "recommendation_count": 1}, {"key": "public_ipv4", "label": "Public IPv4", "monthly_cost_usd": 10.75, "recommendation_count": 1},
                            {"key": "general", "label": "EC2-Other overall", "monthly_cost_usd": None, "recommendation_count": 1}]},
                        {"key": "amazonbedrockagentcore", "label": "Amazon Bedrock AgentCore", "monthly_cost_usd": 40.03, "has_logic": False}, {"key": "kms", "label": "KMS", "monthly_cost_usd": None, "has_logic": True}]
    more = {"account": "Main (1)", "region": "us-east-1", "confidence": "high", "risk": "low", "effort": "Low", "action": "Change", "logic": "", "recommendation_source": "AWS"}
    data["recommendations"] = [{**more, "title": r["id"], "resource_id": r["resource_key"], **r} for r in (
        {**rec("a", "ec2", "i-1", 100.0), "counted": True}, {**rec("b", "ec2_other", "vol-1", 3.48), "counted": True, "component": "EBS volumes"}, {**rec("c", "ec2_other", "ip-1", None), "component": "Public IPv4"},
        {**rec("d", "ec2_other", "x", None, kind="coverage"), "component": "EC2-Other overall"}, {**rec("e", "kms", "key-1", 0.1), "counted": True})]
    return data


def test_ec2_other_is_split_and_nothing_is_lost_or_counted_twice():
    data = full()
    found = {s["id"]: s for s in optimize_sections.build(data)}
    assert list(found) == ["compute", "storage", "network", "ai", "security"]
    assert [(r["name"], r["monthly_cost_usd"]) for r in found["compute"]["services"]] == [("EC2", 100.1), ("Other EC2 charges", 1.95), ("EC2-Other in general", 0.0)]
    assert [(r["name"], r["monthly_cost_usd"], r["potential_monthly_savings_usd"]) for r in found["storage"]["services"]] == [("Disks", 1.92, 3.48)]
    assert found["network"]["services"][0]["name"] == "Public IP addresses" and not found["ai"]["services"][0]["checked"]
    cents = lambda field, rows: sum(round((r[field] or 0) * 100) for r in rows)
    assert cents("monthly_cost_usd", found.values()) == cents("monthly_cost_usd", data["services"]) == 15475
    assert cents("potential_monthly_savings_usd", found.values()) == 10358 and sum(s["recommendation_count"] for s in found.values()) == 5


def test_rounding_of_the_parts_never_changes_the_total():
    data = {"recommendations": [], "services": [{"key": "ec2_other", "label": "EC2-Other", "monthly_cost_usd": 3.0, "components": [{"label": "EBS volumes", "monthly_cost_usd": 2.0}, {"label": "Public IPv4", "monthly_cost_usd": 1.01}]}]}
    assert [(s["id"], s["monthly_cost_usd"]) for s in optimize_sections.build(data)] == [("storage", 1.99), ("network", 1.01)]


def test_every_service_of_the_rules_and_every_part_has_a_place():
    from costlens.query import ec2_other_rules
    assert set(optimize_sections.PARTS) == set(ec2_other_rules.LABEL.values())
    known = {r["service"] for r in optimization_rules.bundled()}
    assert {s for s in known if s != "ec2_other" and optimize_sections.place(s) == "other"} <= {"commitments", "costexplorer", "events", "governance", "greengrass", "iot", "mq", "pinpoint", "servicecatalog", "sns", "sqs", "support",
                                                                                                  "ses", "connect", "workmail", "ivs", "mediaconnect", "mediaconvert", "medialive", "mediapackage",
                                                                                                  "location", "stepfunctions", "iotsitewise", "iottwinmaker"}
    assert set(optimize_sections.SERVICE.values()) | {p[0] for p in optimize_sections.PARTS.values()} <= set(sections.SECTIONS)


def test_a_section_is_a_view_of_the_report():
    storage = optimize_lake.view(full(), "section:storage")
    assert [r["id"] for r in storage["recommendations"]] == ["b"] and storage["section"]["name"] == "Storage" and len(storage["sections"]) == 5
    for name in ("section:databases", "section:nothing"):
        with pytest.raises(ValueError):
            optimize_lake.view(full(), name)


@needs_browser
def test_sections_on_the_page(page):  # noqa: F811
    asked = []

    def answer(route):
        asked.append(route.request.url.split("view=")[1].replace("%3A", ":").replace("%2F", "/"))
        route.fulfill(status=200, content_type="application/json", body=json.dumps(optimize_lake.view(*optimize_ai.choose(full(), asked[-1]))))  # as the server answers
    page.route("**/api/optimize?view=*", answer)
    page.route("**/api/recommendations/safety", lambda route: route.fulfill(status=200, content_type="application/json", body=json.dumps({"verdicts": {}})))
    page.route("**/api/recommendations/reviews?*", lambda route: route.fulfill(status=200, content_type="application/json", body=json.dumps({"service": "ec2_other", "reviews": {}, "outcomes": {}, "investigation_available": False})))
    page.reload()  # the first load has kept the report of the empty test database
    page.wait_for_selector(".data-card .dc-head")
    root = page.locator("#optimizePage")
    page.evaluate("window.CostLensUI.showView('optimize')")
    root.locator(".opt-section-card").first.wait_for()
    assert root.locator(".opt-section-head h3").all_inner_texts() == ["Compute", "Storage", "Network", "Security"]  # AI is in the AI providers workspace
    assert "Save $3.48" in root.locator('[data-section="storage"]').inner_text() and root.get_by_role("button", name="AI recommendations").is_visible()
    root.locator('[data-section="storage"] .opt-section-head').click()
    root.get_by_text("You could save in Storage").wait_for()
    root.get_by_role("button", name="Disks", exact=True).click()
    root.locator(".card-title").first.get_by_text("Disks", exact=True).wait_for()
    assert root.locator("tr[data-rec]").count() == 1 and root.locator(".opt-inner .on").inner_text() == "Disks"
    root.get_by_role("button", name="Network", exact=True).click()
    root.get_by_text("You could save in Network").wait_for()
    assert asked[-1] == "section:network"
    page.set_viewport_size({"width": 390, "height": 844})
    root.get_by_role("button", name="All", exact=True).click()
    root.locator(".opt-hero").wait_for()
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth + 1") and "null" not in root.inner_text() and not page.errors
    if __import__("os").environ.get("SHOT"):
        page.screenshot(path="/tmp/o_m.png")
        page.set_viewport_size({"width": 1440, "height": 1000}); page.wait_for_timeout(300); page.screenshot(path="/tmp/o_l.png")
        page.emulate_media(color_scheme="dark"); page.wait_for_timeout(400); page.screenshot(path="/tmp/o_d.png")
        page.emulate_media(color_scheme="light"); root.locator('[data-section="storage"] .opt-section-head').click(); page.wait_for_timeout(500); page.screenshot(path="/tmp/o_s.png")


@needs_browser
def test_ai_recommendations_are_a_page_of_the_ai_workspace(page):  # noqa: F811
    asked = []

    def answer(route):
        asked.append((route.request.headers.get("x-costlens-cloud"), route.request.url.split("view=")[1].replace("%3A", ":").replace("%2F", "/")))
        route.fulfill(status=200, content_type="application/json", body=json.dumps(optimize_lake.view(*optimize_ai.choose(full(), asked[-1][1]))))
    page.route("**/api/optimize?view=*", answer)
    page.route("**/api/recommendations/safety", lambda route: route.fulfill(status=200, content_type="application/json", body=json.dumps({"verdicts": {}})))
    page.route("**/api/recommendations/reviews?*", lambda route: route.fulfill(status=200, content_type="application/json", body=json.dumps({"service": "ec2_other", "reviews": {}, "outcomes": {}, "investigation_available": False})))
    page.evaluate("window.CostLensUI.showView('optimize')")
    page.locator("#optimizePage").get_by_role("button", name="AI recommendations").click()  # from the cloud's Optimize to the AI providers workspace
    page.locator('#k8sNav [data-ai="aws"].active').wait_for()
    root = page.locator("#aiWorkspacePage .ai-cloud-body")
    root.locator(".opt-section-card").first.wait_for()
    assert page.locator("#topbarTitle").inner_text() == "AI through AWS" and page.locator('#k8sNav [data-part="optimize"]').get_attribute("aria-current") == "page"
    assert root.locator(".opt-section-head h3").all_inner_texts() == ["AI"] and "No check for this yet" in root.locator('[data-section="ai"]').inner_text()
    assert ("aws", "ai/overview") in asked and all(view.startswith("ai/") for cloud, view in asked if cloud == "aws" and view != "overview")
    assert root.locator(".opt-mode").count() == 0 and root.locator(".opt-queue").count() == 0 and "Where the AI you buy through AWS can cost less" in root.inner_text()
    assert page.locator("#k8sNav [data-part]").all_inner_texts() == ["Visualize", "Optimize", "Govern"]  # the three parts drop down below the cloud's name
    assert page.locator('#k8sNav [data-ai="aws"]').get_attribute("aria-expanded") == "true" and page.locator("#aiWorkspacePage [data-part]").count() == 0
    page.locator('#k8sNav [data-ai="aws"]').click()  # a second click folds them away, and the page stays
    assert page.locator("#k8sNav [data-part]").count() == 0 and page.locator('#k8sNav [data-ai="aws"]').get_attribute("aria-expanded") == "false"
    page.locator('#k8sNav [data-ai="aws"]').click()
    page.locator('#k8sNav [data-part="govern"]').click()  # nothing is built for AI there yet, and the page says so
    page.locator("#aiWorkspacePage .ai-govern-soon").wait_for()
    assert "not built yet" in page.locator("#aiWorkspacePage .ai-govern-soon").inner_text()
    assert page.locator("#k8sNav .nav-label, #k8sNav .nav-item").all_inner_texts()[-8:] == ["Bought directly", "Anthropic", "OpenAI", "GitHub Copilot", "Microsoft 365 Copilot", "Cursor", "Optimize", "Connect a provider"]
    page.locator('#k8sNav [data-part="visualize"]').click()  # the same cloud's AI bill is the other half of the page
    page.locator('#k8sNav [data-part="visualize"][aria-current="page"]').wait_for()
    page.evaluate("window.CostLensWorkspaces.aiTab('optimize')")  # the providers' own Optimize, under Bought directly: no cloud is listed there
    page.locator('#k8sNav [data-ai="optimize"].active').wait_for()
    assert page.locator('#aiWorkspacePage tr[data-cloud]').count() == 0 and page.evaluate("window.CostLensUI.state.cloud") == "aws"
    page.evaluate("window.CostLensWorkspaces.aiCloudPage('aws', 'optimize')")
    root.locator(".opt-section-card").first.wait_for()
    for width in (390, 1440):
        page.set_viewport_size({"width": width, "height": 900})
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth + 1")
    assert not page.errors
