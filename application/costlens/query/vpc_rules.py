"""VPC / Networking cost rules (customer-defined), evaluated on the shared signal engine from hourly CUR.

NAT gateways and public IPv4 are evaluated in EC2-Other and are excluded here. Data transfer billed under AmazonEC2 is also
evaluated in EC2-Other; these rules cover transfer billed to networking services (Transit Gateway, peering, endpoints,
Direct Connect, Lattice).
"""
import re
from datetime import timedelta

from . import signal_engine as engine

SOURCE = "CostLens VPC / Networking cost rules (customer-defined)"
NON_PROD_WORDS = ["dev", "development", "test", "testing", "playground", "sandbox", "qa", "uat", "staging"]
EXCLUDED = "(NatGateway|PublicIPv4|IdleAddress|InUseAddress)"
UT, OP, RID, PC = "line_item_usage_type", "line_item_operation", "line_item_resource_id", "line_item_product_code"
SCOPE_SQL = (f"(({PC} IN ('AmazonVPC', 'AWSDirectConnect') OR lower({PC}) LIKE '%lattice%' OR {UT} LIKE '%ENI-Mirror%') "
             f"AND NOT regexp_like({UT}, '{EXCLUDED}'))")
QUERY_SCOPE_SQL = (f"({PC} IN ('AmazonVPC', 'AWSDirectConnect', 'AmazonEC2', 'AmazonCloudWatch', 'AWSELB', 'AmazonApiGateway') "
                   f"OR lower({PC}) LIKE '%lattice%')")
FLOW_SQL = (f"({PC} = 'AmazonCloudWatch' AND (coalesce({RID}, '') LIKE '%:vpc-flow-log/%' OR (regexp_like(lower(coalesce({RID}, '')), "
            f"'log-group:[^:]*(vpc[-_]?flow|flow[-_]?log)') AND coalesce({RID}, '') NOT LIKE '%/aws/lambda/%')))")
LOGGING_SQL = f"({PC} = 'AmazonCloudWatch' AND regexp_like({UT}, '(DataProcessing|VendedLog|TimedStorage|S3-Egress|FH-Egress|DataScanned)'))"

# Components in match order: the first matching condition wins.
COMPONENTS = [
    ("gwlb_endpoints", "Gateway Load Balancer endpoints", f"{UT} LIKE '%GWLBE%'"),
    ("endpoints", "Interface endpoints", f"{UT} LIKE '%VpcEndpoint%'"),
    ("transit_gateway", "Transit Gateway", f"({UT} LIKE '%TransitGateway%' OR {UT} LIKE '%TGW-%' OR {OP} LIKE '%TGWPeering%')"),
    ("peering", "VPC peering", f"{OP} LIKE '%Peering%'"),
    ("client_vpn", "Client VPN", f"{UT} LIKE '%ClientVPN%'"),
    ("vpn", "Site-to-Site VPN", f"{UT} LIKE '%VPN%'"),
    ("direct_connect", "Direct Connect", f"{PC} = 'AWSDirectConnect'"),
    ("lattice", "VPC Lattice", f"(lower({PC}) LIKE '%lattice%' OR {UT} LIKE '%VPCLattice%')"),
    ("ipam", "IPAM", f"{UT} LIKE '%IPAddressManager%'"),
    ("mirroring", "Traffic Mirroring", f"{UT} LIKE '%ENI-Mirror%'"),
    ("analysis", "Network analysis", f"({UT} LIKE '%Analysis-Runs%' OR {UT} LIKE '%NetworkInterface-Assessment%')"),
    ("data_transfer", "Data transfer", f"({UT} LIKE '%DataTransfer%' OR {UT} LIKE '%AWS-Out-Bytes%' OR {UT} LIKE '%AWS-In-Bytes%')"),
]
LABEL = {k: label for k, label, _ in COMPONENTS} | {"flow_logs": "VPC Flow Logs", "other": "Other networking", "general": "Networking overall"}


def component_sql():
    return "CASE " + " ".join(f"WHEN {cond} THEN '{key}'" for key, _, cond in COMPONENTS) + " ELSE 'other' END"


ALL = "<networking>"
PEERING = f"({OP} LIKE '%Peering%' AND {OP} NOT LIKE '%TGWPeering%' AND ({UT} LIKE '%DataTransfer%' OR {UT} LIKE '%AWS-Out-Bytes%'))"
SPECIAL = {
    ALL: SCOPE_SQL,
    engine.UNMAPPED: f"{SCOPE_SQL} AND {component_sql()} = 'other'",
    "<peering>": PEERING,
    "<peering-out>": f"{PEERING} AND {UT} LIKE '%AWS-Out-Bytes%'",
    "<vpn-transfer>": f"({OP} LIKE '%VPN%' AND {UT} NOT LIKE '%VPN-Usage-Hours%' AND {UT} NOT LIKE '%ClientVPN%')",
    "<dx-port>": f"({PC} = 'AWSDirectConnect' AND {UT} LIKE '%Port%')",
    "<dx-transfer>": f"({PC} = 'AWSDirectConnect' AND regexp_like({UT}, '(DataXfer|DataTransfer|Bytes)'))",
    "<lattice>": f"(lower({PC}) LIKE '%lattice%' OR {UT} LIKE '%VPCLattice%')",
    "<tgw-xr>": f"(({PC} = 'AmazonVPC' AND {UT} LIKE '%TransitGateway-Bytes%') OR {UT} LIKE '%AWS-Out-Bytes%')",
    "<flow-ingest>": f"{FLOW_SQL} AND regexp_like({UT}, '(VendedLog|S3-Egress|FH-Egress)')",
    "<flow-cw>": f"{FLOW_SQL} AND {UT} LIKE '%VendedLog%'",
    "<flow-s3>": f"{FLOW_SQL} AND {UT} LIKE '%S3-Egress%'",
    "<flow-fh>": f"{FLOW_SQL} AND {UT} LIKE '%FH-Egress%'",
    "<flow-storage>": f"{FLOW_SQL} AND {UT} LIKE '%TimedStorage%'",
    "<http-egress>": f"({PC} IN ('AWSELB', 'AmazonApiGateway') AND {UT} LIKE '%DataTransfer-Out-Bytes%')",
    "<cross-account>": (f"{SCOPE_SQL} AND regexp_extract(coalesce({RID}, ''), '^arn:aws[a-z-]*:[^:]+:[^:]*:([0-9]{{12}}):', 1) "
                        f"NOT IN ('', line_item_usage_account_id)"),
    "<net-transfer>": f"{SCOPE_SQL} AND regexp_like({UT}, '(DataTransfer|AWS-Out-Bytes)')",
}
GROUP_LABEL = {"<peering>": "VPC peering", "DataTransfer-Regional-Bytes": "inter-AZ", "AWS-Out-Bytes": "inter-Region",
               "DataTransfer-Out-Bytes": "internet egress", "DataTransfer-xAZ": "endpoint cross-AZ"}
