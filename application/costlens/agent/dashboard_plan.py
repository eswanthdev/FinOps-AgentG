"""Turn an AWS cost question into a live dashboard plan. No model and no billing query runs here.

The plan is a list of widgets. Each widget holds a validated CostQuery that the browser runs through /api/query, so
scope, limits and exact arithmetic stay where they already are. If a question needs data that is not loaded, or a split
the query engine does not have, the plan says so instead of showing a different answer.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date, timedelta

from ..query.model import MAX_FILTER_VALUES, CostQuery, QueryError, dimension_label, is_dimension, tag_name
from .interpreter import REFINE_START, DeterministicInterpreter, Vocabulary, _add_months, _month_start, find_tag

MAX_QUESTION = 500
DEFAULT_TOP_N = 8
_I = re.I

# Common misspellings in real questions.
_TYPOS = ((r"\bamm?orti?[sz]i?ed\b|\bamoriti[sz]ed\b", "amortized"), (r"\bgatways?\b|\bnatway\b", "gateway"), (r"\bload ?bal[a-z]*\b", "load balancer"),
          (r"\banomo?a?lies\b|\banomaolies\b", "anomalies"), (r"\bfor?cast\b", "forecast"), (r"\butli[sz]ation\b", "utilization"),
          (r"\bcoverage's\b", "coverage"), (r"\breorces\b", "resources"), (r"\bnatgateway\b", "nat gateway"))

# Data CostLens does not have. (pattern, what is missing, how to connect it)
_UNAVAILABLE = [
    (r"carbon|emission|sustainab", "Carbon emissions", "Connect the AWS carbon footprint export."),
    (r"health events?", "AWS Health events", "Connect AWS Health for the organization."),
    (r"conformance|config rules?|compliance per|\bcompliant\b", "AWS Config compliance results", "Connect an AWS Config aggregator."),
    (r"kubernetes|\bk8s\b|name ?space|\bpods?\b", "Kubernetes pod and namespace cost", "Turn on split cost allocation data in the CUR export."),
    (r"unit economics|per unit\b|per customer|gross margin", "Cost per unit", "CostLens does not hold revenue or usage counts, such as orders or customers."),
    (r"\bsap\b", "SAP cost", "Tag the SAP accounts or resources, then ask for that tag."),
    (r"new feature", "Cost per product feature", "Tag resources with the feature they belong to."),
    (r"licen[cs]e|software ?usage|\bsaas\b", "Software licence usage", "Connect licence or contract records."),
    (r"legal entit|\binc\b.*\bsarl\b|billing entit|market ?place", "The billing or legal entity on each charge",
     "Add the billing entity and legal entity columns to the CostLens data model."),
    (r"running hours|usage time|usage in hours|usage hours|hourly usage|normali[sz]ed hours|instances? per hour|units?-hrs|unit usage|"
     r"\bgb[ -]?/?mo\b|\(gb\b|\bgb per\b|(?:workspaces|daily) count|\bcount per|author users|reader users|duplicate users|effective (?:hourly )?rate|unit cost",
     "Usage quantities such as hours, GB and counts", "CostLens measures cost today. Usage quantity needs to be added to the query engine."),
]

# Other modules already answer these. (pattern, view, label)
_MODULES = [
    (r"\bbudgets?\b|\bbudgeted\b", "budgets", "Budgets & forecasting"),
    (r"forecast|predict|projection|run[- ]?rate", "budgets", "Budgets & forecasting"),
    (r"anomal|unusual|unexpected", "anomalies", "Anomalies"),
    (r"graviton|\bamd\b|processor|prev(?:ious)? gen|right-?si[sz]|(?:over|under)-?provisioned|under-?utili[sz]|idle|unassociated|unattached|"
     r"gp2 to gp3|waste|incomplete multi ?part|optimi[sz]|low traffic|below \d+% of baseline|reduce .*cost|oldest instances", "optimize", "Optimize"),
    (r"savings? plans?|\bsp'?s?\b|\bris?\b|\bri'?s\b|reserv\w*|\bri_sp\b|commitment|on-?demand coverage|spot coverage|"
     r"\bsavings?\b|covered usage", "commitments", "Commitments"),
    (r"guard ?rails?|\bscps?\b|governance|\bpolic(?:y|ies)\b|\bviolations?\b|\bcomplian\w*|non-?complian\w*", "govern", "Govern"),
]
# Questions that name a saving but are really a charge lookup are handled before the modules.
_CHARGES = [
    (r"\btax(?:es)?\b", "Tax", ("Tax",)), (r"\bcredits? (?:(?:we|i|were|was|have|did) )*(?:utili[sz]ed|rec[ei]{0,2}v|got|applied|used?|savings)|(?:aws|total|map|my|our|all|any) credits", "Credits", ("Credit",)),
    (r"\brefunds?\b", "Refunds", ("Refund",)), (r"\bedp\b", "EDP discount", ("EdpDiscount",)),
    (r"bundled discount", "Bundled discount", ("BundledDiscount",)),
    (r"total discounts|discounts, adjustments", "Discounts, credits and refunds", ("EdpDiscount", "PrivateRateDiscount", "BundledDiscount", "Discount", "Credit", "Refund")),
]

# AWS topics: (pattern, label, dimension, value pattern). Matched against values in the loaded bills only.
_S, _U = "service", "usage_type"
_TOPICS = [
    (r"nat[ -]?gateways?|\bnat\b", "NAT gateway", _U, r"NatGateway"),
    (r"transit gateway", "Transit Gateway", _U, r"TransitGateway"),
    (r"direct ?connect", "Direct Connect", _S, r"DirectConnect"),
    (r"\bvpn\b", "VPN", _U, r"VPN"),
    (r"vpc ?peering", "VPC peering", _U, r"VpcPeering"),
    (r"vpc[ -]endpoints?", "VPC endpoints", _U, r"VpcEndpoint"),
    (r"public ?ip(?:v4)?|elastic ?ips?\b|\bip address(?:es)?", "Public IPv4", _U, r"PublicIPv4"),
    (r"inter[ -]?az|inter ?zone", "Inter-AZ traffic", _U, r"DataTransfer-Regional|InterZone"),
    (r"region to internet|data transfer out", "Transfer out to the internet", _U, r"DataTransfer-Out-Bytes"),
    (r"cross region replication", "Cross-Region transfer", _U, r"AWS-Out-Bytes|AWS-In-Bytes"),
    (r"data transfer", "Data transfer", _U, r"DataTransfer|-Out-Bytes|-In-Bytes"),
    (r"load balancers?|\belb\b|\balb\b|\bnlb\b", "Load balancers", _U, r"LoadBalancerUsage|LCUUsage"),
    (r"route ?53", "Route 53", _S, r"Route53"), (r"cloud ?front", "CloudFront", _S, r"CloudFront"),
    (r"ebs volumes? and snapshots?", "EBS volumes and snapshots", _U, r"EBS:"),
    (r"ebs snapshots?|\bsnapshots?\b", "EBS snapshots", _U, r"EBS:Snapshot"),
    (r"\bgp2\b", "gp2 storage", _U, r"gp2|GP2-Storage"),
    (r"provis\w* iops", "Provisioned IOPS", _U, r"PIOPS|VolumeP-IOPS|IO1|IO2"),
    (r"ebs:? ?io|ebs operations", "EBS I/O", _U, r"VolumeIOUsage|VolumeP-IOPS"),
    (r"\bdis[kc]s?\b", "Disks", _U, r"EBS:Volume"),
    (r"\bebs\b|\bvolumes?\b", "EBS", _U, r"EBS:"),
    (r"extended support", "RDS extended support", _U, r"ExtendedSupport"),
    (r"multi-? ?az", "Multi-AZ databases", _U, r"Multi-AZ"),
    (r"aurora", "Aurora", _U, r"Aurora"),
    (r"cpu credits", "EC2 CPU credits", _U, r"CPUCredits"),
    (r"eks control plane", "Fargate and EKS clusters", _U, r"Fargate|perCluster"),
    (r"\bfargate\b", "Fargate", _U, r"Fargate"), (r"spot\b", "Spot instances", _U, r"SpotUsage"),
    (r"transfer acceleration", "S3 Transfer Acceleration", _U, r"AccelDataTransfer|Accelerat"),
    (r"intelligent-? ?tiering", "S3 Intelligent-Tiering", _U, r"-INT-|IntelligentTiering|Monitoring-Automation"),
    (r"\befs and fsx\b", "EFS and FSx", _S, r"ElasticFileSystem|AmazonEFS|FSx"),
    (r"\befs\b", "EFS", _S, r"ElasticFileSystem|AmazonEFS"), (r"\bfsx\b", "FSx", _S, r"FSx"),
    (r"storage fs\b", "File storage", _S, r"EFS|FSx|ElasticFileSystem"),
    (r"\bbackups?\b", "AWS Backup", _S, r"AWSBackup"), (r"\bs3\b|\bbuckets?\b|glacier", "S3", _S, r"AmazonS3|Glacier"),
    (r"database storage", "Database storage", _U, r"RDS:.*Storage|Aurora:StorageUsage"),
    (r"\brds\b", "RDS", _S, r"AmazonRDS"), (r"dynamo ?(?:db)?|cost per table", "DynamoDB", _S, r"DynamoDB"),
    (r"elasti ?cache", "ElastiCache", _S, r"ElastiCache"), (r"redshift", "Redshift", _S, r"Redshift"),
    (r"open ?search|elastic ?search", "OpenSearch", _S, r"AmazonES|OpenSearch"),
    (r"kinesis", "Kinesis", _S, r"Kinesis"), (r"\bmsk\b", "MSK", _S, r"MSK"),
    (r"\blambda\b", "Lambda", _S, r"AWSLambda"), (r"\beks\b", "EKS", _S, r"AmazonEKS"), (r"\becs\b", "ECS", _S, r"AmazonECS"),
    (r"cloud ?watch", "CloudWatch", _S, r"CloudWatch"), (r"cloud ?trail", "CloudTrail", _S, r"CloudTrail"),
    (r"aws config|\bconfig (?:usage|cost)", "AWS Config", _S, r"AWSConfig"),
    (r"quick ?sight", "QuickSight", _S, r"QuickSight"), (r"guard ?duty", "GuardDuty", _S, r"GuardDuty"),
    (r"work ?spaces?\b", "WorkSpaces", _S, r"WorkSpaces"), (r"sage ?maker", "SageMaker", _S, r"SageMaker"),
    (r"bedrock", "Bedrock", _S, r"Bedrock"), (r"amazon q\b", "Amazon Q", _S, r"AmazonQ(?!uick)"),
    (r"\bglue\b", "Glue", _S, r"AWSGlue"), (r"athena", "Athena", _S, r"Athena"), (r"\bkms\b", "KMS", _S, r"kms"), (r"\bwaf\b", "WAF", _S, r"waf"),
    (r"\bec2\b|\binstances?\b", "EC2", _S, r"AmazonEC2"),
    (r"support (?:charges?|cost|plan)", "AWS Support", _S, r"Support"),
]
_FAMILIES = [
    (r"al/ml|ai/ml|ai and ml|\bai\b|machine learning", "AI and machine learning", r"Bedrock|SageMaker|AmazonQ(?!uick)|Comprehend|Rekognition|Textract"),
    (r"\bcomput(?:e|ing)\b", "Compute", r"AmazonEC2|AWSLambda|AmazonECS|AmazonEKS|AppRunner"),
    (r"\bdatabases?\b|\bdbs\b", "Databases", r"AmazonRDS|DynamoDB|ElastiCache|Redshift|DocDB|Neptune|MemoryDB"),
    (r"\bstorage\b", "Storage", r"AmazonS3|Glacier|ElasticFileSystem|AmazonEFS|FSx|AWSBackup"),
    (r"\bnetwork(?:ing|s)?\b", "Networking", r"AmazonVPC|AWSDataTransfer|AWSELB|ElasticLoadBalancing|Route53|CloudFront|DirectConnect"),
    (r"\bsecurity\b", "Security", r"GuardDuty|SecurityHub|Inspector|Macie|kms|waf|Shield|SecretsManager|Detective"),
    (r"\bmonitoring\b|observability", "Monitoring", r"CloudWatch|CloudTrail|AWSConfig|XRay|Grafana|Prometheus"),
]
# The same families on an Azure bill: Azure service names (ServiceName / MeterCategory).
_AZURE_FAMILIES = {
    "AI and machine learning": r"Cognitive|OpenAI|Foundry|Machine Learning|AI Search|Azure AI|Bot Service",
    "Compute": r"Virtual Machines|App Service|Functions|Container Apps|Container Instances|Kubernetes|Batch|Spring Apps|Virtual Machine Scale",
    "Databases": r"SQL|Cosmos|PostgreSQL|MySQL|MariaDB|Redis|Database|Synapse",
    "Storage": r"^Storage$|Storage Accounts?|Backup|Managed Disks|Data Lake|NetApp|File Sync|Container Registry",
    "Networking": r"Virtual Network|Bandwidth|Load Balancer|Application Gateway|VPN|ExpressRoute|Front Door|DNS|NAT Gateway|Network|Traffic Manager|Private Link|CDN",
    "Security": r"Key Vault|Defender|Sentinel|Firewall|DDoS|Security Center",
    "Monitoring": r"Log Analytics|Azure Monitor|Application Insights|Insight and Analytics|Monitor",
}
# ...and on a Google Cloud bill (service.description).
_GCP_FAMILIES = {
    "AI and machine learning": r"Vertex AI|Gemini|Generative|AI Platform|Document AI|Vision|Speech|Translat|Natural Language|Dialogflow|Contact Center AI",
    "Compute": r"Compute Engine|Kubernetes Engine|Cloud Run|Cloud Functions|App Engine|Batch|VMware",
    "Databases": r"Cloud SQL|Spanner|Bigtable|Firestore|Datastore|Memorystore|AlloyDB|BigQuery",
    "Storage": r"Cloud Storage|Filestore|Persistent Disk|Backup|Artifact Registry|Container Registry",
    "Networking": r"Networking|Cloud CDN|Cloud DNS|Load Balanc|Cloud NAT|Interconnect|VPN|Network",
    "Security": r"Security Command|Secret Manager|Cloud KMS|Key Management|Cloud Armor|reCAPTCHA|Identity",
    "Monitoring": r"Cloud Monitoring|Cloud Logging|Stackdriver|Cloud Trace|Operations",
}
_RESOURCE = (r"resources?|resource ids?|buckets?|tables?|functions?|clusters?|volumes?(?! type)|volume details|snapshots?|instances?|db instances?|"
             r"load balancers?|streams?|domains?|work ?spaces?")
_PLURAL_RESOURCE = r"\b(?:buckets|tables|functions|clusters|volumes|streams|domains|instances|snapshots)\b|resource view"
_DIMS = [
    ("line_item_type", r"charge ?types?|transaction ?types?|line ?item ?types?|purchase options?|pricing models?|lease types?(?:/allocation)?"),
    ("usage_type", r"usage ?types?(?: groups?)?|volume ?types?|usage family|type"),
    ("account", r"accounts?(?: names?)?"), ("region", r"regions?|geographical area"),
    ("service", r"services?(?: categor(?:y|ies))?|products? categor(?:y|ies)"),
    ("instance_type", r"instance (?:famil(?:y|ies)|types?|sizes?|class(?:es)?)"), ("operation", r"(?:api )?operations?"),
    ("model", r"(?:ai |bedrock |foundation |llm )?models?"), ("caller", r"(?:ai |bedrock )?callers?|iam (?:principals?|roles?|users?|identit(?:y|ies))"),
]
# The same splits in Azure words, read only in the Azure workspace (account is the subscription, region the location).
_AZURE_DIMS = [("resource_group", r"resource ?groups?"), ("account", r"subscriptions?(?: names?)?"), ("region", r"(?:azure )?locations?"),
               ("operation", r"meter sub ?categor(?:y|ies)"), ("service", r"meter categor(?:y|ies)"), ("usage_type", r"meters?(?: names?)?")]
_GCP_DIMS = [("account", r"(?:gcp |google cloud )?projects?(?: names?| ids?)?"), ("region", r"(?:gcp )?locations?|zones?"),
             ("usage_type", r"skus?(?: names?)?"), ("line_item_type", r"cost types?"), ("operation", r"pricing models?")]
_TAGS = [(r"environments?|envs?", ("env", "environment", "stage"), "environment"), (r"teams?|owners?|business owners?", ("team", "owner"), "team or owner"),
         (r"products?", ("product", "app", "application"), "product"), (r"projects?", ("project",), "project"),
         (r"applications?|apps?", ("app", "application"), "application"),
         (r"business units?|\bbus?\b|opcos?", ("bu", "business_unit", "businessunit", "department"), "business unit"),
         (r"cost cent(?:er|re)s?(?: category)?", ("cost_center", "costcenter", "cost-center"), "cost center")]
# Splits a customer may ask for that a CostQuery cannot do yet.
_NO_SPLIT = [(r"storage (?:class|tier)", "storage class"), (r"\bengines?\b", "database engine"), (r"single-? ?az", "Single-AZ or Multi-AZ"),
             (r"exceeded \$?\d+", "a daily threshold"),
             (r"running mode|per bundle|operating system", "WorkSpaces attribute"), (r"tenancy", "tenancy"), (r"cost allocated fairly|allocated fairly", "shared cost")]
_PER = r"\b(?:by|per|across|each|and|based on|which|most popular|/)\s*(?:the |all |aws )?(?:top \d+ )?(?:{0})\b|\b(?:{0})[ -](?:wise|level|breakdown|split)\b|\btop[ -]?\d* ?(?:spending |untagged |aws )?(?:[a-z0-9]+ )?(?:{0})\b|" \
       r"\bcosts? of (?:all )?(?:the )?(?:{0})\b|\b(?:{0}) (?:list|in terms of)\b|\bevery (?:{0})\b"
_SPLIT_COST = r"|\b(?:{0}) (?:costs?|spend|trends?)\b"


def _cloud() -> str:
    from ..clouds import name
    return name()


def _clean(question: str) -> str:
    text = re.sub(r"\s+", " ", question.strip().lower())
    for pattern, fixed in _TYPOS:
        text = re.sub(pattern, fixed, text)
    return text


def _has(pattern: str, text: str) -> bool:
    return re.search(pattern, text, _I) is not None


def _values(vocab: Vocabulary, dimension: str, pattern: str) -> list[str]:
    return [v for v in (vocab.services if dimension == "service" else vocab.usage_types) if re.search(pattern, v, _I)][:MAX_FILTER_VALUES]


def _topic(text: str, vocab: Vocabulary) -> tuple[str, dict, bool] | None:
    """(label, filters, found in the bill). The most specific topic comes first in the table."""
    for pattern, label, dimension, values in _TOPICS:
        if _has(pattern, text):
            found = _values(vocab, dimension, values)
            return label, ({dimension: found} if found else {}), bool(found)
    from ..clouds import is_azure
    for pattern, label, values in _FAMILIES:
        if _has(pattern, text):
            from ..clouds import is_gcp
            found = _values(vocab, "service", _AZURE_FAMILIES.get(label, "(?!)") if is_azure() else _GCP_FAMILIES.get(label, "(?!)") if is_gcp() else values)
            return label, ({"service": found} if found else {}), bool(found)
    return None


def _tag_key(vocab: Vocabulary, names: tuple[str, ...]) -> str | None:
    made = next((n for n in names if n in vocab.virtual), None)
    key = find_tag(vocab, names)
    return "vtag:" + made if made else "tag:" + key if key else None


def _dimensions(text: str, vocab: Vocabulary, notes: list[str]) -> list[str]:
    from ..clouds import is_azure, is_gcp
    found = []
    for dimension, words in (_AZURE_DIMS + _DIMS if is_azure() else _GCP_DIMS + _DIMS if is_gcp() else _DIMS):
        m = re.search((_PER + _SPLIT_COST).format(words), text)
        if m:
            found.append((m.start(), dimension))
    if "accounts and regions" in text:
        found += [(0, "account"), (1, "region")]
    if "services used" in text:
        found.append((0, "service"))
    if "regions where" in text:
        found.append((0, "region"))
    if re.search(r"\busage types?\b", text):
        found.append((len(text), "usage_type"))
    for words, names, label in ([t for t in _TAGS if t[2] != "project"] if is_gcp() else _TAGS):  # a GCP project is the account
        m = re.search(_PER.format(words), text)
        if m:
            key = _tag_key(vocab, names)
            if key:
                found.append((m.start(), key))
            else:
                notes.append(f"No {label} tag is active in your bills, so cost cannot be split by {label}. Activate that cost allocation tag to use it.")
    for key in vocab.virtual:
        m = re.search(_PER.format(re.escape(key.replace("_", " ")) + "s?"), text)
        if m:
            found.append((m.start(), "vtag:" + key))
    m = re.search(_PER.format(_RESOURCE), text)
    if m and (m.start(), "resource_group") not in found:  # "by resource group" is not "by resource"
        found.append((m.start(), "resource"))
    out = []
    for _, dimension in sorted(found):
        if dimension not in out:
            out.append(dimension)
    return out


def _time(text: str, today: date, understood: list[str]) -> tuple[date, date] | None:
    words = {"one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6}
    m = re.search(r"\b(one|two|three|four|five|six|\d{1,2}) months? ago\b", text)
    if m:
        n = words.get(m.group(1)) or int(m.group(1))
        start = _add_months(_month_start(today), -n)
        understood.append(start.strftime("%B %Y"))
        return start, _add_months(start, 1)
    return DeterministicInterpreter()._time(text, today, understood)


def _baseline(start: date, end: date) -> tuple[date, date]:
    """The period just before: whole months against whole months, a part month against the same days of the month before,
    otherwise the same number of days."""
    if start.day == 1 and end.day == 1:
        months = (end.year - start.year) * 12 + end.month - start.month
        return _add_months(start, -months), start
    length = end - start
    if start.day == 1 and (start.year, start.month) == (end.year, end.month):
        before = _add_months(start, -1)
        return before, min(before + length, start)
    return start - length, start


def _next_dimension(used: list[str], filters: dict) -> str:
    for dimension in ("service", "usage_type", "account", "region"):
        if dimension in used or (dimension == "service" and (len(filters.get("service", [])) == 1 or "usage_type" in filters)):
            continue
        if dimension == "usage_type" and not filters:
            continue
        return dimension
    return "resource" if "resource" not in used else "region"


LOOKS = {"trend": ("columns", "heatmap"), "ranked": ("bars", "treemap", "table"), "change": ("bars", "waterfall")}  # chart types of a tile, default first
_ASKED_LOOK = {"heatmap": ("trend", "heatmap"), "treemap": ("ranked", "treemap"), "waterfall": ("change", "waterfall")}
MAX_MORE = 4


def _looks(raw, widgets: list[dict]) -> dict:
    """The chosen chart types, limited to tiles that exist and types they have."""
    types = {w["id"]: w["type"] for w in widgets}
    return {k: v for k, v in (raw if isinstance(raw, dict) else {}).items() if isinstance(v, str) and v in LOOKS.get(types.get(k), ())}


def _ranked(q: CostQuery, base: dict, identity: str, dimension: str) -> dict:
    title, filters = f"Cost by {dimension_label(dimension).lower()}", base["filters"]
    if dimension in ("model", "caller"):
        title = f"{dimension_label(dimension)}s by cost"
        calls = [s for s in filters.get("service", []) if "Bedrock" in s and "AgentCore" not in s]
        if calls:  # only model calls have a model, so other AI services would fill the chart with one large bar
            title, filters = f"Bedrock model calls by {dimension}", {**filters, "service": calls}
    return {"id": identity, "type": "ranked", "title": title, "query": {**base, "granularity": "total", "group_by": dimension, "filters": filters}}


def _widgets(q: CostQuery, dims: list[str], asked: str | None, today: date | None = None, more: list[str] = ()) -> list[dict]:
    """Four tiles, one for the month end in the current month, and up to four more splits. Each split is one billing query;
    totals, the ranked list, the month end and the table reuse the trend result."""
    base = {**q.to_dict(), "kind": "explore", "compare_start": None, "compare_end": None, "chart": "auto"}
    start, end = _baseline(q.start, q.end)
    first = dimension_label(q.group_by).lower()
    widgets = [
        {"id": "change", "type": "change", "title": f"What changed, by {first}",
         "query": {**base, "kind": "variance", "granularity": "total", "compare_start": start.isoformat(), "compare_end": end.isoformat()}},
        {"id": "trend", "type": "trend", "title": ("Daily" if q.granularity == "daily" else "Monthly") + f" cost by {first}", "query": base},
        {"id": "ranked", "type": "ranked", "title": f"Cost by {first}", "from": "trend"},
    ]
    second = dims[1] if len(dims) > 1 else _next_dimension([q.group_by, *more], q.filters)
    if today and q.granularity == "daily" and q.start == _month_start(today) and q.start < q.end <= today + timedelta(days=1):
        widgets.append({"id": "pace", "type": "pace", "title": "This month so far, and at this pace", "from": "trend"})
    widgets.append(_ranked(q, base, "second", second))
    widgets += [_ranked(q, base, f"more{n}", d) for n, d in enumerate(more, 1)]
    if asked == "change":
        order = ["change", "trend", "ranked", "second", "pace"]
    elif asked == "trend":
        order = ["trend", "pace", "ranked", "change", "second"]
    else:
        order = ["ranked", "trend", "pace", "change", "second"]
    widgets.sort(key=lambda w: order.index(w["id"]) if w["id"] in order else len(order))  # added splits keep their order at the end
    for widget in widgets:
        if "query" in widget:
            widget["query"] = CostQuery.from_dict(widget["query"]).to_dict()
    return widgets


def _bill(q: CostQuery) -> dict | None:
    """The same cost split into usage, credits, tax and fees, so a view before credits still adds up to the bill."""
    if q.credits != "exclude" or "line_item_type" in q.filters:
        return None
    return CostQuery.from_dict({**q.to_dict(), "kind": "explore", "compare_start": None, "compare_end": None, "chart": "auto", "credits": "include",
                                "granularity": "total", "group_by": "line_item_type", "top_n": 20}).to_dict()


@dataclass(frozen=True)
class Seen:
    """What the last dashboard showed, as sent back by the browser. It names groups; it never supplies amounts."""
    dimension: str = ""
    items: tuple[tuple[str, str], ...] = ()  # (key, name), largest cost first
    mover: tuple[str, str] | None = None     # the group whose cost changed most
    subject: str = ""                        # "Load balancers" when the dashboard covered only those

    @classmethod
    def from_dict(cls, raw) -> "Seen":
        if not isinstance(raw, dict):
            return cls()
        def pair(item):
            key, name = (item.get("key"), item.get("name")) if isinstance(item, dict) else (None, None)
            return (key, (name if isinstance(name, str) and name else key)[:120]) if isinstance(key, str) and 0 < len(key) <= 512 and key != "Other" else None
        items = raw.get("items") if isinstance(raw.get("items"), list) else []
        subject = raw.get("subject")
        return cls(str(raw.get("dimension") or "")[:140], tuple(p for p in map(pair, items[:20]) if p), pair(raw.get("mover")),
                   subject.strip()[:80] if isinstance(subject, str) else "")


_NOUN = r"(?:one|service|account|region|usage type|resource|bucket|driver|item|spender|cost|contributor)s?"
_BIGGEST = r"(?:biggest|largest|highest|top|most expensive|costliest|main|number one|no\.? ?1)"
_POINTS = [  # words that point at a group in the last dashboard, and its position
    (rf"\b(?:second|2nd)(?: {_BIGGEST})? {_NOUN}\b", 1), (rf"\b(?:third|3rd)(?: {_BIGGEST})? {_NOUN}\b", 2),
    (rf"\b(?:the|that|this|our|your) (?:{_BIGGEST}|first) {_NOUN}\b", 0), (rf"^(?:the )?{_BIGGEST}(?: one)?\??$", 0)]
_POINTS_MOVER = r"\bthe (?:one|service|account|region) (?:that |which )?(?:rose|grew|increased|changed|went up|jumped|moved) (?:the )?most\b|\bbiggest (?:increase|change|jump|mover)\b"
# About the conversation or the last answer, not a request for another view.
# Short words that change the last dashboard without naming a service, split or period. Anything else is a new question.
_ADJUSTS = (r"\b(?:daily|weekly|monthly|hourly|day|week|month|top|bottom|more|less|fewer|detail\w*|why|credits?|tax|amortized|unblended|chart|graph|table|"
            r"bars?|lines?|pie|compare\w*|previous|before|versus|vs|increas\w*|decreas\w*|chang\w*|grew|grow\w*|rose|rise|rising|fell|drop\w*|jump\w*|went|most|least|biggest|largest|highest|lowest|drivers?|caus\w*|reason|total|only|same|again|that|this|it|them|those|these)\b")
_TALK = (r"\b(?:did|have|had) (?:i|we)\b.*\b(?:ask\w*|said|say|talk\w*|discuss\w*|start\w*|look\w*)\b|\bi (?:just |first )?(?:asked|said|meant)\b|"
         r"\b(?:did you (?:say|mean)|you (?:just |have )?(?:said|told|mean|meant|showed|answered))\b|\b(?:my|your) (?:first|last|previous|earlier) (?:question|answer|message)\b|"
         r"^(?:(?:hi|hello|hey|thanks?|thank you|ok|okay|yes|no|great|good|there|costlens|morning|evening|job|so much|a lot) ?)+[.!]*$|"
         r"\b(?:explain|summari[sz]e) (?:this|that|it|these|the (?:chart|dashboard|answer))(?: again| to me| please)*[?.!]*$|"
         r"\bare you sure\b|\b(?:check|look) (?:it )?(?:again|properly)[?.!]*$")


def _pointed(text: str, seen: Seen) -> tuple[bool, tuple[str, str] | None]:
    """(the question points at a group in the last dashboard, that group when it is known)."""
    if re.search(_POINTS_MOVER, text):
        return True, seen.mover
    for pattern, place in _POINTS:
        if re.search(pattern, text):
            return True, seen.items[place] if place < len(seen.items) else None
    return False, None


def _ideas(days: tuple[date, date] | None, today: date, *questions: str) -> list[str]:
    """Suggested questions for a period that has data, in the words of the workspace's cloud."""
    from ..clouds import is_azure
    ready = days is None or days[0] < _month_start(today)
    found = [q if ready else q.replace("last month", "this month") for q in questions]
    from ..clouds import is_gcp
    if is_gcp():
        return [q.replace("by account", "by project").replace("EC2 cost", "Compute Engine cost") for q in found]
    return [q.replace("by account", "by subscription").replace("EC2 cost", "App Service cost") for q in found] if is_azure() else found


