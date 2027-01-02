"""Fixed tools exposed through the authenticated AgentCore Gateway."""
from __future__ import annotations

import json
import os
import copy
from decimal import Decimal
import re
from datetime import date, timedelta

from ..query.athena import AthenaBackend, AthenaScope
from ..query.model import tag_name
from .investigator import TOOL_SPECS

log = __import__("logging").getLogger("costlens.tools")
SPECS = copy.deepcopy([spec for spec in TOOL_SPECS if spec["name"] in ("query_costs", "data_coverage")])
_query_properties = SPECS[0]["input_schema"]["properties"]
_query_properties["start"] = {"type":"string","description":"Inclusive start date, YYYY-MM-DD."}
_query_properties["end"] = {"type":"string","description":"EXCLUSIVE end date, YYYY-MM-DD. For a full calendar month use the first day of the NEXT month."}
_query_properties["group_by"] = {"type":"string","enum":["service","account","region","usage_type","line_item_type","resource",
    "tag:team","tag:env","tag:app",""],"description":"For total bills use service. For no grouping use the zero-length string, never the word empty."}
SPECS += [
    {"name":"dashboard_governance","description":"Published, source-backed governance checks and guardrail drafts; no enforcement or workflow writes.","input_schema":{"type":"object","additionalProperties":False,"properties":{},"required":[]}},
    {"name": "list_opportunities", "description": "Use first for savings questions: common, deduplicated opportunities with source links and alternatives. Claims remain unvalidated and are not additive.",
     "input_schema": {"type": "object", "additionalProperties": False, "properties": {
         "account": {"type": "string", "description": "Allowed account ID, or empty for the configured workspace"}}, "required": ["account"]}},
    {"name": "list_recommendations", "description": "Source recommendation evidence. Sources overlap; never sum their estimates or call them realised savings.",
     "input_schema": {"type": "object", "additionalProperties": False, "properties": {
         "source": {"type": "string", "enum": ["cost-optimization-hub", "compute-optimizer", "trusted-advisor", "savings-plans"]},
         "account": {"type": "string", "description": "Allowed account ID, or empty for the configured workspace"}}, "required": ["source", "account"]}},
    {"name": "storage_metrics", "description": "S3 Storage Lens bucket metrics from the latest daily export: storage bytes, object count, incomplete multipart and noncurrent-version bytes. Empty bucket lists the largest buckets.",
     "input_schema": {"type": "object", "additionalProperties": False, "properties": {
         "account": {"type": "string"}, "bucket": {"type": "string"}}, "required": ["account", "bucket"]}},
]
MODEL_SPECS = list(SPECS)
SPECS += [
    {"name":"dashboard_optimization","description":"Optimize report from the data lake: AWS-native recommendations (Cost Optimization Hub, Compute Optimizer, Cost Explorer commitments) and CostLens catalogue rules. view: overview (services, totals, top items), commitments, or service:<key> such as service:ec2.","input_schema":{"type":"object","additionalProperties":False,"properties":{
        "view":{"type":"string","description":"overview | commitments | idle (resources that cost money while unused: idle or stopped servers, unattached disks, unused addresses, quiet load balancers and gateways, old snapshots) | idle:<section id> | section:<id> (compute, storage, network, databases, monitoring, security, analytics, other; AI services are not in these views: their recommendations are in the AI providers workspace) | service:<key> (for example service:ec2, service:rds, service:s3) | applications, application, unplaced (by business group; these need virtual)"},
        "virtual":{"type":"object","description":"One business group, as {key: definition}: its values are the applications"},
        "value":{"type":"string","description":"For view application: the application, a value of the business group"}},"required":[]}},
    {"name":"dashboard_resource_costs","description":"What named resources cost on the bill over the last 30 days, and the application each is billed in. Read-only; up to 2000 resources.","input_schema":{"type":"object","additionalProperties":False,"properties":{
        "resources":{"type":"array","minItems":1,"maxItems":2000,"items":{"type":"object","additionalProperties":False,"properties":{"kind":{"type":"string"},"account":{"type":"string"},"id":{"type":"string"}},"required":["kind","account","id"]}},
        "virtual":{"type":"object"},"daily":{"type":"boolean"}},"required":["resources"]}},
    {"name":"dashboard_safety","description":"Whether acting on Optimize recommendations is safe: a live read-only check of what uses each resource, for up to 12 recommendation IDs.","input_schema":{"type":"object","additionalProperties":False,"properties":{
        "ids":{"type":"array","items":{"type":"string"},"description":"Recommendation IDs from the Optimize report"}},"required":["ids"]}},
    {"name":"dashboard_query","description":"Render a validated dashboard query for the application.","input_schema":{
        "type":"object","additionalProperties":False,"properties":{"query":{"type":"object","description":"CostQuery JSON object, validated by the service"},"virtual":{"type":"object","description":"Virtual tag definitions used by the query"}},"required":["query"]}},
    {"name":"dashboard_virtual","description":"Cost matched by each rule of a virtual tag over the last 30 days.","input_schema":{"type":"object","additionalProperties":False,"properties":{"definition":{"type":"object","description":"Virtual tag definition"}},"required":["definition"]}},
    {"name":"dashboard_topology","description":"The shape of each application in one account: stacks, what their resources refer to, what is attached to what, with the cost of what is drawn. Read-only.","input_schema":{"type":"object","additionalProperties":False,"properties":{"account":{"type":"string","pattern":"^[0-9]{12}$"}},"required":[]}},
    {"name":"dashboard_belonging","description":"Candidate groups of resources that may belong to the same application, from links read in AWS now, what was created together in the audit trail, and tags on the bill. Read-only.","input_schema":{"type":"object","additionalProperties":False,"properties":{},"required":[]}},
    {"name":"dashboard_group_clues","description":"Clues for sorting cost into business groups over the last 30 days: cost per word in resource names, per tag value and per account.","input_schema":{"type":"object","additionalProperties":False,"properties":{},"required":[]}},
    {"name":"dashboard_sections","description":"What is running now by section and group, with the monthly cost, for the What-if page.","input_schema":{"type":"object","additionalProperties":False,"properties":{"account":{"type":"string","description":"One account ID, or empty"}},"required":[]}},
    {"name":"dashboard_stopped","description":"Stopped servers and the monthly cost of the disks and fixed IP addresses that stay with them.","input_schema":{"type":"object","additionalProperties":False,"properties":{},"required":[]}},
    {"name":"dashboard_whatif","description":"Cost, first and last hour and weekly pattern of each billed item over the last 30 days, for a what-if.","input_schema":{"type":"object","additionalProperties":False,"properties":{"filters":{"type":"object","description":"CostQuery filters"},"words":{"type":"array","items":{"type":"string"},"description":"Parts of resource names to list first"},"topic":{"type":"string","description":"A known kind of cost, or empty"},"section":{"type":"string","description":"A section such as compute, or empty"},"kind":{"type":"string","description":"A group of the section, or empty"},"find":{"type":"string","description":"Part of a name or an ID, or empty"},"page":{"type":"integer","description":"Page of the list, from 1"},"virtual":{"type":"object","description":"Virtual tag definitions used by the filters"}},"required":["filters","words","topic"]}},
    {"name":"dashboard_prices","description":"AWS public on-demand list prices for exact usage types.","input_schema":{"type":"object","additionalProperties":False,"properties":{"wanted":{"type":"array","items":{"type":"object"},"description":"service, usage_type, operation and region of each price"}},"required":["wanted"]}},
    {"name":"dashboard_code_prices","description":"AWS on-demand list prices for resources that exist only as code: one unit price per ask, each ask a kind of price from a fixed list with a Region and a size.","input_schema":{"type":"object","additionalProperties":False,"properties":{"asks":{"type":"array","maxItems":80,"items":{"type":"object","additionalProperties":False,"properties":{
        "what":{"type":"string"},"region":{"type":"string"},"size":{"type":"string"},"engine":{"type":"string"},"multi_az":{"type":"boolean"}},"required":["what","region"]}}},"required":["asks"]}},
    {"name":"dashboard_checks","description":"Live read-only checks: what resources are attached to, what uses them and whether a change is safe.","input_schema":{"type":"object","additionalProperties":False,"properties":{"items":{"type":"array","items":{"type":"object"}},"action":{"type":"string"},"off":{"type":"object"},"zone":{"type":"integer"},"lines":{"type":"object"},"trails":{"type":"boolean"}},"required":["items","action"]}},
    {"name":"dashboard_names","description":"Name tags of resources in billed accounts and Regions.","input_schema":{"type":"object","additionalProperties":False,"properties":{"places":{"type":"array","items":{"type":"array"}}},"required":["places"]}},
    {"name":"dashboard_audit","description":"Who changed what: changes in every account of the organisation from the CloudTrail organisation trail.","input_schema":{"type":"object","additionalProperties":False,"properties":{"filters":{"type":"object"}},"required":["filters"]}},
    {"name":"dashboard_dimensions","description":"Scoped dimension values for application filters.","input_schema":{"type":"object","additionalProperties":False,"properties":{},"required":[]}},
    {"name":"dashboard_status","description":"Live source coverage for the application.","input_schema":{"type":"object","additionalProperties":False,"properties":{},"required":[]}},
    {"name":"dashboard_kpis","description":"Billing sums behind the KPI dashboard: the AWS KPI list by month, the goals people wrote, and daily sums.","input_schema":{"type":"object","additionalProperties":False,"properties":{"group":{"type":"string","description":"Empty, or the dimension to show the KPIs for"},"virtual":{"type":"object","description":"The virtual tag that names an owner"},"goals":{"type":"array","description":"Saved goals people wrote, each {id, spec}"}},"required":[]}},
    {"name":"dashboard_azure","description":"Sums behind the Azure page from the Azure cost export in the lake: total, previous period, daily cost by service, breakdowns and top resources. Azure only; never AWS.","input_schema":{"type":"object","additionalProperties":False,"properties":{"period":{"type":"string","description":"mtd, last_month, 30d or 90d"}},"required":["period"]}},
    {"name":"dashboard_gcp","description":"Sums behind the Google Cloud page from the GCP billing export in the lake: total after credits, previous period, credits, daily cost by service, breakdowns and top resources. GCP only; never AWS or Azure.","input_schema":{"type":"object","additionalProperties":False,"properties":{"period":{"type":"string","description":"mtd, last_month, 30d or 90d"}},"required":["period"]}},
    {"name":"dashboard_kubernetes","description":"Sums behind the Kubernetes page: each cluster's control plane, nodes, cost split by namespace and workload, and idle capacity, from the bill.","input_schema":{"type":"object","additionalProperties":False,"properties":{"days":{"type":"integer","description":"7, 30 or 90"}},"required":["days"]}},
    {"name":"dashboard_showback","description":"Showback for one billing month: the bill summed by the groups of one business group and by the steps of From usage to the bill.","input_schema":{"type":"object","additionalProperties":False,"properties":{"month":{"type":"string","description":"The billing month as YYYY-MM"},"definition":{"type":"object","description":"The business group's rules and default"},"shared":{"type":"array","items":{"type":"string"},"description":"Accounts marked as shared: their cost is a shared cost"}},"required":["month","definition"]}},
    {"name":"dashboard_bill","description":"From usage to the bill for one billing month: the steps (usage, commitments, Marketplace, support, fees, discounts, credits, refunds, tax; for Azure and Google Cloud their own) that add up exactly to the amount billed, and for AWS the sum of each invoice number in the bill.","input_schema":{"type":"object","additionalProperties":False,"properties":{"month":{"type":"string","description":"The billing month as YYYY-MM"}},"required":["month"]}},
    {"name":"dashboard_aicost","description":"Sums behind the AI costs page: each AI charge per day, agent runtimes on days without a model call, prompt cache use, callers and owners.","input_schema":{"type":"object","additionalProperties":False,"properties":{"days":{"type":"integer","description":"7, 30, 60 or 90"},"virtual":{"type":"object","description":"Virtual tags that name an owner or an app"}},"required":["days"]}},
    {"name":"dashboard_commitments","description":"Commitments console (read-only, payer level): Savings Plans and Reservations overview, inventory, recommendations, utilization and coverage from AWS Cost Explorer, cached and capped.","input_schema":{"type":"object","additionalProperties":False,"properties":{
        "page":{"type":"string","description":"sp_overview | sp_inventory | sp_recs | sp_util | sp_cov | ri_overview | ri_inventory | ri_util | ri_cov | ri_recs | sp_analyze (Purchase Analyzer: start an analysis of one planned Savings Plan) | sp_analysis (its result, by id)"},
        "params":{"type":"object","description":"Page selectors, each from a fixed list (period, granularity, group_by, plan_type, term, payment, lookback, scope, service, offering_class)"}},"required":["page"]}},
]
# Recommendation investigation: one recommendation, one resource, and its peers (read-only billing evidence).
INVESTIGATION_SPECS = [
    {"name": "recommendation_detail", "description": "One Optimize recommendation by ID with the definition of the rule that produced it (test, thresholds, savings basis, limits).",
     "input_schema": {"type": "object", "additionalProperties": False, "properties": {
         "recommendation_id": {"type": "string", "description": "The recommendation ID exactly as given"}}, "required": ["recommendation_id"]}},
    {"name": "resource_usage", "description": "Daily cost and usage per usage type for one billed resource, an hourly activity profile and its billing tags. Billing evidence only.",
     "input_schema": {"type": "object", "additionalProperties": False, "properties": {
         "account": {"type": "string", "description": "12-digit account ID of the resource"},
         "region": {"type": "string", "description": "Region code of the resource, for example eu-west-1"},
         "resource": {"type": "string", "description": "CUR resource ID, usually the full ARN"},
         "days": {"type": "integer", "description": "Daily window, 7 to 90"},
         "hourly_days": {"type": "integer", "description": "Hourly profile window, 0 to 14"}}, "required": ["account", "region", "resource", "days", "hourly_days"]}},
    {"name": "resource_facts", "description": "Live facts of one AWS resource: whether it still exists, its size, processor, memory, network and disk load over the last 30 days from CloudWatch, what uses it, who created, changed or deleted it, and whether the measured load fits on another size. Use compare_to for any question about performance after a change.",
     "input_schema": {"type": "object", "additionalProperties": False, "properties": {
         "account": {"type": "string", "description": "12-digit account ID of the resource"},
         "region": {"type": "string", "description": "Region code of the resource, for example eu-west-1"},
         "resource": {"type": "string", "description": "Resource ID or ARN exactly as a tool returned it"},
         "compare_to": {"type": "string", "description": "Server size such as t4g.small or disk type such as gp3 to compare with, or empty"}}, "required": ["account", "region", "resource", "compare_to"]}},
    {"name": "peer_resources", "description": "Other billed resources of the same billing product in one account and Region, with usage per usage type and the last day with usage.",
     "input_schema": {"type": "object", "additionalProperties": False, "properties": {
         "account": {"type": "string"}, "region": {"type": "string"},
         "product_code": {"type": "string", "description": "CUR product code, for example AWSELB"},
         "days": {"type": "integer", "description": "Window, 7 to 30"}}, "required": ["account", "region", "product_code", "days"]}},
    {"name": "bucket_profile", "description": "S3 Storage Lens metrics for one bucket per storage class (noncurrent versions, delete markers, incomplete uploads and the part older than 7 days, Object Lock, replication, versioning), the export date and age, and monthly cost estimates from the bucket's own CUR rate per storage class.",
     "input_schema": {"type": "object", "additionalProperties": False, "properties": {
         "account": {"type": "string", "description": "12-digit account ID of the bucket"},
         "bucket": {"type": "string", "description": "Bucket name"}}, "required": ["account", "bucket"]}},
    {"name": "azure_resource_facts", "description": "Facts of one Azure resource from the hourly Azure resource list: whether it still exists, its state, size and settings, what it uses and what uses it, owner and environment tags, 30 days of Azure Monitor load (processor, memory, requests, transactions, pulls), and who changed or deleted it in the Azure Activity Log.",
     "input_schema": {"type": "object", "additionalProperties": False, "properties": {
         "resource": {"type": "string", "description": "The full Azure resource ID, exactly as the recommendation gives it"}}, "required": ["resource"]}},
    {"name": "azure_resource_usage", "description": "What one Azure resource cost each day, by meter, from the Azure cost export, with its tags. Amounts in the bill's currency.",
     "input_schema": {"type": "object", "additionalProperties": False, "properties": {
         "resource": {"type": "string", "description": "The full Azure resource ID, exactly as the recommendation gives it"},
         "days": {"type": "integer", "description": "Window, 7 to 90"}}, "required": ["resource", "days"]}},
    {"name": "gcp_resource_facts", "description": "Facts of one Google Cloud resource from the hourly Google resource list: whether it still exists, its state, size and settings, what it uses and what uses it, owner and environment labels, the processor load and connections Cloud Monitoring measured over 30 days, and who created, changed or deleted it in the Cloud Audit Logs.",
     "input_schema": {"type": "object", "additionalProperties": False, "properties": {
         "resource": {"type": "string", "description": "The full Google Cloud resource name, exactly as the recommendation gives it"}}, "required": ["resource"]}},
    {"name": "gcp_resource_usage", "description": "What one Google Cloud resource cost each day, by SKU, from the Cloud Billing export, with its labels. Amounts in the bill's currency, after committed and sustained use discounts.",
     "input_schema": {"type": "object", "additionalProperties": False, "properties": {
         "resource": {"type": "string", "description": "The full Google Cloud resource name, exactly as the recommendation gives it"},
         "days": {"type": "integer", "description": "Window, 7 to 90"}}, "required": ["resource", "days"]}},
]
SPECS += INVESTIGATION_SPECS
from ..workflow.tools import SPECS as WORKFLOW_SPECS
SPECS += copy.deepcopy(WORKFLOW_SPECS)
MODEL_SPECS += copy.deepcopy(WORKFLOW_SPECS)
MODEL_SPECS = copy.deepcopy(SPECS)
for _spec in SPECS:
    _spec["input_schema"]["properties"]["_access_context"] = {
        "type": "object", "properties": {
            "user_id": {"type": "string"}, "workspace_id": {"type": "string"}, "role": {"type": "string"},
            "accounts": {"type": "array", "items": {"type": "string"}},
            "teams": {"type": "array", "items": {"type": "string"}}, "unrestricted": {"type": "boolean"}},
        "required": ["user_id", "workspace_id", "role", "accounts", "teams", "unrestricted"]}