EP_H, EP_B = "VpcEndpoint-Hours", "VpcEndpoint-Bytes"
GW_H, GW_B = "VpcEndpoint-GWLBE-Hours", "VpcEndpoint-GWLBE-Bytes"
TGW_H, TGW_B = "TransitGateway-Hours", "TransitGateway-Bytes"
VPN_H = "VPN-Usage-Hours"
CVPN_E, CVPN_C = "ClientVPN%Endpoint", "ClientVPN%Connection"
LAT_H, LAT_B = "VPCLattice-Service-Hourly", "VPCLattice-DataProcessing-Bytes"
GI = dict(growth_pct=20, min_increase_usd=20)
FLOOR = dict(min_cost28_usd=1)


def R(group, component, title, level="account_region", main=(), base=(), any=(), params=None, **extra):
    return dict(group=group, component=component, title=title, level=level, main=list(main), base=list(base), any=list(any),
                params=params or {}, **extra)


C = ["cost28_min"]
RULES = {
    # ------------------------------------------------------------------ interface endpoints
    "vpc-interface-endpoint-low-utilization": R("endpoints_idle", "endpoints", "Interface endpoint with little traffic", "resource",
        [EP_H], ["low_week", "projected"], refs={"bytes": [EP_B]}, classification="INVESTIGATE",
        params=dict(min_hours7=168, max_gb_7d=1, min_projected_usd=10)),
    "vpc-interface-endpoint-no-visible-traffic": R("endpoints_idle", "endpoints", "Interface endpoint without visible traffic", "resource",
        [EP_H], ["day_run", "pair_gap", "projected"], refs={"pair": [EP_B]}, pair_label="processed bytes", classification="dynamic_bytes",
        params=dict(min_consecutive_days=7, min_zero_hours=168, min_projected_usd=10)),
    "vpc-interface-endpoint-high-hour-cost": R("endpoints_cost", "endpoints", "Interface endpoint hourly cost", "resource",
        [EP_H], C, ["projected", "growth_increase", "parent_share"], parent_label="VPC/networking",
        params=dict(**FLOOR, min_projected_usd=50, **GI, parent_share_pct=20)),
    "vpc-interface-endpoint-high-processing-cost": R("endpoints_cost", "endpoints", "Interface endpoint processing cost", "resource",
        [EP_B], C, ["projected", "growth_increase", "key_percentile", "parent_share"], parent_label="VPC/networking",
        params=dict(**FLOOR, min_projected_usd=100, **GI, key_percentile=95, parent_share_pct=20)),
    "vpc-interface-endpoint-duplicate-signal": R("endpoints_idle", "endpoints", "Several quiet interface endpoints (duplicate signal)", "resource",
        [EP_H], refs={"bytes": [EP_B]}, custom="duplicates", classification="INVESTIGATE",
        params=dict(min_endpoints=2, continuous_days=14, max_gb_per_day=1, min_projected_usd=25)),
    "vpc-gwlb-endpoint-low-utilization": R("endpoints_cost", "gwlb_endpoints", "Gateway Load Balancer endpoint with little traffic", "resource",
        [GW_H], ["low_daily", "projected"], refs={"bytes": [GW_B]}, classification="INVESTIGATE",
        action="Validate the security inspection design before removing anything",
        params=dict(min_hours7=168, max_gb_per_day=1, min_projected_usd=20)),
    "vpc-gwlb-endpoint-high-cost": R("endpoints_cost", "gwlb_endpoints", "Gateway Load Balancer endpoint cost", "resource",
        [GW_H, GW_B], C, ["projected", "growth_increase", "ref_parent_share"], refs={"split": [GW_B]}, split_label="processing",
        parent_label="VPC/networking", params=dict(**FLOOR, min_projected_usd=100, **GI, ref_parent_share_pct=25)),
    # ------------------------------------------------------------------ Transit Gateway
    "vpc-transit-gateway-idle-attachment": R("tgw", "transit_gateway", "Transit Gateway attachment with little traffic", "resource",
        [TGW_H], custom="tgw_idle", classification="INVESTIGATE", params=dict(min_hours7=168, max_gb_7d=1, min_projected_usd=20)),
    "vpc-transit-gateway-high-attachment-cost": R("tgw", "transit_gateway", "Transit Gateway attachment cost",
        main=[TGW_H], base=C, any=["projected", "growth_increase", "usage_growth", "ref_growth_gap"], refs={"bytes": [TGW_B]}, gap=("main", "bytes"),
        params=dict(**FLOOR, min_projected_usd=100, **GI, usage_growth_pct=25, growth_gap_points=20)),
    "vpc-transit-gateway-high-processing-cost": R("tgw", "transit_gateway", "Transit Gateway processing cost", "resource",
        [TGW_B], C, ["projected", "growth_increase", "key_percentile", "parent_share"], parent_label="VPC/networking",
        params=dict(**FLOOR, min_projected_usd=100, **GI, key_percentile=95, parent_share_pct=20)),
    "vpc-transit-gateway-low-traffic-attachment-fleet": R("tgw", "transit_gateway", "Many low-traffic Transit Gateway attachments", "resource",
        [TGW_H], custom="tgw_fleet", classification="PARTIAL_EVIDENCE",
        params=dict(min_attachments=5, continuous_days=14, max_gb_per_day=1, min_projected_usd=100)),
    "vpc-transit-gateway-multicast-cost": R("tgw", "transit_gateway", "Transit Gateway multicast cost",
        main=["TGW-Multicast-Consumer-Bytes"], any=["projected", "growth_increase", "non_prod_persistent"],
        params=dict(min_projected_usd=25, growth_pct=20, min_increase_usd=10, non_prod_days=30)),
    "vpc-transit-gateway-cross-region-signal": R("tgw", "transit_gateway", "Transit Gateway processing with inter-Region transfer",
        main=["<tgw-xr>"], base=["projected", "ref_overlap"], refs={"a": [TGW_B], "b": ["AWS-Out-Bytes"]}, corr_label="inter-Region transfer",
        classification="INVESTIGATE", params=dict(min_projected_usd=100, overlap_pct=70)),
    "vpc-transit-gateway-new-attachment-growth": R("tgw", "transit_gateway", "New Transit Gateway attachments",
        main=[TGW_H], base=["level_shift", "added_projected"], params=dict(level_abs=5, level_pct=0, min_elevated_hours=72, min_added_usd=50)),
    # ------------------------------------------------------------------ VPC peering
    "vpc-peering-high-data-transfer-cost": R("connect", "peering", "VPC peering transfer cost", "usage_type",
        ["<peering>"], C, ["projected", "growth_increase", "parent_share"], parent_label="VPC/networking",
        params=dict(**FLOOR, min_projected_usd=100, **GI, parent_share_pct=20)),
    "vpc-peering-inter-region-cost": R("connect", "peering", "Inter-Region VPC peering transfer", "usage_type",
        ["<peering-out>"], C, ["projected", "usage_growth_increase", "new_key_run"],
        params=dict(**FLOOR, min_projected_usd=100, usage_growth_pct=20, min_usage_increase=10, min_consecutive_hours=24)),
    # ------------------------------------------------------------------ VPN
    "vpc-site-to-site-vpn-low-utilization": R("connect", "vpn", "Site-to-Site VPN with little traffic", "resource", [VPN_H],
        custom="vpn_idle", classification="INVESTIGATE", action="Confirm whether the VPN is a standby or disaster-recovery path",
        params=dict(min_hours7=168, max_gb_7d=1, min_projected_usd=20)),
    "vpc-site-to-site-vpn-high-cost": R("connect", "vpn", "Site-to-Site VPN cost", main=[VPN_H, "<vpn-transfer>"], base=C,
        any=["projected", "growth_increase", "percentile"], refs={"split": ["<vpn-transfer>"]}, split_label="transfer",
        params=dict(**FLOOR, min_projected_usd=100, **GI, percentile=90)),
    "vpc-site-to-site-vpn-redundancy-review": R("connect", "vpn", "Several quiet Site-to-Site VPN connections", "resource", [VPN_H],
        custom="vpn_redundancy", classification="INVESTIGATE",
        params=dict(min_connections=2, continuous_days=7, max_gb_per_day=1, min_projected_usd=50)),
    "vpc-client-vpn-endpoint-low-utilization": R("connect", "client_vpn", "Client VPN endpoint with few connections", "resource",
        [CVPN_E], ["low_units", "projected"], refs={"pair": [CVPN_C]}, pair_label="client connection-hours", classification="dynamic_pair",
        params=dict(min_hours7=168, max_units_per_day=1, min_projected_usd=25)),
    "vpc-client-vpn-high-connection-hour-cost": R("connect", "client_vpn", "Client VPN connection-hour cost", main=[CVPN_C], base=C,
        any=["projected", "growth_increase", "percentile"], params=dict(**FLOOR, min_projected_usd=100, **GI, percentile=95)),
    "vpc-client-vpn-nonbusiness-hours": R("connect", "client_vpn", "Client VPN use outside business hours", main=[CVPN_C],
        base=["off_hours", "persistent", "off_hours_projected"], classification="INVESTIGATE",
        not_measured="Business hours are Monday to Friday 08:00-18:00 UTC (one time zone for all accounts).",
        params=dict(off_hours_pct=30, persistent_days=14, min_off_hours_usd=25)),
    # ------------------------------------------------------------------ Direct Connect
    "vpc-direct-connect-low-port-utilization": R("connect", "direct_connect", "Direct Connect port with low utilization", custom="dx_low",
        classification="PARTIAL_EVIDENCE", params=dict(min_hours_pct=95, max_utilization_pct=5, min_projected_usd=100)),
    "vpc-direct-connect-high-port-cost": R("connect", "direct_connect", "Direct Connect port cost", main=["<dx-port>"], base=C,
        any=["projected", "growth_increase", "percentile"], params=dict(**FLOOR, min_projected_usd=500, growth_pct=20, min_increase_usd=100, percentile=90)),
    "vpc-direct-connect-data-transfer-growth": R("connect", "direct_connect", "Direct Connect transfer growth", main=["<dx-transfer>"], base=C,
        any=["projected", "growth_increase", "spike"],
        params=dict(**FLOOR, min_projected_usd=100, growth_pct=20, min_increase_usd=50, baseline_multiple=2, min_excess=0, min_consecutive_hours=3)),
    "vpc-direct-connect-idle-connection-signal": R("connect", "direct_connect", "Direct Connect connection without traffic", custom="dx_idle",
        classification="INVESTIGATE", action="Validate standby, resilience and disaster-recovery needs before any change",
        params=dict(min_days=30, max_gb_30d=1, min_projected_usd=100)),
    # ------------------------------------------------------------------ IPAM, Traffic Mirroring, network analysis, Lattice
    "vpc-ipam-advanced-tier-cost": R("services", "ipam", "IPAM Advanced Tier cost", main=["IPAddressManager-IP-Hours"], base=C,
        any=["projected", "growth_increase", "parent_share"], parent_label="VPC/networking",
        params=dict(**FLOOR, min_projected_usd=50, growth_pct=20, min_increase_usd=10, parent_share_pct=20)),
    "vpc-ipam-cost-growth": R("services", "ipam", "IPAM managed IP growth", main=["IPAddressManager-IP-Hours"],
        base=["usage_growth", "level_shift", "added_projected"],
        params=dict(usage_growth_pct=25, level_abs=100, level_pct=0, min_elevated_hours=24, min_added_usd=25)),
    "vpc-ipam-nonproduction-cost": R("services", "ipam", "IPAM cost in non-production", main=["IPAddressManager-IP-Hours"],
        base=["non_prod_share", "np_projected"], classification="INVESTIGATE",
        params=dict(non_prod_share_pct=25, min_np_projected_usd=25)),
    "vpc-traffic-mirroring-high-cost": R("services", "mirroring", "Traffic Mirroring cost", "resource", ["ENI-Mirror"], C,
        ["projected", "growth_increase", "non_prod_persistent"], params=dict(**FLOOR, min_projected_usd=50, growth_pct=20, min_increase_usd=10, non_prod_days=30)),
    "vpc-traffic-mirroring-long-running-review": R("services", "mirroring", "Long-running Traffic Mirroring session", "resource", ["ENI-Mirror"],
        ["usage_run", "projected"], classification="INVESTIGATE", params=dict(min_consecutive_hours=168, min_projected_usd=20)),
    "vpc-reachability-analyzer-high-run-cost": R("services", "analysis", "Reachability Analyzer run cost", main=["Analysis-Runs"],
        base=["projected"], any=["usage_growth", "every_hour_days"], params=dict(min_projected_usd=25, usage_growth_pct=50, every_hour_days=7)),
    "vpc-network-access-analyzer-high-assessment-cost": R("services", "analysis", "Network Access Analyzer assessment cost",
        main=["NetworkInterface-Assessment"], base=["projected"], any=["usage_growth", "more_than_daily"], params=dict(min_projected_usd=25, usage_growth_pct=50)),
    "vpc-network-analysis-automation-review": R("services", "analysis", "Recurring network analysis runs",
        main=["Analysis-Runs", "NetworkInterface-Assessment"], base=["projected", "day_run"], classification="INVESTIGATE",
        params=dict(min_projected_usd=25, min_consecutive_days=7)),
    "vpc-lattice-low-utilization-service": R("services", "lattice", "VPC Lattice service with little traffic", "resource", [LAT_H],
        ["low_week", "projected"], refs={"bytes": [LAT_B]}, classification="INVESTIGATE", params=dict(min_hours7=168, max_gb_7d=1, min_projected_usd=20)),
    "vpc-lattice-high-service-hour-cost": R("services", "lattice", "VPC Lattice service-hour cost", main=[LAT_H], base=C,
        any=["projected", "growth_increase", "level_shift"],
        params=dict(**FLOOR, min_projected_usd=50, growth_pct=20, min_increase_usd=10, level_abs=5, level_pct=0, min_elevated_hours=24)),
    "vpc-lattice-high-processing-cost": R("services", "lattice", "VPC Lattice processing cost", main=[LAT_B], base=C,
        any=["projected", "growth_increase", "percentile"], params=dict(**FLOOR, min_projected_usd=100, **GI, percentile=95)),
    "vpc-lattice-nonproduction-cost": R("services", "lattice", "VPC Lattice cost in non-production", main=["<lattice>"],
        base=["non_prod_share", "np_projected", "persistent"], classification="INVESTIGATE",
        params=dict(non_prod_share_pct=25, min_np_projected_usd=50, persistent_days=30)),
    # ------------------------------------------------------------------ VPC Flow Logs (billed under CloudWatch)
    "vpc-flow-logs-high-ingestion-cost": R("flow", "flow_logs", "VPC Flow Logs delivery cost", main=["<flow-ingest>"], base=C,
        any=["projected", "growth_increase", "parent_share"], parent_label="CloudWatch logging",
        params=dict(**FLOOR, min_projected_usd=100, **GI, parent_share_pct=20)),
    "vpc-flow-logs-storage-growth": R("flow", "flow_logs", "VPC Flow Logs storage growth", main=["<flow-storage>"],
        base=["projected", "storage_growth"], params=dict(min_projected_usd=50, storage_growth_pct=10)),
    "vpc-flow-logs-duplicate-destination-signal": R("flow", "flow_logs", "VPC Flow Logs sent to several destinations", main=["<flow-ingest>"],
        base=["destinations", "projected", "dest_overlap"], classification="INVESTIGATE",
        refs={"dest:CloudWatch Logs": ["<flow-cw>"], "dest:S3": ["<flow-s3>"], "dest:Firehose": ["<flow-fh>"]},
        params=dict(min_destinations=2, min_projected_usd=100, overlap_pct=70)),
    "vpc-flow-logs-hourly-spike": R("flow", "flow_logs", "VPC Flow Logs hourly spike", main=["<flow-ingest>"], base=["spike"],
        params=dict(baseline_multiple=2, min_excess=5, min_consecutive_hours=3)),
    # ------------------------------------------------------------------ data transfer billed to networking services
    "vpc-inter-az-data-transfer-high-cost": R("transfer", "data_transfer", "Inter-AZ transfer (networking)", "usage_op",
        ["DataTransfer-Regional-Bytes"], C, ["projected", "growth_increase", "parent_share"], parent_label="VPC/networking",
        params=dict(**FLOOR, min_projected_usd=100, **GI, parent_share_pct=10)),
    "vpc-inter-region-data-transfer-high-cost": R("transfer", "data_transfer", "Inter-Region transfer (networking)", "usage_type",
        ["AWS-Out-Bytes"], C, ["projected", "growth_increase", "parent_share"], parent_label="VPC/networking",
        params=dict(**FLOOR, min_projected_usd=100, **GI, parent_share_pct=20)),
    "vpc-internet-egress-high-cost": R("transfer", "data_transfer", "Internet egress (networking)", main=["DataTransfer-Out-Bytes"], base=C,
        any=["projected", "growth_increase", "parent_share"], parent_label="VPC/networking",
        params=dict(**FLOOR, min_projected_usd=100, **GI, parent_share_pct=20)),
    "vpc-data-transfer-hourly-spike": R("transfer", "data_transfer", "Networking transfer hourly spike",
        main=["DataTransfer-Regional-Bytes", "AWS-Out-Bytes", "DataTransfer-Out-Bytes", "<peering>", "DataTransfer-xAZ"], separate=True,
        base=["spike"], params=dict(baseline_multiple=2, min_excess=10, min_consecutive_hours=3)),
    "vpc-new-data-transfer-route": R("transfer", "data_transfer", "New networking transfer route", "usage_op",
        ["AWS-Out-Bytes", "DataTransfer-Regional-Bytes", "DataTransfer-Out-Bytes", "DataTransfer-xAZ"], ["new_key", "new_key_run"],
        classification="INVESTIGATE", params=dict(min_new_cost7_usd=25, min_consecutive_hours=24)),
    "vpc-bidirectional-inter-region-transfer": R("transfer", "data_transfer", "Bi-directional inter-Region transfer", "usage_type",
        ["AWS-Out-Bytes"], custom="bidirectional", classification="INVESTIGATE", params=dict(min_projected_usd=100, min_consecutive_days=7)),
    "vpc-data-transfer-cloudfront-opportunity": R("transfer_res", "data_transfer", "Stable internet egress from HTTP resources (CloudFront scenario)",
        "resource", ["<http-egress>"], ["projected", "persistent"], classification="SCENARIO_ONLY",
        params=dict(min_projected_usd=500, persistent_days=30)),
    "vpc-data-transfer-unattributed-cost": R("transfer_res", "data_transfer", "Networking transfer without resource ID", "resource",
        ["<net-transfer>"], ["no_resource", "projected"], category="governance", params=dict(min_projected_usd=50)),
    "vpc-cross-account-resource-cost": R("transfer_res", "general", "Cross-account networking resource cost", "resource",
        ["<cross-account>"], C, ["projected", "growth_increase"], params=dict(**FLOOR, min_projected_usd=100, **GI)),
    # ------------------------------------------------------------------ networking overall
    "vpc-networking-cost-growth": R("general", "general", "Networking cost growth", main=[ALL], base=["projected", "growth", "increase"],
        params=dict(min_projected_usd=100, growth_pct=20, min_increase_usd=50)),
    "vpc-networking-hourly-spike": R("general", "general", "Networking hourly cost spike", main=[ALL], base=["spike"], metric="c",
        params=dict(baseline_multiple=2, min_excess=10, min_consecutive_hours=3)),
    "vpc-centralized-network-cost-concentration": R("general", "general", "Networking cost concentrated in one account", main=[ALL],
        custom="concentration", category="governance", params=dict(min_share_pct=50, min_projected_usd=500)),
    "vpc-networking-top-cost-driver": R("drivers", "general", "Networking top cost driver", "usage_op", [ALL],
        any=["parent_share", "projected", "percentile"], parent_label="VPC/networking",
        params=dict(parent_share_pct=20, min_projected_usd=500, percentile=95)),
    "vpc-networking-new-usage-type": R("general", "general", "New networking usage type", custom="new_usage_type", category="governance",
        params=dict(min_cost7_usd=10, history_days=90)),
    "vpc-networking-unmapped-cost": R("general", "other", "Unmapped networking cost", custom="unmapped", category="governance",
        params=dict(min_monthly_usd=10, min_share_pct=1)),
    "vpc-shared-network-cost-allocation-gap": R("general", "general", "Shared networking cost without allocation tags", custom="allocation",
        category="governance", params=dict(min_monthly_usd=100, min_unallocated_pct=20)),
}
# Engine-only helpers: account-level totals used by the custom attachment and VPN tests (never reported).
HELPERS = {
    "vpc-helper-tgw-bytes": R("tgw", "transit_gateway", "TGW bytes", main=[TGW_B]),
    "vpc-helper-vpn-transfer": R("connect", "vpn", "VPN transfer", main=["<vpn-transfer>"]),
}
ENGINE_CUSTOM = {"duplicates", "tgw_idle", "tgw_fleet", "vpn_idle", "vpn_redundancy", "bidirectional", "concentration"}

