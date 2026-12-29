"""Optimization rules for AWS: what each rule says, whether it is on and its thresholds come from the rules store (rules_store.py:
the costlens-rules table, partition "aws"), never from the code (owner's decision, 29 December 2026). The code below keeps only the
checks that measure (CHECKS) and the allowed range of each threshold.

Earlier notes, still true of the fields:

The table is the source of truth for what each rule says, whether it is enabled and which thresholds the CostLens
check uses. The checks themselves are code (optimize_lake.Report.rules): a rule without a check in CHECKS is listed
as not evaluated, whatever the table says, so editing the table can never produce an unmeasured recommendation.

Item fields owned by the table (a refill never overwrites them): the PDF text, "source", "enabled", "parameters".
Item fields owned by the code (rewritten on every fill): "check_status", "check_test", "check_evidence", "updated_at".
If the table cannot be read, its last copy in S3 is used (rules_store); no copy of the rules ships with the code.
"""
from __future__ import annotations

import hashlib
import json
import re
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path

TABLE_DEFAULT = "costlens-optimization-rules"
SOURCE = "AWS_cost_Optimization.pdf"
ADVICE_ONLY = "General guidance without a measurable test."
NO_CHECK = "No CostLens check is implemented for this rule."
DISABLED = "Disabled in the rules table."
NON_PROD_WORDS = ["dev", "development", "test", "testing", "playground", "sandbox", "qa", "uat", "staging"]
MAX_ITEMS = 5000