NAMES = frozenset(spec["name"] for spec in SPECS)
# The tools that read the Azure cost export. Everything else reads an AWS source and is refused for Azure.
AZURE_TOOLS = frozenset({"query_costs", "data_coverage", "dashboard_query", "dashboard_dimensions", "dashboard_status", "dashboard_virtual", "dashboard_azure",
                         "dashboard_optimization", "dashboard_sections", "dashboard_whatif", "dashboard_aicost", "dashboard_kubernetes", "dashboard_kpis",
                         "dashboard_group_clues", "dashboard_topology", "recommendation_detail", "azure_resource_facts", "azure_resource_usage", "dashboard_safety", "dashboard_commitments", "dashboard_bill", "dashboard_showback"})


# Google Cloud starts with its bill only: the overview, the cost explorer and the data page. Every other tool reads AWS and is refused.
GCP_TOOLS = frozenset({"dashboard_commitments", "dashboard_optimization", "dashboard_safety", "dashboard_sections", "dashboard_whatif", "query_costs", "data_coverage", "dashboard_query", "dashboard_dimensions", "dashboard_status", "dashboard_gcp", "dashboard_virtual",
                       "dashboard_kpis", "dashboard_aicost", "dashboard_kubernetes", "dashboard_topology", "recommendation_detail", "gcp_resource_facts", "gcp_resource_usage", "dashboard_bill", "dashboard_showback"})


