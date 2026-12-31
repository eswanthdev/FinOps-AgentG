"""Fix the waste first, then commit: what open Optimize recommendations would remove, before a person or the policy buys."""
from decimal import Decimal

from costlens import store
from costlens.query import optimize_lake, waste_first
from costlens.workflow import coverage_policy as policy

from .test_coverage_policy import DAY, NOW, Console, answer, last, plan, setup
from .test_purchases import ORDER, Aws
from .test_server import call, server  # noqa: F401 - fixtures


def rec(id, service, usd, counted=True, **more):
    return {"id": id, "service": service, "region": "us-east-1", "monthly_savings_usd": usd, "kind": "resource", "counted": counted, "source_type": "costlens_rule", **more}


def report():
    return {"state": "ok", "version": 1, "window": {"start": "2026-12-01", "end": "2026-12-30"}, "generated": "2026-12-31", "recommendations": [
        rec("idle-server", "ec2", 73.0, rule_id="ec2-remove-idle-instances"),           # idle, and use a Compute plan pays for: $0.10 an hour
        rec("smaller-server", "ec2", 36.5, source_type="aws_native", action="Rightsize"),  # not idle, still use a plan pays for
        rec("other-region", "ec2", 7.3, region="eu-west-1", source_type="aws_native", action="Rightsize"),
        rec("stopped-server", "ec2", 20.0, rule_id="ec2-terminate-stopped-instances"),  # idle, but a stopped server uses no plan
        rec("disk", "ec2_other", 8.0, rule_id="ebs-delete-unattached-volumes"),         # idle, never plan use
        rec("database", "rds", 146.0, source_type="aws_native", action="Rightsize", resource_type="RdsDbInstance"),
        rec("database-disk", "rds", 30.0, source_type="aws_native", action="Upgrade", resource_type="RdsDbInstanceStorage"),
        rec("second-finding", "ec2", 500.0, counted=False, source_type="aws_native", action="Rightsize"),  # not counted: the same server twice
        rec("no-amount", "lambda", None),
        {**rec("plan", "ec2", 900.0), "kind": "commitment"}]}


def found():
    return optimize_lake.view(report(), "waste")


def test_open_idle_and_covered_come_from_counted_recommendations_once():
    seen = waste_first.summary(found(), plan_type="COMPUTE_SP", commitment="0.250")
    assert seen["open"] == {"count": 7, "monthly_usd": "320.80"} and seen["idle"] == {"count": 3, "monthly_usd": "101.00"}
    assert seen["covered"] == {"count": 3, "monthly_usd": "116.80", "plan_type": "COMPUTE_SP", "hourly_usd": "0.160",
                               "could_be_unused_hourly_usd": "0.160", "left_hourly_usd": "0.090", "share_pct": 64}
    assert "second-finding" not in {r["id"] for r in found()["rows"]} and found()["view"] == "waste"


def test_each_kind_of_plan_counts_only_the_use_it_pays_for():
    assert waste_first.summary(found(), plan_type="DATABASE_SP")["covered"] == {"count": 1, "monthly_usd": "146.00", "plan_type": "DATABASE_SP", "hourly_usd": "0.200"}
    one_region = waste_first.summary(found(), plan_type="EC2_INSTANCE_SP", region="eu-west-1", commitment="0.005")["covered"]
    assert (one_region["count"], one_region["hourly_usd"], one_region["could_be_unused_hourly_usd"], one_region["left_hourly_usd"], one_region["share_pct"]) == (1, "0.010", "0.005", "0.000", 100)
    assert waste_first.summary(found(), plan_type="SAGEMAKER_SP")["covered"]["count"] == 0 and "covered" not in waste_first.summary(found())


def test_a_recommendation_someone_decided_to_keep_is_not_waste():
    seen = waste_first.summary(found(), {"idle-server"}, "COMPUTE_SP")
    assert seen["open"]["count"] == 6 and seen["idle"]["count"] == 2 and seen["covered"]["hourly_usd"] == "0.060"
    assert waste_first.hold_back(found(), {"idle-server", "smaller-server", "other-region"}, "COMPUTE_SP") == Decimal("0.000")


