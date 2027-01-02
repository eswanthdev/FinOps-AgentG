"""EC2-Other cost rules (customer-defined), grouped by component.

EC2-Other follows Cost Explorer: Amazon EC2 charges that are not instance hours (EBS, snapshots, NAT gateways,
data transfer, CPU credits, other EC2 features), plus public IPv4 addresses (billed under Amazon VPC).
Generic rules run on the signal engine (signal_engine.py); rules that need Compute Optimizer, billing history or
cross-usage-type pairing have dedicated queries below. Interpretations of open wording are listed in `notes`.
"""
from __future__ import annotations

import re
from datetime import timedelta

from . import signal_engine as engine

SOURCE = "CostLens EC2-Other cost rules (customer-defined)"
NON_PROD_WORDS = ["dev", "development", "test", "testing", "playground", "sandbox", "qa", "uat", "staging"]
INSTANCE_HOURS = r"(BoxUsage|SpotUsage|DedicatedUsage|HostUsage|HostBoxUsage|ReservedHostUsage|EBSOptimized)"
SCOPE_SQL = (f"(line_item_product_code = 'AmazonEC2' AND NOT regexp_like(line_item_usage_type, '{INSTANCE_HOURS}') "
             f"AND line_item_usage_type NOT LIKE '%ENI-Mirror%') "
             f"OR (line_item_product_code = 'AmazonVPC' AND regexp_like(line_item_usage_type, '(PublicIPv4|IdleAddress|InUseAddress)'))")
QUERY_SCOPE_SQL = "line_item_product_code IN ('AmazonEC2', 'AmazonVPC')"

COMPONENTS = [
    ("ebs_volumes", "EBS volumes", ["EBS:VolumeUsage", "EBS:VolumeP-IOPS", "EBS:VolumeP-Throughput", "EBS:VolumeIOUsage"]),
    ("ebs_snapshots", "EBS snapshots", ["EBS:SnapshotUsage", "EBS:SnapshotArchive", "EBS:FastSnapshotRestore", "EBS:directAPI"]),
    ("public_ipv4", "Public IPv4", ["PublicIPv4:", "ElasticIP:", "IdleAddress", "InUseAddress"]),
    ("nat", "NAT gateways", ["NatGateway-"]),
    ("data_transfer", "Data transfer", ["DataTransfer-", "AWS-Out-Bytes", "AWS-In-Bytes", "CloudFront-Out-Bytes", "CloudFront-In-Bytes"]),
    ("cpu_credits", "CPU credits", ["CPUCredits"]),
    ("ebs_other", "Other EBS features", ["EBS:"]),
]
LABEL = {key: label for key, label, _ in COMPONENTS} | {"other": "Other EC2 features", "general": "EC2-Other overall"}


def component_sql(column="line_item_usage_type"):
    cases = " ".join(f"WHEN " + " OR ".join(f"{column} LIKE '%{p}%'" for p in pats) + f" THEN '{key}'" for key, _, pats in COMPONENTS)
    return f"CASE {cases} ELSE 'other' END"


def component_of(usage_type):
    for key, _, pats in COMPONENTS:
        if any(p in (usage_type or "") for p in pats):
            return key
    return "other"


ALL = "<ec2-other>"
SPECIAL = {ALL: f"({SCOPE_SQL})", engine.UNMAPPED: f"({SCOPE_SQL}) AND {component_sql()} = 'other'"}
VOLUMES = ["EBS:VolumeUsage", "EBS:VolumeP-IOPS", "EBS:VolumeP-Throughput", "EBS:VolumeIOUsage"]
IPV4 = ["PublicIPv4:InUseAddress", "PublicIPv4:IdleAddress", "ElasticIP:IdleAddress", "ElasticIP:InUseAddress"]
DT = ["DataTransfer-Regional-Bytes", "AWS-Out-Bytes", "DataTransfer-Out-Bytes"]
W = NON_PROD_WORDS

