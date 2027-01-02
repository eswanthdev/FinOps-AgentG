"""CostLens's own forecast: small enough to check by hand."""
from datetime import date, timedelta

import pytest

from costlens.query import forecast


def days(first, values):
    return [(first + timedelta(days=i), v) for i, v in enumerate(values)]


def test_a_flat_bill_is_forecast_flat_with_no_range():
    history = days(date(2026, 11, 23), [1000] * 28)  # ends 20 December
    found = forecast.project(history, forecast.month_end(date(2026, 12, 20)))
    month = found["months"][0]
    assert found["level"] == 1000 and found["trend"] == 0
    assert month == {"month": "2026-12", "actual": 20000, "expected": 11000, "total": 31000, "low": 31000, "high": 31000, "days": 11, "complete": True}


def test_too_little_history_gives_no_figure():
    found = forecast.project(days(date(2026, 12, 8), [500] * 13), date(2026, 12, 31))
    assert found == {"status": "short", "days": 13, "needed": 14}


def test_a_rise_is_followed_at_half_speed_for_thirty_days_and_then_held():
    history = days(date(2026, 11, 23), [1000] * 14 + [1140] * 14)
    m = forecast.model(history)
    assert m["trend"] == 5  # (1140 - 1000) / 14 days / 2
    last = history[-1][0]
    weekdayless = dict(m, weekday={})
    assert forecast.day_cost(weekdayless, last + timedelta(days=10)) == 1190
    assert forecast.day_cost(weekdayless, last + timedelta(days=30)) == forecast.day_cost(weekdayless, last + timedelta(days=200)) == 1290


def test_a_falling_bill_never_goes_below_zero():
    history = days(date(2026, 11, 23), [4000] * 14 + [100] * 14)
    found = forecast.project(history, forecast.month_end(date(2026, 12, 20), 3))
    assert all(m["expected"] >= 0 and m["low"] >= m["actual"] for m in found["months"])


def test_quiet_weekends_stay_quiet_in_the_forecast():
    first = date(2026, 11, 23)  # a Monday
    history = days(first, [700 if (first + timedelta(days=i)).weekday() < 5 else 0 for i in range(28)])
    m = forecast.model(history)
    assert forecast.day_cost(m, date(2026, 12, 26)) == 0 and forecast.day_cost(m, date(2026, 12, 28)) == 700  # a Saturday, a Monday
    assert m["spread"] == 0


def test_the_range_widens_with_the_days_ahead_and_holds_the_expected_total():
    history = days(date(2026, 11, 23), [900, 1100] * 14)
    found = forecast.project(history, forecast.month_end(date(2026, 12, 20), 2))
    widths = [m["high"] - m["low"] for m in found["months"]]
    assert widths[0] > 0 and widths == sorted(widths)
    assert all(m["low"] <= m["total"] <= m["high"] for m in found["months"])
    assert [m["month"] for m in found["months"]] == ["2026-12", "2027-01", "2027-02"] and found["months"][1]["actual"] == 0


def test_month_ends_cross_the_year():
    assert forecast.month_end(date(2026, 12, 20)) == date(2026, 12, 31) and forecast.month_end(date(2026, 12, 20), 2) == date(2027, 2, 28)
    assert forecast.month_end(date(2027, 1, 31), 13) == date(2028, 2, 29)


def test_a_report_forecasts_the_whole_and_every_line_and_rejects_other_horizons():
    buckets = [(date(2026, 11, 23) + timedelta(days=i)).isoformat() for i in range(28)]
    result = {"status": "ok", "buckets": buckets, "bucket_totals_cents": [300] * 28, "query": {"group_by": "vtag:application"}, "group_label": "Application",
              "series": [{"key": "shop", "name": "Shop", "values_cents": [200] * 28}, {"key": "new", "name": "New", "values_cents": [0] * 20 + [100] * 8}]}
    found = forecast.report(result, 0)
    assert found["status"] == "ok" and found["until"] == "2026-12-31" and found["whole"]["months"][0]["total"] == 300 * 20 + 300 * 11
    assert found["lines"][0]["months"][0]["total"] == 200 * 31 and found["lines"][0]["past"] == [{"month": "2026-11", "actual": 1600}, {"month": "2026-12", "actual": 4000}]
    with pytest.raises(ValueError):
        forecast.report(result, 2)
    assert forecast.report({"status": "empty", "summary": "No data."}, 0) == {"status": "no_data", "reason": "No data."}


from .test_server import call, server  # noqa: E402,F401 - fixtures


