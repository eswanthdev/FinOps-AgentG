"""Optimize, built live from the FinOps data lake.

Two kinds of recommendation, never mixed up:

  Source A, AWS-native: Cost Optimization Hub (latest daily snapshot), AWS Compute Optimizer (latest export
  per account and region) and AWS Cost Explorer (Savings Plans and Reservations). CostLens only normalises
  these; it does not recompute AWS estimates.

  Source B, CostLens rules: rules from the customer's optimization catalogue (AWS_cost_Optimization.pdf),
  evaluated only where Source A has nothing for the resource and only with evidence that exists in the lake
  (CUR 2.0, Compute Optimizer CloudWatch maxima, S3 Storage Lens, Cost Explorer coverage). Rules whose
  evidence is not connected are listed as not evaluated; nothing is inferred for them.

The service list is never fixed: it is derived from CUR usage plus every source above. Savings totals count
each resource once (its largest recommendation); commitments are reported separately and never added.
"""
from __future__ import annotations

import re
from concurrent.futures import ThreadPoolExecutor
from datetime import date, timedelta
from decimal import Decimal

from . import optimize_sections
from .athena import CO_TYPES, _literal
from .optimization_rules import CHECKS, DEFINITIONS, SOURCE, Rules, category

WINDOW_DAYS = 30
PER_FAMILY_LIMIT = 300
PER_RULE_LIMIT = 25  # largest items kept per generic billing check
COMMITMENT_ACTIONS = {"PurchaseReservedInstances", "PurchaseSavingsPlans"}

LABELS = {"ec2": "EC2", "ebs": "EBS", "rds": "RDS / Aurora", "s3": "S3", "lambda": "Lambda", "ecs": "ECS / Fargate",
          "dynamodb": "DynamoDB", "efs": "EFS", "elasticache": "ElastiCache", "elb": "Elastic Load Balancing",
          "vpc": "VPC / Networking", "cloudtrail": "CloudTrail", "fsx": "FSx", "cloudwatch": "CloudWatch",
          "ec2_other": "EC2-Other", "opensearch": "OpenSearch", "redshift": "Redshift", "networkfirewall": "AWS Network Firewall"}
# Services with optimization logic (Source A types or Source B rules) get their own tab when in use.
TAB_SERVICES = ["ec2", "ec2_other", "rds", "s3", "lambda", "ecs", "dynamodb", "efs", "elasticache", "elb", "vpc", "cloudtrail", "fsx"]
COH_SERVICE = {"Ec2Instance": "ec2", "Ec2AutoScalingGroup": "ec2", "EbsVolume": "ec2_other", "RdsDbInstance": "rds",
               "RdsDbInstanceStorage": "rds", "AuroraDbClusterStorage": "rds", "EcsService": "ecs", "LambdaFunction": "lambda",
               "DynamoDbTable": "dynamodb", "ElastiCacheCluster": "elasticache"}
CO_SERVICE = {"ec2": "ec2", "autoscaling": "ec2", "license": "ec2", "ebs": "ec2_other", "rds": "rds", "lambda": "lambda", "ecs": "ecs"}

SERVICE_SQL = """CASE
 WHEN line_item_product_code = 'AmazonEC2' AND regexp_like(line_item_usage_type, '(BoxUsage|SpotUsage|DedicatedUsage|HostUsage|HostBoxUsage|ReservedHostUsage|EBSOptimized)') THEN 'ec2'
 WHEN line_item_usage_type LIKE '%ENI-Mirror%' THEN 'vpc'
 WHEN line_item_product_code = 'AmazonEC2' THEN 'ec2_other'
 WHEN line_item_product_code = 'AmazonVPC' AND regexp_like(line_item_usage_type, '(PublicIPv4|IdleAddress|InUseAddress)') THEN 'ec2_other'
 WHEN line_item_product_code IN ('AmazonVPC', 'AWSDirectConnect') OR lower(line_item_product_code) LIKE '%lattice%' THEN 'vpc'
 WHEN line_item_product_code = 'AmazonRDS' THEN 'rds'
 WHEN line_item_product_code = 'AmazonS3' THEN 's3'
 WHEN line_item_product_code = 'AWSLambda' THEN 'lambda'
 WHEN line_item_product_code IN ('AmazonECS', 'AmazonEKS') THEN 'ecs'
 WHEN line_item_product_code = 'AmazonDynamoDB' THEN 'dynamodb'
 WHEN line_item_product_code = 'AmazonEFS' THEN 'efs'
 WHEN line_item_product_code = 'AmazonElastiCache' THEN 'elasticache'
 WHEN line_item_product_code = 'AWSELB' THEN 'elb'
 WHEN line_item_product_code = 'AWSCloudTrail' THEN 'cloudtrail'
 WHEN line_item_product_code = 'AmazonFSx' THEN 'fsx'
 WHEN line_item_product_code = 'AmazonCloudWatch' THEN 'cloudwatch'
 WHEN line_item_product_code IN ('AmazonES', 'AmazonOpenSearchService') THEN 'opensearch'
 WHEN line_item_product_code = 'AmazonRedshift' THEN 'redshift'
""" + "".join(f" WHEN lower(line_item_product_code) IN ({', '.join(repr(c) for c in codes)}) THEN '{key}'\n" for key, codes in {
    # Billing product codes -> the service keys used by the rules table.
    "route53": ["amazonroute53"], "kms": ["awskms"], "securityhub": ["awssecurityhub"], "guardduty": ["amazonguardduty"],
    "kinesis": ["amazonkinesis"], "backup": ["awsbackup"], "config": ["awsconfig"], "quicksight": ["amazonquicksight"],
    "ecr": ["amazonecr"], "emr": ["elasticmapreduce"], "msk": ["amazonmsk"], "directconnect": ["awsdirectconnect"],
    "shield": ["awsshield"], "memorydb": ["amazonmemorydb"],
    "support": ["awssupportenterprise", "awssupportbusiness", "awsdevelopersupport", "ocbpremiumsupport"],
    "networkfirewall": ["awsnetworkfirewall"], "workspaces": ["amazonworkspaces"], "mq": ["amazonmq"],
    "secretsmanager": ["awssecretsmanager"], "glue": ["awsglue"], "waf": ["awswaf"], "sqs": ["awsqueueservice"],
    "sns": ["amazonsns"], "apigateway": ["amazonapigateway"], "athena": ["amazonathena"], "ssm": ["awssystemsmanager"],
    "mgn": ["awsapplicationmigrationsvc"], "q": ["amazonq"], "servicecatalog": ["awsservicecatalog"],
    "pinpoint": ["amazonpinpoint"], "accessanalyzer": ["awsiamaccessanalyzer"], "grafana": ["amazongrafana"],
    "costexplorer": ["awscostexplorer"], "greengrass": ["awsgreengrass"], "iot": ["awsiot"], "events": ["awsevents"],
    "firehose": ["amazonkinesisfirehose"],
    # added with the AWS rules from the official documentation (29 December 2026)
    "apprunner": ["awsapprunner"], "lightsail": ["amazonlightsail"], "glacier": ["amazonglacier"], "storagegateway": ["awsstoragegateway"],
    "datasync": ["awsdatasync"], "transfer": ["awstransfer"], "drs": ["awselasticdisasterrecovery"], "docdb": ["amazondocdb"],
    "neptune": ["amazonneptune"], "dax": ["amazondax"], "timestream": ["amazontimestream"], "keyspaces": ["amazonmcs"], "dsql": ["auroradsql"],
    "flink": ["amazonkinesisanalytics"], "mwaa": ["amazonmwaa"], "datazone": ["amazondatazone"], "securitylake": ["amazonsecuritylake"],
    "kinesisvideo": ["amazonkinesisvideo"], "appflow": ["appflow"], "cloudfront": ["amazoncloudfront"], "globalaccelerator": ["awsglobalaccelerator"],
    "cloudwan": ["awscloudwan"], "cloudmap": ["awscloudmap"], "datatransfer": ["awsdatatransfer"], "inspector": ["amazoninspectorv2", "amazoninspector"],
    "macie": ["amazonmacie"], "detective": ["amazondetective"], "fms": ["awsfms"], "cloudhsm": ["cloudhsm"], "privateca": ["awscertificatemanager"],
    "cognito": ["amazoncognito"], "verifiedpermissions": ["amazonverifiedpermissions"], "auditmanager": ["auditmanager"],
    "directoryservice": ["awsdirectoryservice"], "cloudformation": ["awscloudformation"], "xray": ["awsxray"], "prometheus": ["amazonprometheus"],
    "devopsguru": ["amazondevopsguru"], "resiliencehub": ["awsresiliencehub"], "fis": ["awsfis"], "computeoptimizer": ["awscomputeoptimizer"],
    "arc": ["awsr53apprecoverycontroller"], "codebuild": ["codebuild"], "codepipeline": ["awscodepipeline"], "codeartifact": ["awscodeartifact"],
    "devicefarm": ["awsdevicefarm"], "amplify": ["awsamplify"], "appsync": ["awsappsync"], "stepfunctions": ["amazonstates"], "ses": ["amazonses"],
    "sagemaker": ["amazonsagemaker"], "bedrock": ["amazonbedrock", "amazonbedrockservice", "amazonbedrockagentcore"], "kendra": ["amazonkendra"],
    "comprehend": ["comprehend"], "transcribe": ["transcribe"], "translate": ["translate"], "polly": ["amazonpolly"], "rekognition": ["amazonrekognition"],
    "textract": ["amazontextract"], "lex": ["amazonlex"], "personalize": ["amazonpersonalize"], "healthomics": ["amazonomics"],
    "healthlake": ["amazonhealthlake"], "braket": ["amazonbraket"], "location": ["amazonlocationservice"], "appstream": ["amazonappstream"],
    "workspacesweb": ["amazonworkspacesweb"], "workmail": ["amazonworkmail"], "connect": ["amazonconnect"],
    "mediaconvert": ["awselementalmediaconvert"], "medialive": ["awselementalmedialive"], "mediapackage": ["awselementalmediapackage"],
    "mediaconnect": ["awsmediaconnect"], "ivs": ["amazonivs"], "gamelift": ["amazongamelift"], "iotsitewise": ["awsiotsitewise"],
    "iotdevicedefender": ["iotdevicedefender"], "iottwinmaker": ["iottwinmaker"], "dms": ["awsdatabasemigrationsvc"], "evs": ["amazonevs"],
    "snowball": ["ingestionservicesnowball"], "deadline": ["amazondeadline"], "pcs": ["awspcs"], "lakeformation": ["awslakeformation"],
    "entityresolution": ["awsentityresolution"], "cleanrooms": ["awscleanrooms"], "paymentcryptography": ["paymentcryptography"],
    "endusermessaging": ["awsendusermessaging"], "simspaceweaver": ["simspaceweaver"], "m2": ["awsm2"], "outposts": ["awsoutposts"]}.items()) + """ ELSE lower(line_item_product_code) END"""

FAMILY_SQL = """CASE
 WHEN line_item_usage_type LIKE '%NatGateway-Hours%' THEN 'nat:hours'
 WHEN line_item_usage_type LIKE '%NatGateway-Bytes%' THEN 'nat:bytes'
 WHEN line_item_usage_type LIKE '%IdleAddress%' THEN 'eip:idle'
 WHEN line_item_usage_type LIKE '%InUseAddress%' THEN 'eip:inuse'
 WHEN line_item_product_code = 'AWSELB' AND line_item_usage_type LIKE '%LoadBalancerUsage%' THEN 'elb:hours'
 WHEN line_item_product_code = 'AWSELB' AND line_item_usage_type LIKE '%LCUUsage%' THEN 'elb:lcu'
 WHEN line_item_product_code = 'AWSELB' AND line_item_usage_type LIKE '%DataProcessing-Bytes%' THEN 'elb:bytes'
 WHEN line_item_product_code = 'AWSCloudTrail' AND line_item_usage_type LIKE '%PaidEventsRecorded%' THEN 'cloudtrail:paid'
 WHEN line_item_product_code = 'AWSCloudTrail' THEN 'cloudtrail:other'
 WHEN line_item_product_code = 'AmazonRDS' AND line_item_usage_type LIKE '%GP2-Storage%' THEN 'rds:gp2'
 WHEN line_item_product_code = 'AmazonRDS' AND line_item_usage_type LIKE '%Multi-AZ%' AND line_item_usage_type LIKE '%InstanceUsage%' THEN 'rds:multiaz'
 WHEN line_item_product_code = 'AmazonRDS' THEN 'rds:other'
 WHEN line_item_product_code = 'AmazonEFS' AND line_item_usage_type LIKE '%IATimedStorage%' THEN 'efs:ia'
 WHEN line_item_product_code = 'AmazonEFS' AND line_item_usage_type LIKE '%TimedStorage-Z%' THEN 'efs:onezone'
 WHEN line_item_product_code = 'AmazonEFS' AND regexp_like(line_item_usage_type, 'TimedStorage-ByteHrs$') THEN 'efs:standard'
 WHEN line_item_product_code = 'AmazonEFS' AND line_item_usage_type LIKE '%Provisioned%' THEN 'efs:provisioned'
 WHEN line_item_product_code = 'AmazonEFS' THEN 'efs:other'
 WHEN line_item_product_code = 'AmazonFSx' AND line_item_usage_type LIKE '%MultiAZ%' THEN 'fsx:multiaz'
 WHEN line_item_product_code = 'AmazonFSx' THEN 'fsx:other'
 WHEN line_item_product_code = 'AmazonECS' AND line_item_usage_type LIKE '%Fargate%' AND line_item_usage_type LIKE '%Spot%' THEN 'fargate:spot'
 WHEN line_item_product_code = 'AmazonECS' AND line_item_usage_type LIKE '%Fargate%' THEN 'fargate:ondemand'
 WHEN line_item_product_code = 'AWSLambda' AND regexp_like(line_item_usage_type, 'Lambda-GB-Second$') THEN 'lambda:x86'
 WHEN line_item_product_code = 'AWSLambda' AND line_item_usage_type LIKE '%GB-Second-ARM%' THEN 'lambda:arm'
 WHEN line_item_product_code = 'AWSLambda' THEN 'lambda:other'
 ELSE NULL END"""


def _f(value):
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _usd(value):
    return None if value is None else round(float(value), 2)


def resource_key(value):
    value = value or ""
    match = re.search(r":(?:instance|volume|natgateway|elastic-ip)/([\w-]+)$", value)
    if match:
        return match[1]
    return value


def instance_family_suffix(instance_type):
    """The letters after the generation digit ('m7gd.large' -> 'gd'); None when the text is not an EC2 instance type."""
    match = re.search(r"\b([a-z]+)(\d+)([a-z-]*)\.(?:nano|micro|small|medium|large|metal|\d*xlarge)", (instance_type or "").lower())
    return match[3] if match else None


def risk_from(restart, rollback, action=""):
    if rollback == "false" or action in ("Delete", "Stop"):
        return "high"
    if restart == "true":
        return "medium"
    return "low"