def azure_specs() -> list[dict]:
    """query_costs and data_coverage as the Azure specialist sees them: the same fields, described in Azure words."""
    made = []
    for spec in copy.deepcopy([s for s in MODEL_SPECS if s["name"] in ("query_costs", "data_coverage")]):
        if spec["name"] == "query_costs":
            spec["description"] = ("Cost data from the Azure cost export: actual cost per day in the billing currency. kind=explore shows cost in a date "
                                   "range. kind=variance explains the change between the main range and the compare range. Use an empty string for "
                                   "unused text fields. Fields keep their AWS names: account is the subscription, region the Azure location, "
                                   "usage_type the meter, line_item_type the charge type, operation the meter subcategory and resource_group the resource group.")
            properties = spec["input_schema"]["properties"]
            properties["metric"] = {"type": "string", "enum": ["unblended"], "description": "Actual cost. Azure's export has no amortized cost."}
            properties["group_by"] = {"type": "string", "enum": ["service", "account", "region", "resource_group", "usage_type", "line_item_type",
                                                                 "resource", "operation", "tag:team", "tag:env", "tag:app", ""],
                                      "description": "account is the subscription, region the location, usage_type the meter. The zero-length string means no grouping."}
            properties["credits"] = {"type": "string", "enum": ["exclude", "include"], "description": "Azure's export has no credit lines; both give the same amount."}
        made.append(spec)
    return made


def gcp_specs() -> list[dict]:
    """query_costs and data_coverage as the Google Cloud specialist sees them: the same fields, described in Google's words."""
    made = []
    for spec in copy.deepcopy([s for s in MODEL_SPECS if s["name"] in ("query_costs", "data_coverage")]):
        if spec["name"] == "query_costs":
            spec["description"] = ("Cost data from the Google Cloud billing export: cost per day in the billing currency, with Google's credits on each line. "
                                   "kind=explore shows cost in a date range. kind=variance explains the change between the main range and the compare range. "
                                   "Use an empty string for unused text fields. Fields keep their AWS names: account is the project, region the location, "
                                   "usage_type the SKU, line_item_type the cost type (regular, tax, adjustment) and operation the pricing model "
                                   "(OnDemand, Spot, Commitment).")
            properties = spec["input_schema"]["properties"]
            properties["metric"] = {"type": "string", "enum": ["unblended"], "description": "Cost. Google's export has no amortized view; commitment fees arrive daily."}
            properties["group_by"] = {"type": "string", "enum": ["service", "account", "region", "usage_type", "line_item_type", "resource", "operation",
                                                                 "tag:team", "tag:env", "tag:app", ""],
                                      "description": "account is the project, region the location, usage_type the SKU, operation the pricing model. tag: is a Google label. The zero-length string means no grouping."}
            properties["credits"] = {"type": "string", "enum": ["exclude", "include"],
                                     "description": "exclude: cost before Google's credits (free trial, free tier, sustained and committed use). include: cost after credits, what is paid."}
        made.append(spec)
    return made
INVESTIGATION_NAMES = frozenset(spec["name"] for spec in INVESTIGATION_SPECS)
_REC_ID = re.compile(r"[\w:/.@+=,#%\-]{1,200}")
_REC_FIELDS = ("id", "service", "kind", "source_type", "rule_id", "recommendation_source", "title", "action", "account_id", "account", "region",
               "resource_id", "resource_arn", "resource_type", "component", "classification", "current", "recommended", "logic",
               "evidence_source", "savings_note", "confidence", "confidence_reason", "risk", "effort", "counted", "alternative_to",
               "overlaps", "last_evaluated", "automatic_remediation")


def recommendation_detail(backend, recommendation_id):
    """The recommendation as Optimize shows it, plus its rule definition. Amounts are given as display strings."""
    if not isinstance(recommendation_id, str) or not _REC_ID.fullmatch(recommendation_id):
        raise ValueError("invalid recommendation ID")
    report = _optimization_report(backend)
    if report.get("state") != "ok":
        return {"status": "unavailable", "reason": report.get("reason", "No optimization evidence")}
    governance = report.get("governance") or {}
    rec = next((r for r in report["recommendations"] + governance.get("findings", []) if r.get("id") == recommendation_id), None)
    if rec is None:
        return {"status": "not_found", "reason": "The recommendation is not in the current Optimize report (it may have been resolved)."}
    out = {k: rec.get(k) for k in _REC_FIELDS if rec.get(k) not in (None, "", [])}
    for key in ("monthly_savings_usd", "current_monthly_cost_usd", "modeled_monthly_savings_usd"):
        if rec.get(key) is not None:
            out[key.removesuffix("_usd") + "_display"] = f"${rec[key]:,.2f}"
    rules = [c for rs in report["catalogue"].get("by_service", {}).values() for c in rs] + governance.get("rules", [])
    rule = next((c for c in rules if c.get("id") == rec.get("rule_id")), None)
    if rule:
        out["rule"] = {k: rule[k] for k in ("id", "title", "test", "parameters", "savings", "exclusions", "evidence", "plain", "source")
                       if rule.get(k) not in (None, "", [], {})}
    return {"status": "ok", "recommendation": out, "report_window": report.get("window"),
            "note": "CostLens recommendations are proposals from billing and AWS evidence; nothing has been changed."}


def gcp_recommendation_detail(backend, recommendation_id):
    """A Google Cloud recommendation as Optimize shows it, with the check that produced it. Amounts in the bill's currency."""
    if not isinstance(recommendation_id, str) or not _REC_ID.fullmatch(recommendation_id):
        raise ValueError("invalid recommendation ID")
    from ..query import gcp_optimize
    report = gcp_optimize.report(backend)
    if report.get("state") != "ok":
        return {"status": "unavailable", "reason": report.get("reason", "No Google Cloud optimization evidence")}
    rec = next((r for r in report["recommendations"] if r.get("id") == recommendation_id), None)
    if rec is None:
        return {"status": "not_found", "reason": "The recommendation is not in the current Optimize report (it may have been resolved)."}
    out = {k: rec.get(k) for k in (*_REC_FIELDS, "impact", "learn_more") if rec.get(k) not in (None, "", [])}
    for key in ("monthly_savings_usd", "current_monthly_cost_usd"):
        if rec.get(key) is not None:
            out[key.removesuffix("_usd") + "_display"] = backend.show(int(Decimal(str(rec[key])) * 1_000_000_000))
        out.pop(key, None)
    rule = gcp_optimize.RULES.get(rec.get("rule_id") or "")
    if rule:
        out["rule"] = {"id": rec["rule_id"], "title": rule[0], "action": rule[1], "confidence": rule[2], "why": rule[3], "risk": rule[4], "source": "CostLens check on the Google Cloud resource list"}
    return {"status": "ok", "recommendation": out, "report_window": report.get("window"), "currency": report.get("currency"),
            "note": "CostLens recommendations are proposals from the Cloud Billing export, the Google Cloud resource list and Google Recommender; nothing has been changed."}


def azure_recommendation_detail(backend, recommendation_id):
    """An Azure recommendation as Optimize shows it, with the check that produced it. Amounts in the bill's currency."""
    if not isinstance(recommendation_id, str) or not _REC_ID.fullmatch(recommendation_id):
        raise ValueError("invalid recommendation ID")
    from ..query import azure_optimize
    report = azure_optimize.report(backend)
    if report.get("state") != "ok":
        return {"status": "unavailable", "reason": report.get("reason", "No Azure optimization evidence")}
    rec = next((r for r in report["recommendations"] if r.get("id") == recommendation_id), None)
    if rec is None:
        return {"status": "not_found", "reason": "The recommendation is not in the current Optimize report (it may have been resolved)."}
    out = {k: rec.get(k) for k in (*_REC_FIELDS, "impact", "learn_more") if rec.get(k) not in (None, "", [])}
    for key in ("monthly_savings_usd", "current_monthly_cost_usd"):
        if rec.get(key) is not None:
            out[key.removesuffix("_usd") + "_display"] = backend.show(int(Decimal(str(rec[key])) * 1_000_000_000))
        out.pop(key, None)
    rule = azure_optimize.RULES.get(rec.get("rule_id") or "")
    if rule:
        out["rule"] = {"id": rec["rule_id"], "title": rule[0], "action": rule[1], "confidence": rule[2], "why": rule[3], "risk": rule[4], "source": "CostLens check on the Azure resource list"}
    return {"status": "ok", "recommendation": out, "report_window": report.get("window"), "currency": report.get("currency"),
            "note": "CostLens recommendations are proposals from the Azure cost export, the Azure resource list and Azure Advisor; nothing has been changed."}