# What the AWS hints above say for an Azure bill.
_AZURE_FIX = {"Carbon emissions": "Connect the Azure carbon optimization data.", "AWS Health events": "Connect Azure Service Health.",
              "AWS Config compliance results": "Connect Azure Policy compliance.", "Kubernetes pod and namespace cost": "Turn on AKS cost analysis for the clusters."}
_AZURE_WHAT = {"AWS Health events": "Azure Service Health events", "AWS Config compliance results": "Azure Policy compliance results"}
_GCP_FIX = {"Carbon emissions": "Connect Google Cloud Carbon Footprint.", "AWS Health events": "Connect Google Cloud Service Health.",
            "AWS Config compliance results": "Connect Security Command Center.", "Kubernetes pod and namespace cost": "Turn on GKE cost allocation for the clusters."}
_GCP_WHAT = {"AWS Health events": "Google Cloud Service Health events", "AWS Config compliance results": "Security Command Center findings"}


def _other_cloud(text: str) -> str | None:
    """A question about a cloud this workspace does not hold: AWS and Azure are separate workspaces."""
    from ..clouds import current, name
    words = {"aws": r"\baws\b|amazon web services", "azure": r"\bazure\b", "gcp": r"\bgcp\b|google cloud"}
    others = [c for c in words if c != current() and _has(words[c], text)]
    if not others:
        return None
    other = {"aws": "AWS", "azure": "Azure", "gcp": "GCP"}[others[0]]
    switch = f" Switch to it with the {other} button at the top."
    return f"This workspace holds your {name()} bill only, so I did not answer from other numbers.{switch}"