# Each check: the service it evaluates, the evidence it reads, the test, and its parameters.
# A numeric parameter is (default, minimum, maximum); a word-list parameter is its default list.
CHECKS = {
    "vpc-unused-nat-gateways": {
        "service": "vpc", "evidence": ["CUR 2.0: NatGateway-Hours and NatGateway-Bytes"],
        "test": "NAT gateway hours are billed and less than max_gb_processed_30d GB was processed in the last 30 days.",
        "parameters": {"max_gb_processed_30d": (1, 0, 100000)}},
    "gov-eip-removal-ssm": {
        "service": "vpc", "evidence": ["CUR 2.0: IdleAddress charges"],
        "test": "Idle public IPv4 (IdleAddress) charges above min_idle_cost_usd_30d in the last 30 days.",
        "parameters": {"min_idle_cost_usd_30d": (0.01, 0, 100000)}},
    "elb-no-connections-14-days": {
        "service": "elb", "evidence": ["CUR 2.0: LoadBalancerUsage, LCUUsage and DataProcessing-Bytes"],
        "test": "Load balancer hours are billed but there was no LCU usage and no processed data in the last no_traffic_days days.",
        "parameters": {"no_traffic_days": (14, 1, 30)}},
    "ct-multiple-trails": {
        "service": "cloudtrail", "evidence": ["CUR 2.0: PaidEventsRecorded"],
        "test": "PaidEventsRecorded charges above min_paid_events_cost_usd_30d in the last 30 days (the first copy of management events is free).",
        "parameters": {"min_paid_events_cost_usd_30d": (0.5, 0, 100000)}},
    "rds-storage-autoscaling-gp3": {
        "service": "rds", "evidence": ["CUR 2.0: RDS GP2-Storage", "AWS Price List: RDS gp2 and gp3 storage"],
        "test": "RDS gp2 storage is billed; savings use the gp3/gp2 list-price ratio.", "parameters": {}},
    "rds-single-az-dev": {
        "service": "rds", "evidence": ["CUR 2.0: RDS Multi-AZ instance usage", "account names"],
        "test": "Multi-AZ instance hours are billed in an account whose name contains one of non_prod_account_words.",
        "parameters": {"non_prod_account_words": NON_PROD_WORDS}},
    "rds-reservation-coverage": {
        "service": "rds", "evidence": ["AWS Cost Explorer: GetReservationCoverage and GetReservationPurchaseRecommendation"],
        "test": "RDS reservation coverage is below target_coverage_pct percent and AWS recommends purchases.",
        "parameters": {"target_coverage_pct": (80, 0, 100)}},
    "efs-lifecycle-management": {
        "service": "efs", "evidence": ["CUR 2.0: EFS TimedStorage and IATimedStorage"],
        "test": "Standard storage is billed and no Infrequent Access storage was billed in the last 30 days.", "parameters": {}},
    "efs-dev-multiaz-to-one-zone": {
        "service": "efs", "evidence": ["CUR 2.0: EFS storage classes", "account names"],
        "test": "Regional (Multi-AZ) storage is billed and no One Zone storage, in an account whose name contains one of non_prod_account_words.",
        "parameters": {"non_prod_account_words": NON_PROD_WORDS}},
    "efs-provisioned-to-elastic": {
        "service": "efs", "evidence": ["CUR 2.0: EFS provisioned throughput"],
        "test": "Provisioned throughput was billed in the last 30 days.", "parameters": {}},
    "fsx-dev-uat-remove-multi-az": {
        "service": "fsx", "evidence": ["CUR 2.0: FSx Multi-AZ usage", "account names"],
        "test": "Multi-AZ FSx is billed in an account whose name contains one of non_prod_account_words.",
        "parameters": {"non_prod_account_words": NON_PROD_WORDS}},
    "ecs-fargate-spot-all-on-demand": {
        "service": "ecs", "evidence": ["CUR 2.0: Fargate on-demand and Spot usage"],
        "test": "Fargate on-demand charges above min_on_demand_cost_usd_30d and no Fargate Spot usage in an account and region.",
        "parameters": {"min_on_demand_cost_usd_30d": (1, 0, 1000000)}},
    "lambda-graviton-arm64": {
        "service": "lambda", "evidence": ["CUR 2.0: Lambda GB-seconds by architecture", "AWS Price List: Lambda x86 and arm64 duration"],
        "test": "x86 duration charges of at least min_x86_cost_usd_30d in the last 30 days; savings use the arm64/x86 price ratio.",
        "parameters": {"min_x86_cost_usd_30d": (1, 0, 1000000)}},
    "s3-noncurrent-versions": {
        "service": "s3", "evidence": ["S3 Storage Lens: NonCurrentVersionStorageBytes", "CUR 2.0: bucket storage cost"],
        "test": "Noncurrent version bytes are above min_noncurrent_share_pct percent of bucket storage.",
        "parameters": {"min_noncurrent_share_pct": (10, 0, 100)}},
    "s3-incomplete-mpu": {
        "service": "s3", "evidence": ["S3 Storage Lens: IncompleteMultipartUploadStorageBytes", "CUR 2.0: bucket storage cost"],
        "test": "Incomplete multipart upload bytes are above min_incomplete_mpu_gib GiB.",
        "parameters": {"min_incomplete_mpu_gib": (0, 0, 1000000)}},
    "ec2-remove-idle-instances": {
        "service": "ec2", "title": "Idle EC2 instance",
        "evidence": ["Compute Optimizer EC2 export: peak CPU, memory and network over its lookback (14 days)", "CUR 2.0: instance cost (30 days)"],
        "test": ("Running instance whose peak CPU and peak memory (when the CloudWatch agent reports it) are below idle_96_max_pct, "
                 "and whose peak network in+out stays below max_network_mb_per_day MB/day. Idle score 100 / 98 / 96 when the peaks are "
                 "below idle_100_max_pct / idle_98_max_pct / idle_96_max_pct."),
        "savings": "Instance cost in CUR over the last 30 days (stop or terminate).",
        "exclusions": "Instances without a Compute Optimizer record are not evaluated; coverage is shown on the EC2 tab.",
        "references": ["https://docs.aws.amazon.com/compute-optimizer/latest/ug/view-idle-recommendations.html"],
        "notes": "The PDF uses averages; the export only holds peaks, which is stricter. AWS's own idle test is peak CPU < 5% and network < 5 MB/day.",
        "risk": "high", "effort": "Low",
        "parameters": {"idle_100_max_pct": (1, 0, 5), "idle_98_max_pct": (2, 0, 5), "idle_96_max_pct": (4, 0, 5),
                       "max_network_mb_per_day": (5, 0, 100000)}},
    "ec2-terminate-stopped-instances": {
        "service": "ec2", "title": "Instance not running (stopped or terminated)",
        "evidence": ["CUR 2.0: hourly instance usage (BoxUsage) per instance"],
        "test": "Instance billed for running hours earlier in the 30-day window but with no running hours in the last min_days_not_running days.",
        "savings": "Not calculable: a stopped instance still pays for its EBS volumes, which CUR does not link to the instance.",
        "exclusions": "CUR cannot tell stopped from terminated instances, so every finding must be confirmed.",
        "references": ["https://docs.aws.amazon.com/awssupport/latest/user/cost-optimization-checks.html"],
        "notes": "PDF: stopped more than 10 days. Trusted Advisor (AWS Config ec2-stopped-instance) uses 30 days, which a 30-day CUR window cannot show.",
        "risk": "high", "effort": "Low", "parameters": {"min_days_not_running": (10, 1, 29)}},
    "ec2-nightly-shutdown": {
        "service": "ec2", "title": "Non-production instance running around the clock",
        "evidence": ["CUR 2.0: hourly instance usage and on-demand cost", "account names"],
        "test": ("Instance in an account whose name contains one of non_prod_account_words, running in at least min_running_share_pct percent "
                 "of the hours of the last 30 days, with on-demand cost of at least min_on_demand_cost_usd_30d."),
        "savings": "On-demand cost × (1 − scheduled_hours_per_week / 168). Savings Plan-covered hours are excluded.",
        "exclusions": "Utilization per hour is not available, so the idle hours the PDF asks for cannot be named; the schedule is a proposal.",
        "references": ["https://docs.aws.amazon.com/solutions/latest/instance-scheduler-on-aws/solution-overview.html"],
        "notes": "PDF operator '> 1%' read as '< 1%'. AWS Instance Scheduler example: 168 → 50 hours per week.",
        "risk": "medium", "effort": "Medium",
        "parameters": {"non_prod_account_words": NON_PROD_WORDS, "min_running_share_pct": (95, 50, 100),
                       "scheduled_hours_per_week": (50, 1, 167), "min_on_demand_cost_usd_30d": (10, 0, 1000000)}},
    "ec2-dev-spot": {
        "service": "ec2", "title": "Non-production on-demand instance (Spot candidate)",
        "evidence": ["CUR 2.0: on-demand and Spot usage per instance", "account names"],
        "test": ("Instance in an account whose name contains one of non_prod_account_words, with on-demand (not Savings Plan) cost of at least "
                 "min_on_demand_cost_usd_30d and no Spot usage in that account."),
        "savings": "Not calculable: Spot prices vary by type, AZ and time.",
        "exclusions": "No Dev tags exist in CUR, so the environment comes from the account name. Workload interruption tolerance is unknown.",
        "references": ["https://docs.aws.amazon.com/AWSEC2/latest/UserGuide/spot-best-practices.html"],
        "notes": "PDF asks for 'invariable workloads'; this is not measurable from billing.",
        "risk": "medium", "effort": "Medium",
        "parameters": {"non_prod_account_words": NON_PROD_WORDS, "min_on_demand_cost_usd_30d": (10, 0, 1000000)}},
    "ec2-untagged-instances": {
        "service": "ec2", "title": "Instance without required tags",
        "evidence": ["CUR 2.0: resource tags (activated cost allocation tags)"],
        "test": "Instance billed in the last 30 days that has none of the required tag keys (scope tag_keys).",
        "savings": "None: a governance finding.",
        "exclusions": "Runs only when at least one cost allocation tag is activated in Billing; otherwise every instance would be flagged.",
        "references": ["https://docs.aws.amazon.com/awsaccountbilling/latest/aboutv2/activating-tags.html"],
        "risk": "low", "effort": "Low", "kind": "governance", "parameters": {}},
    "ec2-enable-compute-optimizer": {
        "service": "ec2", "title": "EC2 without Compute Optimizer coverage",
        "evidence": ["CUR 2.0: instances per account and region", "Compute Optimizer EC2 export: account and region coverage"],
        "test": "Account and region with running instances in CUR but no Compute Optimizer EC2 records in the export.",
        "savings": "None directly: AWS rightsizing and idle recommendations are missing for these instances.",
        "exclusions": "Compute Optimizer needs about 30 hours of metrics; brand-new instances are not flagged in their first 2 days.",
        "references": ["https://docs.aws.amazon.com/compute-optimizer/latest/ug/getting-started.html"],
        "risk": "low", "effort": "Low", "kind": "coverage", "parameters": {"min_instance_cost_usd_30d": (1, 0, 1000000)}},
    "ec2-graviton-fit": {
        "service": "ec2", "title": "Graviton policy for AWS rightsizing",
        "evidence": ["Cost Optimization Hub and Compute Optimizer recommended instance types"],
        "test": ("AWS EC2 recommendations that move to a Graviton type (for example m7g, c6gn, r8g) are labelled. When allow_graviton_targets is "
                 "false they are excluded from the savings total."),
        "savings": "None: a policy label on AWS recommendations.",
        "exclusions": "Graviton is detected from the instance family name (g in the family suffix).",
        "references": ["https://docs.aws.amazon.com/ec2/latest/instancetypes/instance-type-names.html"],
        "notes": "PDF: 'skip Graviton due to app dependency issues' and 'do not use Graviton instances for recommendations'.",
        "risk": "low", "effort": "Low", "kind": "policy", "parameters": {"allow_graviton_targets": True}},
    "ec2-amd-epyc": {
        "service": "ec2", "title": "AMD policy for AWS rightsizing",
        "evidence": ["CUR 2.0: current processor per instance", "AWS recommended instance types"],
        "test": "AWS EC2 recommendation for an instance that runs on AMD today whose recommended type is not an AMD type ('a' in the family suffix).",
        "savings": "None: a policy label on AWS recommendations.",
        "exclusions": "Only instances with an AWS recommendation are checked.",
        "references": ["https://docs.aws.amazon.com/ec2/latest/instancetypes/instance-type-names.html"],
        "risk": "low", "effort": "Low", "kind": "policy", "parameters": {}},
    "kms-delete-unused-customer-keys": {
        "service": "kms", "evidence": ["CUR 2.0: KMS-Keys (monthly key charge) and KMS-Requests per key"],
        "test": "A customer managed key is billed and received at most max_requests_30d requests in the last 30 days.",
        "parameters": {"max_requests_30d": (0, 0, 1000000000)}},
    "waf-remove-unused-webacls-rules": {
        "service": "waf", "evidence": ["CUR 2.0: WebACLV2 and RuleV2 charges and RequestV2 per web ACL"],
        "test": "A web ACL is billed and inspected at most max_requests_30d requests in the last 30 days.",
        "parameters": {"max_requests_30d": (0, 0, 1000000000)}},
    "secretsmanager-delete-unused-secrets": {
        "service": "secretsmanager", "evidence": ["CUR 2.0: SecretsManager-Secrets and APIRequest per secret"],
        "test": "A secret is billed and received at most max_requests_30d API requests in the last 30 days (AWS Config's default is 90 days unused; CUR covers 30).",
        "parameters": {"max_requests_30d": (0, 0, 1000000000)}},
    "networkfirewall-inactive-firewall": {
        "service": "networkfirewall", "evidence": ["CUR 2.0: Network Firewall Endpoint-Hour and Traffic-GB-Processed per firewall"],
        "test": "Firewall endpoint hours are billed and at most max_gb_processed_30d GB was processed in the last 30 days (Trusted Advisor: 0 bytes).",
        "parameters": {"max_gb_processed_30d": (0, 0, 1000000)}},
    "ebs-gp2-to-gp3": {
        "service": "ebs", "title": "gp2 volume that gp3 serves at lower cost",
        "evidence": ["CUR 2.0: EBS:VolumeUsage.gp2 per volume (GB-months)", "AWS Price List: EBS gp2 and gp3 storage per GB-month"],
        "test": ("gp2 volume of at most max_size_gib GiB. Below 1,000 GiB a gp2 volume's baseline (3 IOPS per GiB) stays under gp3's included "
                 "3,000 IOPS and 125 MiB/s, so gp3 matches its performance without provisioned extras."),
        "savings": "gp2 storage cost × (1 − gp3/gp2 list price per GB-month).",
        "exclusions": "Volumes above max_size_gib need provisioned gp3 IOPS to match gp2; they are not flagged.",
        "references": ["https://docs.aws.amazon.com/ebs/latest/userguide/general-purpose.html"],
        "risk": "low", "effort": "Low", "parameters": {"max_size_gib": (1000, 1, 16384)}},
    "ebs-old-snapshots": {
        "service": "ebs", "title": "EBS snapshots kept longer than 90 days",
        "evidence": ["CUR 2.0: EBS:SnapshotUsage per snapshot, billing periods back to the oldest available"],
        "test": "Snapshots billed now that were already billed at least min_age_days days ago, grouped per account and Region.",
        "savings": "Not calculable: deleting depends on retention needs; archiving stores a full copy and has a 90-day minimum.",
        "exclusions": "Age is measured from the first billing period in CUR, so it is a lower bound when CUR history is shorter than the snapshot's life.",
        "references": ["https://docs.aws.amazon.com/ebs/latest/userguide/snapshot-archive.html",
                       "https://docs.aws.amazon.com/ebs/latest/userguide/snapshot-archive-pricing.html"],
        "risk": "medium", "effort": "Medium", "parameters": {"min_age_days": (90, 30, 365), "min_cost_usd_30d": (10, 0, 1000000)}},
    "rds-aurora-io-optimized": {
        "service": "rds", "title": "Aurora with high I/O share (I/O-Optimized candidate)",
        "evidence": ["CUR 2.0: Aurora instance, storage and StorageIOUsage charges per account and Region"],
        "test": "Aurora I/O charges are at least min_io_share_pct percent of total Aurora charges in an account and Region (AWS: 25% or more).",
        "savings": "Not calculable: I/O-Optimized removes I/O charges but raises instance and storage prices; compare both configurations.",
        "exclusions": "Measured per account and Region, not per cluster.",
        "references": ["https://docs.aws.amazon.com/AmazonRDS/latest/AuroraUserGuide/Aurora.Overview.StorageReliability.html"],
        "risk": "low", "effort": "Low", "parameters": {"min_io_share_pct": (25, 1, 100), "min_cost_usd_30d": (10, 0, 1000000)}},
    "ecs-fargate-graviton": {
        "service": "ecs", "title": "Fargate tasks on x86 (Graviton candidate)",
        "evidence": ["CUR 2.0: Fargate-vCPU-Hours (x86) and Fargate-ARM-vCPU-Hours per account and Region"],
        "test": "Account and Region with x86 Fargate vCPU charges of at least min_x86_cost_usd_30d.",
        "savings": "Not calculable without the Arm/x86 price for the Region; containers must be built for arm64.",
        "exclusions": "Images without arm64 builds cannot move.",
        "references": ["https://docs.aws.amazon.com/AmazonECS/latest/developerguide/ecs-arm64.html"],
        "notes": "PDF: 'setup Graviton types' for ECS/Fargate. The EC2 Graviton policy does not apply to Fargate.",
        "risk": "medium", "effort": "Medium", "parameters": {"min_x86_cost_usd_30d": (10, 0, 1000000)}},
}