class Report:
    def __init__(self, backend, *, commitments=None, prices=None, today=None, rules=None):
        self.b, self.commitments_client, self.prices = backend, commitments, prices
        self.today = today or date.fromisoformat(backend.scope.reference_date)
        self.names = dict(backend.scope.account_names)
        from . import environment_facts
        self.environment = environment_facts.of(backend)  # what an administrator stated in Memory; a guess from the name only where nothing is stated
        self.catalogue = rules or Rules.bundled()
        self.notes = list(self.catalogue.notes)
        self.family_components = {}

    # ------------------------------------------------------------------ evidence
    def window(self):
        coverage = self.b.coverage((self.today - timedelta(days=WINDOW_DAYS + 10)).isoformat(), self.today.isoformat())
        days = [p["data_through"] for p in coverage["periods"] if p.get("data_through")]
        if not days:
            return None
        through = min(date.fromisoformat(max(days)), self.today - timedelta(days=1))
        return {"start": through - timedelta(days=WINDOW_DAYS - 1), "end": through + timedelta(days=1), "through": through}

    def _cur_where(self, window):
        from .model import CostQuery
        q = CostQuery.from_dict({"start": window["start"].isoformat(), "end": window["end"].isoformat(), "group_by": None})
        return self.b._where(q)

    def inventory(self, window):
        where, params = self._cur_where(window)
        t = self.b._table("cur")
        sql = (f"SELECT {SERVICE_SQL} AS service, max(line_item_product_code) AS product, max(product['product_name']) AS product_name, "
               f"CAST(round(sum(line_item_unblended_cost), 2) AS VARCHAR) AS cost, "
               # Snapshots are billed per snapshot but no rule evaluates them; they are not counted as resources.
               f"count(DISTINCT CASE WHEN line_item_resource_id NOT LIKE '%snap%' AND line_item_usage_type NOT LIKE '%Snapshot%' "
               f"THEN nullif(line_item_resource_id, '') END) AS resources, "
               f"count(DISTINCT line_item_usage_account_id) AS accounts FROM {t} WHERE {where} "
               f"AND line_item_line_item_type IN ('Usage', 'SavingsPlanCoveredUsage', 'DiscountedUsage') GROUP BY 1 "
               f"HAVING sum(line_item_unblended_cost) >= 0.005 ORDER BY sum(line_item_unblended_cost) DESC LIMIT 200")
        rows, _ = self.b._execute("cur", sql, params)
        return {r["service"]: {"key": r["service"], "label": LABELS.get(r["service"]) or r["product_name"] or r["product"],
                               "monthly_cost_usd": _usd(r["cost"]), "resources_total": int(r["resources"]),
                               "accounts": int(r["accounts"])} for r in rows}

    def families(self, window):
        """Per-resource CUR facts for the CostLens rules (last 30 days, ELB activity over the last 14 days)."""
        where, params = self._cur_where(window)
        t = self.b._table("cur")
        recent = (window["end"] - timedelta(days=self.catalogue.p("elb-no-connections-14-days", "no_traffic_days"))).isoformat()
        resource_sql = ("CASE WHEN line_item_product_code = 'AWSCloudTrail' THEN line_item_usage_account_id "
                        "ELSE coalesce(nullif(line_item_resource_id, ''), line_item_usage_account_id || ':' || coalesce(product_region_code, '')) END")
        sql = (f"WITH f AS (SELECT {FAMILY_SQL} AS fam, line_item_usage_account_id AS account_id, product_region_code AS region, "
               f"{resource_sql} AS resource, "
               f"line_item_unblended_cost AS cost, line_item_usage_amount AS usage, {self.b._day()} AS day "
               f"FROM {self.b._table('cur')} WHERE {where} AND line_item_line_item_type IN ('Usage', 'SavingsPlanCoveredUsage', 'DiscountedUsage')), "
               f"g AS (SELECT fam, account_id, max(region) AS region, resource, sum(cost) AS cost_sum, sum(usage) AS usage_sum, "
               f"sum(CASE WHEN day >= {_literal(recent)} THEN usage ELSE 0 END) AS recent_usage_sum, "
               f"sum(CASE WHEN day >= {_literal(recent)} THEN cost ELSE 0 END) AS recent_cost_sum, count(DISTINCT day) AS days "
               f"FROM f WHERE fam IS NOT NULL AND fam NOT IN ('fargate:ondemand', 'fargate:spot', 'eip:inuse', 'rds:other', 'efs:other', 'fsx:other', 'cloudtrail:other') "
               f"GROUP BY fam, account_id, resource "
               f"HAVING NOT (fam IN ('lambda:x86', 'lambda:arm', 'lambda:other') AND sum(cost) < {float(self.catalogue.p('lambda-graviton-arm64', 'min_x86_cost_usd_30d'))!r})), "
               f"r AS (SELECT *, row_number() OVER (PARTITION BY fam ORDER BY cost_sum DESC, resource) AS rn FROM g) "
               f"SELECT fam, account_id, region, resource, CAST(cost_sum AS VARCHAR) AS cost_usd, CAST(usage_sum AS VARCHAR) AS usage_total, "
               f"CAST(recent_usage_sum AS VARCHAR) AS recent_usage, CAST(recent_cost_sum AS VARCHAR) AS recent_cost, days, "
               f"CAST(rn AS VARCHAR) AS rank FROM r WHERE rn <= {PER_FAMILY_LIMIT} ORDER BY fam, rn LIMIT {self.b.scope.max_rows}")
        rows, _ = self.b._execute("cur", sql, params)
        capped = sorted({r["fam"] for r in rows if int(r["rank"]) == PER_FAMILY_LIMIT})
        if capped or len(rows) >= self.b.scope.max_rows:
            self.notes.append("Some CostLens rule families list only their largest resources: " + ", ".join(capped or ["(row limit)"]))
        # Same resource definition as inventory() (real IDs, no snapshots), so evaluated never exceeds the total.
        counts_sql = (f"WITH f AS (SELECT {FAMILY_SQL} AS fam, line_item_usage_account_id AS account_id, "
                      f"CASE WHEN line_item_resource_id NOT LIKE '%snap%' AND line_item_usage_type NOT LIKE '%Snapshot%' "
                      f"THEN nullif(line_item_resource_id, '') END AS resource, "
                      f"line_item_unblended_cost AS cost FROM {t} WHERE {where} "
                      f"AND line_item_line_item_type IN ('Usage', 'SavingsPlanCoveredUsage', 'DiscountedUsage')) "
                      f"SELECT split_part(fam, ':', 1) AS family, count(DISTINCT resource) AS resources, count(DISTINCT account_id) AS accounts, "
                      f"CAST(sum(CASE WHEN fam = 'fargate:ondemand' THEN cost END) AS VARCHAR) AS fargate_od, "
                      f"CAST(sum(CASE WHEN fam = 'fargate:spot' THEN cost END) AS VARCHAR) AS fargate_spot "
                      f"FROM f WHERE fam IS NOT NULL GROUP BY 1 LIMIT 100")
        counts, _ = self.b._execute("cur", counts_sql, params)
        fargate_sql = (f"WITH f AS (SELECT {FAMILY_SQL} AS fam, line_item_usage_account_id AS account_id, product_region_code AS region, "
                       f"line_item_unblended_cost AS cost, line_item_resource_id AS resource FROM {t} WHERE {where} "
                       f"AND line_item_product_code = 'AmazonECS') SELECT account_id, region, "
                       f"CAST(sum(CASE WHEN fam = 'fargate:ondemand' THEN cost ELSE 0 END) AS VARCHAR) AS od, "
                       f"CAST(sum(CASE WHEN fam = 'fargate:spot' THEN cost ELSE 0 END) AS VARCHAR) AS spot, "
                       f"count(DISTINCT CASE WHEN fam = 'fargate:ondemand' THEN resource END) AS resources "
                       f"FROM f GROUP BY 1, 2 HAVING sum(CASE WHEN fam LIKE 'fargate:%' THEN cost ELSE 0 END) > 0 LIMIT 200")
        fargate, _ = self.b._execute("cur", fargate_sql, params)
        by = {}
        for r in rows:
            family, sub = r["fam"].split(":")
            entry = by.setdefault(family, {}).setdefault((r["account_id"], r["resource"]), {"account_id": r["account_id"], "region": r["region"],
                                                                                           "resource": r["resource"], "subs": {}})
            entry["subs"][sub] = {"cost": _f(r["cost_usd"]) or 0, "usage": _f(r["usage_total"]) or 0, "recent_usage": _f(r["recent_usage"]) or 0,
                                  "recent_cost": _f(r["recent_cost"]) or 0, "days": int(r["days"])}
        return by, {r["family"]: {"resources": int(r["resources"]), "accounts": int(r["accounts"])} for r in counts}, fargate

    def hub(self):
        t = self.b._table("cost-optimization-hub")
        accounts = ",".join("?" for _ in self.b.scope.accounts)
        sql = (f"SELECT recommendation_id, account_id, region, resource_arn, action_type, current_resource_type, current_resource_summary, "
               f"recommended_resource_summary, recommendation_source, implementation_effort, CAST(restart_needed AS VARCHAR) AS restart_needed, "
               f"CAST(rollback_possible AS VARCHAR) AS rollback_possible, CAST(estimated_monthly_savings_after_discount AS VARCHAR) AS savings, "
               f"CAST(estimated_savings_percentage_after_discount AS VARCHAR) AS savings_pct, "
               f"CAST(estimated_monthly_cost_before_discount AS VARCHAR) AS current_cost, CAST(recommendation_lookback_period_in_days AS VARCHAR) AS lookback, "
               f"last_refresh_timestamp, \"date\" AS snapshot_date FROM {t} WHERE \"date\" = (SELECT max(\"date\") FROM {t}) "
               f"AND account_id IN ({accounts}) AND action_type NOT IN ('PurchaseReservedInstances', 'PurchaseSavingsPlans') "
               f"ORDER BY estimated_monthly_savings_after_discount DESC NULLS LAST LIMIT {self.b.scope.max_rows}")
        rows, _ = self.b._execute("cost-optimization-hub", sql, list(map(_literal, self.b.scope.accounts)))
        count_sql = (f"SELECT count(*) AS n, CAST(sum(estimated_monthly_savings_after_discount) AS VARCHAR) AS s, max(\"date\") AS d "
                     f"FROM {t} WHERE \"date\" = (SELECT max(\"date\") FROM {t}) AND action_type IN ('PurchaseReservedInstances', 'PurchaseSavingsPlans')")
        commitments, _ = self.b._execute("cost-optimization-hub", count_sql, [])
        return rows, commitments[0] if commitments else {}

    def compute_optimizer(self):
        result = self.b._compute_optimizer(self.b.scope.accounts, self.b.scope.max_rows)
        return result[0] if result else []

    def service_facts(self, window):
        """Facts for the hand-written service checks: gp2 volumes, old snapshots, Aurora I/O share, x86 Fargate."""
        where, params = self._cur_where(window)
        t = self.b._table("cur")
        base = f"FROM {t} WHERE {where} AND line_item_line_item_type IN ('Usage', 'SavingsPlanCoveredUsage', 'DiscountedUsage')"
        out = {}
        groups = f"line_item_usage_account_id AS account_id, product_region_code AS region"
        out["aurora"], _ = self.b._execute("cur", f"SELECT {groups}, CAST(sum(line_item_unblended_cost) AS VARCHAR) AS total_usd, "
                                                  f"CAST(sum(CASE WHEN line_item_usage_type LIKE '%StorageIOUsage%' THEN line_item_unblended_cost ELSE 0 END) AS VARCHAR) AS io_usd "
                                                  f"{base} AND line_item_product_code = 'AmazonRDS' AND line_item_usage_type LIKE '%Aurora%' GROUP BY 1, 2 LIMIT 500", params)
        out["fargate"], _ = self.b._execute("cur", f"SELECT {groups}, CAST(sum(line_item_unblended_cost) AS VARCHAR) AS x86_usd "
                                                   f"{base} AND line_item_product_code = 'AmazonECS' AND regexp_like(line_item_usage_type, 'Fargate-(vCPU|GB)-Hours') "
                                                   f"GROUP BY 1, 2 LIMIT 500", params)
        return out

    def cloudwatch(self, window):
        """Hourly CUR signals for the CloudWatch cost rules (last 35 days)."""
        from . import cloudwatch_rules as cw
        if not any(self.catalogue.on(rule_id) for rule_id in cw.RULES):
            return []
        through = window["through"]
        where, params = self._cur_where({"start": through - timedelta(days=1), "end": window["end"], "through": through})
        last, _ = self.b._execute("cur", f"SELECT CAST(max(line_item_usage_start_date) AS VARCHAR) AS ts FROM {self.b._table('cur')} WHERE {where} "
                                          f"AND line_item_product_code = 'AmazonCloudWatch'", params)
        last_ts = (last[0]["ts"] or "") if last else ""
        # The last CUR day is often partial; the 7-day comparisons use complete days only.
        if last_ts[:10] == through.isoformat() and last_ts[11:13] != "23":
            through -= timedelta(days=1)
        self.cloudwatch_through = through
        where, params = self._cur_where({"start": through - timedelta(days=cw.LOOKBACK_DAYS - 1), "end": through + timedelta(days=1), "through": through})
        nonprod = self._non_production_accounts(cw.NON_PROD_WORDS)
        spike = self.catalogue.p("cloudwatch-log-ingestion-hourly-spike", "min_excess_gb") if self.catalogue.on("cloudwatch-log-ingestion-hourly-spike") else 5
        sql = cw.build_sql(self.b._table("cur"), where, through, nonprod, _literal, self.b.scope.max_rows, spike)
        rows, _ = self.b._execute("cur", sql, params)
        if len(rows) >= self.b.scope.max_rows:
            self.notes.append("CloudWatch rules list only the largest items (row limit).")
        return rows

    def _complete_through(self, window, product_sql):
        """The last CUR day is often partial; growth comparisons use complete days only."""
        through = window["through"]
        where, params = self._cur_where({"start": through - timedelta(days=1), "end": window["end"], "through": through})
        last, _ = self.b._execute("cur", f"SELECT CAST(max(line_item_usage_start_date) AS VARCHAR) AS ts FROM {self.b._table('cur')} WHERE {where} "
                                          f"AND {product_sql}", params)
        last_ts = (last[0]["ts"] or "") if last else ""
        if last_ts[:10] == through.isoformat() and last_ts[11:13] != "23":
            through -= timedelta(days=1)
        return through

    def network_firewall(self, window):
        from . import network_firewall_rules as nf
        if not any(self.catalogue.on(rid) for rid in nf.RULES):
            return None
        through = self._complete_through(window, nf.PRODUCT_SQL)
        where, params = self._cur_where({"start": through - timedelta(days=13), "end": through + timedelta(days=1), "through": through})
        limit = self.b.scope.max_rows
        sql = nf.build_sql(self.b._table("cur"), where, through, _literal, limit)
        rows, _ = self.b._execute("cur", sql, params)
        if len(rows) >= limit:
            self.notes.append("Network Firewall rules were not evaluated: CUR billing labels exceeded the query row limit.")
            return None
        return {"through": through, "rows": rows}

    def network_firewall_recs(self, data, add):
        from . import network_firewall_rules as nf
        findings = nf.evaluate(data["rows"], self.catalogue.p, self.catalogue.on)
        for finding in findings:
            rid = finding["rule_id"]
            account, region = finding["account_id"], finding["region"]
            add(rid, nf.SERVICE, kind=finding["kind"], account_id=account, region=region,
                resource_id=f"{account}:{region}:{rid}", resource_type="Network Firewall (account and Region)",
                classification=finding["classification"], automatic_remediation=False,
                action="Review billing evidence with network and security owners", title=nf.RULES[rid]["title"],
                evidence_source=[f"Hourly CUR 2.0, complete days through {data['through']}"],
                logic=finding["logic"], monthly_savings_usd=None, savings_note=CHECKS[rid]["savings"],
                current_monthly_cost_usd=_usd(finding["projected"]), confidence="medium",
                confidence_reason="Billing signal only; firewall configuration and traffic paths are not validated.",
                risk="medium", effort="Unknown", last_evaluated=str(data["through"]))
        return {(r["account_id"], r["region"]) for r in data["rows"]}

    def rds(self, window):
        """Evidence for the customer-defined RDS and Aurora rules: resource components, hourly spikes, reservations, history, Compute Optimizer."""
        from . import rds_rules as rr
        if not any(self.catalogue.on(rid) for rid in rr.RULES):
            return None
        through = self._complete_through(window, rr.PRODUCT_SQL)
        where, params = self._cur_where({"start": through - timedelta(days=rr.LOOKBACK_DAYS - 1), "end": through + timedelta(days=1), "through": through})
        t, limit, p = self.b._table("cur"), self.b.scope.max_rows, self.catalogue.p
        try:
            tags = (self.b._describe("cur")[0].get("resource_tags") or "").startswith("map")
        except Exception:  # noqa: BLE001 - without a schema the tag rules are reported as not evaluated
            tags = False
        accounts_sql = ",".join(_literal(a) for a in self.b.scope.accounts)
        history_from = (through.replace(day=1) - timedelta(days=31 * rr.HISTORY_MONTHS)).isoformat()[:7]
        jobs = {"resources": ("cur", rr.resources_sql(t, where, through, _literal, limit, p, tags), params),
                "hourly": ("cur", rr.hourly_sql(t, where, through, _literal, limit, p, tags), params),
                "reservations": ("cur", rr.reservations_sql(t, where, through, _literal, limit), params),
                "history": ("cur", rr.history_sql(t, through, history_from, accounts_sql, _literal, limit), [])}
        registered = "compute-optimizer-rds" in self.b.scope.tables
        if registered:
            jobs["co"] = ("compute-optimizer-rds", rr.co_sql(self.b._table("compute-optimizer-rds"), accounts_sql, limit), [])
        out = {"through": through, "co_registered": registered, "tags": tags}
        with ThreadPoolExecutor(max_workers=5) as pool:
            # A query can embed the CUR filter more than once; each copy needs its own placeholder values.
            futures = {name: pool.submit(self.b._execute, source, sql, prm * max(1, sql.count(where)) if prm else prm)
                       for name, (source, sql, prm) in jobs.items()}
            for name, future in futures.items():
                try:
                    out[name] = future.result()[0]
                except Exception as exc:  # noqa: BLE001 - one missing query must not hide the other RDS evidence
                    if name == "resources":
                        self.notes.append(f"RDS rules not evaluated: billing query failed ({type(exc).__name__}).")
                        return None
                    out[name] = []
                    if name == "co":
                        out["co_error"] = type(exc).__name__
                    self.notes.append(f"RDS {name} evidence unavailable ({type(exc).__name__}); rules that need it report nothing.")
                    continue
                if len(out[name]) >= limit:
                    self.notes.append(f"RDS {name} evidence lists only the largest {limit} rows (row limit).")
        return out

    def rds_recs(self, data, add):
        from . import rds_rules as rr
        findings, notes = rr.evaluate(data, self.catalogue.p, self.catalogue.on, self.names)
        self.notes.extend(notes)
        period = f"Hourly CUR 2.0, {rr.LOOKBACK_DAYS} complete days through {data['through']}"
        for f in findings:
            rid = f["rule_id"]
            evidence = ([period] if "cur" in f["evidence"] else []) + (
                ["Compute Optimizer RDS export (latest per account and Region)"] if "co" in f["evidence"] else [])
            logic = f["logic"] + (f" Modelled scenario savings: ${f['modeled']:,.2f} per month (not counted)." if f["modeled"] is not None else "")
            add(rid, "rds", kind=f["kind"], account_id=f["account_id"], region=f["region"], resource_id=f["key"], resource_arn=f["resource_arn"],
                resource_type=f["resource_type"], classification=f["classification"], automatic_remediation=False, action=f["action"],
                title=f["title"], evidence_source=evidence, logic=logic, monthly_savings_usd=_usd(f["savings"]),
                savings_note=f["savings_note"] or CHECKS[rid]["savings"], modeled_monthly_savings_usd=_usd(f["modeled"]),
                current_monthly_cost_usd=_usd(f["projected"]), current=f["current"], recommended=f["recommended"],
                confidence=f["confidence"], confidence_reason=("Compute Optimizer recommendation joined with CUR" if f["confidence"] == "high"
                                                               else "Billing or export evidence only; configuration is not validated"),
                risk="medium", effort="Unknown", last_evaluated=str(data["through"]))
        return {r["resource"] for r in data.get("resources") or [] if rr.kind_of(r["resource"]) not in ("snapshots", "none", "log-group")}

    def ec2_other(self, window):
        """Evidence for the EC2-Other rules: engine signal groups plus the dedicated volume, Compute Optimizer, snapshot and NAT queries."""
        from . import ec2_other_rules as eo
        from . import signal_engine as engine
        if not any(self.catalogue.on(rule_id) for rule_id in eo.RULES):
            return None
        through = self._complete_through(window, eo.QUERY_SCOPE_SQL)
        where, params = self._cur_where({"start": through - timedelta(days=engine.LOOKBACK_DAYS - 1), "end": through + timedelta(days=1), "through": through})
        t, max_rows = self.b._table("cur"), self.b.scope.max_rows
        nonprod = self._non_production_accounts(eo.NON_PROD_WORDS)
        accounts_sql = ",".join(_literal(a) for a in self.b.scope.accounts)
        jobs = {}
        for group in ("general", "volumes", "snapshots", "ipv4", "network"):
            if any(self.catalogue.on(rid) for rid in eo.engine_rules(group)):
                jobs["engine:" + group] = ("cur", eo.build_sql(group, t, where, through, nonprod, _literal, max_rows, None), params)
        jobs["volumes"] = ("cur", eo.volumes_sql(t, where, through, max_rows), params)
        jobs["nat_targets"] = ("cur", eo.nat_targets_sql(t, where, through, _literal), params)
        month_where, month_params = self._cur_where(window)  # the same 30 days as inventory(), so that the parts add up to the service
        jobs["components"] = ("cur", eo.components_sql(t, month_where, window["through"], _literal), month_params)
        history = (through.replace(day=1) - timedelta(days=366)).isoformat()[:7]
        jobs["snapshots"] = ("cur", eo.snapshots_sql(t, where, through, history, accounts_sql, _literal), params)
        for kind in ("ebs", "idle"):
            source = f"compute-optimizer-{kind}"
            if source in self.b.scope.tables:
                sql = (eo.co_ebs_sql if kind == "ebs" else eo.co_idle_sql)(self.b._table(source), accounts_sql)
                jobs["co_" + kind] = (source, sql, [])
        out = {"through": through, "engine": {}, "missing": []}
        with ThreadPoolExecutor(max_workers=4) as pool:
            # A query can embed the CUR filter more than once; each copy needs its own placeholder values.
            futures = {name: pool.submit(self.b._execute, source, sql, p * max(1, sql.count(where)) if p else p)
                       for name, (source, sql, p) in jobs.items()}
            for name, future in futures.items():
                try:
                    rows = future.result()[0]
                except Exception as exc:  # noqa: BLE001 - one query must not hide the other EC2-Other evidence
                    out["missing"].append(f"{name} ({type(exc).__name__})")
                    continue
                if len(rows) >= max_rows:
                    self.notes.append(f"EC2-Other {name.split(':')[-1]} rules list only the largest items (row limit).")
                if name.startswith("engine:"):
                    out["engine"][name[7:]] = rows
                else:
                    out[name] = rows
        for kind in ("co_ebs", "co_idle"):
            if kind not in out:
                out["missing"].append(f"{kind} (Compute Optimizer export not registered)")
        return out

    def ec2_other_recs(self, data, window, add):
        """EC2-Other findings, each tagged with its component (EBS volumes, snapshots, public IPv4, NAT, data transfer, CPU credits)."""
        from . import ec2_other_rules as eo
        from . import signal_engine as engine
        from . import ec2_other_plain as plain
        on, p = self.catalogue.on, self.catalogue.p
        explain = lambda rid: plain.plain(rid, lambda name: p(rid, name))
        through = data["through"]
        period = f"CUR 2.0 hourly, {engine.LOOKBACK_DAYS} complete days to {through}"
        co = {eo._vol_id(r["arn"]): r for r in data.get("co_ebs", [])}

        def non_prod(rule_id, account):
            return self._non_production(account, eo.NON_PROD_WORDS)

        def co_filter(rule_id, row, refs):
            mode = eo.RULES[rule_id].get("co_filter")
            r = co.get(eo._vol_id(row.get("k") or ""))
            if mode == "no_recommendation":
                # Compute Optimizer already recommends a change for this volume: its rule reports the volume instead.
                return not (r and (r.get("finding") or "").lower().replace(" ", "") == "notoptimized")
            if mode == "no_safe_migration":
                return not (r and (r.get("opt_type") or "") and (r.get("opt_type") or "").lower() != (r.get("cur_type") or "").lower()
                            and eo._n(r.get("risk")) <= p(rule_id, "max_performance_risk"))
            return True

        units = set()
        for group, rows in data.get("engine", {}).items():
            rules = {rid: spec for rid, spec in eo.engine_rules(group).items() if on(rid)}
            enabled = [r for r in rows if r["rule"] in rules]
            units.update((r["account_id"], r["region"]) for r in enabled)
            for f in engine.evaluate(rules, enabled, p, non_prod, extra=co_filter):
                rid, spec = f["rule_id"], eo.RULES[f["rule_id"]]
                key = f["key"] if f["key"] and f["key"] != engine.NONE_KEY else ""
                savings = f["cost28"] * 30 / 28 if spec.get("savings") == "cost30" else None
                add(rid, "ec2_other", account_id=f["account_id"], region=f["region"],
                    resource_id=key or f"{f['account_id']}:{f['region']}:{rid}" + (f":{f['group']}" if f["group"] else ""),
                    resource_type=eo.LABEL[spec["component"]] + ("" if key else " (account and Region)"), component=eo.LABEL[spec["component"]],
                    action=f["action"] or "Investigate the usage behind this cost", title=f["title"] + (f": {key.rsplit('/', 1)[-1]}" if key and spec.get("level") == "resource" else (f" ({key})" if key else "")),
                    evidence_source=[period], logic="Flagged because: " + "; ".join(plain.plain_conditions(f["met"])) + ". What was measured: "
                    + "; ".join(f["facts"]).replace("projected", "at the current rate") + ".", plain=explain(rid),
                    technical_test="Met: " + "; ".join(f["met"]) + ".",
                    monthly_savings_usd=_usd(savings), savings_note=CHECKS[rid]["savings"], current_monthly_cost_usd=_usd(f["projected"]),
                    confidence="medium", confidence_reason="Measured from hourly billing; the cause needs a look at the configuration",
                    risk="low", effort="Low", last_evaluated=str(through))
        engine_rows = [r for rows in data.get("engine", {}).values() for r in rows]
        custom = eo.engine_custom([], engine_rows, p, on) + eo.custom_findings(p, {**data, "on": on}, through)
        for f in custom:
            rid = f["rule_id"]
            co_rule = (eo.RULES[rid].get("custom") or "").startswith("co_")
            evidence = [period] + (["Compute Optimizer EBS / idle export (latest per account and Region)"] if co_rule else []) \
                + (["CUR billing history (13 months)"] if rid.startswith("ebs-") and "snapshot" in rid else [])
            add(rid, "ec2_other", kind=f.get("kind", "resource"), account_id=f["account_id"], region=f["region"], resource_id=f["key"],
                resource_type=eo.LABEL[f["component"]], component=eo.LABEL[f["component"]], action=eo.RULES[rid].get("action") or eo.RULES[rid]["title"],
                title=f["title"], evidence_source=evidence, logic=f["logic"], plain=explain(rid), monthly_savings_usd=_usd(f["savings"]), savings_note=f["savings_note"],
                current=f.get("current"), recommended=f.get("recommended"),
                confidence="high" if co_rule and f["savings"] is not None else "medium",
                confidence_reason="Compute Optimizer recommendation joined with CUR cost" if co_rule else "Measured from billing data",
                risk="medium" if rid == "ebs-delete-unattached-volumes" else "low", effort="Low", last_evaluated=str(through))
        if data.get("missing"):
            self.notes.append("EC2-Other evidence missing: " + ", ".join(data["missing"]) + ".")
        self.family_components["ec2_other"] = self._components(data.get("components", []))
        return units, len(data.get("volumes", []))

    @staticmethod
    def _components(rows):
        from . import ec2_other_rules as eo
        totals = {}
        for r in rows:
            totals[r["component"]] = totals.get(r["component"], 0.0) + (_f(r["cost30"]) or 0)
        order = [k for k, *_ in eo.COMPONENTS] + ["other"]
        return [{"key": k, "label": eo.LABEL[k], "monthly_cost_usd": round(totals[k], 2)} for k in order if totals.get(k)]

    def vpc(self, window):
        """Evidence for the VPC/networking rules: engine signal groups plus the component, Direct Connect, new-usage-type and tag queries."""
        from . import vpc_rules as vr
        from . import signal_engine as engine
        if not any(self.catalogue.on(rule_id) for rule_id in vr.RULES):
            return None
        through = self._complete_through(window, vr.QUERY_SCOPE_SQL)
        where, params = self._cur_where({"start": through - timedelta(days=engine.LOOKBACK_DAYS - 1), "end": through + timedelta(days=1), "through": through})
        t, max_rows = self.b._table("cur"), self.b.scope.max_rows
        nonprod = self._non_production_accounts(vr.NON_PROD_WORDS)
        jobs = {}
        for group in vr.GROUPS:
            if any(self.catalogue.on(rid) for rid in vr.engine_rules(group) if rid in vr.RULES):
                jobs["engine:" + group] = (vr.build_sql(group, t, where, through, nonprod, _literal, max_rows), where, params)
        jobs["components"] = (vr.components_sql(t, where, through, _literal), where, params)
        jobs["dx"] = (vr.dx_sql(t, where, through, _literal), where, params)
        jobs["allocation"] = (vr.allocation_sql(t, where, through, _literal), where, params)
        if self.catalogue.on("vpc-networking-new-usage-type"):
            days = int(self.catalogue.p("vpc-networking-new-usage-type", "history_days")) + 7
            hw, hp = self._cur_where({"start": through - timedelta(days=days - 1), "end": through + timedelta(days=1), "through": through})
            jobs["new_types"] = (vr.new_types_sql(t, hw, through, _literal), hw, hp)
        out = {"through": through, "engine": {}, "missing": []}
        with ThreadPoolExecutor(max_workers=4) as pool:
            futures = {name: pool.submit(self.b._execute, "cur", sql, p * max(1, sql.count(w))) for name, (sql, w, p) in jobs.items()}
            for name, future in futures.items():
                try:
                    rows = future.result()[0]
                except Exception as exc:  # noqa: BLE001 - one query must not hide the other networking evidence
                    out["missing"].append(f"{name} ({type(exc).__name__})")
                    continue
                if len(rows) >= max_rows:
                    self.notes.append(f"VPC/networking {name.split(':')[-1]} rules list only the largest items (row limit).")
                if name.startswith("engine:"):
                    out["engine"][name[7:]] = rows
                else:
                    out[name] = rows
        return out

    def vpc_recs(self, data, window, add):
        """VPC/networking findings, each tagged with its component and, where the rule defines one, its evidence classification."""
        from . import vpc_rules as vr
        from . import vpc_plain
        from . import signal_engine as engine
        from .ec2_other_plain import plain_conditions
        on, p = self.catalogue.on, self.catalogue.p
        explain = lambda rid: vpc_plain.plain(rid, lambda name: p(rid, name))
        through = data["through"]
        period = f"CUR 2.0 hourly, {engine.LOOKBACK_DAYS} complete days to {through}"

        def non_prod(rule_id, account):
            return self._non_production(account, vr.NON_PROD_WORDS)

        def classify(spec, f):
            c = spec.get("classification")
            if c == "dynamic_bytes":
                return "POSSIBLY_UNUSED" if "pair" in f["refs"] else "PARTIAL_EVIDENCE"
            if c == "dynamic_pair":
                return "INVESTIGATE" if "pair" in f["refs"] else "PARTIAL_EVIDENCE"
            return c

        units = set()
        for group, rows in data.get("engine", {}).items():
            rules = {rid: spec for rid, spec in vr.engine_rules(group).items() if rid in vr.RULES and on(rid) and not spec.get("custom")}
            units.update((r["account_id"], r["region"]) for r in rows if r["rule"] in vr.RULES)
            for f in engine.evaluate(rules, [r for r in rows if r["rule"] in rules], p, non_prod):
                rid, spec = f["rule_id"], vr.RULES[f["rule_id"]]
                key = f["key"] if f["key"] and f["key"] != engine.NONE_KEY else ""
                group_label = vr.GROUP_LABEL.get(f["group"], f["group"]) if f["group"] else None
                title = spec["title"] + (f" ({group_label})" if group_label else "") + \
                    (f": {key.rsplit('/', 1)[-1]}" if key and spec["level"] == "resource" else (f" ({key})" if key else ""))
                add(rid, "vpc", kind="governance" if spec.get("category") == "governance" else "resource",
                    account_id=f["account_id"], region=f["region"],
                    resource_id=key or f"{f['account_id']}:{f['region']}:{rid}" + (f":{f['group']}" if f["group"] else ""),
                    resource_type=vr.LABEL[spec["component"]] + ("" if key else " (account and Region)"), component=vr.LABEL[spec["component"]],
                    classification=classify(spec, f), action=spec.get("action") or "Investigate the usage behind this cost", title=title,
                    evidence_source=[period], logic="Flagged because: " + "; ".join(plain_conditions(f["met"])) + ". What was measured: "
                    + "; ".join(f["facts"]).replace("projected", "at the current rate") + ".", plain=explain(rid),
                    technical_test="Met: " + "; ".join(f["met"]) + ".", monthly_savings_usd=None, savings_note=CHECKS[rid]["savings"],
                    current_monthly_cost_usd=_usd(f["projected"]), confidence="medium",
                    confidence_reason="Measured from hourly billing; the cause needs a look at the configuration",
                    risk="low", effort="Low", last_evaluated=str(through))
        engine_rows = [r for rows in data.get("engine", {}).values() for r in rows]
        for f in vr.custom_findings(p, data, through, engine_rows, on):
            rid = f["rule_id"]
            add(rid, "vpc", kind=f["kind"], account_id=f["account_id"], region=f["region"], resource_id=f["key"],
                resource_type=vr.LABEL[f["component"]], component=vr.LABEL[f["component"]], classification=f.get("classification"),
                action=vr.RULES[rid].get("action") or vr.RULES[rid]["title"], title=f["title"],
                evidence_source=[period] + (["CUR resource tags"] if rid == "vpc-shared-network-cost-allocation-gap" else []),
                logic=f["logic"], plain=explain(rid), monthly_savings_usd=_usd(f["savings"]), savings_note=f["savings_note"],
                current_monthly_cost_usd=_usd(f.get("current")), confidence="medium", confidence_reason="Measured from billing data",
                risk="low", effort="Low", last_evaluated=str(through))
        if data.get("missing"):
            self.notes.append("VPC/networking evidence missing: " + ", ".join(data["missing"]) + ".")
        self.family_components["vpc"] = vr.components(data.get("components", []))
        return units

    def cloudwatch_recs(self, rows, window, add):
        from . import cloudwatch_rules as cw
        p = self.catalogue.p

        def non_prod(rule_id, account):
            if "non_prod_account_words" in CHECKS[rule_id]["parameters"]:
                return self._non_prod(account, rule_id)
            return self._non_production(account, cw.NON_PROD_WORDS)

        enabled = [r for r in rows if self.catalogue.on(r["rule"])]
        evaluated = {(r["account_id"], r["region"]) for r in enabled}
        for f in cw.evaluate(enabled, p, non_prod):
            rid = f["rule_id"]
            add(rid, "cloudwatch", account_id=f["account_id"], region=f["region"],
                resource_id=f"{f['account_id']}:{f['region']}:{rid.removeprefix('cloudwatch-')}" + (f":{f['group']}" if f["group"] else ""),
                resource_type="CloudWatch usage (account and Region)", action=f["action"] or "Review the usage behind this cost",
                title=f["title"], evidence_source=[f"CUR 2.0 hourly, {cw.LOOKBACK_DAYS} complete days to {getattr(self, 'cloudwatch_through', window['through'])}"],
                logic="Met: " + "; ".join(f["met"]) + ". " + "; ".join(f["facts"]) + ".",
                monthly_savings_usd=None, savings_note=CHECKS[rid]["savings"], current_monthly_cost_usd=_usd(f["projected"]),
                confidence="medium", confidence_reason="Measured from hourly billing; the cause needs a look at the configuration",
                risk="high" if f["priority"] == "high" else "low", effort="Low", last_evaluated=str(window["through"]))
        return evaluated

    def ec2_instances(self, window):
        """Per-instance EC2 facts from hourly CUR: running hours (total and recent), on-demand cost, processor, tags."""
        where, params = self._cur_where(window)
        recent = (window["end"] - timedelta(days=int(self.catalogue.p("ec2-terminate-stopped-instances", "min_days_not_running")))).isoformat()
        sql = (f"WITH f AS (SELECT line_item_usage_account_id AS account_id, product_region_code AS region, line_item_resource_id AS instance, "
               f"line_item_usage_type AS ut, line_item_line_item_type AS lt, line_item_usage_start_date AS hour_start, "
               f"line_item_unblended_cost AS cost, line_item_usage_amount AS usage, product['physical_processor'] AS processor, "
               f"product['instance_type'] AS instance_type, cardinality(resource_tags) AS tag_count, {self.b._day()} AS day "
               f"FROM {self.b._table('cur')} WHERE {where} AND line_item_product_code = 'AmazonEC2' AND line_item_resource_id LIKE 'i-%' "
               f"AND line_item_line_item_type IN ('Usage', 'SavingsPlanCoveredUsage', 'DiscountedUsage') "
               f"AND regexp_like(line_item_usage_type, '(BoxUsage|SpotUsage|DedicatedUsage|HostUsage)')) "
               f"SELECT account_id, max(region) AS region, instance, max(instance_type) AS instance_type, max(processor) AS processor, "
               f"CAST(count(DISTINCT date_trunc('hour', hour_start)) AS VARCHAR) AS hours, "
               f"CAST(count(DISTINCT CASE WHEN day >= {_literal(recent)} THEN date_trunc('hour', hour_start) END) AS VARCHAR) AS recent_hours, "
               f"CAST(sum(cost) AS VARCHAR) AS cost_usd, "
               f"CAST(sum(CASE WHEN lt = 'Usage' AND ut NOT LIKE '%SpotUsage%' THEN cost ELSE 0 END) AS VARCHAR) AS on_demand_usd, "
               f"CAST(sum(CASE WHEN ut LIKE '%SpotUsage%' THEN usage ELSE 0 END) AS VARCHAR) AS spot_hours, "
               f"CAST(max(tag_count) AS VARCHAR) AS tags, max(day) AS last_day "
               f"FROM f GROUP BY account_id, instance LIMIT {self.b.scope.max_rows}")
        rows, _ = self.b._execute("cur", sql, params)
        if len(rows) >= self.b.scope.max_rows:
            self.notes.append("EC2 instance checks list only the first instances (row limit).")
        hours, _ = self.b._execute("cur", f"SELECT CAST(count(DISTINCT date_trunc('hour', line_item_usage_start_date)) AS VARCHAR) AS n "
                                           f"FROM {self.b._table('cur')} WHERE {where}", params)
        return rows, int(hours[0]["n"]) if hours else 0

    def co_ec2_metrics(self):
        if "compute-optimizer-ec2" not in self.b.scope.tables:
            return []
        table = self.b._table("compute-optimizer-ec2")
        accounts = ",".join("?" for _ in self.b.scope.accounts)
        sql = (f"SELECT accountid AS account_id, instancearn AS arn, instancename AS name, currentinstancetype AS instance_type, "
               f"utilizationmetrics_cpu_maximum AS cpu, utilizationmetrics_memory_maximum AS memory, lookbackperiodindays AS lookback, "
               f"utilizationmetrics_network_in_bytes_per_second_maximum AS net_in, utilizationmetrics_network_out_bytes_per_second_maximum AS net_out, "
               f"instancestate AS state, current_ondemandprice AS hourly, lastrefreshtimestamp_utc AS refreshed "
               f"FROM (SELECT *, \"$path\" AS p, max(\"$path\") OVER (PARTITION BY accountid, regexp_extract(\"$path\", "
               f"'/([a-z]{{2}}(?:-[a-z]+)+-[0-9])-[0-9]{{4}}-', 1)) AS latest FROM {table} "
               f"WHERE regexp_like(accountid, '^[0-9]{{12}}$') AND accountid IN ({accounts})) WHERE p = latest LIMIT {self.b.scope.max_rows}")
        rows, _ = self.b._execute("compute-optimizer-ec2", sql, list(map(_literal, self.b.scope.accounts)))
        return rows

    def storage_lens(self):
        if "storage-lens" not in self.b.scope.tables:
            return [], None
        table = self.b._table("storage-lens")
        accounts = ",".join("?" for _ in self.b.scope.accounts)
        metric = lambda name, alias: (f"sum(CASE WHEN metric_name = {_literal(name)} THEN try_cast(metric_value AS DOUBLE) END) AS {alias}")
        share = float(self.catalogue.p("s3-noncurrent-versions", "min_noncurrent_share_pct")) / 100
        mpu_bytes = float(self.catalogue.p("s3-incomplete-mpu", "min_incomplete_mpu_gib")) * 1024 ** 3
        sql = (f"WITH b AS (SELECT aws_account_number AS account_id, aws_region AS region, bucket_name, max(report_date) AS report_date, "
               f"{metric('StorageBytes', 'storage')}, {metric('NonCurrentVersionStorageBytes', 'noncurrent')}, "
               f"{metric('IncompleteMultipartUploadStorageBytes', 'mpu')} FROM {table} WHERE dt = (SELECT max(dt) FROM {table}) "
               f"AND record_type = 'BUCKET' AND storage_class <> '' AND aws_account_number IN ({accounts}) GROUP BY 1, 2, 3) "
               f"SELECT account_id, region, bucket_name, report_date, CAST(storage AS VARCHAR) AS storage_bytes, CAST(noncurrent AS VARCHAR) AS noncurrent_bytes, "
               f"CAST(mpu AS VARCHAR) AS mpu_bytes FROM b "
               f"WHERE storage > 0 AND (noncurrent / storage > {share!r} OR mpu > {mpu_bytes!r}) ORDER BY b.storage DESC LIMIT 200")
        rows, _ = self.b._execute("storage-lens", sql, list(map(_literal, self.b.scope.accounts)))
        count_sql = (f"SELECT count(DISTINCT bucket_name) AS n, max(report_date) AS d FROM {table} WHERE dt = (SELECT max(dt) FROM {table}) "
                     f"AND record_type = 'BUCKET' AND aws_account_number IN ({accounts})")
        count, _ = self.b._execute("storage-lens", count_sql, list(map(_literal, self.b.scope.accounts)))
        return rows, (count[0] if count else None)

    def resource_costs(self, window, resources, like_s3=False):
        """CUR cost per resource over the window (S3: storage cost per bucket)."""
        if not resources:
            return {}
        where, params = self._cur_where(window)
        ids = sorted(resources)[:200]
        extra = "AND line_item_usage_type LIKE '%TimedStorage%' " if like_s3 else ""
        sql = (f"SELECT line_item_resource_id AS resource, CAST(sum(line_item_unblended_cost) AS VARCHAR) AS cost FROM {self.b._table('cur')} "
               f"WHERE {where} {extra}AND line_item_resource_id IN ({','.join('?' for _ in ids)}) GROUP BY 1 LIMIT {self.b.scope.max_rows}")
        rows, _ = self.b._execute("cur", sql, [*params, *map(_literal, ids)])
        return {r["resource"]: _f(r["cost"]) or 0 for r in rows}

    # ------------------------------------------------------------------ recommendations
    def _account(self, account_id):
        name = self.names.get(account_id)
        return f"{name} ({account_id})" if name else account_id

    def _non_prod(self, account_id, rule):
        return self._non_production(account_id, self.catalogue.p(rule, "non_prod_account_words"))

    def _non_production(self, account_id, words):
        """Non-production by what an administrator stated in Memory; by the words in the account's name only when nothing is stated."""
        from . import environment_facts
        by_name = bool(re.search(r"(?i)\b(" + "|".join(map(re.escape, words)) + r")\b", self.names.get(account_id, "")))
        return environment_facts.non_production(self.environment, account_id, by_name)

    def _non_production_accounts(self, words):
        return sorted(a for a in set(self.names) | set(self.environment["environment"]) if self._non_production(a, words))

    STATED = (("an account named as non-production", "an account marked as non-production in Memory"),
              ("account name (non-production naming)", "Memory (environment stated by an administrator)"),
              ("Environment inferred from the account name (no environment tags in CUR)", "Environment stated in Memory by an administrator"),
              ("Environment inferred from the account name", "Environment stated in Memory by an administrator"))

    def _as_stated(self, value):
        if isinstance(value, str):
            for old, new in self.STATED:
                value = value.replace(old, new)
            return value
        return [self._as_stated(v) for v in value] if isinstance(value, list) else value

    def rec(self, **fields):
        fields.setdefault("overlaps", [])
        fields.setdefault("counted", False)
        fields["account"] = self._account(fields.get("account_id", ""))
        if self.environment["environment"].get(fields.get("account_id", "")):  # the environment was stated, not read from the name: say so
            fields = {k: self._as_stated(v) for k, v in fields.items()}
        fields["resource_key"] = resource_key(fields.get("resource_arn") or fields.get("resource_id"))
        return fields

    def from_hub(self, rows):
        out = []
        for r in rows:
            service = COH_SERVICE.get(r["current_resource_type"]) or (r["current_resource_type"] or "other").lower()
            savings = _f(r["savings"])
            lookback = int(_f(r["lookback"]) or 0)
            out.append(self.rec(
                id="coh-" + r["recommendation_id"], service=service, kind="resource", source_type="aws_native",
                recommendation_source="AWS Cost Optimization Hub" + (f" (from {r['recommendation_source']})" if r.get("recommendation_source") else ""),
                evidence_source=[f"Cost Optimization Hub daily export {r['snapshot_date']}" + (f", {lookback}-day lookback" if lookback else ""),
                                 f"refreshed {r['last_refresh_timestamp'] or 'unknown'}"],
                logic=f"AWS-estimated monthly savings after discounts ({r['savings_pct'] or '?'}% of the resource's estimated cost). Not recomputed by CostLens.",
                account_id=r["account_id"], region=r["region"], resource_arn=r["resource_arn"], resource_id=resource_key(r["resource_arn"]),
                resource_type=r["current_resource_type"], action=r["action_type"], title=f"{r['action_type']}: {r['current_resource_summary']} → {r['recommended_resource_summary']}",
                current=r["current_resource_summary"], recommended=r["recommended_resource_summary"],
                monthly_savings_usd=_usd(savings), savings_note="AWS estimate after discounts",
                current_monthly_cost_usd=_usd(_f(r["current_cost"])),
                confidence="high" if lookback >= 14 else "medium", confidence_reason=f"AWS recommendation with a {lookback or 'unknown'}-day lookback",
                risk=risk_from(r["restart_needed"], r["rollback_possible"], r["action_type"]), effort=r["implementation_effort"] or "Unknown",
                restart_needed=r["restart_needed"], rollback_possible=r["rollback_possible"], last_evaluated=r["snapshot_date"]))
        return out

    def from_compute_optimizer(self, rows):
        recs, evaluated = [], {}
        for r in rows:
            kind = r["resource_type"]
            service = CO_SERVICE.get(kind) or ("rds" if ":rds:" in (r["resource_arn"] or "") else "ec2")
            key = resource_key(r["resource_arn"])
            evaluated.setdefault(service, set()).add(key)
            savings = _f(r["estimated_monthly_savings"])
            finding = (r["finding"] or "").upper()
            if not savings or finding in ("OPTIMIZED", "NOT_OPTIMIZED_BUT_NO_SAVINGS"):
                continue
            refreshed = (r["last_refresh"] or "")[:10]
            arn = r["resource_arn"] or ""
            recs.append(self.rec(
                id=f"co-{kind}-{key}", service=service, kind="resource", source_type="aws_native",
                recommendation_source=f"AWS Compute Optimizer ({kind})",
                evidence_source=[f"Compute Optimizer export, refreshed {refreshed or 'unknown'} (CloudWatch utilization)"],
                logic=f"Compute Optimizer finding {r['finding']}; savings are its estimate for the first recommendation option.",
                account_id=r["account_id"], region=arn.split(":")[3] if arn.count(":") >= 4 else "", resource_arn=arn, resource_id=key,
                resource_type=kind, action=r["finding"], title=f"{r['finding']}: {r['current_configuration'] or '?'} → {r['recommended_configuration'] or '?'}",
                current=r["current_configuration"], recommended=r["recommended_configuration"],
                monthly_savings_usd=_usd(savings), savings_note=f"AWS estimate ({r['currency_code'] or 'USD'})",
                confidence="medium", confidence_reason="Compute Optimizer estimate; one region per account is exported",
                risk="medium", effort="Unknown", last_evaluated=refreshed or None))
        return recs, evaluated

    def rules(self, window, families, family_counts, fargate, co_ec2, lens, lens_count, commitments, unused=None, ec2=None, generic=None, svc_facts=None, cloudwatch=None, ec2_other=None, vpc=None, network_firewall=None, rds=None):
        recs, evaluated = [], {}
        period = f"CUR 2.0 {window['start']} to {window['through']}"
        on, p = self.catalogue.on, self.catalogue.p

        def add(rule, service, **fields):
            if not on(rule):  # disabled in, or missing from, the rules table
                return
            source = self.catalogue.by_id[rule]["source"]
            recs.append(self.rec(id=f"rule-{rule}-{fields.get('resource_id') or fields.get('account_id')}".replace(" ", "_")[:180],
                                 service=service, kind=fields.pop("kind", "resource"), source_type="costlens_rule", rule_id=rule,
                                 recommendation_source=f"CostLens rule {rule} ({'AWS_cost_Optimization catalogue' if source == SOURCE else source})",
                                 rule_source_url=self.catalogue.by_id[rule].get("source_url"), **fields))

        def facts(family):
            return families.get(family, {}).values()

        # ELB: billed hours with no LCU or processed bytes in the last no_traffic_days days.
        days = p("elb-no-connections-14-days", "no_traffic_days")
        for f in facts("elb"):
            hours, lcu, data = (f["subs"].get(k, {}) for k in ("hours", "lcu", "bytes"))
            if hours.get("recent_cost", 0) > 0 and lcu.get("recent_usage", 0) < 0.01 and data.get("recent_usage", 0) < 0.01:
                add("elb-no-connections-14-days", "elb", account_id=f["account_id"], region=f["region"], resource_id=f["resource"].split("/")[-2] if "/" in f["resource"] else f["resource"],
                    resource_arn=f["resource"], resource_type="Load balancer", action="Delete", title=f"Load balancer without traffic for {days:g} days",
                    evidence_source=[period], logic=f"Hours billed in the last {days:g} days but {lcu.get('recent_usage', 0):.3f} LCU-hours and {data.get('recent_usage', 0):.3f} GB processed.",
                    monthly_savings_usd=_usd(hours["cost"]), savings_note="Load balancer hourly charges over the last 30 days",
                    confidence="medium", confidence_reason="CUR proxy for 'no connections'; CloudWatch connection metrics are not connected",
                    risk="medium", effort="Low", last_evaluated=str(window["through"]))
        # CloudTrail: paid management-event copies mean more than one trail records them.
        min_paid = p("ct-multiple-trails", "min_paid_events_cost_usd_30d")
        for f in facts("cloudtrail"):
            paid = f["subs"].get("paid", {})
            if paid.get("cost", 0) > min_paid:
                add("ct-multiple-trails", "cloudtrail", account_id=f["account_id"], region="all regions", resource_id=f["account_id"],
                    resource_type="CloudTrail trails", action="Remove duplicate trails", title="Additional trails record management events",
                    evidence_source=[period], logic=f"PaidEventsRecorded charges ${paid['cost']:.2f}: the first copy of management events is free, so this is a second or later trail copy.",
                    monthly_savings_usd=_usd(paid["cost"]), savings_note="Charges for additional management-event copies (30 days)",
                    confidence="medium", confidence_reason="Some extra trails can be intentional (e.g. organization plus account trail)",
                    risk="medium", effort="Low", last_evaluated=str(window["through"]))
        # RDS: gp2 storage; Multi-AZ in non-production accounts.
        for f in facts("rds"):
            gp2, multiaz = f["subs"].get("gp2", {}), f["subs"].get("multiaz", {})
            if gp2.get("cost", 0) > 0:
                ratio = self._price_ratio("rds-storage", f["region"])
                savings = gp2["cost"] * (1 - ratio) if ratio is not None and ratio < 1 else (0.0 if ratio is not None else None)
                add("rds-storage-autoscaling-gp3", "rds", account_id=f["account_id"], region=f["region"], resource_id=resource_key(f["resource"]),
                    resource_arn=f["resource"], resource_type="RDS storage", action="Migrate storage to gp3", title="RDS storage on gp2",
                    evidence_source=[period] + (["AWS Price List (RDS General Purpose vs GP3 storage)"] if ratio is not None else []),
                    logic=(f"gp2 storage cost ${gp2['cost']:.2f} in 30 days; gp3/gp2 list-price ratio {ratio:.3f}." if ratio is not None else
                           f"gp2 storage cost ${gp2['cost']:.2f} in 30 days; gp3 price not available, savings not calculable."),
                    monthly_savings_usd=_usd(savings), savings_note="List-price difference on current storage" if savings else
                    ("gp3 has the same per-GB list price here; benefit is included baseline IOPS/throughput" if savings == 0 else "not calculable"),
                    confidence="high", confidence_reason="CUR usage type identifies gp2 storage", risk="low", effort="Low",
                    last_evaluated=str(window["through"]))
            if multiaz.get("cost", 0) > 0 and self._non_prod(f["account_id"], "rds-single-az-dev"):
                add("rds-single-az-dev", "rds", account_id=f["account_id"], region=f["region"], resource_id=resource_key(f["resource"]),
                    resource_arn=f["resource"], resource_type="RDS instance", action="Convert to Single-AZ", title="Multi-AZ database in a non-production account",
                    evidence_source=[period, "account name (non-production naming)"],
                    logic=f"Multi-AZ instance cost ${multiaz['cost']:.2f} in 30 days; Multi-AZ instance hours are priced at twice Single-AZ, so about half is saved.",
                    monthly_savings_usd=_usd(multiaz["cost"] / 2), savings_note="50% of Multi-AZ instance charges",
                    confidence="medium", confidence_reason="Environment inferred from the account name (no environment tags in CUR)",
                    risk="medium", effort="Medium", last_evaluated=str(window["through"]))
        # EFS: no Infrequent Access use; Multi-AZ storage in non-production; provisioned throughput.
        for f in facts("efs"):
            standard, ia, onezone, provisioned = (f["subs"].get(k, {}) for k in ("standard", "ia", "onezone", "provisioned"))
            base = dict(account_id=f["account_id"], region=f["region"], resource_id=resource_key(f["resource"]), resource_arn=f["resource"],
                        resource_type="EFS file system", evidence_source=[period], last_evaluated=str(window["through"]))
            if standard.get("cost", 0) > 0 and ia.get("usage", 0) == 0:
                add("efs-lifecycle-management", "efs", **base, action="Enable lifecycle management", title="EFS without Infrequent Access",
                    logic=f"Standard storage ${standard['cost']:.2f} in 30 days and no IA storage billed.",
                    monthly_savings_usd=None, savings_note="not calculable: depends on how much data is not accessed (no access telemetry)",
                    confidence="medium", confidence_reason="Access patterns are not visible in CUR", risk="low", effort="Low")
            if standard.get("cost", 0) > 0 and onezone.get("cost", 0) == 0 and self._non_prod(f["account_id"], "efs-dev-multiaz-to-one-zone"):
                add("efs-dev-multiaz-to-one-zone", "efs", **base, action="Move to One Zone", title="Regional (Multi-AZ) EFS in a non-production account",
                    logic=f"Regional Standard storage ${standard['cost']:.2f} in 30 days in an account named as non-production.",
                    monthly_savings_usd=None, savings_note="not calculable without the One Zone price for this file system's data",
                    confidence="medium", confidence_reason="Environment inferred from the account name", risk="medium", effort="Medium")
            if provisioned.get("cost", 0) > 0:
                add("efs-provisioned-to-elastic", "efs", **base, action="Switch to Elastic throughput", title="EFS with provisioned throughput",
                    logic=f"Provisioned throughput charges ${provisioned['cost']:.2f} in 30 days.", monthly_savings_usd=None,
                    savings_note="not calculable without throughput metrics", confidence="medium", confidence_reason="Throughput usage not connected",
                    risk="low", effort="Low")
        for f in facts("fsx"):
            multiaz = f["subs"].get("multiaz", {})
            if multiaz.get("cost", 0) > 0 and self._non_prod(f["account_id"], "fsx-dev-uat-remove-multi-az"):
                add("fsx-dev-uat-remove-multi-az", "fsx", account_id=f["account_id"], region=f["region"], resource_id=resource_key(f["resource"]),
                    resource_arn=f["resource"], resource_type="FSx file system", action="Use Single-AZ", title="Multi-AZ FSx in a non-production account",
                    evidence_source=[period, "account name (non-production naming)"], logic=f"Multi-AZ FSx charges ${multiaz['cost']:.2f} in 30 days.",
                    monthly_savings_usd=None, savings_note="not calculable without the Single-AZ price for this deployment",
                    confidence="medium", confidence_reason="Environment inferred from the account name", risk="medium", effort="High",
                    last_evaluated=str(window["through"]))
        # ECS / Fargate: every Fargate task on on-demand capacity.
        min_od = p("ecs-fargate-spot-all-on-demand", "min_on_demand_cost_usd_30d")
        for r in fargate:
            od, spot = _f(r["od"]) or 0, _f(r["spot"]) or 0
            if od > min_od and spot == 0:
                add("ecs-fargate-spot-all-on-demand", "ecs", account_id=r["account_id"], region=r["region"], resource_id=f"{r['account_id']}:{r['region']}:fargate",
                    resource_type="Fargate capacity", action="Add Fargate Spot capacity", title=f"All Fargate usage on on-demand capacity ({r['resources']} resources)",
                    evidence_source=[period], logic=f"Fargate on-demand charges ${od:.2f} and no Fargate Spot usage in 30 days.",
                    monthly_savings_usd=None, savings_note="not calculable: depends on which tasks tolerate interruption",
                    confidence="high", confidence_reason="CUR usage types show no Spot capacity", risk="medium", effort="Medium",
                    last_evaluated=str(window["through"]))
        # Lambda: x86 functions (arm64 is priced lower per GB-second).
        min_x86 = p("lambda-graviton-arm64", "min_x86_cost_usd_30d")
        for f in facts("lambda"):
            x86 = f["subs"].get("x86", {})
            if x86.get("cost", 0) >= min_x86:
                ratio = self._price_ratio("lambda-arm", f["region"])
                savings = x86["cost"] * (1 - ratio) if ratio is not None else None
                add("lambda-graviton-arm64", "lambda", account_id=f["account_id"], region=f["region"], resource_id=resource_key(f["resource"]),
                    resource_arn=f["resource"], resource_type="Lambda function", action="Move to arm64", title="Lambda function on x86",
                    evidence_source=[period] + (["AWS Price List (Lambda duration x86 vs ARM)"] if ratio is not None else []),
                    logic=(f"x86 duration cost ${x86['cost']:.2f} in 30 days; arm64/x86 price ratio {ratio:.3f}." if ratio is not None else
                           f"x86 duration cost ${x86['cost']:.2f} in 30 days; arm64 price not available."),
                    monthly_savings_usd=_usd(savings), savings_note="Duration list-price difference" if savings is not None else "not calculable",
                    confidence="medium", confidence_reason="Dependencies compiled for x86 must be rebuilt", risk="medium", effort="Medium",
                    last_evaluated=str(window["through"]))
        # S3 (Storage Lens): noncurrent versions above the share threshold; incomplete multipart uploads.
        min_share = p("s3-noncurrent-versions", "min_noncurrent_share_pct")
        min_mpu_gib = p("s3-incomplete-mpu", "min_incomplete_mpu_gib")
        bucket_costs = self.resource_costs(window, {r["bucket_name"] for r in lens}, like_s3=True)
        for r in lens:
            storage, noncurrent, mpu = _f(r["storage_bytes"]) or 0, _f(r["noncurrent_bytes"]) or 0, _f(r["mpu_bytes"]) or 0
            stale = (self.today - date.fromisoformat(r["report_date"])).days > 7
            base = dict(account_id=r["account_id"], region=r["region"], resource_id=r["bucket_name"], resource_arn=f"arn:aws:s3:::{r['bucket_name']}",
                        resource_type="S3 bucket", last_evaluated=r["report_date"],
                        evidence_source=[f"S3 Storage Lens export {r['report_date']}" + (" (stale)" if stale else ""), period + " (bucket storage cost)"],
                        confidence="low" if stale else "medium", confidence_reason=("Storage Lens export is older than 7 days" if stale else "Daily Storage Lens metrics"))
            cost = bucket_costs.get(r["bucket_name"])
            if storage and noncurrent / storage > min_share / 100:
                share = noncurrent / storage
                add("s3-noncurrent-versions", "s3", **base, action="Expire noncurrent versions", title=f"Noncurrent versions are {share:.0%} of bucket storage",
                    logic=f"Noncurrent version bytes {noncurrent / 1024**3:,.1f} GiB of {storage / 1024**3:,.1f} GiB (> {min_share:g}%).",
                    monthly_savings_usd=_usd(cost * share) if cost is not None else None,
                    savings_note="Bucket storage cost × noncurrent share (storage classes may differ)" if cost is not None else "not calculable",
                    risk="medium", effort="Low")
            if mpu > min_mpu_gib * 1024 ** 3:
                share = mpu / storage if storage else 0
                add("s3-incomplete-mpu", "s3", **base, action="Abort incomplete multipart uploads", title="Incomplete multipart uploads",
                    logic=f"Incomplete multipart upload bytes {mpu / 1024**3:,.2f} GiB (> {min_mpu_gib:g} GiB).",
                    monthly_savings_usd=_usd(cost * share) if cost is not None and share else None,
                    savings_note="Bucket storage cost × incomplete-upload share" if cost is not None else "not calculable",
                    risk="low", effort="Low")
        # EC2 idle: AWS's idle test (peak CPU < 5%, network < 5 MB/day) with the PDF's idle-score bands (Compute Optimizer peaks).
        instance_costs = self.resource_costs(window, {resource_key(r["arn"]) for r in co_ec2})
        idle_bands = [(score, p("ec2-remove-idle-instances", f"idle_{score}_max_pct")) for score in (100, 98, 96)]
        max_net_mb = p("ec2-remove-idle-instances", "max_network_mb_per_day")
        for r in co_ec2 if on("ec2-remove-idle-instances") else []:
            if (r.get("state") or "running").lower() != "running":
                continue
            cpu, memory = _f(r["cpu"]), _f(r["memory"])
            evaluated.setdefault("ec2", set()).add(resource_key(r["arn"]))
            if cpu is None:
                continue
            net_mb_day = ((_f(r.get("net_in")) or 0) + (_f(r.get("net_out")) or 0)) * 86400 / 1e6  # upper bound: peak rate all day
            peak = max(cpu, memory) if memory is not None else cpu
            score, limit = next(((s, lim) for s, lim in idle_bands if peak < lim), (None, None))
            if score is None or net_mb_day >= max_net_mb:
                continue
            key = resource_key(r["arn"])
            cost = instance_costs.get(key)
            add("ec2-remove-idle-instances", "ec2", account_id=r["account_id"], region=r["arn"].split(":")[3], resource_id=key, resource_arn=r["arn"],
                resource_type="EC2 instance", action="Stop or terminate", title=f"Idle instance (idle score {score}): {r['name'] or key}",
                evidence_source=[f"Compute Optimizer export {(r['refreshed'] or '')[:10]} (CloudWatch peaks, {r['lookback']}-day lookback)", period],
                logic=(f"Peak CPU {cpu:g}%" + (f", peak memory {memory:g}%" if memory is not None else ", memory not reported (no CloudWatch agent)")
                       + f" (< {limit:g}%: idle score {score}); network at most {net_mb_day:,.2f} MB/day (< {max_net_mb:g})."),
                current=r["instance_type"], monthly_savings_usd=_usd(cost), savings_note="Instance cost over the last 30 days" if cost is not None else "not calculable",
                confidence="high" if memory is not None else "medium",
                confidence_reason="Peaks over the whole lookback are below the idle limits" + ("" if memory is not None else "; memory is not measured"),
                risk="high", effort="Low", last_evaluated=(r["refreshed"] or "")[:10] or None)
        # EC2 from hourly CUR: not running recently, around-the-clock non-production, Spot candidates, tags, Compute Optimizer coverage.
        ec2_rows, window_hours = ec2 or ([], 0)
        covered = {(r["account_id"], r["arn"].split(":")[3]) for r in co_ec2 if r.get("arn", "").count(":") >= 4}
        spot_accounts = {r["account_id"] for r in ec2_rows if (_f(r["spot_hours"]) or 0) > 0}
        days_off = p("ec2-terminate-stopped-instances", "min_days_not_running")
        share = p("ec2-nightly-shutdown", "min_running_share_pct") / 100
        week = p("ec2-nightly-shutdown", "scheduled_hours_per_week")
        tagged_any = any(int(r["tags"] or 0) > 0 for r in ec2_rows)
        gaps = {}
        for r in ec2_rows:
            hours, recent, od, cost = int(r["hours"]), int(r["recent_hours"]), _f(r["on_demand_usd"]) or 0, _f(r["cost_usd"]) or 0
            base = dict(account_id=r["account_id"], region=r["region"], resource_id=r["instance"], resource_type="EC2 instance",
                        current=r["instance_type"], evidence_source=[period + " (hourly)"], last_evaluated=str(window["through"]))
            if hours and not recent:
                add("ec2-terminate-stopped-instances", "ec2", **base, action="Confirm, then terminate (and delete unused volumes)",
                    title=f"No running hours for {days_off:g}+ days: {r['instance']}",
                    logic=f"Ran {hours} hours in the window, last on {r['last_day']}, and not since (≥ {days_off:g} days).",
                    monthly_savings_usd=None, savings_note=CHECKS["ec2-terminate-stopped-instances"]["savings"],
                    confidence="low", confidence_reason="Stopped and terminated instances look the same in CUR", risk="high", effort="Low")
                continue
            non_prod = self._non_prod(r["account_id"], "ec2-nightly-shutdown")
            if (non_prod and window_hours and hours >= share * window_hours
                    and od >= p("ec2-nightly-shutdown", "min_on_demand_cost_usd_30d")):
                add("ec2-nightly-shutdown", "ec2", **base, action=f"Schedule off-hours stop ({week:g} running hours per week)",
                    title=f"Non-production instance running {hours / window_hours:.0%} of hours: {r['instance']}",
                    logic=(f"Running {hours} of {window_hours} hours in 30 days in an account named as non-production; on-demand cost ${od:.2f}. "
                           f"Scheduled to {week:g} of 168 hours per week."),
                    monthly_savings_usd=_usd(od * (1 - week / 168)), savings_note=CHECKS["ec2-nightly-shutdown"]["savings"],
                    confidence="medium", confidence_reason="Environment from the account name; hourly utilization not available",
                    risk="medium", effort="Medium")
            if (self._non_prod(r["account_id"], "ec2-dev-spot") and r["account_id"] not in spot_accounts
                    and od >= p("ec2-dev-spot", "min_on_demand_cost_usd_30d")):
                add("ec2-dev-spot", "ec2", **base, action="Move interruption-tolerant workloads to Spot",
                    title=f"Non-production on-demand instance: {r['instance']}",
                    logic=f"On-demand cost ${od:.2f} in 30 days in an account named as non-production, with no Spot usage in the account.",
                    monthly_savings_usd=None, savings_note=CHECKS["ec2-dev-spot"]["savings"],
                    confidence="low", confidence_reason="Interruption tolerance of the workload is unknown", risk="medium", effort="Medium")
            if tagged_any and on("ec2-untagged-instances") and not int(r["tags"] or 0):
                add("ec2-untagged-instances", "ec2", **base, kind="governance", action="Add the required tags", title=f"Untagged instance: {r['instance']}",
                    logic="No activated cost allocation tag on this instance in the last 30 days.", monthly_savings_usd=None,
                    savings_note="None: governance finding", confidence="high", confidence_reason="CUR resource tags", risk="low", effort="Low")
            if recent and (r["account_id"], r["region"]) not in covered and cost >= p("ec2-enable-compute-optimizer", "min_instance_cost_usd_30d"):
                g = gaps.setdefault((r["account_id"], r["region"]), {"n": 0, "cost": 0.0})
                g["n"] += 1
                g["cost"] += cost
        for (account, region), g in sorted(gaps.items(), key=lambda x: -x[1]["cost"]):
            add("ec2-enable-compute-optimizer", "ec2", kind="coverage", account_id=account, region=region, resource_id=f"{account}:{region}:compute-optimizer",
                resource_type="Compute Optimizer coverage", action="Enable Compute Optimizer and include this Region in the export",
                title=f"{g['n']} instances without Compute Optimizer data (${g['cost']:,.0f} in 30 days)",
                evidence_source=[period, "Compute Optimizer EC2 export (accounts and Regions present)"],
                logic=f"{g['n']} running instances costing ${g['cost']:,.2f} in 30 days, but the export has no EC2 records for this account and Region.",
                monthly_savings_usd=None, savings_note="None directly: AWS rightsizing and idle checks are missing for these instances",
                confidence="high", confidence_reason="Compared account and Region lists", risk="low", effort="Low", last_evaluated=str(window["through"]))
        if ec2_rows:
            for rule in ("ec2-terminate-stopped-instances", "ec2-nightly-shutdown", "ec2-dev-spot", "ec2-enable-compute-optimizer"):
                if on(rule):
                    evaluated.setdefault("ec2:count", set()).add(len(ec2_rows))
        if ec2_rows and on("ec2-untagged-instances") and not tagged_any:
            self.notes.append("ec2-untagged-instances not evaluated: no cost allocation tags are activated in CUR.")
        generic_rows, generic_hours = generic or ([], 0)
        for rule, keys in self.generic_recs(generic_rows, generic_hours, window, add, p).items():
            evaluated.setdefault(CHECKS[rule]["service"], set()).update(keys)
        self.service_recs(svc_facts or {}, window, add, p, evaluated)
        if cloudwatch:
            units = self.cloudwatch_recs(cloudwatch, window, add)
            evaluated.setdefault("cloudwatch:units", set()).update(f"{a}:{r}" for a, r in units)
        if ec2_other:
            units, volumes = self.ec2_other_recs(ec2_other, window, add)
            evaluated.setdefault("ec2_other:count", set()).add(volumes)
        if vpc:
            units = self.vpc_recs(vpc, window, add)
            evaluated.setdefault("vpc:units", set()).update(f"{a}:{r}" for a, r in units)
        if network_firewall:
            units = self.network_firewall_recs(network_firewall, add)
            evaluated.setdefault("networkfirewall:units", set()).update(f"{a}:{r}" for a, r in units)
        if rds:
            evaluated.setdefault("rds", set()).update(resource_key(k) for k in self.rds_recs(rds, add))
        # RDS reservation coverage below the target (Cost Explorer).
        target = p("rds-reservation-coverage", "target_coverage_pct")
        for s in (commitments or {}).get("reservations", {}).get("services", []):
            if s["service_key"] == "rds" and s["coverage_pct"] is not None and s["coverage_pct"] < target and s["recommendation_count"]:
                add("rds-reservation-coverage", "rds", kind="commitment", account_id=self.b.scope.account_id, region="",
                    resource_id="rds-reservations", resource_type="RDS reservations", action="Purchase reserved instances",
                    title=f"RDS reservation coverage {s['coverage_pct']:.0f}% (target above {target:g}%)",
                    evidence_source=["AWS Cost Explorer reservation coverage and purchase recommendation (30 days)"],
                    logic=f"Coverage {s['coverage_pct']:.1f}% is below the {target:g}% target; AWS recommends {s['recommendation_count']} purchases.",
                    monthly_savings_usd=_usd(s["estimated_monthly_savings_usd"]), savings_note="AWS estimate; commitments are not added to resource savings",
                    confidence="high", confidence_reason="Cost Explorer recommendation", risk="medium", effort="Low", last_evaluated=(s["fetched"] or "")[:10] or None)
        # Rule coverage per service: these rules examine every resource of their family (only while one of them is enabled).
        for family, service, family_rules in (
                ("elb", "elb", ["elb-no-connections-14-days"]), ("cloudtrail", "cloudtrail", ["ct-multiple-trails"]),
                ("rds", "rds", ["rds-storage-autoscaling-gp3", "rds-single-az-dev"]),
                ("efs", "efs", ["efs-lifecycle-management", "efs-dev-multiaz-to-one-zone", "efs-provisioned-to-elastic"]),
                ("fsx", "fsx", ["fsx-dev-uat-remove-multi-az"]), ("fargate", "ecs", ["ecs-fargate-spot-all-on-demand"]),
                ("lambda", "lambda", ["lambda-graviton-arm64"])):
            if any(on(rule) for rule in family_rules):
                count = family_counts.get(family, {}).get("accounts" if service in UNIT_IS_ACCOUNT else "resources", 0)
                evaluated.setdefault(service + ":count", set()).add(count)
        if lens_count and (on("s3-noncurrent-versions") or on("s3-incomplete-mpu")):
            evaluated.setdefault("s3:count", set()).add(int(lens_count["n"]))
        # Billed but unused (KMS keys, WAF web ACLs, secrets, firewalls): usage at or below the threshold for 30 days.
        idle_rows, idle_counts = unused or ([], {})
        for r in idle_rows:
            rule = r["chk"]
            spec, text, cost, used = IDLE_CHECKS[rule], IDLE_TEXT[rule], _f(r["cost_usd"]) or 0, _f(r["used_total"]) or 0
            limit = p(rule, spec[3])
            name = text["name"](r["resource"])
            add(rule, CHECKS[rule]["service"], account_id=r["account_id"], region=r["region"] or "", resource_id=name, resource_arn=r["resource"],
                resource_type=text["type"], action=text["action"], title=text["title"].format(name=name),
                evidence_source=[period], logic=text["logic"].format(cost=cost, used=used, limit=limit),
                monthly_savings_usd=_usd(cost), savings_note=text["savings"], confidence=text["confidence"],
                confidence_reason=text["why"], risk=text["risk"], effort="Low", last_evaluated=str(window["through"]))
        for rule, n in idle_counts.items():
            evaluated.setdefault(CHECKS[rule]["service"] + ":count", set()).add(n)
        return recs, evaluated

    def cur_checks(self, window):
        """Generic CUR checks from the reviewed definitions: one query for every enabled rule with a cur_check spec."""
        specs = [(rule_id, c["service"], c["cur_check"]) for rule_id, c in CHECKS.items() if c.get("cur_check") and self.catalogue.on(rule_id)]
        if not specs:
            return [], 0
        where, params = self._cur_where(window)
        values = []
        for rule_id, service, c in specs:
            values += [f"({_literal(rule_id)}, {_literal(service)}, {_literal(p)}, 'billed', {_literal(c['group_by'])})" for p in c["likes"]]
            if c["used"]:
                values.append(f"({_literal(rule_id)}, {_literal(service)}, {_literal(c['used'])}, 'used', {_literal(c['group_by'])})")
        sql = (f"WITH spec(rule, svc, pat, role, grp) AS (VALUES {', '.join(values)}), "
               f"f AS (SELECT s.rule, s.role, line_item_usage_account_id AS account_id, product_region_code AS region, "
               f"CASE s.grp WHEN 'resource' THEN coalesce(nullif(line_item_resource_id, ''), line_item_usage_account_id || ':' || coalesce(product_region_code, '')) "
               f"WHEN 'account_region' THEN line_item_usage_account_id || ':' || coalesce(product_region_code, '') ELSE line_item_usage_account_id END AS gkey, "
               f"line_item_unblended_cost AS cost, line_item_usage_amount AS usage, line_item_line_item_type AS lt, line_item_usage_start_date AS ts "
               f"FROM {self.b._table('cur')} JOIN spec s ON ({SERVICE_SQL}) = s.svc AND line_item_usage_type LIKE s.pat "
               f"WHERE {where} AND line_item_line_item_type IN ('Usage', 'SavingsPlanCoveredUsage', 'DiscountedUsage')) "
               f", g AS (SELECT rule, account_id, gkey, max(region) AS region, count(DISTINCT CASE WHEN role = 'billed' THEN region END) AS regions, "
               f"CAST(sum(CASE WHEN role = 'billed' THEN cost ELSE 0 END) AS VARCHAR) AS billed_usd, "
               f"CAST(sum(CASE WHEN role = 'used' THEN usage ELSE 0 END) AS VARCHAR) AS used_total, "
               f"CAST(sum(CASE WHEN role = 'billed' AND lt = 'Usage' THEN cost ELSE 0 END) AS VARCHAR) AS on_demand_usd, "
               f"count(DISTINCT CASE WHEN role = 'billed' THEN date_trunc('hour', ts) END) AS hours, "
               f"sum(CASE WHEN role = 'billed' THEN cost ELSE 0 END) AS billed "
               f"FROM f GROUP BY rule, account_id, gkey HAVING sum(CASE WHEN role = 'billed' THEN cost ELSE 0 END) > 0), "
               # Each rule keeps only its largest items, so one rule with many resources cannot crowd the others out of the row limit.
               f"r AS (SELECT g.*, row_number() OVER (PARTITION BY rule ORDER BY billed DESC) AS rn FROM g) "
               f"SELECT rule, account_id, gkey, region, regions, billed_usd, used_total, on_demand_usd, hours FROM r "
               f"WHERE rn <= {PER_RULE_LIMIT} ORDER BY rule, billed DESC LIMIT {self.b.scope.max_rows}")
        rows, _ = self.b._execute("cur", sql, params)
        if len(rows) >= self.b.scope.max_rows:
            self.notes.append("Generic CUR checks list only the largest items (row limit).")
        hours, _ = self.b._execute("cur", f"SELECT CAST(count(DISTINCT date_trunc('hour', line_item_usage_start_date)) AS VARCHAR) AS n "
                                           f"FROM {self.b._table('cur')} WHERE {where}", params)
        return rows, int(hours[0]["n"]) if hours else 0

    def service_recs(self, facts, window, add, p, evaluated):
        """Hand-written checks for EBS, Aurora and Fargate (see optimization_rules.CHECKS)."""
        period = f"CUR 2.0 {window['start']} to {window['through']}"
        on = self.catalogue.on
        last = str(window["through"])
        share = p("rds-aurora-io-optimized", "min_io_share_pct") if on("rds-aurora-io-optimized") else None
        for r in facts.get("aurora", []) if share is not None else []:
            total, io = _f(r["total_usd"]) or 0, _f(r["io_usd"]) or 0
            if total < p("rds-aurora-io-optimized", "min_cost_usd_30d") or io / total * 100 < share:
                continue
            add("rds-aurora-io-optimized", "rds", account_id=r["account_id"], region=r["region"], resource_id=f"{r['account_id']}:{r['region']}:aurora",
                resource_type="Aurora clusters", action="Compare Aurora I/O-Optimized with Standard for these clusters",
                title=f"Aurora I/O is {io / total:.0%} of Aurora spend", evidence_source=[period],
                logic=f"Aurora I/O ${io:,.2f} of ${total:,.2f} in 30 days ({io / total:.0%} ≥ {share:g}%, AWS's I/O-Optimized threshold).",
                monthly_savings_usd=None, savings_note=CHECKS["rds-aurora-io-optimized"]["savings"],
                confidence="medium", confidence_reason="Account and Region totals, not per cluster", risk="low", effort="Low", last_evaluated=last)
        for r in facts.get("fargate", []) if on("ecs-fargate-graviton") else []:
            cost = _f(r["x86_usd"]) or 0
            if cost < p("ecs-fargate-graviton", "min_x86_cost_usd_30d"):
                continue
            add("ecs-fargate-graviton", "ecs", account_id=r["account_id"], region=r["region"], resource_id=f"{r['account_id']}:{r['region']}:fargate-x86",
                resource_type="Fargate capacity", action="Build arm64 images and run Fargate tasks on Graviton",
                title=f"x86 Fargate charges ${cost:,.0f} in 30 days", evidence_source=[period],
                logic=f"Fargate x86 vCPU and memory charges ${cost:,.2f} in 30 days in this account and Region.",
                monthly_savings_usd=None, savings_note=CHECKS["ecs-fargate-graviton"]["savings"],
                confidence="medium", confidence_reason="Image architecture support is unknown", risk="medium", effort="Medium", last_evaluated=last)

    def generic_recs(self, rows, window_hours, window, add, p):
        """Recommendations from generic CUR check rows (see optimization_rules.CUR_CHECK_TYPES)."""
        period = f"CUR 2.0 {window['start']} to {window['through']}"
        evaluated = {}
        for r in rows:
            rule = r["rule"]
            check = CHECKS[rule]
            spec, service = check["cur_check"], check["service"]
            cost, od, used, hours = _f(r["billed_usd"]) or 0, _f(r["on_demand_usd"]) or 0, _f(r["used_total"]) or 0, int(r["hours"] or 0)
            evaluated.setdefault(rule, set()).add(r["gkey"])
            if cost < p(rule, "min_cost_usd_30d"):
                continue
            kind = spec["type"]
            if kind.startswith("non_prod") and not self._non_prod(r["account_id"], rule):
                continue
            if kind == "multi_region" and int(r["regions"] or 0) <= 1:
                continue
            if kind == "billed_unused" and used > 0:
                continue
            if kind in ("non_prod_always_on", "always_on") and not (window_hours and hours >= p(rule, "min_running_share_pct") / 100 * window_hours):
                continue
            week = p(rule, "scheduled_hours_per_week") if kind in ("non_prod_always_on", "always_on") else None
            savings = (cost if spec["savings"] == "cost" else od * (1 - week / 168) if spec["savings"] == "schedule"
                       else cost * p(rule, "savings_factor_pct") / 100 if spec["savings"] == "factor" else None)
            detail = {"waste_present": (f"Charges ${cost:,.2f} in 30 days; the source states {p(rule, 'savings_factor_pct'):g}% of this can be saved."
                                        if spec["savings"] == "factor" else f"Charges ${cost:,.2f} in 30 days for usage the rule treats as avoidable."),
                      "non_prod_present": f"Charges ${cost:,.2f} in 30 days in an account named as non-production.",
                      "non_prod_always_on": f"Running {hours} of {window_hours} hours in 30 days in an account named as non-production; on-demand cost ${od:,.2f}.",
                      "always_on": f"Billed in {hours} of {window_hours} hours in 30 days, so it never stops; cost ${cost:,.2f}.",
                      "multi_region": f"Charges ${cost:,.2f} in 30 days across {r['regions']} regions; the rule keeps one region.",
                      "billed_unused": f"Billed ${cost:,.2f} in 30 days with no matching usage ({spec['used']}).",
                      "top_cost": f"Charges ${cost:,.2f} in 30 days (at least ${p(rule, 'min_cost_usd_30d'):g}): one of the largest contributors."}[kind]
            resource = r["gkey"].split(":", 1)[1] if spec["group_by"] == "account_region" else r["gkey"]
            display = re.split(r":log-group:|:canary:|/", resource)[-1] if resource.startswith("arn:") else resource
            add(rule, service, account_id=r["account_id"], region=r["region"] or "", resource_id=resource,
                resource_arn=r["gkey"] if spec["group_by"] == "resource" else None,
                resource_type={"resource": "Resource", "account": "Account", "account_region": "Account and region"}[spec["group_by"]],
                action=DEFINITIONS.get(rule, {}).get("title") or rule, title=f"{check.get('title') or rule}: {display}",
                evidence_source=[period] + (["account name (non-production naming)"] if kind.startswith("non_prod") else []),
                logic=detail + " " + (DEFINITIONS.get(rule, {}).get("condition") or ""),
                monthly_savings_usd=_usd(savings), savings_note=check["savings"],
                confidence="medium" if kind in ("waste_present", "billed_unused", "top_cost", "always_on") else "low",
                confidence_reason=("Measured from billing usage types" if kind in ("waste_present", "billed_unused")
                                   else "Environment or intent inferred from billing and account names; confirm with the owner"),
                risk=check.get("risk") or "medium", effort=check.get("effort") or "Medium", last_evaluated=str(window["through"]))
        return evaluated

    def idle(self, window):
        """Resources billed in the last 30 days whose usage stayed at or below each enabled check's threshold."""
        checks = {rule: spec for rule, spec in IDLE_CHECKS.items() if self.catalogue.on(rule)}
        if not checks:
            return [], {}
        where, params = self._cur_where(window)
        product = "lower(line_item_product_code)"
        like = lambda patterns: " OR ".join(f"line_item_usage_type LIKE '{p}'" for p in patterns)
        chk = " ".join(f"WHEN {product} = '{s[0]}' THEN '{rule}'" for rule, s in checks.items())
        billed = " OR ".join(f"({product} = '{s[0]}' AND ({like(s[1])}))" for s in checks.values())
        used = " OR ".join(f"({product} = '{s[0]}' AND ({like([s[2]])}))" for s in checks.values())
        cte = (f"WITH f AS (SELECT CASE {chk} END AS chk, line_item_usage_account_id AS account_id, product_region_code AS region, "
               f"line_item_resource_id AS resource, CASE WHEN {billed} THEN line_item_unblended_cost ELSE 0 END AS billed, "
               f"CASE WHEN {used} THEN line_item_usage_amount ELSE 0 END AS used FROM {self.b._table('cur')} WHERE {where} "
               f"AND line_item_line_item_type IN ('Usage', 'SavingsPlanCoveredUsage', 'DiscountedUsage') "
               f"AND {product} IN ({', '.join(repr(s[0]) for s in checks.values())}) AND nullif(line_item_resource_id, '') IS NOT NULL), "
               f"g AS (SELECT chk, account_id, max(region) AS region, resource, sum(billed) AS billed_sum, sum(used) AS used_sum "
               f"FROM f GROUP BY 1, 2, 4 HAVING sum(billed) > 0) ")
        limits = " OR ".join(f"(chk = '{rule}' AND used_sum <= {float(self.catalogue.p(rule, s[3]))!r})" for rule, s in checks.items())
        rows, _ = self.b._execute("cur", cte + f"SELECT chk, account_id, region, resource, CAST(billed_sum AS VARCHAR) AS cost_usd, "
                                  f"CAST(used_sum AS VARCHAR) AS used_total FROM g WHERE {limits} ORDER BY chk, billed_sum DESC "
                                  f"LIMIT {self.b.scope.max_rows}", params)
        if len(rows) >= self.b.scope.max_rows:
            self.notes.append("Unused-resource checks list only the first resources (row limit).")
        counts, _ = self.b._execute("cur", cte + "SELECT chk, count(*) AS n FROM g GROUP BY 1 LIMIT 100", params)
        return rows, {r["chk"]: int(r["n"]) for r in counts}

    def _price_ratio(self, kind, region):
        if self.prices is None or not region:
            return None
        if kind == "lambda-arm":
            x86 = self.prices.unit_price("AWSLambda", {"regionCode": region, "group": "AWS-Lambda-Duration"})
            arm = self.prices.unit_price("AWSLambda", {"regionCode": region, "group": "AWS-Lambda-Duration-ARM"})
        elif kind == "ebs-gp3":
            x86 = self.prices.unit_price("AmazonEC2", {"regionCode": region, "productFamily": "Storage", "volumeApiName": "gp2"})
            arm = self.prices.unit_price("AmazonEC2", {"regionCode": region, "productFamily": "Storage", "volumeApiName": "gp3"})
        else:
            x86 = self.prices.unit_price("AmazonRDS", {"regionCode": region, "productFamily": "Database Storage", "volumeType": "General Purpose",
                                                       "deploymentOption": "Single-AZ", "databaseEngine": "Any"})
            arm = self.prices.unit_price("AmazonRDS", {"regionCode": region, "productFamily": "Database Storage", "volumeType": "General Purpose-GP3",
                                                       "deploymentOption": "Single-AZ", "databaseEngine": "Any"})
        return arm / x86 if x86 and arm else None

    # ------------------------------------------------------------------ assembly
    def build(self):
        window = self.window()
        if window is None:
            return {"state": "no_data", "reason": "No CUR data in the last 30 days."}
        with ThreadPoolExecutor(max_workers=8) as pool:
            jobs = {"inventory": pool.submit(self.inventory, window), "families": pool.submit(self.families, window),
                    "hub": pool.submit(self.hub), "co": pool.submit(self.compute_optimizer), "co_ec2": pool.submit(self.co_ec2_metrics),
                    "lens": pool.submit(self.storage_lens), "idle": pool.submit(self.idle, window), "ec2": pool.submit(self.ec2_instances, window),
                    "generic": pool.submit(self.cur_checks, window), "facts": pool.submit(self.service_facts, window),
                    "cloudwatch": pool.submit(self.cloudwatch, window), "ec2_other": pool.submit(self.ec2_other, window), "vpc": pool.submit(self.vpc, window),
                    "network_firewall": pool.submit(self.network_firewall, window), "rds": pool.submit(self.rds, window)}
            results = {}
            for name, job in jobs.items():
                try:
                    results[name] = job.result()
                except Exception as exc:  # noqa: BLE001 - one missing source must not hide the others
                    self.notes.append(f"{name} unavailable: {type(exc).__name__}")
                    results[name] = None
        inventory = results["inventory"] or {}
        families, family_counts, fargate = results["families"] or ({}, {}, [])
        hub_rows, hub_commitments = results["hub"] or ([], {})
        lens, lens_count = results["lens"] or ([], None)
        commitments = None
        if self.commitments_client is not None:
            try:
                commitments = self.commitments_client.build({k for k, s in inventory.items() if (s["monthly_cost_usd"] or 0) > 0.5}, self.today)  # every service asked about is a paid request
            except Exception as exc:  # noqa: BLE001
                self.notes.append(f"Cost Explorer unavailable: {type(exc).__name__}")
        hub = self.from_hub(hub_rows)
        co, co_evaluated = self.from_compute_optimizer(results["co"] or [])
        rules, rule_evaluated = self.rules(window, families, family_counts, fargate, results["co_ec2"] or [], lens, lens_count, commitments,
                                           results["idle"], results["ec2"], results["generic"], results["facts"], results["cloudwatch"], results["ec2_other"], results["vpc"],
                                           results["network_firewall"], results["rds"])
        # Governance findings (tags, coverage) belong on the Govern page, not in Optimize savings.
        governance = [r for r in rules if category(r.get("rule_id") or "") == "governance" or r["kind"] in ("governance", "coverage")]
        rules = [r for r in rules if r not in governance]
        recommendations = self.merge(hub, co, rules)
        self.apply_ec2_policies(recommendations, results["ec2"])
        for r in recommendations:
            if r["service"] == "ec2_other" and not r.get("component"):
                # Source A recommendations for EC2-Other are EBS volume recommendations (Cost Optimization Hub, Compute Optimizer).
                r["component"] = "EBS volumes" if "vol-" in (r.get("resource_key") or "") or "ebs" in (r.get("resource_type") or "").lower() else "EC2-Other overall"
        report = self.assemble(window, inventory, recommendations, co_evaluated, rule_evaluated, hub_rows, commitments, hub_commitments, lens_count)
        if self.prices is not None and self.prices.errors:
            self.notes.extend(sorted(set(self.prices.errors)))
        report["notes"] = list(dict.fromkeys(self.notes + ((commitments or {}).get("notes") or [])))
        if report.get("state") == "ok":
            report["governance"] = {"findings": governance,
                                    "rules": [c for c in self.catalogue.listing() if c["category"] == "governance"]}
        return report

    def apply_ec2_policies(self, recs, ec2):
        """Label AWS EC2 recommendations against the catalogue's processor policies (ec2-graviton-fit, ec2-amd-epyc)."""
        processors = {r["instance"]: (r["processor"] or "") for r in (ec2 or ([], 0))[0]}
        allow = self.catalogue.p("ec2-graviton-fit", "allow_graviton_targets") if self.catalogue.on("ec2-graviton-fit") else True
        counts = {"graviton": 0, "amd": 0}
        for r in recs:
            if r["service"] != "ec2" or r["source_type"] != "aws_native":
                continue
            target = instance_family_suffix(r.get("recommended"))
            if target is None:
                continue
            policy = []
            if self.catalogue.on("ec2-graviton-fit") and "g" in target:
                counts["graviton"] += 1
                policy.append({"rule_id": "ec2-graviton-fit", "label": "Graviton target",
                               "text": "Recommends a Graviton (Arm) type. Catalogue policy: Graviton is not adopted for EC2 because of application dependencies."
                                       + ("" if allow else " Excluded from the savings total (allow_graviton_targets = false).")})
                if not allow:
                    r["counted"] = False
                    r["excluded_by_policy"] = "ec2-graviton-fit"
            if self.catalogue.on("ec2-amd-epyc") and "AMD" in processors.get(r["resource_id"], "").upper() and "a" not in target:
                counts["amd"] += 1
                policy.append({"rule_id": "ec2-amd-epyc", "label": "Leaves AMD",
                               "text": "The instance runs on AMD today and the recommended type is not AMD. Catalogue policy: prefer AMD EPYC types."})
            if policy:
                r["policy"] = policy
        if not allow and counts["graviton"]:
            # A Graviton recommendation that is no longer counted lets the next estimate for the same resource count instead.
            by_resource = {}
            for r in recs:
                by_resource.setdefault((r["service"], r["resource_key"]), []).append(r)
            for items in by_resource.values():
                if any(i.get("excluded_by_policy") for i in items) and not any(i["counted"] for i in items):
                    countable = [i for i in items if i["kind"] == "resource" and i.get("monthly_savings_usd") and not i.get("excluded_by_policy")]
                    if countable:
                        max(countable, key=lambda i: i["monthly_savings_usd"])["counted"] = True
        self.policy_counts = counts

    @staticmethod
    def merge(hub, co, rules):
        """Source A first. Compute Optimizer items already in the Hub, and rules for resources Source A covers, become alternatives."""
        recs = list(hub)
        by_resource = {}
        for r in recs:
            by_resource.setdefault((r["service"], r["resource_key"]), []).append(r)
        for group in (co, rules):
            for r in group:
                existing = by_resource.get((r["service"], r["resource_key"]))
                if existing and r["kind"] == "resource":
                    r["alternative_to"] = existing[0]["id"]
                    r["overlaps"] = [e["id"] for e in existing]
                    for e in existing:
                        e["overlaps"].append(r["id"])
                by_resource.setdefault((r["service"], r["resource_key"]), []).append(r)
                recs.append(r)
        # Each resource counts once: its largest calculable, non-alternative estimate.
        for (service, key), items in by_resource.items():
            countable = [r for r in items if r["kind"] == "resource" and r.get("monthly_savings_usd") and not r.get("alternative_to")]
            if countable:
                max(countable, key=lambda r: r["monthly_savings_usd"])["counted"] = True
        return recs

    def assemble(self, window, inventory, recs, co_evaluated, rule_evaluated, hub_rows, commitments, hub_commitments, lens_count):
        services = dict(inventory)
        for r in recs:
            name = r["service"]
            services.setdefault(name, {"key": name, "label": LABELS.get(name) or (name.upper() if len(name) <= 3 else name.capitalize()),
                                              "monthly_cost_usd": None, "resources_total": 0, "accounts": 0})
        hub_by_service = {}
        for r in recs:
            if r["source_type"] == "aws_native" and r["recommendation_source"].startswith("AWS Cost Optimization Hub"):
                hub_by_service.setdefault(r["service"], set()).add(r["resource_key"])
        catalogue = self.catalogue.listing()
        checked_services = {check["service"] for rule_id, check in CHECKS.items() if self.catalogue.on(rule_id)}
        dates = {"cur": str(window["through"]), "hub": (hub_rows[0]["snapshot_date"] if hub_rows else None),
                 "storage_lens": (lens_count or {}).get("d")}
        rows = []
        for key, s in services.items():
            items = [r for r in recs if r["service"] == key]
            resource_items = [r for r in items if r["kind"] == "resource"]
            evaluated_ids = set(co_evaluated.get(key, set())) | set(rule_evaluated.get(key, set())) | hub_by_service.get(key, set())
            evaluated = max([len(evaluated_ids), *rule_evaluated.get(key + ":count", set())] or [0])
            # Some services (e.g. CloudTrail) carry no resource IDs in CUR; their unit is the account.
            total = s["resources_total"] or (s["accounts"] if key in UNIT_IS_ACCOUNT else 0)
            if key in UNIT_IS_ACCOUNT and not s["resources_total"]:
                s = {**s, "resources_total": total, "resource_unit": "accounts"}
            evaluated = min(evaluated, total) if total else evaluated
            units = rule_evaluated.get(key + ":units")
            if units:
                # Rules evaluated per account and Region (CloudWatch): coverage counts account–Region pairs, not log groups.
                total = evaluated = len(units)
                s = {**s, "resources_total": total, "resource_unit": "account-Regions"}
            has_logic = key in TAB_SERVICES or key in checked_services
            service_rules = [c for c in catalogue if c["service"] == key and c["category"] != "governance"]
            last = max([d for d in [*(r.get("last_evaluated") for r in items), dates["cur"] if has_logic and evaluated else None] if d] or [None])
            rows.append({**s, "resources_evaluated": evaluated, "recommendation_count": len(items),
                         "potential_monthly_savings_usd": round(sum(r["monthly_savings_usd"] for r in resource_items if r["counted"]), 2),
                         "coverage_pct": round(min(evaluated, total) / total * 100, 1) if total and has_logic else None,
                         "last_evaluated": last, "has_logic": has_logic,
                         "catalogue_rules": len(service_rules), "rules_evaluated": sum(1 for c in service_rules if c["evaluated"])})
            if self.family_components.get(key):
                counts = {}
                for r in items:
                    counts[r.get("component")] = counts.get(r.get("component"), 0) + 1
                rows[-1]["components"] = [{**c, "recommendation_count": counts.pop(c["label"], 0)} for c in self.family_components[key]]
                rows[-1]["components"] += [{"key": "general", "label": label, "monthly_cost_usd": None, "recommendation_count": n}
                                           for label, n in counts.items() if label]
        rows.sort(key=lambda r: (-(r["monthly_cost_usd"] or 0), r["key"]))
        tabs = [{"key": r["key"], "label": r["label"], "recommendation_count": r["recommendation_count"]}
                for r in rows if (r["has_logic"] or r["catalogue_rules"]) and (r["monthly_cost_usd"] or r["recommendation_count"])]
        implemented = sorted(c["id"] for c in catalogue if c["evaluated"])
        commitment_total = None
        if commitments:
            best_sp = max((o["estimated_monthly_savings_usd"] or 0 for o in commitments["savings_plans"]["purchase_options"]), default=0)
            ri = sum(s["estimated_monthly_savings_usd"] or 0 for s in commitments["reservations"]["services"])
            commitment_total = {"best_single_savings_plan_usd": round(best_sp, 2), "reservations_usd": round(ri, 2)}
        return {
            "state": "ok", "version": 2, "generated": date.today().isoformat(),
            "window": {"start": str(window["start"]), "end": str(window["through"])},
            "services": rows, "tabs": tabs, "recommendations": recs,
            "totals": {"potential_monthly_savings_usd": round(sum(r["potential_monthly_savings_usd"] for r in rows), 2),
                       "recommendation_count": len(recs), "aws_native": sum(1 for r in recs if r["source_type"] == "aws_native"),
                       "costlens_rules": sum(1 for r in recs if r["source_type"] == "costlens_rule"),
                       "monthly_cost_usd": round(sum(r["monthly_cost_usd"] or 0 for r in rows), 2), "commitments": commitment_total},
            "commitments": commitments,
            "hub_commitment_options": {"count": int(hub_commitments.get("n") or 0), "snapshot_date": hub_commitments.get("d"),
                                       "note": "Cost Optimization Hub also lists commitment options; the Commitments view uses Cost Explorer directly."},
            "sources": {"cur_through": dates["cur"], "cost_optimization_hub": dates["hub"], "storage_lens": dates["storage_lens"],
                        "compute_optimizer": max([r.get("last_evaluated") or "" for r in recs if r["recommendation_source"].startswith("AWS Compute")] or [""]) or None},
            "catalogue": {"rules": len(catalogue), "implemented": implemented, "source": self.catalogue.source, "digest": self.catalogue.digest,
                          "by_service": {k: [c for c in catalogue if c["service"] == k and c["category"] != "governance"] for k in {c["service"] for c in catalogue}}},
            "method": {"Source A": "AWS Cost Optimization Hub, AWS Compute Optimizer and AWS Cost Explorer, as reported by AWS.",
                       "Source B": "CostLens rules from the AWS_cost_Optimization catalogue, evaluated only with connected evidence and only where AWS has no recommendation for the resource.",
                       "Rules": (f"DynamoDB table {self.catalogue.source['table']} ({len(catalogue)} rules): text, enabled flag and thresholds per rule."
                                 if self.catalogue.source.get("type") == "dynamodb" else
                                 f"Rules from {self.catalogue.source.get('type')} ({len(catalogue)} rules): text, enabled flag and thresholds per rule."),
                       "Savings": "Each resource counts once (largest estimate). Commitments are shown separately and never added to resource savings.",
                       "Changes": "CostLens never changes resources. A Savings Plan is bought only when an administrator confirms it on the Commitments page."}}


