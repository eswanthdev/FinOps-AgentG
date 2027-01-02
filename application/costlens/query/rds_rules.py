"""Amazon RDS and Aurora cost rules (customer-defined), evaluated from hourly CUR 2.0 and the Compute Optimizer RDS export.

Every rule is read-only: no finding stops, resizes, converts or deletes a database, and automatic remediation is always
false. Missing Compute Optimizer metrics are never read as zero: a rule that needs them skips the resource, or marks the
finding PARTIAL_EVIDENCE where the rule says so. Scenario savings are modelled, shown in the finding text and never added
to the savings total. Compute Optimizer rows from a stale export are not used.
"""
from __future__ import annotations

import re
from datetime import date, timedelta

SERVICE = "rds"
SOURCE = "Customer-defined RDS and Aurora rules"
LOOKBACK_DAYS = 63      # latest 7 + previous 7 + 28-day baseline, and 60 days for commitment stability
HISTORY_MONTHS = 8      # covers the 180-day snapshot age and the 90-day resource catalogue
USAGE_TYPES = "('Usage', 'DiscountedUsage', 'SavingsPlanCoveredUsage')"
PRODUCT_SQL = ("(line_item_product_code = 'AmazonRDS' OR (line_item_product_code = 'AmazonCloudWatch' AND "
               "(line_item_resource_id LIKE '%:log-group:RDSOSMetrics%' OR line_item_usage_type LIKE '%DatabaseInsights%')))")
VALIDATION = ("Validate with the database, application and availability owners before any change: RTO/RPO, backup and "
              "retention, engine and extension compatibility, maintenance window, replication and failover topology, "
              "licensing, security and compliance. Automatic remediation: false.")
NON_PROD_WORDS = ["dev", "development", "test", "testing", "qa", "uat", "sandbox", "staging", "nonprod", "non-prod", "playground"]
PROD_WORDS = ["prod", "production", "prd", "live"]
ENV_KEYS = ["environment", "env", "stage"]
CRIT_KEYS = ["criticality", "business-criticality", "tier"]

COMPONENT_SQL = """CASE
 WHEN line_item_product_code = 'AmazonCloudWatch' AND line_item_usage_type LIKE '%DatabaseInsights%' THEN 'database_insights'
 WHEN line_item_product_code = 'AmazonCloudWatch' THEN 'enhanced_monitoring'
 WHEN regexp_like(line_item_usage_type, '(?i)extendedsupport') THEN 'extended_support'
 WHEN regexp_like(line_item_usage_type, '(?i)databaseinsights') THEN 'database_insights'
 WHEN regexp_like(line_item_usage_type, '(?i)(^|[-:])PI_|performance.?insights') THEN 'performance_insights'
 WHEN regexp_like(line_item_usage_type, '(?i)proxy') THEN 'proxy'
 WHEN regexp_like(line_item_usage_type, '(?i)snapshotexport') THEN 'snapshot_export'
 WHEN regexp_like(line_item_usage_type, '(?i)serverless') THEN 'serverless'
 WHEN regexp_like(line_item_usage_type, '(?i)storageio') THEN 'aurora_io'
 WHEN regexp_like(line_item_usage_type, '(?i)cross.?region') AND regexp_like(line_item_usage_type, '(?i)backup|snapshot') THEN 'backup_cross_region'
 WHEN regexp_like(line_item_usage_type, '(?i)backup') AND regexp_like(coalesce(line_item_resource_id, ''), ':(cluster-)?snapshot:') THEN 'snapshot'
 WHEN regexp_like(line_item_usage_type, '(?i)backup') THEN 'backup'
 WHEN regexp_like(line_item_usage_type, '(?i)throughput') THEN 'throughput'
 WHEN regexp_like(line_item_usage_type, '(?i)storage') THEN 'storage'
 WHEN regexp_like(line_item_usage_type, '(?i)iops') THEN 'iops'
 WHEN regexp_like(line_item_usage_type, '(?i)instanceusage|multi-azusage') THEN 'compute'
 WHEN regexp_like(line_item_usage_type, '(?i)bytes') OR product_product_family = 'Data Transfer' THEN CASE
   WHEN regexp_like(line_item_usage_type, '(?i)xaz') OR lower(coalesce(element_at(product, 'transfer_type'), '')) LIKE '%xaz%' THEN 'transfer_inter_az'
   WHEN regexp_like(line_item_usage_type, '^[A-Z]{2,4}[0-9]?-[A-Z]{2,4}[0-9]?-AWS-(In|Out)-Bytes') THEN CASE
     WHEN regexp_like(coalesce(line_item_operation, ''), '(?i)copy|snapshot|backup') THEN 'backup_cross_region' ELSE 'transfer_inter_region' END
   WHEN regexp_like(line_item_usage_type, '(?i)datatransfer-out-bytes') THEN 'transfer_internet'
   ELSE 'transfer_other' END
 WHEN regexp_like(line_item_usage_type, '(?i)data-api|backtrack|replicatedwrite|bluegreen|limitless|zero-?etl|activitystream|globaldb') THEN 'other_known'
 ELSE 'unmapped' END"""
STORAGE_TYPE_SQL = """CASE WHEN regexp_like(line_item_usage_type, '(?i)aurora') THEN 'aurora'
 WHEN regexp_like(line_item_usage_type, '(?i)gp2') THEN 'gp2' WHEN regexp_like(line_item_usage_type, '(?i)gp3') THEN 'gp3'
 WHEN regexp_like(line_item_usage_type, '(?i)io2') THEN 'io2' WHEN regexp_like(line_item_usage_type, '(?i)piops') THEN 'io1'
 WHEN regexp_like(line_item_usage_type, '(?i)storageusage') THEN 'magnetic' ELSE 'other' END"""

LABEL = {"compute": "Instance compute", "serverless": "Aurora Serverless ACU", "storage": "Storage", "iops": "Provisioned IOPS",
         "throughput": "Provisioned throughput", "backup": "Backup storage", "snapshot": "Snapshot storage",
         "backup_cross_region": "Cross-Region backup", "snapshot_export": "Snapshot export", "aurora_io": "Aurora I/O",
         "performance_insights": "Performance Insights", "database_insights": "Database Insights",
         "enhanced_monitoring": "Enhanced Monitoring", "proxy": "RDS Proxy", "extended_support": "Extended Support",
         "transfer_inter_az": "Inter-AZ data transfer", "transfer_inter_region": "Inter-Region data transfer",
         "transfer_internet": "Internet egress", "transfer_other": "Other data transfer", "other_known": "Other known components",
         "unmapped": "Unmapped usage"}
GROWTH_GROUP = {"compute": "Instance compute", "serverless": "Instance compute", "storage": "Storage", "iops": "IOPS",
                "throughput": "Throughput", "backup": "Backup/snapshots", "snapshot": "Backup/snapshots",
                "backup_cross_region": "Backup/snapshots", "snapshot_export": "Backup/snapshots", "aurora_io": "Aurora I/O",
                "performance_insights": "Monitoring", "database_insights": "Monitoring", "enhanced_monitoring": "Monitoring",
                "proxy": "Proxy", "extended_support": "Extended Support", "transfer_inter_az": "Data transfer",
                "transfer_inter_region": "Data transfer", "transfer_internet": "Data transfer", "transfer_other": "Data transfer"}
PERSISTENT = ("storage", "iops", "throughput", "backup")
BACKUP = ("backup", "snapshot", "backup_cross_region")
TRANSFER = ("transfer_inter_az", "transfer_inter_region", "transfer_internet")

def _usd(default):
    return (default, 0, 1000000)


def _pct(default, top=1000):
    return (default, 0, top)


def _days(default, low=1, high=60):
    return (default, low, high)


IDLE = {"max_connections": (0, 0, 100000), "max_iops": (1, 0, 1000000), "max_network_bytes_per_second": (1024, 0, 1e12)}
NONPROD = {"non_prod_words": NON_PROD_WORDS, "environment_tag_keys": ENV_KEYS}
RISK = {"max_performance_risk": (1, 0, 4)}


def _r(title, test, params=None, category="cost", kind="resource", evidence="cur"):
    return {"title": title, "test": test, "parameters": params or {}, "category": category, "kind": kind, "evidence": evidence}


RULES = {
    "rds-compute-optimizer-rightsize-instance": _r(
        "Compute Optimizer RDS rightsizing",
        "Latest Compute Optimizer export: InstanceFinding Overprovisioned, a rank-1 option with a different DB class and performance risk "
        "at most max_performance_risk; estimated savings at least $min_savings_usd per month or min_savings_pct%. FULL when joined to CUR by ARN.",
        {"min_savings_usd": _usd(25), "min_savings_pct": _pct(10, 100), **RISK}, evidence="co"),
    "rds-rightsize-low-utilization-instance": _r(
        "Low-utilization database (rightsizing investigation)",
        "Overprovisioned in Compute Optimizer, CPU maximum below max_cpu_pct%, connections maximum at most max_connections, and read+write "
        "IOPS / throughput maxima below max_io_share_pct% of provisioned capacity where provisioned values exist. Without a valid option: "
        "PARTIAL_EVIDENCE and no target class.",
        {"max_cpu_pct": _pct(30, 100), "max_connections": (50, 0, 100000), "max_io_share_pct": _pct(30, 100), **RISK}, evidence="co"),
    "rds-rightsize-high-cost-instance": _r(
        "High-cost overprovisioned database",
        "Overprovisioned, projected monthly instance cost at least $min_projected_usd, and estimated savings at least $min_savings_usd or "
        "min_savings_pct%. Ranked by savings, cost and performance risk.",
        {"min_projected_usd": _usd(500), "min_savings_usd": _usd(50), "min_savings_pct": _pct(10, 100)}, evidence="co"),
    "rds-underprovisioned-instance": _r(
        "Underprovisioned database (performance risk)",
        "InstanceFinding Underprovisioned with CPU, memory, network, IOPS, throughput or writer pressure reason codes. A risk finding: savings not applicable.",
        evidence="co"),
    "rds-idle-database": _r(
        "Idle database",
        "Compute Optimizer Idle = true (FULL), instance-hour cost on each of the latest min_days complete days and projected instance cost "
        "at least $min_projected_usd. Without the Idle field: CPU maximum below possibly_idle_max_cpu_pct% and connections at most "
        "possibly_idle_max_connections give POSSIBLY_IDLE (PARTIAL_EVIDENCE). Savings: instance-hour cost only.",
        {"min_days": _days(7), "min_projected_usd": _usd(25), "possibly_idle_max_cpu_pct": _pct(5, 100),
         "possibly_idle_max_connections": (0, 0, 100000)}, evidence="cur+co"),
    "rds-possibly-idle-low-connections": _r(
        "Possibly idle: no connections",
        "Connections maximum at most max_connections, CPU maximum below max_cpu_pct%, read and write IOPS at most max_iops and network "
        "receive/transmit at most max_network_bytes_per_second over the Compute Optimizer lookback. Missing metrics: PARTIAL_EVIDENCE.",
        {"max_cpu_pct": _pct(5, 100), **IDLE}, evidence="co"),
    "rds-idle-cost-continuing": _r(
        "Idle database still billed every hour",
        "Compute Optimizer Idle = true and instance usage in every hour of the latest continuous_days days; projected instance cost at least "
        "$min_projected_usd. Avoidable compute is reported separately from storage and backup.",
        {"continuous_days": _days(7, 1, 14), "min_projected_usd": _usd(25)}, evidence="cur+co"),
    "rds-nightly-shutdown-candidate": _r(
        "Non-production database: nightly shutdown scenario",
        "Non-production (account name or environment tag), instance usage in every hour for continuous_days days, CPU maximum below "
        "max_cpu_pct%, not Underprovisioned, projected instance cost at least $min_projected_usd. Scenario: weekday_stopped_hours per weekday "
        "and weekend_stopped_hours per weekend, On-Demand compute only. Without Compute Optimizer: PARTIAL_EVIDENCE.",
        {"continuous_days": _days(14, 1, 14), "max_cpu_pct": _pct(30, 100), "min_projected_usd": _usd(50),
         "weekday_stopped_hours": (12, 0, 24), "weekend_stopped_hours": (48, 0, 48), **NONPROD}, evidence="cur+co"),
    "rds-nonproduction-always-on": _r(
        "Non-production database running around the clock",
        "Non-production, usage in all 24 hours on at least continuous_days days, projected instance cost at least $min_projected_usd, "
        "CPU maximum below high_cpu_pct% and not Underprovisioned when Compute Optimizer data exists. Reports business-hours, out-of-hours "
        "and weekend cost (business_start_hour to business_end_hour, weekdays, UTC offset utc_offset_minutes).",
        {"continuous_days": _days(14, 1, 14), "min_projected_usd": _usd(50), "high_cpu_pct": _pct(80, 100),
         "business_start_hour": (8, 0, 23), "business_end_hour": (18, 1, 24), "utc_offset_minutes": (0, -720, 840), **NONPROD}),
    "rds-stopped-instance-storage-cost": _r(
        "Storage billed without instance hours",
        "DB instance ARN with storage, IOPS, throughput or backup cost on each of the latest min_days days and no instance-hour usage in "
        "those days; projected persistent cost at least $min_projected_usd. STOPPED_OR_NONRUNNING_SIGNAL: CUR cannot prove the state.",
        {"min_days": _days(7), "min_projected_usd": _usd(25)}),
    "rds-stopped-long-term-review": _r(
        "Long-term storage without instance hours",
        "As rds-stopped-instance-storage-cost for min_days days and projected persistent cost at least $min_projected_usd.",
        {"min_days": _days(30, 7, 60), "min_projected_usd": _usd(50)}),
    "rds-gp2-to-gp3-storage": _r(
        "gp2 storage that Compute Optimizer moves to gp3",
        "Current storage gp2, recommended gp3, storage finding not Optimized; estimated savings at least $min_savings_usd or min_savings_pct%.",
        {"min_savings_usd": _usd(10), "min_savings_pct": _pct(10, 100)}, evidence="co"),
    "rds-rightsize-allocated-storage": _r(
        "Overprovisioned allocated storage",
        "Recommended allocated storage below current, StorageFinding Overprovisioned, savings at least $min_savings_usd or min_savings_pct%. "
        "Never below consumed storage plus growth_headroom_pct%; without consumed-storage evidence: PARTIAL_EVIDENCE.",
        {"min_savings_usd": _usd(10), "min_savings_pct": _pct(10, 100), "growth_headroom_pct": _pct(20, 500)}, evidence="co"),
    "rds-rightsize-provisioned-iops": _r(
        "Overprovisioned IOPS",
        "Current provisioned IOPS above recommended, storage overprovisioning, savings at least $min_savings_usd or min_savings_pct%.",
        {"min_savings_usd": _usd(10), "min_savings_pct": _pct(10, 100)}, evidence="co"),
    "rds-rightsize-gp3-throughput": _r(
        "Overprovisioned gp3 throughput",
        "Current throughput above recommended and savings at least $min_savings_usd. Paid throughput excludes the included gp3 baseline.",
        {"min_savings_usd": _usd(10)}, evidence="co"),
    "rds-storage-overprovisioned": _r(
        "Overprovisioned storage configuration (consolidated)",
        "StorageFinding Overprovisioned with a recommendation option: one finding per database with capacity, IOPS and throughput deltas.",
        evidence="co"),
    "rds-storage-underprovisioned": _r(
        "Underprovisioned storage (performance risk)",
        "StorageFinding Underprovisioned with storage or throughput reason codes. A risk finding: savings not applicable.", evidence="co"),
    "rds-storage-autoscaling-headroom-review": _r(
        "Storage autoscaling headroom review",
        "Maximum allocated storage at least min_excess_pct% above the recommended maximum, storage utilization below "
        "max_storage_utilization_pct%, storage overprovisioned. PARTIAL_EVIDENCE: the autoscaling policy is not read.",
        {"min_excess_pct": _pct(50), "max_storage_utilization_pct": _pct(50, 100)}, evidence="co"),
    "rds-storage-cost-growth": _r(
        "Storage cost growth",
        "Per database: storage, IOPS and throughput projected at least $min_projected_usd, latest 14 days at least growth_pct% and "
        "$min_increase_usd per month above the previous 14, and every one of the latest 7 days above the previous baseline.",
        {"min_projected_usd": _usd(100), "growth_pct": _pct(10), "min_increase_usd": _usd(25)}),
    "rds-magnetic-or-legacy-storage-review": _r(
        "Magnetic, gp2 or io1 storage without a safe recommendation",
        "Magnetic, gp2 or io1 storage projected at least $min_projected_usd and no safe Compute Optimizer storage recommendation. No gp3 target is proposed.",
        {"min_projected_usd": _usd(25)}, evidence="cur+co"),
    "rds-multi-az-nonproduction-review": _r(
        "Multi-AZ in non-production (Single-AZ scenario)",
        "Multi-AZ (Compute Optimizer MultiAZDBInstance, else the CUR deployment option), non-production, projected database cost at least "
        "$min_projected_usd, billed on each of the latest continuous_days days. SCENARIO_ONLY.",
        {"min_projected_usd": _usd(100), "continuous_days": _days(30), **NONPROD}, evidence="cur+co"),
    "rds-multi-az-low-criticality-scenario": _r(
        "Multi-AZ on a low-criticality database (scenario)",
        "Multi-AZ, a criticality tag in low_criticality_values, projected cost at least $min_projected_usd. Criticality is never inferred from utilization.",
        {"min_projected_usd": _usd(100), "criticality_tag_keys": CRIT_KEYS,
         "low_criticality_values": ["low", "non-critical", "noncritical", "tier3", "tier-3"]}, evidence="cur+co"),
    "rds-single-az-production-risk": _r(
        "Single-AZ production database (availability risk)",
        "Not Multi-AZ, production (account name or environment tag), and projected cost at least $min_projected_usd or a criticality tag in "
        "high_criticality_values. Aurora is excluded (availability comes from cluster readers). Savings: none.",
        {"min_projected_usd": _usd(100), "prod_words": PROD_WORDS, "environment_tag_keys": ENV_KEYS, "criticality_tag_keys": CRIT_KEYS,
         "high_criticality_values": ["high", "critical", "tier1", "tier-1"]}, category="governance", kind="governance", evidence="cur+co"),
    "rds-read-replica-low-utilization-signal": _r(
        "Low-utilization read replica (signal)",
        "Identifier contains one of replica_name_words, billed every hour of the latest 7 days, CPU maximum below max_cpu_pct%, connections, "
        "network and read IOPS negligible, projected cost at least $min_projected_usd. PARTIAL_EVIDENCE: replica role is not proven.",
        {"max_cpu_pct": _pct(10, 100), **IDLE, "min_projected_usd": _usd(50),
         "replica_name_words": ["replica", "read-replica", "readreplica", "reader"]}, evidence="cur+co"),
    "rds-cluster-reader-low-utilization": _r(
        "Low-utilization Aurora reader",
        "Compute Optimizer ClusterWriter = false, CPU maximum below max_cpu_pct%, connections, network and read IOPS negligible, "
        "projected cost at least $min_projected_usd. The last reader is flagged for availability review.",
        {"max_cpu_pct": _pct(10, 100), **IDLE, "min_projected_usd": _usd(50)}, evidence="co"),
    "rds-cluster-reader-fleet-review": _r(
        "Aurora reader fleet review (scenario)",
        "At least min_readers readers in a cluster, each billed every hour of the latest 7 days with CPU maximum below max_cpu_pct%, "
        "combined projected reader cost at least $min_projected_usd. Scenario: remove one reader at a time.",
        {"min_readers": (2, 2, 15), "max_cpu_pct": _pct(30, 100), "min_projected_usd": _usd(200)}, evidence="cur+co"),
    "rds-aurora-io-cost-high": _r(
        "High Aurora I/O cost",
        "Per cluster: Aurora I/O projected at least $min_projected_usd, and I/O at least min_io_share_pct% of the account and Region Aurora "
        "cost or 7-day growth at least growth_pct% and $min_increase_usd. Evaluate I/O-Optimized; no conversion recommended.",
        {"min_projected_usd": _usd(100), "min_io_share_pct": _pct(25, 100), "growth_pct": _pct(20), "min_increase_usd": _usd(25)}),
    "rds-aurora-standard-vs-io-optimized": _r(
        "Aurora Standard vs I/O-Optimized (scenario)",
        "Aurora Standard cluster whose Compute Optimizer I/O-Optimized option (cluster instance, storage and I/O estimates) is at least "
        "$min_savings_usd and min_savings_pct% cheaper, with at least min_days days of CUR cost. SCENARIO_ONLY.",
        {"min_days": _days(30, 30, 60), "min_savings_usd": _usd(50), "min_savings_pct": _pct(10, 100)}, evidence="cur+co"),
    "rds-aurora-io-optimized-vs-standard": _r(
        "Aurora I/O-Optimized vs Standard (scenario)",
        "Aurora I/O-Optimized cluster whose Compute Optimizer Standard option, including expected I/O, is at least $min_savings_usd and "
        "min_savings_pct% cheaper, with at least min_days days of CUR cost. SCENARIO_ONLY.",
        {"min_days": _days(30, 30, 60), "min_savings_usd": _usd(50), "min_savings_pct": _pct(10, 100)}, evidence="cur+co"),
    "rds-aurora-serverless-capacity-cost-growth": _r(
        "Aurora Serverless ACU cost growth",
        "ACU projected at least $min_projected_usd, and 7-day growth at least growth_pct% and $min_increase_usd or ACU usage in every hour "
        "for continuous_days days. Configured minimum and maximum ACU are not visible in CUR.",
        {"min_projected_usd": _usd(100), "growth_pct": _pct(20), "min_increase_usd": _usd(25), "continuous_days": _days(14, 1, 14)}),
    "rds-aurora-serverless-always-on-review": _r(
        "Non-production Aurora Serverless always on",
        "Non-production, ACU usage in all 24 hours on continuous_days days, projected at least $min_projected_usd, hourly ACU variation "
        "(standard deviation / mean) at most max_variation_pct%. PARTIAL_EVIDENCE.",
        {"continuous_days": _days(14, 1, 14), "min_projected_usd": _usd(50), "max_variation_pct": _pct(25), **NONPROD}),
    "rds-backup-storage-high-cost": _r(
        "High backup and snapshot cost",
        "Per account and Region: backup and snapshot storage projected at least $min_projected_usd, and 14-day growth at least growth_pct% "
        "or at least min_share_pct% of total RDS cost. Retention settings are not visible in CUR.",
        {"min_projected_usd": _usd(100), "growth_pct": _pct(10), "min_share_pct": _pct(20, 100)}),
    "rds-backup-storage-cost-growth": _r(
        "Backup storage cost growth",
        "Per account and Region: latest 14 days at least growth_pct% and $min_increase_usd per month above the previous 14, without returning to the baseline.",
        {"growth_pct": _pct(10), "min_increase_usd": _usd(25)}),
    "rds-aged-manual-snapshot-investigation": _r(
        "Manual snapshot billed for a long time",
        "Manual snapshot ARN billed every month for at least min_age_days days of billing history and still at least $min_projected_usd "
        "per month. AGE_IN_BILLING_DATA: not a statement that it is safe to delete.",
        {"min_age_days": (180, 30, 3650), "min_projected_usd": _usd(5)}),
    "rds-orphaned-snapshot-signal": _r(
        "Snapshot without a visible source database",
        "Snapshot billed for at least min_age_days days, at least $min_projected_usd per month, and no database billed in the last 30 days "
        "whose identifier matches. PARTIAL_EVIDENCE: absence in CUR does not prove the snapshot is orphaned.",
        {"min_age_days": (90, 30, 3650), "min_projected_usd": _usd(10)}),
    "rds-cross-region-backup-cost": _r(
        "Cross-Region backup cost",
        "Per account, source and destination Region: projected at least $min_projected_usd, and 7-day growth at least growth_pct% and "
        "$min_increase_usd or cost on each of the latest continuous_days days. Storage and transfer reported separately.",
        {"min_projected_usd": _usd(50), "growth_pct": _pct(20), "min_increase_usd": _usd(20), "continuous_days": _days(30)}),
    "rds-snapshot-export-cost": _r(
        "Snapshot export cost",
        "Per account and Region: export cost projected at least $min_projected_usd, and 7-day growth at least growth_pct% or exports on at "
        "least min_export_days of the latest 30 days. INVESTIGATE.",
        {"min_projected_usd": _usd(25), "growth_pct": _pct(20), "min_export_days": _days(4, 1, 30)}),
    "rds-on-demand-commitment-candidate": _r(
        "Stable On-Demand database usage (commitment scenario)",
        "On-Demand instance usage active at least min_active_hours_pct% of hours for 60 days and within max_change_pct% between the two latest "
        "30-day periods, grouped by engine, Region, family and deployment; at least $min_projected_usd per month. Pricing is not modelled.",
        {"min_projected_usd": _usd(100), "min_active_hours_pct": _pct(80, 100), "max_change_pct": _pct(25, 100)}, kind="commitment"),
    "rds-reservation-coverage-below-80": _r(
        "Reservation coverage below target",
        "Per engine, Region, family and deployment: reserved normalized usage below target_coverage_pct% of eligible usage, eligible "
        "On-Demand cost at least $min_projected_usd per month, usage on each of the latest continuous_days days.",
        {"target_coverage_pct": _pct(80, 100), "min_projected_usd": _usd(100), "continuous_days": _days(30)}, kind="commitment"),
    "rds-reservation-utilization-below-80": _r(
        "Reservation utilization below target",
        "Latest complete billing period: reservation utilization below min_utilization_pct% and unused cost at least $min_unused_usd. "
        "Without reserved quantities: PARTIAL_EVIDENCE.",
        {"min_utilization_pct": _pct(80, 100), "min_unused_usd": _usd(25)}, kind="commitment"),
    "rds-reservation-expiration-risk": _r(
        "Reservation expiring",
        "Reservation end within horizon_days days (30/60/90 buckets), covered usage within max_change_pct% week over week, and On-Demand "
        "equivalent minus effective cost at least $min_increase_usd per month. No end date in CUR: not evaluated.",
        {"horizon_days": (90, 1, 365), "min_increase_usd": _usd(100), "max_change_pct": _pct(20, 100)}, kind="commitment"),
    "rds-extended-support-cost": _r(
        "Extended Support charges",
        "Any Extended Support charge with projected cost at least $min_projected_usd. Plan an engine upgrade after compatibility testing.",
        {"min_projected_usd": _usd(25)}),
    "rds-extended-support-cost-growth": _r(
        "Extended Support cost growth",
        "Per account and Region: projected annual Extended Support above $min_annual_usd, and 7-day growth at least growth_pct% and "
        "$min_increase_usd or new databases starting to incur it. COST_AND_TECHNICAL_DEBT.",
        {"growth_pct": _pct(20), "min_increase_usd": _usd(10), "min_annual_usd": _usd(1000)}),
    "rds-performance-insights-cost": _r(
        "Paid Performance Insights",
        "Projected at least $min_projected_usd, and 7-day growth at least growth_pct% and $min_increase_usd or non-production billed on each "
        "of the latest continuous_days days. Compute Optimizer can depend on Performance Insights.",
        {"min_projected_usd": _usd(50), "growth_pct": _pct(20), "min_increase_usd": _usd(10), "continuous_days": _days(30), **NONPROD}),
    "rds-database-insights-advanced-cost": _r(
        "Database Insights (advanced) cost",
        "Per account and Region: projected at least $min_projected_usd, and 7-day growth at least growth_pct% and $min_increase_usd or "
        "non-production at least non_prod_share_pct% of all Database Insights cost. vCPU-hours and ACU-hours reported separately.",
        {"min_projected_usd": _usd(100), "growth_pct": _pct(20), "min_increase_usd": _usd(20), "non_prod_share_pct": _pct(25, 100), **NONPROD}),
    "rds-enhanced-monitoring-cost": _r(
        "Enhanced Monitoring log cost",
        "Per account and Region: RDSOSMetrics log group cost projected at least $min_projected_usd, and 7-day growth at least growth_pct% or "
        "non-production at least non_prod_share_pct% of the total. PARTIAL_EVIDENCE: the monitoring interval is not visible.",
        {"min_projected_usd": _usd(50), "growth_pct": _pct(20), "non_prod_share_pct": _pct(25, 100), **NONPROD}),
    "rds-proxy-low-utilization": _r(
        "RDS Proxy with little database usage",
        "Proxy charges on each of the latest continuous_days days, account and Region database compute at most $max_database_compute_usd per "
        "month, proxy projected at least $min_projected_usd. PARTIAL_EVIDENCE: connections are not visible.",
        {"continuous_days": _days(30), "max_database_compute_usd": _usd(25), "min_projected_usd": _usd(25)}),
    "rds-proxy-high-cost": _r(
        "High RDS Proxy cost",
        "Projected at least $min_projected_usd, and 7-day growth at least growth_pct% and $min_increase_usd or at least min_compute_share_pct% "
        "of the account and Region RDS compute cost.",
        {"min_projected_usd": _usd(100), "growth_pct": _pct(20), "min_increase_usd": _usd(20), "min_compute_share_pct": _pct(20)}),
    "rds-data-transfer-high-cost": _r(
        "High RDS data transfer",
        "Per resource and transfer category: projected at least $min_projected_usd, and 7-day growth at least growth_pct% and $min_increase_usd "
        "or transfer at least min_share_pct% of the account and Region RDS cost. The traffic cause is not assumed.",
        {"min_projected_usd": _usd(100), "growth_pct": _pct(20), "min_increase_usd": _usd(20), "min_share_pct": _pct(10, 100)}),
    "rds-cross-region-replica-cost": _r(
        "Cross-Region replication cost",
        "Per account and Region pair: inter-Region transfer on each of the latest continuous_days days, 7-day transfer growth at least "
        "growth_pct%, transfer plus destination-Region instance cost at least $min_projected_usd. ARCHITECTURE_REVIEW.",
        {"min_projected_usd": _usd(250), "continuous_days": _days(30), "growth_pct": _pct(20)}),
    "rds-license-included-high-cost": _r(
        "High license-included database cost",
        "License-included engine group (engine, edition, class, deployment) projected at least $min_projected_usd, and 7-day growth at least "
        "growth_pct% and $min_increase_usd or a lower-cost Compute Optimizer option. CUR does not split the license portion.",
        {"min_projected_usd": _usd(1000), "growth_pct": _pct(20), "min_increase_usd": _usd(100)}, evidence="cur+co"),
    "rds-graviton-recommendation": _r(
        "Graviton DB class recommendation",
        "Compute Optimizer rank-1 option is a Graviton class (current is not), performance risk at most max_performance_risk, savings at "
        "least $min_savings_usd or min_savings_pct%. Extension, driver and workload testing required.",
        {"min_savings_usd": _usd(25), "min_savings_pct": _pct(10, 100), **RISK}, evidence="co"),
    "rds-previous-generation-instance": _r(
        "Previous-generation DB class",
        "Previous generation (CUR current_generation = No or the Compute Optimizer new-generation reason code) with a different Compute "
        "Optimizer option, performance risk at most max_performance_risk and savings at least $min_savings_usd or min_savings_pct%.",
        {"min_savings_usd": _usd(25), "min_savings_pct": _pct(10, 100), **RISK}, evidence="cur+co"),
    "rds-cost-growth": _r(
        "RDS cost growth",
        "Per account and Region: projected at least $min_projected_usd, latest 7 days at least growth_pct% and $min_increase_usd above the "
        "previous 7, broken into components.",
        {"min_projected_usd": _usd(250), "growth_pct": _pct(20), "min_increase_usd": _usd(50)}),
    "rds-hourly-cost-spike": _r(
        "Hourly RDS cost spike",
        "Per account, Region and component: at least min_consecutive_hours consecutive hours in the latest 7 days at least baseline_multiple "
        "times the same hour's 28-day average and at least $min_excess_usd per hour above it.",
        {"baseline_multiple": (2, 1, 100), "min_excess_usd": _usd(10), "min_consecutive_hours": (3, 1, 168)}),
    "rds-new-resource-cost": _r(
        "New RDS cost driver",
        "Resource first billed within the latest new_within_days days and not in the preceding history_days days, with at least min_hours "
        "hours of usage and a projected cost of at least $min_projected_usd. NEW_COST_DRIVER: not waste.",
        {"new_within_days": _days(14), "history_days": (90, 30, 330), "min_hours": (24, 1, 1440), "min_projected_usd": _usd(100)}),
    "rds-cost-allocation-gap": _r(
        "RDS cost without allocation tags",
        "Organization-wide: cost missing an owner, application, environment, business-unit or cost-center tag projected at least "
        "$min_projected_usd or at least min_share_pct% of RDS cost; reported by account, Region, engine and resource.",
        {"min_projected_usd": _usd(100), "min_share_pct": _pct(20, 100), "owner_tag_keys": ["owner", "technical-owner", "contact"],
         "application_tag_keys": ["application", "app", "app-name", "application-name"], "environment_tag_keys": ENV_KEYS,
         "business_unit_tag_keys": ["business-unit", "business-area", "bu"], "cost_center_tag_keys": ["cost-center", "costcenter", "cost-centre"]},
        category="governance", kind="governance"),
    "rds-resource-id-coverage-gap": _r(
        "RDS resource ID coverage gap",
        "Per account and Region: projected at least $min_projected_usd and less than min_coverage_pct% of 7-day cost has a resource ID.",
        {"min_projected_usd": _usd(100), "min_coverage_pct": _pct(80, 100)}, category="governance", kind="governance"),
    "rds-compute-optimizer-coverage-gap": _r(
        "Compute Optimizer RDS coverage gap",
        "Billed DB instances in CUR (latest 7 days) compared with the latest Compute Optimizer export: resource or cost-weighted coverage "
        "below min_coverage_pct%. Missing recommendations are not 'fully optimized'.",
        {"min_coverage_pct": _pct(80, 100)}, category="governance", kind="governance", evidence="cur+co"),
    "rds-stale-compute-optimizer-export": _r(
        "Stale Compute Optimizer RDS export",
        "Latest export for an account and Region older than max_age_days days, or billed databases first seen after the export. Rows from "
        "a stale export are not used by the other rules.",
        {"max_age_days": _days(7, 1, 90)}, category="governance", kind="governance", evidence="cur+co"),
    "rds-unmapped-usage-type": _r(
        "Unmapped RDS usage type",
        "RDS billing label not mapped to a known component, projected at least $min_projected_usd or at least min_share_pct% of RDS cost.",
        {"min_projected_usd": _usd(10), "min_share_pct": _pct(1, 100)}, category="governance", kind="governance"),
    "rds-top-cost-driver": _r(
        "Top RDS cost driver",
        "Resource and component at least min_share_pct% of total RDS cost, or projected at least $min_projected_usd, or above the "
        "percentile-th percentile of all RDS resource components.",
        {"min_share_pct": _pct(20, 100), "min_projected_usd": _usd(1000), "percentile": (95, 50, 100)}),
}