# Rules CostLens cannot evaluate with connected data, with the specific reason (shown instead of the generic one).
NOT_EVALUATED = {
    "ec2-batch-workloads-autoscaling": ("Needs hourly CPU, network and disk utilization (CloudWatch) to find 3-4 busy hours per day; "
                                        "the Compute Optimizer export holds only 14-day peaks."),
    "ec2-rightsizing": ("Covered by AWS: Cost Optimization Hub and Compute Optimizer rightsizing recommendations (Source A). "
                        "The PDF's processor policies are applied by ec2-graviton-fit and ec2-amd-epyc."),
    "ec2-cheapest-processor": "Needs the price of every alternative instance family; AWS rightsizing already ranks options by savings.",
    "vpc-transit-gateway-idle-attachments": ("CUR bills Transit Gateway hours on each attachment but data processing on the transit gateway, "
                                             "so an attachment without traffic cannot be identified from billing."),
}
# CostLens categories: only "cost" rules appear in Optimize; "governance" rules appear in Govern; "guidance" is advice without a test.
CATEGORY = {"ec2-untagged-instances": "governance", "ec2-enable-compute-optimizer": "governance", "ec2-cheapest-processor": "guidance"}

_HAND_WRITTEN = frozenset(CHECKS)
CUR_CHECK_TYPES = {"waste_present", "non_prod_present", "non_prod_always_on", "always_on", "multi_region", "billed_unused", "top_cost"}
_PATTERN = re.compile(r"[A-Za-z0-9%_:.\-]{2,80}")


