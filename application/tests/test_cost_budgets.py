"""Budgets kept in CostLens: what is kept, how a budget is measured, and that each alert is told once."""
import sqlite3
from datetime import date, timedelta

import pytest

from costlens import alerts_sns
from costlens.store import SCHEMA
from costlens.workflow import cost_budgets as budgets

TODAY = date(2026, 12, 21)
GOOD = {"name": "Shop", "period": "monthly", "limit": "3000", "metric": "amortized", "filters": {"vtag:application": ["shop"], "usage_type": ["BoxUsage:t3.large"]},
        "alerts": [{"percent": 100, "on": "forecast"}, {"percent": 80, "on": "actual"}], "emails": ["Owner@X.com", "owner@x.com", "ops@x.com"]}


def db():
    conn = sqlite3.connect(":memory:")
    conn.executescript(SCHEMA)
    return conn


def bill(per_day, skip=()):
    """A query runner that answers with `per_day` cents for every asked day except the skipped ones, like the cloud does."""
    def run(q):
        first, last = date.fromisoformat(q["start"]), date.fromisoformat(q["end"])
        days = [first + timedelta(days=i) for i in range((last - first).days) if (first + timedelta(days=i)) not in skip]
        return {"status": "ok", "buckets": [d.isoformat() for d in days], "bucket_totals_cents": [per_day] * len(days)}
    run.asked = []
    return run


def test_the_period_is_the_calendar_month_quarter_or_year():
    assert budgets.window("monthly", TODAY) == (date(2026, 12, 1), date(2026, 12, 31))
    assert budgets.window("quarterly", date(2026, 5, 9)) == (date(2026, 4, 1), date(2026, 6, 30))
    assert budgets.window("yearly", TODAY) == (date(2026, 1, 1), date(2026, 12, 31))


def test_a_budget_keeps_exactly_what_it_may_and_the_limit_is_exact():
    spec = budgets.clean(GOOD)
    assert spec["limit_nanos"] == 3000 * 100 * 10_000_000 and spec["emails"] == ["ops@x.com", "owner@x.com"]
    assert spec["alerts"] == [{"percent": 80, "on": "actual"}, {"percent": 100, "on": "forecast"}] and spec["filters"]["usage_type"] == ["BoxUsage:t3.large"]
    assert budgets.clean({**GOOD, "limit": "2,500.50"})["limit_nanos"] == 250050 * 10_000_000


@pytest.mark.parametrize("change", [{"name": ""}, {"name": "x" * 101}, {"period": "daily"}, {"limit": "0"}, {"limit": "-5"}, {"limit": "1.234"}, {"limit": "abc"}, {"limit": "1e12"},
                                    {"metric": "made_up"}, {"filters": {"password": ["x"]}}, {"filters": {"service": []}}, {"alerts": [{"percent": 0, "on": "actual"}]},
                                    {"alerts": [{"percent": 50, "on": "maybe"}]}, {"alerts": [{"percent": 50.5, "on": "actual"}]}, {"emails": ["not-an-email"]}, {"extra": 1}])
def test_anything_else_is_refused(change):
    with pytest.raises(ValueError):
        budgets.clean({**GOOD, **change})


def test_a_budget_is_measured_against_the_bill_with_a_day_without_cost_as_zero():
    spec = budgets.clean({**GOOD, "limit": "30"})
    flat = budgets.measure(spec, bill(100), TODAY)  # $1 a day: 21 days billed, 31 expected
    assert (flat["actual"], flat["expected"], flat["low"], flat["high"], flat["state"]) == (2100, 3100, 3100, 3100, "will_exceed")
    assert budgets.measure(budgets.clean({**GOOD, "limit": "20"}), bill(100), TODAY)["state"] == "exceeded"
    assert budgets.measure(budgets.clean({**GOOD, "limit": "40"}), bill(100), TODAY)["state"] == "on_track"
    quiet = budgets.measure(spec, bill(100, skip={date(2026, 12, 5), date(2026, 12, 6)}), TODAY)
    assert quiet["actual"] == 1900, "two days without any cost count as zero"
    nothing = budgets.measure(spec, lambda q: {"status": "insufficient_data"}, TODAY)
    assert nothing["state"] == "no_data" and nothing["actual"] == 0 and nothing["expected"] is None


def test_a_new_cost_with_little_history_has_no_expected_figure_and_is_not_called_over():
    def young(q):
        days = [TODAY - timedelta(days=i) for i in range(5, -1, -1)]
        return {"status": "ok", "buckets": [d.isoformat() for d in days], "bucket_totals_cents": [100] * 6}
    found = budgets.measure(budgets.clean({**GOOD, "limit": "30"}), young, TODAY)
    assert found["expected"] is None and found["state"] == "on_track" and found["actual"] == 600


