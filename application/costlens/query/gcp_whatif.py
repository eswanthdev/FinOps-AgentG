"""What-if for Google Cloud: what is still running, from the Cloud Billing export in the lake, in the shape whatif.assess reads.

The same queries as Azure's (query/azure_whatif), with Google's columns: resource = resource ID, usage_type = SKU, operation = pricing
model, region = location, account = project. The export is read by day (Pacific time), so each day's cost is spread over its hours.
The cost is after credits, so a VM whose use a committed use discount already pays for saves nothing when it stops, as on the bill.
Amounts are in the bill's currency, in nano-units. Read only. Nothing is changed in Google Cloud.
"""
from __future__ import annotations

from datetime import date

from . import azure_whatif
from .gcp_backend import NET, PROJECT

GCP = {"table": "gcp", "resource": "coalesce(resource_id, '')", "service": "coalesce(nullif(service, ''), '(no service)')", "usage_type": "coalesce(sku, '')",
       "operation": "coalesce(pricing_model, '')", "region": "lower(coalesce(nullif(location, ''), 'global'))", "account": PROJECT, "cost": NET,
       "find": ("coalesce(resource_id, '')", "coalesce(resource_name, '')", "coalesce(sku, '')"), "name": "Google Cloud"}


def athena_sections(backend, today: date, account: str = "") -> dict:
    return azure_whatif.athena_sections(backend, today, account, shape=GCP)


def athena_facts(backend, filters: dict, words: list[str], topic: str, today: date, section: str = "", part: str = "", find: str = "", page: int = 1) -> dict:
    return azure_whatif.athena_facts(backend, filters, words, topic, today, section, part, find, page, shape=GCP)