# What each rule says and how its billing check is built (title, condition, category, the CUR check spec): read from the rules
# table with the rules (each document's "definition"), filled in by refresh(). A CUR check spec is validated by _cur_check, so a
# pattern from the table can only become a SQL LIKE literal of safe characters.
DEFINITIONS = {}


def _cur_check(spec):
    """A validated CUR check spec, or None. Patterns become SQL LIKE literals, so only a safe character set is accepted."""
    if not isinstance(spec, dict) or spec.get("type") not in CUR_CHECK_TYPES:
        return None
    likes = spec.get("billed_like") if spec["type"] == "billed_unused" else spec.get("usage_like")
    likes = [likes] if isinstance(likes, str) else likes
    used = spec.get("used_like") if spec["type"] == "billed_unused" else None
    if not likes or not all(isinstance(p, str) and _PATTERN.fullmatch(p) for p in likes) or (spec["type"] == "billed_unused" and not (
            isinstance(used, str) and _PATTERN.fullmatch(used))):
        return None
    group = spec.get("group_by") if spec.get("group_by") in ("resource", "account", "account_region") else (
        "resource" if spec["type"] in ("non_prod_always_on", "always_on", "billed_unused") else "account")
    return {"type": spec["type"], "likes": likes, "used": used, "group_by": "account" if spec["type"] == "multi_region" else group,
            "savings": spec.get("savings") if spec.get("savings") in ("cost", "none", "schedule", "factor") else "none",
            "factor_pct": spec["factor_pct"] if isinstance(spec.get("factor_pct"), (int, float)) and 0 < spec["factor_pct"] <= 100 else None,
            "min_cost": spec["min_cost"] if isinstance(spec.get("min_cost"), (int, float)) and 0 <= spec["min_cost"] <= 1000000 else 1}


