"""Plain-English explanations of the EC2-Other rules.

Each rule has four short parts: what it looks at, when it flags, why it matters and what to do next.
Placeholders ({name}) are filled with the rule's current thresholds from the rules table, so the text always matches the test.
"""
import re

# The cost of the latest 7 complete days scaled to a month.
RATE = "monthly cost at the current rate (last 7 days scaled to a month)"

PLAIN = {
    # ------------------------------------------------------------------ EC2-Other overall
    "ec2-other-cost-growth": dict(
        what="Each EC2-Other charge type (for example gp3 storage, NAT data, public IPv4) in each account and Region.",
        flag="Flags a charge type when this week costs at least {growth_pct:g}% more than last week, the increase is at least "
             "${min_increase_usd:g}, and the " + RATE + " is at least ${min_projected_usd:g}.",
        why="A sudden jump usually means something new was created or a setting changed.",
        next="Open the account and Region and find what was created or changed around the time the cost went up."),
    "ec2-other-unclassified-usage-type": dict(
        what="EC2-Other charge types that CostLens cannot place in any component (EBS, snapshots, IPv4, NAT, data transfer, CPU credits).",
        flag="Flags them when together they cost at least ${min_monthly_usd:g} a month or {min_share_pct:g}% of all EC2-Other cost.",
        why="Unknown charges are not checked by any rule, so savings could be hidden there.",
        next="Tell the CostLens team which feature the charge belongs to so a rule can cover it (shown on Govern)."),
    "ec2-other-top-cost-driver": dict(
        what="Each EC2-Other charge type and operation in each account and Region.",
        flag="Flags it when it is at least {parent_share_pct:g}% of the EC2-Other cost in that account and Region, or the "
             + RATE + " is at least ${min_projected_usd:g}, or the account is in the top {top_pct:g}% of accounts for this charge.",
        why="This is a pointer to where the money goes, not proof of waste.",
        next="Start reviews with the biggest items; the other EC2-Other rules say whether anything can be removed or made cheaper."),
    # ------------------------------------------------------------------ EBS volumes
    "ebs-delete-unattached-volumes": dict(
        what="EBS volumes that AWS Compute Optimizer marks as Idle (not attached to any instance).",
        flag="Flags a volume when it has been charged for storage on at least {min_consecutive_days:g} days in a row.",
        why="A volume that is not attached does no work but is billed in full.",
        next="Take a snapshot if the data might be needed, then delete the volume. Savings = the volume's last 30 days of cost."),
    "ebs-convert-gp2-to-gp3": dict(
        what="gp2 volumes that AWS Compute Optimizer has analysed.",
        flag="Flags a volume when Compute Optimizer recommends gp3, says the performance risk is at most {max_performance_risk:g} "
             "(0 = very low), gp3 is cheaper, and the volume has been gp2 for at least {min_days:g} days.",
        why="gp3 costs about 20% less than gp2 for the same size and gives at least the same baseline performance.",
        next="Change the volume type to gp3 (no downtime). Savings = last 30 days of cost × the price difference."),
    "ebs-rightsize-volume-capacity": dict(
        what="EBS volumes that AWS Compute Optimizer has analysed.",
        flag="Flags a volume when Compute Optimizer recommends a smaller size with performance risk at most {max_performance_risk:g}, "
             "and the saving is at least ${min_savings_usd:g} a month or {min_savings_pct:g}% of the volume's cost.",
        why="You pay for every GiB provisioned, whether it holds data or not.",
        next="EBS volumes cannot shrink in place: copy the data to a new, smaller volume. Check free space on the instance first."),
    "ebs-rightsize-provisioned-iops": dict(
        what="io1, io2 and gp3 volumes with extra IOPS that AWS Compute Optimizer has analysed.",
        flag="Flags a volume when Compute Optimizer recommends fewer IOPS with performance risk at most {max_performance_risk:g}, "
             "and the saving is at least ${min_savings_usd:g} a month or {min_savings_pct:g}% of the volume's cost.",
        why="Provisioned IOPS are billed whether the workload uses them or not (gp3 includes 3,000 IOPS for free).",
        next="Lower the IOPS setting on the volume (online change). Savings = IOPS cost × the share of paid IOPS removed."),
    "ebs-rightsize-gp3-throughput": dict(
        what="gp3 volumes with extra throughput that AWS Compute Optimizer has analysed.",
        flag="Flags a volume when Compute Optimizer recommends less throughput with performance risk at most {max_performance_risk:g} "
             "and the saving is at least ${min_savings_usd:g} a month.",
        why="Throughput above the free 125 MiB/s is billed whether it is used or not.",
        next="Lower the throughput setting on the volume (online change)."),
    "ebs-high-cost-volume": dict(
        what="Each EBS volume, by its storage, IOPS and throughput charges. Volumes that already have a Compute Optimizer "
             "recommendation are skipped (that rule reports them).",
        flag="Flags a volume when the " + RATE + " is at least ${min_projected_usd:g}, or its cost grew at least {growth_pct:g}% "
             "week on week, or it is in the most expensive {top_key_pct:g}% of volumes.",
        why="A few large or fast volumes often make up most of the EBS bill.",
        next="Check with the owner that the size, type and performance are still needed."),
    "ebs-magnetic-or-previous-generation-volume": dict(
        what="Magnetic (standard), sc1, st1 and io1 volumes. Volumes where Compute Optimizer already recommends a safe change are skipped.",
        flag="Flags a volume when the " + RATE + " is at least ${min_projected_usd:g}.",
        why="Older volume types are often more expensive or slower than gp3 or io2.",
        next="Review the workload before changing: large sequential workloads on st1/sc1 may not be cheaper on gp3."),
    "ebs-compute-optimizer-coverage-gap": dict(
        what="Billed EBS volumes per account, compared with the volumes in the Compute Optimizer export.",
        flag="Flags an account when Compute Optimizer covers less than {min_coverage_pct:g}% of its volumes or of their cost.",
        why="Volumes without Compute Optimizer data cannot get the gp3, rightsizing or unattached recommendations.",
        next="Opt the account in to Compute Optimizer for EBS (shown on Govern, not counted as savings)."),
    # ------------------------------------------------------------------ EBS snapshots
    "ebs-snapshot-cost-growth": dict(
        what="Snapshot storage cost in each account and Region.",
        flag="Flags it when the last 14 days cost at least {growth14_pct:g}% more than the 14 days before, the stored amount has "
             "stayed higher, and the " + RATE + " is at least ${min_projected_usd:g}.",
        why="Steady growth usually means snapshots are created but never deleted.",
        next="Check that a retention policy (for example Data Lifecycle Manager or AWS Backup) removes old snapshots."),
    "ebs-old-snapshot-cost-investigation": dict(
        what="Snapshots and when each first appeared in the billing data.",
        flag="Flags an account and Region when snapshots billed for at least {min_age_days:g} days cost at least "
             "${min_cost30_usd:g} in the last 30 days.",
        why="Old snapshots are often forgotten. Age alone does not prove they are unneeded (they may be backups or AMIs).",
        next="List the old snapshots, check whether an AMI or backup plan uses them, and delete or archive the rest."),
    "ebs-orphaned-ami-snapshot-investigation": dict(
        what="Snapshots in accounts and Regions where no EC2 instance has run in the last 30 days.",
        flag="Flags them when snapshots billed for at least {min_age_days:g} days cost at least ${min_cost30_usd:g} in the last 30 days.",
        why="Snapshots left behind in a Region with no instances are likely leftovers of old AMIs or projects.",
        next="Check for AMIs that use them; deregister unused AMIs and delete their snapshots."),
    "ebs-snapshot-archive-opportunity": dict(
        what="Monthly snapshot storage cost in each account and Region over the last 3 complete months.",
        flag="Flags it when the monthly cost changed by at most {max_change_pct:g}% over 3 months, there were no archive "
             "restores, and the " + RATE + " is at least ${min_projected_usd:g}.",
        why="Snapshots kept unchanged for months are candidates for the archive tier, which costs about 75% less.",
        next="Move snapshots that must be kept 90+ days and are rarely restored to the archive tier. Savings are not calculated "
             "(archive is billed on full size and has a 90-day minimum)."),
    "ebs-snapshot-archive-retrieval-cost": dict(
        what="Charges for restoring snapshots from the archive tier.",
        flag="Flags it when restore charges appear in at least {min_months:g} months, or the " + RATE + " is at least "
             "${min_projected_usd:g}, or the cost grew at least {growth_pct:g}% week on week.",
        why="Frequent restores can cost more than the archive saves.",
        next="Keep snapshots that are restored often in the standard tier."),
    "ebs-fast-snapshot-restore-cost": dict(
        what="Fast Snapshot Restore charges per snapshot.",
        flag="Flags a snapshot when Fast Snapshot Restore has been on for at least {min_consecutive_hours:g} hours in a row, or "
             "the " + RATE + " is at least ${min_projected_usd:g}.",
        why="Fast Snapshot Restore is billed every hour it is enabled, per Availability Zone, even when no volume is created.",
        next="Turn it off when fast volume creation is no longer needed."),
    "ebs-direct-api-cost": dict(
        what="EBS direct API charges (reading or writing snapshot blocks, often used by backup tools).",
        flag="Flags it when the " + RATE + " is at least ${min_projected_usd:g} and grew at least {growth_pct:g}% week on week, "
             "or the API was used in every hour for {every_hour_days:g} days in a row.",
        why="A backup tool polling all the time can create steady API charges.",
        next="Check the backup tool's schedule and change tracking settings."),
    # ------------------------------------------------------------------ Public IPv4
    "ec2-public-ipv4-high-cost": dict(
        what="Public IPv4 address charges in each account and Region (AWS charges for every public IPv4 address, in use or not).",
        flag="Flags it when the " + RATE + " is at least ${min_projected_usd:g}, or the cost grew at least {growth_pct:g}% "
             "week on week, or the account is in the top {top_pct:g}% of accounts.",
        why="Each address costs about $3.60 a month; many addresses add up.",
        next="Remove addresses that are not needed; use private addresses, a load balancer or IPv6 where possible."),
    "ec2-idle-public-ipv4-address": dict(
        what="Elastic IP addresses that are billed as idle (allocated but not attached to a running resource).",
        flag="Flags an address when it has been idle for at least {min_consecutive_hours:g} hours in a row, or on at least "
             "{min_days:g} of the last 30 days.",
        why="An idle address does nothing but is billed every hour.",
        next="Release the address, or attach it to a running resource. Savings = the address's last 30 days of cost."),
    "ec2-continuously-used-public-ipv4-review": dict(
        what="Public IPv4 addresses that are in use, per account and Region.",
        flag="Flags it when addresses were in use on at least {persistent_days:g} days and the " + RATE
             + " is at least ${min_projected_usd:g}.",
        why="The addresses are used, so this is an architecture question, not waste.",
        next="Consider whether instances need public addresses, or can sit behind a load balancer, NAT gateway, CloudFront or use IPv6."),
    "ec2-public-ipv4-growth-spike": dict(
        what="The number of public IPv4 addresses billed each hour, per account and Region.",
        flag="Flags it when, for at least {min_elevated_hours:g} hours, the count was at least {level_abs:g} addresses above and "
             "{level_pct:g}% higher than the previous week's average.",
        why="A jump in addresses usually means new instances or load balancers were launched with public IPs.",
        next="Find what was launched and whether it needs public addresses."),
    # ------------------------------------------------------------------ NAT gateways
    "nat-gateway-high-hour-cost": dict(
        what="The hourly charge of each NAT gateway (billed whether traffic flows or not).",
        flag="Flags a gateway when the " + RATE + " is at least ${min_projected_usd:g}, or the cost grew at least {growth_pct:g}% "
             "week on week, or the account is in the top {top_pct:g}% of accounts.",
        why="Every NAT gateway costs a fixed amount per hour; many gateways add up.",
        next="Check whether each VPC and Availability Zone really needs its own NAT gateway."),
    "nat-gateway-low-data-to-hour-ratio": dict(
        what="Each NAT gateway's hours and the data it processed in the last 7 days.",
        flag="Flags a gateway when it ran all {min_hours7:g} hours of the week, processed less than {max_gb_per_day:g} GB a day, "
             "and the " + RATE + " is at least ${min_projected_usd:g}.",
        why="A gateway with almost no traffic is paid for but barely used.",
        next="Check the route tables; remove the gateway or share another one if nothing depends on it."),
    "nat-gateway-high-processing-cost": dict(
        what="NAT gateway data processing charges (per GB) in each account and Region.",
        flag="Flags it when the " + RATE + " is at least ${min_projected_usd:g}, or the cost grew at least {growth_pct:g}% "
             "week on week, or it is at least {parent_share_pct:g}% of the EC2-Other cost there.",
        why="Every GB through a NAT gateway is charged; traffic to AWS services can often avoid the NAT gateway.",
        next="Find the biggest traffic sources (VPC Flow Logs) and use VPC endpoints for AWS services."),
    "nat-gateway-aws-service-traffic-opportunity": dict(
        what="NAT processing cost next to S3 and DynamoDB usage in the same account and Region.",
        flag="Flags it when the NAT " + RATE + " is at least ${min_projected_usd:g} and S3 plus DynamoDB charges are at least "
             "{min_target_share_pct:g}% of the NAT processing cost.",
        why="Traffic to S3 and DynamoDB can go through free gateway endpoints instead of the NAT gateway. Billing cannot show the "
            "traffic destination, so this is a likely opportunity, not proof.",
        next="Check the route tables and add S3 and DynamoDB gateway endpoints if they are missing."),
    "nat-gateway-cross-az-cost-signal": dict(
        what="NAT processing and inter-Availability Zone transfer, hour by hour, in each account and Region.",
        flag="Flags it when the NAT " + RATE + " is at least ${min_projected_usd:g} and the two rise and fall together "
             "(correlation at least {min_correlation:g}).",
        why="Instances using a NAT gateway in another Availability Zone pay for both NAT processing and cross-AZ transfer.",
        next="Give each Availability Zone its own NAT gateway route, or check which subnets route across zones."),
    "nat-gateway-cost-without-visible-bytes": dict(
        what="Each NAT gateway's hourly charge compared with the data it processed.",
        flag="Flags a gateway when it was billed for at least {min_zero_hours:g} hours in a row with no data processed at all.",
        why="A gateway with no traffic at all is very likely unused.",
        next="Check route tables for references to it and delete it if nothing uses it."),
    "nat-gateway-consolidation-opportunity": dict(
        what="All NAT gateways in each account and Region and the data each processed over 14 days.",
        flag="Flags an account and Region when at least {min_gateways:g} gateways each processed less than {max_gb_per_day:g} GB a day.",
        why="Several quiet gateways could often be replaced by fewer, but fewer gateways can reduce resilience and add cross-AZ cost.",
        next="Review the VPC design; savings depend on the target design, so none are calculated."),
    # ------------------------------------------------------------------ Data transfer
    "ec2-inter-az-data-transfer-high-cost": dict(
        what="Data transfer between Availability Zones in each account and Region.",
        flag="Flags it when the " + RATE + " is at least ${min_projected_usd:g}, or the cost grew at least {growth_pct:g}% "
             "week on week, or it is at least {parent_share_pct:g}% of the EC2-Other cost there.",
        why="Traffic between Availability Zones is charged in both directions.",
        next="Find chatty services across zones (databases, caches, load balancers) and keep traffic within a zone where resilience allows."),
    "ec2-inter-region-data-transfer-high-cost": dict(
        what="Data sent from one AWS Region to another, per account and Region.",
        flag="Flags it when the " + RATE + " is at least ${min_projected_usd:g} or the cost grew at least {growth_pct:g}% week on week.",
        why="Inter-Region transfer is charged per GB and often comes from replication or backups.",
        next="Check what replicates or copies data between Regions and whether all of it is needed."),
    "ec2-internet-data-transfer-out-high-cost": dict(
        what="Data sent from EC2 to the internet, per account and Region.",
        flag="Flags it when the " + RATE + " is at least ${min_projected_usd:g}, or the cost grew at least {growth_pct:g}% "
             "week on week, or it is at least {parent_share_pct:g}% of the EC2-Other cost there.",
        why="Internet transfer is one of the most expensive per-GB charges.",
        next="Consider CloudFront (cheaper transfer and caching), compression and smaller responses."),
    "ec2-data-transfer-hourly-spike": dict(
        what="Each data transfer type, hour by hour, compared with the same hour over the previous 4 weeks.",
        flag="Flags it when transfer was at least {baseline_multiple:g} times its usual level, and at least {min_excess:g} GB above it, "
             "for at least {min_consecutive_hours:g} hours in a row.",
        why="A spike can be a one-off job, a misconfiguration or a data leak.",
        next="Match the spike time with deployments, jobs or incidents."),
    "ec2-data-transfer-new-route-signal": dict(
        what="Data transfer routes (Region to Region, or between zones) that were not billed in the previous 4 weeks.",
        flag="Flags a new route when it cost at least ${min_new_cost7_usd:g} in the last 7 days, or ran for at least "
             "{min_consecutive_hours:g} hours in a row.",
        why="A new route means a new data flow, which is often unplanned.",
        next="Find which service started sending data on that route."),
    "ec2-cross-region-replication-review": dict(
        what="Each Region-to-Region transfer route.",
        flag="Flags a route when data was sent on at least {min_consecutive_days:g} days in a row and the " + RATE
             + " is at least ${min_projected_usd:g}.",
        why="Steady daily transfer is typical of replication, cross-Region backup or central logging.",
        next="Confirm the replication is needed and covers only the data that must be copied."),
    "ec2-bi-directional-transfer-review": dict(
        what="Pairs of Regions that send data to each other in both directions.",
        flag="Flags a pair when the two directions together cost at least ${min_projected_usd:g} a month at the current rate.",
        why="Data flowing both ways can mean duplicated replication or services in the wrong Region.",
        next="Check whether the workloads could sit in the same Region or replicate in one direction only."),
    "ec2-data-transfer-unattributed-cost": dict(
        what="Data transfer charges that carry no resource ID in the bill.",
        flag="Flags them when they cost at least ${min_cost28_usd:g} over 28 days.",
        why="Without a resource ID the cost cannot be assigned to an owner.",
        next="Shown on Govern as a data-quality finding; use VPC Flow Logs to find the source."),
    # ------------------------------------------------------------------ CPU credits
    "ec2-cpu-credit-high-cost": dict(
        what="Extra CPU credit charges of each burstable instance (T2/T3/T4g in unlimited mode).",
        flag="Flags an instance when the " + RATE + " is at least ${min_projected_usd:g}, or credits cost at least "
             "{ref_share_pct:g}% of the instance's running cost, or they were charged on at least {min_days:g} of the last 30 days.",
        why="A burstable instance that keeps needing extra credits is too small for its workload.",
        next="Compare with a fixed-performance instance (for example M or C family) of similar size."),
    "ec2-cpu-credit-sustained-usage": dict(
        what="Extra CPU credit charges compared with the instance's running hours over the last 7 days.",
        flag="Flags an instance when credits were charged in at least {active_hours_pct:g}% of the hours it ran.",
        why="Constant credit use means the instance runs above its baseline nearly all the time.",
        next="A fixed-performance instance is usually cheaper for constant load; check CPU use before changing."),
    "ec2-cpu-credit-cost-spike": dict(
        what="Each instance's CPU credit cost, hour by hour, compared with the same hour over the previous 4 weeks.",
        flag="Flags an instance when credit cost was at least {baseline_multiple:g} times its usual level, and at least "
             "${min_excess:g} an hour above it, for at least {min_consecutive_hours:g} hours in a row.",
        why="A sudden rise in credits usually means a runaway process or a change in load.",
        next="Check the instance's processes and recent deployments."),
    "ec2-surplus-credit-charge-review": dict(
        what="Extra (surplus) CPU credit charges of each instance in unlimited mode.",
        flag="Flags an instance when credits were charged on at least {min_days_in_7:g} of the last 7 days, or the "
             + RATE + " is at least ${min_projected_usd:g}.",
        why="Unlimited mode charges for every credit used above the baseline.",
        next="Decide whether the instance should be larger, a different family, or in standard mode."),
    # ------------------------------------------------------------------ Other EBS and EC2 features
    "ebs-volume-initialization-rate-cost": dict(
        what="Charges for provisioned volume initialization rate (faster loading of volumes created from snapshots).",
        flag="Flags a volume when it is used for at least {min_consecutive_hours:g} hours in a row, or the " + RATE
             + " is at least ${min_projected_usd:g}.",
        why="The feature is only needed while a new volume is loading.",
        next="Check that it is used only when fast initialization is really needed."),
    "ebs-snapshot-copy-cost": dict(
        what="Charges for copying snapshots (often between Regions).",
        flag="Flags it when the " + RATE + " is at least ${min_projected_usd:g}, or the cost grew at least {growth_pct:g}% "
             "week on week, or copies ran on at least {min_consecutive_days:g} days in a row.",
        why="Daily copies of full snapshots to another Region add both copy and storage cost.",
        next="Check the copy schedule and retention in the backup policy."),
    "ebs-multi-attach-cost-review": dict(
        what="Other EBS options (for example Multi-Attach or other specialised features).",
        flag="Flags it when the option was billed on at least {persistent_days:g} days and the " + RATE
             + " is at least ${min_projected_usd:g}.",
        why="Specialised options are sometimes left on after they are no longer needed.",
        next="Confirm the option is still needed."),
    "ec2-capacity-feature-other-cost": dict(
        what="EC2-Other charges that no other component covers (for example capacity reservations or dedicated features).",
        flag="Flags a charge when the " + RATE + " is at least ${min_projected_usd:g} or the cost grew at least "
             "{growth_pct:g}% week on week.",
        why="These charges are not checked by any other rule.",
        next="Find which feature the charge belongs to and whether it is still needed."),
}