def _long(day: date) -> str:
    return f"{day.day} {day.strftime('%B %Y')}"


def _nothing(status: str, message: str, **extra) -> dict:
    return {"status": status, "message": message, "widgets": [], "understood": [], "notes": [], "suggestions": [], **extra}


def from_query(raw: dict, label: str = "", asked: str | None = None, subject: str = "", second: str | None = None,
               today: date | None = None, more=(), looks=None) -> dict:
    """Rebuild the dashboard for an adjusted query (split, period, filter or cost type)."""
    asked = asked if asked in ("change", "trend") else None
    q = CostQuery.from_dict({**raw, "kind": "explore", "compare_start": None, "compare_end": None, "chart": "auto"})
    if q.group_by is None:
        q.group_by = "service"
    q.granularity = "daily" if (q.end - q.start).days <= 62 else "monthly"
    q.validate()
    second = second if second and is_dimension(second) and second != q.group_by else None
    used = {q.group_by, second, *(d for d, v in q.filters.items() if len(v) == 1)}
    more = [d for d in dict.fromkeys(more if isinstance(more, (list, tuple)) else ()) if isinstance(d, str) and is_dimension(d) and d not in used][:MAX_MORE]
    widgets = _widgets(q, [q.group_by, second] if second else [q.group_by], asked, today, more)
    return {"status": "ok", "title": label[:120] or f"{_cloud()} cost", "message": "", "query": q.to_dict(), "understood": [], "notes": [], "suggestions": [],
            "asked": asked, "subject": subject[:80] if q.filters else "", "bill": _bill(q), "second": second, "more": more, "looks": _looks(looks, widgets), "widgets": widgets}


