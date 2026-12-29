"""Idle resources: what costs money while doing nothing, by kind of service, each resource counted once."""
import json

import pytest

from costlens.query import optimize_idle, optimize_lake
from tests.test_optimize_sections import full
from tests.test_optimize_v2 import rec
from tests.test_ui import app_url, browser, page, playwright  # noqa: F401 - shared fixtures
from tests.test_ui import chrome

needs_browser = pytest.mark.skipif(not chrome, reason="needs a browser")


def idle_report():
    data = full()
    more = {"account": "Main (1)", "account_id": "111", "region": "us-east-1", "confidence": "high", "risk": "low", "effort": "Low", "logic": "", "recommendation_source": "AWS"}
    data["recommendations"] += [{**more, "title": r["id"], "resource_id": r["resource_key"], **r} for r in (
        # an idle server: Cost Optimization Hub's stop, and CostLens's rule for the same server; the larger saving is counted
        {**rec("hub-stop", "ec2", "i-9", 40.0), "action": "Stop", "current_monthly_cost_usd": 40.0, "resource_type": "Ec2Instance", "counted": True},
        {**rec("rule-idle", "ec2", "i-9", 35.0, "costlens_rule"), "rule_id": "ec2-remove-idle-instances", "action": "Stop or terminate",
         "current_monthly_cost_usd": 40.0, "resource_type": "EC2 instance"},
        # a disk no server uses, in EC2-Other's disks
        {**rec("rule-vol", "ec2_other", "vol-9", 8.0, "costlens_rule"), "rule_id": "ebs-delete-unattached-volumes", "component": "EBS volumes", "action": "Delete",
         "current_monthly_cost_usd": 8.0, "resource_type": "EBS volumes", "counted": True},
        # a load balancer without traffic, whose cost is not on the bill by name
        {**rec("rule-elb", "elb", "lb-9", 16.2, "costlens_rule"), "rule_id": "elb-no-connections-14-days", "action": "Delete", "resource_type": "Load balancer", "counted": True},
        # not idle: a larger server than its load, little traffic, and a commitment
        {**rec("hub-size", "ec2", "i-8", 12.0), "action": "Rightsize", "counted": True},
        {**rec("rule-low", "vpc", "vpce-1", 3.0, "costlens_rule"), "rule_id": "vpc-interface-endpoint-low-utilization", "action": "Review", "counted": True},
        {**rec("rule-ri", "rds", "rds-res", 9.0, "costlens_rule", "commitment"), "rule_id": "rds-reservation-coverage", "action": "Delete"})]
    return data


def test_what_counts_as_idle_in_every_cloud():
    idle = optimize_idle.is_idle
    assert idle({"kind": "resource", "source_type": "aws_native", "action": "Stop"}) and idle({"kind": "resource", "source_type": "aws_native", "action": "Delete"})
    assert not idle({"kind": "resource", "source_type": "aws_native", "action": "Rightsize"})
    assert not idle({"kind": "commitment", "source_type": "aws_native", "action": "Delete"})
    assert idle({"kind": "resource", "rule_id": "ec2-terminate-stopped-instances"}) and idle({"kind": "resource", "rule_id": "ebs-old-snapshots"})
    assert not idle({"kind": "resource", "rule_id": "ct-multiple-trails", "action": "Delete"})  # a rule decides by what it finds, not by its action
    assert not idle({"kind": "resource", "rule_id": "vpc-interface-endpoint-low-utilization"}) and not idle({"kind": "resource", "rule_id": "ec2-nightly-shutdown"})
    assert idle({"kind": "resource", "rule_id": "some-new-unused-thing"})  # a later rule that says it in its name
    # Google Cloud: the idle recommenders, and CostLens's own checks
    assert idle({"kind": "resource", "source_type": "gcp_native", "type_id": "google.compute.disk.IdleResourceRecommender"})
    assert idle({"kind": "resource", "source_type": "gcp_native", "type_id": "google.cloudsql.instance.IdleRecommender"})
    assert not idle({"kind": "resource", "source_type": "gcp_native", "type_id": "google.compute.instance.MachineTypeRecommender"})
    assert all(idle({"kind": "resource", "rule_id": r}) for r in ("gcp-disk-unattached", "gcp-ip-unused", "gcp-snapshot-old", "gcp-vm-stopped-disks"))
    assert not idle({"kind": "resource", "rule_id": "gcp-vm-nonprod-hours"})
    # Azure
    assert all(idle({"kind": "resource", "rule_id": r}) for r in ("az-disk-unattached", "az-vm-deallocated-disks", "az-lb-empty", "az-plan-stopped"))
    assert not idle({"kind": "resource", "rule_id": "az-vm-underused"})