def plain(rule_id, value):
    """The four-part explanation with current thresholds. value(name) returns the rule's parameter."""
    text = PLAIN.get(rule_id)
    if not text:
        return None
    from .ec2_other_rules import RULES
    fmt = {n: value(n) for n, v in RULES[rule_id]["params"].items() if not isinstance(v, (list, str))}
    if "percentile" in fmt:
        fmt["top_pct"] = 100 - fmt["percentile"]
    if "key_percentile" in fmt:
        fmt["top_key_pct"] = 100 - fmt["key_percentile"]
    return {part: text[part].format(**fmt) for part in ("what", "flag", "why", "next")}


def plain_conditions(met):
    """Turn the technical test results into plain words."""
    out = []
    for m in met:
        m = re.sub(r"account above the (\d+)th percentile", lambda g: f"account in the top {100 - int(g[1])}% of accounts", m)
        m = re.sub(r"above the (\d+)th percentile of comparable items", lambda g: f"in the most expensive {100 - int(g[1])}% of comparable items", m)
        m = (m.replace("≥", "at least").replace("< ", "less than ").replace("×", " times")
              .replace("projected monthly cost", "monthly cost at the current rate")
              .replace("the same-hour 28-day baseline", "the usual level for that hour")
              .replace("the same-hour baseline", "the usual level for that hour")
              .replace("30-day cost", "cost over the last 28 days"))
        out.append(m)
    return out
