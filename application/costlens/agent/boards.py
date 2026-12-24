"""Ready-made dashboards for the people who read an AWS bill. Each one is a normal dashboard with more tiles, so it can be changed and saved."""
from __future__ import annotations

from datetime import date, timedelta

from . import dashboard_plan
from .interpreter import Vocabulary, _month_start

TEAM = ("team", "owner", "squad", "business_unit", "department", "cost_center", "cost_centre")
APP = ("app", "application", "product", "project")
ENV = ("env", "environment", "stage")
AI = r"Bedrock|SageMaker|AmazonQ(?!uick)|Comprehend|Rekognition|Textract"
# id: (title, who it is for, what it shows, days or None for this month, splits, chart types)
BOARDS = {
    "executive": ("Executive overview", "Executives", "Where the month is heading, what changed and who spends it", None, ("service", TEAM, "region"), {"ranked": "treemap"}),
    "finance": ("Finance view", "Finance and procurement", "Cost by account and charge type, with the month-end figure", None, ("account", "line_item_type", "service"), {"change": "waterfall"}),
    "product": ("Product and team view", "Business and product owners", "Cost per team, application and environment", None, (TEAM, APP, ENV, "service"), {}),
    "finops": ("FinOps working view", "FinOps practitioners", "Daily pattern per service, what moved, and the split behind it", None, ("service", "usage_type", TEAM, "line_item_type", "region"),
               {"trend": "heatmap", "change": "waterfall"}),
    "engineering": ("Engineering view", "Engineering, DevOps and platform", "The last 14 days by usage type and resource", 14, ("usage_type", "resource", "instance_type", "region"), {"trend": "heatmap"}),
    "ai": ("AI and Bedrock", "Everybody who pays for AI", "AI cost by service, model and caller", None, ("service", "model", "caller", "usage_type"), {}),
}


# The same boards for an Azure bill: account is the subscription, usage_type the meter, region the location.
AZURE_AI = r"Cognitive Services|OpenAI|Machine Learning|AI Services|Foundry|Bot Service"
AZURE_BOARDS = {
    "executive": ("Executive overview", "Executives", "Where the month is heading, what changed and who spends it", None, ("service", TEAM, "resource_group", "region"), {"ranked": "treemap"}),
    "finance": ("Finance view", "Finance and procurement", "Cost by subscription and charge type, with the month-end figure", None, ("account", "line_item_type", "service"), {"change": "waterfall"}),
    "product": ("Product and team view", "Business and product owners", "Cost per team, application, environment and resource group", None, (TEAM, APP, ENV, "resource_group"), {}),
    "finops": ("FinOps working view", "FinOps practitioners", "Daily pattern per service, what moved, and the split behind it", None, ("service", "usage_type", "resource_group", TEAM, "region"),
               {"trend": "heatmap", "change": "waterfall"}),
    "engineering": ("Engineering view", "Engineering, DevOps and platform", "The last 14 days by meter, resource group and resource", 14, ("usage_type", "resource_group", "resource", "region"), {"trend": "heatmap"}),
    "ai": ("AI services", "Everybody who pays for AI", "Azure AI and machine learning cost by meter and resource", None, ("service", "usage_type", "resource", "resource_group"), {}),
}


# ...and for a Google Cloud bill: account is the project, usage_type the SKU, region the location, operation the pricing model.
GCP_AI = r"Vertex AI|Gemini|Generative|AI Platform|Document AI|Vision|Speech|Translat|Natural Language|Dialogflow"
GCP_BOARDS = {
    "executive": ("Executive overview", "Executives", "Where the month is heading, what changed and who spends it", None, ("service", TEAM, "account", "region"), {"ranked": "treemap"}),
    "finance": ("Finance view", "Finance and procurement", "Cost by project and cost type, with the month-end figure", None, ("account", "line_item_type", "operation", "service"), {"change": "waterfall"}),
    "product": ("Product and team view", "Business and product owners", "Cost per team, application, environment and project", None, (TEAM, APP, ENV, "account"), {}),
    "finops": ("FinOps working view", "FinOps practitioners", "Daily pattern per service, what moved, and the split behind it", None, ("service", "usage_type", "account", TEAM, "region"),
               {"trend": "heatmap", "change": "waterfall"}),
    "engineering": ("Engineering view", "Engineering, DevOps and platform", "The last 14 days by SKU, project and resource", 14, ("usage_type", "account", "resource", "region"), {"trend": "heatmap"}),
    "ai": ("AI services", "Everybody who pays for AI", "Vertex AI, Gemini and other Google AI cost by SKU and resource", None, ("service", "usage_type", "resource", "account"), {}),
}


def _boards():
    from ..clouds import current
    return {"azure": AZURE_BOARDS, "gcp": GCP_BOARDS}.get(current(), BOARDS)


def listing(cloud: str = "aws") -> list[dict]:
    boards = {"azure": AZURE_BOARDS, "gcp": GCP_BOARDS}.get(cloud, BOARDS)
    return [{"id": key, "title": b[0], "for": b[1], "text": b[2]} for key, b in boards.items()]


def board(key: str, vocab: Vocabulary, today: date) -> dict:
    from ..clouds import is_azure
    boards = _boards()
    if not isinstance(key, str) or key not in boards:
        raise ValueError("This ready-made dashboard does not exist.")
    title, _, _, length, splits, looks = boards[key]
    first = _month_start(today)
    start, end = (today - timedelta(days=length), today) if length else (first, today) if today > first else (dashboard_plan._add_months(first, -1), first)
    notes, dims, filters = [], [], {}
    for split in splits:
        found = split if isinstance(split, str) else dashboard_plan._tag_key(vocab, split)
        if found and found not in dims:
            dims.append(found)
        elif not found:
            notes.append(f"There is no {split[0]} group yet. Make a business group called {split[0].capitalize()} and it appears here.")
    if key == "ai":
        from ..clouds import is_gcp
        services = dashboard_plan._values(vocab, "service", AZURE_AI if is_azure() else GCP_AI if is_gcp() else AI)
        if not services:
            return dashboard_plan._nothing("not_in_bill", "I found no AI service charges in your recent bills, so there is nothing to chart.")
        filters = {"service": services}
    plan = dashboard_plan.from_query({"start": start.isoformat(), "end": end.isoformat(), "group_by": dims[0], "filters": filters, "top_n": dashboard_plan.DEFAULT_TOP_N, "credits": "exclude"},
                                     title, None, "AI" if filters else "", dims[1] if len(dims) > 1 else None, today, dims[2:], looks)
    return {**plan, "notes": notes}
