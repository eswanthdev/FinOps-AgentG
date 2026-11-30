"""Reviewed optimization checks. Catalogue entries are not resource findings.

The sheet is a requirements reference, not an executable policy or price list.
AWS references and evaluation prerequisites travel with every check.
"""
SHEET_URL = "https://docs.google.com/spreadsheets/d/10ECgEwo055H-2wVsvm-G_y8HctpGBFUc0FW_eV1wxHQ/edit#gid=0"
REVIEWED_ON = "2026-11-23"

# key, label, billing service, category, provider resource types / ARN services
DEFINITIONS = (
    ("ec2", "EC2", "AmazonEC2", "Compute", "Ec2Instance,Ec2AutoScalingGroup,ec2"),
    ("ebs", "EBS", "AmazonEBS", "Storage", "EbsVolume,EbsSnapshot"),
    ("lambda", "Lambda", "AWSLambda", "Compute", "LambdaFunction,lambda"),
    ("ecs", "ECS & Fargate", "AmazonECS", "Compute", "EcsService,ecs"),
    ("emr", "EMR", "ElasticMapReduce", "Analytics", "EmrCluster,elasticmapreduce"),
    ("rds", "RDS & Aurora", "AmazonRDS", "Databases", "RdsDbInstance,RdsDbInstanceStorage,AuroraDbCluster,AuroraDbInstance,AuroraDbClusterStorage,rds"),
    ("dynamodb", "DynamoDB", "AmazonDynamoDB", "Databases", "DynamoDbTable,DynamoDBTable,dynamodb"),
    ("redshift", "Redshift", "AmazonRedshift", "Analytics", "RedshiftCluster,RedshiftReservedInstances,redshift"),
    ("opensearch", "OpenSearch", "AmazonES", "Analytics", "OpenSearchDomain,OpenSearchReservedInstances,es"),
    ("msk", "MSK", "AmazonMSK", "Analytics", "MskCluster,kafka"),
    ("firehose", "Data Firehose", "AmazonKinesisFirehose", "Analytics", "FirehoseDeliveryStream,firehose"),
    ("s3", "S3", "AmazonS3", "Storage", "S3Bucket,s3"),
    ("efs", "EFS", "AmazonEFS", "Storage", "EfsFileSystem,elasticfilesystem"),
    ("fsx", "FSx", "AmazonFSx", "Storage", "FsxFileSystem,fsx"),
    ("backup", "AWS Backup", "AWSBackup", "Storage", "BackupVault,backup"),
    ("elb", "Load Balancers", "AWSELB", "Networking", "LoadBalancer,elasticloadbalancing"),
    ("vpc", "VPC & NAT", "AmazonVPC", "Networking", "NatGateway,VpcEndpoint,vpc,nat"),
    ("public_ip", "Public IPv4", "PublicIPv4", "Networking", "PublicIp,ElasticIp,public_ip"),
    ("directconnect", "Direct Connect", "AWSDirectConnect", "Networking", "DirectConnectConnection,directconnect"),
    ("route53", "Route 53", "AmazonRoute53", "Networking", "HostedZone,route53"),
    ("cloudwatch", "CloudWatch", "AmazonCloudWatch", "Observability", "LogGroup,cloudwatch,logs"),
    ("cloudtrail", "CloudTrail", "AWSCloudTrail", "Observability", "Trail,cloudtrail"),
    ("config", "AWS Config", "AWSConfig", "Observability", "ConfigurationRecorder,config"),
    ("kms", "KMS", "awskms", "Security", "KmsKey,kms"),
    ("guardduty", "GuardDuty", "AmazonGuardDuty", "Security", "GuardDutyDetector,guardduty"),
    ("securityhub", "Security Hub", "AWSSecurityHub", "Security", "SecurityHub,securityhub"),
    ("shield", "Shield", "AWSShield", "Security", "ShieldProtection,shield"),
    ("iam", "IAM", "AWSIdentityAccessManagement", "Security", "IamRole,iam"),
    ("ecr", "ECR", "AmazonEC2ContainerRegistry", "Compute", "EcrRepository,ecr"),
    ("quicksight", "QuickSight", "AmazonQuickSight", "Analytics", "QuickSightUser,quicksight"),
    ("commitments", "Savings Plans", "ComputeSavingsPlans", "Commitments", "ComputeSavingsPlans,Ec2InstanceSavingsPlans,SageMakerSavingsPlans,DatabaseSavingsPlans,savingsplans"),
    ("elasticache", "ElastiCache", "AmazonElastiCache", "Databases", "ElastiCacheCluster,ElastiCacheReservedInstances,elasticache"),
    ("memorydb", "MemoryDB", "AmazonMemoryDB", "Databases", "MemoryDbCluster,MemoryDbReservedInstances,memorydb"),
    ("documentdb", "DocumentDB", "AmazonDocDB", "Databases", "DocumentDbCluster,docdb"),
    ("sagemaker", "SageMaker AI", "AmazonSageMaker", "Compute", "SageMakerEndpoint,sagemaker"),
    ("workspaces", "WorkSpaces", "AmazonWorkSpaces", "Compute", "WorkSpacesWorkspace,workspaces"),
)
SERVICES = {k: dict(key=k, label=label, billing_service=billing, category=category)
            for k, label, billing, category, _ in DEFINITIONS}
