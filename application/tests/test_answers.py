"""What one answer costs: priced from the bill, failed tries included, and nothing unknown shown as free."""
import json
from datetime import date

import pytest

from costlens.agent import session
from costlens.query import answers as w
from tests.test_ui import app_url, browser, page, pytestmark as needs_browser

DAY, USD = date(2026, 12, 16), 10**9
MODEL = "us.maker.demo-1.0"


def use(kind, usd, q, place="USE1", tier="standard", series=()):
    return {"usage": f"{place}-maker.demo-1.0-mantle-{kind}-tokens-{tier}", "unit": "1K tokens", "model": "", "n": int(usd * USD), "q": str(q), "series": list(series)}


# dollars per 1,000 tokens: input 1, cache read 0.1, cache write 1.25, output 5
USAGE = [use("input", 10, 10), use("cache-read", 2, 20), use("cache-write", 12.5, 10), use("output", 50, 10), use("output", 900, 10, "EUC1", "global-standard")]
FACTS = {"usage": USAGE, "days": [{"day": "2026-12-14"}, {"day": "2026-12-15"}, {"day": "2026-12-16"}],
         "who": [{"name": "app-role", "kind": "tokens", "series": [["2026-12-14", 40 * USD], ["2026-12-16", 7 * USD]]}, {"name": "other", "kind": "tokens", "series": [["2026-12-14", 99 * USD]]}]}


def run(conn, time, status="ok", label=f"What-if · {MODEL}", user="me", question="What if I stop it?", **tokens):
    split = {k: tokens.get(k, 0) for k in ("input_tokens", "output_tokens", "cache_read_tokens", "cache_write_tokens")}
    result = {"status": status, "reason": "limit", **split, "trace": tokens.get("trace", []), **({"model_usage": [{"model": MODEL, **split}]} if tokens.get("split", True) else {}), **({"usage_complete": False} if tokens.get("lost") else {})}
    n = session.record_run(conn, user, None, label, question, result, 4000)
    conn.execute("UPDATE agent_runs SET started_at=? WHERE id=?", (time, n))
    return n


def test_an_answer_is_priced_from_the_bill_with_failed_tries(fresh_conn):
    first = run(fresh_conn, "2026-12-14T10:00:00+00:00", input_tokens=1000, cache_read_tokens=10000, cache_write_tokens=4000, output_tokens=2000)  # 1 + 1 + 5 + 10
    run(fresh_conn, "2026-12-14T11:00:00+00:00", user="you", input_tokens=1000)  # 1
    run(fresh_conn, "2026-12-14T12:00:00+00:00", status="failed", output_tokens=1200)  # 6
    run(fresh_conn, "2026-12-14T13:00:00+00:00", status="failed", lost=True)
    run(fresh_conn, "2026-12-14T14:00:00+00:00", label="AgentCore · model gateway")
    r = w.report(fresh_conn, FACTS, 30, DAY, "me", "app-role")
    assert (r["answers"], r["total"], r["each"], r["typical"], r["dearest"], r["thousand"]) == (2, "$24.00", "$12.00", "$9.00", "$17.00", "$12,000.00")
    assert r["failed"] == {"count": 2, "cost": "$6.00", "unknown": 1} and r["code"] == 1 and "failed tries included" in r["lead"]
    assert {p["id"]: p["cost"] for p in r["parts"]} == {"output": "$16.00", "cachewrite": "$5.00", "input": "$2.00", "cacheread": "$1.00"}
    assert [d["question"] for d in r["dear"]] == ["What if I stop it?", None]  # the words of another person are never shown
    assert r["check"] == {"days": 1, "billed": "$40.00", "explained": "$24.00", "share": "60%", "over": False}  # the newest billed day is left out
    session.set_feedback(fresh_conn, "me", first, -1)
    again = w.report(fresh_conn, FACTS, 30, DAY, "me")
    assert again["each"] == "$24.00" and again["bad"] == {"count": 1, "cost": "$17.00"} and again["check"] is None


def test_older_answers_use_the_average_price_and_say_so(fresh_conn):
    run(fresh_conn, "2026-12-14T10:00:00+00:00", split=False, input_tokens=4000, output_tokens=1000)
    r = w.report(fresh_conn, FACTS, 30, DAY, "me")
    assert r["approximate"] == 1 and r["total"] == "$7.45"  # 24.5 / 40 for each 1,000 tokens read, and 5 written


def test_a_failed_try_without_a_recorded_cost_is_not_called_included(fresh_conn):
    run(fresh_conn, "2026-12-14T10:00:00+00:00", input_tokens=1000)
    run(fresh_conn, "2026-12-14T11:00:00+00:00", status="failed", lost=True)
    r = w.report(fresh_conn, FACTS, 30, DAY, "me")
    assert "included" not in r["lead"] and r["failed"] == {"count": 1, "cost": "$0.00", "unknown": 1}


def test_nothing_unknown_is_shown_as_free(fresh_conn):
    assert w.report(fresh_conn, FACTS, 30, DAY, "me")["status"] == "no_data"
    run(fresh_conn, "2026-12-14T10:00:00+00:00", input_tokens=4000, output_tokens=1000)
    assert w.report(fresh_conn, {**FACTS, "usage": [use("input", 10, 10)]}, 30, DAY, "me")["status"] == "no_price"
    assert w.report(fresh_conn, {**FACTS, "usage": []}, 30, DAY, "me")["status"] == "no_price"


@pytest.mark.parametrize("model,price", [("us.maker.demo-1.0", 5), ("global.maker.demo-1.0", 90), ("maker.other-2", None)])
def test_the_price_group_follows_the_model_id(model, price):
    found = w.price_for(model, w.bill_prices(USAGE))
    assert (found and int(found["output"])) == (price and price * 10**6)


def test_amounts_below_a_cent():
    assert [w.small(n) for n in (0, 400_000, 7_840_000, 9_990_000, 10_000_000, 25_000_000)] == ["$0.00", "less than 0.1 cents", "0.8 cents", "1.0 cents", "$0.01", "$0.02"]


@needs_browser
def test_the_section_on_the_page(page, fresh_conn):
    from costlens.query import aicost
    run(fresh_conn, "2026-12-14T10:00:00+00:00", input_tokens=1000, output_tokens=2000, question="<b>What if</b> I stop it?")
    facts = {"days": [{"day": "2026-12-14", "kind": "tokens", "idle": False, "n": 40 * USD}, {"day": "2026-12-15", "kind": "tokens", "idle": False, "n": USD}], "agents": [], "usage": USAGE[:4], "apps": [], "owner_key": None, "app_key": None,
             "who": [{"name": "app-role", "account": "1", "kind": "tokens", "owner": "", "n": 41 * USD, "series": [["2026-12-14", 40 * USD], ["2026-12-15", USD]]}]}
    body = {**aicost.report(facts, 30), "answers": w.report(fresh_conn, facts, 30, DAY, "me", "app-role")}
    page.route("**/api/ai-costs?*", lambda route: route.fulfill(status=200, content_type="application/json", body=json.dumps(body)))
    page.locator("#question").fill("What does one answer cost?")
    page.keyboard.press("Enter")
    card = page.locator('.msg [data-section="answers"]')
    card.get_by_text("One AI answer from CostLens costs about $11.00").wait_for()
    card.locator(".ai-dear summary").click()
    assert "<b>What if</b> I stop it?" in card.inner_text() and "28%" in card.inner_text()
    page.set_viewport_size({"width": 390, "height": 844})
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth + 1") and not page.errors
    card.screenshot(path="/tmp/answers.png") if __import__("os").environ.get("SHOT") else None