def plan(question: str, vocab: Vocabulary, today: date, previous: CostQuery | None = None, seen: Seen | None = None,
         days: tuple[date, date] | None = None) -> dict:
    """`seen` is what the last dashboard showed. `days` is the first and last day with billing data, when known."""
    seen = seen or Seen()
    text = _clean(question or "")
    if not text or len(text) > MAX_QUESTION:
        return _nothing("clarify", f"Ask a question about your {_cloud()} cost, in up to 500 characters.")

    if _has(r"\bcost categor(?:y|ies)\b", text) and not _has(r"cost cent", text):
        return _nothing("unavailable", "CostLens does not read AWS Cost Categories, so I did not show another split in its place. A business group groups cost the same way: make one under Business groups, then ask for it by name.",
                        suggestions=_ideas(days, today, "Show cost by service for last month", "Show cost by account for last month"))
    elsewhere = _other_cloud(text)
    if elsewhere:
        return _nothing("unavailable", elsewhere, suggestions=_ideas(days, today, "Show cost by service for last month", "Show cost by account for last month"))
    for pattern, what, fix in _UNAVAILABLE:
        if _has(pattern, text):
            if _cloud() == "Azure":
                what, fix = _AZURE_WHAT.get(what, what), _AZURE_FIX.get(what, fix)
            elif _cloud() == "Google Cloud":
                what, fix = _GCP_WHAT.get(what, what), _GCP_FIX.get(what, fix)
            return _nothing("unavailable", f"{what}: this data is not available in CostLens yet, so I did not build a dashboard from other numbers. {fix}",
                            suggestions=_ideas(days, today, "Show cost by service for last month", "Show cost by account for last month"))

    if _has(_TALK, text):
        return _nothing("clarify", "This is about the conversation, not a new view of your cost.")
    points, group = _pointed(text, seen) if previous is not None else (False, None)
    if points and group is None:
        return _nothing("clarify", "I could not tell which one you mean. Name the service, account or region.")

    filters: dict[str, list[str]] = {}
    notes: list[str] = []
    understood: list[str] = []
    title = ""
    # "refunds & credits apply to each product" describes the cost type; it does not ask for refunds.
    charge = next((c for c in _CHARGES if _has(c[0], re.sub(r"refunds? (?:&|and) credits apply", "", text))), None)
    untagged = _has(r"\buntagged\b|not covered by any tags|\btagged\b|missing tags|tag key|costs? by tag", text)
    topic = None
    if charge:
        title, filters["line_item_type"] = charge[1], list(charge[2])
        understood.append(charge[1].lower())
    elif untagged:
        keys = list(vocab.tags)
        if not keys:
            return _nothing("unavailable", "No cost allocation tag is active in the loaded bills, so tagged and untagged cost cannot be separated. "
                            "Activate tags in Billing, Cost allocation tags. New tags only apply to later usage.")
        named = re.search(r"tag key:? ?['\"]?([a-z0-9_-]+)['\"]?", text)
        if named and named.group(1) not in ("and", "wise"):
            wanted = next((names for words, names, _ in _TAGS if re.fullmatch(words, named.group(1))), (named.group(1),))
            match = _tag_key(vocab, wanted)
            if not match:
                return _nothing("unavailable", f"No cost allocation tag named {named.group(1)} is active in the loaded bills. Active tags: {', '.join(keys[:8])}.")
            keys = [match[4:]]
        if not named:
            keys = [k for k in (find_tag(vocab, ("team", "owner", "project", "app", "application", "env", "environment")),) if k] or keys
        key = "tag:" + keys[0]
        title = f"Cost by tag {tag_name(keys[0])}"
        understood.append(f"tag {tag_name(keys[0])}")
        if _has(r"untagged|not covered by any tags|missing tags", text) and not _has(r"tagged vs|tagged, ", text):
            filters[key] = ["(untagged)"]
            title = f"Cost with no {tag_name(keys[0])} tag"
    else:
        topic = _topic(text, vocab)
        module = next((m for m in _MODULES if _has(m[0], text)), None)
        if module:
            return _nothing("module", f"{module[2]} handles this kind of question.", view=module[1], label=module[2])
        if topic:
            title, found = topic[0], topic[2]
            if not found:
                return _nothing("not_in_bill", f"I found no {title} charges among the main services and usage types in your recent bills, so there is nothing to chart.",
                                suggestions=_ideas(days, today, "Show cost by service for last month", "Show cost by usage type for last month"))
            filters.update(topic[1])
            understood.append(title)

    for dimension, values in DeterministicInterpreter()._filters(text, vocab, []).items():
        if dimension in ("account", "region") or dimension.startswith("vtag:") or dimension.startswith("tag:") and values != ["(untagged)"]:
            filters[dimension] = values
            understood.append(", ".join(vocab.accounts.get(v, v) for v in values))

    dims = _dimensions(text, vocab, notes)
    if untagged and not filters and key not in dims:
        dims.insert(0, key)
    environment = (re.search(r"\b(uat|qa|test|staging|prod(?:uction)?|dev(?:elopment)?|sandbox) env", text) or
                   re.search(r"\b(uat|qa|staging|prod(?:uction)?|dev(?:elopment)?|sandbox) (?:aws )?(?:cost|spend|bill)", text) or
                   re.search(r"\b(?:cost|spend|bill)s? (?:of|for|in) (?:the )?(uat|qa|staging|prod(?:uction)?|dev(?:elopment)?|sandbox)\b", text))
    if environment and not any(d == "account" or d.startswith(("tag:", "vtag:")) for d in filters):
        return _nothing("not_in_bill", f"I found no environment tag or account named {environment.group(1)} in your recent bills.",
                        suggestions=_ideas(days, today, "Show cost by account for last month"))
    if not dims and topic and (_has(r"\btop[ -]?\d+\b", text) or _has(_PLURAL_RESOURCE, re.sub(r"in a table|table format|grouped table", "", text))):
        dims = ["resource"]
    if _has(r"purchase option|pricing model|lease type", text):
        if "line_item_type" not in dims:
            dims.insert(0, "line_item_type")
        notes.append("Split by charge type: Usage is on-demand and Spot, SavingsPlanCoveredUsage is Savings Plans, DiscountedUsage is reservations.")
    for pattern, label in _NO_SPLIT:
        if _has(pattern, text):
            notes.append(f"CostLens cannot split cost by {label} yet. This dashboard uses the closest split it has.")
    if topic and _has(r"\bwithout\b|\benabled\b|\bwhere\b", text):
        notes.append(f"Only accounts and Regions with {topic[0]} charges are listed. One that is missing here had no charges for it.")
    if _has(r"\baverage\b", text):
        notes.append("CostLens cannot calculate an average per item yet. This shows the cost of each item.")
    chart = re.search(r"\b(heat ?map|tree ?map|waterfall|sankey|pie|donut|scatter|gauge)\b", text)
    look = _ASKED_LOOK.get(chart.group(1).replace(" ", "")) if chart else None
    if chart and not look:
        notes.append(f"CostLens does not draw a {chart.group(1)} chart yet. The same numbers are shown as bars and columns.")
    window = _time(text, today, understood)
    metric = "amortized" if "amortized" in text or "effective cost" in text else "unblended"
    net = _has(r"\b(?:after|net of|including|incl\.?|minus|less) (?:all |aws )?credits\b|\binvoiced?\b|\bnet (?:cost|spend|bill|amount)|"
               r"(?:do|did|have|need|will) (?:we|i) (?:have to |need to |actually )?pay|amount (?:due|payable|to pay)|credits apply", text)

    cost_words = _has(r"\b(costs?|spend\w*|spent|bill\w*|invoice\w*|charges?|expens\w*|money|usage|usd|amount|trends?)\b|\$", text)
    subject = title if topic or charge else ""
    swap = previous is not None and bool(topic) and bool(REFINE_START.match(text))  # "what about load balancers?" keeps period and split
    widen = previous is not None and not topic and _has(r"\ball (?:the )?services|every service|clear filters|remove (?:the )?filters?|\beverything\b|(?:whole|entire|total) bill", text)
    refine = swap or points or widen or previous is not None and not topic and not charge and (
        bool(REFINE_START.match(text)) or (window is None and len(text.split()) <= 6 and bool(dims or filters or cost_words or net or _has(_ADJUSTS, text))))
    if refine:
        kept = {k: list(v) for k, v in previous.filters.items() if not (swap and k in ("service", "usage_type", "resource", "line_item_type", "instance_type", "operation"))}
        filters = {**kept, **filters}
        if widen:
            filters = {}
            dims = dims or (["service"] if "service" in text else [])
        elif not swap:
            subject = seen.subject if filters else ""
        if group:
            filters[seen.dimension], subject = [group[0]], group[1]
            understood.append(group[1])
            dims = dims or [_next_dimension([seen.dimension], filters)]
        window = window or (previous.start, previous.end)
        metric = metric if metric == "amortized" or "unblended" in text else previous.metric
        net = net or (previous.credits == "include" and not _has(r"before credits|without credits|excluding credits", text))
        if swap and not dims and previous.group_by in ("service", "usage_type"):
            dims = ["usage_type" if "service" in filters else "account"]
        dims = dims or [previous.group_by or "service"]
        understood.insert(0, "follow-up to the previous dashboard")
    elif not (topic or charge or dims or untagged or cost_words or filters):
        return _nothing("clarify", f"I could not match that to an {_cloud()} cost question. Name a service, {'a subscription' if _cloud() == 'Azure' else 'a project' if _cloud() == 'Google Cloud' else 'an account'}, a split or a period.",
                        suggestions=_ideas(days, today, "Show cost by service for last month", "EC2 cost by account for the last 30 days"))

    if window is None:
        window = (today - timedelta(days=30), today)
        notes.append("No period was given, so this covers the last 30 days.")
        understood.append("last 30 days")
    start, end = window
    if start >= end:  # for example "this month" on the first day of a month
        start, end = _add_months(_month_start(today), -1), _month_start(today)
        notes.append("This month has no billed days yet, so this covers last month.")
    if days and end <= days[0]:
        period = start.strftime("%B %Y") if start.day == 1 and _add_months(start, 1) == end else f"{_long(start)} to {_long(end - timedelta(days=1))}"
        again = re.sub(r"\b(?:for |in )?(?:the )?(?:last|previous|past) (?:month|\d+ (?:days|months))\b", "this month", (question or "").strip(), flags=re.I)
        tries = [again] if "this month" in again and len(again) <= 120 else []
        return _nothing("no_data", f"CostLens has your {_cloud()} bill from {_long(days[0])} to {_long(days[1])}. There is no data for {period} yet, "
                        "so there is nothing to show for it. This does not mean the cost was zero.",
                        suggestions=list(dict.fromkeys(tries + ["Show cost by service this month", "Daily cost by service this month"]))[:3])
    if days and start < days[0]:
        notes.append(f"Your bill data starts on {_long(days[0])}, so earlier days are not included.")
    monthly = _has(r"\bmom\b|month over month|month[- ]wise|monthly|\d months\b|by month|per month", text) and (end - start).days > 45
    if _has(r"\bmom\b|month over month|monthly wise|month by month", text) and not monthly:
        start, end = _add_months(_month_start(today), -3), _month_start(today)
        monthly = True
        understood = [u for u in understood if u not in ("last month", "last 30 days")] + ["last 3 complete months"]
        notes = [n for n in notes if not n.startswith("No period")]
        if _has(r"last month|previous month", text):
            notes.append("A month-over-month view needs several months, so this shows the last three.")

    if not dims:
        dims = ["usage_type" if len(filters.get("service", [])) == 1 and len([v for v in vocab.usage_types]) else
                "account" if "usage_type" in filters else "service"]
    if dims[0] in filters and len(filters[dims[0]]) == 1:
        dims = [d for d in dims if d != dims[0]] or [_next_dimension([dims[0]], filters)]
    m = re.search(r"\btop[ -]?(\d{1,3})\b", text)
    top_n = int(m.group(1)) if m else DEFAULT_TOP_N
    if top_n > 20:
        notes.append(f"Charts show at most 20 items, so this is the top 20 of the {top_n} you asked for. The rest are in Other.")
    if len(dims) > 1:
        notes.append("Each split has its own chart.")
    asked = ("change" if _has(r"\b(why|went up|went down|grew|rose|jumped|increase\w*|decrease\w*|delta|chang\w*|compar\w*|differ\w*)\b", text) else
             "trend" if monthly or _has(r"\b(daily|trend\w*|day over day|mom|over the past|historical)\b", text) else None)
    if look and look[0] != "ranked":
        asked = look[0]
    # Credits hide what was used, so spend views leave them out. Views about charge types, credits or the invoice keep them.
    credits = "include" if net or charge or "line_item_type" in dims or "line_item_type" in filters else "exclude"
    try:
        q = CostQuery(start=start, end=end, metric=metric, credits=credits, group_by=dims[0], filters=filters, top_n=max(1, min(20, top_n)),
                      granularity="monthly" if monthly or (end - start).days > 62 else "daily").validate()
        widgets = _widgets(q, dims, asked, today)
    except QueryError as exc:
        return _nothing("clarify", f"I could not build that dashboard: {exc}.", suggestions=_ideas(days, today, "Show cost by service for last month"))
    understood += [f"by {dimension_label(d).lower()}" for d in dims[:2]]
    if metric == "amortized":
        understood.append("amortized cost")
    if net:
        understood.append("after credits")
    if refine and subject:
        title = subject
    name = (f"{title} cost" if topic or refine and subject and not title.lower().endswith(("cost", "credits", "discounts", "refunds", "tax")) else title or f"{_cloud()} cost") + (f" by {dimension_label(dims[0]).lower()}" if not title.startswith("Cost by") else "")
    if asked == "change" and not untagged:
        name = f"What changed in {'your ' + _cloud() if not title else title} cost"
    return {"status": "ok", "title": name, "message": "", "query": q.to_dict(), "understood": list(dict.fromkeys(understood)), "notes": notes,
            "suggestions": [], "asked": asked, "subject": subject, "second": dims[1] if len(dims) > 1 else None, "more": [], "looks": _looks({look[0]: look[1]} if look else {}, widgets), "bill": _bill(q), "widgets": widgets}