# Engine rules: query group, component and engine spec.  "custom" rules are evaluated by dedicated code.
RULES = {
    # ---------------------------------------------------------------- EC2-Other overall
    "ec2-other-cost-growth": dict(group="general", component="general", title="EC2-Other cost growth", level="usage_type", main=[ALL],
        base=["projected", "growth", "increase"], any=[], params=dict(min_projected_usd=50, growth_pct=20, min_increase_usd=20)),
    "ec2-other-unclassified-usage-type": dict(group="general", component="general", title="Unmapped EC2-Other usage types", category="governance",
        custom="unclassified", main=[], base=[], any=[], params=dict(min_monthly_usd=10, min_share_pct=1)),
    "ec2-other-top-cost-driver": dict(group="general", component="general", title="EC2-Other top cost driver", level="usage_op", main=[ALL],
        base=[], any=["parent_share", "projected", "percentile"], parent_label="EC2-Other",
        params=dict(parent_share_pct=20, min_projected_usd=100, percentile=90)),
    # ---------------------------------------------------------------- EBS volumes
    "ebs-delete-unattached-volumes": dict(group="volumes", component="ebs_volumes", title="Unattached EBS volume", custom="co_unattached",
        main=[], base=[], any=[], params=dict(min_consecutive_days=7)),
    "ebs-convert-gp2-to-gp3": dict(group="volumes", component="ebs_volumes", title="gp2 volume to gp3 (Compute Optimizer)", custom="co_gp3",
        main=[], base=[], any=[], params=dict(min_days=7, max_performance_risk=0)),
    "ebs-rightsize-volume-capacity": dict(group="volumes", component="ebs_volumes", title="Overprovisioned EBS capacity", custom="co_capacity",
        main=[], base=[], any=[], params=dict(max_performance_risk=1, min_savings_usd=10, min_savings_pct=10)),
    "ebs-rightsize-provisioned-iops": dict(group="volumes", component="ebs_volumes", title="Overprovisioned EBS IOPS", custom="co_iops",
        main=[], base=[], any=[], params=dict(max_performance_risk=1, min_savings_usd=10, min_savings_pct=10)),
    "ebs-rightsize-gp3-throughput": dict(group="volumes", component="ebs_volumes", title="Overprovisioned gp3 throughput", custom="co_throughput",
        main=[], base=[], any=[], params=dict(max_performance_risk=1, min_savings_usd=10)),
    "ebs-high-cost-volume": dict(group="volumes", component="ebs_volumes", title="High-cost EBS volume", level="resource", main=VOLUMES,
        base=["cost28_min"], any=["projected", "growth", "key_percentile"], co_filter="no_recommendation",
        params=dict(min_cost28_usd=1, min_projected_usd=100, growth_pct=20, key_percentile=95)),
    "ebs-magnetic-or-previous-generation-volume": dict(group="volumes", component="ebs_volumes", title="Magnetic or previous-generation volume",
        level="resource", main=["EBS:VolumeUsage", "EBS:VolumeUsage.sc1", "EBS:VolumeUsage.st1", "EBS:VolumeUsage.piops", "EBS:VolumeIOUsage"],
        exact=True, base=["projected"], any=[], co_filter="no_safe_migration",
        action="Investigate the workload; do not move throughput-intensive HDD workloads to gp3 automatically",
        params=dict(min_projected_usd=25, max_performance_risk=1)),
    "ebs-compute-optimizer-coverage-gap": dict(group="volumes", component="ebs_volumes", title="EBS volumes without Compute Optimizer data",
        category="governance", custom="co_coverage", main=[], base=[], any=[], params=dict(min_coverage_pct=80)),
    # ---------------------------------------------------------------- EBS snapshots
    "ebs-snapshot-cost-growth": dict(group="snapshots", component="ebs_snapshots", title="Snapshot cost growth", main=["EBS:SnapshotUsage"],
        base=["projected", "growth14_hold"], any=[], params=dict(min_projected_usd=50, growth14_pct=10)),
    "ebs-old-snapshot-cost-investigation": dict(group="snapshots", component="ebs_snapshots", title="Snapshots billed for 180+ days",
        custom="snap_old", main=[], base=[], any=[], params=dict(min_age_days=180, min_cost30_usd=1)),
    "ebs-orphaned-ami-snapshot-investigation": dict(group="snapshots", component="ebs_snapshots", title="Snapshots without recent EC2 usage",
        custom="snap_orphan", main=[], base=[], any=[], params=dict(min_age_days=90, min_cost30_usd=1)),
    "ebs-snapshot-archive-opportunity": dict(group="snapshots", component="ebs_snapshots", title="Stable snapshot storage (archive candidate)",
        custom="snap_archive", main=[], base=[], any=[], params=dict(min_projected_usd=50, max_change_pct=10)),
    "ebs-snapshot-archive-retrieval-cost": dict(group="snapshots", component="ebs_snapshots", title="Snapshot archive retrieval cost",
        main=["Snapshot%Retriev", "Snapshot%Restore"], base=[], any=["projected", "growth", "months_repeat"], custom_any="retrieval_months",
        params=dict(min_projected_usd=25, growth_pct=20, min_months=3)),
    "ebs-fast-snapshot-restore-cost": dict(group="snapshots", component="ebs_snapshots", title="Fast Snapshot Restore", level="resource",
        main=["FastSnapshotRestore"], base=[], any=["projected", "usage_run"],
        action="Confirm whether accelerated volume initialization is still required", params=dict(min_projected_usd=25, min_consecutive_hours=73)),
    "ebs-direct-api-cost": dict(group="snapshots", component="ebs_snapshots", title="EBS direct API cost", main=["EBS:directAPI"],
        base=[], any=["projected_growth", "every_hour_days"], params=dict(min_projected_usd=25, growth_pct=20, every_hour_days=7)),
    # ---------------------------------------------------------------- Public IPv4
    "ec2-public-ipv4-high-cost": dict(group="ipv4", component="public_ipv4", title="Public IPv4 cost", main=IPV4,
        base=["cost28_min"], any=["projected", "growth", "percentile"], params=dict(min_cost28_usd=1, min_projected_usd=10, growth_pct=20, percentile=90)),
    "ec2-idle-public-ipv4-address": dict(group="ipv4", component="public_ipv4", title="Idle public IPv4 address", level="resource",
        main=["IdleAddress"], base=[], any=["usage_run", "days30"], savings="cost30",
        action="Release the address or associate it with a running resource", params=dict(min_consecutive_hours=24, min_days=7)),
    "ec2-continuously-used-public-ipv4-review": dict(group="ipv4", component="public_ipv4", title="Continuously used public IPv4 (architecture review)",
        main=["InUseAddress"], base=["projected", "persistent"], any=[],
        action="Evaluate private addressing, load balancer consolidation, CloudFront, API Gateway or IPv6; the addresses are in use",
        params=dict(min_projected_usd=25, persistent_days=30)),
    "ec2-public-ipv4-growth-spike": dict(group="ipv4", component="public_ipv4", title="Public IPv4 address count spike", main=IPV4,
        base=["level_shift"], any=[], params=dict(level_abs=20, level_pct=25, min_elevated_hours=24)),
    # ---------------------------------------------------------------- NAT gateways
    "nat-gateway-high-hour-cost": dict(group="network", component="nat", title="NAT gateway hourly cost", level="resource", main=["NatGateway-Hours"],
        base=["cost28_min"], any=["projected", "growth", "percentile"], params=dict(min_cost28_usd=1, min_projected_usd=50, growth_pct=20, percentile=90)),
    "nat-gateway-low-data-to-hour-ratio": dict(group="network", component="nat", title="NAT gateway with little traffic", level="resource",
        main=["NatGateway-Hours"], refs={"bytes": ["NatGateway-Bytes"]}, base=["low_daily", "projected"], any=[],
        action="Investigate whether the gateway is idle or can be consolidated (CUR does not prove it can be deleted)",
        params=dict(min_hours7=168, max_gb_per_day=1, min_projected_usd=20)),
    "nat-gateway-high-processing-cost": dict(group="network", component="nat", title="NAT gateway processing cost", main=["NatGateway-Bytes"],
        base=["cost28_min"], any=["projected", "growth", "parent_share"], parent_label="EC2-Other",
        params=dict(min_cost28_usd=1, min_projected_usd=100, growth_pct=20, parent_share_pct=25)),
    "nat-gateway-aws-service-traffic-opportunity": dict(group="network", component="nat", title="NAT traffic to S3 / DynamoDB (gateway endpoint candidate)",
        custom="nat_targets", main=[], base=[], any=[], params=dict(min_projected_usd=100, min_target_share_pct=10)),
    "nat-gateway-cross-az-cost-signal": dict(group="network", component="nat", title="NAT processing with matching inter-AZ transfer",
        main=["NatGateway-Bytes", "DataTransfer-Regional-Bytes"], refs={"a": ["NatGateway-Bytes"], "b": ["DataTransfer-Regional-Bytes"]},
        base=["projected", "ref_corr"], any=[], corr_label="inter-AZ transfer",
        action="Check whether traffic crosses Availability Zones to reach the NAT gateway (signal, not proof)",
        params=dict(min_projected_usd=100, min_correlation=0.7)),
    "nat-gateway-cost-without-visible-bytes": dict(group="network", component="nat", title="NAT gateway billed without processed bytes", level="resource",
        main=["NatGateway-Hours"], refs={"pair": ["NatGateway-Bytes"]}, base=["pair_gap"], any=[], pair_label="processed bytes",
        params=dict(min_zero_hours=24)),
    "nat-gateway-consolidation-opportunity": dict(group="network", component="nat", title="Several low-traffic NAT gateways (consolidation)",
        custom="nat_consolidation", level="resource", main=["NatGateway-Hours"], refs={"bytes": ["NatGateway-Bytes"]}, base=[], any=[],
        params=dict(min_gateways=2, max_gb_per_day=1)),
    # ---------------------------------------------------------------- Data transfer
    "ec2-inter-az-data-transfer-high-cost": dict(group="network", component="data_transfer", title="Inter-AZ data transfer cost",
        main=["DataTransfer-Regional-Bytes"], base=["cost28_min"], any=["projected", "growth", "parent_share"], parent_label="EC2-Other",
        params=dict(min_cost28_usd=1, min_projected_usd=100, growth_pct=20, parent_share_pct=10)),
    "ec2-inter-region-data-transfer-high-cost": dict(group="network", component="data_transfer", title="Inter-Region data transfer out",
        main=["AWS-Out-Bytes"], base=["cost28_min"], any=["projected", "growth"], params=dict(min_cost28_usd=1, min_projected_usd=100, growth_pct=20)),
    "ec2-internet-data-transfer-out-high-cost": dict(group="network", component="data_transfer", title="Internet data transfer out",
        main=["DataTransfer-Out-Bytes"], base=["cost28_min"], any=["projected", "growth", "parent_share"], parent_label="EC2-Other",
        action="Investigate CloudFront, compression, caching and payload reduction",
        params=dict(min_cost28_usd=1, min_projected_usd=100, growth_pct=20, parent_share_pct=20)),
    "ec2-data-transfer-hourly-spike": dict(group="network", component="data_transfer", title="Data transfer hourly spike", main=DT, separate=True,
        base=["spike"], any=[], params=dict(baseline_multiple=2, min_excess=10, min_consecutive_hours=3)),
    "ec2-data-transfer-new-route-signal": dict(group="network", component="data_transfer", title="New data transfer route", level="usage_type",
        main=["AWS-Out-Bytes", "DataTransfer-Regional-Bytes"], base=[], any=["new_key", "new_key_run"],
        params=dict(min_new_cost7_usd=25, min_consecutive_hours=24)),
    "ec2-cross-region-replication-review": dict(group="network", component="data_transfer", title="Sustained inter-Region transfer (replication review)",
        level="usage_type", main=["AWS-Out-Bytes"], base=["projected", "day_run"], any=[],
        action="Review replication, backup, cross-Region logging or centralized inspection", params=dict(min_projected_usd=100, min_consecutive_days=14)),
    "ec2-bi-directional-transfer-review": dict(group="network", component="data_transfer", title="Bi-directional inter-Region transfer",
        custom="bidirectional", level="usage_type", main=["AWS-Out-Bytes"], base=[], any=[], params=dict(min_projected_usd=100)),
    "ec2-data-transfer-unattributed-cost": dict(group="network", component="data_transfer", title="Data transfer without resource ID", category="governance",
        level="resource", main=DT, base=["no_resource", "cost28_min"], any=[], params=dict(min_cost28_usd=50)),
    # ---------------------------------------------------------------- CPU credits
    "ec2-cpu-credit-high-cost": dict(group="general", component="cpu_credits", title="CPU credit cost", level="resource", main=["CPUCredits"],
        refs={"ref": ["BoxUsage"]}, ref_label="instance runtime", base=[], any=["projected", "ref_cost_share", "days30"],
        params=dict(min_projected_usd=10, ref_share_pct=10, min_days=7)),
    "ec2-cpu-credit-sustained-usage": dict(group="general", component="cpu_credits", title="Sustained CPU credit charges", level="resource",
        main=["CPUCredits"], refs={"ref": ["BoxUsage"]}, ref_label="instance runtime", base=["ref_hours_share"], any=[],
        action="Compare the burstable instance with a fixed-performance or larger instance (no type is recommended without utilization data)",
        params=dict(active_hours_pct=80)),
    "ec2-cpu-credit-cost-spike": dict(group="general", component="cpu_credits", title="CPU credit cost spike", level="resource", main=["CPUCredits"],
        metric="c", base=["spike"], any=[], params=dict(baseline_multiple=2, min_excess=0.21, min_consecutive_hours=3)),
    "ec2-surplus-credit-charge-review": dict(group="general", component="cpu_credits", title="Surplus CPU credit charges", level="resource",
        main=["CPUCredits"], base=[], any=["days7", "projected"], params=dict(min_days_in_7=3, min_projected_usd=10)),
    # ---------------------------------------------------------------- Other EBS and EC2 features
    "ebs-volume-initialization-rate-cost": dict(group="general", component="ebs_other", title="EBS volume initialization cost", level="resource",
        main=["EBS:%Initializ"], base=[], any=["projected", "usage_run"], params=dict(min_projected_usd=25, min_consecutive_hours=73)),
    "ebs-snapshot-copy-cost": dict(group="general", component="ebs_other", title="EBS snapshot copy cost", main=["Snapshot%Copy"],
        base=[], any=["projected", "growth", "day_run"], params=dict(min_projected_usd=50, growth_pct=20, min_consecutive_days=14)),
    "ebs-multi-attach-cost-review": dict(group="general", component="ebs_other", title="Specialized EBS option cost", main=["<ebs-other>"],
        base=["projected", "persistent"], any=[], params=dict(min_projected_usd=25, persistent_days=30)),
    "ec2-capacity-feature-other-cost": dict(group="general", component="other", title="Other EC2 feature cost", level="usage_op", main=[engine.UNMAPPED],
        base=["cost28_min"], any=["projected", "growth"], params=dict(min_cost28_usd=1, min_projected_usd=25, growth_pct=20)),
}
SPECIAL["<ebs-other>"] = (f"({SCOPE_SQL}) AND {component_sql()} = 'ebs_other' AND line_item_usage_type NOT LIKE '%Initializ%' "
                          f"AND line_item_usage_type NOT LIKE '%Copy%'")