def _register_definition(rule_id, d):
    """One rule's billing check from its definition, unless the code owns the rule (its own check, or superseded)."""
    CATEGORY.setdefault(rule_id, d.get("category") or "cost")
    if rule_id in _STATIC["not_evaluated"]:
        return
    check = _cur_check(d.get("cur_check")) if d.get("category") == "cost" else None
    if not check or rule_id in _HAND_WRITTEN:
        if d.get("not_evaluated_reason") and rule_id not in _HAND_WRITTEN:
            NOT_EVALUATED.setdefault(rule_id, d["not_evaluated_reason"])
        return
    if rule_id in CHECKS:
        return
    params = {"min_cost_usd_30d": (check["min_cost"], 0, 1000000)}
    if check["savings"] == "factor":
        if check["factor_pct"] is None:
            check["savings"] = "none"
        else:
            params["savings_factor_pct"] = (check["factor_pct"], 0, 100)
    if check["type"] in ("non_prod_present", "non_prod_always_on"):
        params["non_prod_account_words"] = NON_PROD_WORDS
    if check["type"] in ("non_prod_always_on", "always_on"):
        params.update(min_running_share_pct=(95, 50, 100), scheduled_hours_per_week=(50, 1, 167))
    savings = {"cost": "The charge itself over the last 30 days (avoidable).", "none": "Not calculable from billing alone.",
               "schedule": "On-demand cost × (1 − scheduled_hours_per_week / 168).",
               "factor": "Charge × savings_factor_pct / 100 (percentage stated by the source)."}[check["savings"]]
    CHECKS[rule_id] = {"service": d["service"], "title": d.get("title"), "cur_check": check,
                       "evidence": [f"CUR 2.0 usage types {', '.join(check['likes'] + ([check['used']] if check['used'] else []))}"]
                                   + (["account names"] if check["type"].startswith("non_prod") else []),
                       "test": (d.get("condition") or "") + " CostLens ignores amounts below min_cost_usd_30d (noise floor).",
                       "savings": savings, "risk": d.get("risk"), "effort": (d.get("effort") or "").capitalize() or None,
                       "notes": d.get("notes"), "parameters": params}



def _register_cloudwatch():
    from . import cloudwatch_rules as cw
    for rule_id, spec in cw.RULES.items():
        CHECKS[rule_id] = {"service": "cloudwatch", "title": spec["title"], "cloudwatch": True,
                           "evidence": ["CUR 2.0 hourly: AmazonCloudWatch usage types " + ", ".join(spec["main"]), "account names"],
                           "test": cw.describe(rule_id),
                           "savings": "Not calculable from billing alone: the finding shows cost behaviour to review (projected monthly cost and growth).",
                           "exclusions": spec.get("not_measured") or "Evaluated per account and Region from the last 35 days of hourly CUR.",
                           "risk": "low", "effort": "Low", "parameters": cw.parameter_specs(rule_id)}
        CATEGORY[rule_id] = "cost"
    # The earlier CloudWatch checks are replaced by these rules.
    for rule_id in ("cw-synthetics-duplicate-canaries", "cw-incomingbytes-top-log-groups", "cw-vended-logs-ia-or-s3",
                    "cw-disable-detailed-monitoring", "cw-limit-api-requests", "cw-custom-metrics"):
        CHECKS.pop(rule_id, None)
        NOT_EVALUATED[rule_id] = "Superseded by the CloudWatch cost rules (cloudwatch-*), which evaluate the same usage types with defined thresholds."


_register_cloudwatch()

# Rules whose service changed in the code (the table keeps its original partition key; the code's service wins).
SERVICE_MOVES = {"ebs": "ec2_other"}
RULE_SERVICE = {"vpc-unused-nat-gateways": "ec2_other", "gov-eip-removal-ssm": "ec2_other", "vpc-public-ip-same-az": "ec2_other"}


def seed_service(rule_id, service):
    return RULE_SERVICE.get(rule_id) or SERVICE_MOVES.get(service, service)


def _register_ec2_other():
    from . import ec2_other_rules as eo
    for rule_id, spec in eo.RULES.items():
        CHECKS[rule_id] = {"service": "ec2_other", "title": spec["title"], "ec2_other": True, "component": eo.LABEL[spec["component"]],
                           "evidence": ["CUR 2.0 hourly: EC2-Other usage (" + eo.LABEL[spec["component"]] + ")"]
                                       + (["Compute Optimizer EBS export"] if (spec.get("custom") or "").startswith("co_") or spec.get("co_filter") else []),
                           "test": eo.describe(rule_id),
                           "savings": ("The recurring charge over the last 30 days." if spec.get("savings") == "cost30" else
                                       "Calculated from CUR cost and the Compute Optimizer price ratio." if (spec.get("custom") or "").startswith("co_")
                                       and spec.get("custom") != "co_coverage" else
                                       "Not calculable from billing alone: the finding shows cost behaviour to investigate."),
                           "exclusions": eo.NOTES.get(rule_id) or "Evaluated from the last 35 complete days of hourly CUR.",
                           "risk": "low", "effort": "Low", "parameters": eo.parameter_specs(rule_id)}
        CATEGORY[rule_id] = spec.get("category", "cost")
    for rule_id, by in (("ebs-gp2-to-gp3", "ebs-convert-gp2-to-gp3"), ("ebs-old-snapshots", "ebs-old-snapshot-cost-investigation"),
                        ("vpc-unused-nat-gateways", "nat-gateway-low-data-to-hour-ratio and nat-gateway-cost-without-visible-bytes"),
                        ("gov-eip-removal-ssm", "ec2-idle-public-ipv4-address")):
        CHECKS.pop(rule_id, None)
        NOT_EVALUATED[rule_id] = f"Superseded by the EC2-Other cost rule {by}."


_register_ec2_other()


def _register_vpc():
    from . import vpc_rules as vr
    for rule_id, spec in vr.RULES.items():
        CHECKS[rule_id] = {"service": "vpc", "title": spec["title"], "vpc": True, "component": vr.LABEL[spec["component"]],
                           "evidence": ["CUR 2.0 hourly: VPC/networking usage (" + vr.LABEL[spec["component"]] + ")"]
                                       + (["CUR resource tags"] if spec.get("custom") == "allocation" else []),
                           "test": vr.describe(rule_id),
                           "savings": "Not calculable from billing alone: the finding shows cost behaviour to investigate.",
                           "exclusions": vr.NOTES.get(rule_id) or spec.get("not_measured") or "Evaluated from the last 35 complete days of hourly CUR.",
                           "risk": "low", "effort": "Low", "parameters": vr.parameter_specs(rule_id)}
        CATEGORY[rule_id] = spec.get("category", "cost")
    for rule_id, (_, _, reason) in vr.SCENARIOS.items():
        NOT_EVALUATED[rule_id] = "Scenario only: " + reason
        CATEGORY[rule_id] = "cost"
    for rule_id, by in (("vpc-inactive-interface-endpoints", "vpc-interface-endpoint-no-visible-traffic and vpc-interface-endpoint-low-utilization"),
                        ("vpc-transit-gateway-idle-attachments", "vpc-transit-gateway-idle-attachment")):
        CHECKS.pop(rule_id, None)
        NOT_EVALUATED[rule_id] = f"Superseded by the VPC/networking cost rule {by}."


