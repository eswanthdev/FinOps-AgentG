"""Plain-English explanations of the VPC / Networking rules: what each looks at, when it flags, why it matters, what to do.

Placeholders ({name}) are filled with the rule's current thresholds from the rules table.
"""
RATE = "monthly cost at the current rate (last 7 days scaled to a month)"
WOW = "grew at least {growth_pct:g}% and ${min_increase_usd:g} week on week"


def P(what, flag, why, next):
    return dict(what=what, flag=flag, why=why, next=next)


PLAIN = {
    # ------------------------------------------------------------------ interface endpoints
    "vpc-interface-endpoint-low-utilization": P(
        "Each interface VPC endpoint: the hours it is billed and the data it processed in the last 7 days.",
        "Flags an endpoint that was billed for all {min_hours7:g} hours of the week, processed less than {max_gb_7d:g} GB in total, "
        "and has a " + RATE + " of at least ${min_projected_usd:g}.",
        "An endpoint is billed every hour in every Availability Zone, even when almost nothing uses it.",
        "Check which applications use the endpoint; remove it, or keep it in fewer Availability Zones, if it is not needed."),
    "vpc-interface-endpoint-no-visible-traffic": P(
        "Each interface VPC endpoint's hourly charge compared with its processed-data charges.",
        "Flags an endpoint billed on at least {min_consecutive_days:g} days in a row with no processed data for at least "
        "{min_zero_hours:g} hours in a row, and a " + RATE + " of at least ${min_projected_usd:g}.",
        "No traffic at all for a week suggests nothing uses the endpoint. Marked POSSIBLY_UNUSED when the endpoint showed traffic "
        "earlier, PARTIAL_EVIDENCE when no traffic records exist for it (some traffic may not be billed per endpoint).",
        "Confirm in VPC Flow Logs or CloudWatch metrics that the endpoint is idle before deleting it."),
    "vpc-interface-endpoint-high-hour-cost": P(
        "The hourly charge of each interface VPC endpoint.",
        "Flags an endpoint when the " + RATE + " is at least ${min_projected_usd:g}, or its cost " + WOW + ", or it is at least "
        "{parent_share_pct:g}% of the VPC/networking cost in the account and Region.",
        "Endpoints deployed in many Availability Zones or VPCs add up quickly.",
        "Check how many Availability Zones the endpoint really needs and whether VPCs could share endpoints."),
    "vpc-interface-endpoint-high-processing-cost": P(
        "The data processing charge (per GB) of each interface VPC endpoint.",
        "Flags an endpoint when the " + RATE + " is at least ${min_projected_usd:g}, or its cost " + WOW + ", or it is among the most "
        "expensive {top_key_pct:g}% of endpoints, or it is at least {parent_share_pct:g}% of the VPC/networking cost there.",
        "High processing means a lot of traffic to one AWS service through the endpoint.",
        "For S3 and DynamoDB, a free gateway endpoint can replace an interface endpoint; otherwise check what generates the traffic."),
    "vpc-interface-endpoint-duplicate-signal": P(
        "Interface endpoints in the same account and Region that are billed all the time but carry little traffic.",
        "Flags an account and Region when at least {min_endpoints:g} endpoints were billed in every hour for {continuous_days:g} days, each "
        "processed less than {max_gb_per_day:g} GB a day, and together cost at least ${min_projected_usd:g} a month.",
        "Several quiet endpoints can be duplicates. Billing cannot show which service each serves, so this is only a signal.",
        "List the endpoints in the VPC console and check for duplicates of the same service."),
    "vpc-interface-endpoint-vs-centralized-endpoint-scenario": P(
        "Interface endpoints repeated across many VPCs that could be shared from one central VPC.",
        "Not evaluated: billing data does not show which AWS service each endpoint serves or how VPCs route to it.",
        "Central endpoints shared through Transit Gateway can replace many copies, but add Transit Gateway processing cost.",
        "Review endpoint copies per service in your network design; CostLens cannot model the saving."),
    "vpc-gwlb-endpoint-low-utilization": P(
        "Each Gateway Load Balancer endpoint (used for traffic inspection) and the data it processed.",
        "Flags an endpoint billed for all {min_hours7:g} hours of the week with less than {max_gb_per_day:g} GB a day, and a "
        + RATE + " of at least ${min_projected_usd:g}.",
        "An inspection endpoint with almost no traffic may be left over, but it may also protect a quiet path.",
        "Validate the security inspection design before removing anything."),
    "vpc-gwlb-endpoint-high-cost": P(
        "Each Gateway Load Balancer endpoint's hourly and processing charges together.",
        "Flags an endpoint when the " + RATE + " is at least ${min_projected_usd:g}, or its cost " + WOW + ", or its processing is at least "
        "{ref_parent_share_pct:g}% of the VPC/networking cost there.",
        "All traffic routed through inspection pays the processing charge.",
        "Check whether all routed traffic needs inspection."),
    # ------------------------------------------------------------------ Transit Gateway
    "vpc-transit-gateway-idle-attachment": P(
        "Each Transit Gateway attachment and the Transit Gateway data processed in its account and Region.",
        "Flags an attachment billed for all {min_hours7:g} hours of the week, with a " + RATE + " of at least ${min_projected_usd:g}, when "
        "all Transit Gateway processing in the account and Region was less than {max_gb_7d:g} GB in the week.",
        "Billing records processing on the gateway, not the attachment; when the whole account and Region carries almost nothing, the "
        "attachment carries almost nothing too.",
        "Check the attachment's route tables and remove it if no traffic should use it."),
    "vpc-transit-gateway-high-attachment-cost": P(
        "Transit Gateway attachment charges in each account and Region.",
        "Flags it when the " + RATE + " is at least ${min_projected_usd:g}, or the cost " + WOW + ", or the attachment hours grew at least "
        "{usage_growth_pct:g}%, or attachment cost grew at least {growth_gap_points:g} points faster than processing.",
        "Each attachment costs about $36 a month; attachments added without more traffic increase cost without adding use.",
        "Review new attachments and whether VPCs can share them."),
    "vpc-transit-gateway-high-processing-cost": P(
        "Transit Gateway data processing charges (per GB) per gateway.",
        "Flags a gateway when the " + RATE + " is at least ${min_projected_usd:g}, or its cost " + WOW + ", or it is among the most expensive "
        "{top_key_pct:g}% of gateways, or it is at least {parent_share_pct:g}% of the VPC/networking cost there.",
        "Every GB through a Transit Gateway is charged, including traffic between VPCs that could peer directly.",
        "Find the largest traffic flows (Transit Gateway Flow Logs) and check whether direct peering or endpoints fit better."),
    "vpc-transit-gateway-low-traffic-attachment-fleet": P(
        "All Transit Gateway attachments in an account and Region that are billed all the time.",
        "Flags an account and Region with at least {min_attachments:g} attachments billed in every hour for {continuous_days:g} days, average "
        "processing below {max_gb_per_day:g} GB a day per attachment, and at least ${min_projected_usd:g} a month together.",
        "Many quiet attachments may be left over or could be consolidated; the per-attachment traffic is an average (PARTIAL_EVIDENCE).",
        "Review removal, VPC peering, shared attachments or consolidation; some attachments exist for resilience or separate route domains."),
    "vpc-transit-gateway-multicast-cost": P(
        "Transit Gateway multicast charges in each account and Region.",
        "Flags it when the " + RATE + " is at least ${min_projected_usd:g}, or the cost " + WOW + ", or it is billed on at least "
        "{non_prod_days:g} days in a non-production account.",
        "Multicast is rarely needed outside specific workloads.",
        "Confirm the multicast domain is still used."),
    "vpc-transit-gateway-cross-region-signal": P(
        "Transit Gateway processing and inter-Region transfer, hour by hour, in each account and Region.",
        "Flags it when the two together cost at least ${min_projected_usd:g} a month at the current rate and at least {overlap_pct:g}% of the "
        "hours with inter-Region transfer also have Transit Gateway processing.",
        "Inter-Region traffic through Transit Gateway peering pays both processing and transfer. This is a routing signal, not proof.",
        "Check Transit Gateway peering routes for traffic that could stay in one Region."),
    "vpc-transit-gateway-vs-peering-scenario": P(
        "Transit Gateways whose traffic comes from a few VPCs, which direct VPC peering could carry more cheaply.",
        "Not evaluated: billing records processing on the gateway, not per VPC pair, so the traffic between VPCs is unknown.",
        "Peering has no processing charge but no transitive routing or central control.",
        "Use Transit Gateway Flow Logs to find dominant VPC pairs; CostLens cannot model the saving."),
    "vpc-transit-gateway-new-attachment-growth": P(
        "The number of Transit Gateway attachments billed each hour in each account and Region.",
        "Flags it when, for at least {min_elevated_hours:g} hours, at least {level_abs:g} more attachments were billed than last week's "
        "average, adding at least ${min_added_usd:g} a month.",
        "A jump in attachments usually means new VPCs or VPNs were connected.",
        "Check that the new attachments are planned."),
}

