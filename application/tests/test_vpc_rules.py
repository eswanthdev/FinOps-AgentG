"""VPC / Networking cost rules: registration, single-scan queries, custom evaluators and plain-English text."""
from datetime import date

from costlens.query import optimization_rules as rules_mod
from costlens.query import signal_engine as engine
from costlens.query import vpc_plain
from costlens.query import vpc_rules as vr

THROUGH = date(2026, 11, 23)
LIT = lambda v: "'" + v.replace("'", "''") + "'"
A, REG = "111111111111", "eu-west-1"


def p(rule, name):
    value = rules_mod.CHECKS[rule]["parameters"][name]
    return value[0] if isinstance(value, tuple) else value


def row(rule, grp="all", k="", **kw):
    base = {c: "0" for c in ("cost7", "prev7", "usage7", "prevu7", "cost14", "prev14", "usage14", "prior28", "cost28", "days_used", "days30",
                             "days7", "u_last", "u_14ago", "u_min3", "u28", "u28_off", "hours7", "acct28", "pr", "kpr", "org28", "np28", "parent28")}
    base.update(rule=rule, grp=grp, account_id=A, region=REG, k=k, spike_run=None, usage_run=None, level_run=None, zero_run=None, cor=None,
                max_ratio=None, max_off_ratio=None, full_day_run=None, day_run=None)
    base.update({key: str(v) for key, v in kw.items()})
    return base


def test_rules_are_registered_with_components_and_superseded_rules_are_replaced():
    for rule_id, spec in vr.RULES.items():
        check = rules_mod.CHECKS[rule_id]
        assert check["service"] == "vpc" and check["test"] and check["component"] == vr.LABEL[spec["component"]], rule_id
    for rule_id in vr.SCENARIOS:
        assert rule_id not in rules_mod.CHECKS and rules_mod.NOT_EVALUATED[rule_id].startswith("Scenario only")
    for old in ("vpc-inactive-interface-endpoints", "vpc-transit-gateway-idle-attachments"):
        assert old not in rules_mod.CHECKS and "Superseded" in rules_mod.NOT_EVALUATED[old]
    assert rules_mod.category("vpc-shared-network-cost-allocation-gap") == "governance"
    seeded = {r["id"] for r in rules_mod.bundled()}
    assert set(vr.RULES) | set(vr.SCENARIOS) <= seeded


def test_every_rule_has_plain_english_with_current_thresholds():
    for rule_id in list(vr.RULES) + list(vr.SCENARIOS):
        text = vpc_plain.plain(rule_id, lambda name, r=rule_id: p(r, name))
        assert text and all(text[k] and "{" not in text[k] for k in ("what", "flag", "why", "next")), rule_id
    changed = vpc_plain.plain("vpc-interface-endpoint-low-utilization", lambda n: 5 if n == "max_gb_7d" else p("vpc-interface-endpoint-low-utilization", n))
    assert "less than 5 GB" in changed["flag"]
    listing = {c["id"]: c for c in rules_mod.Rules.bundled().listing()}
    assert listing["vpc-transit-gateway-idle-attachment"]["plain"]["what"].startswith("Each Transit Gateway attachment")
    assert listing["vpc-transit-gateway-vs-peering-scenario"]["plain"]["flag"].startswith("Not evaluated")


def test_engine_queries_scan_cur_once_plus_parent():
    for group in vr.GROUPS:
        sql = vr.build_sql(group, '"db"."cur"', "1 = 1", THROUGH, [A], LIT, 1000)
        assert sql.count('"db"."cur"') == 2, group
        assert all(f"'{r}'" in sql for r in vr.engine_rules(group)), group


def test_endpoint_low_utilization_and_no_visible_traffic_classification():
    rule = "vpc-interface-endpoint-low-utilization"
    k = f"arn:aws:ec2:{REG}:{A}:vpc-endpoint/vpce-1"
    rows = [row(rule, k=k, cost7=5.3, cost28=21, hours7=168), row(rule, "ref:bytes", k=k, usage7=0.4, usage14=0.8)]
    assert len(engine.evaluate({rule: vr.RULES[rule]}, rows, p, lambda r, a: False)) == 1
    rows[1]["usage7"] = "3"
    assert engine.evaluate({rule: vr.RULES[rule]}, rows, p, lambda r, a: False) == []
    rule = "vpc-interface-endpoint-no-visible-traffic"
    found = engine.evaluate({rule: vr.RULES[rule]}, [row(rule, k=k, cost7=5.3, cost28=21, day_run=35, zero_run=200)], p, lambda r, a: False)
    assert len(found) == 1 and "pair" not in found[0]["refs"]


