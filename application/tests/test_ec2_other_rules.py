"""EC2-Other cost rules: components, single-scan queries, Compute Optimizer joins and custom evaluators."""
import re
from datetime import date

from costlens.query import ec2_other_rules as eo
from costlens.query import optimization_rules as rules_mod
from costlens.query import signal_engine as engine

THROUGH = date(2026, 11, 23)
LIT = lambda v: "'" + v.replace("'", "''") + "'"


def p(rule, name):
    value = rules_mod.CHECKS[rule]["parameters"][name]
    return value[0] if isinstance(value, tuple) else value


def test_every_rule_is_registered_under_ec2_other_with_a_component():
    for rule_id, spec in eo.RULES.items():
        check = rules_mod.CHECKS[rule_id]
        assert check["service"] == "ec2_other" and check["test"] and check["component"] == eo.LABEL[spec["component"]]
    assert rules_mod.category("ebs-compute-optimizer-coverage-gap") == "governance"
    for old in ("ebs-gp2-to-gp3", "ebs-old-snapshots", "vpc-unused-nat-gateways", "gov-eip-removal-ssm"):
        assert old not in rules_mod.CHECKS and "Superseded" in rules_mod.NOT_EVALUATED[old]
    assert rules_mod.seed_service("ebs-anything", "ebs") == "ec2_other"
    assert rules_mod.seed_service("vpc-unused-nat-gateways", "vpc") == "ec2_other"


def test_usage_types_map_to_components():
    cases = {"EUC1-EBS:VolumeUsage.gp3": "ebs_volumes", "EBS:SnapshotUsage": "ebs_snapshots", "USE1-PublicIPv4:IdleAddress": "public_ipv4",
             "EUW1-NatGateway-Bytes": "nat", "EUC1-EUW1-AWS-Out-Bytes": "data_transfer", "CPUCredits:t3": "cpu_credits",
             "EBS:FastSnapshotRestore": "ebs_snapshots", "EUC1-EBS:directAPI.snapshot.List": "ebs_snapshots", "EUC1-Unknown": "other"}
    for usage_type, component in cases.items():
        assert eo.component_of(usage_type) == component, usage_type


def test_engine_query_scans_cur_once_plus_parent():
    # Athena inlines CTEs: the table may appear only in the base scan and the parent (EC2-Other total) scan.
    for group in ("general", "volumes", "snapshots", "ipv4", "network"):
        sql = eo.build_sql(group, '"db"."cur"', "1 = 1", THROUGH, ["111111111111"], LIT, 1000, None)
        assert sql.count('"db"."cur"') == 2, group
        assert all(f"'{r}'" in sql for r in eo.engine_rules(group)), group


def test_compute_optimizer_gp3_and_unattached_savings():
    vol = dict(account_id="111111111111", region="eu-west-1", volume="vol-0abc", storage_type="EBS:VolumeUsage.gp2", cost30="100",
               iops_usd="0", throughput_usd="0", storage_days=30, day_run=30)
    co = dict(account_id="111111111111", arn="arn:aws:ec2:eu-west-1:111111111111:volume/vol-0abc", finding="NotOptimized", cur_type="gp2",
              opt_type="gp3", cur_size="100", opt_size="100", cur_iops="300", opt_iops="3000", cur_thr="128", opt_thr="125",
              cur_price="10", opt_price="8", risk="0")
    idle = dict(account_id="111111111111", arn=co["arn"], finding="Idle", refreshed="2026-11-20")
    found = eo.custom_findings(p, {"volumes": [vol], "co_ebs": [co], "co_idle": [idle]}, THROUGH)
    by_rule = {f["rule_id"]: f for f in found}
    assert round(by_rule["ebs-convert-gp2-to-gp3"]["savings"], 2) == 20.0           # $100 × (1 − 8/10)
    assert by_rule["ebs-delete-unattached-volumes"]["savings"] == 100.0
    assert by_rule["ebs-convert-gp2-to-gp3"]["component"] == "ebs_volumes"
    risky = eo.custom_findings(p, {"volumes": [vol], "co_ebs": [{**co, "risk": "2"}], "co_idle": []}, THROUGH)
    assert not [f for f in risky if f["rule_id"] == "ebs-convert-gp2-to-gp3"]