def gateway_schema(schema):
    """Gateway's API supports a subset of JSON Schema; handler keeps full validation."""
    value = {key: schema[key] for key in ("type", "required", "description") if key in schema}
    if "enum" in schema:
        value["description"] = (value.get("description", "") + " Allowed: " + ", ".join(schema["enum"])).strip()
    if "properties" in schema:
        value["properties"] = {key: gateway_schema(item) for key, item in schema["properties"].items()}
    if "items" in schema:
        value["items"] = gateway_schema(schema["items"])
    return value


_REPORTS = {}
_RULES = {}


def _cached(backend, name, build):
    """Reports change at most daily; reuse a result within one process for COSTLENS_REPORT_CACHE_SECONDS."""
    import time
    ttl = int(os.environ.get("COSTLENS_REPORT_CACHE_SECONDS", "3600"))
    from ..query import environment_facts
    key = (name, backend.scope.workspace_id, backend.scope.accounts, backend.scope.reference_date, environment_facts.digest(environment_facts.of(backend)))  # a fact changed in Memory rebuilds it
    hit = _REPORTS.get(key)
    if hit and time.monotonic() - hit[0] < ttl:
        return copy.deepcopy(hit[1])
    value = build()
    if value.get("status") == "ok":
        _REPORTS[key] = (time.monotonic(), copy.deepcopy(value))
    return value


_PRICES, _READERS, _ACCOUNTS = {}, {}, {}


def _account_names(backend) -> dict:
    """Account ID -> name for the whole organisation, read at most once an hour. The billed accounts when it cannot be read."""
    import time
    if _ACCOUNTS.get("until", 0) < time.monotonic():
        names = dict(backend.scope.account_names)
        try:
            pages = _read_clients()("organizations", backend.scope.account_id, "us-east-1").get_paginator("list_accounts").paginate()
            names.update({a["Id"]: a["Name"] for page in pages for a in page["Accounts"]})
        except Exception as exc:  # noqa: BLE001 - IDs are shown instead of names
            log.warning("account names: %s", type(exc).__name__)
        _ACCOUNTS.update(value=names, until=time.monotonic() + 3600)
    return _ACCOUNTS["value"]


def _links(backend, clients, bill, accounts):
    """How resources are attached now, in the Regions where these accounts have cost. Without a read role that is said, not guessed."""
    from concurrent.futures import ThreadPoolExecutor
    from ..query import belonging
    aws = {"links": [], "stacks": {}, "names": {}, "roles": {}, "unknown": [], "laid": {}, "config": {}}
    if not clients:
        aws["unknown"].append("No read-only role is set, so how resources are attached in AWS could not be read.")
        return aws
    cost = {(a, backend.scope.region): 0 for a in accounts}
    for r in bill["resources"]:
        if r["account"] in accounts and re.fullmatch(r"[a-z]{2}(-[a-z]+)+-\d", r["region"] or ""):
            cost[(r["account"], r["region"])] = cost.get((r["account"], r["region"]), 0) + r["nanos"]
    places = sorted(cost, key=lambda k: -cost[k])[:belonging.MAX_REGIONS]
    with ThreadPoolExecutor(max_workers=6) as pool:
        for found in pool.map(lambda k: belonging.aws_links(clients, k[0], [k[1]]), places):
            aws["links"] += found["links"]
            aws["unknown"] += found["unknown"]
            aws["names"].update(found["names"])
            aws["roles"].update(found["roles"])
            aws["laid"].update(found["laid"])
            aws["config"].update(found.get("config", {}))
            for stack, members in found["stacks"].items():
                aws["stacks"].setdefault(stack, []).extend(members)
    return aws


def _topology(backend, account):
    """The topologies of one account, with the accounts that can be chosen."""
    from ..query import belonging, topology
    today = date.fromisoformat(backend.scope.reference_date)
    names = _account_names(backend)
    out = {"account": account, "accounts": [{"id": a, "name": names.get(a, "")} for a in backend.scope.accounts], "others": len([a for a in names if a not in backend.scope.accounts]), "topologies": [], "unknown": []}
    clients = _read_clients()
    bill = belonging.athena_resources(backend, today - timedelta(days=30), today)
    aws = _links(backend, clients, bill, (account,))
    refs, unread = topology.read(clients, account, aws["laid"]) if clients else ({}, [])
    return {**out, "topologies": topology.build(account, aws, refs, bill), "unknown": list(dict.fromkeys(aws["unknown"] + unread)),
            "config": aws["config"], "regions": sorted({info["region"] for info in aws["laid"].values()})}


def _azure_topology(backend, subscription):
    """Azure: each resource group of one subscription as an application, from the resource list the jobs function reads hourly."""
    from ..query import azure_topology
    names = dict(backend.scope.account_names or {})
    out = {"account": subscription, "accounts": [{"id": a, "name": names.get(a, "")} for a in backend.scope.accounts], "others": 0, "topologies": [], "unknown": []}
    inventory, why = azure_topology.load()
    if inventory is None:
        return {**out, "unknown": [why]}
    today = date.fromisoformat(backend.scope.reference_date)
    cost = _cached(backend, "azure_topology_cost", lambda: {"status": "ok", "bill": azure_topology.bill(backend, today)})["bill"]
    found = {r["id"] for r in inventory.get("resources") or []}
    gone = [r for r in cost.get("resources") or [] if r["account"].lower() == subscription.lower() and r["resource"] not in found and r["nanos"] > 0]
    notes = []
    if gone:  # billed, but no longer in Azure: no application can hold it
        many = len(gone)
        notes.append(f"{backend.show(sum(r['nanos'] for r in gone))} in the last 30 days was for {many} resource{'s' if many != 1 else ''} that no longer "
                     f"exist{'s' if many == 1 else ''} in Azure, so {'it is' if many == 1 else 'they are'} in no application above.")
    return {**out, "topologies": azure_topology.build(subscription, inventory, cost), "unknown": list(inventory.get("errors") or []), "notes": notes}


def _gcp_topology(backend, project):
    """Google Cloud: each application label of one project as an application, from the asset list the jobs function reads hourly."""
    from ..query import gcp_topology
    names = dict(backend.scope.account_names or {})
    out = {"account": project, "accounts": [{"id": a, "name": names.get(a, "")} for a in backend.scope.accounts if a != "(no project)"],
           "others": 0, "topologies": [], "unknown": []}
    inventory, why = gcp_topology.load()
    if inventory is None:
        return {**out, "unknown": [why]}
    today = date.fromisoformat(backend.scope.reference_date)
    cost = _cached(backend, "gcp_topology_cost", lambda: {"status": "ok", "bill": gcp_topology.bill(backend, today)})["bill"]
    return {**out, "topologies": gcp_topology.build(project, inventory, cost), "unknown": list(inventory.get("errors") or [])}


def _belonging(backend):
    """Bill, links in AWS and the audit trail, put together as candidate groups. Every part that cannot be read is named, not hidden."""
    from concurrent.futures import ThreadPoolExecutor
    from ..query import audit, belonging
    today = date.fromisoformat(backend.scope.reference_date)
    bill = belonging.athena_resources(backend, today - timedelta(days=30), today)
    made, callers = [], []
    clients, place = _read_clients(), os.environ.get("COSTLENS_AUDIT_LOCATION", "").strip()
    aws = _links(backend, clients, bill, backend.scope.accounts)
    if place:
        try:
            records = audit.AuditBackend(backend, place)
            made = belonging.sessions(audit.search(records, audit.validate({"kind": "created", "start": (today - timedelta(days=90)).isoformat()}, today))["events"])
        except Exception as exc:  # noqa: BLE001 - the links in AWS stay useful without the trail
            log.warning("belonging trail: %s", type(exc).__name__)
            aws["unknown"].append("The activity records could not be read, so nothing is known about what was created together.")
        try:
            callers = belonging.model_callers(audit.AuditBackend(backend, place), today - timedelta(days=30), today)
        except Exception as exc:  # noqa: BLE001
            log.warning("belonging model callers: %s", type(exc).__name__)
            aws["unknown"].append("Could not read which role calls which AI model.")
    else:
        aws["unknown"].append("No organisation trail is connected, so nothing is known about what was created together.")
    return belonging.candidates(bill, aws, made, callers)


def _read_clients():
    """Read-only AWS clients through the role the operator named, or None."""
    from .. import customer
    role = customer.read_role()
    if role and role not in _READERS:
        from ..query.dependencies import role_clients
        _READERS[role] = role_clients(role)
    return _READERS.get(role)


def _list_prices(backend):
    """The AWS price list, with found prices kept in S3 for a week next to the other cached reports."""
    if "value" not in _PRICES:
        import boto3
        from ..query import commitments as ce
        from ..query.pricing import Prices
        scope = backend.scope
        bucket, _, prefix = scope.results_uri[len("s3://"):].partition("/")
        _PRICES["value"] = Prices(boto3.client("pricing", region_name="us-east-1"),
                                  ce.S3Store(boto3.client("s3", region_name=scope.region), bucket, prefix + "price-cache/", scope.account_id))
    return _PRICES["value"]