def test_the_route_forecasts_from_the_bill_and_refuses_other_horizons(server):  # noqa: F811
    assert call(server, "POST", "/api/forecast", {"months": 2})[0] == 400
    assert call(server, "POST", "/api/forecast", {"months": "0"})[0] == 400
    status, found, _ = call(server, "POST", "/api/forecast", {"months": 1, "group_by": "service"})
    assert status == 200 and found["status"] in ("ok", "no_data", "short")
    if found["status"] == "ok":
        assert [m["month"] for m in found["whole"]["months"]] == sorted(m["month"] for m in found["whole"]["months"]) and len(found["whole"]["months"]) == 2
        assert all(m["low"] <= m["total"] <= m["high"] for line in found["lines"] if line["status"] == "ok" for m in line["months"])
    assert call(server, "POST", "/api/forecast", {"months": 0, "group_by": "drop table"})[0] == 400


def test_a_chosen_last_day_cuts_the_final_month_short_and_must_lie_ahead():
    buckets = [(date(2026, 11, 21) + timedelta(days=i)).isoformat() for i in range(31)]  # through 21 December
    result = {"status": "ok", "buckets": buckets, "bucket_totals_cents": [100] * 31, "query": {"group_by": None}, "series": []}
    today = date(2026, 12, 21)
    found = forecast.report(result, 0, today, date(2027, 1, 10))
    assert found["until"] == "2027-01-10" and found["through"] == "2026-12-19"
    assert [(m["month"], m["days"], m["complete"]) for m in found["whole"]["months"]] == [("2026-12", 12, True), ("2027-01", 10, False)]
    for bad in (today, date(2026, 12, 1), date(2028, 1, 1)):
        with pytest.raises(ValueError):
            forecast.report(result, 0, today, bad)


def test_the_route_forecasts_cost_before_credits_unless_asked_otherwise(server, monkeypatch):  # noqa: F811
    from costlens.agent import orchestrator
    asked = []
    real = orchestrator.Orchestrator.run_query
    monkeypatch.setattr(orchestrator.Orchestrator, "run_query", lambda self, q, *a, **k: asked.append(q["credits"]) or real(self, q, *a, **k))
    assert call(server, "POST", "/api/forecast", {"months": 0})[0] == 200
    assert call(server, "POST", "/api/forecast", {"months": 0, "credits": "include"})[0] == 200
    assert call(server, "POST", "/api/forecast", {"months": 0, "credits": "some"})[0] == 400
    assert asked[:2] == ["exclude", "include"]


def test_the_method_is_replayed_on_whole_past_months_with_only_what_was_known_then():
    steady = [(date(2026, 8, 15) + timedelta(days=i), 100) for i in range(125)]  # 15 August to 17 December
    found = forecast.backtest(steady)
    assert found["status"] == "ok" and [(s["month"], s["day"]) for s in found["samples"]] == [("2026-09", 10), ("2026-09", 20), ("2026-10", 10), ("2026-10", 20), ("2026-11", 10), ("2026-11", 20)]
    assert all(s["expected"] == s["actual"] and s["off_pct"] == 0.0 and s["inside"] for s in found["samples"])  # August is not whole, December is not over
    assert found["cuts"] == [{"day": 10, "months": 3, "typical_off_pct": 0.0, "inside": 3}, {"day": 20, "months": 3, "typical_off_pct": 0.0, "inside": 3}]
    jump = [(d, v if d < date(2026, 10, 15) else 300) for d, v in steady]  # cost triples in the middle of October
    october = {s["day"]: s for s in forecast.backtest(jump)["samples"] if s["month"] == "2026-10"}
    assert october[10]["actual"] == 14 * 100 + 17 * 300 and october[10]["expected"] == 3100 and october[10]["off_pct"] == -52.3 and october[10]["inside"] is False
    assert abs(october[20]["off_pct"]) < abs(october[10]["off_pct"])  # ten days later the estimate has seen the jump
    assert forecast.backtest(steady[:40]) == {"status": "short", "cuts": [], "samples": []} and forecast.backtest([]) == {"status": "short", "cuts": [], "samples": []}


def test_settled_days_fill_days_without_cost_and_leave_out_today_and_yesterday():
    result = {"status": "ok", "buckets": ["2026-12-15", "2026-12-17", "2026-12-20"], "bucket_totals_cents": [5, 7, 9]}
    assert forecast.settled_days(result, date(2026, 12, 21)) == [(date(2026, 12, 15), 5), (date(2026, 12, 16), 0), (date(2026, 12, 17), 7), (date(2026, 12, 18), 0), (date(2026, 12, 19), 0)]
    assert forecast.settled_days({"status": "insufficient_data"}) == []


def test_the_routes_replay_the_forecast_and_suggest_limits(server):  # noqa: F811
    status, found, _ = call(server, "POST", "/api/forecast/accuracy", {})
    assert status == 200 and found["status"] in ("ok", "short") and set(found) == {"status", "cuts", "samples"}
    status, found, _ = call(server, "POST", "/api/cost-budgets/suggest", {"group_by": "service"})
    assert status == 200 and found["group_by"] == "service" and all(line["suggested"] >= 100 and line["filters"] == {"service": [line["key"]]} for line in found["lines"])
    assert call(server, "POST", "/api/cost-budgets/suggest", {"group_by": "drop table"})[0] == 400