NOT_EVALUATED = {
    "rds-license-optimization-scenario": ("Not evaluated: licensing terms, edition compatibility and licence entitlements are not "
                                          "connected, and the rule forbids recommending licensing changes from CUR alone."),
    "rds-aurora-serverless-vs-provisioned-scenario": ("Not evaluated: engine-, Region- and class-specific prices for comparable provisioned "
                                                      "Aurora instances are not connected, so no provisioned cost can be modelled."),
}
# Older catalogue rules replaced by these rules, and the rule that replaces each.
SUPERSEDES = {
    "rds-aurora-io-optimized": "rds-aurora-io-cost-high and rds-aurora-standard-vs-io-optimized",
    "rds-nightly-shutdown": "rds-nightly-shutdown-candidate",
    "rds-single-az-dev": "rds-multi-az-nonproduction-review",
    "rds-storage-autoscaling-gp3": "rds-gp2-to-gp3-storage and rds-magnetic-or-legacy-storage-review",
    "rds-aged-manual-snapshots": "rds-aged-manual-snapshot-investigation",
    "rds-read-replicas": "rds-read-replica-low-utilization-signal",
    "rds-disable-multi-az": "rds-multi-az-nonproduction-review and rds-multi-az-low-criticality-scenario",
    "rds-rightsize": "rds-compute-optimizer-rightsize-instance",
    "rds-remove-unused": "rds-idle-database",
    "rds-aurora-serverless": "rds-aurora-serverless-capacity-cost-growth and rds-aurora-serverless-always-on-review",
}
CO_SAVINGS = "Compute Optimizer estimate (after discounts when exported), else its current minus recommended price."
SAVINGS = {
    **dict.fromkeys(("rds-compute-optimizer-rightsize-instance", "rds-rightsize-low-utilization-instance", "rds-rightsize-high-cost-instance",
                     "rds-graviton-recommendation", "rds-previous-generation-instance"), CO_SAVINGS),
    **dict.fromkeys(("rds-gp2-to-gp3-storage", "rds-rightsize-allocated-storage", "rds-rightsize-provisioned-iops",
                     "rds-rightsize-gp3-throughput", "rds-storage-overprovisioned"), "Compute Optimizer storage estimate (after discounts when exported)."),
    **dict.fromkeys(("rds-idle-database", "rds-idle-cost-continuing"),
                    "Recurring instance-hour cost from CUR (latest 7 days × 30/7); storage, backup and provisioned IOPS excluded."),
    **dict.fromkeys(("rds-nightly-shutdown-candidate", "rds-nonproduction-always-on", "rds-multi-az-nonproduction-review",
                     "rds-multi-az-low-criticality-scenario", "rds-cluster-reader-fleet-review", "rds-aurora-standard-vs-io-optimized",
                     "rds-aurora-io-optimized-vs-standard"), "Scenario only: modelled savings are shown in the finding and never added to totals."),
    **dict.fromkeys(("rds-underprovisioned-instance", "rds-storage-underprovisioned", "rds-single-az-production-risk"),
                    "Not applicable: a risk finding (savings are zero)."),
}
DEFAULT_SAVINGS = "Not calculable from billing data alone: the finding shows cost behaviour to review."


# ---------------------------------------------------------------------------------------------- evidence queries
def _keys(words):
    """CUR 2.0 tag columns: user_ + the tag key with hyphens as underscores. Words are validated lower-case [a-z0-9-]."""
    return [f"user_{w.replace('-', '_')}" for w in words if re.fullmatch(r"[a-z0-9][a-z0-9-]{0,30}", w)]


def _tag_value(keys, tags):
    if not tags or not keys:
        return "''"
    return "lower(coalesce(" + ", ".join(f"nullif(trim(element_at(resource_tags, '{k}')), '')" for k in keys) + ", ''))"


def _has_tag(keys, tags):
    return "0" if not tags or not keys else f"CASE WHEN {_tag_value(keys, tags)} <> '' THEN 1 ELSE 0 END"


def env_keys(p):
    """Union of the environment tag keys configured on the rules that classify environments."""
    out = []
    for rid, spec in RULES.items():
        if "environment_tag_keys" in spec["parameters"]:
            out += [w for w in p(rid, "environment_tag_keys") if w not in out]
    return out


ALLOCATION = ("owner", "application", "environment", "business_unit", "cost_center")


def _raw(table, where, p, tags):
    """Row-level RDS billing with the normalized component, effective cost and the attributes the rules use."""
    offset = int(p("rds-nonproduction-always-on", "utc_offset_minutes"))
    crit = _keys(p("rds-multi-az-low-criticality-scenario", "criticality_tag_keys")
                 + [w for w in p("rds-single-az-production-risk", "criticality_tag_keys")])
    flags = {name: _has_tag(_keys(p("rds-cost-allocation-gap", name + "_tag_keys")), tags) for name in ALLOCATION}
    effective = ("CASE line_item_line_item_type WHEN 'DiscountedUsage' THEN coalesce(reservation_effective_cost, 0) "
                 "WHEN 'SavingsPlanCoveredUsage' THEN coalesce(savings_plan_savings_plan_effective_cost, 0) ELSE line_item_unblended_cost END")
    return (
        f"raw AS (SELECT line_item_usage_account_id AS account_id, coalesce(product_region_code, '') AS region, "
        f"CASE WHEN regexp_like(coalesce(line_item_resource_id, ''), ':(cluster-)?snapshot:') THEN '#snapshots' "
        f"ELSE coalesce(nullif(trim(line_item_resource_id), ''), '') END AS resource, {COMPONENT_SQL} AS component, "
        f"{STORAGE_TYPE_SQL} AS stype, coalesce(nullif(product_to_region_code, ''), '?') AS to_region, "
        f"CASE WHEN regexp_like(line_item_usage_type, '(?i)acu') THEN 'acu' ELSE 'vcpu' END AS insight, "
        f"concat_ws(' | ', line_item_product_code, coalesce(product_product_family, ''), coalesce(line_item_usage_type, ''), "
        f"coalesce(line_item_operation, ''), coalesce(pricing_unit, '')) AS label, "
        f"date(line_item_usage_start_date) AS day, line_item_usage_start_date AS ts, "
        f"date_add('minute', {offset}, line_item_usage_start_date) AS lts, {effective} AS cost, "
        f"coalesce(line_item_usage_amount, 0) AS usage, line_item_line_item_type AS lt, coalesce(pricing_public_on_demand_cost, 0) AS od_equiv, "
        f"coalesce(try_cast(element_at(product, 'normalization_size_factor') AS DOUBLE), 1) AS nf, "
        f"coalesce(element_at(product, 'database_engine'), '') AS engine, coalesce(element_at(product, 'engine_major_version'), '') AS major, "
        f"coalesce(product_instance_type, '') AS cls, coalesce(element_at(product, 'instance_type_family'), '') AS family, "
        f"coalesce(element_at(product, 'deployment_option'), '') AS deployment, coalesce(element_at(product, 'license_model'), '') AS license, "
        f"coalesce(element_at(product, 'database_edition'), '') AS edition, coalesce(element_at(product, 'current_generation'), '') AS generation, "
        f"{_tag_value(_keys(env_keys(p)), tags)} AS env, {_tag_value(crit, tags)} AS crit, "
        + ", ".join(f"{expr} AS tag_{name}" for name, expr in flags.items()) +
        f" FROM {table} WHERE {where} AND {PRODUCT_SQL} AND line_item_line_item_type IN {USAGE_TYPES})"
    )


