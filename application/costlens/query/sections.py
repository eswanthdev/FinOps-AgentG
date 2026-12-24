"""Sections of the What-if page: Compute, Storage, Network and so on, and the groups inside each, such as Servers or Disks.

A large bill has thousands of resources, so the page first shows what each section costs and then reads one section at a time.
Every billing line has one place. All lines of a resource get the same one: the data transfer of a server belongs to the server.
The same rules run in Athena and in Python. They only decide where an item is shown, never what it costs.
Azure has its own rules over "service|meter|resource ID": the resource type in the ID decides the group, the service the section.
"""
from __future__ import annotations

import re

from .athena import _literal

SECTIONS = {"compute": "Compute", "storage": "Storage", "network": "Network", "databases": "Databases", "ai": "AI", "monitoring": "Monitoring", "security": "Security",
            "analytics": "Analytics", "other": "Other"}

# (section, group, pattern over "service|usage type|resource"). The first match counts. Without a group, the service is the group.
RULES = [
    ("storage", "Disk snapshots", r"^AmazonEC2\|([^|]*EBS:Snapshot|[^|]*\|.*snap-)"),
    ("storage", "Disks", r"^AmazonEC2\|([^|]*EBS:|[^|]*\|(.*[:/])?vol-)"),
    ("compute", "Servers", r"^AmazonEC2\|[^|]*\|(.*[:/])?i-[0-9a-f]"),
    ("network", "NAT gateways", r"^Amazon(EC2|VPC)\|.*nat-?gateway"),
    ("network", "Load balancers", r"^(AWSELB|ElasticLoadBalancing|AmazonEC2\|[^|]*(LoadBalancer|LCUUsage))"),
    ("network", "Public IP addresses", r"^Amazon(EC2|VPC)\|[^|]*(PublicIPv4|ElasticIP)"),
    ("network", "VPC endpoints", r"^Amazon(EC2|VPC)\|.*(VpcEndpoint|vpce-|vpc-endpoint)"),
    ("network", "VPN and transit gateways", r"^Amazon(EC2|VPC)\|.*(VPN|Transit-?Gateway)"),
    ("network", "Data transfer", r"^(AWSDataTransfer|Amazon(EC2|VPC)\|[^|]*(DataTransfer|(In|Out)-Bytes))"),
    ("network", "", r"^[^|]*(AmazonVPC|ApiGateway|Route53|CloudFront|DirectConnect|GlobalAccelerator|NetworkFirewall|VpcLattice|AppMesh|CloudMap|AWSCloudWAN)"),
    ("ai", "AI agents", r"^[^|]*BedrockAgentCore"),
    ("ai", "AI models", r"^[^|]*Bedrock"),
    ("ai", "", r"^([^|]*(SageMaker|Kiro|Comprehend|Rekognition|Textract|Transcribe|Polly|AmazonTranslate|AmazonLex|Personalize|Kendra)|AmazonQ(Developer|Business)?\|)"),
    ("monitoring", "", r"^[^|]*(CloudWatch|CloudTrail|AWSConfig|XRay|Grafana|Prometheus|SystemsManager)"),
    ("security", "Encryption keys", r"^awskms"),
    ("security", "", r"^[^|]*(GuardDuty|SecurityHub|Inspector|Macie|awswaf|Shield|SecretsManager|Detective|Cognito|CertificateManager|Cryptography|CloudHSM|SecurityLake|DirectoryService|AuditManager|FirewallManager)"),
    ("databases", "Database snapshots", r"^Amazon(RDS|DocDB|Neptune)\|[^|]*\|.*snapshot:"),
    ("databases", "Databases", r"^Amazon(RDS|DocDB|Neptune)"),
    ("databases", "DynamoDB tables", r"^AmazonDynamoDB"),
    ("databases", "Caches", r"^Amazon(ElastiCache|MemoryDB|DAX)"),
    ("databases", "", r"^[^|]*(Timestream|AmazonMCS|DatabaseMigration|AuroraDSQL)"),
    ("analytics", "", r"^[^|]*(Athena|Redshift|AWSGlue|ElasticMapReduce|Kinesis|AmazonMSK|AmazonES\||OpenSearch|QuickSight|LakeFormation|DataZone)"),
    ("storage", "S3 buckets", r"^AmazonS3"),
    ("storage", "File systems", r"^Amazon(EFS|ElasticFileSystem|FSx)"),
    ("storage", "Backups", r"^AWSBackup"),
    ("storage", "Container images", r"^AmazonECR"),
    ("storage", "", r"^[^|]*(Glacier|StorageGateway)"),
    ("compute", "Functions", r"^AWSLambda"),
    ("compute", "Containers", r"^(AmazonECS|AWSAppRunner)"),
    ("compute", "Kubernetes clusters", r"^AmazonEKS"),
    ("compute", "Servers", r"^AmazonEC2"),
    ("compute", "", r"^[^|]*(Lightsail|ElasticBeanstalk|AWSBatch|AWSOutposts)"),
    ("other", "", r""),
]
# Azure: (section, group, pattern over "service|meter|resource ID"). The resource type in the ID names the group; otherwise the service
# decides the section, by the same words as Optimize for Azure (azure_optimize.SECTION_RULES).
def _azure_rules():
    from .azure_optimize import SECTION_RULES
    typed = [
        ("compute", "Virtual machines", r"^Virtual Machines[^|]*\|.*/microsoft\.compute/virtualmachines(scalesets)?/"),
        ("storage", "Disk snapshots", r"/microsoft\.compute/snapshots/"),
        ("storage", "Disks", r"/microsoft\.compute/disks/"),
        ("network", "Public IP addresses", r"/microsoft\.network/publicipaddresses/"),
        ("network", "Load balancers", r"/microsoft\.network/loadbalancers/"),
        ("network", "Application gateways", r"/microsoft\.network/applicationgateways/"),
        ("network", "NAT gateways", r"/microsoft\.network/natgateways/"),
        ("network", "VPN gateways", r"/microsoft\.network/virtualnetworkgateways/"),
        ("network", "Data transfer", r"^Bandwidth\|"),
        ("compute", "App Service plans", r"/microsoft\.web/serverfarms/"),
        ("compute", "Web apps and functions", r"/microsoft\.web/sites/"),
        ("compute", "Kubernetes clusters", r"/microsoft\.containerservice/managedclusters/"),
        ("compute", "Container apps", r"/microsoft\.app/"),
        ("compute", "Container instances", r"/microsoft\.containerinstance/"),
        ("storage", "Container registries", r"/microsoft\.containerregistry/registries/"),
        ("storage", "Storage accounts", r"/microsoft\.storage/storageaccounts/"),
        ("storage", "Backups", r"/microsoft\.recoveryservices/vaults/"),
        ("databases", "SQL databases", r"/microsoft\.sql/"),
        ("databases", "PostgreSQL and MySQL servers", r"/microsoft\.dbfor(postgresql|mysql|mariadb)/"),
        ("databases", "Cosmos DB accounts", r"/microsoft\.documentdb/"),
        ("databases", "Caches", r"/microsoft\.cache/"),
        ("ai", "AI search services", r"/microsoft\.search/searchservices/"),
        ("ai", "AI services", r"/microsoft\.(cognitiveservices|machinelearningservices)/"),
        ("monitoring", "Log Analytics workspaces", r"/microsoft\.operationalinsights/workspaces/"),
        ("monitoring", "Application Insights", r"/microsoft\.insights/components/"),
        ("security", "Key vaults", r"/microsoft\.keyvault/vaults/"),
    ]
    by_service = [(section, "", r"^[^|]*(" + pattern.replace("^storage$|", "") + ")") for section, pattern in SECTION_RULES]
    return typed + by_service + [("other", "", r"")]