def test_transit_gateway_idle_attachment_uses_account_region_processing():
    rule = "vpc-transit-gateway-idle-attachment"
    att = row(rule, k=f"arn:aws:ec2:{REG}:{A}:transit-gateway-attachment/tgw-attach-1", cost7=11.8, cost28=47, hours7=168)
    quiet = row("vpc-helper-tgw-bytes", usage7=0.2)
    found = vr.custom_findings(p, {}, THROUGH, [att, quiet], lambda r: True)
    assert [f["rule_id"] for f in found] == [rule] and "0.200 GB" in found[0]["logic"]
    busy = row("vpc-helper-tgw-bytes", usage7=40)
    assert not [f for f in vr.custom_findings(p, {}, THROUGH, [att, busy], lambda r: True) if f["rule_id"] == rule]


def test_duplicate_endpoints_bidirectional_and_concentration():
    rule = "vpc-interface-endpoint-duplicate-signal"
    rows = []
    for i in range(3):
        k = f"arn:aws:ec2:{REG}:{A}:vpc-endpoint/vpce-{i}"
        rows += [row(rule, k=k, cost7=5.3, full_day_run=20), row(rule, "ref:bytes", k=k, usage14=1.4)]
    rows += [row("vpc-bidirectional-inter-region-transfer", k=k_, cost7=30, cost28=120, day_run=14)
             for k_ in ("EUC1-EUW1-AWS-Out-Bytes", "EUW1-EUC1-AWS-Out-Bytes")]
    rows += [row("vpc-centralized-network-cost-concentration", cost7=200, acct28=800, org28=1000)]
    found = {f["rule_id"]: f for f in vr.custom_findings(p, {}, THROUGH, rows, lambda r: True)}
    assert found[rule]["title"].startswith("3 quiet")
    assert "EUC1 <-> EUW1" in found["vpc-bidirectional-inter-region-transfer"]["title"]
    assert found["vpc-centralized-network-cost-concentration"]["kind"] == "governance"


def test_direct_connect_port_utilization_and_allocation_gap():
    data = {"dx": [dict(account_id=A, region=REG, ut="EUW1-DX-1G-PortUsage", kind="port", days30=30, hours7=168, cost7="70", usage7="168", usage30="720"),
                   dict(account_id=A, region=REG, ut="EUW1-DataXfer-Out:dc.1", kind="transfer", days30=30, hours7=168, cost7="1", usage7="500", usage30="2000")],
            "allocation": [dict(account_id=A, region=REG, cost30="400", tagged30="10")]}
    found = {f["rule_id"]: f for f in vr.custom_findings(p, data, THROUGH, [], lambda r: True)}
    assert "0.7% of capacity" in found["vpc-direct-connect-low-port-utilization"]["title"]       # 500 GB of 75,600 GB a week
    assert "vpc-direct-connect-idle-connection-signal" not in found                              # 2,000 GB moved in 30 days
    assert found["vpc-shared-network-cost-allocation-gap"]["title"].startswith("98%")


def test_new_engine_triggers():
    rule = "vpc-transit-gateway-new-attachment-growth"
    r = row(rule, cost7=40, prev7=20, cost28=100, level_run=80)
    assert len(engine.evaluate({rule: vr.RULES[rule]}, [r], p, lambda x, a: False)) == 1          # +$86/month, 80 elevated hours
    r["prev7"] = "35"
    assert engine.evaluate({rule: vr.RULES[rule]}, [r], p, lambda x, a: False) == []              # only +$21/month added
    rule = "vpc-flow-logs-duplicate-destination-signal"
    rows = [row(rule, cost7=30, cost28=120, dest_h=600, dest2_h=500),
            row(rule, "ref:dest:S3", cost28=60), row(rule, "ref:dest:CloudWatch Logs", cost28=60)]
    assert len(engine.evaluate({rule: vr.RULES[rule]}, rows, p, lambda x, a: False)) == 1
    rows[0]["dest2_h"] = "100"
    assert engine.evaluate({rule: vr.RULES[rule]}, rows, p, lambda x, a: False) == []


def test_service_view_stays_under_the_response_limit_and_sends_plain_text_once():
    from costlens.query import optimize_lake as ol
    plain = vpc_plain.plain("vpc-interface-endpoint-low-utilization", lambda n: p("vpc-interface-endpoint-low-utilization", n))
    recs = [dict(id=f"rule-{i}", service="vpc", counted=False, monthly_savings_usd=None, current_monthly_cost_usd=i, rule_id="vpc-interface-endpoint-low-utilization",
                 plain=plain, technical_test="Met: x", logic="x" * 3000) for i in range(400)]
    report = {"state": "ok", "version": 2, "generated": "", "window": {}, "tabs": [], "totals": {}, "sources": {}, "notes": [], "method": {},
              "services": [{"key": "vpc"}], "recommendations": recs, "catalogue": {"by_service": {"vpc": []}, "source": {}}}
    v = ol.view(report, "service:vpc")
    import json
    assert len(json.dumps(v)) <= ol.VIEW_MAX_BYTES and v["truncated"] and v["total_recommendations"] == 400
    assert "plain" not in v["recommendations"][0] and v["rule_plain"]["vpc-interface-endpoint-low-utilization"] == plain
    assert v["recommendations"][0]["current_monthly_cost_usd"] == 399          # most expensive first when no savings