def test_snapshot_age_from_billing_history():
    rows = [dict(kind="age", account_id="111111111111", region="eu-west-1", period="2026-01", n="5", cost="12", inst_hours="0"),
            dict(kind="age", account_id="111111111111", region="eu-west-1", period="2026-10", n="9", cost="30", inst_hours="0")]
    found = [f for f in eo.custom_findings(p, {"snapshots": rows}, THROUGH) if f["rule_id"] == "ebs-old-snapshot-cost-investigation"]
    assert len(found) == 1 and found[0]["title"].startswith("5 snapshots") and found[0]["savings"] is None


def test_nat_consolidation_and_bidirectional_transfer():
    rows = []
    for gw, gb in (("nat-1", 3.0), ("nat-2", 7.0)):
        k = "arn:aws:ec2:eu-west-1:111111111111:natgateway/" + gw
        rows += [dict(rule="nat-gateway-consolidation-opportunity", grp="all", account_id="111111111111", region="eu-west-1", k=k, cost28="30", cost7="7"),
                 dict(rule="nat-gateway-consolidation-opportunity", grp="ref:bytes", account_id="111111111111", region="eu-west-1", k=k, usage14=str(gb))]
    for a, b in (("EUC1", "EUW1"), ("EUW1", "EUC1")):
        rows.append(dict(rule="ec2-bi-directional-transfer-review", grp="all", account_id="111111111111", region="", k=f"{a}-{b}-AWS-Out-Bytes",
                         cost28="200", cost7="50"))
    found = {f["rule_id"]: f for f in eo.engine_custom([], rows, p, lambda rule: True)}
    assert found["nat-gateway-consolidation-opportunity"]["title"].startswith("2 low-traffic")
    assert re.search(r"EUC1 . EUW1", found["ec2-bi-directional-transfer-review"]["title"])


def test_engine_evaluation_for_idle_ipv4():
    row = {k: "0" for k in ("cost7", "prev7", "cost28", "usage7", "prevu7", "org28", "np28", "acct28", "u_last", "u_14ago", "u_min3",
                            "max_ratio", "spike_run", "full_day_run", "u28", "u28_off", "days_used", "hours7", "days7", "pr")}
    row.update(rule="ec2-idle-public-ipv4-address", grp="all", account_id="111111111111", region="eu-west-1",
               k="arn:aws:ec2:eu-west-1:111111111111:elastic-ip/eipalloc-1", cost7="0.84", cost28="3.36", usage_run="48", days30="30")
    rules = {"ec2-idle-public-ipv4-address": eo.RULES["ec2-idle-public-ipv4-address"]}
    found = engine.evaluate(rules, [row], p, lambda rule, account: False)
    assert len(found) == 1 and found[0]["key"].endswith("eipalloc-1")


def test_every_rule_has_a_plain_english_explanation_with_current_thresholds():
    from costlens.query import ec2_other_plain as pl
    for rule_id in eo.RULES:
        text = pl.plain(rule_id, lambda name, r=rule_id: p(r, name))
        assert text and all(text[k] and "{" not in text[k] for k in ("what", "flag", "why", "next")), rule_id
    changed = pl.plain("ec2-idle-public-ipv4-address", lambda name: 48 if name == "min_consecutive_hours" else p("ec2-idle-public-ipv4-address", name))
    assert "48 hours in a row" in changed["flag"]
    assert pl.plain_conditions(["account above the 90th percentile"]) == ["account in the top 10% of accounts"]
    listing = {c["id"]: c for c in rules_mod.Rules.bundled().listing()}
    assert listing["ebs-convert-gp2-to-gp3"]["plain"]["what"].startswith("gp2 volumes")