def resources_sql(table, where, through, literal, max_rows, p, tags):
    """Per account, Region, resource, component and sub-key (storage type, destination Region, insight type or unmapped label)."""
    d = lambda n: "DATE " + literal((through - timedelta(days=n)).isoformat())
    start, end = int(p("rds-nonproduction-always-on", "business_start_hour")), int(p("rds-nonproduction-always-on", "business_end_hour"))
    win = lambda cond, expr: f"sum(CASE WHEN {cond} THEN {expr} ELSE 0 END)"
    l7, p7, l14, p14, l30, l60, b28 = (f"day >= {d(6)}", f"day >= {d(13)} AND day < {d(6)}", f"day >= {d(13)}",
                                       f"day >= {d(27)} AND day < {d(13)}", f"day >= {d(29)}", f"day >= {d(59)} AND day < {d(29)}",
                                       f"day >= {d(34)} AND day < {d(6)}")
    tagged = ", ".join(f"CAST({win(l7, f'tag_{n}')} AS VARCHAR) AS t_{n}" for n in ALLOCATION)
    every = " AND ".join(f"tag_{n} = 1" for n in ALLOCATION)
    return (
        "WITH " + _raw(table, where, p, tags) + ", "
        "keyed AS (SELECT *, CASE WHEN component IN ('storage', 'iops', 'throughput') THEN stype "
        "WHEN component IN ('transfer_inter_region', 'backup_cross_region') THEN to_region WHEN component = 'database_insights' THEN insight "
        "WHEN component = 'unmapped' THEN label ELSE '' END AS sub FROM raw), "
        "daily AS (SELECT account_id, region, resource, component, sub, day, sum(cost) AS cost, sum(usage) AS usage, "
        "count(DISTINCT CASE WHEN usage > 0 OR cost <> 0 THEN hour(ts) END) AS hours, "
        "sum(CASE WHEN lt = 'Usage' THEN cost ELSE 0 END) AS od_cost, sum(CASE WHEN lt = 'Usage' THEN usage ELSE 0 END) AS od_usage, "
        "sum(CASE WHEN lt <> 'Usage' THEN usage ELSE 0 END) AS cov_usage, sum(CASE WHEN lt <> 'Usage' THEN od_equiv ELSE 0 END) AS cov_od, "
        "sum(CASE WHEN lt <> 'Usage' THEN cost ELSE 0 END) AS cov_eff, sum(usage * nf) AS nu, sum(CASE WHEN lt <> 'Usage' THEN usage * nf ELSE 0 END) AS cov_nu, "
        f"sum(CASE WHEN day_of_week(lts) <= 5 AND hour(lts) >= {start} AND hour(lts) < {end} THEN cost ELSE 0 END) AS bh, "
        "sum(CASE WHEN day_of_week(lts) >= 6 THEN cost ELSE 0 END) AS we, "
        + ", ".join(f"sum(CASE WHEN tag_{n} = 1 THEN cost ELSE 0 END) AS tag_{n}" for n in ALLOCATION) +
        f", sum(CASE WHEN {every} THEN cost ELSE 0 END) AS tag_all, "
        "max(engine) AS engine, max(major) AS major, max(cls) AS cls, max(family) AS family, max(deployment) AS deployment, "
        "max(license) AS license, max(edition) AS edition, max(generation) AS generation, max(env) AS env, max(crit) AS crit "
        "FROM keyed GROUP BY 1, 2, 3, 4, 5, 6) "
        "SELECT account_id, region, resource, component, sub, max(engine) AS engine, max(major) AS major, max(cls) AS cls, "
        "max(family) AS family, max(deployment) AS deployment, max(license) AS license, max(edition) AS edition, "
        "max(generation) AS generation, max(env) AS env, max(crit) AS crit, "
        + ", ".join(f"CAST({win(c, 'cost')} AS VARCHAR) AS {n}" for n, c in
                    (("c7", l7), ("p7", p7), ("c14", l14), ("p14", p14), ("c30", f"day >= {d(29)}"), ("c30b", l60), ("b28", b28))) + ", "
        + ", ".join(f"count_if({c} AND (usage > 0 OR cost <> 0)) AS {n}" for n, c in
                    (("d7", l7), ("d14", l14), ("d30", l30), ("d60", f"day >= {d(59)}"))) + ", "
        f"count_if({l7} AND hours >= 24) AS full7, count_if({l14} AND hours >= 24) AS full14, {win(l7, 'hours')} AS h7, {win(l14, 'hours')} AS h14, {win(f'day >= {d(59)}', 'hours')} AS h60, "
        + ", ".join(f"CAST({win(c, 'usage')} AS VARCHAR) AS {n}" for n, c in (("u7", l7), ("u14", l14), ("pu14", p14))) + ", "
        f"CAST(min(CASE WHEN {l7} THEN cost END) AS VARCHAR) AS min7, "
        f"CAST({win(l14, 'bh')} AS VARCHAR) AS bh14, CAST({win(l14, 'we')} AS VARCHAR) AS we14, "
        f"CAST({win(l30, 'od_cost')} AS VARCHAR) AS od30, CAST({win(l60, 'od_cost')} AS VARCHAR) AS od30b, "
        f"CAST({win(l30, 'od_usage')} AS VARCHAR) AS od30u, CAST({win(l30, 'cov_usage')} AS VARCHAR) AS cov30u, "
        f"CAST({win(l30, 'cov_od')} AS VARCHAR) AS cov30od, CAST({win(l30, 'cov_eff')} AS VARCHAR) AS cov30eff, "
        f"CAST({win(l30, 'nu')} AS VARCHAR) AS nu30, CAST({win(l30, 'cov_nu')} AS VARCHAR) AS covnu30, "
        + tagged + ", "
        f"CAST({win(l7, 'tag_all')} AS VARCHAR) AS t_all, "
        "CAST(min(day) AS VARCHAR) AS first_day, CAST(max(CASE WHEN usage > 0 OR cost <> 0 THEN day END) AS VARCHAR) AS last_day "
        f"FROM daily GROUP BY 1, 2, 3, 4, 5 ORDER BY sum(cost) DESC LIMIT {int(max_rows)}"
    )


def hourly_sql(table, where, through, literal, max_rows, p, tags):
    """Hours in the latest 7 days that exceed the same hour's 28-day average, and hourly ACU statistics for Serverless."""
    d = lambda n: "DATE " + literal((through - timedelta(days=n)).isoformat())
    mult, excess = float(p("rds-hourly-cost-spike", "baseline_multiple")), float(p("rds-hourly-cost-spike", "min_excess_usd"))
    return (
        "WITH " + _raw(table, where, p, tags) + ", "
        "h AS (SELECT account_id, region, component, date_trunc('hour', ts) AS hr, sum(cost) AS cost FROM raw GROUP BY 1, 2, 3, 4), "
        f"b AS (SELECT account_id, region, component, hour(hr) AS hod, sum(cost) / 28 AS base FROM h "
        f"WHERE date(hr) >= {d(34)} AND date(hr) < {d(6)} GROUP BY 1, 2, 3, 4), "
        f"s AS (SELECT account_id, region, resource, date_trunc('hour', ts) AS hr, sum(usage) AS acu FROM raw "
        f"WHERE component = 'serverless' AND day >= {d(13)} GROUP BY 1, 2, 3, 4), "
        "st AS (SELECT account_id, region, resource, count(*) AS n, avg(acu) AS mean, max(acu) AS peak, "
        "approx_percentile(acu, 0.95) AS p95, stddev_samp(acu) AS sd FROM s GROUP BY 1, 2, 3) "
        "SELECT 'spike' AS kind, h.account_id, h.region, h.component AS k, CAST(h.hr AS VARCHAR) AS hr, CAST(h.cost AS VARCHAR) AS v1, "
        "CAST(coalesce(b.base, 0) AS VARCHAR) AS v2, CAST(NULL AS VARCHAR) AS v3, CAST(NULL AS VARCHAR) AS v4, CAST(NULL AS VARCHAR) AS v5 "
        "FROM h LEFT JOIN b ON h.account_id = b.account_id AND h.region = b.region AND h.component = b.component AND hour(h.hr) = b.hod "
        f"WHERE date(h.hr) >= {d(6)} AND h.cost >= {mult!r} * coalesce(b.base, 0) AND h.cost - coalesce(b.base, 0) >= {excess!r} "
        "UNION ALL SELECT 'acu', account_id, region, resource, CAST(NULL AS VARCHAR), CAST(mean AS VARCHAR), CAST(peak AS VARCHAR), "
        f"CAST(p95 AS VARCHAR), CAST(sd AS VARCHAR), CAST(n AS VARCHAR) FROM st LIMIT {int(max_rows)}"
    )


def reservations_sql(table, where, through, literal, max_rows):
    """Reservation fee rows (utilization, end date) and the usage each reservation covered."""
    d = lambda n: "DATE " + literal((through - timedelta(days=n)).isoformat())
    num = lambda c: f"try_cast(CAST({c} AS VARCHAR) AS DOUBLE)"
    return (
        f"WITH rif AS (SELECT line_item_usage_account_id AS account_id, coalesce(product_region_code, '') AS region, "
        f"reservation_reservation_a_r_n AS arn, billing_period AS bp, max(line_item_usage_type) AS usage_type, "
        f"max(CAST(reservation_end_time AS VARCHAR)) AS end_time, sum({num('reservation_total_reserved_units')}) AS units, "
        f"sum({num('reservation_unused_quantity')}) AS unused, "
        f"sum(coalesce({num('reservation_unused_recurring_fee')}, 0) + coalesce({num('reservation_unused_amortized_upfront_fee_for_billing_period')}, 0)) AS unused_cost, "
        f"sum(line_item_unblended_cost) AS fee_usd FROM {table} WHERE {where} AND line_item_product_code = 'AmazonRDS' "
        f"AND line_item_line_item_type = 'RIFee' GROUP BY 1, 2, 3, 4), "
        f"used AS (SELECT reservation_reservation_a_r_n AS arn, "
        f"sum(CASE WHEN date(line_item_usage_start_date) >= {d(29)} THEN coalesce(pricing_public_on_demand_cost, 0) ELSE 0 END) AS od30, "
        f"sum(CASE WHEN date(line_item_usage_start_date) >= {d(29)} THEN coalesce(reservation_effective_cost, 0) ELSE 0 END) AS eff30, "
        f"sum(CASE WHEN date(line_item_usage_start_date) >= {d(6)} THEN line_item_usage_amount ELSE 0 END) AS u7, "
        f"sum(CASE WHEN date(line_item_usage_start_date) >= {d(13)} AND date(line_item_usage_start_date) < {d(6)} THEN line_item_usage_amount ELSE 0 END) AS p7, "
        f"max(coalesce(element_at(product, 'database_engine'), '')) AS engine, max(coalesce(product_instance_type, '')) AS cls "
        f"FROM {table} WHERE {where} AND line_item_product_code = 'AmazonRDS' AND line_item_line_item_type = 'DiscountedUsage' GROUP BY 1) "
        "SELECT rif.account_id, rif.region, rif.arn, rif.bp, rif.usage_type, rif.end_time, CAST(rif.units AS VARCHAR) AS units, "
        "CAST(rif.unused AS VARCHAR) AS unused, CAST(rif.unused_cost AS VARCHAR) AS unused_cost, CAST(rif.fee_usd AS VARCHAR) AS fee, "
        "CAST(used.od30 AS VARCHAR) AS od30, CAST(used.eff30 AS VARCHAR) AS eff30, CAST(used.u7 AS VARCHAR) AS u7, "
        "CAST(used.p7 AS VARCHAR) AS p7, used.engine, used.cls FROM rif LEFT JOIN used ON rif.arn = used.arn "
        f"ORDER BY rif.fee_usd DESC LIMIT {int(max_rows)}"
    )


def history_sql(table, through, history_from, accounts_sql, literal, max_rows):
    """Per resource over the billing history: first and last billed day, months billed and recent cost (snapshots and the catalogue)."""
    d = lambda n: "DATE " + literal((through - timedelta(days=n)).isoformat())
    day = "date(line_item_usage_start_date)"
    return (
        f"SELECT line_item_usage_account_id AS account_id, coalesce(product_region_code, '') AS region, line_item_resource_id AS resource, "
        f"CASE WHEN regexp_like(line_item_usage_type, '(?i)extendedsupport') THEN 'extended_support' ELSE 'all' END AS part, "
        f"CAST(min({day}) AS VARCHAR) AS first_day, CAST(max({day}) AS VARCHAR) AS last_day, count(DISTINCT billing_period) AS periods, "
        f"min(billing_period) AS first_period, CAST(sum(CASE WHEN {day} >= {d(29)} THEN line_item_unblended_cost ELSE 0 END) AS VARCHAR) AS cost30, "
        f"CAST(sum(CASE WHEN {day} >= {d(6)} THEN line_item_unblended_cost ELSE 0 END) AS VARCHAR) AS cost7 "
        f"FROM {table} WHERE billing_period >= {literal(history_from)} AND billing_period <= {literal(through.isoformat()[:7])} "
        f"AND line_item_usage_account_id IN ({accounts_sql}) AND line_item_product_code = 'AmazonRDS' "
        f"AND line_item_line_item_type IN {USAGE_TYPES} AND nullif(trim(line_item_resource_id), '') IS NOT NULL AND {day} <= {d(0)} "
        f"GROUP BY 1, 2, 3, 4 ORDER BY sum(line_item_unblended_cost) DESC LIMIT {int(max_rows)}"
    )


CO_FIELDS = {
    "arn": "resourcearn", "engine": "engine", "version": "engineversion", "idle": "idle", "multiaz": "multiazdbinstance",
    "cls": "currentdbinstanceclass", "stype": "currentstorageconfigurationstoragetype",
    "alloc": "currentstorageconfigurationallocatedstorage", "maxalloc": "currentstorageconfigurationmaxallocatedstorage",
    "iops": "currentstorageconfigurationiops", "thr": "currentstorageconfigurationstoragethroughput",
    "storage_price": "currentstorageondemandmonthlyprice", "hourly": "currentinstanceondemandhourlyprice",
    "lookback": "lookbackperiodindays", "refreshed": "lastrefreshtimestamp", "cpu": "utilizationmetricscpumaximum",
    "mem": "utilizationmetricsmemorymaximum", "space": "utilizationmetricsebsvolumestoragespaceutilizationmaximum",
    "netrx": "utilizationmetricsnetworkreceivethroughputmaximum", "nettx": "utilizationmetricsnetworktransmitthroughputmaximum",
    "riops": "utilizationmetricsebsvolumereadiopsmaximum", "wiops": "utilizationmetricsebsvolumewriteiopsmaximum",
    "rthr": "utilizationmetricsebsvolumereadthroughputmaximum", "wthr": "utilizationmetricsebsvolumewritethroughputmaximum",
    "conn": "utilizationmetricsdatabaseconnectionsmaximum", "finding": "instancefinding", "sfinding": "storagefinding",
    "rec_cls": "instancerecommendationoptions_1_dbinstanceclass", "rec_risk": "instancerecommendationoptions_1_performancerisk",
    "rec_hourly": "instancerecommendationoptions_1_instanceondemandhourlyprice",
    "rec_pct": "instancerecommendationoptions_1_savingsopportunityafterdiscountspercentage",
    "rec_pct_raw": "instancerecommendationoptions_1_savingsopportunitypercentage",
    "rec_save": "instancerecommendationoptions_1_estimatedmonthlysavingsvalueafterdiscounts",
    "rec_save_raw": "instancerecommendationoptions_1_estimatedmonthlysavingsvalue",
    "cur_risk": "currentinstanceperformancerisk", "cluster": "dbclusteridentifier", "writer": "clusterwriter",
    "s_type": "storagerecommendationoptions_1_storagetype", "s_alloc": "storagerecommendationoptions_1_allocatedstorage",
    "s_maxalloc": "storagerecommendationoptions_1_maxallocatedstorage", "s_iops": "storagerecommendationoptions_1_iops",
    "s_thr": "storagerecommendationoptions_1_storagethroughput", "s_price": "storagerecommendationoptions_1_ondemandmonthlyprice",
    "s_save": "storagerecommendationoptions_1_estimatedmonthlysavingsvalueafterdiscounts",
    "s_save_raw": "storagerecommendationoptions_1_estimatedmonthlysavingsvalue",
    "s_pct": "storagerecommendationoptions_1_savingsopportunityafterdiscountspercentage",
    "s_pct_raw": "storagerecommendationoptions_1_savingsopportunitypercentage",
    "arch": "effectiverecommendationpreferencescpuvendorarchitectures",
    "cl_inst": "currentstorageestimatedclusterinstanceondemandmonthlycost", "cl_stor": "currentstorageestimatedclusterstorageondemandmonthlycost",
    "cl_io": "currentstorageestimatedclusterstorageioondemandmonthlycost",
    "s_cl_inst": "storagerecommendationoptions_1_estimatedclusterinstanceondemandmonthlycost",
    "s_cl_stor": "storagerecommendationoptions_1_estimatedclusterstorageondemandmonthlycost",
    "s_cl_io": "storagerecommendationoptions_1_estimatedclusterstorageioondemandmonthlycost",
}
CO_FLAGS = {
    "cpu_over": "instancefindingreasoncodes_iscpuoverprovisioned", "net_over": "instancefindingreasoncodes_isnetworkbandwidthoverprovisioned",
    "iops_over": "instancefindingreasoncodes_isebsiopsoverprovisioned", "thr_over": "instancefindingreasoncodes_isebsthroughputoverprovisioned",
    "cpu_under": "instancefindingreasoncodes_iscpuunderprovisioned", "net_under": "instancefindingreasoncodes_isnetworkbandwidthunderprovisioned",
    "thr_under": "instancefindingreasoncodes_isebsthroughputunderprovisioned", "mem_under": "instancefindingreasoncodes_ismemoryunderprovisioned",
    "iops_under": "instancefindingreasoncodes_isebsiopsunderprovisioned",
    "istore_r_under": "instancefindingreasoncodes_isinstancestoragereadiopsunderprovisioned",
    "istore_w_under": "instancefindingreasoncodes_isinstancestoragewriteiopsunderprovisioned",
    "writer_under": "instancefindingreasoncodes_isdbclusterwriterunderprovisioned",
    "newgen": "instancefindingreasoncodes_isnewgenerationdbinstanceclassavailable",
    "alloc_under": "storagefindingreasoncodes_isebsvolumeallocatedstorageunderprovisioned",
    "sthr_under": "storagefindingreasoncodes_isebsvolumethroughputunderprovisioned",
    "siops_over": "storagefindingreasoncodes_isebsvolumeiopsoverprovisioned",
    "sthr_over": "storagefindingreasoncodes_isebsvolumethroughputoverprovisioned",
    "newstype": "storagefindingreasoncodes_isnewgenerationstoragetypeavailable",
    "cl_option": "storagefindingreasoncodes_isdbclusterstorageoptionavailable",
}
UNDER_LABELS = {"cpu_under": "CPU", "mem_under": "memory", "net_under": "network bandwidth", "iops_under": "EBS IOPS",
                "thr_under": "EBS throughput", "istore_r_under": "instance storage read IOPS",
                "istore_w_under": "instance storage write IOPS", "writer_under": "cluster writer"}


def co_sql(table, accounts_sql, max_rows):
    """Rows of the latest Compute Optimizer RDS export per account and Region (all files of that export, never older exports)."""
    stamp = "regexp_extract(\"$path\", '([0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{6}Z)', 1)"
    region = "regexp_extract(resourcearn, '^arn:aws:rds:([^:]+):', 1)"
    columns = ", ".join(f"CAST({c} AS VARCHAR) AS {k}" for k, c in {**CO_FIELDS, **CO_FLAGS}.items())
    return (f"SELECT accountid AS account_id, {region} AS region, export_stamp, {columns} FROM ("
            f"SELECT *, {stamp} AS export_stamp, max({stamp}) OVER (PARTITION BY accountid, {region}) AS latest_stamp FROM {table} "
            f"WHERE regexp_like(accountid, '^[0-9]{{12}}$') AND accountid IN ({accounts_sql}) AND resourcearn LIKE 'arn:aws:rds:%') "
            f"WHERE export_stamp = latest_stamp LIMIT {int(max_rows)}")


# ---------------------------------------------------------------------------------------------- evaluation helpers
def _n(value):
    """A number, or None when the value is missing or not numeric (missing metrics are never zero)."""
    try:
        text = str(value).strip()
        return float(text) if text not in ("", "None", "null", "NaN", "nan") else None
    except (TypeError, ValueError):
        return None


def _b(value):
    text = str(value or "").strip().lower()
    return True if text in ("true", "yes", "1") else False if text in ("false", "no", "0") else None


def _norm(value):
    return re.sub(r"[\s_-]", "", str(value or "")).lower()


RISK_WORDS = {"verylow": 0, "low": 1, "medium": 2, "high": 3, "veryhigh": 4}


def _risk(value):
    number = _n(value)
    return number if number is not None else RISK_WORDS.get(_norm(value))


def _words(text, words):
    words = [w for w in words if w]
    return bool(words) and bool(re.search(r"(?i)(^|[^a-z0-9])(" + "|".join(map(re.escape, words)) + r")([^a-z0-9]|$)", text or ""))


def _growth(current, previous):
    return (current - previous) / previous * 100 if previous > 0 else None


def _m(amount):
    return f"${amount:,.2f}"


def _name(resource):
    if resource == "#snapshots":
        return "snapshots (account and Region)"
    return (resource or "").rsplit(":", 1)[-1] or resource


def graviton(cls):
    return bool(re.match(r"^db\.[a-z]+\d+g[a-z]*\.", (cls or "").lower()))


METRIC_FIELDS = ("c7", "p7", "c14", "p14", "c30", "c30b", "b28", "u7", "u14", "pu14", "min7", "bh14", "we14", "od30", "od30b",
                 "od30u", "cov30u", "cov30od", "cov30eff", "nu30", "covnu30", "t_all", *(f"t_{n}" for n in ALLOCATION))
COUNT_FIELDS = ("d7", "d14", "d30", "d60", "full7", "full14", "h7", "h14", "h60")
ATTRS = ("engine", "major", "cls", "family", "deployment", "license", "edition", "generation", "env", "crit")


def _metrics(row):
    out = {k: _n(row.get(k)) or 0.0 for k in METRIC_FIELDS}
    out.update({k: int(_n(row.get(k)) or 0) for k in COUNT_FIELDS})
    out["has_min7"] = _n(row.get("min7")) is not None
    out["first_day"], out["last_day"] = row.get("first_day") or "", row.get("last_day") or ""
    return out