UNIT_IS_ACCOUNT = {"cloudtrail"}

# Billed-but-unused checks: rule -> (lower-case product code, billed usage types, used usage type, threshold parameter).
IDLE_CHECKS = {
    "kms-delete-unused-customer-keys": ("awskms", ["%KMS-Keys"], "%KMS-Requests", "max_requests_30d"),
    "waf-remove-unused-webacls-rules": ("awswaf", ["%WebACLV2", "%RuleV2"], "%RequestV2%", "max_requests_30d"),
    "secretsmanager-delete-unused-secrets": ("awssecretsmanager", ["%SecretsManager-Secrets"], "%APIRequest%", "max_requests_30d"),
    "networkfirewall-inactive-firewall": ("awsnetworkfirewall", ["%Endpoint-Hour"], "%Traffic-GB-Processed", "max_gb_processed_30d"),
}
IDLE_TEXT = {
    "kms-delete-unused-customer-keys": dict(
        type="KMS customer managed key", action="Disable, then schedule deletion", title="KMS key without requests in 30 days: {name}",
        logic="Key billed ${cost:.2f} in 30 days with {used:,.0f} cryptographic requests (at most {limit:g}).",
        savings="Monthly key charge", name=lambda arn: arn.rsplit("/", 1)[-1], risk="high", confidence="medium",
        why="No requests in 30 days; a key used rarely (for example to decrypt old backups) still looks unused, and deleted keys cannot decrypt data"),
    "waf-remove-unused-webacls-rules": dict(
        type="WAF web ACL", action="Delete the web ACL (or associate it)", title="WAF web ACL without requests in 30 days: {name}",
        logic="Web ACL and rule charges ${cost:.2f} in 30 days with {used:,.0f} requests inspected (at most {limit:g}).",
        savings="Web ACL and rule charges", name=lambda arn: arn.split("/")[-2] if arn.count("/") >= 2 else arn, risk="low", confidence="high",
        why="A web ACL inspects requests only when associated with a resource; none were billed"),
    "secretsmanager-delete-unused-secrets": dict(
        type="Secrets Manager secret", action="Delete the secret after confirming no consumer", title="Secret without API calls in 30 days: {name}",
        logic="Secret billed ${cost:.2f} in 30 days with {used:,.0f} API requests (at most {limit:g}).",
        savings="Monthly secret charge", name=lambda arn: arn.split(":secret:")[-1], risk="medium", confidence="low",
        why="No API calls in 30 days; AWS Config flags secrets after 90 days unused, which a 30-day CUR window cannot show"),
    "networkfirewall-inactive-firewall": dict(
        type="Network Firewall", action="Delete the firewall or remove unused endpoints", title="Network Firewall without traffic: {name}",
        logic="Endpoint hours billed ${cost:.2f} in 30 days with {used:,.2f} GB processed (at most {limit:g} GB).",
        savings="Firewall endpoint-hour charges", name=lambda arn: arn.rsplit("/", 1)[-1], risk="medium", confidence="medium",
        why="CUR shows no processed traffic; routing was not inspected"),
}