NOTES = {
    "ec2-public-ipv4-high-cost": "Evaluated per account and Region: a single address costs about $3.60 a month, below the $10 threshold.",
    "ec2-inter-az-data-transfer-high-cost": "Evaluated per account and Region; EC2-Other share uses the same account and Region.",
    "nat-gateway-high-processing-cost": "EC2-Other share uses the same account and Region.",
    "ec2-other-top-cost-driver": "EC2-Other share uses the same account and Region.",
    "ebs-snapshot-archive-retrieval-cost": "Repeat months come from CUR billing history.",
    "ebs-fast-snapshot-restore-cost": "'More than 72 consecutive hours' is tested as at least 73.",
    "ebs-volume-initialization-rate-cost": "Repeated initialization for the same workload is not evaluated (no workload identity in CUR).",
    "ebs-direct-api-cost": "'The same recurring hourly pattern for 7 days' is tested as usage in every hour for 7 consecutive days.",
    "ec2-cross-region-replication-review": "'Similar hours every day' is tested as transfer on 14 consecutive days.",
    "ec2-cpu-credit-cost-spike": "'At least $5 daily increase' is tested as at least $0.21 per hour above the same-hour baseline.",
    "ec2-surplus-credit-charge-review": "CPUCredits charges in CUR are surplus credits (unlimited mode), so every CPUCredits line counts.",
    "nat-gateway-aws-service-traffic-opportunity": "'Material' target-service traffic is S3 and DynamoDB charges in the same account and Region of at least min_target_share_pct of NAT processing cost.",
    "nat-gateway-cross-az-cost-signal": "'Strong overlap' is an hourly correlation of at least min_correlation between NAT bytes and inter-AZ bytes.",
    "ebs-convert-gp2-to-gp3": "'No performance risk' is Compute Optimizer performance risk at most max_performance_risk (0 = very low).",
    "ebs-delete-unattached-volumes": "Unattached status comes only from the Compute Optimizer idle export (finding Idle for EBS volumes).",
    "ebs-snapshot-archive-opportunity": "'Stable' means the last 3 complete months of snapshot storage cost differ by at most max_change_pct.",
    "ebs-orphaned-ami-snapshot-investigation": "Snapshots billed 90+ days in an account and Region with no EC2 instance hours in the last 30 days.",
}