def _merge(a, b):
    out = dict(a)
    for k in METRIC_FIELDS:
        out[k] = a[k] + b[k]
    # A part missing on some of the latest 7 days contributes 0 to the lower bound of the combined daily minimum.
    out["min7"] = (a["min7"] if a["d7"] >= 7 else 0.0) + (b["min7"] if b["d7"] >= 7 else 0.0)
    for k in COUNT_FIELDS:
        out[k] = max(a[k], b[k])
    out["has_min7"] = a["has_min7"] and b["has_min7"]
    out["first_day"] = min(x for x in (a["first_day"], b["first_day"]) if x) if a["first_day"] or b["first_day"] else ""
    out["last_day"] = max(a["last_day"], b["last_day"])
    return out


EMPTY = {**{k: 0.0 for k in METRIC_FIELDS}, **{k: 0 for k in COUNT_FIELDS}, "has_min7": False, "first_day": "", "last_day": ""}


def kind_of(resource):
    if resource == "#snapshots":
        return "snapshots"
    m = re.match(r"^arn:aws:rds:[^:]+:\d+:([a-z-]+):", resource or "")
    if m:
        return m[1]
    return "log-group" if ":log-group:" in (resource or "") else ("none" if not resource else "other")


class Ctx:
    """Evidence for one evaluation: CUR resources and components, Compute Optimizer rows joined by ARN, history, reservations."""

    def __init__(self, data, p, names):
        self.p, self.names, self.through, self.notes = p, dict(names or {}), data["through"], []
        self.res = {}
        for row in data.get("resources") or []:
            key = (row["account_id"], row["region"], row["resource"])
            r = self.res.setdefault(key, {"account_id": row["account_id"], "region": row["region"], "resource": row["resource"],
                                          "kind": kind_of(row["resource"]), "attrs": {}, "comp": {}, "subs": {}})
            for a in ATTRS:
                if row.get(a) and not r["attrs"].get(a):
                    r["attrs"][a] = row[a]
            m = _metrics(row)
            r["subs"][(row["component"], row.get("sub") or "")] = m
            r["comp"][row["component"]] = _merge(r["comp"][row["component"]], m) if row["component"] in r["comp"] else m
        self.by_arn = {k[2].lower(): r for k, r in self.res.items() if k[2].startswith("arn:")}
        self.co_registered = bool(data.get("co_registered"))
        self.co_error = data.get("co_error")
        stale_days = p("rds-stale-compute-optimizer-export", "max_age_days")
        self.exports, self.co, self.co_stale = {}, {}, {}
        for row in data.get("co") or []:
            c = self._co_row(row)
            unit = (c["account_id"], c["region"])
            self.exports[unit] = max(self.exports.get(unit) or "", c["export_date"] or "")
            age = (self.through - date.fromisoformat(c["export_date"])).days if c["export_date"] else None
            (self.co_stale if age is None or age > stale_days else self.co)[c["arn"].lower()] = c
        if self.co_stale:
            self.notes.append(f"{len(self.co_stale)} Compute Optimizer RDS rows come from exports older than {stale_days:g} days "
                              "(or without an export date) and are not used.")
        self.history = data.get("history") or []
        self.reservations = data.get("reservations") or []
        self.spikes = [r for r in data.get("hourly") or [] if r.get("kind") == "spike"]
        self.acu = {(r["account_id"], r["region"], r["k"]): r for r in data.get("hourly") or [] if r.get("kind") == "acu"}

    @staticmethod
    def _co_row(row):
        c = {k: (row.get(k) or "").strip() if isinstance(row.get(k), str) or row.get(k) is None else row.get(k) for k in row}
        for k in ("alloc", "maxalloc", "iops", "thr", "storage_price", "hourly", "lookback", "cpu", "mem", "space", "netrx", "nettx",
                  "riops", "wiops", "rthr", "wthr", "conn", "rec_hourly", "rec_pct", "rec_pct_raw", "rec_save", "rec_save_raw",
                  "s_alloc", "s_maxalloc", "s_iops", "s_thr", "s_price", "s_save", "s_save_raw", "s_pct", "s_pct_raw",
                  "cl_inst", "cl_stor", "cl_io", "s_cl_inst", "s_cl_stor", "s_cl_io"):
            c[k] = _n(row.get(k))
        for k in CO_FLAGS:
            c[k] = _b(row.get(k))
        c["idle_b"], c["multiaz_b"], c["writer_b"] = _b(row.get("idle")), _b(row.get("multiaz")), _b(row.get("writer"))
        c["finding_n"], c["sfinding_n"] = _norm(row.get("finding")), _norm(row.get("sfinding"))
        c["rec_risk_n"], c["cur_risk_n"] = _risk(row.get("rec_risk")), _risk(row.get("cur_risk"))
        c["stype"], c["s_type"] = (row.get("stype") or "").lower(), (row.get("s_type") or "").lower()
        stamp = row.get("export_stamp") or ""
        c["export_date"] = stamp[:10] if re.match(r"\d{4}-\d{2}-\d{2}", stamp) else ((row.get("refreshed") or "")[:10] or None)
        c["arn"] = row.get("arn") or ""
        c["account_id"], c["region"] = row.get("account_id") or "", row.get("region") or ""
        return c

    # --------------------------------------------------------------- lookups
    def cur(self, arn):
        return self.by_arn.get((arn or "").lower())

    def comp(self, r, name):
        return (r or {}).get("comp", {}).get(name) or EMPTY

    def total(self, r, names, field="c7"):
        return sum(self.comp(r, n)[field] for n in names)

    def projected(self, r, names):
        return self.total(r, names) * 30 / 7

    def env(self, r, rid):
        words = self.p(rid, "non_prod_words") if "non_prod_words" in RULES[rid]["parameters"] else NON_PROD_WORDS
        prod = self.p(rid, "prod_words") if "prod_words" in RULES[rid]["parameters"] else PROD_WORDS
        tag = (r or {}).get("attrs", {}).get("env") or ""
        name = self.names.get((r or {}).get("account_id", ""), "")
        for text, source in ((tag, "environment tag"), (name, "account name")):
            if _words(text, words):
                return "nonprod", f"{source} '{text}'"
            if _words(text, prod):
                return "prod", f"{source} '{text}'"
        return "unknown", "no environment tag or classified account name"

    def instance_cost(self, c, r):
        """Projected monthly instance cost: CUR (latest 7 days) when joined, else the Compute Optimizer On-Demand price."""
        if r is not None and (self.comp(r, "compute")["c7"] or self.comp(r, "serverless")["c7"]):
            return self.projected(r, ("compute", "serverless")), "CUR latest 7 days"
        if c.get("hourly") is not None:
            return c["hourly"] * 730, "Compute Optimizer On-Demand hourly price × 730"
        return None, None

    def unit(self, rows):
        return {(r["account_id"], r["region"]) for r in rows}


def co_instance_savings(c):
    """Savings priority: Compute Optimizer estimate after discounts, its estimate, then the current minus recommended price."""
    if c.get("rec_save") is not None:
        savings, source = c["rec_save"], "Compute Optimizer estimated monthly savings after discounts"
    elif c.get("rec_save_raw") is not None:
        savings, source = c["rec_save_raw"], "Compute Optimizer estimated monthly savings"
    elif c.get("hourly") is not None and c.get("rec_hourly") is not None:
        savings, source = (c["hourly"] - c["rec_hourly"]) * 730, "Compute Optimizer current minus recommended hourly price × 730"
    else:
        return None, None, None
    pct = c.get("rec_pct") if c.get("rec_pct") is not None else c.get("rec_pct_raw")
    if pct is None and c.get("hourly"):
        pct = savings / (c["hourly"] * 730) * 100
    return savings, pct, source


def co_storage_savings(c):
    if c.get("s_save") is not None:
        savings, source = c["s_save"], "Compute Optimizer estimated monthly storage savings after discounts"
    elif c.get("s_save_raw") is not None:
        savings, source = c["s_save_raw"], "Compute Optimizer estimated monthly storage savings"
    elif c.get("storage_price") is not None and c.get("s_price") is not None:
        savings, source = c["storage_price"] - c["s_price"], "Compute Optimizer current minus recommended storage monthly price"
    else:
        return None, None, None
    pct = c.get("s_pct") if c.get("s_pct") is not None else c.get("s_pct_raw")
    if pct is None and c.get("storage_price"):
        pct = savings / c["storage_price"] * 100
    return savings, pct, source


def _finding(rid, account, region, key, logic, *, classification, projected=None, savings=None, savings_note=None, modeled=None,
             current=None, recommended=None, title=None, resource_type="RDS database", confidence="medium", arn=None, action=None):
    return {"rule_id": rid, "account_id": account, "region": region, "key": key, "resource_arn": arn, "logic": logic,
            "classification": classification, "kind": RULES[rid]["kind"], "projected": projected, "savings": savings,
            "savings_note": savings_note, "modeled": modeled, "current": current, "recommended": recommended,
            "title": title or RULES[rid]["title"], "resource_type": resource_type, "confidence": confidence,
            "action": action or "Review with the database owner; no automatic change", "evidence": RULES[rid]["evidence"]}


def _co_finding(ctx, rid, c, logic, **kw):
    r = ctx.cur(c["arn"])
    title = kw.pop("title", None) or f"{RULES[rid]['title']}: {_name(c['arn'])}"
    evidence = (f" Compute Optimizer export {c['export_date'] or 'date unknown'}, lookback "
                f"{c['lookback']:g} days." if c.get("lookback") is not None else f" Compute Optimizer export {c['export_date'] or 'date unknown'}.")
    if r is None:
        if kw.get("classification") == "FULL":
            kw["classification"] = "PARTIAL_EVIDENCE"
        evidence += " Not joined to CUR by ARN (no matching billing in the latest 63 days)."
    return _finding(rid, c["account_id"], c["region"], c["arn"], logic + evidence, title=title, arn=c["arn"], **kw)


def _co_describe(c):
    engine = " ".join(x for x in (c.get("engine"), c.get("version")) if x)
    return f"{c.get('cls') or '?'} ({engine or 'engine unknown'})"


# ---------------------------------------------------------------------------------------------- instance rules (Compute Optimizer)
def eval_rightsize(ctx, rid):
    out = []
    for c in ctx.co.values():
        if c["finding_n"] != "overprovisioned" or not c.get("rec_cls") or c["rec_cls"] == c.get("cls"):
            continue
        if c["rec_risk_n"] is None or c["rec_risk_n"] > ctx.p(rid, "max_performance_risk"):
            continue
        savings, pct, source = co_instance_savings(c)
        if savings is None or not (savings >= ctx.p(rid, "min_savings_usd") or (pct or 0) >= ctx.p(rid, "min_savings_pct")):
            continue
        cost, cost_source = ctx.instance_cost(c, ctx.cur(c["arn"]))
        out.append(_co_finding(
            ctx, rid, c, f"Overprovisioned: {_co_describe(c)} → {c['rec_cls']} (rank 1). Performance risk current "
            f"{c.get('cur_risk') or '?'}, recommended {c.get('rec_risk') or '?'}. Savings {_m(savings)} per month ({(pct or 0):.1f}%) from "
            f"{source}. Database-owner validation required. {VALIDATION}", classification="FULL", projected=cost, savings=savings,
            savings_note=source, current=c.get("cls"), recommended=c["rec_cls"], confidence="high", action="Rightsize after owner validation"))
    return out


def eval_low_utilization(ctx, rid):
    out = []
    for c in ctx.co.values():
        if c["finding_n"] != "overprovisioned" or c.get("cpu") is None or c.get("conn") is None:
            continue
        if c["cpu"] >= ctx.p(rid, "max_cpu_pct") or c["conn"] > ctx.p(rid, "max_connections"):
            continue
        share, checks = ctx.p(rid, "max_io_share_pct"), []
        io = None if c.get("riops") is None or c.get("wiops") is None else c["riops"] + c["wiops"]
        if c.get("iops") and io is not None:
            if io / c["iops"] * 100 >= share:
                continue
            checks.append(f"read+write IOPS maximum {io:g} is {io / c['iops'] * 100:.1f}% of {c['iops']:g} provisioned")
        thr = None if c.get("rthr") is None or c.get("wthr") is None else c["rthr"] + c["wthr"]
        if c.get("thr") and thr is not None:
            if thr / c["thr"] * 100 >= share:
                continue
            checks.append(f"read+write throughput maximum {thr:g} is {thr / c['thr'] * 100:.1f}% of {c['thr']:g} provisioned")
        valid = bool(c.get("rec_cls")) and c["rec_cls"] != c.get("cls") and c["rec_risk_n"] is not None \
            and c["rec_risk_n"] <= ctx.p(rid, "max_performance_risk")
        savings, pct, source = co_instance_savings(c) if valid else (None, None, None)
        cost, _ = ctx.instance_cost(c, ctx.cur(c["arn"]))
        logic = (f"Overprovisioned {_co_describe(c)}: CPU maximum {c['cpu']:g}%, connections maximum {c['conn']:g}"
                 + ("; " + "; ".join(checks) if checks else "; no provisioned IOPS/throughput to compare") + ". ")
        if valid:
            logic += f"Compute Optimizer option {c['rec_cls']} (risk {c.get('rec_risk')}); savings from {source}."
        else:
            logic += "No valid recommendation option: investigate rightsizing; no target class is proposed."
        out.append(_co_finding(ctx, rid, c, logic, classification="INVESTIGATE" if valid else "PARTIAL_EVIDENCE", projected=cost,
                               savings=savings, savings_note=source or "Not calculable without a valid recommendation option",
                               current=c.get("cls"), recommended=c["rec_cls"] if valid else None, action="Investigate rightsizing"))
    return out


def eval_high_cost(ctx, rid):
    out = []
    for c in ctx.co.values():
        if c["finding_n"] != "overprovisioned":
            continue
        cost, cost_source = ctx.instance_cost(c, ctx.cur(c["arn"]))
        savings, pct, source = co_instance_savings(c)
        if cost is None or savings is None or cost < ctx.p(rid, "min_projected_usd"):
            continue
        if not (savings >= ctx.p(rid, "min_savings_usd") or (pct or 0) >= ctx.p(rid, "min_savings_pct")):
            continue
        out.append(_co_finding(ctx, rid, c, f"Projected instance cost {_m(cost)} per month ({cost_source}); overprovisioned {_co_describe(c)} → "
                               f"{c.get('rec_cls') or 'no option'}; savings {_m(savings)} ({(pct or 0):.1f}%), recommendation risk "
                               f"{c.get('rec_risk') or '?'}. {VALIDATION}", classification="FULL", projected=cost, savings=savings,
                               savings_note=source, current=c.get("cls"), recommended=c.get("rec_cls"), confidence="high",
                               action="Prioritise rightsizing review"))
    out.sort(key=lambda f: (-(f["savings"] or 0), -(f["projected"] or 0)))
    for rank, f in enumerate(out, 1):
        f["title"] = f"#{rank} " + f["title"]
    return out


def eval_underprovisioned(ctx, rid):
    out = []
    for c in ctx.co.values():
        if c["finding_n"] != "underprovisioned":
            continue
        constrained = [label for flag, label in UNDER_LABELS.items() if c.get(flag)]
        if not constrained:
            continue
        increase = (c["rec_hourly"] - c["hourly"]) * 730 if c.get("rec_hourly") is not None and c.get("hourly") is not None else None
        cost, _ = ctx.instance_cost(c, ctx.cur(c["arn"]))
        out.append(_co_finding(ctx, rid, c, f"Underprovisioned {_co_describe(c)}; constrained: {', '.join(constrained)}. Recommended "
                               f"{c.get('rec_cls') or 'no option'} (risk {c.get('rec_risk') or '?'}); estimated monthly cost increase "
                               + (_m(increase) if increase is not None else "not calculable") + ". Do not downsize this database.",
                               classification="PERFORMANCE_RISK", projected=cost, savings=None,
                               savings_note="Not applicable: performance-risk finding", current=c.get("cls"),
                               recommended=c.get("rec_cls"), action="Review capacity with the database owner"))
    return out


# ---------------------------------------------------------------------------------------------- idle and schedules
def _idle_metrics(c):
    names = (("CPU max", "cpu", "%"), ("connections max", "conn", ""), ("network receive max", "netrx", " B/s"),
             ("network transmit max", "nettx", " B/s"), ("read IOPS max", "riops", ""), ("write IOPS max", "wiops", ""),
             ("read throughput max", "rthr", ""), ("write throughput max", "wthr", ""))
    shown = [f"{label} {c[k]:g}{unit}" for label, k, unit in names if c.get(k) is not None]
    missing = [label for label, k, _ in names if c.get(k) is None]
    return "; ".join(shown) + (f" (not exported: {', '.join(missing)})" if missing else "")


def eval_idle(ctx, rid):
    out = []
    for c in ctx.co.values():
        r = ctx.cur(c["arn"])
        compute = ctx.comp(r, "compute")
        if r is None or compute["d7"] < ctx.p(rid, "min_days"):
            continue
        cost = ctx.projected(r, ("compute",))
        if cost < ctx.p(rid, "min_projected_usd"):
            continue
        if c["idle_b"] is True:
            classification, label = "FULL", "Compute Optimizer marks the database idle"
        elif c["idle_b"] is None and c.get("cpu") is not None and c.get("conn") is not None \
                and c["cpu"] < ctx.p(rid, "possibly_idle_max_cpu_pct") and c["conn"] <= ctx.p(rid, "possibly_idle_max_connections"):
            classification, label = "PARTIAL_EVIDENCE", "POSSIBLY_IDLE: the Idle field is empty but CPU and connections are low"
        else:
            continue
        out.append(_co_finding(ctx, rid, c, f"{label}. Instance-hour cost on {compute['d7']} of the latest 7 complete days; projected "
                               f"instance cost {_m(cost)} per month. Utilization: {_idle_metrics(c)}. Savings are instance hours only; "
                               "storage, backup and provisioned IOPS continue after a stop. Idle status is never inferred from CUR hours alone. "
                               + VALIDATION, classification=classification, projected=cost,
                               savings=cost if classification == "FULL" else None,
                               savings_note="Recurring instance-hour cost (CUR, latest 7 days × 30/7); storage and backup excluded",
                               current=c.get("cls"), confidence="high" if classification == "FULL" else "medium",
                               action="Confirm ownership, then stop or remove after approval"))
    return out


def eval_possibly_idle(ctx, rid):
    out = []
    limits = {"cpu": ctx.p(rid, "max_cpu_pct"), "conn": ctx.p(rid, "max_connections"), "iops": ctx.p(rid, "max_iops"),
              "net": ctx.p(rid, "max_network_bytes_per_second")}
    for c in ctx.co.values():
        checks = {"cpu": (c.get("cpu"), lambda v: v < limits["cpu"]), "conn": (c.get("conn"), lambda v: v <= limits["conn"]),
                  "riops": (c.get("riops"), lambda v: v <= limits["iops"]), "wiops": (c.get("wiops"), lambda v: v <= limits["iops"]),
                  "netrx": (c.get("netrx"), lambda v: v <= limits["net"]), "nettx": (c.get("nettx"), lambda v: v <= limits["net"])}
        present = {k: v for k, (v, _) in checks.items() if v is not None}
        if "conn" not in present or "cpu" not in present or not all(checks[k][1](v) for k, v in present.items()):
            continue
        complete = len(present) == len(checks) and c.get("lookback") is not None
        cost, _ = ctx.instance_cost(c, ctx.cur(c["arn"]))
        out.append(_co_finding(ctx, rid, c, f"Negligible activity over the Compute Optimizer lookback: {_idle_metrics(c)}. "
                               "Confirm application ownership and scheduled or batch use, then consider a reversible stop test "
                               "where supported. Never used for automatic deletion.",
                               classification="INVESTIGATE" if complete else "PARTIAL_EVIDENCE", projected=cost,
                               savings_note="Not calculated: investigation only", current=c.get("cls"),
                               action="Confirm ownership and scheduled use"))
    return out


def full_days(m, days):
    """True when usage covered all 24 hours on at least `days` of the latest 7 (days <= 7) or 14 days."""
    return m["full7"] >= days if days <= 7 else m["full14"] >= days


def eval_idle_continuing(ctx, rid):
    out = []
    days = ctx.p(rid, "continuous_days")
    for c in ctx.co.values():
        r = ctx.cur(c["arn"])
        if c["idle_b"] is not True or r is None:
            continue
        compute = ctx.comp(r, "compute")
        instance = ctx.projected(r, ("compute",))
        if not full_days(compute, days) or instance < ctx.p(rid, "min_projected_usd"):
            continue
        storage, backup = ctx.projected(r, ("storage", "iops", "throughput")), ctx.projected(r, ("backup",))
        out.append(_co_finding(ctx, rid, c, f"Idle in Compute Optimizer and billed in {compute['h7']} of the latest 168 hours "
                               f"({compute['full7']} complete days of 24 billed hours). Projected per "
                               f"month: instance {_m(instance)} (avoidable compute), storage/IOPS {_m(storage)}, backup {_m(backup)}, "
                               f"total {_m(instance + storage + backup)}. Storage and backup persist after a stop. " + VALIDATION,
                               classification="FULL", projected=instance + storage + backup, savings=instance,
                               savings_note="Avoidable instance compute only (CUR latest 7 days × 30/7)", current=c.get("cls"),
                               confidence="high", action="Confirm ownership, then stop or remove after approval"))
    return out


def _db(ctx):
    return [r for r in ctx.res.values() if r["kind"] == "db"]