# Scenario rules: they need modelled costs that CUR cannot provide; listed as not evaluated with the reason.
SCENARIOS = {
    "vpc-interface-endpoint-vs-centralized-endpoint-scenario": ("endpoints", "Centralized interface endpoints (scenario)",
        "CUR does not show which AWS service an endpoint serves or how VPCs route to it, so the modelled saving of a shared endpoint cannot be calculated."),
    "vpc-transit-gateway-vs-peering-scenario": ("transit_gateway", "Transit Gateway vs VPC peering (scenario)",
        "CUR bills Transit Gateway processing on the gateway, not per VPC pair, so the traffic between VPC participants cannot be modelled."),
    "vpc-peering-vs-transit-gateway-scenario": ("peering", "VPC peering vs Transit Gateway (scenario)",
        "CUR does not identify the VPCs at each end of a peering connection, so the participants and a Transit Gateway cost cannot be modelled."),
    "vpc-vpn-vs-direct-connect-scenario": ("vpn", "Site-to-Site VPN vs Direct Connect (scenario)",
        "Needs 90 days of VPN transfer history and Direct Connect partner, cross-connect and setup costs that are not in CUR; no VPN usage is billed."),
    "vpc-direct-connect-dedicated-vs-hosted-scenario": ("direct_connect", "Direct Connect dedicated vs hosted (scenario)",
        "Needs 90 days of port history and partner and cross-connect prices that are not in CUR; no Direct Connect usage is billed."),
}