def _opportunity(r):
    """A recommendation as the Actions workflow expects it: exact money, and an amount only where the report counts it."""
    savings = r.get("monthly_savings_usd")
    plan = [r["action"], r.get("logic"), r.get("savings_note")]
    return {"id": r["id"], "account_id": r["account_id"], "region": r.get("region") or "", "service": r["service"], "resource_id": r.get("resource_id") or "",
            "title": r["title"], "action": r["action"], "recommended": r.get("recommended") or "",
            "savings_nanos": int(Decimal(str(savings)) * 1_000_000_000) if savings is not None else None, "counted": bool(r["counted"]),
            "action_plan": "\n".join(str(p) for p in plan if p), "risks": [f"Risk: {r['risk']}"] if r.get("risk") else [], "blockers": [],
            "source": r.get("recommendation_source"), "evidence_source": r.get("evidence_source") or [], "last_evaluated": r.get("last_evaluated")}


def common(report):
    """What every view of the report carries."""
    base = {k: report[k] for k in ("state", "version", "generated", "window", "tabs", "totals", "sources", "notes", "method")}
    return {**base, **{k: report[k] for k in ("cloud", "currency") if k in report}}  # the Azure report says its cloud and currency


def view(report, name="overview"):
    """A bounded slice of the report for one UI view (keeps tool responses well under 1 MB)."""
    if report.get("state") != "ok":
        return report
    if name == "waste":  # what the open recommendations would remove, asked before a commitment is bought
        from . import waste_first
        return {"state": report["state"], **waste_first.view(report)}
    base = common(report)
    if name == "idle" or name.startswith("idle:"):  # what costs money while doing nothing, by kind of service
        from . import optimize_idle
        found = optimize_idle.view(report, name[5:])
        shown, rule_plain = _compact(found["recommendations"])
        return _bounded({**base, **found, "recommendations": shown, "rule_plain": rule_plain}, "recommendations")
    if name in ("overview", "all", "") or name.startswith(("section:", "service:")):
        base["sections"] = optimize_sections.build(report)
    if name.startswith("section:"):
        section = next((s for s in base["sections"] if s["id"] == name[8:]), None)
        if section is None:
            raise ValueError("unknown optimization view")
        items = sorted((r for r in report["recommendations"] if (r.get("section") or optimize_sections.place(r["service"], r.get("component"))) == section["id"]),
                       key=lambda r: (-(r.get("monthly_savings_usd") or 0), -(r.get("current_monthly_cost_usd") or 0), r["id"]))
        return _bounded({**base, "view": "section", "section": section, "recommendations": items[:200], "total_recommendations": len(items)}, "recommendations")
    if name in ("overview", "all", ""):
        top = sorted((r for r in report["recommendations"] if r["counted"]), key=lambda r: -(r["monthly_savings_usd"] or 0))[:15]
        commitments = report.get("commitments") or {}
        return {**base, "view": "overview", "services": report["services"], "top_recommendations": top,
                "commitments_summary": {"savings_plans": (commitments.get("savings_plans") or {}).get("current"),
                                        "reservations": (commitments.get("reservations") or {}).get("current"),
                                        "best": report["totals"]["commitments"], "cost_explorer": commitments.get("cost_explorer")}}
    if name == "actions":
        rows = sorted((r for r in report["recommendations"] if r.get("kind", "resource") == "resource" and not r.get("alternative_to")),
                      key=lambda r: (-(r.get("monthly_savings_usd") or 0), -(r.get("current_monthly_cost_usd") or 0), r["id"]))
        return _bounded({**base, "view": "actions", "source_snapshot_as_of": (report.get("window") or {}).get("end"),
                         "opportunities": [_opportunity(r) for r in rows[:400]]}, "opportunities")
    if name == "commitments":
        rds_rule = [r for r in report["recommendations"] if r.get("rule_id") == "rds-reservation-coverage"]
        return {**base, "view": "commitments", "commitments": report.get("commitments"), "rules": rds_rule,
                "hub_commitment_options": report["hub_commitment_options"]}
    if name == "governance":
        g = report.get("governance") or {"findings": [], "rules": []}
        by_service = {}
        for c in g["rules"]:
            by_service.setdefault(c["service"], []).append(c)
        findings, rule_plain = _compact(g["findings"][:400])
        return _bounded({**base, "view": "governance", "findings": findings, "rule_plain": rule_plain, "rules_by_service": by_service,
                         "rules_source": report["catalogue"].get("source")}, "findings")
    key = name.removeprefix("service:")
    row = next((s for s in report["services"] if s["key"] == key), None)
    if row is None:
        raise ValueError("unknown optimization view")
    items = sorted((r for r in report["recommendations"] if r["service"] == key),
                   key=lambda r: (-(r.get("monthly_savings_usd") or 0), -(r.get("current_monthly_cost_usd") or 0), r["id"]))
    rules = report["catalogue"]["by_service"].get(key, [])
    shown, rule_plain = _compact(items[:400])
    return _bounded({**base, "view": "service", "service": row, "recommendations": shown, "rule_plain": rule_plain,
                     "truncated": len(items) > 400, "total_recommendations": len(items),
                     "rules_evaluated": [c for c in rules if c["evaluated"]],
                     "rules_not_evaluated": [c for c in rules if not c["evaluated"]],
                     "rules_source": report["catalogue"].get("source"),
                     "message": None if items else "No optimization opportunities currently identified."}, "recommendations")


VIEW_MAX_BYTES = 800_000


def _compact(items):
    """The plain-English text is the same for every finding of a rule: send it once per rule, not once per finding."""
    plain, out = {}, []
    for r in items:
        r = dict(r)
        text = r.pop("plain", None)
        r.pop("technical_test", None)
        if text and r.get("rule_id"):
            plain[r["rule_id"]] = text
        out.append(r)
    return out, plain


def _bounded(view, field):
    """Keep a view under VIEW_MAX_BYTES (the Gateway and runtime responses are limited to about 1 MB) by trimming its longest list."""
    import json
    while len(json.dumps(view, default=str)) > VIEW_MAX_BYTES and len(view[field]) > 20:
        view = {**view, field: view[field][: int(len(view[field]) * 0.8)], "truncated": True}
    return view