def _resource_facts(backend, account, region, resource, compare_to):
    """Live facts and the activity records of one resource, read side by side."""
    from concurrent.futures import ThreadPoolExecutor
    from decimal import Decimal
    from ..query import audit, resource_evidence, resource_facts
    resource_evidence._scope(backend, account, region)
    if not resource_evidence._RESOURCE.fullmatch(resource) or not resource_facts.COMPARE.fullmatch(compare_to):
        raise ValueError("invalid resource or size")
    clients, place, name = _read_clients(), os.environ.get("COSTLENS_AUDIT_LOCATION", "").strip(), resource_facts.record_name(resource)

    def price(size):
        found = _list_prices(backend).unit_price("AmazonEC2", {"instanceType": size, "regionCode": region, "operatingSystem": "Linux", "tenancy": "Shared", "preInstalledSw": "NA", "capacitystatus": "Used", "marketoption": "OnDemand"})
        return None if found is None else Decimal(str(found))

    def who():
        if not place or not audit.WORD.fullmatch(name.lower()):
            return {}
        try:
            found = audit.search(audit.AuditBackend(backend, place), audit.validate({"kind": "changed", "names": [name], "accounts": [account]}, date.fromisoformat(backend.scope.reference_date)))
            return resource_facts.history(found, name)
        except Exception as exc:  # noqa: BLE001 - the other facts stay useful without the records
            log.warning("activity of %s: %s", name[:80], type(exc).__name__)
            return {"created_by": "The activity records could not be read."}
    with ThreadPoolExecutor(1) as side:
        records = side.submit(who)
        try:
            facts = resource_facts.read(clients, account, region or "us-east-1", resource, compare_to=compare_to, price=price,
                                        billed=lambda: resource_evidence.last_server_type(backend, account, region, resource)) if clients else {"status": "unavailable", "reason": "No read-only role is configured"}
        except (ValueError, PermissionError):
            raise
        except Exception as exc:  # noqa: BLE001 - an account that cannot be read still has its bill and its records
            log.warning("live facts of %s: %s", name[:80], type(exc).__name__)
            facts = {"status": "ok", "resource": name, "exists": None, "not_known": [f"AWS did not let CostLens read this resource ({type(exc).__name__})."]}
        return {**facts, **records.result()}


def _bucket_storage(backend):
    """What S3 Storage Lens says about each bucket: stored bytes and the bytes held by old versions. None when it is not connected."""
    if "storage-lens" not in backend.scope.tables:
        return None
    try:
        from ..query.athena import _literal
        table, accounts = backend._table("storage-lens"), ",".join("?" for _ in backend.scope.accounts)
        metric = lambda name, alias: f"sum(CASE WHEN metric_name = '{name}' THEN try_cast(metric_value AS DOUBLE) END) AS {alias}"
        sql = (f"WITH b AS (SELECT aws_account_number AS account_id, bucket_name, max(report_date) AS report_date, {metric('StorageBytes', 'storage')}, "
               f"{metric('NonCurrentVersionStorageBytes', 'noncurrent')} FROM {table} WHERE dt = (SELECT max(dt) FROM {table}) AND record_type = 'BUCKET' "
               f"AND storage_class <> '' AND aws_account_number IN ({accounts}) GROUP BY 1, 2) SELECT account_id, bucket_name, report_date, "
               f"CAST(storage AS VARCHAR) AS storage_bytes, CAST(coalesce(noncurrent, 0) AS VARCHAR) AS noncurrent_bytes FROM b WHERE storage > 0 ORDER BY storage DESC LIMIT {backend.scope.max_rows}")
        return backend._execute("storage-lens", sql, list(map(_literal, backend.scope.accounts)))[0]
    except Exception:  # noqa: BLE001 - without these figures a policy about bucket size says that it is not known
        return None


def _governance(backend):
    from ..query.cloud_governance_report import CloudGovernance, load_policies
    config = load_policies()
    budgets = organizations = None
    try:
        import boto3  # noqa: F401 - absent in the local build
        from .. import customer
        if config and any(p["kind"] == "budget_coverage" for p in config["policies"]):
            budgets = customer.client("budgets", "us-east-1")
        if config and config.get("organization"):
            organizations = customer.client("organizations", "us-east-1")
    except ImportError:
        pass
    report = CloudGovernance(backend, config, budgets, organizations).run()
    report["bucket_storage"] = _bucket_storage(backend)
    if report.get("state") != "ok":
        return {"status": "unavailable", "reason": report.get("reason", "No governance evidence")}
    return {"status": "ok", "summary": report}


def _optimization_rules(region):
    """Rules for the Optimize report, from the rules store (re-read at most once a minute there)."""
    from ..query.optimization_rules import Rules
    return Rules.bundled()


def _code_version():
    """Digest of the Optimize code: a deploy invalidates cached reports from older code (a rules edit changes rules.digest)."""
    import hashlib
    from pathlib import Path
    root = Path(__file__).resolve().parents[1] / "query"
    digest = hashlib.sha256()
    for name in ("optimize_lake.py", "optimization_rules.py", "cloudwatch_rules.py", "commitments.py", "signal_engine.py", "ec2_other_rules.py",
                 "ec2_other_plain.py", "vpc_rules.py", "vpc_plain.py", "network_firewall_rules.py", "rds_rules.py"):  # the rules themselves: rules.digest
        path = root / name
        if path.exists():
            digest.update(path.read_bytes())
    return digest.hexdigest()[:12]


CODE_VERSION = _code_version()


def _optimization_report(backend):
    """The full Optimize report, cached in this container and in S3 (shared by every container).

    The cache key includes a digest of the rules, so an edit in the rules table rebuilds the report on the next request."""
    import time
    ttl = float(os.environ.get("COSTLENS_OPT_REPORT_HOURS", "6")) * 3600
    rules = _optimization_rules(backend.scope.region)
    from ..query import environment_facts
    stated = environment_facts.digest(environment_facts.of(backend))  # what Memory says about the accounts: a change rebuilds the report
    key = ("optimization-report", backend.scope.workspace_id, backend.scope.accounts, backend.scope.reference_date, rules.digest, CODE_VERSION, stated)
    hit = _REPORTS.get(key)
    if hit and time.monotonic() - hit[0] < ttl:
        return hit[1]
    from ..query import commitments as ce, optimize_lake
    from ..query.pricing import Prices
    store = prices = commitments = None
    try:
        import boto3
        scope = backend.scope
        bucket, _, prefix = scope.results_uri[len("s3://"):].partition("/")
        s3 = boto3.client("s3", region_name=scope.region)
        store = ce.S3Store(s3, bucket, prefix + "reports/", scope.account_id)
        cached = store.get(f"optimization-{scope.workspace_id}.json")
        if (cached and time.time() - cached.get("epoch", 0) < ttl and cached.get("reference_date") == scope.reference_date
                and cached.get("rules_digest") == rules.digest and cached.get("code_version") == CODE_VERSION and cached.get("environment", environment_facts.digest({"environment": {}, "shared": []})) == stated):
            _REPORTS[key] = (time.monotonic(), cached["report"])
            return cached["report"]
        commitments = ce.from_environment(scope)
        prices = Prices(boto3.client("pricing", region_name="us-east-1"), ce.S3Store(s3, bucket, prefix + "price-cache/", scope.account_id))
    except Exception:  # noqa: BLE001 - without AWS access the report still builds from Athena alone
        store = None
    report = optimize_lake.Report(backend, commitments=commitments, prices=prices, rules=rules).build()
    if report.get("state") == "ok":
        _REPORTS[key] = (time.monotonic(), report)
        if store is not None:
            try:
                store.put(f"optimization-{backend.scope.workspace_id}.json",
                          {"epoch": time.time(), "reference_date": backend.scope.reference_date, "rules_digest": rules.digest,
                           "code_version": CODE_VERSION, "environment": stated, "report": report})
            except Exception:  # noqa: BLE001 - the cache is an optimisation only
                pass
    return report


_GONE, GONE_SECONDS = {}, 600


def _missing(backend, rows: list[dict], label: str) -> tuple[set, int]:
    """Which of these recommendations are about deleted resources. Asked again after ten minutes."""
    import time
    from ..query import alive
    clients = _read_clients()
    if clients is None or not rows:
        return set(), 0
    inside = [r for r in rows if str(r.get("account_id")) in backend.scope.accounts]
    key = (label, backend.scope.workspace_id, backend.scope.accounts, hash(tuple(alive.target(r) for r in inside)))
    hit = _GONE.get(key)
    if not hit or time.monotonic() - hit[0] > GONE_SECONDS:
        if len(_GONE) > 50:
            _GONE.clear()
        hit = _GONE[key] = (time.monotonic(), alive.gone(clients, inside))
    return hit[1]


def _live_report(backend):
    """The Optimize report without recommendations for resources that were deleted in the meantime."""
    from ..query import alive
    report = _optimization_report(backend)
    if report.get("state") != "ok":
        return report
    missing, unread = _missing(backend, sorted(report["recommendations"], key=lambda r: -(r.get("monthly_savings_usd") or 0)) + (report.get("governance") or {}).get("findings", []), "report")
    return alive.prune(report, missing, unread) if missing or unread else report