def test_the_idle_view_groups_by_kind_of_service_and_counts_each_resource_once():
    found = optimize_lake.view(idle_report(), "idle")
    assert found["view"] == "idle" and [r["id"] for r in found["recommendations"]] == ["hub-stop", "rule-idle", "rule-elb", "rule-vol"]  # the biggest saving first
    total = found["idle"]
    # three resources: the server once at $40, the disk $8, and the load balancer, which the bill does not name, at its saving
    assert (total["resource_count"], total["priced_resources"], total["unpriced_resources"], total["monthly_cost_usd"]) == (3, 2, 0, 64.2)
    assert total["potential_monthly_savings_usd"] == 64.2  # 40 + 8 + 16.20: only what Optimize counts, never the rule's 35 again
    assert [(s["id"], s["resource_count"], s["monthly_cost_usd"]) for s in found["idle_sections"]] == [("compute", 1, 40.0), ("network", 1, 16.2), ("storage", 1, 8.0)]
    cents = lambda field: sum(round(s[field] * 100) for s in found["idle_sections"])
    assert cents("monthly_cost_usd") == 6420 and cents("potential_monthly_savings_usd") == 6420


def test_one_kind_of_service_shows_its_kinds_of_resource():
    storage = optimize_lake.view(idle_report(), "idle:storage")
    assert [r["id"] for r in storage["recommendations"]] == ["rule-vol"] and storage["section"]["name"] == "Storage"
    assert storage["section"]["kinds"] == [{"name": "EBS volumes", "resource_count": 1, "monthly_cost_usd": 8.0, "potential_monthly_savings_usd": 8.0}]
    assert len(storage["idle_sections"]) == 3  # the picks stay
    with pytest.raises(ValueError):
        optimize_lake.view(idle_report(), "idle:databases")


def test_nothing_idle_is_an_empty_view_not_an_error():
    found = optimize_lake.view(full(), "idle")
    assert found["idle"]["resource_count"] == 0 and found["idle_sections"] == [] and found["recommendations"] == []


@needs_browser
def test_idle_resources_on_the_page(page):  # noqa: F811
    asked = []

    def answer(route):
        asked.append(route.request.url.split("view=")[1].replace("%3A", ":"))
        route.fulfill(status=200, content_type="application/json", body=json.dumps(optimize_lake.view(idle_report(), asked[-1])))
    page.route("**/api/optimize?view=*", answer)
    page.route("**/api/recommendations/safety", lambda route: route.fulfill(status=200, content_type="application/json", body=json.dumps({"verdicts": {}})))
    page.route("**/api/recommendations/reviews?*", lambda route: route.fulfill(status=200, content_type="application/json", body=json.dumps({"service": "ec2", "reviews": {}, "outcomes": {}, "investigation_available": False})))
    page.reload()
    page.wait_for_selector(".data-card .dc-head")
    root = page.locator("#optimizePage")
    page.evaluate("window.CostLensUI.showView('optimize')")
    root.locator(".opt-section-card").first.wait_for()
    root.get_by_role("button", name="Idle resources", exact=True).click()
    root.get_by_text("Idle resources cost").wait_for()
    assert asked[-1] == "idle" and "$64.20" in root.locator(".opt-hero").inner_text() and "without a price" not in root.locator(".opt-hero").inner_text()
    assert root.locator(".opt-idle-row b").all_inner_texts() == ["Compute", "Network", "Storage"] and root.locator("tr[data-rec]").count() == 4
    root.locator('.opt-idle-row[data-idle="storage"]').click()
    root.get_by_text("Idle storage costs").wait_for()
    assert asked[-1] == "idle:storage" and root.locator("tr[data-rec]").count() == 1 and "EBS volumes" in root.locator(".opt-idle-row").first.inner_text()
    assert root.locator(".opt-inner .on").inner_text().startswith("Storage")
    page.set_viewport_size({"width": 390, "height": 844})
    root.get_by_role("button", name="All", exact=True).click()
    root.get_by_text("Idle resources cost").wait_for()
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth + 1") and "null" not in root.inner_text() and "undefined" not in root.inner_text() and not page.errors
    root.get_by_role("button", name="By kind of service", exact=True).click()
    root.locator(".opt-section-head h3").first.wait_for()  # views are kept for five minutes, so the overview may come from the page's cache
    assert root.locator(".opt-idle-row").count() == 0
    if __import__("os").environ.get("SHOT"):
        root.get_by_role("button", name="Idle resources", exact=True).click(); root.get_by_text("Idle resources cost").wait_for()
        page.wait_for_timeout(300); page.screenshot(path="/tmp/idle_m.png", full_page=True)
        page.set_viewport_size({"width": 1440, "height": 1000}); page.wait_for_timeout(300); page.screenshot(path="/tmp/idle_l.png", full_page=True)
        page.emulate_media(color_scheme="dark"); page.wait_for_timeout(400); page.screenshot(path="/tmp/idle_d.png", full_page=True)
        page.emulate_media(color_scheme="light"); root.locator('.opt-idle-row[data-idle="storage"]').click(); page.wait_for_timeout(500); page.screenshot(path="/tmp/idle_s.png", full_page=True)
