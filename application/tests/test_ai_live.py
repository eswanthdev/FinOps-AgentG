"""Today's AI spend on AWS from Cost Explorer: the hours of today against the same hours of yesterday. No call reaches AWS; all data is made up."""
from datetime import datetime, timezone

from costlens.query import ai_live

NOW = datetime(2026, 12, 26, 9, 40, tzinfo=timezone.utc)  # ten hours of the day have begun


class Ce:
    def __init__(self, hourly=True, denied=False):
        self.hourly, self.denied, self.asked = hourly, denied, []

    def get_cost_and_usage(self, **asked):
        self.asked.append(asked)
        if self.denied:
            error = Exception("no")
            error.response = {"Error": {"Code": "AccessDeniedException", "Message": "not allowed"}}
            raise error
        if asked["Granularity"] == "HOURLY":
            if not self.hourly:
                error = Exception("off")
                error.response = {"Error": {"Code": "ValidationException", "Message": "Hourly granularity is not enabled."}}
                raise error
            rows = [(f"2026-12-25T{h:02d}:00:00Z", "1.5") for h in range(24)] + [(f"2026-12-26T{h:02d}:00:00Z", "2.25") for h in range(10)]
        else:
            rows = [("2026-12-25", "36"), ("2026-12-26", "22.5")]
        return {"ResultsByTime": [{"TimePeriod": {"Start": s}, "Total": {ai_live.METRIC: {"Amount": a, "Unit": "USD"}}} for s, a in rows]}


def test_today_against_the_same_hours_of_yesterday():
    ce = Ce()
    found = ai_live.read(ce, NOW)
    assert (found["today"], found["yesterday"], found["change"], found["change_pct"], found["day"]) == ("$22.50", "$15.00", "+$7.50", "50%", "2026-12-26")
    assert len(found["hours"]) == 24 and found["hours"][-1] == {"start": "2026-12-26T09:00:00Z", "nanos": 2_250_000_000, "cost": "$2.25", "level": 100}
    assert found["hours"][0]["start"] == "2026-12-25T10:00:00Z" and found["hours"][0]["level"] == 67
    asked = ce.asked[0]
    assert asked["TimePeriod"] == {"Start": "2026-12-25T00:00:00Z", "End": "2026-12-26T10:00:00Z"} and asked["Metrics"] == ["EstimatedContractedCost"]
    assert asked["Filter"] == {"Dimensions": {"Key": "USAGE_TYPE_GROUP", "Values": ["Bedrock: Inference Model (Token)", "Kiro: Credit Pooling Consumption", "Quick: Agent Hour Consumption"]}}


def test_without_hourly_data_the_days_total_still_answers_and_a_refusal_is_said():
    found = ai_live.read(Ce(hourly=False), NOW)
    assert found["status"] == "ok" and found["hourly"] is False and (found["today"], found["yesterday"], found["hours"]) == ("$22.50", "$36.00", [])
    assert "Hourly data is switched off" in found["note"] and "change" not in found
    assert ai_live.read(Ce(denied=True), NOW) == {"status": "unavailable", "reason": "CostLens may not read Cost Explorer in this account."}


def test_an_answer_is_kept_thirty_minutes_and_a_failure_is_not():
    ai_live._kept.clear()
    calls = []
    make = lambda status: lambda: calls.append(status) or {"status": status}  # noqa: E731
    assert ai_live.kept("a", make("unavailable"))["status"] == "unavailable" and ai_live.kept("a", make("ok"))["status"] == "ok"
    assert ai_live.kept("a", make("unavailable"))["status"] == "ok" and calls == ["unavailable", "ok"]  # the kept answer, with no third call
    assert ai_live.kept("b", make("ok")) and calls[-1] == "ok" and len(calls) == 3  # each account has its own


def test_the_route_is_in_the_ai_workspace_and_the_site_role_may_read_cost_explorer():
    from pathlib import Path
    from costlens.workflow import workspace_access
    assert workspace_access.needed("/api/ai-costs/now", "aws") == ("ai", "aws")
    template = (Path(__file__).parents[2] / "infrastructure" / "us-east-1" / "costlens-app.yaml").read_text()
    assert '"ce:GetCostAndUsage", "ce:GetDimensionValues"' in template and "ce:Create" not in template.split('"ce:GetCostAndUsage"')[1].split("]")[0]


def test_the_keep_time_is_thirty_minutes():
    assert ai_live.KEEP_SECONDS == 1800