def test_saving_changing_and_removing():
    conn = db()
    made = budgets.save(conn, "me", GOOD, "2026-12-21T06:00:00+00:00")
    changed = budgets.save(conn, "you", {**GOOD, "id": made["id"], "limit": "4000"}, "2026-12-21T07:00:00+00:00")
    listed = budgets.stored(conn)
    assert len(listed) == 1 and listed[0]["limit_nanos"] == changed["limit_nanos"] == 4000 * 100 * 10_000_000 and listed[0]["updated_by"] == "you" and listed[0]["measured"] is None
    with pytest.raises(ValueError):
        budgets.save(conn, "me", {**GOOD, "id": "f" * 32}, "now")
    budgets.remove(conn, made["id"], "me", "now")
    assert budgets.stored(conn) == []
    with pytest.raises(ValueError):
        budgets.save(conn, "me", {**GOOD, "id": made["id"]}, "now")


def test_each_reached_level_is_told_once_in_a_period_and_again_in_the_next():
    conn, sent = db(), []
    made = budgets.save(conn, "me", {**GOOD, "limit": "25"}, "t0")  # billed 21 = 84% (80% level), expected 31 = 124% (100% level)
    send = lambda email, subject, text: sent.append((email, subject, text)) or True
    first = budgets.check_all(conn, bill(100), TODAY, "2026-12-21T06:00:00+00:00", send, "https://costlens.example")
    assert first == {"budgets": 1, "alerts": 2, "failed": 0} and len(sent) == 4 and {s[0] for s in sent} == {"ops@x.com", "owner@x.com"}
    assert "reached 80% of the limit" in sent[0][1] and "Limit: $25.00" in sent[0][2] and "Billed so far: $21.00" in sent[0][2] and "CostLens's estimate" in sent[0][2]
    assert budgets.check_all(conn, bill(100), TODAY, "2026-12-21T07:00:00+00:00", send)["alerts"] == 0 and len(sent) == 4
    assert budgets.stored(conn)[0]["measured"]["state"] == "will_exceed" and len(budgets.history(conn, made["id"])) == 2
    january = budgets.check_all(conn, bill(100), date(2027, 1, 27), "2027-01-27T06:00:00+00:00", send)
    assert january["alerts"] == 2 and len(sent) == 8


def test_without_a_sender_levels_are_still_recorded_and_one_broken_budget_does_not_stop_the_rest():
    conn = db()
    budgets.save(conn, "me", {**GOOD, "limit": "25", "name": "A"}, "t0")
    budgets.save(conn, "me", {**GOOD, "limit": "25", "name": "B", "filters": {}}, "t1")
    def half(q):
        if q["filters"]:
            raise RuntimeError("the bill did not answer")
        return bill(100)(q)
    assert budgets.check_all(conn, half, TODAY, "now") == {"budgets": 1, "alerts": 2, "failed": 1}
    told = [b for b in budgets.stored(conn) if b["name"] == "B"][0]
    assert all(t["sent_to"] == 0 for t in budgets.history(conn, told["id"]))


class Sns:
    def __init__(self):
        self.subs, self.sent = [], []

    def list_subscriptions_by_topic(self, TopicArn, **_):
        return {"Subscriptions": self.subs}

    def subscribe(self, **asked):
        self.subs.append({"Protocol": "email", "Endpoint": asked["Endpoint"], "SubscriptionArn": "PendingConfirmation", "asked": asked})

    def publish(self, **asked):
        self.sent.append(asked)


def test_each_address_is_its_own_subscription_that_only_gets_its_own_messages():
    sns = Sns()
    sns.subs.append({"Protocol": "email", "Endpoint": "Owner@x.com", "SubscriptionArn": "arn:aws:sns:us-east-1:1:t:abc"})
    known = alerts_sns.states(sns, "arn:topic")
    assert known == {"owner@x.com": "confirmed"}
    alerts_sns.subscribe(sns, "arn:topic", ["owner@x.com", "ops@x.com"], known)
    assert len(sns.subs) == 2 and sns.subs[1]["asked"]["Attributes"]["FilterPolicy"] == '{"to": ["ops@x.com"]}' and sns.subs[1]["asked"]["Protocol"] == "email"
    assert alerts_sns.states(sns, "arn:topic")["ops@x.com"] == "waiting"
    assert alerts_sns.sender(sns, "arn:topic")("ops@x.com", "s" * 150, "text") is True
    assert sns.sent[0]["MessageAttributes"]["to"]["StringValue"] == "ops@x.com" and len(sns.sent[0]["Subject"]) == 100


def test_a_budget_counts_cost_before_credits_unless_asked_otherwise():
    assert budgets.clean(GOOD)["credits"] == "exclude" and budgets.clean({**GOOD, "credits": "include"})["credits"] == "include"
    with pytest.raises(Exception):
        budgets.clean({**GOOD, "credits": "some"})
    asked = []
    budgets.measure(budgets.clean(GOOD), lambda q: asked.append(q["credits"]) or {"status": "insufficient_data"}, TODAY)
    budgets.measure(budgets.clean({**GOOD, "credits": "include"}), lambda q: asked.append(q["credits"]) or {"status": "insufficient_data"}, TODAY)
    older = {k: v for k, v in budgets.clean(GOOD).items() if k != "credits"}  # a budget kept before the choice existed
    budgets.measure(older, lambda q: asked.append(q["credits"]) or {"status": "insufficient_data"}, TODAY)
    assert asked == ["exclude", "include", "exclude"]