def parameter_specs(rule_id):
    return engine.parameter_specs(RULES[rule_id])


def describe(rule_id):
    spec = RULES[rule_id]
    custom = {
        "unclassified": "EC2-Other usage types that match no component; a data-quality finding when they total at least $min_monthly_usd a month or min_share_pct% of EC2-Other.",
        "co_unattached": "Volumes that the Compute Optimizer idle export marks Idle, joined to CUR by volume ID, with storage charges on at least min_consecutive_days consecutive days. Savings: the volume's 30-day storage, IOPS and throughput cost.",
        "co_gp3": "Compute Optimizer recommends gp3 for a gp2 volume with performance risk at most max_performance_risk and a lower monthly price; the volume has gp2 charges on at least min_days days. Savings: 30-day CUR cost × (1 − recommended/current price).",
        "co_capacity": "Compute Optimizer recommends a smaller size with performance risk at most max_performance_risk; savings (30-day CUR cost × price reduction) of at least $min_savings_usd or min_savings_pct%.",
        "co_iops": "io1, io2 or gp3 volume whose Compute Optimizer recommended IOPS are below the provisioned IOPS; savings on CUR provisioned-IOPS charges (gp3 counts only IOPS above the included 3,000) of at least $min_savings_usd or min_savings_pct%.",
        "co_throughput": "gp3 volume whose recommended throughput is below the provisioned throughput; savings on paid throughput (above the included 125 MiB/s) of at least $min_savings_usd.",
        "co_coverage": "Billed EBS volume IDs (and their cost) compared with the Compute Optimizer EBS export per account; a coverage finding below min_coverage_pct%.",
        "snap_old": "Snapshots with storage charges in CUR billing history for at least min_age_days days (label AGE_IN_BILLING_DATA, not 'safe to delete').",
        "snap_orphan": "Snapshots billed for at least min_age_days days in an account and Region without EC2 instance hours in the last 30 days (investigation only).",
        "snap_archive": "Standard snapshot storage cost that stayed within max_change_pct% over the last 3 complete months with no archive retrieval charges, projected at least $min_projected_usd a month (investigation; savings not calculated).",
        "nat_targets": "NAT processing projected at least $min_projected_usd a month in an account and Region that also has S3 or DynamoDB charges of at least min_target_share_pct% of it (gateway endpoint candidate; no route attribution).",
        "nat_consolidation": "At least min_gateways NAT gateways in an account and Region that each processed under max_gb_per_day GB per day over 14 days (consider availability and cross-AZ trade-offs).",
        "bidirectional": "Billed inter-Region transfer in both directions (A → B and B → A) in an account, combined projected at least $min_projected_usd a month (zero-cost inbound lines are not counted).",
    }
    if spec.get("custom") in custom:
        p = spec["params"]
        text = custom[spec["custom"]]
        for name, value in p.items():
            text = text.replace(name, f"{value:g}" if isinstance(value, (int, float)) else str(value))
        return text
    names = {ALL: "all EC2-Other", "<ebs-other>": "other EBS options"}
    test = engine.describe({**spec, "main": [names.get(m, m) for m in spec["main"]]}, "EC2-Other")
    return test


engine.TRIGGER_TEXT.setdefault("projected_growth", "projected monthly cost ≥ ${min_projected_usd:g} with cost growth ≥ {growth_pct:g}%")
engine.TRIGGER_TEXT.setdefault("months_repeat", "charges in at least {min_months:g} months")


def engine_rules(group):
    return {rid: spec for rid, spec in RULES.items() if spec.get("group") == group and spec["main"] and spec.get("custom") in (None, "nat_consolidation", "bidirectional")}


def build_sql(group, table, where, through, nonprod, literal, max_rows, parent_where):
    rules = {}
    for rid, spec in engine_rules(group).items():
        main = [m for m in spec["main"]]
        rules[rid] = {**spec, "main": main}
    special = SPECIAL
    sql = engine.build_sql(rules, table, where, through, nonprod, literal, max_rows, QUERY_SCOPE_SQL,
                           parent_sql=SCOPE_SQL, special=special, exact={rid for rid, s in rules.items() if s.get("exact")},
                           contains=True, main_scope_sql=SCOPE_SQL)
    return sql


