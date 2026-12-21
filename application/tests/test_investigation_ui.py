"""The investigation of one recommendation on screen: verdict, facts, load per day, and questions that stay with it."""
import json
import os

from tests.test_ui import app_url, browser, chrome, page, playwright  # noqa: F401 - fixtures

FACTS = {"kind": "server", "exists": False, "state": "deleted", "resource": "i-0abc", "type": "t3.small", "size": "2 vCPU, 2 GB memory", "owner": "",
         "created_by": "user Finops-agent on 4 November at 10:19 UTC, as part of the CloudFormation stack shop", "deleted_by": "the root user on 15 December at 14:13 UTC, through the AWS console",
         "load": {"known": True, "cpu_average": "1.7%", "cpu_busiest_5_minutes": "48.0% on 1 December", "memory": "Not measured. AWS sees memory only when the CloudWatch agent runs on the server, and it does not.",
                  "daily_cpu": [[f"2026-12-{d:02d}", 1.8, 48.0 if d == 1 else 3.4] for d in range(1, 16)]},
         "comparison": {"from": "t3.small", "to": "t4g.small", "result": "fits", "summary": "The measured load fits on t4g.small.", "other_processor": "It needs an ARM image.", "assumption": "One new vCPU is counted as one old vCPU.",
                        "checks": [{"what": "Processor, all day", "result": "fits", "text": "The load would be 1.7% on average."}, {"what": "Memory", "result": "check", "text": "2 GB now, 2 GB after."}]}}
ANSWER = "Verdict: Already gone\nConfidence: high\nSummary: The server was deleted on 15 December, so there is nothing left to save.\nEvidence:\n- It ran at 1.7% on average.\nNot known:\n- Nothing\nNext steps:\n- Close this recommendation."
BUILD = """([facts, answer]) => {
  const state = { investigation: { id: 1, status: 'ok', verdict: 'Already gone', confidence: 'high', created_at: '2026-12-17T10:00:00+00:00', answer, facts, trace: [] }, questions: [] };
  const ctx = { info: { investigation_available: true, outcomes: { needs_owner: 'Needs owner' } }, review: () => state, set: p => Object.assign(state, p), changed() {}, slug: t => t.toLowerCase().replace(/[^a-z0-9]+/g, '-') };
  const host = document.querySelector('main') || document.body;
  host.replaceChildren(window.CostLensInvestigation.block({ id: 'coh-1', service: 'ec2' }, ctx));
}"""


def test_verdict_facts_and_a_question(page, app_url):  # noqa: F811
    asked = []
    page.route("**/api/recommendations/ask", lambda route: (asked.append(json.loads(route.request.post_data)), route.fulfill(status=200, content_type="application/json", body=json.dumps(
        {"id": 1, "recommendation_id": "coh-1", "status": "ok", "question": asked[-1]["question"], "answer": "No. It ran at **1.7%** on average.\n- Memory stays the same.", "trace": [{"tool": "recommendation"}, {"tool": "resource_facts"}]})))[1])
    page.goto(app_url)
    page.wait_for_load_state("networkidle")
    page.evaluate(BUILD, [FACTS, ANSWER])
    box = page.locator(".inv-box")
    assert box.locator(".inv-verdict").inner_text() == "Already gone" and "Verdict:" not in box.inner_text()
    words = box.locator(".inv-facts").inner_text()
    assert "Deleted" in words and "Finops-agent" in words and "Not recorded" in words and "t3.small to t4g.small" in words
    assert box.locator(".inv-load rect").count() == 30 and box.get_by_text("What is not known").count() == 0
    red = lambda selector: page.evaluate("([s]) => { const c = getComputedStyle(document.querySelector(s)).color.match(/\\d+/g).map(Number); return c[0] > c[1] + 60 && c[0] > c[2] + 60; }", [selector])
    assert red(".inv-ask h4") and red(".inv-chips .btn-ghost")  # asking is set apart in red
    box.get_by_role("button", name="Will it get slower on t4g.small?").click()
    answer = box.locator(".whatif-answer")
    answer.get_by_text("No. It ran at 1.7% on average.").wait_for()
    assert red(".inv-ask .whatif-q")
    assert asked == [{"recommendation_id": "coh-1", "question": "Will it get slower on t4g.small?"}]
    for name, width in (("wide", 1440), ("phone", 390)):
        page.set_viewport_size({"width": width, "height": 1000})
        assert page.evaluate("document.querySelector('.inv-box').scrollWidth <= document.querySelector('.inv-box').clientWidth + 1")
        if os.environ.get("SHOTS"):
            for scheme in ("light", "dark"):
                page.emulate_media(color_scheme=scheme)
                box.screenshot(path=f"{os.environ['SHOTS']}/{name}-{scheme}.png")