def _only_alive(backend, result: dict, field: str) -> dict:
    """The same for the plain lists of AWS recommendations that the agent reads."""
    from ..query import alive
    if result.get("status") != "ok" or not result.get(field):
        return result
    missing, _ = _missing(backend, result[field], field)
    rows = [r for r in result[field] if alive.target(r) not in missing]
    left_out = len(result[field]) - len(rows)
    return {**result, field: rows, "note": f"{result.get('note', '')} {left_out} more are about resources that no longer exist, and are left out.".strip()} if left_out else result


def _by_application(backend, report, view, definitions, value):
    """Optimize by application: the recommendations of the report, each in the business group its resource is billed in."""
    import hashlib
    from ..query import optimize_apps, optimize_lake, virtual_tags
    if not isinstance(definitions, dict) or len(definitions) != 1:
        raise ValueError("choose one business group")
    key, definition = next(iter(definitions.items()))
    definition = virtual_tags.validate(definition)
    if view == "application" and (not isinstance(value, str) or value not in virtual_tags.values(definition)):
        raise ValueError("unknown application")
    today = date.fromisoformat(backend.scope.reference_date)
    start = today - timedelta(days=30)
    recs = sorted((r for r in report["recommendations"] if r.get("kind", "resource") == "resource"), key=lambda r: -(r.get("monthly_savings_usd") or 0))
    mark = hashlib.sha256(json.dumps([definition, [r["id"] for r in recs]], sort_keys=True).encode()).hexdigest()[:20]
    held = _cached(backend, "optimize_places" + mark, lambda: {"status": "ok", "found": optimize_apps.athena_places(backend, definition, recs, start, today),
                                                              "preview": virtual_tags.athena_preview(backend, definition, start, today)})
    base = {**optimize_lake.common(report), "view": view, "group": str(key), "rest": definition["default"]}
    if view == "applications":
        return {**base, **optimize_apps.applications(report, definition, held["preview"], held["found"])}
    name = value if view == "application" else None
    resources = _cached(backend, "optimize_resources" + mark + json.dumps(name), lambda: {"status": "ok", **optimize_apps.athena_resources(backend, definition, name, start, today)}) if name is not None else None
    found = optimize_apps.application(report, definition, held["preview"], held["found"], name, resources)
    found["recommendations"], found["rule_plain"] = optimize_lake._compact(found["recommendations"])
    return optimize_lake._bounded({**base, **found}, "recommendations")


def _resource_costs(backend, resources, definitions, daily=False):
    """The cost of each named resource over the last 30 days, or day by day over the last 95, in the accounts of this scope only."""
    import hashlib
    from ..query import policy_costs, virtual_tags
    if (not isinstance(resources, list) or not 1 <= len(resources) <= 2000 or any(
            not isinstance(r, dict) or set(r) != {"kind", "account", "id"} or r["kind"] not in policy_costs.MARKS
            or not isinstance(r["account"], str) or not re.fullmatch(r"\d{12}", r["account"])
            or not isinstance(r["id"], str) or not policy_costs.ID.fullmatch(r["id"]) for r in resources)):
        raise ValueError("give 1 to 2000 resources, each with a kind, an account and an ID")
    definition = None
    if definitions:
        if not isinstance(definitions, dict) or len(definitions) != 1:
            raise ValueError("choose one business group")
        definition = virtual_tags.validate(next(iter(definitions.values())))
    today = date.fromisoformat(backend.scope.reference_date)
    if daily is True:
        start = today - timedelta(days=95)
        mark = hashlib.sha256(json.dumps(["days", resources], sort_keys=True).encode()).hexdigest()[:20]
        return _cached(backend, "resource_days" + mark, lambda: {"status": "ok", "window": {"start": start.isoformat(), "end": today.isoformat()},
                                                                 "days": policy_costs.athena_days(backend, resources, start, today)})
    start = today - timedelta(days=30)
    mark = hashlib.sha256(json.dumps([definition, resources], sort_keys=True).encode()).hexdigest()[:20]
    return _cached(backend, "resource_costs" + mark, lambda: {"status": "ok", "window": {"start": start.isoformat(), "end": today.isoformat()},
                                                              **policy_costs.athena_costs(backend, resources, start, today, definition)})


_SAFE, SAFE_SECONDS = {}, 900


def _safety(backend, ids):
    """A live check of what uses the resource of each recommendation. Each answer is kept for fifteen minutes."""
    import time
    from concurrent.futures import ThreadPoolExecutor
    from ..query import dependencies, safety
    if not isinstance(ids, list) or not 1 <= len(ids) <= safety.MAX_IDS or any(not isinstance(i, str) or not 0 < len(i) <= 200 for i in ids):
        raise ValueError(f"give 1 to {safety.MAX_IDS} recommendation IDs")
    if getattr(backend, "source", "cur") == "azure":  # Azure's own records: the hourly resource list, its metrics and the Activity Log
        from ..query import azure_optimize, azure_safety, azure_topology
        report = azure_optimize.report(backend)
        if report.get("state") != "ok":
            return {"status": "unavailable", "reason": report.get("reason", "No optimization evidence")}
        wanted = set(ids)
        recs = [r for r in report["recommendations"] if r["id"] in wanted and r.get("kind") == "resource"]
        doc, _ = azure_topology.load()
        return {"status": "ok", "checks": azure_safety.checks(recs, doc, date.fromisoformat(backend.scope.reference_date)), "why": {}, "read": doc is not None,
                "known": [{"id": r["id"]} for r in recs]}
    if getattr(backend, "source", "cur") == "gcp":  # Google's hourly resource list; nothing is changed in Google Cloud
        from ..query import gcp_optimize, gcp_safety, gcp_topology
        report = gcp_optimize.report(backend)
        if report.get("state") != "ok":
            return {"status": "unavailable", "reason": report.get("reason", "No optimization evidence")}
        wanted = set(ids)
        recs = [r for r in report["recommendations"] if r["id"] in wanted and r.get("kind") == "resource"]
        doc, _ = gcp_topology.load()
        return {"status": "ok", "checks": gcp_safety.checks(recs, doc, date.fromisoformat(backend.scope.reference_date)), "why": {}, "read": doc is not None,
                "known": [{"id": r["id"]} for r in recs]}
    report = _live_report(backend)
    if report.get("state") != "ok":
        return {"status": "unavailable", "reason": report.get("reason", "No optimization evidence")}
    wanted = set(ids)
    recs = [r for r in report["recommendations"] if r["id"] in wanted and str(r.get("account_id")) in backend.scope.accounts]
    plan, clients, checks, now = safety.plan(recs), _read_clients(), {}, time.monotonic()
    if clients is not None:
        todo = []
        for what, items in plan["wanted"].items():
            for one in items:
                hit = _SAFE.get((backend.scope.workspace_id, one["id"], what))
                if hit and now - hit[0] < SAFE_SECONDS:
                    checks[one["id"]] = hit[1]
                else:
                    todo.append((what, one))
        if len(_SAFE) > 2000:
            _SAFE.clear()
        with ThreadPoolExecutor(6) as pool:
            for (what, one), found in zip(todo, pool.map(lambda job: dependencies.check(clients, job[1], job[0]), todo)):
                found = {k: found.get(k) for k in ("verdict", "headline", "facts", "steps", "unknown")}
                checks[one["id"]] = found
                _SAFE[(backend.scope.workspace_id, one["id"], what)] = (now, found)
    return {"status": "ok", "checks": checks, "why": plan["why"], "read": clients is not None,
            "known": [{"id": r["id"], "rollback_possible": r.get("rollback_possible")} for r in recs]}