# ---------------------------------------------------------------------------------------------- dedicated queries
def volumes_sql(table, where, through, max_rows):
    """Per EBS volume over the last 30 complete days: type, size, storage / IOPS / throughput cost, consecutive storage days."""
    l30 = (through - timedelta(days=29)).isoformat()
    return (f"WITH v AS (SELECT line_item_usage_account_id AS account_id, coalesce(product_region_code, '') AS region, line_item_resource_id AS volume, "
            f"line_item_usage_type AS ut, date(line_item_usage_start_date) AS d, line_item_unblended_cost AS c, line_item_usage_amount AS u FROM {table} "
            f"WHERE {where} AND line_item_product_code = 'AmazonEC2' AND line_item_usage_type LIKE '%EBS:Volume%' "
            f"AND line_item_resource_id LIKE '%vol-%' AND date(line_item_usage_start_date) >= DATE '{l30}' "
            f"AND line_item_line_item_type IN ('Usage', 'SavingsPlanCoveredUsage', 'DiscountedUsage')), "
            f"days AS (SELECT account_id, volume, d FROM v WHERE ut LIKE '%EBS:VolumeUsage%' AND u > 0 GROUP BY 1, 2, 3), "
            f"runs AS (SELECT account_id, volume, max(n) AS day_run FROM (SELECT account_id, volume, g, count(*) AS n FROM (SELECT account_id, volume, "
            f"date_diff('day', DATE '1970-01-01', d) - row_number() OVER (PARTITION BY account_id, volume ORDER BY d) AS g FROM days) GROUP BY 1, 2, 3) GROUP BY 1, 2) "
            f"SELECT v.account_id, max(v.region) AS region, v.volume, max(CASE WHEN v.ut LIKE '%EBS:VolumeUsage%' THEN v.ut END) AS storage_type, "
            f"CAST(sum(CASE WHEN v.ut LIKE '%EBS:VolumeUsage%' THEN v.u ELSE 0 END) AS VARCHAR) AS gb_months, "
            f"CAST(sum(CASE WHEN v.ut LIKE '%EBS:VolumeUsage%' THEN v.c ELSE 0 END) AS VARCHAR) AS storage_usd, "
            f"CAST(sum(CASE WHEN v.ut LIKE '%EBS:VolumeP-IOPS%' THEN v.c ELSE 0 END) AS VARCHAR) AS iops_usd, "
            f"CAST(sum(CASE WHEN v.ut LIKE '%EBS:VolumeP-Throughput%' THEN v.c ELSE 0 END) AS VARCHAR) AS throughput_usd, "
            f"CAST(sum(v.c) AS VARCHAR) AS cost30, count(DISTINCT CASE WHEN v.ut LIKE '%EBS:VolumeUsage%' THEN v.d END) AS storage_days, "
            f"max(r.day_run) AS day_run FROM v LEFT JOIN runs r ON v.account_id = r.account_id AND v.volume = r.volume "
            f"GROUP BY v.account_id, v.volume ORDER BY sum(v.c) DESC LIMIT {max_rows}")


def co_ebs_sql(table, accounts_sql):
    return (f"SELECT accountid AS account_id, volumearn AS arn, finding, currentconfiguration_volumetype AS cur_type, "
            f"currentconfiguration_volumesize AS cur_size, currentconfiguration_volumebaselineiops AS cur_iops, "
            f"currentconfiguration_volumebaselinethroughput AS cur_thr, current_monthlyprice AS cur_price, "
            f"recommendationoptions_1_configuration_volumetype AS opt_type, recommendationoptions_1_configuration_volumesize AS opt_size, "
            f"recommendationoptions_1_configuration_volumebaselineiops AS opt_iops, recommendationoptions_1_configuration_volumebaselinethroughput AS opt_thr, "
            f"recommendationoptions_1_monthlyprice AS opt_price, recommendationoptions_1_performancerisk AS risk, lastrefreshtimestamp_utc AS refreshed "
            f"FROM (SELECT *, \"$path\" AS p, max(\"$path\") OVER (PARTITION BY accountid, regexp_extract(\"$path\", "
            f"'/([a-z]{{2}}(?:-[a-z]+)+-[0-9])-[0-9]{{4}}-', 1)) AS latest FROM {table} WHERE regexp_like(accountid, '^[0-9]{{12}}$') "
            f"AND accountid IN ({accounts_sql})) WHERE p = latest LIMIT 2000")


def co_idle_sql(table, accounts_sql):
    return (f"SELECT accountid AS account_id, resourcearn AS arn, finding, lastrefreshtimestamp_utc AS refreshed FROM (SELECT *, \"$path\" AS p, "
            f"max(\"$path\") OVER (PARTITION BY accountid, regexp_extract(\"$path\", '/([a-z]{{2}}(?:-[a-z]+)+-[0-9])-[0-9]{{4}}-', 1)) AS latest "
            f"FROM {table} WHERE regexp_like(accountid, '^[0-9]{{12}}$') AND accountid IN ({accounts_sql})) "
            f"WHERE p = latest AND resourcetype = 'EBSVolume' AND lower(finding) = 'idle' LIMIT 2000")


def snapshots_sql(table, where_recent, through, history_from, accounts_sql, literal):
    """Per account and Region: snapshot ages from billing history, monthly storage cost, retrieval months, recent instance hours."""
    l30 = literal((through - timedelta(days=29)).isoformat())
    return (f"WITH h AS (SELECT line_item_resource_id AS snap, line_item_usage_account_id AS account_id, min(billing_period) AS first_period "
            f"FROM {table} WHERE billing_period >= {literal(history_from)} AND line_item_usage_account_id IN ({accounts_sql}) "
            f"AND line_item_usage_type LIKE '%EBS:SnapshotUsage%' AND line_item_line_item_type = 'Usage' GROUP BY 1, 2), "
            f"mon AS (SELECT line_item_usage_account_id AS account_id, coalesce(product_region_code, '') AS region, billing_period AS bp, "
            f"sum(CASE WHEN line_item_usage_type LIKE '%EBS:SnapshotUsage%' THEN line_item_unblended_cost ELSE 0 END) AS snap_cost, "
            f"sum(CASE WHEN regexp_like(line_item_usage_type, 'Snapshot.*(Retriev|Restore)') THEN line_item_unblended_cost ELSE 0 END) AS retrieval_cost "
            f"FROM {table} WHERE billing_period >= {literal(history_from)} AND line_item_usage_account_id IN ({accounts_sql}) "
            f"AND line_item_product_code = 'AmazonEC2' AND line_item_usage_type LIKE '%Snapshot%' "
            f"AND line_item_line_item_type IN ('Usage', 'SavingsPlanCoveredUsage', 'DiscountedUsage') GROUP BY 1, 2, 3), "
            f"c AS (SELECT line_item_resource_id AS snap, line_item_usage_account_id AS account_id, max(coalesce(product_region_code, '')) AS region, "
            f"sum(line_item_unblended_cost) AS cost30 FROM {table} WHERE {where_recent} AND line_item_usage_type LIKE '%EBS:SnapshotUsage%' "
            f"AND date(line_item_usage_start_date) >= DATE {l30} AND line_item_line_item_type IN ('Usage', 'SavingsPlanCoveredUsage', 'DiscountedUsage') GROUP BY 1, 2), "
            f"inst AS (SELECT line_item_usage_account_id AS account_id, coalesce(product_region_code, '') AS region, sum(line_item_usage_amount) AS hours "
            f"FROM {table} WHERE {where_recent} AND line_item_product_code = 'AmazonEC2' AND regexp_like(line_item_usage_type, '{INSTANCE_HOURS}') "
            f"AND date(line_item_usage_start_date) >= DATE {l30} AND line_item_line_item_type IN ('Usage', 'SavingsPlanCoveredUsage', 'DiscountedUsage') GROUP BY 1, 2), "
            f"ages AS (SELECT c.account_id, c.region, h.first_period, count(*) AS n, sum(c.cost30) AS cost30 FROM c JOIN h ON c.snap = h.snap AND c.account_id = h.account_id "
            f"GROUP BY 1, 2, 3) "
            f"SELECT 'age' AS kind, a.account_id, a.region, a.first_period AS period, CAST(a.n AS VARCHAR) AS n, CAST(a.cost30 AS VARCHAR) AS cost, "
            f"CAST(coalesce(i.hours, 0) AS VARCHAR) AS inst_hours FROM ages a LEFT JOIN inst i ON a.account_id = i.account_id AND a.region = i.region "
            f"UNION ALL SELECT 'month', account_id, region, bp, CAST(snap_cost AS VARCHAR), CAST(retrieval_cost AS VARCHAR), NULL FROM mon")