_register_vpc()


def _register_network_firewall():
    from . import network_firewall_rules as nf
    for rid, spec in nf.RULES.items():
        CHECKS[rid] = {"service": nf.SERVICE, "title": spec["title"], "network_firewall": True,
                       "evidence": ["Hourly CUR 2.0: AWS Network Firewall billing lines"],
                       "test": spec["test"], "savings": "Not calculable from billing data alone.",
                       "exclusions": nf.VALIDATION, "risk": "medium", "effort": "Unknown",
                       "parameters": spec["parameters"]}
        CATEGORY[rid] = spec.get("category", "cost")
    for rid in ("networkfirewall-inactive-firewall", "networkfirewall-advanced-inspection-cost",
                "networkfirewall-centralize-inspection", "networkfirewall-nat-gateway-waiver"):
        CHECKS.pop(rid, None)
        NOT_EVALUATED[rid] = "Superseded by the customer-defined Network Firewall rules; this older recommendation is not evaluated."


_register_network_firewall()


def _register_rds():
    """Customer-defined RDS and Aurora rules (costlens/query/rds_rules.py); they replace the overlapping older RDS checks."""
    from . import rds_rules as rr
    for rid, spec in rr.RULES.items():
        evidence = (["Hourly CUR 2.0: Amazon RDS billing lines (and RDS-attributed CloudWatch lines)"] if "cur" in spec["evidence"] else []) \
            + (["AWS Compute Optimizer RDS and Aurora export (latest per account and Region)"] if "co" in spec["evidence"] else [])
        CHECKS[rid] = {"service": rr.SERVICE, "title": spec["title"], "rds_rules": True, "evidence": evidence, "test": spec["test"],
                       "savings": rr.SAVINGS.get(rid, rr.DEFAULT_SAVINGS), "exclusions": rr.VALIDATION, "risk": "medium",
                       "effort": "Unknown", "kind": spec["kind"], "parameters": spec["parameters"]}
        CATEGORY[rid] = spec["category"]
    for rid, by in rr.SUPERSEDES.items():
        CHECKS.pop(rid, None)
        NOT_EVALUATED[rid] = f"Superseded by the customer-defined RDS rule {by}; this older rule is not evaluated."



_register_rds()

# What the code owns, before the rules' own definitions are read: refresh() starts again from here.
_STATIC = {"checks": dict(CHECKS), "not_evaluated": dict(NOT_EVALUATED), "category": dict(CATEGORY)}
_SEEN = {"digest": None}
_REFRESH = __import__("threading").Lock()


def refresh(docs):
    """Rebuild the checks that come from the rules' definitions. Runs again only when the definitions change (an edit in the table)."""
    digest = hashlib.sha256(json.dumps([(d.get("id"), d.get("definition")) for d in docs], sort_keys=True, default=str).encode()).hexdigest()
    if _SEEN["digest"] == digest:
        return
    with _REFRESH:
        if _SEEN["digest"] == digest:
            return
        checks, not_evaluated, categories = dict(_STATIC["checks"]), dict(_STATIC["not_evaluated"]), dict(_STATIC["category"])
        definitions = {str(d["id"]): d["definition"] for d in docs if isinstance(d.get("definition"), dict) and d.get("id")}
        CHECKS.clear(), CHECKS.update(checks)
        NOT_EVALUATED.clear(), NOT_EVALUATED.update(not_evaluated)
        CATEGORY.clear(), CATEGORY.update(categories)
        DEFINITIONS.clear(), DEFINITIONS.update(definitions)
        for rule_id, d in definitions.items():
            _register_definition(rule_id, d)
        _SEEN["digest"] = digest


def ensure():
    """The checks for the rules as the rules table has them now (read at most once a minute)."""
    from .. import rules_store
    refresh(rules_store.documents("aws"))


try:  # a folder of rules (local runs and the tests) is read at once; the table is read by the first report
    from .. import rules_store as _store
    if _store.kind() == "folder":
        ensure()
except Exception:  # noqa: BLE001 - reported where the rules are used
    pass


def plain_text(rule_id, value):
    """Plain-English explanation of a rule-family rule (EC2-Other, VPC/networking), or None."""
    if (CHECKS.get(rule_id) or {}).get("ec2_other"):
        from .ec2_other_plain import plain
        return plain(rule_id, value)
    from . import vpc_plain
    if rule_id in vpc_plain.PLAIN:
        return vpc_plain.plain(rule_id, value)
    return None


def category(rule_id):
    return CATEGORY.get(rule_id, "cost")


def _default(spec):
    return spec[0] if isinstance(spec, tuple) else (spec if isinstance(spec, bool) else list(spec))


def defaults(rule_id):
    return {name: _default(spec) for name, spec in CHECKS[rule_id]["parameters"].items()}