def eval_nightly(ctx, rid):
    out = []
    stopped = 5 * ctx.p(rid, "weekday_stopped_hours") + ctx.p(rid, "weekend_stopped_hours")
    for r in _db(ctx):
        env, why = ctx.env(r, rid)
        compute = ctx.comp(r, "compute")
        if env != "nonprod" or not full_days(compute, ctx.p(rid, "continuous_days")):
            continue
        cost = ctx.projected(r, ("compute",))
        if cost < ctx.p(rid, "min_projected_usd"):
            continue
        c = ctx.co.get(r["resource"].lower())
        if c is not None and (c.get("cpu") is None or c["cpu"] >= ctx.p(rid, "max_cpu_pct") or c["finding_n"] == "underprovisioned"):
            continue
        od_share = compute["od30"] / compute["c30"] if compute["c30"] > 0 else 1.0
        modeled = cost * min(1.0, od_share) * stopped / 168
        cpu = f"CPU maximum {c['cpu']:g}% (Compute Optimizer)" if c else "CPU not verified: no current Compute Optimizer record"
        out.append(_finding(rid, r["account_id"], r["region"], r["resource"], arn=r["resource"],
                            title=f"{RULES[rid]['title']}: {_name(r['resource'])}", classification="SCENARIO_ONLY" if c else "PARTIAL_EVIDENCE",
                            projected=cost, modeled=modeled, savings_note="Scenario only: not added to the savings total",
                            logic=f"Non-production ({why}); billed in all 24 hours on {compute['full14']} of the latest 14 days; projected "
                                  f"instance cost {_m(cost)} per month; {cpu}. Scenario: stopped {stopped:g} of 168 hours per week saves about "
                                  f"{_m(modeled)} per month of On-Demand compute; storage, backup and IOPS are not shutdown savings. "
                                  "RDS restarts a stopped instance after 7 days. " + VALIDATION,
                            current=r["attrs"].get("cls"), action="Evaluate a stop/start schedule"))
    return out


def eval_always_on(ctx, rid):
    out = []
    for r in _db(ctx):
        env, why = ctx.env(r, rid)
        compute = ctx.comp(r, "compute")
        if env != "nonprod" or not full_days(compute, ctx.p(rid, "continuous_days")):
            continue
        cost = ctx.projected(r, ("compute",))
        c = ctx.co.get(r["resource"].lower())
        if cost < ctx.p(rid, "min_projected_usd") or (c and ((c.get("cpu") or 0) >= ctx.p(rid, "high_cpu_pct") or c["finding_n"] == "underprovisioned")):
            continue
        bh, we = compute["bh14"], compute["we14"]
        ooh = max(0.0, compute["c14"] - bh - we)
        scale = 30 / 14
        out.append(_finding(rid, r["account_id"], r["region"], r["resource"], arn=r["resource"],
                            title=f"{RULES[rid]['title']}: {_name(r['resource'])}", classification="SCENARIO_ONLY", projected=cost,
                            modeled=(ooh + we) * scale, savings_note="Scenario only: not added to the savings total",
                            logic=f"Non-production ({why}); usage in all 24 hours on {compute['full14']} of the latest 14 days. Monthly "
                                  f"instance cost by time (UTC offset {ctx.p(rid, 'utc_offset_minutes'):g} min, business hours "
                                  f"{ctx.p(rid, 'business_start_hour'):g}:00–{ctx.p(rid, 'business_end_hour'):g}:00 weekdays): business hours "
                                  f"{_m(bh * scale)}, out of hours {_m(ooh * scale)}, weekend {_m(we * scale)}. Modelled schedule savings "
                                  f"{_m((ooh + we) * scale)} per month. " + VALIDATION,
                            current=r["attrs"].get("cls"), action="Evaluate an out-of-hours schedule"))
    return out


def _stopped(ctx, rid, classification):
    out = []
    days = ctx.p(rid, "min_days")
    field = "d7" if days <= 7 else "d14" if days <= 14 else "d30" if days <= 30 else "d60"
    for r in _db(ctx):
        persistent = [ctx.comp(r, n) for n in PERSISTENT]
        if ctx.comp(r, "compute")[field] or ctx.comp(r, "serverless")[field] or max(m[field] for m in persistent) < min(days, int(field[1:])):
            continue
        cost = ctx.projected(r, PERSISTENT)
        if cost < ctx.p(rid, "min_projected_usd"):
            continue
        last = ctx.comp(r, "compute")["last_day"]
        since = (ctx.through - date.fromisoformat(last)).days if last else None
        parts = ", ".join(f"{LABEL[n]} {_m(ctx.projected(r, (n,)))}" for n in PERSISTENT if ctx.comp(r, n)["c7"])
        out.append(_finding(rid, r["account_id"], r["region"], r["resource"], arn=r["resource"],
                            title=f"{RULES[rid]['title']}: {_name(r['resource'])}", classification=classification, projected=cost,
                            savings_note="Not calculated: the database state is not visible in CUR",
                            logic=f"Persistent charges on each of the latest {days:g} days and no instance-hour usage "
                                  + (f"for {since} days (last on {last}). " if since is not None else f"in the latest {LOOKBACK_DAYS} days. ")
                                  + f"Projected per month: {parts}. Manual snapshots are billed on their own ARNs and are not linked here. "
                                  "A stopped database still pays for storage, provisioned IOPS and backups; CUR cannot prove the instance state. "
                                  + ("Validate whether to restart it, keep a final snapshot, or delete it after approval. "
                                     if rid == "rds-stopped-long-term-review" else "") + VALIDATION,
                            action="Confirm the database state with its owner"))
    return out


def eval_stopped(ctx, rid):
    return _stopped(ctx, rid, "STOPPED_OR_NONRUNNING_SIGNAL")


def eval_stopped_long(ctx, rid):
    return _stopped(ctx, rid, "INVESTIGATE")


# ---------------------------------------------------------------------------------------------- storage (Compute Optimizer)
def _storage_conf(c, prefix=""):
    get = lambda k: c.get(prefix + k)
    parts = [get("type" if prefix else "stype") or "?"]
    for label, k in (("GiB", "alloc"), ("GiB max", "maxalloc"), ("IOPS", "iops"), ("MiB/s", "thr")):
        if get(k) is not None:
            parts.append(f"{get(k):g} {label}")
    return ", ".join(parts)


def _recommended_storage(c):
    return {"type": c.get("s_type"), "alloc": c.get("s_alloc"), "maxalloc": c.get("s_maxalloc"), "iops": c.get("s_iops"), "thr": c.get("s_thr")}


def _storage_text(c):
    rec = _recommended_storage(c)
    shown = [rec["type"] or "?"] + [f"{rec[k]:g} {u}" for k, u in (("alloc", "GiB"), ("maxalloc", "GiB max"), ("iops", "IOPS"), ("thr", "MiB/s"))
                                     if rec[k] is not None]
    return f"current {_storage_conf(c)}; recommended {', '.join(shown)}"


def _storage_ok(ctx, rid, c, savings, pct):
    if savings is None:
        return False
    usd = ctx.p(rid, "min_savings_usd")
    pct_limit = ctx.p(rid, "min_savings_pct") if "min_savings_pct" in RULES[rid]["parameters"] else None
    return savings >= usd or (pct_limit is not None and (pct or 0) >= pct_limit)


def _storage_finding(ctx, rid, c, logic, savings, source, classification="FULL"):
    r = ctx.cur(c["arn"])
    cur_cost = ctx.projected(r, ("storage", "iops", "throughput")) if r else c.get("storage_price")
    return _co_finding(ctx, rid, c, logic + " Compute Optimizer storage options carry no performance-risk value; it only proposes "
                       "configurations that meet the observed performance. " + VALIDATION, classification=classification, projected=cur_cost,
                       savings=savings if classification == "FULL" else None, savings_note=source, current=_storage_conf(c),
                       recommended=", ".join(str(v) for v in _recommended_storage(c).values() if v not in (None, "")),
                       resource_type="RDS storage", confidence="high" if classification == "FULL" else "medium",
                       action="Change storage after owner validation")


def eval_gp2_gp3(ctx, rid):
    out = []
    for c in ctx.co.values():
        if c["stype"] != "gp2" or c["s_type"] != "gp3" or c["sfinding_n"] in ("", "optimized"):
            continue
        savings, pct, source = co_storage_savings(c)
        if _storage_ok(ctx, rid, c, savings, pct):
            out.append(_storage_finding(ctx, rid, c, f"gp2 → gp3: {_storage_text(c)}; savings {_m(savings)} ({(pct or 0):.1f}%).", savings, source))
    return out


def eval_allocated(ctx, rid):
    out = []
    for c in ctx.co.values():
        if c["sfinding_n"] != "overprovisioned" or c.get("s_alloc") is None or c.get("alloc") is None or c["s_alloc"] >= c["alloc"]:
            continue
        savings, pct, source = co_storage_savings(c)
        if not _storage_ok(ctx, rid, c, savings, pct):
            continue
        if c.get("space") is None:
            classification, check = "PARTIAL_EVIDENCE", "consumed storage is not exported, so the floor cannot be checked"
        else:
            used = c["alloc"] * c["space"] / 100
            floor = used * (1 + ctx.p(rid, "growth_headroom_pct") / 100)
            if c["s_alloc"] < floor:
                continue
            classification, check = "FULL", f"consumed about {used:,.0f} GiB; with {ctx.p(rid, 'growth_headroom_pct'):g}% headroom {floor:,.0f} GiB"
        out.append(_storage_finding(ctx, rid, c, f"Allocated storage {c['alloc']:g} → {c['s_alloc']:g} GiB ({check}); savings {_m(savings)} "
                                    f"({(pct or 0):.1f}%). RDS storage generally cannot shrink in place: migration or restore to a new "
                                    "database is needed. Engine minimums must be confirmed.", savings, source, classification))
    return out


def eval_iops(ctx, rid):
    out = []
    for c in ctx.co.values():
        if c.get("iops") is None or c.get("s_iops") is None or c["iops"] <= c["s_iops"]:
            continue
        if not (c["sfinding_n"] == "overprovisioned" or c.get("siops_over")):
            continue
        savings, pct, source = co_storage_savings(c)
        if _storage_ok(ctx, rid, c, savings, pct):
            observed = ", ".join(f"{label} {c[k]:g}" for label, k in (("read IOPS max", "riops"), ("write IOPS max", "wiops")) if c.get(k) is not None)
            out.append(_storage_finding(ctx, rid, c, f"Provisioned IOPS {c['iops']:g} → {c['s_iops']:g} ({c['stype']} → {c['s_type'] or '?'}); "
                                        f"observed {observed or 'not exported'}; savings {_m(savings)} ({(pct or 0):.1f}%).", savings, source))
    return out


def gp3_baseline(c):
    """Included gp3 throughput on RDS: 125 MiB/s below 400 GiB (and always on SQL Server), 500 MiB/s from 400 GiB."""
    if "sqlserver" in _norm(c.get("engine")) or (c.get("alloc") or 0) < 400:
        return 125.0
    return 500.0


def eval_throughput(ctx, rid):
    out = []
    for c in ctx.co.values():
        if c.get("thr") is None or c.get("s_thr") is None or c["thr"] <= c["s_thr"]:
            continue
        savings, pct, source = co_storage_savings(c)
        if not _storage_ok(ctx, rid, c, savings, pct):
            continue
        r, baseline = ctx.cur(c["arn"]), gp3_baseline(c)
        paid = ctx.projected(r, ("throughput",)) if r else None
        observed = ", ".join(f"{label} {c[k]:g}" for label, k in (("read max", "rthr"), ("write max", "wthr")) if c.get(k) is not None)
        out.append(_storage_finding(ctx, rid, c, f"Throughput {c['thr']:g} → {c['s_thr']:g} MiB/s; included gp3 baseline {baseline:g} MiB/s, paid "
                                    f"additional {max(0.0, c['thr'] - baseline):g} MiB/s; observed {observed or 'not exported'}; paid throughput "
                                    f"cost {_m(paid) if paid is not None else 'not joined to CUR'} per month; savings {_m(savings)}.", savings, source))
    return out


def eval_storage_over(ctx, rid):
    out = []
    for c in ctx.co.values():
        if c["sfinding_n"] != "overprovisioned" or not (c.get("s_type") or c.get("s_alloc") is not None):
            continue
        r = ctx.cur(c["arn"])
        deltas = []
        for label, cur, rec, unit in (("Capacity", "alloc", "s_alloc", "GiB"), ("IOPS", "iops", "s_iops", ""), ("Throughput", "thr", "s_thr", "MiB/s")):
            if c.get(cur) is not None and c.get(rec) is not None and c[cur] != c[rec]:
                comp = {"alloc": "storage", "iops": "iops", "thr": "throughput"}[cur]
                billed = f", billed {_m(ctx.projected(r, (comp,)))}/month" if r else ""
                deltas.append(f"{label} {c[cur]:g} → {c[rec]:g} {unit}{billed}")
        if not deltas and not c.get("siops_over") and not c.get("sthr_over"):
            continue
        savings, pct, source = co_storage_savings(c)
        out.append(_storage_finding(ctx, rid, c, "One finding for the recommended storage configuration: " + "; ".join(deltas or ["reason codes only"])
                                    + f". Total savings {_m(savings) if savings is not None else 'not exported'}; Compute Optimizer does not split "
                                    "it by capacity, IOPS and throughput.", savings, source or "Not exported by Compute Optimizer"))
    return out


def eval_storage_under(ctx, rid):
    out = []
    for c in ctx.co.values():
        reasons = [label for flag, label in (("alloc_under", "allocated storage"), ("sthr_under", "throughput")) if c.get(flag)]
        if c["sfinding_n"] != "underprovisioned" or not reasons:
            continue
        increase = c["s_price"] - c["storage_price"] if c.get("s_price") is not None and c.get("storage_price") is not None else None
        out.append(_co_finding(ctx, rid, c, f"Underprovisioned storage ({', '.join(reasons)}): {_storage_text(c)}. Estimated monthly cost "
                               f"increase {_m(increase) if increase is not None else 'not calculable'}.", classification="PERFORMANCE_RISK",
                               projected=c.get("storage_price"), savings_note="Not applicable: performance-risk finding",
                               current=_storage_conf(c), resource_type="RDS storage", action="Review storage capacity with the owner"))
    return out


def eval_headroom(ctx, rid):
    out = []
    for c in ctx.co.values():
        if c["sfinding_n"] != "overprovisioned" or c.get("maxalloc") is None or c.get("s_maxalloc") is None or c.get("space") is None:
            continue
        if c["maxalloc"] < c["s_maxalloc"] * (1 + ctx.p(rid, "min_excess_pct") / 100) or c["space"] >= ctx.p(rid, "max_storage_utilization_pct"):
            continue
        out.append(_co_finding(ctx, rid, c, f"Maximum allocated storage {c['maxalloc']:g} GiB versus recommended {c['s_maxalloc']:g} GiB; allocated "
                               f"{c.get('alloc') or 0:g} GiB with {c['space']:g}% maximum utilization. The autoscaling policy is not read "
                               "(no RDS API access) and is not inferred from CUR.", classification="PARTIAL_EVIDENCE",
                               projected=c.get("storage_price"), savings_note="Not calculated: the maximum does not bill until used",
                               current=_storage_conf(c), resource_type="RDS storage", action="Review the storage autoscaling maximum"))
    return out


def eval_storage_growth(ctx, rid):
    out = []
    names = ("storage", "iops", "throughput")
    for r in ctx.res.values():
        if r["kind"] not in ("db", "cluster"):
            continue
        cost, prev = ctx.total(r, names, "c14"), ctx.total(r, names, "p14")
        projected, growth, increase = ctx.projected(r, names), _growth(cost, prev), (cost - prev) * 30 / 14
        persists = all(ctx.comp(r, n)["d7"] >= 7 or not ctx.comp(r, n)["c7"] for n in names) and \
            sum(ctx.comp(r, n)["min7"] for n in names) > prev / 14
        if projected < ctx.p(rid, "min_projected_usd") or growth is None or growth < ctx.p(rid, "growth_pct") \
                or increase < ctx.p(rid, "min_increase_usd") or not persists:
            continue
        parts = "; ".join(f"{LABEL[n]} {_m(ctx.comp(r, n)['c14'])} vs {_m(ctx.comp(r, n)['p14'])}"
                          + (f" (usage {ctx.comp(r, n)['u14']:,.1f} vs {ctx.comp(r, n)['pu14']:,.1f})" if ctx.comp(r, n)["u14"] else "")
                          for n in names if ctx.comp(r, n)["c14"] or ctx.comp(r, n)["p14"])
        out.append(_finding(rid, r["account_id"], r["region"], r["resource"], arn=r["resource"], classification="COST_SIGNAL",
                            title=f"{RULES[rid]['title']}: {_name(r['resource'])}", projected=projected,
                            logic=f"Latest 14 days {_m(cost)} versus {_m(prev)} ({growth:.1f}%, {_m(increase)} per month more); every one of "
                                  f"the latest 7 days stays above the previous daily average. {parts}.", resource_type="RDS storage",
                            savings_note="Not calculable from billing alone", action="Review storage growth with the owner"))
    return out


def eval_legacy_storage(ctx, rid):
    out = []
    for r in ctx.res.values():
        types = {sub for (comp, sub), m in r["subs"].items() if comp in ("storage", "iops") and sub in ("magnetic", "gp2", "io1") and m["c7"]}
        if not types:
            continue
        cost = sum(m["c7"] for (comp, sub), m in r["subs"].items() if comp in ("storage", "iops") and sub in types) * 30 / 7
        c = ctx.co.get(r["resource"].lower())
        safe = c is not None and c.get("s_type") and c["s_type"] != c["stype"] and c["sfinding_n"] not in ("", "optimized")
        if cost < ctx.p(rid, "min_projected_usd") or safe:
            continue
        out.append(_finding(rid, r["account_id"], r["region"], r["resource"], arn=r["resource"], classification="INVESTIGATE",
                            title=f"{RULES[rid]['title']}: {_name(r['resource'])}", projected=cost, resource_type="RDS storage",
                            logic=f"{', '.join(sorted(types))} storage billed at {_m(cost)} per month and "
                                  + ("no current Compute Optimizer record" if c is None else "no safe Compute Optimizer storage change")
                                  + ". gp3 (or io2) is not recommended automatically: confirm engine support and workload performance first.",
                            savings_note="Not calculable without a validated target configuration", action="Review the storage type"))
    return out


# ---------------------------------------------------------------------------------------------- availability and replicas
def _aurora(r):
    return "aurora" in _norm((r or {}).get("attrs", {}).get("engine")) or any(n in (r or {}).get("comp", {}) for n in ("aurora_io", "serverless"))


def _multi_az(ctx, r):
    """Multi-AZ from Compute Optimizer MultiAZDBInstance, else the CUR deployment option."""
    c = ctx.co.get(r["resource"].lower())
    if c is not None and c["multiaz_b"] is not None:
        return c["multiaz_b"], "Compute Optimizer MultiAZDBInstance"
    deployment = r["attrs"].get("deployment") or ""
    if deployment:
        return "multi" in deployment.lower(), f"CUR deployment option '{deployment}'"
    return None, None


def _single_az_factor(r):
    """Share of Multi-AZ cost a Single-AZ deployment avoids: instance deployments bill twice, readable-standby clusters three times."""
    return 2 / 3 if "readable" in (r["attrs"].get("deployment") or "").lower() else 0.5


DB_COST = ("compute", "storage", "iops", "throughput")
APPROVALS = "Requires application-owner and availability-owner approval, an RTO/RPO review and a maintenance-impact review."


def eval_multi_az_nonprod(ctx, rid):
    out = []
    for r in _db(ctx):
        multi, source = _multi_az(ctx, r)
        env, why = ctx.env(r, rid)
        cost = ctx.projected(r, DB_COST)
        if not multi or env != "nonprod" or _aurora(r) or cost < ctx.p(rid, "min_projected_usd") \
                or ctx.comp(r, "compute")["d30"] < min(ctx.p(rid, "continuous_days"), 30):
            continue
        modeled = cost * _single_az_factor(r)
        out.append(_finding(rid, r["account_id"], r["region"], r["resource"], arn=r["resource"], classification="SCENARIO_ONLY",
                            title=f"{RULES[rid]['title']}: {_name(r['resource'])}", projected=cost, modeled=modeled,
                            savings_note="Scenario only: not added to the savings total",
                            logic=f"Multi-AZ ({source}) in non-production ({why}); billed on {ctx.comp(r, 'compute')['d30']} of the latest 30 "
                                  f"days; projected database cost {_m(cost)} per month. Single-AZ scenario: about {_m(cost - modeled)} per month "
                                  f"({_m(modeled)} less). Never change to Single-AZ automatically. {APPROVALS}",
                            current=r["attrs"].get("deployment"), recommended="Single-AZ (scenario)", action="Review the Multi-AZ requirement"))
    return out


def eval_multi_az_low_crit(ctx, rid):
    out = []
    low = ctx.p(rid, "low_criticality_values")
    for r in _db(ctx):
        multi, source = _multi_az(ctx, r)
        crit = r["attrs"].get("crit") or ""
        cost = ctx.projected(r, DB_COST)
        if not multi or _aurora(r) or not crit or crit not in low or cost < ctx.p(rid, "min_projected_usd"):
            continue
        modeled = cost * _single_az_factor(r)
        out.append(_finding(rid, r["account_id"], r["region"], r["resource"], arn=r["resource"], classification="SCENARIO_ONLY",
                            title=f"{RULES[rid]['title']}: {_name(r['resource'])}", projected=cost, modeled=modeled,
                            savings_note="Scenario only: not added to the savings total",
                            logic=f"Multi-AZ ({source}) with criticality tag '{crit}'; projected {_m(cost)} per month, Single-AZ scenario "
                                  f"{_m(cost - modeled)}. Criticality comes only from the tag, never from utilization. {APPROVALS}",
                            current=r["attrs"].get("deployment"), recommended="Single-AZ (scenario)", action="Review the Multi-AZ requirement"))
    return out