NOTES = {
    "vpc-transit-gateway-idle-attachment": "CUR bills Transit Gateway processing on the gateway, not the attachment, so processed data is the account and Region total; when that total is below the limit, every attachment in it is too.",
    "vpc-transit-gateway-low-traffic-attachment-fleet": "Processing is the account and Region total divided by the attachments (an average; CUR does not bill processing per attachment).",
    "vpc-interface-endpoint-no-visible-traffic": "POSSIBLY_UNUSED when the endpoint has byte records earlier in the 35 days; PARTIAL_EVIDENCE when none are visible.",
    "vpc-interface-endpoint-duplicate-signal": "'? 90% similar hourly patterns' is tested as both endpoints billed in every hour for the continuous days (identical billed hours).",
    "vpc-site-to-site-vpn-redundancy-review": "'? 90% similar hourly patterns' is tested as every connection billed in every hour for the continuous days. VPN transfer is the account and Region total.",
    "vpc-site-to-site-vpn-low-utilization": "VPN transfer is the account and Region total of VPN-operation transfer lines; CUR does not tie it to one connection.",
    "vpc-transit-gateway-cross-region-signal": "'Elevated inter-Region hours' are hours with billed inter-Region transfer; overlap is the share of them that also have Transit Gateway processing.",
    "vpc-transit-gateway-high-attachment-cost": "Evaluated per account and Region (one attachment costs about $36 a month). 'Not proportional to bytes' is attachment cost growth at least growth_gap_points above processing cost growth.",
    "vpc-transit-gateway-new-attachment-growth": "Attachment-equivalents are billed attachment-hours per hour compared with the previous week's average.",
    "vpc-direct-connect-low-port-utilization": "Port capacity is read from the port usage type (for example 1G or 10G); 'low' is at most max_utilization_pct of the port's capacity over 7 days. Peak bandwidth is not in CUR.",
    "vpc-network-access-analyzer-high-assessment-cost": "'More than once a day for 7 days' is assessments on each of the last 7 days and more than 7 in total.",
    "vpc-reachability-analyzer-high-run-cost": "'Fixed hourly intervals' is tested as runs in every hour for every_hour_days days.",
    "vpc-network-analysis-automation-review": "'A fixed recurring interval' is tested as runs on min_consecutive_days consecutive days.",
    "vpc-lattice-high-service-hour-cost": "'Five new continuously billed services' is at least level_abs more service-hours per hour than the previous week for min_elevated_hours hours.",
    "vpc-data-transfer-unattributed-cost": "Owner and application tags are not tested: almost no networking cost carries cost-allocation tags. The 10% share condition is not evaluated.",
    "vpc-data-transfer-cloudfront-opportunity": "HTTP-oriented resources are load balancers and API Gateway; EC2 instances are not classed as HTTP. Savings are not modelled (cacheability is unknown).",
    "vpc-flow-logs-high-ingestion-cost": "Flow-log cost is attributed by the vpc-flow-log ARN or a log group named for flow logs; Lambda log groups are excluded.",
    "vpc-shared-network-cost-allocation-gap": "Allocated means a tag whose key mentions app, env, owner, business, team or cost has a value.",
    "vpc-ipam-cost-growth": "'100 more managed IPs per hour' is at least level_abs more IP-hours per hour than the previous week's average for min_elevated_hours hours.",
}
GROUPS = {  # group -> (main scope, parent scope for "share of ..." tests)
    "endpoints_idle": (SCOPE_SQL, SCOPE_SQL), "endpoints_cost": (SCOPE_SQL, SCOPE_SQL), "tgw": (SCOPE_SQL, SCOPE_SQL),
    "connect": (SCOPE_SQL, SCOPE_SQL), "services": (SCOPE_SQL, SCOPE_SQL), "transfer": (SCOPE_SQL, SCOPE_SQL),
    "transfer_res": (SCOPE_SQL, SCOPE_SQL), "general": (SCOPE_SQL, SCOPE_SQL), "drivers": (SCOPE_SQL, SCOPE_SQL),
    "flow": (FLOW_SQL, LOGGING_SQL),
}