def nat_targets_sql(table, where, through, literal):
    l30 = literal((through - timedelta(days=29)).isoformat())
    l7 = literal((through - timedelta(days=6)).isoformat())
    return (f"SELECT line_item_usage_account_id AS account_id, coalesce(product_region_code, '') AS region, "
            f"CAST(sum(CASE WHEN line_item_usage_type LIKE '%NatGateway-Bytes%' AND date(line_item_usage_start_date) >= DATE {l7} THEN line_item_unblended_cost ELSE 0 END) AS VARCHAR) AS nat7, "
            f"CAST(sum(CASE WHEN line_item_usage_type LIKE '%NatGateway-Bytes%' THEN line_item_unblended_cost ELSE 0 END) AS VARCHAR) AS nat30, "
            f"CAST(sum(CASE WHEN line_item_product_code = 'AmazonS3' THEN line_item_unblended_cost ELSE 0 END) AS VARCHAR) AS s3_30, "
            f"CAST(sum(CASE WHEN line_item_product_code = 'AmazonDynamoDB' THEN line_item_unblended_cost ELSE 0 END) AS VARCHAR) AS ddb_30 "
            f"FROM {table} WHERE {where} AND date(line_item_usage_start_date) >= DATE {l30} "
            f"AND line_item_product_code IN ('AmazonEC2', 'AmazonS3', 'AmazonDynamoDB') "
            f"AND line_item_line_item_type IN ('Usage', 'SavingsPlanCoveredUsage', 'DiscountedUsage') GROUP BY 1, 2 "
            f"HAVING sum(CASE WHEN line_item_usage_type LIKE '%NatGateway-Bytes%' THEN line_item_unblended_cost ELSE 0 END) > 0 LIMIT 1000")


def components_sql(table, where, through, literal):
    l30 = literal((through - timedelta(days=29)).isoformat())
    return (f"SELECT {component_sql()} AS component, line_item_usage_type AS ut, CAST(sum(line_item_unblended_cost) AS VARCHAR) AS cost30 FROM {table} "
            f"WHERE {where} AND ({SCOPE_SQL}) AND date(line_item_usage_start_date) >= DATE {l30} "
            f"AND line_item_line_item_type IN ('Usage', 'SavingsPlanCoveredUsage', 'DiscountedUsage') GROUP BY 1, 2 LIMIT 2000")


# ---------------------------------------------------------------------------------------------- custom evaluation
def _n(value):
    try:
        return float(value)
    except (TypeError, ValueError):
        return 0.0


def _vol_id(arn):
    m = re.search(r"(vol-[0-9a-f]+)", arn or "")
    return m[1] if m else arn


def _paid(iops_or_thr, volume_type, kind):
    if volume_type == "gp3":
        return max(0.0, iops_or_thr - (3000 if kind == "iops" else 125))
    return iops_or_thr


