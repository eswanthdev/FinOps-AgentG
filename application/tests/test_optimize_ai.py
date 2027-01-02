"""AI recommendations are shown in the AI providers workspace alone (owner's decision, 2 January 2027)."""
import pytest

from costlens.query import optimize_ai, optimize_lake


def rec(id_, service, saving, **more):
    return {"id": id_, "service": service, "monthly_savings_usd": saving, "current_monthly_cost_usd": saving * 2, "counted": True, "kind": "resource",
            "source_type": "costlens_rule", "account_id": "1", "title": id_, "action": "Change it", **more}


def row(key, cost, saving, count, **more):
    return {"key": key, "label": key, "monthly_cost_usd": cost, "potential_monthly_savings_usd": saving, "recommendation_count": count, "has_logic": True, **more}


@pytest.fixture
def report():
    recs = [rec("a", "ec2", 40.0, source_type="aws_native"), rec("b", "bedrock", 25.5), rec("c", "sagemaker", 10.0, source_type="aws_native"), rec("d", "s3", 4.5)]
    rows = [row("ec2", 900.0, 40.0, 1), row("bedrock", 300.0, 25.5, 1), row("sagemaker", 120.0, 10.0, 1), row("s3", 80.0, 4.5, 1), row("rds", 50.0, 0, 0)]
    return {"state": "ok", "version": 2, "generated": "2027-01-02", "window": {"start": "2026-12-03", "end": "2027-01-01"}, "services": rows,
            "tabs": [{"key": r["key"], "label": r["key"], "recommendation_count": r["recommendation_count"]} for r in rows], "recommendations": recs,
            "totals": {"potential_monthly_savings_usd": 80.0, "recommendation_count": 4, "aws_native": 2, "costlens_rules": 2, "monthly_cost_usd": 1450.0,
                       "commitments": {"best_single_savings_plan_usd": 12.0, "reservations_usd": 3.0}},
            "sources": {}, "notes": [], "method": {}, "commitments": None, "catalogue": {"by_service": {}, "source": {}}}


def test_every_recommendation_is_in_exactly_one_half(report):
    ai, rest = optimize_ai.part(report, True), optimize_ai.part(report, False)
    assert [r["id"] for r in ai["recommendations"]] == ["b", "c"]
    assert [r["id"] for r in rest["recommendations"]] == ["a", "d"]
    assert [s["key"] for s in ai["services"]] == ["bedrock", "sagemaker"]
    assert {t["key"] for t in rest["tabs"]} == {"ec2", "s3", "rds"}


def test_the_halves_add_up_to_the_whole(report):
    ai, rest = optimize_ai.part(report, True)["totals"], optimize_ai.part(report, False)["totals"]
    whole = report["totals"]
    for key in ("potential_monthly_savings_usd", "monthly_cost_usd", "recommendation_count", "aws_native", "costlens_rules"):
        assert ai[key] + rest[key] == whole[key]
    assert (ai["potential_monthly_savings_usd"], rest["potential_monthly_savings_usd"]) == (35.5, 44.5)


def test_commitments_stay_with_the_cloud(report):
    assert optimize_ai.part(report, True)["totals"]["commitments"] is None
    assert optimize_ai.part(report, False)["totals"]["commitments"] == report["totals"]["commitments"]


def test_the_report_itself_is_not_changed(report):
    optimize_ai.part(report, True)
    assert report["totals"]["recommendation_count"] == 4 and len(report["services"]) == 5


def test_a_section_the_cloud_gave_wins_over_the_service_name():
    assert optimize_ai.is_ai({"key": "openai", "section": "ai"})
    assert not optimize_ai.is_ai({"service": "bedrock", "section": "compute"})  # a savings plan placed with compute stays there


def test_the_cloud_page_shows_no_ai_and_the_ai_workspace_nothing_else(report):
    cloud = optimize_lake.view(*optimize_ai.choose(report, "overview"))
    assert [s["id"] for s in cloud["sections"]] == ["compute", "storage", "databases"]
    assert [r["id"] for r in cloud["top_recommendations"]] == ["a", "d"] and cloud["totals"]["potential_monthly_savings_usd"] == 44.5
    ai = optimize_lake.view(*optimize_ai.choose(report, "ai/overview"))
    assert [s["id"] for s in ai["sections"]] == ["ai"]
    assert [r["id"] for r in ai["top_recommendations"]] == ["b", "c"] and ai["totals"]["potential_monthly_savings_usd"] == 35.5


def test_the_ai_section_is_not_a_view_of_the_cloud_page(report):
    with pytest.raises(ValueError):
        optimize_lake.view(*optimize_ai.choose(report, "section:ai"))
    assert optimize_lake.view(*optimize_ai.choose(report, "ai/section:ai"))["total_recommendations"] == 2


def test_one_service_is_read_from_the_half_it_is_in(report):
    for asked in ("service:bedrock", "ai/service:bedrock"):  # a decision names the service, whichever workspace it is taken in
        found = optimize_lake.view(*optimize_ai.choose(report, asked))
        assert [r["id"] for r in found["recommendations"]] == ["b"] and [s["id"] for s in found["sections"]] == ["ai"]
    found = optimize_lake.view(*optimize_ai.choose(report, "service:ec2"))
    assert [s["id"] for s in found["sections"]] == ["compute", "storage", "databases"]


def test_the_work_queue_and_the_waste_check_read_the_whole_report(report):
    for view in ("actions", "waste", "commitments", "governance"):
        assert optimize_ai.choose(report, view) == (report, view)


def test_a_report_that_could_not_be_made_is_passed_on():
    down = {"state": "unavailable", "reason": "No cost yet"}
    assert optimize_ai.choose(down, "ai/overview") == (down, "overview")
