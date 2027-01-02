"""CloudWatch cost rules: trigger logic and query construction."""
from datetime import date

from costlens.query import cloudwatch_rules as cw
from costlens.query import optimization_rules as rules_mod


def row(rule, grp="all", account="111111111111", **kw):
    base = dict(rule=rule, grp=grp, account_id=account, region="eu-west-1", cost7="0", prev7="0", usage7="0", prevu7="0", cost28="0",
                days_used="0", days7="0", u_last="0", u_14ago="0", u_min3="0", u28="0", u28_off="0", hours7="0", spike_run=None,
                usage_run=None, max_ratio=None, max_off_ratio=None, full_day_run=None, acct28="0", pr="0", org28="0", np28="0")
    base.update({k: str(v) for k, v in kw.items()})
    return base


def run(rows, non_prod=False, overrides=None):
    def p(rule, name):
        return (overrides or {}).get(name, rules_mod.CHECKS[rule]["parameters"][name][0]
                                     if isinstance(rules_mod.CHECKS[rule]["parameters"][name], tuple) else rules_mod.CHECKS[rule]["parameters"][name])
    return cw.evaluate(rows, p, lambda rule, account: non_prod)


def test_every_rule_is_registered_with_parameters_and_a_test():
    for rule_id in cw.RULES:
        check = rules_mod.CHECKS[rule_id]
        assert check["service"] == "cloudwatch" and check["test"] and rules_mod.category(rule_id) == "cost"
    assert "cw-custom-metrics" not in rules_mod.CHECKS and "Superseded" in rules_mod.NOT_EVALUATED["cw-custom-metrics"]
    assert set(cw.RULES) <= {r["id"] for r in rules_mod.bundled()}


def test_cost_growth_needs_all_three_conditions():
    rule = "cloudwatch-custom-metrics-cost-growth"
    assert len(run([row(rule, cost7=30, prev7=20, cost28=100)])) == 1          # +50%, +$10, >= $10
    assert run([row(rule, cost7=30, prev7=25, cost28=100)]) == []              # +20% but only +$5
    assert run([row(rule, cost7=9, prev7=1, cost28=20)]) == []                 # latest week below $10


def test_base_and_any_triggers():
    rule = "cloudwatch-standard-alarm-cost"
    assert run([row(rule, cost7=10, prev7=10, cost28=40, acct28=40, org28=400, pr=0.5)]) == []          # base met, no trigger
    assert len(run([row(rule, cost7=10, prev7=10, cost28=40, acct28=40, org28=400, pr=0.95)])) == 1     # above p90
    assert len(run([row(rule, cost7=10, prev7=10, cost28=40, acct28=40, org28=100, np28=40)], non_prod=True)) == 1
    assert run([row(rule, cost7=10, prev7=10, cost28=40, acct28=40, org28=100, np28=40)], non_prod=False) == []
    assert run([row(rule, cost7=5, prev7=1, cost28=20)]) == []                                          # projected < $25


def test_spike_storage_vended_and_priority():
    assert len(run([row("cloudwatch-log-ingestion-hourly-spike", cost7=5, cost28=20, spike_run=3)])) == 1
    assert run([row("cloudwatch-log-ingestion-hourly-spike", cost7=5, cost28=20, spike_run=2)]) == []
    storage = "cloudwatch-log-storage-cost-growth"
    assert len(run([row(storage, cost7=20, cost28=80, u_14ago=100, u_last=115, u_min3=112)])) == 1
    assert run([row(storage, cost7=20, cost28=80, u_14ago=100, u_last=115, u_min3=104)]) == []       # returned towards baseline
    vended = "cloudwatch-vended-logs-delivery-cost"
    rows = [row(vended, cost7=30, prev7=30, cost28=120), row(vended, "ref:dest:S3", cost28=40), row(vended, "ref:dest:CloudWatch Logs", cost28=80)]
    found = run(rows)
    assert len(found) == 1 and any("destinations: " in f for f in found[0]["facts"])
    dash = "cloudwatch-paid-dashboard-cost"
    found = run([row(dash, cost7=5, cost28=20, days_used=30), row(dash, "ref:large", cost28=15)])
    assert found[0]["priority"] == "high"


def test_query_contains_every_rule_and_safe_literals():
    sql = cw.build_sql("cur", "1 = 1", date(2026, 11, 23), ["111111111111"], lambda v: "'" + v.replace("'", "''") + "'", 1000, 5)
    assert all(f"'{r}'" in sql for r in cw.RULES) and "DATE '2026-11-17'" in sql and "DATE '2026-10-20'" in sql