def parameter_specs(rule_id):
    return engine.parameter_specs(RULES[rule_id])


def describe(rule_id):
    spec = RULES[rule_id]
    if spec.get("custom") and spec["custom"] not in ("duplicates", "tgw_fleet", "vpn_redundancy") and not spec["base"]:
        from .vpc_plain import plain
        text = plain(rule_id, lambda name: spec["params"][name])
        return (text["flag"] if text else spec["title"]) + (" " + NOTES[rule_id] if rule_id in NOTES else "")
    if spec.get("custom"):
        from .vpc_plain import plain
        return plain(rule_id, lambda name: spec["params"][name])["flag"]
    return engine.describe(spec, "VPC/networking")


def engine_rules(group):
    out = {rid: s for rid, s in RULES.items() if s["group"] == group and s["main"] and s.get("custom") in (None, *ENGINE_CUSTOM)}
    out.update({rid: s for rid, s in HELPERS.items() if s["group"] == group})
    return out


def build_sql(group, table, where, through, nonprod, literal, max_rows):
    main_scope, parent = GROUPS[group]
    rules = engine_rules(group)
    return engine.build_sql(rules, table, where, through, nonprod, literal, max_rows, QUERY_SCOPE_SQL, parent_sql=parent,
                            special=SPECIAL, exact=set(), contains=True, main_scope_sql=main_scope)


