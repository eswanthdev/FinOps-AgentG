from datetime import date

from costlens.query import network_firewall_rules as nf
from costlens.query import optimization_rules as rules


def param(rule, name):
    return rules.defaults(rule)[name]


def row(cost, previous, attributed=0, usage="EUC1-Endpoint-Hour", operation=""):
    return dict(account_id="111111111111", region="eu-central-1", usage_type=usage, operation=operation,
                cost7=str(cost), prev7=str(previous), attributed7=str(attributed))


def evaluate(rows):
    return {f["rule_id"]: f for f in nf.evaluate(rows, param, lambda rid: True)}


def test_catalogue_registers_all_customer_rules_and_supersedes_unsafe_check():
    items = {r["id"]: r for r in rules.bundled() if r["id"].startswith("network-firewall-")}
    assert len(items) == 41
    assert set(items) - set(nf.RULES) <= rules.NOT_EVALUATED.keys()
    assert "networkfirewall-inactive-firewall" not in rules.CHECKS
    listing = {r["id"]: r for r in rules.Rules.bundled().listing()}
    assert not listing["networkfirewall-inactive-firewall"]["evaluated"]
    assert "Delete" not in listing["networkfirewall-inactive-firewall"]["action"]
    assert sum(listing[r]["evaluated"] for r in items) == 2
    assert listing["network-firewall-resource-id-coverage-gap"]["category"] == "governance"


def test_growth_requires_all_thresholds_and_reports_billing_components():
    findings = evaluate([row(70, 20, 70), row(10, 10, 10, usage="EUC1-Traffic-GB-Processed")])
    finding = findings["network-firewall-cost-growth"]
    assert finding["classification"] == "COST_SIGNAL"
    assert "Endpoint hours: $70.00 vs $20.00" in finding["logic"]
    assert "Traffic processing: $10.00 vs $10.00" in finding["logic"]
    assert "network, security and application owners" in finding["logic"]
    assert "network-firewall-cost-growth" not in evaluate([row(80, 31, 80)])
    assert "network-firewall-cost-growth" not in evaluate([row(80, 70, 80)])
    assert "network-firewall-cost-growth" not in evaluate([row(50, 0, 50)])
    assert "network-firewall-cost-growth" not in evaluate([row(40, 0, 40)])


def test_resource_coverage_uses_cost_and_strict_threshold():
    rule = "network-firewall-resource-id-coverage-gap"
    assert evaluate([row(28, 28, 22.39)])[rule]["classification"] == "PARTIAL_EVIDENCE"
    assert rule not in evaluate([row(28, 28, 22.4)])
    assert rule not in evaluate([row(23, 23, 0)])


def test_sql_limits_to_usage_and_keeps_cost_breakdown_and_attribution():
    sql = nf.build_sql('"db"."cur"', "1 = 1", date(2026, 11, 23), lambda s: "'" + s + "'", 1000)
    assert "AWSNetworkFirewall" in sql
    assert "line_item_usage_type" in sql and "line_item_operation" in sql
    assert "line_item_resource_id" in sql and "attributed7" in sql
    assert "DATE '2026-11-17'" in sql and "LIMIT 1000" in sql
    assert "DiscountedUsage" in sql and "Refund" not in sql