ALIASES = {alias.lower(): k for k, label, billing, _, types in DEFINITIONS
           for alias in (k, label, billing, *types.split(","))}
ALIASES.update({"amazonelasticfilesystem": "efs", "amazonopensearchservice": "opensearch",
                "ec2reservedinstances": "ec2", "rdsreservedinstances": "rds"})


def service_key(value, resource_type="", arn=""):
    if resource_type.lower() in ALIASES:
        return ALIASES[resource_type.lower()]
    if value.lower() in ALIASES:
        return ALIASES[value.lower()]
    parts = arn.split(":", 5)
    if len(parts) == 6:
        if parts[2] == "ec2":
            for prefix, key in (("volume/", "ebs"), ("snapshot/", "ebs"), ("natgateway/", "vpc"), ("elastic-ip/", "public_ip")):
                if parts[5].startswith(prefix):
                    return key
        return ALIASES.get(parts[2], "other")
    return "other"


DOCS = {
    "compute": "https://docs.aws.amazon.com/compute-optimizer/latest/ug/supported-resources.html",
    "idle": "https://docs.aws.amazon.com/compute-optimizer/latest/ug/view-idle-recommendations.html",
    "retention": "https://docs.aws.amazon.com/wellarchitected/latest/cost-optimization-pillar/cost_decomissioning_resources_data_retention.html",
    "dynamodb": "https://docs.aws.amazon.com/amazondynamodb/latest/developerguide/bp-cost-optimization.html",
    "s3": "https://docs.aws.amazon.com/AmazonS3/latest/userguide/troubleshoot-lifecycle.html",
    "s3_mpu": "https://docs.aws.amazon.com/AmazonS3/latest/userguide/mpu-abort-incomplete-mpu-lifecycle-config.html",
    "efs": "https://docs.aws.amazon.com/efs/latest/ug/performance.html",
    "network": "https://docs.aws.amazon.com/eks/latest/best-practices/cost-opt-networking.html",
    "logs": "https://docs.aws.amazon.com/AmazonCloudWatch/latest/logs/Working-with-log-groups-and-streams.html",
    "cloudtrail": "https://docs.aws.amazon.com/awscloudtrail/latest/userguide/cloudtrail-trail-manage-costs.html",
    "config": "https://docs.aws.amazon.com/config/latest/developerguide/select-resources.html",
    "guardduty": "https://docs.aws.amazon.com/guardduty/latest/ug/monitoring_costs.html",
    "securityhub": "https://docs.aws.amazon.com/securityhub/latest/userguide/securityhub-setup-prereqs.html",
    "ecr": "https://docs.aws.amazon.com/AmazonECR/latest/userguide/LifecyclePolicies.html",
    "commitments": "https://docs.aws.amazon.com/whitepapers/latest/how-aws-pricing-works/aws-cost-optimization.html",
    "fsx": "https://docs.aws.amazon.com/prescriptive-guidance/latest/well-architected-best-practices-fsx-windows/cost-optimization.html",
    "emr": "https://docs.aws.amazon.com/emr/latest/ManagementGuide/emr-managed-scaling.html",
    "redshift": "https://docs.aws.amazon.com/redshift/latest/mgmt/rs-mgmt-pause-resume-cluster.html",
    "route53": "https://docs.aws.amazon.com/Route53/latest/DeveloperGuide/resource-record-sets-choosing-alias-non-alias.html",
    "bucket_keys": "https://docs.aws.amazon.com/AmazonS3/latest/userguide/viewing-bucket-key-settings.html",
    "msk": "https://docs.aws.amazon.com/msk/latest/developerguide/bestpractices.html",
    "firehose": "https://docs.aws.amazon.com/firehose/latest/dev/create-destination.html",
    "trusted_advisor": "https://docs.aws.amazon.com/awssupport/latest/user/cost-optimization-checks.html",
}
CHECKS = []


