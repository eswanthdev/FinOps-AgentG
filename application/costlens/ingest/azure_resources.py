"""Copy the list of Azure resources, and which resources each one names, into the CostLens data lake for Topology.

The jobs function asks Azure Resource Graph, as the same read-only identity that reads the cost export and Advisor (Reader on the
subscription), for every resource of the subscriptions it can see: its ID, name, type, resource group and location. A resource's
settings name the resources it uses (a virtual machine its network card and disks, a network card its network and public
address, a web app its App Service plan). Only those IDs are kept, never the settings themselves. One JSON file is written to the
Azure bucket of the lake: azure/resources/inventory.json. Nothing is written to Azure.
"""
from __future__ import annotations

import json
import re
from datetime import datetime, timezone

from .azure_advisor import ARM, AdvisorError, Arm, _text, subscriptions
from .azure_export import config

KEY = "azure/resources/inventory.json"
GRAPH = f"{ARM}/providers/Microsoft.ResourceGraph/resources?api-version=2022-10-01"
QUERY = "Resources | project id, name, type, resourceGroup, location, subscriptionId, managedBy, sku, properties"
MAX_RESOURCES, MAX_REFS, PAGE, MAX_PAGES = 5000, 50, 1000, 10
# A top-level resource ID; anything after its name (a subnet of a network, an IP configuration of a card) belongs to it.
TOP = re.compile(r"/subscriptions/[0-9a-f-]{36}/resourcegroups/[^/\"\\\\\s]{1,90}/providers/[a-z0-9.]{2,80}/[a-z0-9]{1,80}/[^/\"\\\\\s]{1,260}", re.I)


def top(resource_id: str) -> str | None:
    m = TOP.match(resource_id or "")
    return m[0].lower() if m else None


def refs(item: dict, own: str) -> list[str]:
    """Top-level IDs that a resource's settings (and managedBy) name, other than itself."""
    text = json.dumps([item.get("properties"), item.get("managedBy")], default=str)
    found = dict.fromkeys(m[0].lower() for m in TOP.finditer(text))
    found.pop(own, None)
    return list(found)[:MAX_REFS]


_WORD = re.compile(r"[^A-Za-z0-9/._ -]")


def _word(value, size=40) -> str | None:
    """A short state or SKU name, never free text."""
    return _WORD.sub("", str(value))[:size] or None if isinstance(value, str) else None


def _count(value) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) and 0 <= value < 10**7 else None


def _day(value) -> str | None:
    m = re.match(r"(\d{4}-\d{2}-\d{2})", value) if isinstance(value, str) else None
    return m[1] if m else None


def facts(item: dict, kind: str) -> dict:
    """The few settings the Optimize checks read, as fixed small values: a disk's state, a machine's power state, how many apps a
    plan hosts, whether a public address is attached, how many backends a load balancer has. Nothing else is kept."""
    p = item.get("properties") if isinstance(item.get("properties"), dict) else {}
    sku = item.get("sku") if isinstance(item.get("sku"), dict) else {}
    size = lambda d: _count(d.get("diskSizeGB"))
    pools = lambda: [x.get("properties") or {} for x in (p.get("backendAddressPools") or []) if isinstance(x, dict)]
    found = {}
    if kind == "microsoft.compute/disks":
        found = {"state": _word(p.get("diskState")), "size_gb": size(p), "created": _day(p.get("timeCreated")), "sku": _word(sku.get("name"))}
    elif kind == "microsoft.compute/snapshots":
        found = {"size_gb": size(p), "created": _day(p.get("timeCreated")), "sku": _word(sku.get("name"))}
    elif kind == "microsoft.compute/virtualmachines":
        code = ((((p.get("extended") or {}).get("instanceView") or {}).get("powerState") or {}).get("code"))
        found = {"power": _word(code.rsplit("/", 1)[-1].lower()) if isinstance(code, str) else None}
    elif kind == "microsoft.network/publicipaddresses":
        found = {"attached": bool(p.get("ipConfiguration") or p.get("natGateway")), "sku": _word(sku.get("name"))}
    elif kind == "microsoft.web/serverfarms":
        found = {"sites": _count(p.get("numberOfSites")), "sku": _word(sku.get("name")), "tier": _word(sku.get("tier"))}
    elif kind == "microsoft.web/sites":
        found = {"state": _word(p.get("state"))}
    elif kind in ("microsoft.network/loadbalancers", "microsoft.network/applicationgateways"):
        found = {"backends": sum(len(x.get("backendIPConfigurations") or []) + len(x.get("loadBalancerBackendAddresses") or [])
                                 + len(x.get("backendAddresses") or []) for x in pools()), "sku": _word(sku.get("name"))}
    elif kind == "microsoft.network/natgateways":
        found = {"subnets": len(p.get("subnets") or [])}
    return {k: v for k, v in found.items() if v is not None}


def collect(arm: Arm, subs: list[dict], now: datetime | None = None) -> dict:
    now = now or datetime.now(timezone.utc)
    resources, errors, skip = [], [], None
    ids = [s["id"] for s in subs]
    for _ in range(MAX_PAGES):
        options = {"resultFormat": "objectArray", "$top": PAGE, **({"$skipToken": skip} if skip else {})}
        try:
            page = arm.post(GRAPH, {"subscriptions": ids, "query": QUERY, "options": options}, "The Azure resource list")
        except AdvisorError as exc:
            errors.append(str(exc))
            break
        for item in page.get("data") or []:
            own = top(str(item.get("id") or ""))
            if not own or len(resources) >= MAX_RESOURCES:
                continue
            kind = (_text(item.get("type"), 120) or "").lower()
            resources.append({"id": own, "name": _text(item.get("name"), 200) or own.rsplit("/", 1)[-1], "type": kind,
                              "group": _text(item.get("resourceGroup"), 90) or own.split("/")[4], "location": (_text(item.get("location"), 60) or "").lower(),
                              "subscription": str(item.get("subscriptionId") or own.split("/")[2]).lower(), "refs": refs(item, own), "facts": facts(item, kind)})
        skip = page.get("$skipToken")
        if not skip or len(resources) >= MAX_RESOURCES:
            break
    if len(resources) >= MAX_RESOURCES:
        errors.append(f"Only the first {MAX_RESOURCES} resources were read.")
    resources.sort(key=lambda r: r["id"])
    return {"version": 1, "read_at": now.replace(microsecond=0).isoformat(), "subscriptions": subs, "resources": resources, "errors": errors}


def run() -> dict:
    """The scheduled step: read Resource Graph, write the file. The cost export copy and Advisor are separate steps."""
    import os

    import boto3
    settings = config()
    secret = json.loads(boto3.client("secretsmanager").get_secret_value(SecretId=os.environ["COSTLENS_AZURE_SECRET"])["SecretString"])
    arm = Arm(secret)
    subs = subscriptions(arm)
    if not subs:
        raise AdvisorError("the CostLens reader identity sees no subscription; give it the Reader role on the subscription")
    doc = collect(arm, subs)
    boto3.client("s3").put_object(Bucket=settings["bucket"], Key=KEY, Body=json.dumps(doc, sort_keys=True).encode(),
                                  ExpectedBucketOwner=os.environ["COSTLENS_ACCOUNT"], ContentType="application/json")
    return {"resources": len(doc["resources"]), "errors": doc["errors"]}