def dispatch(backend: AthenaBackend, name: str, arguments: dict):
    from ..workflow import tools as workflow_tools
    arguments = dict(arguments)
    if getattr(backend, "source", "cur") == "azure" and name not in AZURE_TOOLS:
        raise PermissionError("This is not available for Azure yet.")
    if getattr(backend, "source", "cur") == "gcp" and name not in GCP_TOOLS:
        raise PermissionError("This is not available for Google Cloud yet.")
    access = arguments.pop("_access_context", None)
    context = workflow_tools.from_wire(access, backend.scope.workspace_id, backend.scope.accounts) if access else None
    if os.environ.get("COSTLENS_REQUIRE_ACCESS_CONTEXT") == "true" and context is None:
        raise PermissionError("Trusted application access context is required.")
    if name in workflow_tools.FIELDS:
        return workflow_tools.dispatch(backend, name, arguments, context)
    if context and (not context.unrestricted or context.teams):
        if name.startswith("dashboard_") or name in INVESTIGATION_NAMES or context.teams:
            raise PermissionError("Use a scoped workflow tool for this view.")
        backend = workflow_tools.narrow_backend(backend, context)
    if name not in NAMES or not isinstance(arguments, dict):
        raise PermissionError("tool is outside the fixed allow-list")
    if name == "query_costs":
        arguments.setdefault("credits", "exclude")  # the same default as the dashboards
    spec = next(spec for spec in SPECS if spec["name"] == name)["input_schema"]
    if set(arguments) - set(spec["properties"]) or not set(spec["required"]) <= set(arguments):
        raise ValueError("tool fields do not match its schema")
    if name.startswith("dashboard_"):
        from ..query import cloud_dashboard
        if name == "dashboard_kpis":
            from concurrent.futures import ThreadPoolExecutor
            from ..query import kpi_tracker, kpis
            made, today, group = backend.with_virtual(arguments.get("virtual") or {}), date.fromisoformat(backend.scope.reference_date), arguments.get("group") or ""
            if not isinstance(group, str) or group and group != "account" and not group.startswith(("tag:", "vtag:")):
                raise ValueError("unknown group")
            tags = json.dumps(made.virtual, sort_keys=True)
            def goals_for(cloud):  # the goals people wrote, checked again here against this cloud's fields: only checked goals reach the bill
                from ..query import custom_goals
                raw = arguments.get("goals") or []
                if not isinstance(raw, list) or len(raw) > custom_goals.MAX_GOALS or any(not isinstance(g, dict) or set(g) != {"id", "spec"} or not isinstance(g["id"], int) or isinstance(g["id"], bool) or not 0 < g["id"] < 10**9 for g in raw):
                    raise ValueError("invalid goals")
                return [{"id": g["id"], "spec": custom_goals.validate(g["spec"], cloud)} for g in raw]
            if getattr(backend, "source", "cur") == "gcp":  # the own KPIs and the KPI list from the Google Cloud export
                from ..query import gcp_kpi_tracker, gcp_kpis
                written = goals_for("gcp")
                own = _cached(backend, name + tags, lambda: {"status": "ok", "facts": gcp_kpis.athena_facts(made, today)})
                tracker = _cached(backend, name + "tracker" + json.dumps(group) + tags + json.dumps(written, sort_keys=True), lambda: {"status": "ok", "facts": gcp_kpi_tracker.athena_facts(made, group, today, written)})
                return {"status": "ok", "facts": own["facts"], "tracker": tracker["facts"]}
            if getattr(backend, "source", "cur") == "azure":  # the own KPIs from the Azure export; the AWS KPI list has no Azure version
                from ..query import azure_kpi_tracker, azure_kpis
                written = goals_for("azure")
                own = _cached(backend, name + tags, lambda: {"status": "ok", "facts": azure_kpis.athena_facts(made, today)})
                tracker = _cached(backend, name + "tracker" + json.dumps(group) + tags + json.dumps(written, sort_keys=True), lambda: {"status": "ok", "facts": azure_kpi_tracker.athena_facts(made, group, today, written)})
                return {"status": "ok", "facts": own["facts"], "tracker": tracker["facts"]}
            with ThreadPoolExecutor(1) as side:  # both read the same bill, side by side
                own = side.submit(_cached, backend, name + tags, lambda: {"status": "ok", "facts": kpis.athena_facts(made, today)})
                written = goals_for("aws")
                tracker = _cached(backend, name + "tracker" + json.dumps(group) + tags + json.dumps(written, sort_keys=True),
                                  lambda: {"status": "ok", "facts": kpi_tracker.athena_facts(made, group, today, written)})
                return {"status": "ok", "facts": own.result()["facts"], "tracker": tracker["facts"]}
        if name == "dashboard_azure":
            from ..query import azure_costs
            period = azure_costs.check_period(arguments["period"])
            return _cached(backend, name + period, lambda: {"status": "ok", "facts": azure_costs.athena_facts(backend, period, date.fromisoformat(backend.scope.reference_date))})
        if name == "dashboard_gcp":
            from ..query import gcp_costs
            period = gcp_costs.check_period(arguments["period"])
            return _cached(backend, name + period, lambda: {"status": "ok", "facts": gcp_costs.athena_facts(backend, period, date.fromisoformat(backend.scope.reference_date))})
        if name == "dashboard_showback":
            from ..query import bill, showback, virtual_tags
            month = bill.check_month(arguments["month"], date.fromisoformat(backend.scope.reference_date))
            definition = virtual_tags.validate(arguments["definition"])
            import hashlib
            shared = showback.check_shared(arguments.get("shared"))
            return _cached(backend, name + month + hashlib.sha256(json.dumps([definition, shared], sort_keys=True).encode()).hexdigest(),
                           lambda: {"status": "ok", "facts": showback.athena_facts(backend, month, definition, shared)})
        if name == "dashboard_bill":
            from ..query import bill
            month = bill.check_month(arguments["month"], date.fromisoformat(backend.scope.reference_date))
            return _cached(backend, name + month, lambda: {"status": "ok", "facts": bill.athena_facts(backend, month)})
        if name == "dashboard_kubernetes":
            from ..query import kubernetes
            days = kubernetes.check_days(arguments["days"])
            return _cached(backend, name + str(days), lambda: {"status": "ok", "facts": kubernetes.athena_facts(backend, days, date.fromisoformat(backend.scope.reference_date))})
        if name == "dashboard_aicost":
            from ..query import aicost
            if getattr(backend, "source", "cur") == "azure":  # the AI lines of the Azure export
                from ..query import azure_aicost as aicost
            if getattr(backend, "source", "cur") == "gcp":  # the AI lines of the Google Cloud export
                from ..query import gcp_aicost as aicost
            made = backend.with_virtual(arguments.get("virtual") or {})
            days = aicost.check_days(arguments["days"])
            return _cached(backend, name + json.dumps([days, made.virtual], sort_keys=True),
                           lambda: {"status": "ok", "facts": aicost.athena_facts(made, days, date.fromisoformat(backend.scope.reference_date))})
        if name == "dashboard_governance":
            return _cached(backend, name, lambda: _governance(backend))
        if name == "dashboard_optimization":
            from ..query import optimize_lake
            view = arguments.get("view") or "overview"
            if not isinstance(view, str) or not re.fullmatch(r"overview|actions|waste|commitments|governance|(ai/)?(overview|applications|application|unplaced|idle|idle:[a-z]{1,20}|section:[a-z]{1,20}|service:[a-z0-9_]{1,40})", view):
                raise ValueError("view must be overview, actions, waste, commitments, governance, applications, application, unplaced, idle, idle:<id>, section:<id> or service:<key>")
            from ..query import optimize_ai
            ai_only, view = view.startswith(optimize_ai.PREFIX), view.removeprefix(optimize_ai.PREFIX)  # the AI providers workspace reads the AI kind of service alone
            if getattr(backend, "source", "cur") == "azure":
                from ..query import azure_optimize
                # Actions, Commitments and Govern come later for Azure; the views by application read the Azure business groups
                if view in ("actions", "waste", "commitments", "governance"):
                    raise PermissionError("This is not available for Azure yet.")
                report = azure_optimize.report(backend)
            elif getattr(backend, "source", "cur") == "gcp":  # Google Recommender and CostLens's own checks on Google's resource list
                from ..query import gcp_optimize
                if view in ("actions", "waste", "commitments", "governance", "applications", "application", "unplaced"):
                    raise PermissionError("This is not available for Google Cloud yet.")
                report = gcp_optimize.report(backend)
            else:
                report = _live_report(backend)
            if report.get("state") != "ok":
                return {"status": "unavailable", "reason": report.get("reason", "No optimization evidence")}
            report, view = optimize_ai.choose(report, (optimize_ai.PREFIX if ai_only else "") + view)  # a cloud's page shows everything but AI
            if view in ("applications", "application", "unplaced"):
                return {"status": "ok", "summary": _by_application(backend, report, view, arguments.get("virtual"), arguments.get("value"))}
            if arguments.get("virtual") or arguments.get("value"):
                raise ValueError("only the application views take a business group")
            return {"status": "ok", "summary": optimize_lake.view(report, view)}
        if name == "dashboard_safety":
            return _safety(backend, arguments["ids"])
        if name == "dashboard_resource_costs":
            return _resource_costs(backend, arguments.get("resources"), arguments.get("virtual"), arguments.get("daily"))
        if name == "dashboard_commitments":
            if getattr(backend, "source", "cur") == "azure":  # Azure's reservations, savings plans and recommendations; nothing is bought
                from ..query import azure_commitments
                return azure_commitments.dashboard(backend, arguments.get("page"), arguments.get("params") or {})
            if getattr(backend, "source", "cur") == "gcp":  # Google's committed use discounts and recommendations; nothing is bought here
                from ..query import gcp_commitments
                return gcp_commitments.dashboard(backend, arguments.get("page"), arguments.get("params") or {})
            from ..query import commitments_console
            return commitments_console.dashboard(backend, arguments.get("page"), arguments.get("params") or {})
        if name == "dashboard_query":
            return cloud_dashboard.dashboard(backend.with_virtual(arguments["virtual"]) if arguments.get("virtual") else backend, arguments["query"])
        if name == "dashboard_virtual":
            from ..query import virtual_tags
            today = date.fromisoformat(backend.scope.reference_date)
            return {"status": "ok", "preview": virtual_tags.athena_preview(backend, arguments["definition"], today - timedelta(days=30), today)}
        if name == "dashboard_topology":
            account = arguments.get("account") or next((a for a in backend.scope.accounts if a != "(no project)"), backend.scope.accounts[0])
            if set(arguments) - {"account"} or not isinstance(account, str) or account not in backend.scope.accounts:
                raise PermissionError("requested account is outside the configured CostLens scope")
            if getattr(backend, "source", "cur") == "azure":
                return {"status": "ok", "found": _azure_topology(backend, account)}
            if getattr(backend, "source", "cur") == "gcp":
                return {"status": "ok", "found": _gcp_topology(backend, account)}
            return _cached(backend, f"{name}:{account}", lambda: {"status": "ok", "found": _topology(backend, account)})
        if name == "dashboard_belonging":
            return _cached(backend, name, lambda: {"status": "ok", "found": _belonging(backend)})
        if name == "dashboard_group_clues":
            from ..query import group_clues
            today = date.fromisoformat(backend.scope.reference_date)
            return _cached(backend, name, lambda: {"status": "ok", "clues": group_clues.athena_clues(backend, today - timedelta(days=30), today)})
        if name == "dashboard_sections":
            from ..query import whatif
            azure = getattr(backend, "source", "cur") in ("azure", "gcp")
            if getattr(backend, "source", "cur") == "azure":  # the same answer from the Azure cost export
                from ..query import azure_whatif as whatif
            elif getattr(backend, "source", "cur") == "gcp":  # and from the Google Cloud billing export
                from ..query import gcp_whatif as whatif
            account = arguments.get("account") or ""
            if account and account not in backend.scope.accounts:
                raise PermissionError("requested account is outside this workspace")
            made = _cached(backend, name + account, lambda: {"status": "ok", "facts": whatif.athena_sections(backend, date.fromisoformat(backend.scope.reference_date), account)})
            names = dict(backend.scope.account_names or {}) if azure else _account_names(backend)
            return {**made, "accounts": [{"id": a, "name": n or a, "billed": a in backend.scope.accounts} for a, n in names.items()] if names else []}
        if name == "dashboard_stopped":
            from ..query import dependencies, whatif
            clients = _read_clients()
            if clients is None:
                return {"status": "unavailable", "reason": "No read-only role is configured"}

            def find():
                regions = [r for r in cloud_dashboard.dimensions(backend).get("region", []) if (r["value"] if isinstance(r, dict) else r) in whatif.REGIONS]
                places = [[a, r["value"] if isinstance(r, dict) else r] for a in backend.scope.accounts for r in regions]
                servers, missed = dependencies.stopped(clients, places)
                costs = whatif.athena_costs(backend, [i for s in servers for i in (*s["disks"], *s["addresses"])], date.fromisoformat(backend.scope.reference_date))
                return {"status": "ok", "servers": servers, "costs": costs, "missed": missed}
            return _cached(backend, name, find)
        if name == "dashboard_whatif":
            from ..query import whatif
            if getattr(backend, "source", "cur") == "azure":
                from ..query import azure_whatif as whatif
            elif getattr(backend, "source", "cur") == "gcp":
                from ..query import gcp_whatif as whatif
            return _cached(backend, name + json.dumps(arguments, sort_keys=True),
                           lambda: {"status": "ok", "facts": whatif.athena_facts(backend.with_virtual(arguments.get("virtual") or {}), arguments["filters"], arguments["words"], arguments["topic"], date.fromisoformat(backend.scope.reference_date),
                                                                                 arguments.get("section") or "", arguments.get("kind") or "", arguments.get("find") or "", arguments.get("page") or 1)})
        if name in ("dashboard_checks", "dashboard_names"):
            from ..query import dependencies
            clients = _read_clients()
            if clients is None:
                return {"status": "unavailable", "reason": "No read-only role is configured"}
            wanted = arguments.get("places") if name == "dashboard_names" else [[i.get("account"), i.get("region")] for i in arguments["items"]]
            if not isinstance(wanted, list) or any(not isinstance(p, list) or len(p) != 2 or p[0] not in backend.scope.accounts for p in wanted):
                raise PermissionError("requested account is outside this workspace")
            if name == "dashboard_names":
                return _cached(backend, name + json.dumps(sorted(wanted)), lambda: {"status": "ok", "names": dependencies.names(clients, wanted) if wanted else {}, "accounts": _account_names(backend)})
            if arguments.get("trails"):
                return {"status": "ok", "checks": [dependencies.trails(clients, account, backend.scope.region) for account in backend.scope.accounts[:5]]}
            return {"status": "ok", "checks": dependencies.check_all(clients, arguments["items"], arguments["action"], off=arguments.get("off"), zone=arguments.get("zone") or 0, lines=arguments.get("lines") or {})}
        if name == "dashboard_audit":
            from ..query import audit
            place = os.environ.get("COSTLENS_AUDIT_LOCATION", "").strip()
            if not place:
                return {"status": "unavailable", "reason": "No organisation trail is connected"}
            records = audit.AuditBackend(backend, place)
            found = audit.search(records, audit.validate(arguments["filters"], date.fromisoformat(backend.scope.reference_date)))
            return {"status": "ok", "found": found, "names": _account_names(backend)}
        if name == "dashboard_code_prices":
            from ..query import code_prices
            return {"status": "ok", "prices": code_prices.lookup(_list_prices(backend), arguments.get("asks"))}
        if name == "dashboard_prices":
            from ..query import whatif
            return {"status": "ok", "prices": whatif.list_prices(_list_prices(backend), arguments["wanted"])}
        if name == "dashboard_dimensions":
            return {"status":"ok","dimensions":cloud_dashboard.dimensions(backend)}
        return {"status":"ok","data_status":cloud_dashboard.status(backend)}
    if name == "query_costs":
        raw = dict(arguments)
        filters = raw.pop("filters")
        if not isinstance(filters, list) or len(filters) > 8:
            raise ValueError("filters must be a bounded list")
        mapped = {}
        for entry in filters:
            if not isinstance(entry, dict) or set(entry) != {"dimension", "values"} or entry["dimension"] in mapped:
                raise ValueError("invalid or duplicate filter dimension")
            mapped[entry["dimension"]] = entry["values"]
        def actual(dimension):  # tag:team names the tag; the bill may call it user_team
            wanted = dimension[4:] if isinstance(dimension, str) and dimension.startswith("tag:") else None
            if wanted is None or wanted in backend.scope.tag_keys:
                return dimension
            return next(("tag:" + k for k in backend.scope.tag_keys if tag_name(k) == tag_name(wanted)), dimension)
        raw["filters"] = {actual(k): v for k, v in mapped.items()}
        raw["group_by"] = actual(raw.get("group_by"))
        return backend.query(raw)
    if name == "data_coverage":
        return backend.coverage(**arguments)
    if name == "recommendation_detail":
        if getattr(backend, "source", "cur") == "azure":
            return azure_recommendation_detail(backend, arguments["recommendation_id"])
        if getattr(backend, "source", "cur") == "gcp":
            return gcp_recommendation_detail(backend, arguments["recommendation_id"])
        return recommendation_detail(backend, arguments["recommendation_id"])
    if name in ("gcp_resource_facts", "gcp_resource_usage"):
        if getattr(backend, "source", "cur") != "gcp":
            raise PermissionError("This reads Google Cloud only.")
        from ..query import gcp_evidence, gcp_topology
        doc, why = gcp_topology.load()
        if name == "gcp_resource_facts":
            return gcp_evidence.facts(doc, arguments["resource"], why)
        return gcp_evidence.usage(backend, arguments["resource"], arguments["days"], doc)
    if name in ("azure_resource_facts", "azure_resource_usage"):
        if getattr(backend, "source", "cur") != "azure":
            raise PermissionError("This tool reads Azure only.")
        from ..query import azure_evidence, azure_topology
        if name == "azure_resource_facts":
            doc, why = azure_topology.load()
            return azure_evidence.facts(doc, arguments["resource"], why)
        return azure_evidence.usage(backend, arguments["resource"], arguments["days"])
    if name == "resource_facts":
        return _resource_facts(backend, **arguments)
    if name in ("resource_usage", "peer_resources", "bucket_profile"):
        from ..query import resource_evidence
        return getattr(resource_evidence, name)(backend, **arguments)
    if name == "list_recommendations":
        return _only_alive(backend, backend.recommendations(**arguments), "recommendations")
    if name == "list_opportunities":
        return _only_alive(backend, backend.opportunities(**arguments), "opportunities")
    if not all(isinstance(arguments[k], str) for k in ("account", "bucket")):
        raise ValueError("storage selectors must be strings")
    if arguments["account"] and arguments["account"] not in backend.scope.accounts:
        raise PermissionError("requested account is outside this workspace")
    return backend.storage_metrics(arguments["account"], arguments["bucket"])