AZURE_RULES = _azure_rules()


# Google Cloud: the same, over "service|SKU|resource ID". The kind in the resource path names the group; otherwise the service.
GCP_RULES = [
    ("storage", "Disk snapshots", r"^Compute Engine\|[^|]*snapshot|/snapshots/"),
    ("network", "IP addresses", r"^Compute Engine\|[^|]*(static ip|external ip|ip address)|/addresses/"),
    ("storage", "Disks", r"^Compute Engine\|[^|]*(pd capacity|pd snapshot|balanced pd|ssd backed pd|hyperdisk|storage pd)|/disks/"),
    ("compute", "VMs", r"^Compute Engine\|.*(/instances/|instance core|instance ram|predefined|custom|core running|ram running)"),
    ("storage", "Images", r"/images/"),
    ("network", "Data transfer", r"^(Compute Engine|Networking)\|[^|]*(egress|ingress|network inter|internet)"),
    ("network", "Load balancers", r"^Networking\|[^|]*(load balanc|forwarding rule)"),
    ("network", "NAT gateways", r"^Networking\|[^|]*nat"),
    ("compute", "Kubernetes clusters", r"^(Kubernetes Engine|GKE)"),
    ("compute", "Cloud Run services", r"^Cloud Run"),
    ("compute", "Functions", r"^Cloud (Run )?Functions"),
    ("compute", "App Engine apps", r"^App Engine"),
    ("storage", "Cloud Storage buckets", r"^Cloud Storage"),
    ("storage", "Container registries", r"^(Artifact Registry|Container Registry)"),
    ("databases", "Cloud SQL instances", r"^Cloud SQL"),
    ("databases", "Databases", r"^(AlloyDB|Cloud Spanner|Cloud Bigtable|Cloud Firestore|Firestore|Datastore)"),
    ("databases", "Caches", r"^(Cloud )?Memorystore"),
    ("databases", "BigQuery", r"^BigQuery"),
    ("ai", "AI models", r"^(Vertex AI|Gemini|Generative AI|Cloud AI|Document AI|Cloud Vision|Speech|Cloud Natural Language|Translat)"),
    ("monitoring", "Logs", r"^Cloud Logging"),
    ("monitoring", "Monitoring", r"^(Cloud Monitoring|Cloud Trace|Stackdriver)"),
    ("security", "Keys and secrets", r"^(Cloud Key Management|Secret Manager|Cloud KMS)"),
    ("security", "Security services", r"^(Security Command Center|Cloud Armor|Identity)"),
    ("network", "", r"^(Networking|Cloud DNS|Cloud CDN|Network)"),
    ("compute", "", r"^Compute Engine"),
    ("other", "", r""),
]