# ---------------------------------------------------------------------------------------------- dedicated queries
def components_sql(table, where, through, literal):
    l30 = literal((through - timedelta(days=29)).isoformat())
    return (f"SELECT {component_sql()} AS component, {UT} AS ut, CAST(sum(line_item_unblended_cost) AS VARCHAR) AS cost30 FROM {table} "
            f"WHERE {where} AND {SCOPE_SQL} AND date(line_item_usage_start_date) >= DATE {l30} "
            f"AND line_item_line_item_type IN ('Usage', 'SavingsPlanCoveredUsage', 'DiscountedUsage') GROUP BY 1, 2 LIMIT 2000")


def dx_sql(table, where, through, literal):
    l30, l7 = literal((through - timedelta(days=29)).isoformat()), literal((through - timedelta(days=6)).isoformat())
    return (f"SELECT line_item_usage_account_id AS account_id, coalesce(product_region_code, '') AS region, {UT} AS ut, "
            f"CASE WHEN {UT} LIKE '%Port%' THEN 'port' ELSE 'transfer' END AS kind, "
            f"count(DISTINCT CASE WHEN line_item_unblended_cost > 0 THEN date(line_item_usage_start_date) END) AS days30, "
            f"count(DISTINCT CASE WHEN date(line_item_usage_start_date) >= DATE {l7} THEN date_trunc('hour', line_item_usage_start_date) END) AS hours7, "
            f"CAST(sum(CASE WHEN date(line_item_usage_start_date) >= DATE {l7} THEN line_item_unblended_cost ELSE 0 END) AS VARCHAR) AS cost7, "
            f"CAST(sum(CASE WHEN date(line_item_usage_start_date) >= DATE {l7} THEN line_item_usage_amount ELSE 0 END) AS VARCHAR) AS usage7, "
            f"CAST(sum(line_item_usage_amount) AS VARCHAR) AS usage30 FROM {table} WHERE {where} AND {PC} = 'AWSDirectConnect' "
            f"AND date(line_item_usage_start_date) >= DATE {l30} AND line_item_line_item_type IN ('Usage', 'SavingsPlanCoveredUsage', 'DiscountedUsage') "
            f"GROUP BY 1, 2, 3, 4 LIMIT 1000")


def new_types_sql(table, where, through, literal):
    """Usage types billed in the latest 7 days with no charge in the history window before (where covers history_days + 7)."""
    l7 = literal((through - timedelta(days=6)).isoformat())
    return (f"SELECT line_item_usage_account_id AS account_id, coalesce(product_region_code, '') AS region, {UT} AS ut, "
            f"CAST(sum(CASE WHEN date(line_item_usage_start_date) >= DATE {l7} THEN line_item_unblended_cost ELSE 0 END) AS VARCHAR) AS cost7, "
            f"min(date(line_item_usage_start_date)) AS first_day FROM {table} WHERE {where} AND {SCOPE_SQL} "
            f"AND line_item_line_item_type IN ('Usage', 'SavingsPlanCoveredUsage', 'DiscountedUsage') GROUP BY 1, 2, 3 "
            f"HAVING min(date(line_item_usage_start_date)) >= DATE {l7} LIMIT 1000")


def allocation_sql(table, where, through, literal):
    l30 = literal((through - timedelta(days=29)).isoformat())
    tagged = ("cardinality(map_filter(coalesce(resource_tags, MAP()), (k, v) -> regexp_like(lower(k), '(app|env|owner|business|team|cost)') "
              "AND coalesce(v, '') <> '')) > 0")
    return (f"SELECT line_item_usage_account_id AS account_id, coalesce(product_region_code, '') AS region, "
            f"CAST(sum(line_item_unblended_cost) AS VARCHAR) AS cost30, CAST(sum(CASE WHEN {tagged} THEN line_item_unblended_cost ELSE 0 END) AS VARCHAR) AS tagged30 "
            f"FROM {table} WHERE {where} AND ({SCOPE_SQL} OR {FLOW_SQL}) AND date(line_item_usage_start_date) >= DATE {l30} "
            f"AND line_item_line_item_type IN ('Usage', 'SavingsPlanCoveredUsage', 'DiscountedUsage') GROUP BY 1, 2 LIMIT 1000")