def eval_single_az_prod(ctx, rid):
    out = []
    high = ctx.p(rid, "high_criticality_values")
    for r in _db(ctx):
        multi, source = _multi_az(ctx, r)
        env, why = ctx.env(r, rid)
        crit = r["attrs"].get("crit") or ""
        cost = ctx.projected(r, DB_COST)
        if multi is not False or env != "prod" or _aurora(r) or not (cost >= ctx.p(rid, "min_projected_usd") or crit in high):
            continue
        out.append(_finding(rid, r["account_id"], r["region"], r["resource"], arn=r["resource"], classification="AVAILABILITY_RISK",
                            title=f"{RULES[rid]['title']}: {_name(r['resource'])}", projected=cost, savings=None,
                            savings_note="Not a cost-saving rule: savings are zero",
                            logic=f"Single-AZ ({source}) in production ({why}); projected {_m(cost)} per month"
                                  + (f", criticality tag '{crit}'" if crit else "") + ". Confirm the availability target with its owner.",
                            current=r["attrs"].get("deployment"), action="Confirm the availability requirement"))
    return out


def _negligible(ctx, rid, c, reads_only=False):
    """CPU below max_cpu_pct and connections, network and IOPS at or below their limits; every metric must be exported."""
    keys = ("cpu", "conn", "netrx", "nettx", "riops") + (() if reads_only else ("wiops",))
    if any(c.get(k) is None for k in keys):
        return False
    return (c["cpu"] < ctx.p(rid, "max_cpu_pct") and c["conn"] <= ctx.p(rid, "max_connections")
            and max(c["netrx"], c["nettx"]) <= ctx.p(rid, "max_network_bytes_per_second") and c["riops"] <= ctx.p(rid, "max_iops"))


def eval_read_replica(ctx, rid):
    out = []
    for c in ctx.co.values():
        r = ctx.cur(c["arn"])
        if r is None or not _words(_name(c["arn"]), ctx.p(rid, "replica_name_words")) or ctx.comp(r, "compute")["full7"] < 7:
            continue
        cost = ctx.projected(r, ("compute",))
        if cost < ctx.p(rid, "min_projected_usd") or not _negligible(ctx, rid, c, reads_only=True):
            continue
        out.append(_co_finding(ctx, rid, c, f"Identifier suggests a replica; billed every hour of the latest 7 days; {_idle_metrics(c)}; projected "
                               f"{_m(cost)} per month. CUR and Compute Optimizer do not prove the replica role; validate the replication "
                               "topology before any removal.", classification="PARTIAL_EVIDENCE", projected=cost,
                               savings_note="Not calculated: replica role not confirmed", current=c.get("cls"),
                               action="Validate the replication topology"))
    return out


def _clusters(ctx):
    groups = {}
    for c in ctx.co.values():
        if c.get("cluster"):
            groups.setdefault((c["account_id"], c["region"], c["cluster"]), []).append(c)
    return groups


def eval_reader_low(ctx, rid):
    out = []
    clusters = _clusters(ctx)
    for c in ctx.co.values():
        if c["writer_b"] is not False or not _negligible(ctx, rid, c, reads_only=True):
            continue
        cost, source = ctx.instance_cost(c, ctx.cur(c["arn"]))
        if cost is None or cost < ctx.p(rid, "min_projected_usd"):
            continue
        members = clusters.get((c["account_id"], c["region"], c.get("cluster")), [])
        readers = sum(1 for m in members if m["writer_b"] is False)
        out.append(_co_finding(ctx, rid, c, f"Reader of cluster {c.get('cluster') or '?'} ({len(members)} instances, {readers} readers); "
                               f"{_idle_metrics(c)}; projected {_m(cost)} per month ({source})."
                               + (" This is the only reader: removing it removes failover capacity. " if readers <= 1 else " ")
                               + "Review read scaling and failover before any change.", classification="INVESTIGATE", projected=cost,
                               savings_note="Not calculated: availability review required", current=c.get("cls"),
                               action="Review reader capacity"))
    return out


def eval_reader_fleet(ctx, rid):
    out = []
    for (account, region, cluster), members in _clusters(ctx).items():
        readers = [m for m in members if m["writer_b"] is False]
        if len(readers) < ctx.p(rid, "min_readers"):
            continue
        costs = []
        for m in readers:
            r = ctx.cur(m["arn"])
            if r is None or ctx.comp(r, "compute")["full7"] < 7 or m.get("cpu") is None or m["cpu"] >= ctx.p(rid, "max_cpu_pct"):
                break
            costs.append((ctx.projected(r, ("compute",)), m))
        else:
            total = sum(cost for cost, _ in costs)
            if total < ctx.p(rid, "min_projected_usd"):
                continue
            cheapest = min(cost for cost, _ in costs)
            detail = "; ".join(f"{_name(m['arn'])} {_m(cost)} (CPU max {m['cpu']:g}%)" for cost, m in sorted(costs, key=lambda x: -x[0]))
            out.append(_finding(rid, account, region, f"{account}:{region}:cluster:{cluster}", classification="SCENARIO_ONLY",
                                title=f"{RULES[rid]['title']}: {cluster}", projected=total, modeled=cheapest,
                                savings_note="Scenario only: not added to the savings total", resource_type="Aurora cluster readers",
                                logic=f"{len(readers)} readers billed every hour with low CPU, together {_m(total)} per month: {detail}. "
                                      f"Scenario: removing one reader at a time saves between {_m(cheapest)} and {_m(max(c for c, _ in costs))} "
                                      "per month. Requires failover, read-scaling and maintenance review.",
                                action="Review the reader fleet"))
    return out


# ---------------------------------------------------------------------------------------------- Aurora
def _aurora_total(ctx, account, region):
    return sum(sum(m["c7"] for m in r["comp"].values()) for (a, g, _), r in ctx.res.items()
               if a == account and g == region and _aurora(r)) * 30 / 7


def eval_aurora_io(ctx, rid):
    out = []
    for r in ctx.res.values():
        io = ctx.comp(r, "aurora_io")
        if not io["c7"] and not io["p7"]:
            continue
        cost = io["c7"] * 30 / 7
        if cost < ctx.p(rid, "min_projected_usd"):
            continue
        total = _aurora_total(ctx, r["account_id"], r["region"])
        share = cost / total * 100 if total else 0.0
        growth = _growth(io["c7"], io["p7"])
        grew = growth is not None and growth >= ctx.p(rid, "growth_pct") and io["c7"] - io["p7"] >= ctx.p(rid, "min_increase_usd")
        if share < ctx.p(rid, "min_io_share_pct") and not grew:
            continue
        out.append(_finding(rid, r["account_id"], r["region"], r["resource"], arn=r["resource"], classification="COST_SIGNAL",
                            title=f"{RULES[rid]['title']}: {_name(r['resource'])}", projected=cost, resource_type="Aurora cluster",
                            logic=f"Aurora I/O {_m(cost)} per month, {share:.1f}% of {_m(total)} Aurora cost in the account and Region"
                                  + (f"; 7-day growth {growth:.1f}% ({_m(io['c7'] - io['p7'])})" if growth is not None else "")
                                  + ". Evaluate Aurora I/O-Optimized with both pricing models over the same trailing period before any "
                                  "conversion. CUR does not link instance charges to the cluster, so the share uses the account and Region total.",
                            savings_note="Not calculable from billing alone", action="Compare Standard and I/O-Optimized pricing"))
    return out


def _aurora_option(ctx, rid, current, target):
    out = []
    seen = set()
    for c in ctx.co.values():
        key = (c["account_id"], c["region"], c.get("cluster") or c["arn"])
        if key in seen or c["stype"] != current or c["s_type"] != target:
            continue
        now = [c.get(k) for k in ("cl_inst", "cl_stor", "cl_io")]
        then = [c.get(k) for k in ("s_cl_inst", "s_cl_stor", "s_cl_io")]
        if any(v is None for v in now[:2] + then[:2]):
            continue
        seen.add(key)
        members = [m for m in ctx.co.values() if (m["account_id"], m["region"], m.get("cluster") or m["arn"]) == key]
        days = max((ctx.comp(ctx.cur(m["arn"]), n)["d30"] for m in members for n in ("compute", "serverless")), default=0)
        cur_total, new_total = sum(v or 0 for v in now), sum(v or 0 for v in then)
        savings = cur_total - new_total
        if days < min(ctx.p(rid, "min_days"), 30) or savings < ctx.p(rid, "min_savings_usd") \
                or not cur_total or savings / cur_total * 100 < ctx.p(rid, "min_savings_pct"):
            continue
        out.append(_finding(rid, c["account_id"], c["region"], f"{c['account_id']}:{c['region']}:cluster:{key[2]}", classification="SCENARIO_ONLY",
                            title=f"{RULES[rid]['title']}: {key[2]}", projected=cur_total, modeled=savings, resource_type="Aurora cluster",
                            savings_note="Scenario only: not added to the savings total",
                            logic=f"Compute Optimizer cluster estimates ({current} → {target}): instance {_m(now[0])} → {_m(then[0])}, storage "
                                  f"{_m(now[1])} → {_m(then[1])}, I/O {_m(now[2] or 0)} → {_m(then[2] or 0)}; total {_m(cur_total)} → "
                                  f"{_m(new_total)} ({savings / cur_total * 100:.1f}% less). Engine-, Region- and class-specific prices from "
                                  f"Compute Optimizer; CUR shows {days} billed days in the latest 30. The 25% I/O share is only a trigger.",
                            current=current, recommended=target, action="Validate the storage configuration change"))
    return out


def eval_aurora_std_to_io(ctx, rid):
    return _aurora_option(ctx, rid, "aurora", "aurora-iopt1")


def eval_aurora_io_to_std(ctx, rid):
    return _aurora_option(ctx, rid, "aurora-iopt1", "aurora")


def eval_serverless_growth(ctx, rid):
    out = []
    for r in ctx.res.values():
        m = ctx.comp(r, "serverless")
        cost = m["c7"] * 30 / 7
        if not m["c7"] or cost < ctx.p(rid, "min_projected_usd"):
            continue
        growth = _growth(m["c7"], m["p7"])
        grew = growth is not None and growth >= ctx.p(rid, "growth_pct") and m["c7"] - m["p7"] >= ctx.p(rid, "min_increase_usd")
        always = full_days(m, ctx.p(rid, "continuous_days"))
        if not (grew or always):
            continue
        out.append(_finding(rid, r["account_id"], r["region"], r["resource"], arn=r["resource"], classification="COST_SIGNAL",
                            title=f"{RULES[rid]['title']}: {_name(r['resource'])}", projected=cost, resource_type="Aurora Serverless",
                            logic=f"ACU cost {_m(m['c7'])} in the latest 7 days versus {_m(m['p7'])}"
                                  + (f" ({growth:.1f}%)" if growth is not None else "") + f"; {m['u7']:,.1f} ACU-hours; usage in all 24 hours on "
                                  f"{m['full14']} of the latest 14 days. CUR shows ACU cost and timing but not the configured minimum and maximum ACU.",
                            savings_note="Not calculable from billing alone", action="Review the ACU range"))
    return out


def eval_serverless_always_on(ctx, rid):
    out = []
    for r in ctx.res.values():
        m = ctx.comp(r, "serverless")
        env, why = ctx.env(r, rid)
        stats = ctx.acu.get((r["account_id"], r["region"], r["resource"]))
        cost = m["c7"] * 30 / 7
        if env != "nonprod" or not full_days(m, ctx.p(rid, "continuous_days")) or cost < ctx.p(rid, "min_projected_usd") or not stats:
            continue
        mean, sd = _n(stats.get("v1")), _n(stats.get("v4"))
        if not mean or sd is None or sd / mean * 100 > ctx.p(rid, "max_variation_pct"):
            continue
        out.append(_finding(rid, r["account_id"], r["region"], r["resource"], arn=r["resource"], classification="PARTIAL_EVIDENCE",
                            title=f"{RULES[rid]['title']}: {_name(r['resource'])}", projected=cost, resource_type="Aurora Serverless",
                            logic=f"Non-production ({why}); ACU usage in all 24 hours on {m['full14']} of the latest 14 days; hourly ACU mean "
                                  f"{mean:.2f}, P95 {_n(stats.get('v3')) or 0:.2f}, peak {_n(stats.get('v2')) or 0:.2f}, variation "
                                  f"{sd / mean * 100:.1f}%. Review the minimum ACU setting and auto-pause eligibility; the configuration is not visible in CUR.",
                            savings_note="Not calculable from billing alone", action="Review minimum ACU and auto-pause"))
    return out


# ---------------------------------------------------------------------------------------------- backups and snapshots
def _units(ctx):
    """Per account and Region: the summed metrics of each component, and every resource of the unit."""
    units = {}
    for r in ctx.res.values():
        u = units.setdefault((r["account_id"], r["region"]), {"comp": {}, "resources": []})
        u["resources"].append(r)
        for name, m in r["comp"].items():
            u["comp"][name] = _merge(u["comp"][name], m) if name in u["comp"] else m
    return units


def _unit_total(u, field="c7"):
    return sum(m[field] for m in u["comp"].values())


def _sum(u, names, field="c7"):
    return sum((u["comp"].get(n) or EMPTY)[field] for n in names)


def _top(u, names, n=3):
    rows = sorted(((sum(ctx_m["c7"] for k, ctx_m in r["comp"].items() if k in names), r) for r in u["resources"]), key=lambda x: -x[0])
    return ", ".join(f"{_name(r['resource']) if r['resource'] != '#snapshots' else 'snapshots'} {_m(c * 30 / 7)}" for c, r in rows[:n] if c)


def eval_backup_high(ctx, rid):
    out = []
    for (account, region), u in _units(ctx).items():
        cost = _sum(u, BACKUP) * 30 / 7
        total = _unit_total(u) * 30 / 7
        if cost < ctx.p(rid, "min_projected_usd"):
            continue
        growth = _growth(_sum(u, BACKUP, "c14"), _sum(u, BACKUP, "p14"))
        share = cost / total * 100 if total else 0.0
        if not ((growth is not None and growth >= ctx.p(rid, "growth_pct")) or share >= ctx.p(rid, "min_share_pct")):
            continue
        backup, snap = u["comp"].get("backup") or EMPTY, u["comp"].get("snapshot") or EMPTY
        out.append(_finding(rid, account, region, f"{account}:{region}:{rid}", classification="COST_SIGNAL", projected=cost,
                            resource_type="RDS backups (account and Region)",
                            logic=f"Backup and snapshot storage {_m(cost)} per month, {share:.1f}% of {_m(total)} RDS cost; latest 14 days "
                                  f"{_m(_sum(u, BACKUP, 'c14'))} versus {_m(_sum(u, BACKUP, 'p14'))}" + (f" ({growth:.1f}%)" if growth is not None else "")
                                  + f". Backup storage {backup['u14']:,.1f} and snapshot storage {snap['u14']:,.1f} GB-month units in 14 days. "
                                  f"Largest: {_top(u, BACKUP)}. CUR cannot show backup retention settings.",
                            savings_note="Not calculable from billing alone", action="Review retention and manual snapshots"))
    return out


def eval_backup_growth(ctx, rid):
    out = []
    for (account, region), u in _units(ctx).items():
        cost, prev = _sum(u, BACKUP, "c14"), _sum(u, BACKUP, "p14")
        growth, increase = _growth(cost, prev), (cost - prev) * 30 / 14
        parts = [u["comp"].get(n) or EMPTY for n in BACKUP]
        persists = all(m["d7"] >= 7 or not m["c7"] for m in parts) and sum(m["min7"] for m in parts) > prev / 14
        if growth is None or growth < ctx.p(rid, "growth_pct") or increase < ctx.p(rid, "min_increase_usd") or not persists:
            continue
        out.append(_finding(rid, account, region, f"{account}:{region}:{rid}", classification="COST_SIGNAL", projected=_sum(u, BACKUP) * 30 / 7,
                            resource_type="RDS backups (account and Region)",
                            logic=f"Backup and snapshot cost {_m(cost)} in the latest 14 days versus {_m(prev)} ({growth:.1f}%, {_m(increase)} per "
                                  f"month more), and every one of the latest 7 days is above the previous daily average. Largest: {_top(u, BACKUP)}. "
                                  "Review automated retention, manual snapshots and cross-Region backups.",
                            savings_note="Not calculable from billing alone", action="Review backup growth"))
    return out


def _snapshots(ctx):
    for h in ctx.history:
        kind = kind_of(h["resource"])
        if h.get("part") == "all" and kind in ("snapshot", "cluster-snapshot"):
            yield h, kind, h["resource"].split(f":{kind}:", 1)[-1]


def _months(first_period, last_period):
    y1, m1 = map(int, first_period.split("-"))
    y2, m2 = map(int, last_period.split("-"))
    return (y2 - y1) * 12 + m2 - m1 + 1


def eval_aged_snapshot(ctx, rid):
    out = []
    oldest = min((h["first_period"] for h in ctx.history), default=None)
    for h, kind, name in _snapshots(ctx):
        if name.startswith(("rds:", "awsbackup:")) or not h.get("first_day"):
            continue
        age = (ctx.through - date.fromisoformat(h["first_day"])).days + 1
        cost = _n(h.get("cost30")) or 0.0
        recurring = int(_n(h.get("periods")) or 0) >= _months(h["first_period"], ctx.through.isoformat()[:7])
        if age < ctx.p(rid, "min_age_days") or cost < ctx.p(rid, "min_projected_usd") or not recurring:
            continue
        lower = " (lower bound: billing history starts then)" if h["first_period"] == oldest else ""
        out.append(_finding(rid, h["account_id"], h["region"], h["resource"], arn=h["resource"], classification="AGE_IN_BILLING_DATA",
                            title=f"{RULES[rid]['title']}: {name}", projected=cost, resource_type="RDS manual snapshot",
                            logic=f"Manual {kind} billed every month since {h['first_day']}{lower}: {age} days in billing data; "
                                  f"{_m(cost)} in the latest 30 days. Not a statement that it is safe to delete: validate compliance, legal hold, "
                                  "disaster recovery and application dependency first.",
                            savings_note="Not calculated: deletion needs retention validation", action="Validate retention requirements"))
    return out


def eval_orphan_snapshot(ctx, rid):
    out = []
    active = {}
    for h in ctx.history:
        if h.get("part") == "all" and kind_of(h["resource"]) in ("db", "cluster") and (_n(h.get("cost30")) or 0) > 0:
            active.setdefault((h["account_id"], h["region"]), set()).add(_name(h["resource"]).lower())
    for h, kind, name in _snapshots(ctx):
        if name.startswith("awsbackup:") or not h.get("first_day"):
            continue
        age = (ctx.through - date.fromisoformat(h["first_day"])).days + 1
        cost = _n(h.get("cost30")) or 0.0
        if age < ctx.p(rid, "min_age_days") or cost < ctx.p(rid, "min_projected_usd") or not (_n(h.get("cost7")) or 0) > 0:
            continue
        source = re.sub(r"-\d{4}-\d{2}-\d{2}-\d{2}-\d{2}$", "", name.removeprefix("rds:")).lower()
        dbs = active.get((h["account_id"], h["region"]), set())
        if source in dbs or any(len(db) >= 4 and db in name.lower() for db in dbs):
            continue
        out.append(_finding(rid, h["account_id"], h["region"], h["resource"], arn=h["resource"], classification="PARTIAL_EVIDENCE",
                            title=f"{RULES[rid]['title']}: {name}", projected=cost, resource_type="RDS snapshot",
                            logic=f"{kind} billed since {h['first_day']} ({age} days) at {_m(cost)} per month; no database billed in the latest "
                                  "30 days in this account and Region has a matching identifier. Absence in CUR does not prove the snapshot is "
                                  "orphaned (cluster ARNs in CUR carry resource IDs, not names). AWS Backup snapshots are excluded.",
                            savings_note="Not calculated: ownership not confirmed", action="Confirm the snapshot owner"))
    return out


def _pairs(ctx, component):
    """Per account, source Region and destination Region: summed metrics of one component's sub-keys."""
    pairs = {}
    for r in ctx.res.values():
        for (comp, sub), m in r["subs"].items():
            if comp == component:
                key = (r["account_id"], r["region"], sub)
                pairs[key] = _merge(pairs[key], m) if key in pairs else m
    return pairs


def eval_cross_region_backup(ctx, rid):
    out = []
    for (account, region, dest), m in _pairs(ctx, "backup_cross_region").items():
        cost = m["c7"] * 30 / 7
        growth = _growth(m["c7"], m["p7"])
        grew = growth is not None and growth >= ctx.p(rid, "growth_pct") and m["c7"] - m["p7"] >= ctx.p(rid, "min_increase_usd")
        if cost < ctx.p(rid, "min_projected_usd") or not (grew or m["d30"] >= min(ctx.p(rid, "continuous_days"), 30)):
            continue
        out.append(_finding(rid, account, region, f"{account}:{region}:{dest}:{rid}", classification="PARTIAL_EVIDENCE", projected=cost,
                            resource_type="Cross-Region backup", title=f"{RULES[rid]['title']}: {region} → {dest or '?'}",
                            logic=f"Cross-Region backup and copy charges {region} → {dest or 'destination not in CUR'}: {_m(m['c7'])} in the latest "
                                  f"7 days versus {_m(m['p7'])}; billed on {m['d30']} of the latest 30 days. Storage in the destination Region and "
                                  "transfer are separate CUR lines; matching is by billing label.",
                            savings_note="Not calculable from billing alone", action="Review cross-Region backup needs"))
    return out