PLAIN.update({
    # ------------------------------------------------------------------ peering and VPN
    "vpc-peering-high-data-transfer-cost": P(
        "Data transfer over VPC peering connections, per transfer type.",
        "Flags it when the " + RATE + " is at least ${min_projected_usd:g}, or the cost " + WOW + ", or it is at least "
        "{parent_share_pct:g}% of the VPC/networking cost in the account and Region.",
        "Peering is free within one Availability Zone but charged across zones and Regions.",
        "Check which VPCs exchange the most data and whether they can sit in the same zone or Region."),
    "vpc-peering-inter-region-cost": P(
        "Billed outbound data over inter-Region VPC peering, per Region pair (free inbound lines are not counted).",
        "Flags a Region pair when the " + RATE + " is at least ${min_projected_usd:g}, or outbound data grew at least {usage_growth_pct:g}% "
        "and {min_usage_increase:g} GB week on week, or a new Region pair has been billed for {min_consecutive_hours:g} hours in a row.",
        "Inter-Region transfer is charged per GB and new pairs are often unplanned.",
        "Check what started sending data between the Regions."),
    "vpc-peering-vs-transit-gateway-scenario": P(
        "Many peering connections that a Transit Gateway could replace.",
        "Not evaluated: billing does not identify the VPCs at each end of a peering connection.",
        "Transit Gateway simplifies routing but adds attachment and processing charges.",
        "Review the peering mesh in your network design; CostLens cannot model the change."),
    "vpc-site-to-site-vpn-low-utilization": P(
        "Each Site-to-Site VPN connection and the VPN transfer in its account and Region.",
        "Flags a connection billed for all {min_hours7:g} hours of the week, with a " + RATE + " of at least ${min_projected_usd:g}, when all VPN "
        "transfer in the account and Region was less than {max_gb_7d:g} GB in the week.",
        "A VPN with no traffic is paid for every hour, but it may be a standby or disaster-recovery path.",
        "Confirm whether the VPN is a backup path before changing it."),
    "vpc-site-to-site-vpn-high-cost": P(
        "Site-to-Site VPN connection and transfer charges in each account and Region.",
        "Flags it when the " + RATE + " is at least ${min_projected_usd:g}, or the cost " + WOW + ", or the account is in the top "
        "{top_pct:g}% of accounts. The fixed connection cost and the transfer cost are shown separately.",
        "Many VPN connections or heavy VPN traffic can cost more than Direct Connect.",
        "Review the number of connections and the traffic volume."),
    "vpc-site-to-site-vpn-redundancy-review": P(
        "Several Site-to-Site VPN connections in the same account and Region.",
        "Flags it when at least {min_connections:g} connections are billed in every hour for {continuous_days:g} days, all VPN transfer there is "
        "below {max_gb_per_day:g} GB a day, and together they cost at least ${min_projected_usd:g} a month.",
        "Redundant VPNs are often intentional, but some are left over after migrations.",
        "Confirm which connections are needed for resilience."),
    "vpc-client-vpn-endpoint-low-utilization": P(
        "Each Client VPN endpoint and the client connection-hours on it.",
        "Flags an endpoint billed for all {min_hours7:g} hours of the week with fewer than {max_units_per_day:g} client connection-hours a day "
        "and a " + RATE + " of at least ${min_projected_usd:g}. PARTIAL_EVIDENCE when no connection records exist for the endpoint.",
        "The endpoint's subnet associations are billed every hour, even with no users.",
        "Remove unused subnet associations or the endpoint."),
    "vpc-client-vpn-high-connection-hour-cost": P(
        "Client VPN connection-hour charges in each account and Region.",
        "Flags it when the " + RATE + " is at least ${min_projected_usd:g}, or the cost " + WOW + ", or the account is in the top "
        "{top_pct:g}% of accounts.",
        "Clients that stay connected all day are billed per hour.",
        "Set session timeouts and disconnect idle clients."),
    "vpc-client-vpn-nonbusiness-hours": P(
        "Client VPN connection-hours inside and outside business hours (Monday to Friday 08:00-18:00 UTC).",
        "Flags it when at least {off_hours_pct:g}% of connection-hours fall outside business hours, the pattern lasts at least "
        "{persistent_days:g} days, and the out-of-hours part costs at least ${min_off_hours_usd:g} a month.",
        "Clients left connected overnight and at weekends are billed every hour. Global users and automation can be legitimate.",
        "Check for clients that never disconnect and set idle timeouts."),
    "vpc-vpn-vs-direct-connect-scenario": P(
        "Stable, heavy VPN traffic that Direct Connect could carry more cheaply.",
        "Not evaluated: needs 90 days of VPN traffic and Direct Connect partner, cross-connect and setup prices that are not in billing data.",
        "Direct Connect has lower per-GB transfer but a fixed port cost.",
        "Ask your network team for a Direct Connect quote if VPN traffic is high and steady."),
    # ------------------------------------------------------------------ Direct Connect
    "vpc-direct-connect-low-port-utilization": P(
        "Each Direct Connect port's billed hours, its capacity (from the port type) and the data transferred.",
        "Flags a port billed in at least {min_hours_pct:g}% of the week's hours, costing at least ${min_projected_usd:g} a month, that carried at "
        "most {max_utilization_pct:g}% of its capacity over 7 days.",
        "A port much larger than the traffic could be a smaller (cheaper) port. Billing has no peak bandwidth, so bursts are unknown.",
        "Check peak usage in CloudWatch before choosing a smaller port."),
    "vpc-direct-connect-high-port-cost": P(
        "Direct Connect port charges in each account and Region.",
        "Flags it when the " + RATE + " is at least ${min_projected_usd:g}, or the cost " + WOW + ", or the account is in the top "
        "{top_pct:g}% of accounts.",
        "Port charges are fixed per hour whatever the traffic.",
        "Check the number and size of ports."),
    "vpc-direct-connect-data-transfer-growth": P(
        "Direct Connect data transfer, hour by hour.",
        "Flags it when the " + RATE + " is at least ${min_projected_usd:g}, or the cost " + WOW + ", or transfer was at least "
        "{baseline_multiple:g} times its usual level for {min_consecutive_hours:g} hours in a row.",
        "A rise in transfer usually means a new data flow to on-premises.",
        "Find which workloads started sending more data."),
    "vpc-direct-connect-idle-connection-signal": P(
        "Each Direct Connect port and the data transferred over 30 days.",
        "Flags a port billed on at least {min_days:g} of the last 30 days, costing at least ${min_projected_usd:g} a month, with less than "
        "{max_gb_30d:g} GB transferred in 30 days.",
        "A port with no traffic is paid for but unused, unless it is a standby.",
        "Validate standby, resilience and disaster-recovery needs before any change."),
    "vpc-direct-connect-dedicated-vs-hosted-scenario": P(
        "Direct Connect dedicated and hosted connection options for the current traffic.",
        "Not evaluated: needs 90 days of port history and partner and cross-connect prices that are not in billing data.",
        "Hosted connections can be cheaper for small or variable traffic.",
        "Ask your Direct Connect partner for a comparison."),
    # ------------------------------------------------------------------ IPAM, mirroring, analysis, Lattice
    "vpc-ipam-advanced-tier-cost": P(
        "IPAM Advanced Tier charges (per managed IP address per hour) in each account and Region.",
        "Flags it when the " + RATE + " is at least ${min_projected_usd:g}, or the cost grew at least {growth_pct:g}% and ${min_increase_usd:g} "
        "week on week, or it is at least {parent_share_pct:g}% of the VPC/networking cost there.",
        "Every active IP address in managed pools is charged.",
        "Check whether all scopes and pools need Advanced Tier, or whether the Free Tier is enough."),
    "vpc-ipam-cost-growth": P(
        "The number of IP addresses managed by IPAM each hour.",
        "Flags it when managed IP-hours grew at least {usage_growth_pct:g}%, at least {level_abs:g} more IPs were managed for "
        "{min_elevated_hours:g} hours, and the added cost is at least ${min_added_usd:g} a month.",
        "A jump usually means new VPCs or pools were added to IPAM.",
        "Check that the newly managed address ranges are meant to be monitored."),
    "vpc-ipam-nonproduction-cost": P(
        "IPAM charges in non-production accounts.",
        "Flags a non-production account when non-production accounts make up at least {non_prod_share_pct:g}% of all IPAM cost and cost at least "
        "${min_np_projected_usd:g} a month.",
        "Advanced Tier may not be needed in test accounts, but that is a decision, not a fact.",
        "Decide whether non-production accounts need Advanced Tier."),
    "vpc-traffic-mirroring-high-cost": P(
        "Traffic Mirroring session charges per network interface.",
        "Flags a session when the " + RATE + " is at least ${min_projected_usd:g}, or the cost grew at least {growth_pct:g}% and "
        "${min_increase_usd:g} week on week, or it ran on at least {non_prod_days:g} days in a non-production account.",
        "Mirroring is often turned on for troubleshooting and then forgotten.",
        "Stop sessions that are no longer needed for security monitoring."),
    "vpc-traffic-mirroring-long-running-review": P(
        "How long each Traffic Mirroring session has run without a break.",
        "Flags a session that ran for at least {min_consecutive_hours:g} hours in a row and costs at least ${min_projected_usd:g} a month.",
        "Sessions longer than a troubleshooting window are often forgotten.",
        "Confirm the session is part of permanent security monitoring, or stop it."),
    "vpc-reachability-analyzer-high-run-cost": P(
        "Reachability Analyzer runs (charged per analysis) in each account and Region.",
        "Flags it when runs cost at least ${min_projected_usd:g} a month and either the number of runs grew at least {usage_growth_pct:g}% "
        "week on week or runs happened in every hour for {every_hour_days:g} days.",
        "An automated job running analyses too often adds up.",
        "Check the schedule of the automation that starts the analyses."),
    "vpc-network-access-analyzer-high-assessment-cost": P(
        "Network Access Analyzer assessments (charged per network interface assessed).",
        "Flags it when assessments cost at least ${min_projected_usd:g} a month and either grew at least {usage_growth_pct:g}% week on week or "
        "ran more than once a day on each of the last 7 days.",
        "Assessments run more often than needed add cost.",
        "Check the assessment schedule."),
    "vpc-network-analysis-automation-review": P(
        "Reachability Analyzer and Network Access Analyzer runs together.",
        "Flags it when runs happened on at least {min_consecutive_days:g} days in a row and cost at least ${min_projected_usd:g} a month.",
        "A fixed daily pattern usually means scheduled automation.",
        "Review how often the security and network analysis automation needs to run."),
    "vpc-lattice-low-utilization-service": P(
        "Each VPC Lattice service: its billed hours and processed data in the last 7 days.",
        "Flags a service billed for all {min_hours7:g} hours of the week with less than {max_gb_7d:g} GB processed in total and a "
        + RATE + " of at least ${min_projected_usd:g}.",
        "A Lattice service is billed every hour even with no requests.",
        "Remove services that no client uses."),
    "vpc-lattice-high-service-hour-cost": P(
        "VPC Lattice service-hour charges in each account and Region.",
        "Flags it when the " + RATE + " is at least ${min_projected_usd:g}, or the cost grew at least {growth_pct:g}% and ${min_increase_usd:g} "
        "week on week, or at least {level_abs:g} more services were billed for {min_elevated_hours:g} hours.",
        "Each service adds a fixed hourly charge.",
        "Check that new services are planned and used."),
    "vpc-lattice-high-processing-cost": P(
        "VPC Lattice data processing charges in each account and Region.",
        "Flags it when the " + RATE + " is at least ${min_projected_usd:g}, or the cost " + WOW + ", or the account is in the top "
        "{top_pct:g}% of accounts.",
        "All traffic between services through Lattice is charged per GB.",
        "Find the services with the most traffic."),
    "vpc-lattice-nonproduction-cost": P(
        "VPC Lattice charges in non-production accounts.",
        "Flags a non-production account when non-production makes up at least {non_prod_share_pct:g}% of all Lattice cost, costs at least "
        "${min_np_projected_usd:g} a month, and has been billed on at least {persistent_days:g} days.",
        "Test environments often keep services running when nobody uses them.",
        "Remove or schedule non-production Lattice services."),
})