def custom_findings(p, data, through):
    """Findings for the dedicated rules. p(rule, name) returns a parameter; data holds the dedicated query results."""
    out = []
    vols = {_vol_id(v["volume"]): v for v in data.get("volumes", [])}
    co = {_vol_id(r["arn"]): r for r in data.get("co_ebs", [])}
    idle = {_vol_id(r["arn"]): r for r in data.get("co_idle", [])}
    on = data.get("on", lambda rule: True)

    def add(rule, account, region, resource, title, logic, savings=None, savings_note="Not calculable from billing alone.", kind="resource", **extra):
        out.append(dict(rule_id=rule, account_id=account, region=region, key=resource, title=title, logic=logic, savings=savings,
                        savings_note=savings_note, kind=kind, component=RULES[rule]["component"], **extra))

    def price_ratio(r):
        cur, opt = _n(r.get("cur_price")), _n(r.get("opt_price"))
        return opt / cur if cur > 0 and opt >= 0 else None

    for vid, r in co.items():
        v = vols.get(vid)
        if v is None:
            continue
        cost30, risk = _n(v["cost30"]), _n(r.get("risk"))
        cur_type, opt_type = (r.get("cur_type") or "").lower(), (r.get("opt_type") or "").lower()
        ratio = price_ratio(r)
        if on("ebs-convert-gp2-to-gp3") and cur_type == "gp2" and opt_type == "gp3" and risk <= p("ebs-convert-gp2-to-gp3", "max_performance_risk") \
                and ratio is not None and ratio < 1 and int(v["storage_days"] or 0) >= p("ebs-convert-gp2-to-gp3", "min_days"):
            add("ebs-convert-gp2-to-gp3", v["account_id"], v["region"], vid, f"gp2 → gp3: {vid}",
                f"Compute Optimizer recommends gp3 (performance risk {risk:g}); monthly price {_n(r['cur_price']):.2f} → {_n(r['opt_price']):.2f}; "
                f"gp2 charges on {v['storage_days']} days, 30-day CUR cost ${cost30:,.2f}.",
                savings=cost30 * (1 - ratio), savings_note="30-day CUR cost × (1 − recommended / current monthly price)", current="gp2", recommended="gp3")
        if on("ebs-rightsize-volume-capacity") and 0 < _n(r.get("opt_size")) < _n(r.get("cur_size")) \
                and risk <= p("ebs-rightsize-volume-capacity", "max_performance_risk") and ratio is not None and ratio < 1:
            sav = cost30 * (1 - ratio)
            if sav >= p("ebs-rightsize-volume-capacity", "min_savings_usd") or (cost30 and sav / cost30 * 100 >= p("ebs-rightsize-volume-capacity", "min_savings_pct")):
                add("ebs-rightsize-volume-capacity", v["account_id"], v["region"], vid, f"Overprovisioned capacity: {vid}",
                    f"Compute Optimizer recommends {_n(r['opt_size']):g} GiB instead of {_n(r['cur_size']):g} GiB (performance risk {risk:g}).",
                    savings=sav, savings_note="30-day CUR cost × (1 − recommended / current monthly price)",
                    current=f"{_n(r['cur_size']):g} GiB", recommended=f"{_n(r['opt_size']):g} GiB")
        if on("ebs-rightsize-provisioned-iops") and cur_type in ("io1", "io2", "gp3") and 0 <= _n(r.get("opt_iops")) < _n(r.get("cur_iops")) \
                and risk <= p("ebs-rightsize-provisioned-iops", "max_performance_risk"):
            paid_cur, paid_opt = _paid(_n(r["cur_iops"]), cur_type, "iops"), _paid(_n(r["opt_iops"]), cur_type, "iops")
            iops_cost = _n(v["iops_usd"])
            if paid_cur > 0 and iops_cost > 0:
                sav = iops_cost * (1 - paid_opt / paid_cur)
                if sav >= p("ebs-rightsize-provisioned-iops", "min_savings_usd") or (cost30 and sav / cost30 * 100 >= p("ebs-rightsize-provisioned-iops", "min_savings_pct")):
                    add("ebs-rightsize-provisioned-iops", v["account_id"], v["region"], vid, f"Overprovisioned IOPS: {vid}",
                        f"{cur_type} volume provisioned {_n(r['cur_iops']):g} IOPS; Compute Optimizer recommends {_n(r['opt_iops']):g}. "
                        f"Paid IOPS {paid_cur:g} → {paid_opt:g}; 30-day IOPS cost ${iops_cost:,.2f}.",
                        savings=sav, savings_note="CUR provisioned-IOPS cost × (1 − recommended / current paid IOPS)")
        if on("ebs-rightsize-gp3-throughput") and cur_type == "gp3" and 0 <= _n(r.get("opt_thr")) < _n(r.get("cur_thr")) \
                and risk <= p("ebs-rightsize-gp3-throughput", "max_performance_risk"):
            paid_cur, paid_opt = _paid(_n(r["cur_thr"]), "gp3", "thr"), _paid(_n(r["opt_thr"]), "gp3", "thr")
            thr_cost = _n(v["throughput_usd"])
            if paid_cur > 0 and thr_cost > 0:
                sav = thr_cost * (1 - paid_opt / paid_cur)
                if sav >= p("ebs-rightsize-gp3-throughput", "min_savings_usd"):
                    add("ebs-rightsize-gp3-throughput", v["account_id"], v["region"], vid, f"Overprovisioned gp3 throughput: {vid}",
                        f"Provisioned {_n(r['cur_thr']):g} MiB/s; Compute Optimizer recommends {_n(r['opt_thr']):g}. Paid throughput above the included "
                        f"125 MiB/s: {paid_cur:g} → {paid_opt:g}; 30-day throughput cost ${thr_cost:,.2f}.",
                        savings=sav, savings_note="CUR throughput cost × (1 − recommended / current paid throughput)")
    if on("ebs-delete-unattached-volumes"):
        for vid, r in idle.items():
            v = vols.get(vid)
            if v and int(v["day_run"] or 0) >= p("ebs-delete-unattached-volumes", "min_consecutive_days"):
                add("ebs-delete-unattached-volumes", v["account_id"], v["region"], vid, f"Unattached volume: {vid}",
                    f"Compute Optimizer idle export marks the volume Idle (refreshed {(r.get('refreshed') or '')[:10]}); storage charged on "
                    f"{v['day_run']} consecutive days; 30-day cost ${_n(v['cost30']):,.2f}.",
                    savings=_n(v["cost30"]), savings_note="The volume's 30-day storage, IOPS and throughput cost")
    if on("ebs-compute-optimizer-coverage-gap"):
        by_acct = {}
        for vid, v in vols.items():
            a = by_acct.setdefault(v["account_id"], {"ids": 0, "cov": 0, "cost": 0.0, "cov_cost": 0.0})
            a["ids"] += 1
            a["cost"] += _n(v["cost30"])
            if vid in co:
                a["cov"] += 1
                a["cov_cost"] += _n(v["cost30"])
        floor = p("ebs-compute-optimizer-coverage-gap", "min_coverage_pct")
        for account, a in by_acct.items():
            ids_pct, cost_pct = a["cov"] / a["ids"] * 100, (a["cov_cost"] / a["cost"] * 100 if a["cost"] else 100)
            if ids_pct < floor or cost_pct < floor:
                add("ebs-compute-optimizer-coverage-gap", account, "", f"{account}:ebs-coverage", f"Compute Optimizer covers {ids_pct:.0f}% of EBS volumes",
                    f"{a['cov']} of {a['ids']} billed volumes ({ids_pct:.0f}%) and {cost_pct:.0f}% of ${a['cost']:,.0f} volume cost are in the Compute Optimizer export.",
                    kind="coverage")
    # Snapshots from billing history.
    snaps = data.get("snapshots", [])
    ages = [r for r in snaps if r["kind"] == "age"]
    months = {}
    for r in snaps:
        if r["kind"] == "month":
            months.setdefault((r["account_id"], r["region"]), {})[r["period"]] = (_n(r["n"]), _n(r["cost"]))
    for rule, kind in (("ebs-old-snapshot-cost-investigation", "old"), ("ebs-orphaned-ami-snapshot-investigation", "orphan")):
        if not on(rule):
            continue
        cutoff = (through - timedelta(days=int(p(rule, "min_age_days")))).isoformat()[:7]
        groups = {}
        for r in ages:
            if (r["period"] or "9999") < cutoff and (kind == "old" or _n(r["inst_hours"]) == 0):
                g = groups.setdefault((r["account_id"], r["region"]), [0, 0.0])
                g[0] += int(_n(r["n"]))
                g[1] += _n(r["cost"])
        for (account, region), (n, cost) in groups.items():
            if cost < p(rule, "min_cost30_usd"):
                continue
            if kind == "old":
                add(rule, account, region, f"{account}:{region}:snapshots-180d", f"{n:,} snapshots billed {p(rule, 'min_age_days'):g}+ days (AGE_IN_BILLING_DATA)",
                    f"{n:,} snapshots were already billed before {cutoff}; 30-day cost ${cost:,.2f}. Age comes from billing data and does not prove "
                    f"the snapshots are unreferenced or unnecessary.", label="AGE_IN_BILLING_DATA")
            else:
                add(rule, account, region, f"{account}:{region}:snapshots-orphan", f"{n:,} snapshots without recent EC2 usage",
                    f"{n:,} snapshots billed since before {cutoff} in an account and Region with no EC2 instance hours in the last 30 days; 30-day cost "
                    f"${cost:,.2f}. AMI deregistration and snapshot dependencies cannot be confirmed without EC2 API access.")
    for (account, region), by_month in months.items():
        complete = sorted(m for m in by_month if m < through.isoformat()[:7])[-3:]
        if on("ebs-snapshot-archive-opportunity") and len(complete) == 3:
            costs = [by_month[m][0] for m in complete]
            retrieval = sum(by_month[m][1] for m in by_month)
            current = by_month.get(through.isoformat()[:7], (0, 0))[0]
            projected = max(costs[-1], current)
            if min(costs) > 0 and (max(costs) - min(costs)) / min(costs) * 100 <= p("ebs-snapshot-archive-opportunity", "max_change_pct") \
                    and retrieval == 0 and projected >= p("ebs-snapshot-archive-opportunity", "min_projected_usd"):
                add("ebs-snapshot-archive-opportunity", account, region, f"{account}:{region}:snapshot-archive", "Stable snapshot storage (archive candidate)",
                    f"Snapshot storage cost {', '.join(f'{m} ${c:,.0f}' for m, c in zip(complete, costs))} (within "
                    f"{p('ebs-snapshot-archive-opportunity', 'max_change_pct'):g}%), no archive retrieval charges. Archive savings are not calculated: "
                    f"full snapshot size, the 90-day archive minimum and restore needs are unknown.")
        if on("ebs-snapshot-archive-retrieval-cost"):
            repeat = sum(1 for m in by_month.values() if m[1] > 0)
            if repeat >= p("ebs-snapshot-archive-retrieval-cost", "min_months"):
                add("ebs-snapshot-archive-retrieval-cost", account, region, f"{account}:{region}:snapshot-retrieval", "Repeated snapshot archive retrieval",
                    f"Archive retrieval charges in {repeat} months; frequent retrieval can offset archive savings.")
    # NAT target-service traffic.
    if on("nat-gateway-aws-service-traffic-opportunity"):
        for r in data.get("nat_targets", []):
            proj = _n(r["nat7"]) * 30 / 7
            nat30, target = _n(r["nat30"]), _n(r["s3_30"]) + _n(r["ddb_30"])
            if proj >= p("nat-gateway-aws-service-traffic-opportunity", "min_projected_usd") and nat30 and \
                    target / nat30 * 100 >= p("nat-gateway-aws-service-traffic-opportunity", "min_target_share_pct"):
                add("nat-gateway-aws-service-traffic-opportunity", r["account_id"], r["region"], f"{r['account_id']}:{r['region']}:nat-endpoints",
                    "NAT processing with S3 / DynamoDB usage (gateway endpoint candidate)",
                    f"NAT processing projected ${proj:,.0f}/month; S3 ${_n(r['s3_30']):,.2f} and DynamoDB ${_n(r['ddb_30']):,.2f} in the same account and "
                    f"Region (30 days). CUR cannot attribute NAT traffic to destinations; check routes before adding S3/DynamoDB gateway endpoints.")
    # Unmapped usage types (data quality).
    if on("ec2-other-unclassified-usage-type"):
        comps = data.get("components", [])
        total = sum(_n(r["cost30"]) for r in comps)
        unmapped = [(r["ut"], _n(r["cost30"])) for r in comps if r["component"] == "other" and _n(r["cost30"]) > 0]
        cost = sum(c for _, c in unmapped)
        if unmapped and (cost >= p("ec2-other-unclassified-usage-type", "min_monthly_usd") or
                         (total and cost / total * 100 >= p("ec2-other-unclassified-usage-type", "min_share_pct"))):
            add("ec2-other-unclassified-usage-type", "", "", "ec2-other:unmapped", f"{len(unmapped)} unmapped EC2-Other usage types (${cost:,.0f})",
                "Not mapped to an EC2-Other component: " + ", ".join(f"{u} ${c:,.2f}" for u, c in sorted(unmapped, key=lambda x: -x[1])[:10]) + ".",
                kind="governance")
    return out


