"""Govern in the AWS workspace: Policies, Non-compliant and Compliant (resources by service), Ledger and Code; no Violations,
Guardrail drafts or Catalogue rules tabs. The real policy code decides made-up EBS volumes."""
import json
import os

from costlens import store
from costlens.agent import authored_rules
from tests.test_ui import app_url, browser, page, pytestmark  # noqa: F401

GP2 = "v1:" + json.dumps({"service": "ebs", "any_of": [[{"field": "volume_type", "op": "eq", "value": "gp2"}]]}, sort_keys=True, separators=(",", ":"))
REPORT = {"volume_checks": {"account": "207423186978", "region": "us-east-1", "as_of": "2026-12-28", "source": "EC2 DescribeVolumes",
                            "volumes": [{"volume_id": v, "volume_type": t, "state": "in-use", "account": "207423186978", "region": "us-east-1"}
                                        for v, t in (("vol-0aaa", "gp2"), ("vol-0bbb", "gp2"), ("vol-0ccc", "gp3"))]}}


def test_aws_govern_has_resource_tabs_by_service_and_no_violations_or_drafts(page, tmp_path):  # noqa: F811
    conn = store.connect(tmp_path / "gov.sqlite")
    authored_rules.save(conn, "Mark all gp2 volumes as non-compliant", GP2)
    rules = authored_rules.results(conn, REPORT)
    assert [i["service"] for i in rules[0]["failed_items"]] == ["EBS volumes", "EBS volumes"] and rules[0]["compliant_items"][0]["id"] == "vol-0ccc"
    costs = {"state": "ok", "window": {"start": "2026-11-28", "end": "2026-12-27"}, "group": "", "groups": [], "left_out": 0,
             "total": {"display": "$3.20", "nanos": 3_200_000_000, "resources": 2, "unpriced": 0},
             "rules": {rules[0]["rule_key"]: {"display": "$3.20", "nanos": 3_200_000_000, "unpriced": 0,
                                               "items": {"207423186978|us-east-1|vol-0aaa": {"display": "$1.60", "nanos": 1_600_000_000}}}}}

    def answer(route):
        path = route.request.url.split("?")[0].split("//", 1)[1].split("/", 1)[1]
        body = {"api/govern": {"state": "ok", "authored_rules": rules, "policies": [], "violations": [], "guardrails": [], "window": None,
                               "totals": {"open_count": 0, "excepted_count": 0, "spend_display": "$0.00"}, "policy_origin": "AWS", "method": {}},
                "api/govern/costs": costs}.get(path, {"state": "none"})
        route.fulfill(status=200, content_type="application/json", body=json.dumps(body))
    page.route("**/api/govern*", answer)
    page.route("**/api/govern/**", answer)
    page.locator('[data-view="govern"]').click()
    gov = page.locator("#governPage")
    gov.get_by_text("Mark all gp2 volumes as non-compliant").first.wait_for()
    tabs = gov.get_by_role("tab").all_inner_texts()
    assert tabs == ["Policies", "Non-compliant (2)", "Compliant (1)", "Ledger", "Code"]
    gov.get_by_role("tab", name="Non-compliant (2)").click()
    nc = gov.locator("#gov-panel-noncompliant")
    nc.get_by_text("vol-0aaa (207423186978, us-east-1)").wait_for()
    assert nc.locator(".gov-by-service summary").all_inner_texts()[0].startswith("EBS volumes") and "2 non-compliant" in nc.inner_text()
    assert "vol-0bbb" in nc.inner_text() and "vol-0ccc" not in nc.inner_text() and "$1.60 in 30 days" in nc.inner_text()
    if os.environ.get("SHOTS"):
        page.screenshot(path=f"{os.environ['SHOTS']}/aws-govern-noncompliant.png", full_page=True)
    gov.get_by_role("tab", name="Compliant (1)").click()
    ok = gov.locator("#gov-panel-compliant")
    ok.get_by_text("vol-0ccc (207423186978, us-east-1)").wait_for()
    assert "EBS volumes" in ok.inner_text() and "Passes: Mark all gp2 volumes as non-compliant" in ok.inner_text()
    green = ok.locator("li").first.evaluate("e => getComputedStyle(e).color")  # compliant rows are green, non-compliant red
    red = nc.locator("li").first.evaluate("e => getComputedStyle(e).color")
    assert green == "rgb(27, 122, 70)" and green != red
    for width in (1440, 390):
        page.set_viewport_size({"width": width, "height": 900})
        assert page.evaluate("document.documentElement.scrollWidth <= document.documentElement.clientWidth + 1")
    if os.environ.get("SHOTS"):
        page.screenshot(path=f"{os.environ['SHOTS']}/aws-govern-compliant-390.png", full_page=True)
    assert not page.errors