PLAIN.update({
    # ------------------------------------------------------------------ flow logs
    "vpc-flow-logs-high-ingestion-cost": P(
        "VPC Flow Logs delivery charges (to CloudWatch Logs, S3 or Firehose) in each account and Region.",
        "Flags it when the " + RATE + " is at least ${min_projected_usd:g}, or the cost " + WOW + ", or it is at least "
        "{parent_share_pct:g}% of the CloudWatch logging cost there.",
        "Flow logs on busy VPCs produce a lot of data; every GB delivered is charged.",
        "Log only what you need (for example rejected traffic only, or fewer fields) and prefer S3 over CloudWatch Logs."),
    "vpc-flow-logs-storage-growth": P(
        "Storage of VPC Flow Logs in CloudWatch Logs.",
        "Flags it when the " + RATE + " is at least ${min_projected_usd:g} and the stored amount grew at least {storage_growth_pct:g}% over "
        "14 days without returning to its earlier level.",
        "Flow logs kept forever keep growing. Billing does not show the retention setting.",
        "Set a retention period on the flow-log log groups."),
    "vpc-flow-logs-duplicate-destination-signal": P(
        "Flow-log delivery to CloudWatch Logs, S3 and Firehose in the same account and Region.",
        "Flags it when flow logs go to at least {min_destinations:g} destinations, cost at least ${min_projected_usd:g} a month, and at least "
        "{overlap_pct:g}% of the delivery hours deliver to two or more destinations at once.",
        "The same flow logs sent to several places are paid for more than once. This is a signal, not proof of duplicate content.",
        "Check whether each destination is needed."),
    "vpc-flow-logs-hourly-spike": P(
        "Flow-log delivery volume, hour by hour, compared with the same hour over the previous 4 weeks.",
        "Flags it when delivery was at least {baseline_multiple:g} times its usual level, and at least {min_excess:g} GB above it, for at least "
        "{min_consecutive_hours:g} hours in a row.",
        "A spike in flow logs mirrors a spike in network traffic (for example a scan, an attack or a new data flow).",
        "Match the spike time with traffic changes."),
    # ------------------------------------------------------------------ data transfer
    "vpc-inter-az-data-transfer-high-cost": P(
        "Transfer between Availability Zones billed to networking services (Transit Gateway, endpoints, peering), per operation.",
        "Flags it when the " + RATE + " is at least ${min_projected_usd:g}, or the cost " + WOW + ", or it is at least "
        "{parent_share_pct:g}% of the VPC/networking cost in the account and Region.",
        "Cross-zone traffic is charged in both directions. EC2 instance transfer is checked in EC2-Other.",
        "Find which flows cross zones; do not assume a specific design caused it."),
    "vpc-inter-region-data-transfer-high-cost": P(
        "Billed outbound inter-Region transfer billed to networking services, per Region pair.",
        "Flags a Region pair when the " + RATE + " is at least ${min_projected_usd:g}, or the cost " + WOW + ", or it is at least "
        "{parent_share_pct:g}% of the VPC/networking cost there. Free inbound lines are not counted.",
        "Inter-Region transfer is charged per GB.",
        "Check replication and cross-Region routing."),
    "vpc-internet-egress-high-cost": P(
        "Internet egress billed to networking services.",
        "Flags it when the " + RATE + " is at least ${min_projected_usd:g}, or the cost " + WOW + ", or it is at least "
        "{parent_share_pct:g}% of the VPC/networking cost there.",
        "Internet transfer is one of the most expensive per-GB charges.",
        "Find the source of the traffic; CloudFront or compression may reduce it."),
    "vpc-data-transfer-hourly-spike": P(
        "Each networking transfer type (inter-AZ, inter-Region, internet, peering, endpoint cross-AZ), hour by hour, compared with the "
        "same hour over the previous 4 weeks.",
        "Flags a transfer type when it was at least {baseline_multiple:g} times its usual level, and at least {min_excess:g} GB above it, "
        "for at least {min_consecutive_hours:g} hours in a row.",
        "A spike can be a one-off job, a misconfiguration or a data leak.",
        "Match the spike time with deployments, jobs or incidents."),
    "vpc-new-data-transfer-route": P(
        "Networking transfer types and operations (for example a new Region pair) that were not billed in the previous 4 weeks.",
        "Flags a new route that cost at least ${min_new_cost7_usd:g} in the last 7 days and ran for at least {min_consecutive_hours:g} hours in a row.",
        "A new route means a new data flow, which is often unplanned.",
        "Find which service started sending data on that route."),
    "vpc-bidirectional-inter-region-transfer": P(
        "Pairs of Regions that send billed data to each other in both directions.",
        "Flags a pair when both directions are billed on at least {min_consecutive_days:g} days in a row and together cost at least "
        "${min_projected_usd:g} a month at the current rate.",
        "Data flowing both ways can mean duplicated replication or services split across Regions.",
        "Check whether the workloads could sit in one Region or replicate in one direction only."),
    "vpc-data-transfer-cloudfront-opportunity": P(
        "Internet egress from load balancers and API Gateway (HTTP resources).",
        "Flags a resource with internet egress of at least ${min_projected_usd:g} a month at the current rate, billed on at least "
        "{persistent_days:g} days.",
        "CloudFront transfer is often cheaper and caching reduces origin traffic. Savings are not calculated (SCENARIO_ONLY) because "
        "cacheability and request volume are unknown.",
        "Evaluate putting CloudFront in front of the resource."),
    "vpc-data-transfer-unattributed-cost": P(
        "Networking transfer charges that carry no resource ID in the bill.",
        "Flags them when they cost at least ${min_projected_usd:g} a month at the current rate.",
        "Without a resource ID the cost cannot be assigned to an owner.",
        "Shown on Govern as a visibility finding; use VPC Flow Logs to find the source."),
    "vpc-cross-account-resource-cost": P(
        "Networking charges for resources owned by another account (the account in the resource ARN differs from the billed account).",
        "Flags a resource when the " + RATE + " is at least ${min_projected_usd:g} or its cost " + WOW + ".",
        "Shared resources (for example a central Transit Gateway) are billed to consumer accounts and are easy to overlook.",
        "Agree with the resource owner how the shared cost is used and allocated."),
    "vpc-shared-network-cost-allocation-gap": P(
        "Networking cost (endpoints, Transit Gateway, VPN, Direct Connect, Lattice, flow logs, transfer) and its allocation tags.",
        "Flags an account and Region with at least ${min_monthly_usd:g} of networking cost a month when at least {min_unallocated_pct:g}% of it "
        "has no application, environment, owner, business-unit or cost tag.",
        "Untagged shared cost cannot be charged back to the teams that use it.",
        "Activate cost-allocation tags and tag networking resources (shown on Govern)."),
    # ------------------------------------------------------------------ networking overall
    "vpc-centralized-network-cost-concentration": P(
        "Total networking cost per account.",
        "Flags an account that carries at least {min_share_pct:g}% of all networking cost and at least ${min_projected_usd:g} a month.",
        "Central network accounts often pay for traffic that other teams cause. This is a cost-allocation finding, not waste.",
        "Allocate the shared cost to the workload accounts (shown on Govern)."),
    "vpc-networking-cost-growth": P(
        "All VPC/networking cost (without NAT gateways and public IPv4) in each account and Region.",
        "Flags it when the " + RATE + " is at least ${min_projected_usd:g}, and this week costs at least {growth_pct:g}% and "
        "${min_increase_usd:g} more than last week.",
        "A sudden jump usually means new network resources or a new traffic flow.",
        "Open the other networking findings for the account and Region to see what changed."),
    "vpc-networking-hourly-spike": P(
        "All VPC/networking cost, hour by hour, compared with the same hour over the previous 4 weeks.",
        "Flags it when an hour cost at least {baseline_multiple:g} times its usual level, and at least ${min_excess:g} more, for at least "
        "{min_consecutive_hours:g} hours in a row.",
        "A cost spike in networking is usually a traffic spike.",
        "Match the spike time with deployments, jobs or incidents."),
    "vpc-networking-top-cost-driver": P(
        "Each networking charge type and operation in each account and Region.",
        "Flags it when it is at least {parent_share_pct:g}% of the VPC/networking cost in the account and Region, or the " + RATE + " is at "
        "least ${min_projected_usd:g}, or the account is in the top {top_pct:g}% of accounts for this charge.",
        "A pointer to where the money goes, not proof of waste.",
        "Start reviews with the biggest items."),
    "vpc-networking-new-usage-type": P(
        "Networking charge types that appear for the first time.",
        "Flags a charge type billed for the first time in the last 7 days (not seen in the previous {history_days:g} days) that cost at least "
        "${min_cost7_usd:g} in those 7 days.",
        "New charge types may not be covered by any rule until they are understood.",
        "Find out what the charge is and map it to a component (shown on Govern)."),
    "vpc-networking-unmapped-cost": P(
        "Networking charge types that CostLens cannot place in any component.",
        "Flags them when together they cost at least ${min_monthly_usd:g} a month or {min_share_pct:g}% of networking cost.",
        "Unknown charges are not checked by any rule.",
        "Tell the CostLens team which feature the charge belongs to (shown on Govern)."),
})


def plain(rule_id, value):
    """The four-part explanation with current thresholds. value(name) returns the rule's parameter."""
    text = PLAIN.get(rule_id)
    if not text:
        return None
    from .vpc_rules import RULES
    spec = RULES.get(rule_id)
    fmt = {n: value(n) for n, v in (spec["params"] if spec else {}).items() if not isinstance(v, (list, str))}
    if "percentile" in fmt:
        fmt["top_pct"] = 100 - fmt["percentile"]
    if "key_percentile" in fmt:
        fmt["top_key_pct"] = 100 - fmt["key_percentile"]
    return {part: text[part].format(**fmt) for part in ("what", "flag", "why", "next")}