def check(service, name, title, rows, doc, guidance, *, conditions=(), requires=(), mode="review"):
    doc = {("fsx", "capacity"): "fsx", ("fsx", "backup"): "fsx", ("emr", "scaling"): "emr",
           ("redshift", "pause"): "redshift", ("route53", "dns"): "route53", ("kms", "bucket-keys"): "bucket_keys",
           ("msk", "capacity"): "msk", ("firehose", "delivery"): "firehose", ("elb", "idle"): "trusted_advisor"}.get((service, name), doc)
    CHECKS.append(dict(id=f"{service}.{name}", service=service, title=title, sheet_rows=rows,
                       documentation=DOCS.get(doc, doc), reviewed_on=REVIEWED_ON, guidance=guidance,
                       mode="evidence" if conditions else mode, conditions=list(conditions),
                       requires=list(dict.fromkeys([c[0] for c in conditions]+list(requires)))))


for service in ("ec2", "ebs", "lambda", "ecs", "rds", "dynamodb", "vpc", "elasticache", "memorydb", "documentdb", "sagemaker", "workspaces"):
    check(service, "aws-recommendations", "AWS resource recommendations", [], "compute",
          "Retrieve available Cost Optimization Hub recommendations. Enrollment, resource support and observation requirements apply; a missing recommendation is not proof of efficiency.", mode="native")