def _now():
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def _plain(value):
    """DynamoDB values (Decimal, sets) as plain JSON values."""
    if isinstance(value, Decimal):
        return int(value) if value == value.to_integral_value() else float(value)
    if isinstance(value, dict):
        return {k: _plain(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_plain(v) for v in value]
    if isinstance(value, (set, frozenset)):
        return sorted(_plain(v) for v in value)
    return value


def _dynamo(value):
    """Plain JSON values as values the DynamoDB serializer accepts (floats become Decimal)."""
    return json.loads(json.dumps(value), parse_float=Decimal)


def bundled():
    """Every AWS rule, as the rules store has it now (the name is kept from when the rules shipped with the code)."""
    from .. import rules_store
    docs = rules_store.documents("aws")
    refresh(docs)
    return docs


def _enabled(value):
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        return value.strip().lower() not in ("false", "0", "no", "off", "disabled")
    return value is None or bool(value)


def normalise(item):
    rule_id = str(item.get("rule_id") or item.get("id") or "").strip()
    if rule_id in ("networkfirewall-inactive-firewall", "networkfirewall-advanced-inspection-cost",
                   "networkfirewall-centralize-inspection", "networkfirewall-nat-gateway-waiver"):
        item = {**item, "action": "Superseded: review the customer-defined Network Firewall rules.",
                "criteria": "This older rule is not evaluated. Validate all changes with security and network owners."}
    return {"id": rule_id, "service": seed_service(rule_id, str(item.get("service") or "other").strip().lower()),
            "pdf_section": item.get("pdf_section"), "action": str(item.get("action") or ""), "criteria": item.get("criteria"),
            "quality": item.get("quality") or "vague", "pdf_thresholds": item.get("pdf_thresholds") or item.get("source_thresholds") or {},
            "data_sources": [str(s) for s in item.get("data_sources") or []], "notes": item.get("notes"),
            "source": item.get("source") or SOURCE, "source_url": item.get("source_url"), "source_title": item.get("source_title"),
            "basis": item.get("basis"),
            "enabled": _enabled(item.get("enabled", True)),
            "parameters": item.get("parameters") if isinstance(item.get("parameters"), dict) else {}}


class Rules:
    """The rules for one report build: table (or bundled) content with parameters resolved and validated."""

    def __init__(self, items, source, notes=()):
        self.source, self.notes = source, list(notes)
        ensure()
        self.rules, self.by_id = [], {}
        for raw in items:
            rule = normalise(raw)
            if not rule["id"]:
                self.notes.append("A rules-table item without rule_id was ignored.")
            elif rule["id"] in self.by_id:
                self.notes.append(f"Rule {rule['id']} appears more than once in the rules table; the first item is used.")
            else:
                self.rules.append(rule)
                self.by_id[rule["id"]] = rule
        self.rules.sort(key=lambda r: (r["service"], r["id"]))
        self.params = {rid: self._resolve(rid) for rid in CHECKS if rid in self.by_id}
        self.digest = hashlib.sha256(json.dumps(self.rules, sort_keys=True, default=str).encode()).hexdigest()[:16]

    @classmethod
    def bundled(cls, note=None):
        from .. import rules_store
        return cls(bundled(), rules_store.source("aws"), [note] if note else [])

    def _resolve(self, rule_id):
        stored, out = self.by_id[rule_id]["parameters"], {}
        for name, spec in CHECKS[rule_id]["parameters"].items():
            default = _default(spec)
            if name not in stored:
                out[name] = default
                continue
            value = stored[name]
            if isinstance(spec, bool):
                ok = isinstance(value, bool)
            elif isinstance(spec, tuple):
                ok = isinstance(value, (int, float)) and not isinstance(value, bool) and spec[1] <= value <= spec[2]
            else:
                value = [w.strip().lower() for w in value] if isinstance(value, list) and all(isinstance(w, str) for w in value) else value
                ok = isinstance(value, list) and 0 < len(value) <= 30 and all(re.fullmatch(r"[a-z0-9][a-z0-9-]{0,30}", w) for w in value)
            if ok:
                out[name] = value
            else:
                self.notes.append(f"Rule {rule_id}: parameter {name} = {stored[name]!r} is not valid"
                                  + (f" (allowed {spec[1]} to {spec[2]})" if isinstance(spec, tuple) else " (a list of lower-case words)")
                                  + f"; the default {default!r} is used.")
                out[name] = default
        return out

    def on(self, rule_id):
        """True when the rule is in the table, enabled, and CostLens has a check for it."""
        rule = self.by_id.get(rule_id)
        return rule_id in CHECKS and rule is not None and rule["enabled"]

    def p(self, rule_id, name):
        return self.params.get(rule_id, {}).get(name, _default(CHECKS[rule_id]["parameters"][name]))

    def listing(self):
        """Every rule with whether CostLens evaluates it, and why not."""
        out = []
        for r in self.rules:
            check = CHECKS.get(r["id"])
            if not r["enabled"]:
                evaluated, reason = False, DISABLED
            elif check:
                evaluated, reason = True, None
            elif r["id"] in NOT_EVALUATED:
                evaluated, reason = False, NOT_EVALUATED[r["id"]]
            elif r["quality"] == "advice_only":
                evaluated, reason = False, ADVICE_ONLY
            else:
                named = ", ".join(r["data_sources"])
                evaluated, reason = False, NO_CHECK + (f" The catalogue names: {named}." if named else "")
            entry = {k: r[k] for k in ("id", "service", "action", "quality", "criteria", "pdf_thresholds", "data_sources", "notes",
                                       "source", "source_url", "source_title", "basis")}
            entry.update(evaluated=evaluated, reason=reason, category=category(r["id"]))
            d = DEFINITIONS.get(r["id"]) or {}
            for key in ("title", "condition", "evidence_needed", "savings_method", "risk", "effort"):
                if d.get(key):
                    entry[key] = d[key]
            if check:
                entry.update(test=check["test"], evidence=check["evidence"], parameters=self.params.get(r["id"], {}),
                             **{k: check[k] for k in ("title", "savings", "exclusions", "references", "risk", "effort", "kind", "component") if check.get(k)},
                             definition_notes=check.get("notes"))
                if check.get("ec2_other") or check.get("vpc"):
                    defaults = {k: (v[0] if isinstance(v, tuple) else v) for k, v in check["parameters"].items()}
                    current = {**defaults, **self.params.get(r["id"], {})}
                    entry["plain"] = plain_text(r["id"], current.get)
            elif plain_text(r["id"], lambda name: None):
                entry["plain"] = plain_text(r["id"], lambda name: None)
            out.append(entry)
        return out


class RulesTable:
    def __init__(self, client, name=TABLE_DEFAULT):
        self.client, self.name = client, name

    def scan(self):
        from boto3.dynamodb.types import TypeDeserializer
        des, items, kwargs = TypeDeserializer(), [], {"TableName": self.name}
        while True:
            page = self.client.scan(**kwargs)
            items += [{k: _plain(des.deserialize(v)) for k, v in item.items()} for item in page.get("Items", [])]
            if len(items) > MAX_ITEMS:
                raise ValueError(f"rules table has more than {MAX_ITEMS} items")
            if not page.get("LastEvaluatedKey"):
                return items
            kwargs["ExclusiveStartKey"] = page["LastEvaluatedKey"]

    def load(self):
        try:
            items = self.scan()
        except Exception as exc:  # noqa: BLE001 - without the table the bundled rules still work, with a visible note
            code = (getattr(exc, "response", None) or {}).get("Error", {}).get("Code", type(exc).__name__)
            return Rules.bundled(f"Rules table {self.name} could not be read ({code}); the rules bundled with the code are used.")
        if not items:
            return Rules.bundled(f"Rules table {self.name} is empty; the rules bundled with the code are used.")
        return Rules(items, {"type": "dynamodb", "table": self.name, "items": len(items), "read_at": _now()})

    # ------------------------------------------------------------------ fill (infrastructure/agentcore/rules_table.py)
    def fill(self, rules=None, now=None):
        """Insert missing rules and refresh the code-owned fields. Table-owned fields and edits are never overwritten."""
        from boto3.dynamodb.types import TypeDeserializer, TypeSerializer
        ser, des, now = TypeSerializer(), TypeDeserializer(), now or _now()
        located = {item["rule_id"]: item["service"] for item in self.scan()}
        counts = {"inserted": 0, "updated": 0, "parameters_added": 0}
        for rule in rules if rules is not None else bundled():
            service = located.get(rule["id"], rule["service"])
            args = update_args(self.name, rule, service, now, ser)
            result = self.client.update_item(**args)
            counts["updated" if rule["id"] in located else "inserted"] += 1
            if rule["id"] in CHECKS:
                stored = (_plain(des.deserialize(result["Attributes"]["parameters"])) if "parameters" in result.get("Attributes", {}) else None)
                missing = {k: v for k, v in defaults(rule["id"]).items() if isinstance(stored, dict) and k not in stored}
                if missing:
                    names = {f"#p{i}": k for i, k in enumerate(missing)}
                    self.client.update_item(TableName=self.name, Key=args["Key"],
                                            UpdateExpression="SET " + ", ".join(f"#params.{n} = :p{i}" for i, n in enumerate(names)),
                                            ExpressionAttributeNames={"#params": "parameters", **names},
                                            ExpressionAttributeValues={f":p{i}": ser.serialize(_dynamo(v)) for i, v in enumerate(missing.values())})
                    counts["parameters_added"] += len(missing)
        return counts


DETAIL_FIELDS = {"check_title": "title", "check_test": "test", "check_savings": "savings", "check_exclusions": "exclusions",
                 "check_references": "references", "check_notes": "notes", "check_risk": "risk", "check_effort": "effort", "check_kind": "kind"}


def update_args(table, rule, service, now, ser):
    check = CHECKS.get(rule["id"])
    status = ("implemented" if check else "not_evaluated" if rule["id"] in NOT_EVALUATED
              else "advice_only" if rule.get("quality") == "advice_only" else "not_implemented")
    code_owned = {"check_status": status, "check_evidence": check["evidence"] if check else [], "updated_at": now,
                  "category": category(rule["id"])}
    definition = {k: v for k, v in (DEFINITIONS.get(rule["id"]) or {}).items()
                  if k in ("title", "condition", "evidence_needed", "savings_method", "risk", "effort", "measurable", "notes") and v}
    if definition:
        code_owned["definition"] = definition
    if rule["id"] in NOT_EVALUATED:
        code_owned["check_reason"] = NOT_EVALUATED[rule["id"]]
    for field, key in DETAIL_FIELDS.items():
        if check and check.get(key):
            code_owned[field] = check[key]
    stale = [f for f in DETAIL_FIELDS if f not in code_owned] + ([] if "check_reason" in code_owned else ["check_reason"]) + (
        [] if "definition" in code_owned else ["definition"])
    table_owned = {k: rule.get(k) for k in ("pdf_section", "action", "criteria", "quality", "pdf_thresholds", "source_thresholds", "data_sources",
                                            "notes", "source_url", "source_title", "basis", "billing_evidence")}
    table_owned.update(source=rule.get("source") or SOURCE, enabled=True, parameters=defaults(rule["id"]) if check else {})
    names, values, sets = {}, {}, []

    def name(n):
        key = f"#a{len(names)}"
        names[key] = n
        return key

    def value(v):
        key = f":v{len(values)}"
        values[key] = ser.serialize(_dynamo(v))
        return key

    for k, v in code_owned.items():
        sets.append(f"{name(k)} = {value(v)}")
    for k, v in table_owned.items():
        if v is not None:
            n = name(k)
            sets.append(f"{n} = if_not_exists({n}, {value(v)})")
    expression = "SET " + ", ".join(sets) + (" REMOVE " + ", ".join(name(f) for f in stale) if stale else "")
    return {"TableName": table, "Key": {"service": {"S": service}, "rule_id": {"S": rule["id"]}}, "UpdateExpression": expression,
            "ExpressionAttributeNames": names, "ExpressionAttributeValues": values, "ReturnValues": "ALL_NEW"}