def engine_custom(findings, rows, p, on):
    """Custom rules evaluated from engine rows: NAT consolidation and bi-directional transfer."""
    out = []
    if on("nat-gateway-consolidation-opportunity"):
        gws = {}
        refs = {(r["account_id"], r["region"], r["k"]): r for r in rows if r["rule"] == "nat-gateway-consolidation-opportunity" and r["grp"] == "ref:bytes"}
        for r in rows:
            if r["rule"] == "nat-gateway-consolidation-opportunity" and r["grp"] == "all" and _n(r["cost28"]) > 0:
                gb_day = _n(refs.get((r["account_id"], r["region"], r["k"]), {}).get("usage14")) / 14
                if gb_day < p("nat-gateway-consolidation-opportunity", "max_gb_per_day"):
                    gws.setdefault((r["account_id"], r["region"]), []).append((r["k"], gb_day, _n(r["cost28"])))
        for (account, region), items in gws.items():
            if len(items) >= p("nat-gateway-consolidation-opportunity", "min_gateways"):
                out.append(dict(rule_id="nat-gateway-consolidation-opportunity", account_id=account, region=region,
                                key=f"{account}:{region}:nat-consolidation", title=f"{len(items)} low-traffic NAT gateways (consolidation)",
                                logic=(f"{len(items)} NAT gateways each processed under {p('nat-gateway-consolidation-opportunity', 'max_gb_per_day'):g} GB/day over 14 days "
                                       f"({', '.join(f'{k.rsplit(chr(47), 1)[-1]} {g:.2f} GB/day' for k, g, _ in items[:5])}); hourly cost ${sum(c for *_, c in items):,.2f} in 28 days. "
                                       "Fewer gateways can reduce resilience or increase cross-AZ transfer cost."),
                                savings=None, savings_note="Not calculable: depends on the target architecture", kind="resource", component="nat"))
    if on("ec2-bi-directional-transfer-review"):
        pairs = {}
        for r in rows:
            if r["rule"] != "ec2-bi-directional-transfer-review" or r["grp"] != "all":
                continue
            m = re.match(r"^([A-Z0-9]+)-([A-Z0-9]+)-AWS-Out-Bytes$", r["k"] or "")
            if m and _n(r["cost28"]) > 0:
                pairs[(r["account_id"], m[1], m[2])] = _n(r["cost7"]) * 30 / 7
        seen = set()
        for (account, a, b), proj in pairs.items():
            back = pairs.get((account, b, a))
            if back is None or (account, b, a) in seen:
                continue
            seen.add((account, a, b))
            if proj + back >= p("ec2-bi-directional-transfer-review", "min_projected_usd"):
                out.append(dict(rule_id="ec2-bi-directional-transfer-review", account_id=account, region="", key=f"{account}:{a}<->{b}",
                                title=f"Bi-directional inter-Region transfer {a} ↔ {b}",
                                logic=f"Billed outbound transfer {a} → {b} (projected ${proj:,.0f}/month) and {b} → {a} (${back:,.0f}/month); inbound zero-cost lines are not counted.",
                                savings=None, savings_note="Not calculable from billing alone", kind="resource", component="data_transfer"))
    return out