# ---------------------------------------------------------------------------------------------- custom evaluation
def _n(value):
    try:
        return float(value)
    except (TypeError, ValueError):
        return 0.0


def _short(key):
    return (key or "").rsplit("/", 1)[-1]


def custom_findings(p, data, through, rows, on):
    """Findings for the custom rules. rows are the engine rows of every group; data holds the dedicated query results."""
    out = []

    def add(rule, account, region, key, title, logic, savings=None, savings_note="Not calculable from billing alone.", kind="resource",
            classification=None, current=None):
        spec = RULES[rule]
        out.append(dict(rule_id=rule, account_id=account, region=region, key=key, title=title, logic=logic, savings=savings,
                        savings_note=savings_note, kind=kind if spec.get("category") != "governance" else "governance",
                        component=spec["component"], classification=classification or spec.get("classification"), current=current))

    by_rule = {}
    for r in rows:
        by_rule.setdefault(r["rule"], []).append(r)
    region_total = lambda helper: {(r["account_id"], r["region"]): r for r in by_rule.get(helper, []) if r["grp"] == "all"}
    tgw_bytes, vpn_bytes = region_total("vpc-helper-tgw-bytes"), region_total("vpc-helper-vpn-transfer")

    def idle(rule, helper_rows, what, unit_label):
        if not on(rule):
            return
        for r in by_rule.get(rule, []):
            if r["grp"] != "all":
                continue
            proj = _n(r["cost7"]) * 30 / 7
            gb7 = _n((helper_rows.get((r["account_id"], r["region"])) or {}).get("usage7"))
            if _n(r["hours7"]) >= p(rule, "min_hours7") and gb7 < p(rule, "max_gb_7d") and proj >= p(rule, "min_projected_usd"):
                missing = r["k"] == engine.NONE_KEY
                add(rule, r["account_id"], r["region"], r["k"] if not missing else f"{r['account_id']}:{r['region']}:{rule}",
                    f"{RULES[rule]['title']}: {_short(r['k'])}" if not missing else RULES[rule]["title"],
                    f"The {what} was billed for {_n(r['hours7']):.0f} of the last 168 hours (${proj:,.2f}/month at the current rate). "
                    f"All {unit_label} in this account and Region totalled {gb7:,.3f} GB in the same 7 days (limit {p(rule, 'max_gb_7d'):g} GB).",
                    classification="PARTIAL_EVIDENCE" if missing else None, current=proj)

    idle("vpc-transit-gateway-idle-attachment", tgw_bytes, "attachment", "Transit Gateway processing")
    idle("vpc-site-to-site-vpn-low-utilization", vpn_bytes, "VPN connection", "VPN transfer")

    def groups(rule, continuous):
        out_ = {}
        for r in by_rule.get(rule, []):
            if r["grp"] == "all" and r["k"] != engine.NONE_KEY and _n(r["full_day_run"]) >= continuous:
                out_.setdefault((r["account_id"], r["region"]), []).append(r)
        return out_

    rule = "vpc-interface-endpoint-duplicate-signal"
    if on(rule):
        refs = {(r["account_id"], r["region"], r["k"]): r for r in by_rule.get(rule, []) if r["grp"] == "ref:bytes"}
        for (account, region), items in groups(rule, p(rule, "continuous_days")).items():
            quiet = [(r, _n(refs.get((account, region, r["k"]), {}).get("usage14")) / 14) for r in items]
            quiet = [(r, g) for r, g in quiet if g < p(rule, "max_gb_per_day")]
            proj = sum(_n(r["cost7"]) * 30 / 7 for r, _ in quiet)
            if len(quiet) >= p(rule, "min_endpoints") and proj >= p(rule, "min_projected_usd"):
                add(rule, account, region, f"{account}:{region}:endpoint-duplicates", f"{len(quiet)} quiet interface endpoints billed every hour",
                    f"{len(quiet)} endpoints were billed in every hour for at least {p(rule, 'continuous_days'):g} days and each processed under "
                    f"{p(rule, 'max_gb_per_day'):g} GB a day ({', '.join(f'{_short(r[chr(107)])} {g:.2f} GB/day' for r, g in quiet[:6])}); "
                    f"together ${proj:,.0f}/month. CUR cannot show the endpoint service, subnets or why each exists.", current=proj)

    rule = "vpc-site-to-site-vpn-redundancy-review"
    if on(rule):
        for (account, region), items in groups(rule, p(rule, "continuous_days")).items():
            gb_day = _n((vpn_bytes.get((account, region)) or {}).get("usage7")) / 7
            proj = sum(_n(r["cost7"]) * 30 / 7 for r in items)
            if len(items) >= p(rule, "min_connections") and gb_day < p(rule, "max_gb_per_day") and proj >= p(rule, "min_projected_usd"):
                add(rule, account, region, f"{account}:{region}:vpn-redundancy", f"{len(items)} quiet Site-to-Site VPN connections",
                    f"{len(items)} connections billed in every hour for {p(rule, 'continuous_days'):g}+ days; all VPN transfer in the account and Region "
                    f"{gb_day:.2f} GB/day; together ${proj:,.0f}/month. Redundant VPN connections may be intentional.", current=proj)

    rule = "vpc-transit-gateway-low-traffic-attachment-fleet"
    if on(rule):
        for (account, region), items in groups(rule, p(rule, "continuous_days")).items():
            avg = _n((tgw_bytes.get((account, region)) or {}).get("usage14")) / 14 / max(1, len(items))
            proj = sum(_n(r["cost7"]) * 30 / 7 for r in items)
            if len(items) >= p(rule, "min_attachments") and avg < p(rule, "max_gb_per_day") and proj >= p(rule, "min_projected_usd"):
                add(rule, account, region, f"{account}:{region}:tgw-fleet", f"{len(items)} low-traffic Transit Gateway attachments",
                    f"{len(items)} attachments billed in every hour for {p(rule, 'continuous_days'):g}+ days, ${proj:,.0f}/month together. Processing in the "
                    f"account and Region averages {avg:.2f} GB/day per attachment. Review removal, VPC peering, shared attachments or consolidation; "
                    f"attachments may be needed for resilience or separate route domains.", current=proj)

    rule = "vpc-bidirectional-inter-region-transfer"
    if on(rule):
        pairs = {}
        for r in by_rule.get(rule, []):
            m = re.match(r"^([A-Z0-9]+)-([A-Z0-9]+)-AWS-Out-Bytes$", r["k"] or "")
            if r["grp"] == "all" and m and _n(r["cost28"]) > 0:
                pairs[(r["account_id"], m[1], m[2])] = (_n(r["cost7"]) * 30 / 7, _n(r["day_run"]))
        for (account, a, b), (proj, run) in pairs.items():
            back = pairs.get((account, b, a))
            if not back or a > b:
                continue
            if proj + back[0] >= p(rule, "min_projected_usd") and min(run, back[1]) >= p(rule, "min_consecutive_days"):
                add(rule, account, "", f"{account}:{a}<->{b}", f"Bi-directional inter-Region transfer {a} <-> {b}",
                    f"Billed outbound {a} -> {b} ${proj:,.0f}/month and {b} -> {a} ${back[0]:,.0f}/month, both on {min(run, back[1]):.0f}+ consecutive days. "
                    "Zero-cost inbound lines are not counted.", current=proj + back[0])

    rule = "vpc-centralized-network-cost-concentration"
    if on(rule):
        accts = {}
        for r in by_rule.get(rule, []):
            if r["grp"] == "all":
                a = accts.setdefault(r["account_id"], {"acct28": _n(r["acct28"]), "org28": _n(r["org28"]), "proj": 0.0})
                a["proj"] += _n(r["cost7"]) * 30 / 7
        for account, a in accts.items():
            share = a["acct28"] / a["org28"] * 100 if a["org28"] else 0
            if share >= p(rule, "min_share_pct") and a["proj"] >= p(rule, "min_projected_usd"):
                add(rule, account, "", f"{account}:network-concentration", f"One account carries {share:.0f}% of networking cost",
                    f"${a['acct28']:,.0f} of ${a['org28']:,.0f} networking cost (28 days) is billed to this account (${a['proj']:,.0f}/month at the current rate). "
                    "Shared networking cost should be allocated to the workload accounts that use it.", current=a["proj"])

    # Direct Connect (dedicated query).
    dx = {}
    for r in data.get("dx", []):
        dx.setdefault((r["account_id"], r["region"]), {"port": [], "transfer": []})[r["kind"]].append(r)
    for (account, region), d in dx.items():
        gb7, gb30 = sum(_n(x["usage7"]) for x in d["transfer"]), sum(_n(x["usage30"]) for x in d["transfer"])
        for port in d["port"]:
            proj = _n(port["cost7"]) * 30 / 7
            if on("vpc-direct-connect-idle-connection-signal") and _n(port["days30"]) >= p("vpc-direct-connect-idle-connection-signal", "min_days") \
                    and gb30 < p("vpc-direct-connect-idle-connection-signal", "max_gb_30d") and proj >= p("vpc-direct-connect-idle-connection-signal", "min_projected_usd"):
                add("vpc-direct-connect-idle-connection-signal", account, region, f"{account}:{region}:{port['ut']}", f"Direct Connect port without traffic ({port['ut']})",
                    f"Port charges on {port['days30']} of the last 30 days (${proj:,.0f}/month); billed transfer {gb30:,.2f} GB in 30 days.", current=proj)
            m = re.search(r"(\d+(?:\.\d+)?)\s*([GM])", port["ut"] or "")
            rule = "vpc-direct-connect-low-port-utilization"
            if on(rule) and m and _n(port["hours7"]) / 168 * 100 >= p(rule, "min_hours_pct") and proj >= p(rule, "min_projected_usd"):
                gbps = float(m[1]) / (1000 if m[2] == "M" else 1)
                capacity_gb = gbps * 168 * 3600 / 8
                util = gb7 / capacity_gb * 100 if capacity_gb else 0
                if util <= p(rule, "max_utilization_pct"):
                    add(rule, account, region, f"{account}:{region}:{port['ut']}", f"Direct Connect port at {util:.1f}% of capacity ({port['ut']})",
                        f"{gbps:g} Gbps port billed {_n(port['hours7']):.0f} of 168 hours; {gb7:,.1f} GB transferred in 7 days is {util:.2f}% of what the port "
                        f"could carry. CUR has no peak bandwidth, so short bursts may still need the capacity.", current=proj)
    # Mapping and allocation (governance).
    comps = data.get("components", [])
    total = sum(_n(r["cost30"]) for r in comps)
    rule = "vpc-networking-unmapped-cost"
    unmapped = [(r["ut"], _n(r["cost30"])) for r in comps if r["component"] == "other" and _n(r["cost30"]) > 0]
    cost = sum(c for _, c in unmapped)
    if on(rule) and unmapped and (cost >= p(rule, "min_monthly_usd") or (total and cost / total * 100 >= p(rule, "min_share_pct"))):
        add(rule, "", "", "vpc:unmapped", f"{len(unmapped)} unmapped networking usage types (${cost:,.0f})",
            "Not mapped to a networking component: " + ", ".join(f"{u} ${c:,.2f}" for u, c in sorted(unmapped, key=lambda x: -x[1])[:10]) + ".")
    rule = "vpc-networking-new-usage-type"
    if on(rule):
        for r in data.get("new_types", []):
            if _n(r["cost7"]) >= p(rule, "min_cost7_usd"):
                add(rule, r["account_id"], r["region"], f"{r['account_id']}:{r['region']}:{r['ut']}", f"New networking usage type {r['ut']}",
                    f"First billed on {r['first_day']}, not seen in the previous {p(rule, 'history_days'):g} days; ${_n(r['cost7']):,.2f} in the last 7 days. "
                    "Check what it is and map it to a component.")
    rule = "vpc-shared-network-cost-allocation-gap"
    if on(rule):
        for r in data.get("allocation", []):
            c30, tagged = _n(r["cost30"]), _n(r["tagged30"])
            share = (c30 - tagged) / c30 * 100 if c30 else 0
            if c30 >= p(rule, "min_monthly_usd") and share >= p(rule, "min_unallocated_pct"):
                add(rule, r["account_id"], r["region"], f"{r['account_id']}:{r['region']}:allocation", f"{share:.0f}% of networking cost has no allocation tag",
                    f"${c30 - tagged:,.0f} of ${c30:,.0f} networking cost (30 days) has no application, environment, owner, business-unit or cost tag.")
    return out


def components(rows):
    totals = {}
    for r in rows:
        totals[r["component"]] = totals.get(r["component"], 0.0) + _n(r["cost30"])
    order = [k for k, *_ in COMPONENTS] + ["other"]
    return [{"key": k, "label": LABEL[k], "monthly_cost_usd": round(totals[k], 2)} for k in order if totals.get(k)]