def eval_snapshot_export(ctx, rid):
    out = []
    for (account, region), u in _units(ctx).items():
        m = u["comp"].get("snapshot_export")
        if not m or not m["c7"]:
            continue
        cost, growth = m["c7"] * 30 / 7, _growth(m["c7"], m["p7"])
        if cost < ctx.p(rid, "min_projected_usd") or not ((growth is not None and growth >= ctx.p(rid, "growth_pct"))
                                                         or m["d30"] >= ctx.p(rid, "min_export_days")):
            continue
        out.append(_finding(rid, account, region, f"{account}:{region}:{rid}", classification="INVESTIGATE", projected=cost,
                            resource_type="RDS snapshot export",
                            logic=f"Snapshot export {_m(m['c7'])} in the latest 7 days versus {_m(m['p7'])}; exports on {m['d30']} of the latest 30 "
                                  "days. S3 storage of the exports is billed under S3 and is not attributed; CUR cannot show whether each export is required.",
                            savings_note="Not calculable from billing alone", action="Review the export schedule"))
    return out


# ---------------------------------------------------------------------------------------------- commitments
def _commit_groups(ctx):
    groups = {}
    for r in _db(ctx):
        m = ctx.comp(r, "compute")
        if not (m["c30"] or m["cov30u"]):
            continue
        a = r["attrs"]
        key = (a.get("engine") or "?", r["region"], a.get("family") or "?", a.get("deployment") or "?")
        groups.setdefault(key, []).append((r, m))
    return groups


def eval_commitment_candidate(ctx, rid):
    out = []
    first_ok = (ctx.through - timedelta(days=59)).isoformat()
    for (engine, region, family, deployment), members in _commit_groups(ctx).items():
        eligible = []
        for r, m in members:
            change = abs(m["od30"] - m["od30b"]) / m["od30b"] * 100 if m["od30b"] else None
            if (m["first_day"] and m["first_day"] <= first_ok and m["h60"] / (60 * 24) * 100 >= ctx.p(rid, "min_active_hours_pct")
                    and change is not None and change <= ctx.p(rid, "max_change_pct") and m["od30"] > 0):
                eligible.append((r, m))
        cost = sum(m["od30"] for _, m in eligible)
        if cost < ctx.p(rid, "min_projected_usd"):
            continue
        accounts = sorted({r["account_id"] for r, _ in eligible})
        main = max(eligible, key=lambda x: x[1]["od30"])[0]
        out.append(_finding(rid, main["account_id"], region, f"commitment:{engine}:{region}:{family}:{deployment}", classification="COMMITMENT_SCENARIO",
                            title=f"{RULES[rid]['title']}: {engine} {family} {deployment} in {region}", projected=cost,
                            resource_type="RDS commitment group",
                            logic=f"{len(eligible)} instances in {len(accounts)} account(s) ({', '.join(accounts)}) ran On-Demand in at least "
                                  f"{ctx.p(rid, 'min_active_hours_pct'):g}% of the latest 60 days' hours with stable cost; On-Demand "
                                  f"{_m(cost)} in the latest 30 days. Reserved DB Instance or Database Savings Plans pricing and eligibility "
                                  "are not connected, so savings are not modelled; see the Cost Explorer commitments view.",
                            savings_note="Not modelled: commitment pricing not connected", action="Evaluate a commitment"))
    return out


def eval_coverage(ctx, rid):
    out = []
    for (engine, region, family, deployment), members in _commit_groups(ctx).items():
        stable = [(r, m) for r, m in members if m["d30"] >= min(ctx.p(rid, "continuous_days"), 30)]
        units, covered = sum(m["nu30"] for _, m in stable), sum(m["covnu30"] for _, m in stable)
        od = sum(m["od30"] for _, m in stable)
        if not units or od < ctx.p(rid, "min_projected_usd"):
            continue
        coverage = covered / units * 100
        if coverage >= ctx.p(rid, "target_coverage_pct"):
            continue
        main = max(stable, key=lambda x: x[1]["od30"])[0]
        out.append(_finding(rid, main["account_id"], region, f"coverage:{engine}:{region}:{family}:{deployment}", classification="INVESTIGATE",
                            title=f"{RULES[rid]['title']}: {engine} {family} {deployment} in {region} ({coverage:.0f}%)", projected=od,
                            resource_type="RDS reservation coverage",
                            logic=f"Reserved coverage {coverage:.1f}% of normalized usage over the latest 30 days ({covered:,.0f} of {units:,.0f} "
                                  f"normalized units; {units - covered:,.0f} uncovered); eligible On-Demand spend {_m(od)}. No purchase is "
                                  "recommended from CUR alone: validate pricing and commitment eligibility.",
                            savings_note="Not modelled: commitment pricing not connected", action="Review reservation coverage"))
    return out


def _complete_period(ctx, rows):
    """Latest complete billing period in the reservation rows (the current month is complete only on its last day)."""
    month = ctx.through.isoformat()[:7]
    last_day = (ctx.through + timedelta(days=1)).month != ctx.through.month
    periods = sorted({r["bp"] for r in rows if r["bp"] < month or (r["bp"] == month and last_day)})
    return periods[-1] if periods else None


def eval_reservation_utilization(ctx, rid):
    out = []
    period = _complete_period(ctx, ctx.reservations)
    for r in (x for x in ctx.reservations if x["bp"] == period):
        units, unused, unused_cost = _n(r.get("units")), _n(r.get("unused")), _n(r.get("unused_cost"))
        if unused_cost is None or unused_cost < ctx.p(rid, "min_unused_usd"):
            continue
        if units:
            utilization = (units - (unused or 0)) / units * 100
            if utilization >= ctx.p(rid, "min_utilization_pct"):
                continue
            classification, text = "INVESTIGATE", f"utilization {utilization:.1f}% ({units - (unused or 0):,.0f} of {units:,.0f} reserved hours used)"
        else:
            classification, text = "PARTIAL_EVIDENCE", "reserved quantity not reconstructable from CUR"
        out.append(_finding(rid, r["account_id"], r["region"], r["arn"], arn=r["arn"], classification=classification, projected=unused_cost,
                            title=f"{RULES[rid]['title']}: {_name(r['arn'])}", resource_type="RDS reservation",
                            logic=f"Billing period {period}: {text}; unused reservation cost {_m(unused_cost)} ({r.get('usage_type') or '?'}). "
                                  "Coverage and utilization are reported separately.",
                            savings_note="Not a resource saving: unused commitment", action="Review reservation fit"))
    return out


def eval_reservation_expiry(ctx, rid):
    out = []
    dated = [r for r in ctx.reservations if (r.get("end_time") or "")[:10]]
    if ctx.reservations and not dated:
        ctx.notes.append("rds-reservation-expiration-risk not evaluated: CUR has no reservation end dates.")
    for r in {x["arn"]: x for x in sorted(dated, key=lambda x: x["bp"])}.values():
        try:
            end = date.fromisoformat(r["end_time"][:10])
        except ValueError:
            continue
        left = (end - ctx.through).days
        od, eff, u7, p7 = (_n(r.get(k)) or 0.0 for k in ("od30", "eff30", "u7", "p7"))
        stable = p7 > 0 and abs(u7 - p7) / p7 * 100 <= ctx.p(rid, "max_change_pct")
        if not 0 <= left <= ctx.p(rid, "horizon_days") or not stable or od - eff < ctx.p(rid, "min_increase_usd"):
            continue
        bucket = 30 if left <= 30 else 60 if left <= 60 else 90
        out.append(_finding(rid, r["account_id"], r["region"], r["arn"], arn=r["arn"], classification="INVESTIGATE", projected=od - eff,
                            title=f"{RULES[rid]['title']} within {bucket} days: {_name(r['arn'])}", resource_type="RDS reservation",
                            logic=f"Ends {end} ({left} days); covered usage stable week over week; On-Demand equivalent {_m(od)} versus effective "
                                  f"{_m(eff)} over the latest 30 days, so about {_m(od - eff)} more per month after expiry.",
                            savings_note="Planning finding: cost increase after expiry", action="Plan renewal or replacement"))
    return out


# ---------------------------------------------------------------------------------------------- Extended Support, monitoring, proxy
def eval_extended_support(ctx, rid):
    out = []
    first = {(h["account_id"], h["region"], h["resource"]): h["first_day"] for h in ctx.history if h.get("part") == "extended_support"}
    for r in ctx.res.values():
        m = ctx.comp(r, "extended_support")
        cost = m["c7"] * 30 / 7
        if not m["c7"] or cost < ctx.p(rid, "min_projected_usd"):
            continue
        a = r["attrs"]
        since = first.get((r["account_id"], r["region"], r["resource"])) or m["first_day"]
        out.append(_finding(rid, r["account_id"], r["region"], r["resource"], arn=r["resource"] if r["resource"].startswith("arn:") else None,
                            classification="COST_SIGNAL", title=f"{RULES[rid]['title']}: {_name(r['resource']) or 'unattributed'}", projected=cost,
                            logic=f"{a.get('engine') or 'Engine unknown'}" + (f" {a['major']}" if a.get("major") else "")
                                  + f": Extended Support {_m(cost)} per month ({_m(cost * 12)} per year), first billed {since or 'unknown'}. "
                                  "Plan an engine upgrade; do not upgrade without compatibility testing.",
                            savings_note="Avoidable after an upgrade; not counted until the upgrade is planned", action="Plan an engine upgrade"))
    return out


def eval_extended_support_growth(ctx, rid):
    out = []
    recent = (ctx.through - timedelta(days=6)).isoformat()
    new = {}
    for h in ctx.history:
        if h.get("part") == "extended_support" and (h.get("first_day") or "") >= recent:
            new.setdefault((h["account_id"], h["region"]), []).append(_name(h["resource"]))
    for (account, region), u in _units(ctx).items():
        m = u["comp"].get("extended_support")
        if not m:
            continue
        annual = m["c7"] * 30 / 7 * 12
        growth = _growth(m["c7"], m["p7"])
        grew = growth is not None and growth >= ctx.p(rid, "growth_pct") and m["c7"] - m["p7"] >= ctx.p(rid, "min_increase_usd")
        started = new.get((account, region), [])
        if annual <= ctx.p(rid, "min_annual_usd") or not (grew or started):
            continue
        out.append(_finding(rid, account, region, f"{account}:{region}:{rid}", classification="COST_AND_TECHNICAL_DEBT", projected=annual / 12,
                            resource_type="Extended Support (account and Region)",
                            logic=f"Extended Support {_m(m['c7'])} in the latest 7 days versus {_m(m['p7'])}"
                                  + (f" ({growth:.1f}%)" if growth is not None else "") + f"; {_m(annual)} per year"
                                  + (f"; newly charged: {', '.join(started)}" if started else "") + ".",
                            savings_note="Not counted: requires engine upgrades", action="Plan engine upgrades"))
    return out


def _nonprod_share(ctx, rid, component):
    total = nonprod = 0.0
    for r in ctx.res.values():
        cost = ctx.comp(r, component)["c7"]
        total += cost
        if ctx.env(r, rid)[0] == "nonprod":
            nonprod += cost
    return nonprod / total * 100 if total else 0.0


def eval_performance_insights(ctx, rid):
    out = []
    for r in ctx.res.values():
        m = ctx.comp(r, "performance_insights")
        cost = m["c7"] * 30 / 7
        if not m["c7"] or cost < ctx.p(rid, "min_projected_usd"):
            continue
        growth = _growth(m["c7"], m["p7"])
        grew = growth is not None and growth >= ctx.p(rid, "growth_pct") and m["c7"] - m["p7"] >= ctx.p(rid, "min_increase_usd")
        env, why = ctx.env(r, rid)
        persistent = env == "nonprod" and m["d30"] >= min(ctx.p(rid, "continuous_days"), 30)
        if not (grew or persistent):
            continue
        out.append(_finding(rid, r["account_id"], r["region"], r["resource"] or f"{r['account_id']}:{r['region']}:{rid}", classification="COST_SIGNAL",
                            title=f"{RULES[rid]['title']}: {_name(r['resource']) or 'account and Region'}", projected=cost, resource_type="Performance Insights",
                            logic=f"Paid Performance Insights {_m(m['c7'])} in the latest 7 days versus {_m(m['p7'])}; billed on {m['d30']} of the "
                                  f"latest 30 days; environment {env} ({why}). Do not disable it on cost alone: Compute Optimizer can use it for "
                                  "vCPU-reduction recommendations.", savings_note="Not calculable from billing alone",
                            action="Review the Performance Insights retention tier"))
    return out


def eval_database_insights(ctx, rid):
    out = []
    share = _nonprod_share(ctx, rid, "database_insights")
    for (account, region), u in _units(ctx).items():
        m = u["comp"].get("database_insights")
        if not m or m["c7"] * 30 / 7 < ctx.p(rid, "min_projected_usd"):
            continue
        growth = _growth(m["c7"], m["p7"])
        grew = growth is not None and growth >= ctx.p(rid, "growth_pct") and m["c7"] - m["p7"] >= ctx.p(rid, "min_increase_usd")
        if not (grew or share >= ctx.p(rid, "non_prod_share_pct")):
            continue
        parts = {}
        for r in u["resources"]:
            for (comp, sub), sm in r["subs"].items():
                if comp == "database_insights":
                    parts[sub] = parts.get(sub, 0.0) + sm["c7"] * 30 / 7
        out.append(_finding(rid, account, region, f"{account}:{region}:{rid}", classification="COST_SIGNAL", projected=m["c7"] * 30 / 7,
                            resource_type="Database Insights (account and Region)",
                            logic=f"Database Insights {_m(m['c7'])} in the latest 7 days versus {_m(m['p7'])}; vCPU-hours {_m(parts.get('vcpu', 0))} "
                                  f"and ACU-hours {_m(parts.get('acu', 0))} per month; non-production is {share:.1f}% of all Database Insights cost. "
                                  "The same usage also appears in the CloudWatch rule cloudwatch-database-insights-cost.",
                            savings_note="Not calculable from billing alone", action="Review Database Insights mode per database"))
    return out


def eval_enhanced_monitoring(ctx, rid):
    out = []
    share = _nonprod_share(ctx, rid, "enhanced_monitoring")
    for (account, region), u in _units(ctx).items():
        m = u["comp"].get("enhanced_monitoring")
        if not m or m["c7"] * 30 / 7 < ctx.p(rid, "min_projected_usd"):
            continue
        growth = _growth(m["c7"], m["p7"])
        if not ((growth is not None and growth >= ctx.p(rid, "growth_pct")) or share >= ctx.p(rid, "non_prod_share_pct")):
            continue
        out.append(_finding(rid, account, region, f"{account}:{region}:{rid}", classification="PARTIAL_EVIDENCE", projected=m["c7"] * 30 / 7,
                            resource_type="Enhanced Monitoring (account and Region)",
                            logic=f"RDSOSMetrics log group {_m(m['c7'])} in the latest 7 days versus {_m(m['p7'])}"
                                  + (f" ({growth:.1f}%)" if growth is not None else "") + f"; non-production {share:.1f}% of the total. "
                                  "CUR cannot show the configured monitoring interval.",
                            savings_note="Not calculable from billing alone", action="Review Enhanced Monitoring intervals"))
    return out


def _compute(u):
    return _sum(u, ("compute", "serverless")) * 30 / 7


def eval_proxy_low(ctx, rid):
    out = []
    units = _units(ctx)
    for r in ctx.res.values():
        m = ctx.comp(r, "proxy")
        cost = m["c7"] * 30 / 7
        compute = _compute(units[(r["account_id"], r["region"])])
        if not m["c7"] or cost < ctx.p(rid, "min_projected_usd") or m["d30"] < min(ctx.p(rid, "continuous_days"), 30) \
                or compute > ctx.p(rid, "max_database_compute_usd"):
            continue
        out.append(_finding(rid, r["account_id"], r["region"], r["resource"] or f"{r['account_id']}:{r['region']}:{rid}",
                            classification="PARTIAL_EVIDENCE", title=f"{RULES[rid]['title']}: {_name(r['resource']) or 'proxy'}", projected=cost,
                            resource_type="RDS Proxy", logic=f"Proxy charges on {m['d30']} of the latest 30 days ({_m(cost)} per month) while database "
                            f"compute in the account and Region is {_m(compute)} per month. CUR cannot prove the proxy has no active connections.",
                            savings_note="Not calculated: connections not visible", action="Confirm proxy usage"))
    return out


def eval_proxy_high(ctx, rid):
    out = []
    units = _units(ctx)
    for r in ctx.res.values():
        m = ctx.comp(r, "proxy")
        cost = m["c7"] * 30 / 7
        if not m["c7"] or cost < ctx.p(rid, "min_projected_usd"):
            continue
        compute = _compute(units[(r["account_id"], r["region"])])
        growth = _growth(m["c7"], m["p7"])
        grew = growth is not None and growth >= ctx.p(rid, "growth_pct") and m["c7"] - m["p7"] >= ctx.p(rid, "min_increase_usd")
        share = cost / compute * 100 if compute else None
        if not (grew or (share is not None and share >= ctx.p(rid, "min_compute_share_pct"))):
            continue
        out.append(_finding(rid, r["account_id"], r["region"], r["resource"] or f"{r['account_id']}:{r['region']}:{rid}", classification="COST_SIGNAL",
                            title=f"{RULES[rid]['title']}: {_name(r['resource']) or 'proxy'}", projected=cost, resource_type="RDS Proxy",
                            logic=f"Proxy {_m(m['c7'])} in the latest 7 days versus {_m(m['p7'])}; "
                                  + (f"{share:.1f}% of {_m(compute)} RDS compute per month" if share is not None else "no RDS compute in the account and Region")
                                  + ". Review connection-pooling requirements and application adoption.",
                            savings_note="Not calculable from billing alone", action="Review connection pooling needs"))
    return out


# ---------------------------------------------------------------------------------------------- transfer and licensing
def eval_transfer(ctx, rid):
    out = []
    units = _units(ctx)
    for r in ctx.res.values():
        u = units[(r["account_id"], r["region"])]
        total = _unit_total(u) * 30 / 7
        transfer_share = _sum(u, TRANSFER) * 30 / 7 / total * 100 if total else 0.0
        for name in TRANSFER:
            m = ctx.comp(r, name)
            cost = m["c7"] * 30 / 7
            if not m["c7"] or cost < ctx.p(rid, "min_projected_usd"):
                continue
            growth = _growth(m["c7"], m["p7"])
            grew = growth is not None and growth >= ctx.p(rid, "growth_pct") and m["c7"] - m["p7"] >= ctx.p(rid, "min_increase_usd")
            if not (grew or transfer_share >= ctx.p(rid, "min_share_pct")):
                continue
            out.append(_finding(rid, r["account_id"], r["region"], f"{r['resource'] or r['account_id'] + ':' + r['region']}:{name}",
                                arn=r["resource"] if r["resource"].startswith("arn:") else None, classification="COST_SIGNAL", projected=cost,
                                title=f"{LABEL[name]}: {_name(r['resource']) or 'unattributed'}", resource_type="RDS data transfer",
                                logic=f"{LABEL[name]} {_m(m['c7'])} in the latest 7 days versus {_m(m['p7'])}; data transfer is {transfer_share:.1f}% "
                                      "of RDS cost in the account and Region. The traffic cause is not assumed without application and topology data.",
                                savings_note="Not calculable from billing alone", action="Review the traffic path"))
    return out


def eval_cross_region_replica(ctx, rid):
    out = []
    units = _units(ctx)
    for (account, region, dest), m in _pairs(ctx, "transfer_inter_region").items():
        growth = _growth(m["c7"], m["p7"])
        dest_compute = _compute(units.get((account, dest)) or {"comp": {}})
        combined = m["c7"] * 30 / 7 + dest_compute
        if m["d30"] < min(ctx.p(rid, "continuous_days"), 30) or growth is None or growth < ctx.p(rid, "growth_pct") \
                or combined < ctx.p(rid, "min_projected_usd"):
            continue
        out.append(_finding(rid, account, region, f"{account}:{region}:{dest}:{rid}", classification="ARCHITECTURE_REVIEW", projected=combined,
                            title=f"{RULES[rid]['title']}: {region} → {dest}", resource_type="Cross-Region replication",
                            logic=f"Inter-Region transfer {region} → {dest}: {_m(m['c7'])} in the latest 7 days versus {_m(m['p7'])} ({growth:.1f}%), "
                                  f"billed on {m['d30']} of 30 days; RDS compute in {dest} for this account {_m(dest_compute)} per month (may include "
                                  "replicas; CUR does not show the replica role). Do not remove replication without a disaster-recovery review.",
                            savings_note="Not calculable from billing alone", action="Review the replication design"))
    return out


def eval_license(ctx, rid):
    out = []
    groups = {}
    for r in _db(ctx):
        a = r["attrs"]
        if "license included" in (a.get("license") or "").lower():
            groups.setdefault((a.get("engine") or "?", a.get("edition") or "", a.get("cls") or "?", a.get("deployment") or "?"), []).append(r)
    for (engine, edition, cls, deployment), members in groups.items():
        cost = sum(ctx.projected(r, ("compute",)) for r in members)
        c7, p7 = sum(ctx.comp(r, "compute")["c7"] for r in members), sum(ctx.comp(r, "compute")["p7"] for r in members)
        if cost < ctx.p(rid, "min_projected_usd"):
            continue
        growth = _growth(c7, p7)
        grew = growth is not None and growth >= ctx.p(rid, "growth_pct") and c7 - p7 >= ctx.p(rid, "min_increase_usd")
        options = [c for c in (ctx.co.get(r["resource"].lower()) for r in members)
                   if c and c.get("rec_cls") and c["rec_cls"] != c.get("cls") and (co_instance_savings(c)[0] or 0) > 0]
        if not (grew or options):
            continue
        main = max(members, key=lambda r: ctx.comp(r, "compute")["c7"])
        out.append(_finding(rid, main["account_id"], main["region"], f"license:{engine}:{edition}:{cls}:{deployment}:{main['region']}",
                            classification="COST_SIGNAL", title=f"{RULES[rid]['title']}: {engine} {edition} {cls}".strip(), projected=cost,
                            resource_type="License-included RDS",
                            logic=f"{len(members)} license-included instance(s) ({deployment}) at {_m(cost)} per month; 7-day cost {_m(c7)} versus "
                                  f"{_m(p7)}; {len(options)} with a lower-cost Compute Optimizer option. CUR does not split the license portion "
                                  "of license-included instance hours.",
                            savings_note="Not calculable from billing alone", action="Review the licensing model with the license owner"))
    return out