def _rules():
    from ..clouds import is_azure, is_gcp
    return AZURE_RULES if is_azure() else GCP_RULES if is_gcp() else RULES


# Other words for a group in a question.
WORDS = {"Servers": r"servers?|instances?|machines?|vms?|ec2", "S3 buckets": r"(?:s3 )?buckets?|s3(?! (?:ia|standard))", "Disks": r"disks?|volumes?", "Disk snapshots": r"(?:disk |ebs )?snapshots?", "Functions": r"functions?|lambdas?",
         "Public IP addresses": r"(?:public |elastic )?ips?(?: address(?:es)?)?", "AI models": r"(?:ai )?models?", "AI agents": r"(?:ai )?agents?|agent ?core", "Encryption keys": r"(?:encryption |kms )?keys?", "Databases": r"databases?|rds",
         "Kubernetes clusters": r"(?:kubernetes |eks |aks )?clusters?|kubernetes|aks", "VPN and transit gateways": r"vpns?|transit gateways?",
         "Virtual machines": r"(?:virtual )?machines?|vms?|servers?", "App Service plans": r"(?:app service )?plans?", "Web apps and functions": r"(?:web )?apps?|functions?",
         "Storage accounts": r"storage accounts?", "Container registries": r"(?:container )?registr(?:y|ies)|acr", "AI search services": r"(?:ai |cognitive )?search(?: services?)?",
         "Log Analytics workspaces": r"log analytics|workspaces?|logs?", "SQL databases": r"(?:sql )?databases?",
         "VMs": r"vms?|(?:virtual )?machines?|instances?|servers?|compute engine", "Cloud Storage buckets": r"(?:storage )?buckets?|gcs|cloud storage",
         "Cloud SQL instances": r"cloud sql|(?:sql )?databases?", "Cloud Run services": r"cloud run|run services?", "IP addresses": r"(?:static |external )?ips?(?: address(?:es)?)?"}