def lambda_handler(event, context):
    """Gateway supplies the tool identity in trusted Lambda client context."""
    custom = getattr(getattr(context, "client_context", None), "custom", {}) or {}
    name = custom.get("bedrockAgentCoreToolName", "")
    prefix = os.environ.get("COSTLENS_GATEWAY_TARGET", "finops") + "___"
    if not name.startswith(prefix):
        raise PermissionError("request did not identify a registered Gateway tool")
    import boto3
    from botocore.config import Config
    raw = os.environ.get("COSTLENS_ATHENA_SCOPE")
    if not raw:
        # Large scopes (many accounts) exceed Lambda's 4 KB environment limit and ship in the package.
        with open(os.environ["COSTLENS_ATHENA_SCOPE_FILE"], encoding="utf-8") as handle:
            raw = handle.read()
    scope = AthenaScope.from_dict(json.loads(raw))
    sdk_config = Config(connect_timeout=3, read_timeout=10, retries={"max_attempts": 2})
    backend = AthenaBackend(scope, boto3.client("athena", region_name=scope.region, config=sdk_config),
                            boto3.client("glue", region_name=scope.region, config=sdk_config))
    try:
        return dispatch(backend, name[len(prefix):], event)
    except ValueError as exc:
        return {"status": "rejected", "reason": "Invalid typed input: " + str(exc)[:300]}
    except (TypeError, KeyError, PermissionError, TimeoutError):
        return {"status": "rejected", "reason": "Tool input, configured scope or execution bounds were not satisfied."}