def test_the_hourly_amount_is_rounded_up_and_a_long_list_keeps_its_totals(monkeypatch):
    assert waste_first.hourly(1) == Decimal("0.001") and waste_first.hourly(0) == Decimal("0.000") and waste_first.hourly(7300) == Decimal("0.100")
    monkeypatch.setattr(waste_first, "MAX_ROWS", 2)
    short = optimize_lake.view(report(), "waste")
    assert len(short["rows"]) == 2 and sum(m["count"] for m in short["more"]) == 5
    assert waste_first.summary(short, plan_type="COMPUTE_SP")["open"] == {"count": 7, "monthly_usd": "320.80"}
    assert waste_first.summary(short, plan_type="COMPUTE_SP")["covered"]["monthly_usd"] == "116.80"


def db(tmp_path):
    return store.connect(tmp_path / "t.sqlite")


def decide(conn, console, aws, waste):
    assert policy.check_all(conn, console, DAY, NOW, buyer=lambda: aws) == {"COMPUTE_SP": "analysis started"}
    return policy.check_all(conn, console, DAY, NOW, buyer=lambda: aws, waste=waste)["COMPUTE_SP"]


def test_the_policy_holds_back_what_open_fixes_would_remove(tmp_path):
    conn, aws = db(tmp_path), Aws()
    setup(conn, "buy")
    asked = []
    assert decide(conn, Console([answer(hourly=0.04)], held=[plan()]), aws, lambda kind: asked.append(kind) or "0.015") == "bought"
    result, detail = last(conn)
    assert asked == ["COMPUTE_SP"] and (detail["amount"], detail["open_fixes_hourly"]) == ("0.025", "0.015") and "holding back $0.015" in detail["message"]
    assert [b["commitment"] for b in aws.bought] == ["0.025"]


def test_the_policy_buys_nothing_while_the_fixes_are_as_large_as_the_amount(tmp_path):
    conn, aws = db(tmp_path), Aws()
    setup(conn, "buy")
    assert decide(conn, Console([answer(hourly=0.04)], held=[plan()]), aws, lambda kind: "0.040") == "fix_first"
    assert aws.bought == [] and "Nothing was bought" in last(conn)[1]["message"]


def test_the_policy_buys_nothing_when_the_open_fixes_cannot_be_read(tmp_path):
    conn, aws = db(tmp_path), Aws()
    setup(conn, "buy")

    def broken(kind):
        raise RuntimeError("no report")
    assert decide(conn, Console([answer(hourly=0.04)], held=[plan()]), aws, broken) == "failed"
    assert aws.bought == [] and "could not read the open Optimize recommendations" in last(conn)[1]["message"]


def test_the_purchase_routes_say_what_is_open_and_never_stop_on_it(server, monkeypatch):  # noqa: F811
    from costlens import cloud_app, server as app
    monkeypatch.setattr(app, "savings_plans_client", lambda: Aws())
    monkeypatch.setattr(cloud_app, "enabled", lambda: True)
    monkeypatch.setattr(cloud_app, "optimization", lambda view="overview", group="", value="": found())
    status, quoted, _ = call(server, "POST", "/api/commitments/quote", {"order": ORDER})
    assert status == 200 and quoted["fix_first"]["covered"]["hourly_usd"] == "0.160" and quoted["fix_first"]["open"]["count"] == 7
    assert call(server, "GET", "/api/commitments/purchases")[1]["fix_first"]["idle"] == {"count": 3, "monthly_usd": "101.00"}

    def broken(view="overview", group="", value=""):
        raise cloud_app.CloudUnavailable("down")
    monkeypatch.setattr(cloud_app, "optimization", broken)
    status, quoted, _ = call(server, "POST", "/api/commitments/quote", {"order": ORDER})
    assert status == 200 and quoted["fix_first"] == {"unavailable": True} and quoted["totals"]