KIND = re.compile(r"[A-Za-z0-9][A-Za-z0-9 ._-]{0,79}")
FIND = re.compile(r"[a-z0-9][a-z0-9 _.:/@+=-]{0,79}")


def place(service: str, usage_type: str, resource: str) -> tuple[str, str]:
    """(section, group) of a billing line."""
    text = f"{service}|{usage_type}|{resource}"
    return next((s, g or service) for s, g, pattern in _rules() if re.search(pattern, text, re.I))


def sql(service: str, usage_type: str, resource: str) -> str:
    """The same in Athena, as 'section/group'."""
    text = f"concat({service}, '|', {usage_type}, '|', {resource})"
    whens = " ".join(f"WHEN regexp_like({text}, {_literal('(?i)' + p)}) THEN " + (_literal(f"{s}/{g}") if g else f"concat({_literal(s + '/')}, {service})") for s, g, p in _rules()[:-1])
    return f"CASE {whens} ELSE concat('other/', {service}) END"


def narrow(section: str, kind: str, place_sql: str) -> str:
    """The part of an Athena WHERE clause that keeps one section, or one group of it."""
    if not section:
        return ""
    return f" AND {place_sql} = {_literal(f'{section}/{kind}')}" if kind else f" AND {place_sql} LIKE {_literal(section + '/%')}"


def label(kind: str) -> str:
    from .whatif import service_name
    return kind if any(kind == g for _, g, _ in _rules()) else service_name(kind)


def subject(section: str, kind: str, find: str = "") -> str:
    """The section in words, to follow 'stop'."""
    if find:
        return f'everything named "{find}" in {label(kind) if kind else SECTIONS[section]}'
    if not kind:
        return f"everything in {SECTIONS[section]}"
    name = label(kind)
    return "all " + (name if name[:2].isupper() or name.startswith("Dynamo") else name[0].lower() + name[1:]) if name == kind else name


def named(section: str, kinds: list[str], text: str) -> str:
    """The group of this section that a question names, or an empty text. The longest name counts."""
    best = ("", 0)
    for kind in dict.fromkeys([*(g for s, g, _ in _rules() if s == section and g), *kinds]):
        m = re.search(rf"(?<![a-z0-9-])(?:{WORDS.get(kind) or re.escape(label(kind).lower()) + 's?'})(?![a-z0-9-])", text)
        if m and len(m[0]) > best[1]:
            best = (kind, len(m[0]))
    return best[0]


def overview(rows: list[dict], latest: str | None) -> dict:
    """Every section with its monthly cost, the number of items and its groups. Rows: place, items, now in nano-USD."""
    from .whatif import _money
    found = {s: {"id": s, "name": name, "nanos": 0, "items": 0, "kinds": []} for s, name in SECTIONS.items()}
    for r in sorted(rows, key=lambda r: (-r["now"], r["place"])):
        section, kind = r["place"].split("/", 1)
        s = found[section]
        s["nanos"] += r["now"]
        s["items"] += r["items"]
        s["kinds"].append({"id": kind, "name": label(kind), "items": r["items"], "now": _money(r["now"])})
    largest = max((s["nanos"] for s in found.values()), default=0)
    return {"status": "ok" if latest else "no_data", "data_through": latest, "total": _money(sum(s["nanos"] for s in found.values())), "items": sum(s["items"] for s in found.values()),
            "sections": [{**{k: v for k, v in s.items() if k != "nanos"}, "now": _money(s["nanos"]),
                          "level": max(s["nanos"], 0) * 1000 // largest if largest > 0 else 0} for s in found.values()]}  # level: the size on the map, 1000 for the largest