def eval_graviton(ctx, rid):
    out = []
    for c in ctx.co.values():
        if not graviton(c.get("rec_cls")) or graviton(c.get("cls")) or c["rec_risk_n"] is None or c["rec_risk_n"] > ctx.p(rid, "max_performance_risk"):
            continue
        savings, pct, source = co_instance_savings(c)
        if savings is None or not (savings >= ctx.p(rid, "min_savings_usd") or (pct or 0) >= ctx.p(rid, "min_savings_pct")):
            continue
        cost, _ = ctx.instance_cost(c, ctx.cur(c["arn"]))
        out.append(_co_finding(ctx, rid, c, f"{_co_describe(c)} → Graviton {c['rec_cls']} (risk {c.get('rec_risk')}); savings {_m(savings)} "
                               f"({(pct or 0):.1f}%) from {source}. CPU architecture preference: {c.get('arch') or 'default'}. Compute Optimizer "
                               "proposes only classes the engine version supports; extension, driver and workload testing is still required.",
                               classification="FULL", projected=cost, savings=savings, savings_note=source, current=c.get("cls"),
                               recommended=c["rec_cls"], confidence="high", action="Test and move to Graviton"))
    return out


def eval_previous_generation(ctx, rid):
    out = []
    for c in ctx.co.values():
        r = ctx.cur(c["arn"])
        old = (r is not None and (r["attrs"].get("generation") or "").lower() == "no") or c.get("newgen") is True
        if not old or not c.get("rec_cls") or c["rec_cls"] == c.get("cls") or c["rec_risk_n"] is None \
                or c["rec_risk_n"] > ctx.p(rid, "max_performance_risk"):
            continue
        savings, pct, source = co_instance_savings(c)
        if savings is None or not (savings >= ctx.p(rid, "min_savings_usd") or (pct or 0) >= ctx.p(rid, "min_savings_pct")):
            continue
        cost, _ = ctx.instance_cost(c, r)
        out.append(_co_finding(ctx, rid, c, f"Previous-generation {_co_describe(c)} → {c['rec_cls']} (risk {c.get('rec_risk')}); savings "
                               f"{_m(savings)} ({(pct or 0):.1f}%) from {source}.", classification="FULL", projected=cost, savings=savings,
                               savings_note=source, current=c.get("cls"), recommended=c["rec_cls"], confidence="high",
                               action="Move to a current-generation class"))
    return out


# ---------------------------------------------------------------------------------------------- cost behaviour
def eval_cost_growth(ctx, rid):
    out = []
    for (account, region), u in _units(ctx).items():
        cost, prev = _unit_total(u), _unit_total(u, "p7")
        growth = _growth(cost, prev)
        if cost * 30 / 7 < ctx.p(rid, "min_projected_usd") or growth is None or growth < ctx.p(rid, "growth_pct") \
                or cost - prev < ctx.p(rid, "min_increase_usd"):
            continue
        groups = {}
        for name, m in u["comp"].items():
            g = groups.setdefault(GROWTH_GROUP.get(name, "Other"), [0.0, 0.0])
            g[0] += m["c7"]
            g[1] += m["p7"]
        parts = "; ".join(f"{g}: {_m(a)} vs {_m(b)}" for g, (a, b) in sorted(groups.items(), key=lambda x: -(x[1][0] - x[1][1])) if a or b)
        out.append(_finding(rid, account, region, f"{account}:{region}:{rid}", classification="COST_SIGNAL", projected=cost * 30 / 7,
                            resource_type="RDS (account and Region)",
                            logic=f"Latest 7 days {_m(cost)} versus {_m(prev)} ({growth:.1f}%, {_m(cost - prev)} more). By component (latest vs "
                                  f"previous): {parts}.", savings_note="Not calculable from billing alone", action="Investigate the growth"))
    return out


def eval_spike(ctx, rid):
    out = []
    runs = {}
    for row in sorted(ctx.spikes, key=lambda x: (x["account_id"], x["region"], x["k"], x["hr"])):
        runs.setdefault((row["account_id"], row["region"], row["k"]), []).append(row)
    need = ctx.p(rid, "min_consecutive_hours")
    for (account, region, comp), rows in runs.items():
        best, current, last = [], [], None
        for row in rows:
            hour = _hour(row["hr"])
            current = current + [row] if last is not None and hour - last == timedelta(hours=1) else [row]
            last = hour
            if len(current) > len(best):
                best = current
        if len(best) < need:
            continue
        cost, base = sum(_n(r["v1"]) or 0 for r in best), sum(_n(r["v2"]) or 0 for r in best)
        out.append(_finding(rid, account, region, f"{account}:{region}:{comp}:{best[0]['hr'][:13]}", classification="COST_SIGNAL",
                            projected=None, title=f"{RULES[rid]['title']}: {LABEL.get(comp, comp)}", resource_type="RDS hourly cost",
                            logic=f"{len(best)} consecutive hours from {best[0]['hr'][:16]} to {best[-1]['hr'][:16]} UTC: {_m(cost)} versus a "
                                  f"same-hour 28-day baseline of {_m(base)} ({_m(cost - base)} above). Driving component: {LABEL.get(comp, comp)}.",
                            savings_note="Not calculable from billing alone", action="Investigate the spike"))
    return out


def _hour(text):
    from datetime import datetime
    return datetime.fromisoformat(text[:19].replace(" ", "T"))


def eval_new_resource(ctx, rid):
    out = []
    since = ctx.through - timedelta(days=ctx.p(rid, "new_within_days") - 1)
    earliest = min((h["first_day"] for h in ctx.history if h.get("first_day")), default=None)
    for h in ctx.history:
        if h.get("part") != "all" or kind_of(h["resource"]) not in ("db", "cluster", "db-proxy") or not h.get("first_day"):
            continue
        first = date.fromisoformat(h["first_day"])
        if first < since or earliest is None or (first - date.fromisoformat(earliest)).days < ctx.p(rid, "history_days"):
            continue
        r = ctx.res.get((h["account_id"], h["region"], h["resource"]))
        hours = max((m["h14"] for m in (r or {}).get("comp", {}).values()), default=0)
        days = min(7, (ctx.through - first).days + 1)
        cost = sum(m["c7"] for m in (r or {}).get("comp", {}).values()) / days * 30 if days else 0.0
        if hours < ctx.p(rid, "min_hours") or cost < ctx.p(rid, "min_projected_usd"):
            continue
        out.append(_finding(rid, h["account_id"], h["region"], h["resource"], arn=h["resource"], classification="NEW_COST_DRIVER",
                            title=f"{RULES[rid]['title']}: {_name(h['resource'])}", projected=cost,
                            logic=f"First billed {first} with no billing in the preceding {ctx.p(rid, 'history_days'):g} days; {hours} billed hours; "
                                  f"projected {_m(cost)} per month at the current rate. A new database is not classified as waste.",
                            savings_note="Not a saving: new cost driver", action="Confirm the owner and budget"))
    return out


def eval_allocation(ctx, rid):
    if not ctx.tags:
        ctx.notes.append("rds-cost-allocation-gap not evaluated: CUR resource_tags is not a map column.")
        return []
    units = _units(ctx)
    total = sum(_unit_total(u) for u in units.values())
    untagged = total - sum(_sum(u, list(u["comp"]), "t_all") for u in units.values())
    if not total or not (untagged * 30 / 7 >= ctx.p(rid, "min_projected_usd") or untagged / total * 100 >= ctx.p(rid, "min_share_pct")):
        return []
    missing = {n: total - sum(_sum(u, list(u["comp"]), f"t_{n}") for u in units.values()) for n in ALLOCATION}
    by_unit = sorted(((_unit_total(u) - _sum(u, list(u["comp"]), "t_all"), key) for key, u in units.items()), reverse=True)
    worst = sorted(((sum(m["c7"] - m["t_all"] for m in r["comp"].values()), r) for r in ctx.res.values()), key=lambda x: -x[0])[:10]
    units_text = ", ".join(f"{account}/{region} {_m(c * 30 / 7)}" for c, (account, region) in by_unit[:10] if c > 0)
    listed = ", ".join(f"{_name(r['resource']) or 'unattributed'} ({r['account_id']}, {r['region']}, {r['attrs'].get('engine') or '?'}) "
                       f"{_m(c * 30 / 7)}" for c, r in worst if c > 0)
    return [_finding(rid, "", "", f"rds:{rid}", classification="COST_SIGNAL", projected=untagged * 30 / 7, resource_type="RDS cost allocation",
                     title=f"{RULES[rid]['title']}: {_m(untagged * 30 / 7)} per month ({untagged / total * 100:.0f}%)",
                     logic=f"{_m(untagged * 30 / 7)} per month ({untagged / total * 100:.1f}% of {_m(total * 30 / 7)} RDS cost) lacks at least one "
                           "required tag. Missing per tag (monthly): " + ", ".join(f"{n.replace('_', ' ')} {_m(v * 30 / 7)}" for n, v in missing.items())
                           + f". By account/Region: {units_text}. Largest resources: {listed}.",
                     savings_note="Not a saving: governance finding", action="Tag the resources")]


def eval_resource_id_gap(ctx, rid):
    out = []
    for (account, region), u in _units(ctx).items():
        total = _unit_total(u)
        attributed = sum(sum(m["c7"] for m in r["comp"].values()) for r in u["resources"] if r["resource"])
        coverage = attributed / total * 100 if total else None
        if coverage is None or total * 30 / 7 < ctx.p(rid, "min_projected_usd") or coverage >= ctx.p(rid, "min_coverage_pct"):
            continue
        out.append(_finding(rid, account, region, f"{account}:{region}:{rid}", classification="PARTIAL_EVIDENCE", projected=total * 30 / 7,
                            resource_type="RDS resource attribution",
                            logic=f"Latest 7 days {_m(total)}: attributed {_m(attributed)}, unattributed {_m(total - attributed)}; coverage {coverage:.1f}%.",
                            savings_note="Not a saving: data-quality finding", action="Review billing attribution"))
    return out


def eval_co_coverage(ctx, rid):
    billed = [r for r in _db(ctx) if ctx.comp(r, "compute")["c7"] or ctx.comp(r, "serverless")["c7"]]
    if not billed or ctx.co_error:
        return []
    covered = [r for r in billed if r["resource"].lower() in ctx.co]
    cost = sum(ctx.projected(r, ("compute", "serverless")) for r in billed)
    cost_in = sum(ctx.projected(r, ("compute", "serverless")) for r in covered)
    pct, cost_pct = len(covered) / len(billed) * 100, (cost_in / cost * 100 if cost else 100.0)
    if min(pct, cost_pct) >= ctx.p(rid, "min_coverage_pct"):
        return []
    gaps = {}
    for r in billed:
        if r not in covered:
            gaps[(r["account_id"], r["region"])] = gaps.get((r["account_id"], r["region"]), 0) + 1
    listed = ", ".join(f"{a}/{g}: {n}" for (a, g), n in sorted(gaps.items(), key=lambda x: -x[1])[:15])
    note = "" if ctx.co_registered else " The Compute Optimizer RDS export is not registered in this workspace."
    if ctx.co_registered and not ctx.co and not ctx.co_stale:
        note = " The latest export holds no RDS recommendation rows (only metadata)."
    accounts, regions = {r["account_id"] for r in covered}, {r["region"] for r in covered}
    return [_finding(rid, "", "", f"rds:{rid}", classification="PARTIAL_EVIDENCE", projected=cost, resource_type="Compute Optimizer coverage",
                     title=f"{RULES[rid]['title']}: {len(covered)} of {len(billed)} databases ({pct:.0f}%)",
                     logic=f"{len(covered)} of {len(billed)} billed DB instances ({pct:.1f}%) and {_m(cost_in)} of {_m(cost)} monthly instance cost "
                           f"({cost_pct:.1f}%) have a row in the latest Compute Optimizer RDS export, across {len(accounts)} accounts and "
                           f"{len(regions)} Regions. Missing by account/Region: {listed}.{note} Cost Optimization Hub may still list Compute "
                           "Optimizer recommendations; the RDS rules need the export's utilization and storage fields. No recommendations here "
                           "does not mean fully optimized.",
                     savings_note="Not a saving: coverage finding", action="Enable or fix the Compute Optimizer RDS export")]


def eval_stale_export(ctx, rid):
    out = []
    first = {}
    for h in ctx.history:
        if h.get("part") == "all" and kind_of(h["resource"]) == "db" and h.get("first_day"):
            key = (h["account_id"], h["region"])
            first[key] = max(first.get(key, ""), h["first_day"])
    for (account, region), stamp in sorted(ctx.exports.items()):
        age = (ctx.through - date.fromisoformat(stamp)).days if stamp else None
        newer = first.get((account, region), "") > (stamp or "")
        if (age is not None and age <= ctx.p(rid, "max_age_days")) and not newer:
            continue
        out.append(_finding(rid, account, region, f"{account}:{region}:{rid}", classification="PARTIAL_EVIDENCE", resource_type="Compute Optimizer export",
                            logic=f"Latest Compute Optimizer RDS export {stamp or 'without a date'}"
                                  + (f" ({age} days old)" if age is not None else "")
                                  + (f"; databases first billed on {first[(account, region)]}, after the export" if newer else "")
                                  + ". Its rows are not used by the other rules while stale.",
                            savings_note="Not a saving: data-quality finding", action="Refresh the Compute Optimizer export"))
    return out


def eval_unmapped(ctx, rid):
    labels, total = {}, sum(_unit_total(u) for u in _units(ctx).values())
    for r in ctx.res.values():
        for (comp, sub), m in r["subs"].items():
            if comp == "unmapped":
                entry = labels.setdefault(sub, {"c7": 0.0, "attributed": 0.0, "accounts": set()})
                entry["c7"] += m["c7"]
                entry["attributed"] += m["c7"] if r["resource"] else 0.0
                entry["accounts"].add(r["account_id"])
    out = []
    for label, e in sorted(labels.items(), key=lambda x: -x[1]["c7"]):
        cost = e["c7"] * 30 / 7
        if not e["c7"] or not (cost >= ctx.p(rid, "min_projected_usd") or (total and e["c7"] / total * 100 >= ctx.p(rid, "min_share_pct"))):
            continue
        product, family, usage, operation, unit = (label.split(" | ") + [""] * 5)[:5]
        out.append(_finding(rid, sorted(e["accounts"])[0], "", f"unmapped:{usage}:{operation}", classification="PARTIAL_EVIDENCE", projected=cost,
                            title=f"{RULES[rid]['title']}: {usage or '(empty)'}", resource_type="RDS billing label",
                            logic=f"ProductCode {product}, ProductFamily {family or '-'}, UsageType {usage}, Operation {operation or '-'}, Unit {unit or '-'}: "
                                  f"{_m(cost)} per month in {len(e['accounts'])} account(s); resource ID coverage "
                                  f"{e['attributed'] / e['c7'] * 100:.0f}%. Add a component mapping before rules rely on it.",
                            savings_note="Not a saving: data-quality finding", action="Map the usage type"))
    return out


def eval_top_driver(ctx, rid):
    items = [(m["c7"] * 30 / 7, r, name) for r in ctx.res.values() for name, m in r["comp"].items() if m["c7"] > 0]
    total = sum(cost for cost, _, _ in items)
    if not items or not total:
        return []
    ranked = sorted(cost for cost, _, _ in items)
    rank = max(1, int(-(-len(ranked) * ctx.p(rid, "percentile") // 100)))
    threshold = ranked[min(rank, len(ranked)) - 1]
    out = []
    for cost, r, name in sorted(items, key=lambda x: -x[0]):
        share = cost / total * 100
        if not (share >= ctx.p(rid, "min_share_pct") or cost >= ctx.p(rid, "min_projected_usd") or cost > threshold):
            continue
        a = r["attrs"]
        out.append(_finding(rid, r["account_id"], r["region"], f"{r['resource'] or r['account_id'] + ':' + r['region']}:{name}",
                            arn=r["resource"] if r["resource"].startswith("arn:") else None, classification="COST_SIGNAL", projected=cost,
                            title=f"#{len(out) + 1} {LABEL.get(name, name)}: {_name(r['resource']) or 'unattributed'}", resource_type="RDS cost driver",
                            logic=f"{LABEL.get(name, name)} {_m(cost)} per month, {share:.1f}% of {_m(total)} RDS cost "
                                  f"(P{ctx.p(rid, 'percentile'):g} threshold {_m(threshold)}); engine {a.get('engine') or '?'}, class {a.get('cls') or '-'}.",
                            savings_note="Not a saving: cost driver ranking", action="Review the largest cost drivers"))
    return out


EVALUATORS = {
    "rds-compute-optimizer-rightsize-instance": eval_rightsize, "rds-rightsize-low-utilization-instance": eval_low_utilization,
    "rds-rightsize-high-cost-instance": eval_high_cost, "rds-underprovisioned-instance": eval_underprovisioned,
    "rds-idle-database": eval_idle, "rds-possibly-idle-low-connections": eval_possibly_idle, "rds-idle-cost-continuing": eval_idle_continuing,
    "rds-nightly-shutdown-candidate": eval_nightly, "rds-nonproduction-always-on": eval_always_on,
    "rds-stopped-instance-storage-cost": eval_stopped, "rds-stopped-long-term-review": eval_stopped_long,
    "rds-gp2-to-gp3-storage": eval_gp2_gp3, "rds-rightsize-allocated-storage": eval_allocated, "rds-rightsize-provisioned-iops": eval_iops,
    "rds-rightsize-gp3-throughput": eval_throughput, "rds-storage-overprovisioned": eval_storage_over,
    "rds-storage-underprovisioned": eval_storage_under, "rds-storage-autoscaling-headroom-review": eval_headroom,
    "rds-storage-cost-growth": eval_storage_growth, "rds-magnetic-or-legacy-storage-review": eval_legacy_storage,
    "rds-multi-az-nonproduction-review": eval_multi_az_nonprod, "rds-multi-az-low-criticality-scenario": eval_multi_az_low_crit,
    "rds-single-az-production-risk": eval_single_az_prod, "rds-read-replica-low-utilization-signal": eval_read_replica,
    "rds-cluster-reader-low-utilization": eval_reader_low, "rds-cluster-reader-fleet-review": eval_reader_fleet,
    "rds-aurora-io-cost-high": eval_aurora_io, "rds-aurora-standard-vs-io-optimized": eval_aurora_std_to_io,
    "rds-aurora-io-optimized-vs-standard": eval_aurora_io_to_std, "rds-aurora-serverless-capacity-cost-growth": eval_serverless_growth,
    "rds-aurora-serverless-always-on-review": eval_serverless_always_on, "rds-backup-storage-high-cost": eval_backup_high,
    "rds-backup-storage-cost-growth": eval_backup_growth, "rds-aged-manual-snapshot-investigation": eval_aged_snapshot,
    "rds-orphaned-snapshot-signal": eval_orphan_snapshot, "rds-cross-region-backup-cost": eval_cross_region_backup,
    "rds-snapshot-export-cost": eval_snapshot_export, "rds-on-demand-commitment-candidate": eval_commitment_candidate,
    "rds-reservation-coverage-below-80": eval_coverage, "rds-reservation-utilization-below-80": eval_reservation_utilization,
    "rds-reservation-expiration-risk": eval_reservation_expiry, "rds-extended-support-cost": eval_extended_support,
    "rds-extended-support-cost-growth": eval_extended_support_growth, "rds-performance-insights-cost": eval_performance_insights,
    "rds-database-insights-advanced-cost": eval_database_insights, "rds-enhanced-monitoring-cost": eval_enhanced_monitoring,
    "rds-proxy-low-utilization": eval_proxy_low, "rds-proxy-high-cost": eval_proxy_high, "rds-data-transfer-high-cost": eval_transfer,
    "rds-cross-region-replica-cost": eval_cross_region_replica, "rds-license-included-high-cost": eval_license,
    "rds-graviton-recommendation": eval_graviton, "rds-previous-generation-instance": eval_previous_generation,
    "rds-cost-growth": eval_cost_growth, "rds-hourly-cost-spike": eval_spike, "rds-new-resource-cost": eval_new_resource,
    "rds-cost-allocation-gap": eval_allocation, "rds-resource-id-coverage-gap": eval_resource_id_gap,
    "rds-compute-optimizer-coverage-gap": eval_co_coverage, "rds-stale-compute-optimizer-export": eval_stale_export,
    "rds-unmapped-usage-type": eval_unmapped, "rds-top-cost-driver": eval_top_driver,
}
assert set(EVALUATORS) == set(RULES), "every RDS rule needs exactly one evaluator"


def evaluate(data, param, on, names=None):
    """Findings of every enabled RDS rule, plus notes on evidence that limited the evaluation."""
    ctx = Ctx(data, param, names)
    ctx.tags = bool(data.get("tags", True))
    findings = []
    for rid, fn in EVALUATORS.items():
        if on(rid):
            findings += fn(ctx, rid)
    return findings, ctx.notes