check("ec2", "schedule", "Review recurring idle hours", [8,14], "idle", "Use complete hourly CPU, memory, network and disk observations plus the owner's operating schedule. Do not compare bytes or IOPS to percentage thresholds.", requires=("hourly_activity", "metric_coverage", "operating_schedule"))
check("ec2", "spot", "Review interruption-tolerant workloads for Spot", [11], "compute", "A development tag or CPU peak does not establish interruption tolerance. Confirm restart behavior, capacity needs and application compatibility.", requires=("interruption_tolerance", "capacity_requirements"))
check("ec2", "tags", "Add ownership tags", [5], "retention", "Identify an owner before planning a resource change. Tagging itself is not a quantified saving.", conditions=(("tags", "empty", True),))
check("ebs", "gp2", "Review gp2 to gp3 migration", [], "compute", "Validate IOPS, throughput, volume size and current regional prices before an engineer migrates the volume.", conditions=(("volume_type", "eq", "gp2"),))
check("ebs", "unattached", "Review unattached volumes", [], "idle", "Confirm recovery, retention and ownership requirements before deletion. Unattached does not mean disposable.", conditions=(("state", "eq", "available"), ("attached", "eq", False)))
check("rds", "gp2", "Review gp2 database storage", [72], "compute", "Validate engine, storage size, IOPS and throughput constraints before choosing gp3.", conditions=(("storage_type", "eq", "gp2"),))
check("rds", "availability", "Review non-production Multi-AZ requirements", [69,71], "compute", "Compare availability and recovery requirements with costs. Keep Multi-AZ until the owner approves an alternative.", conditions=(("environment", "in", ["dev","test","uat"]),("multi_az", "eq", True)))
check("rds", "retention", "Review backups and snapshots", [68,74,77], "retention", "Use retention requirements and snapshot dependencies; six months alone is not evidence that a snapshot can be deleted.", requires=("backup_inventory", "retention_requirements"))
check("rds", "aurora", "Compare Aurora storage and capacity options", [75,77], "compute", "Compare observed I/O, storage and compute charges for supported Aurora configurations; Serverless or I/O-Optimized is not always cheaper.", requires=("io_charges", "storage_charges", "capacity_history", "dated_prices"))
check("dynamodb", "capacity", "Compare capacity modes and auto scaling", [19,20,26,40,41,46,328,329,330], "dynamodb", "Compare consumed capacity, burst patterns, throttles and existing reservations using current prices.", requires=("consumed_capacity", "provisioned_capacity", "throttles", "dated_prices"))
check("dynamodb", "class", "Compare Standard and Standard-IA", [23,24,42], "dynamodb", "Compare storage and request charges together, including reservations. Lower storage rates can be offset by higher request rates.", requires=("storage_charges", "request_charges", "commitment_coverage", "dated_prices"))
check("dynamodb", "unused", "Investigate unused tables and indexes", [27,28,29,43,331,336], "dynamodb", "Require a complete read/write history and application-owner review. Missing CloudWatch points do not mean zero use.", requires=("table_index_activity", "metric_coverage", "application_dependencies"))
check("dynamodb", "design", "Review TTL, queries, item size and stream filters", [30,31,32,33,35,37,44,45,332,333,334], "dynamodb", "Application review: retention semantics, access patterns and stream consumers determine applicability. Do not scan table contents automatically.", requires=("application_access_patterns", "retention_requirements"))
check("lambda", "timeout", "Review timeout and memory settings", [50,55,57,58,459,462,466], "compute", "Compare duration tails and memory observations. Power tuning executes functions and needs a separately approved workload test; it is not part of a read-only scan.", requires=("duration_percentiles", "max_memory_used", "error_rate"))
check("lambda", "concurrency", "Review provisioned concurrency and event batching", [59,61,62,460,463,468,469], "compute", "Use concurrency utilization, latency objectives and event semantics. Reserved concurrency is a limit, not a purchased discount.", requires=("concurrency_utilization", "latency_objectives", "event_source_configuration"))
check("lambda", "architecture", "Review arm64 compatibility", [56,470], "compute", "Only suggest an architecture migration after dependency compatibility and performance testing.", requires=("dependency_compatibility", "benchmark_results"))
check("ecs", "capacity", "Review task sizing, schedules and Spot capacity", [342,343,344,346,347,485,486,488,489], "compute", "Use service-level CPU/memory history and interruption tolerance. Keep a reviewed On-Demand baseline; do not infer it from a single utilization threshold.", requires=("task_utilization", "capacity_requirements", "interruption_tolerance"))
check("emr", "scaling", "Review managed scaling and mixed instance fleets", [396,397,399,403,404,563,564,565], "network", "Review job constraints and retry behavior before using Spot task capacity. Do not recommend the discontinued Spot Blocks feature.", requires=("job_history", "instance_fleets", "retry_requirements"))
check("emr", "storage", "Review data layout and retention", [400,405], "retention", "Compare storage, shuffle and runtime costs; compression and partitioning require workload validation.", requires=("job_history", "data_layout"))
check("s3", "multipart", "Review incomplete multipart uploads", [411], "s3_mpu", "Configure an abort lifecycle rule consistent with upload durations. It removes incomplete parts, not completed objects.", conditions=(("incomplete_multipart_bytes", "gt", 0),), requires=("abort_multipart_rule",))
check("s3", "versions", "Review retained noncurrent versions", [412], "s3", "A high version share is a review signal. Check Object Lock, backup, replication and retention before expiring versions.", conditions=(("noncurrent_version_pct", "gt", 10),), requires=("retention_requirements", "object_lock"))
check("s3", "lifecycle", "Review storage-class transitions", [409,410,413,415], "s3", "Include access, object-size distribution, minimum duration, retrieval and transition charges. CUR alone cannot establish object-level inactivity.", requires=("access_history", "object_size_distribution", "retention_requirements", "dated_prices"))
check("s3", "early-delete", "Investigate early deletion charges", [408], "s3", "Compare retention and transition timing with the storage class minimum duration.", conditions=(("early_delete_cost_nanos", "gt", 0),))
check("s3", "transfer", "Investigate bucket transfer and request costs", [416,417,419,420], "network", "Attribute transfers with available access logs or telemetry. Account totals cannot identify the responsible workload.", requires=("bucket_billing", "traffic_attribution"))
check("efs", "lifecycle", "Review EFS lifecycle configuration", [82,85,86,89,499], "retention", "Review IA/Archive access costs, retrieval latency and retention before enabling transitions.", conditions=(("lifecycle_policy_count", "eq", 0),))
check("efs", "throughput", "Compare EFS throughput modes", [84,88,500,501], "efs", "Elastic suits spiky workloads; steady demand may favor Provisioned. Price observed metered bytes instead of assuming a fixed saving.", requires=("throughput_mode", "metered_io_bytes", "average_peak_ratio", "dated_prices"))
check("efs", "availability", "Review One Zone suitability", [83,91], "efs", "Requires explicit recovery and availability approval; do not automatically convert Regional storage.", requires=("availability_requirements", "recovery_requirements"))
check("fsx", "capacity", "Review FSx storage and throughput", [98,99,104,105,547,551], "retention", "Use file-system-type-specific constraints and peak IOPS/throughput. Do not blanket-reduce capacity or apply S3 lifecycle rules directly to every FSx type.", requires=("filesystem_type", "peak_iops", "peak_throughput", "used_storage", "dated_prices"))
check("fsx", "backup", "Review FSx backup retention and availability", [108,109,548,549], "retention", "Choose retention and availability from approved RPO/RTO requirements, including non-production data.", requires=("backup_inventory", "recovery_requirements"))
check("backup", "lifecycle", "Review backup lifecycle and retention", [140,142,145,148,150,151], "retention", "Check supported cold-storage transitions, minimum retention and Vault Lock. Multi-AZ is not a substitute for backups.", requires=("recovery_point_inventory", "vault_lock", "retention_requirements"))
check("elb", "idle", "Investigate idle load balancers", [113], "idle", "Require 14 complete days of traffic and target health, plus dependency review. Do not delete a disaster-recovery endpoint solely for low use.", requires=("request_history", "target_health", "metric_coverage", "application_dependencies"))
check("elb", "consolidate", "Review load balancer consolidation", [114,115], "network", "Validate listener/routing compatibility, quotas, isolation and resilience; architecture review is required.", requires=("listeners", "target_groups", "isolation_requirements"))
check("vpc", "endpoints", "Compare NAT paths with VPC endpoints", [205,207,211,212,215], "network", "Use route and flow evidence. S3/DynamoDB gateway endpoints have different economics from hourly-priced interface endpoints.", requires=("route_inventory", "traffic_attribution", "dated_prices"))
check("vpc", "cross-zone", "Review cross-AZ and cross-Region transfer", [207,208,215], "network", "Compare transfer savings with added infrastructure and resilience costs. No traffic attribution means no resource-level claim.", requires=("traffic_attribution", "network_relationships", "dated_prices"))
check("public_ip", "unassociated", "Review unassociated Elastic IP addresses", [208,379], "network", "Confirm reserved failover and allowlist dependencies before releasing an address.", conditions=(("associated", "eq", False),))
check("directconnect", "capacity", "Review Direct Connect utilization and redundancy", [118,119,120,124], "network", "Use complete traffic and connection inventory with recovery requirements; an idle redundant link may be intentional.", requires=("connection_inventory", "traffic_history", "recovery_requirements"))
check("route53", "dns", "Review DNS aliases, TTL and health checks", [253,254,255,258,263], "network", "Confirm alias target eligibility, failover timing and health-check dependencies. Do not assume hosted zones are free or combine unrelated DNS zones.", requires=("record_sets", "health_checks", "failover_requirements"))
check("cloudwatch", "retention", "Review indefinite log retention", [174,180,427], "logs", "Use the effective retention after account-level policies; confirm retention requirements before deleting historical logs.", conditions=(("effective_retention_days", "eq", 0),))
check("cloudwatch", "ingestion", "Review logging volume and log class", [173,175,176,179,183,186,425,426,428], "logs", "Compare ingestion, storage, query features and delivery destinations. Preserve security-required logs; do not assume changing collection frequency proportionally reduces all charges.", requires=("ingestion_by_log_group", "log_configuration", "retention_requirements"))
check("cloudwatch", "monitoring", "Review metrics, alarms, dashboards and canaries", [177,178,181,182,434,435,436,437,441,442,443,444,445], "logs", "Insufficient-data alarms may still protect intermittent workloads. Confirm ownership and dependencies; stale metrics do not prove a dashboard is unused.", requires=("monitoring_inventory", "metric_coverage", "monitoring_requirements"))
check("cloudtrail", "duplicates", "Review duplicate management-event deliveries", [506,507], "cloudtrail", "Compare overlapping event selectors including organization and multi-Region trails. Keep the required audit coverage.", requires=("trails", "event_selectors", "organization_trails", "audit_requirements"))
check("cloudtrail", "selectors", "Review data-event scope", [508,509], "cloudtrail", "Use advanced event selectors to match audit requirements; never recommend stopping all logging to save cost.", requires=("event_selectors", "audit_requirements"))
check("config", "recording", "Review Config recording frequency and scope", [514,515,517,520,521], "config", "Daily recording can reduce recorded changes for eligible types. Preserve real-time and Security Hub control dependencies; not all types support Daily.", requires=("recorders", "config_rules", "security_controls", "compliance_requirements"))
check("kms", "bucket-keys", "Review S3 Bucket Keys for SSE-KMS", [238,528], "s3", "Check SSE-KMS encryption and bucket-key configuration, request volume and supported encryption mode. Keep encryption enabled.", requires=("bucket_encryption", "bucket_key_enabled", "kms_requests"))
check("kms", "keys", "Review unused customer-managed keys", [237,247,526], "retention", "Require complete usage history and encrypted-data dependencies. No recent requests does not make key deletion safe.", requires=("key_inventory", "key_usage_history", "encrypted_data_dependencies"))
check("guardduty", "usage", "Review protection-plan usage costs", [356,357,365,369], "guardduty", "Use GuardDuty usage by protection plan. CloudTrail/Flow Log filtering and finding suppression do not reduce GuardDuty's independent source ingestion.", requires=("protection_plan_usage", "security_requirements"))
check("securityhub", "controls", "Review control and recording scope", [222,223,224,226,230,233], "securityhub", "Align enabled controls and Config recording with security requirements. Do not assume suppressing findings reduces checks or claim unsupported reserved-capacity discounts.", requires=("enabled_controls", "recorders", "compliance_requirements"))
check("shield", "protection", "Review protected resources and transfer costs", [129,133,134,135], "network", "Review billing with the security owner. CDN placement is an architecture decision; it does not guarantee 50% savings or replace required DDoS protection.", requires=("protected_resources", "transfer_attribution", "security_requirements"))
check("iam", "governance", "Review ownership and deployment guardrails", [158,159,160,164,167], "retention", "Route least-privilege and regional deployment policies to Govern. IAM permissions are not direct billable resource savings.", mode="governance")
check("ecr", "lifecycle", "Review ECR lifecycle policies", [533], "ecr", "Preview expiration rules and check deployed-image and rollback dependencies before deleting images.", conditions=(("lifecycle_policy_present", "eq", False),))
check("ecr", "pulls", "Review image storage and pull traffic", [532,534], "network", "Correlate image pulls, task placement and transfer charges; frequent pulls alone do not establish billed internet transfer.", requires=("image_inventory", "deployment_references", "transfer_attribution"))
check("quicksight", "users", "Review inactive paid users and capacity", [538,539], "https://docs.aws.amazon.com/solutions/retail-and-commerce-media-monetization-on-aws/", "Compare user activity with subscription and capacity pricing. Multiple dashboard versions do not alone establish extra billable licenses.", requires=("user_inventory", "complete_activity_history", "subscription_pricing"))
check("opensearch", "storage", "Review OpenSearch capacity and index lifecycle", [190,193,197,198,559], "retention", "Use supported Index State Management policies, storage tiers, workload metrics and retention requirements; index access may require separately granted permissions.", requires=("domain_configuration", "index_activity", "retention_requirements"))
check("redshift", "pause", "Review schedules and cluster sizing", [270,271,272], "commitments", "Review workload windows and pause/resume compatibility. Storage charges continue while paused; Redshift clusters are not EC2 Spot fleets.", requires=("query_activity", "cluster_configuration", "availability_requirements"))
check("redshift", "data", "Review queries, data layout and retention", [268,273,274,275,276,278], "retention", "Use query plans and storage evidence; do not access customer database contents automatically.", requires=("query_statistics", "storage_usage", "retention_requirements"))
check("msk", "capacity", "Compare broker capacity, storage and Serverless", [283,284,288,290,291], "network", "Use workload throughput, partition limits and complete pricing. MSK managed brokers are not customer EC2 Spot instances.", requires=("broker_utilization", "partition_inventory", "storage_usage", "dated_prices"))
check("firehose", "delivery", "Review buffering, compression and destinations", [297,298,299,300,302,303,304], "network", "Compare ingestion rounding, transformations, destination charges and latency requirements. Do not apply Kinesis Data Streams capacity modes to Firehose.", requires=("delivery_configuration", "ingestion_volume", "latency_requirements", "dated_prices"))
for service in ("ec2", "rds", "redshift", "opensearch", "elasticache", "memorydb", "commitments"):
    check(service, "commitments", "Review AWS commitment recommendations", [10,21,70,191,269,310,314,319,322,323,496], "commitments", "Use the AWS-native Commitments view for recommendations, coverage and utilization. Optimize demand first; purchases remain external.", mode="commitments")


def catalogue(service="all"):
    return [dict(c) for c in CHECKS if service == "all" or c["service"] == service]
