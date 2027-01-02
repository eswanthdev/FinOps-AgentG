"""Topology for Azure: each resource group drawn as one application, from the resource list that the jobs function reads hourly
from Azure Resource Graph (ingest/azure_resources.py), with the cost of the last 30 days of the Azure cost export.

The drawing rules are the AWS ones (topology.build): a resource group takes the place of a CloudFormation stack, the IDs that a
resource's settings name take the place of a template's references, and glue (network cards, identities, private endpoints) is
not drawn but what it connects is. A resource that names one in another resource group joins the two pictures. Read only.
"""
from __future__ import annotations

import json
import os
import re
import time
from datetime import date, timedelta

from . import topology
from .athena import _literal
from .topology import DATA, ENTRY, RUNS, SUPPORT

KEY = "azure/resources/inventory.json"
# Azure resource type -> (kind in plain words, column). The kind names match the icons of the Topology page where one fits.
TYPES = {
    "microsoft.network/publicipaddresses": ("public address", ENTRY), "microsoft.network/loadbalancers": ("load balancer", ENTRY),
    "microsoft.network/applicationgateways": ("load balancer", ENTRY), "microsoft.network/frontdoors": ("content delivery", ENTRY),
    "microsoft.cdn/profiles": ("content delivery", ENTRY), "microsoft.network/dnszones": ("DNS name", ENTRY), "microsoft.apimanagement/service": ("API", ENTRY),
    "microsoft.network/natgateways": ("NAT gateway", ENTRY), "microsoft.eventgrid/topics": ("topic", ENTRY), "microsoft.eventgrid/systemtopics": ("topic", ENTRY),
    "microsoft.servicebus/namespaces": ("queue", ENTRY), "microsoft.web/staticsites": ("web address", ENTRY),
    "microsoft.compute/virtualmachines": ("server", RUNS), "microsoft.compute/virtualmachinescalesets": ("server group", RUNS),
    "microsoft.web/sites": ("web app", RUNS), "microsoft.web/serverfarms": ("app plan", RUNS), "microsoft.containerservice/managedclusters": ("container cluster", RUNS),
    "microsoft.app/containerapps": ("container service", RUNS), "microsoft.app/managedenvironments": ("container cluster", RUNS),
    "microsoft.containerinstance/containergroups": ("container service", RUNS), "microsoft.logic/workflows": ("workflow", RUNS),
    "microsoft.datafactory/factories": ("data job", RUNS), "microsoft.cognitiveservices/accounts": ("AI service", RUNS),
    "microsoft.machinelearningservices/workspaces": ("AI service", RUNS),
    "microsoft.storage/storageaccounts": ("storage account", DATA), "microsoft.compute/disks": ("disk", DATA), "microsoft.compute/snapshots": ("snapshot", DATA),
    "microsoft.sql/servers": ("database", DATA), "microsoft.sql/managedinstances": ("database", DATA), "microsoft.documentdb/databaseaccounts": ("database", DATA),
    "microsoft.dbforpostgresql/flexibleservers": ("database", DATA), "microsoft.dbformysql/flexibleservers": ("database", DATA), "microsoft.cache/redis": ("cache", DATA),
    "microsoft.search/searchservices": ("search index", DATA), "microsoft.containerregistry/registries": ("image repository", DATA),
    "microsoft.eventhub/namespaces": ("stream", DATA), "microsoft.recoveryservices/vaults": ("backup vault", DATA),
    "microsoft.keyvault/vaults": ("key", SUPPORT), "microsoft.network/virtualnetworks": ("network", SUPPORT), "microsoft.network/networksecuritygroups": ("firewall rule", SUPPORT),
    "microsoft.operationalinsights/workspaces": ("log", SUPPORT), "microsoft.insights/components": ("log", SUPPORT), "microsoft.insights/actiongroups": ("alarm", SUPPORT),
    "microsoft.insights/metricalerts": ("alarm", SUPPORT), "microsoft.insights/scheduledqueryrules": ("alarm", SUPPORT), "microsoft.network/privatednszones": ("DNS name", SUPPORT),
}
# Glue: not drawn, but what it connects is drawn as connected.
GLUE = re.compile(r"^microsoft\.(network/(networkinterfaces|privateendpoints|networkwatchers|networkintentpolicies)|managedidentity/|alertsmanagement/|portal/|"
                  r"compute/(sshpublickeys|restorepointcollections)|insights/(datacollectionrules|datacollectionendpoints|workbooks)|resources/)")
_DOC, _DOC_SECONDS = {}, 300


def kind_of(azure_type: str) -> tuple[str, int]:
    if azure_type in TYPES:
        return TYPES[azure_type]
    tail = azure_type.rsplit("/", 1)[-1]
    word = re.sub(r"(?<=[a-z])(?=[A-Z])", " ", tail).lower().rstrip("s") or "resource"
    return word, SUPPORT


def load(s3=None) -> tuple[dict | None, str | None]:
    """(the resource list, None) or (None, why it is missing). Read again after five minutes."""
    from .azure_optimize import bucket
    hit = _DOC.get("value")
    if hit is not None and time.monotonic() - hit[0] < _DOC_SECONDS:
        return hit[1]
    name = bucket()
    if name is None:
        return None, "The Azure resource list is not configured here (no lake bucket)."
    try:
        if s3 is None:
            import boto3
            s3 = boto3.client("s3")
        found = (json.loads(s3.get_object(Bucket=name, Key=KEY, ExpectedBucketOwner=os.environ["COSTLENS_ACCOUNT"])["Body"].read()), None)
    except Exception as exc:  # noqa: BLE001
        code = (getattr(exc, "response", None) or {}).get("Error", {}).get("Code", type(exc).__name__)
        found = (None, "Azure resources have not been read yet. The jobs function reads them every hour." if code in ("NoSuchKey", "404")
                 else f"The Azure resource list could not be read from the lake ({code}).")
    _DOC["value"] = (time.monotonic(), found)
    return found


def bill(backend, today: date) -> dict:
    """Cost of each resource in the last 30 days, in the bill's currency."""
    rows, _ = backend._execute("azure", f"SELECT lower(resource_id) AS resource, subscription_id AS account, CAST(SUM({backend._nanos('cost')}) AS VARCHAR) AS n "
                                         f"FROM {backend._table('azure')} WHERE day >= ? AND day < ? AND currency = ? AND subscription_id IN ("
                                         + ",".join("?" for _ in backend.scope.accounts) + ") AND coalesce(resource_id, '') <> '' GROUP BY 1, 2 "
                                         f"ORDER BY SUM({backend._nanos('cost')}) DESC LIMIT {backend.scope.max_rows}",
                               [_literal((today - timedelta(days=30)).isoformat()), _literal((today + timedelta(days=1)).isoformat()), _literal(backend.currency),
                                *map(_literal, backend.scope.accounts)])
    return {"resources": [{"resource": r["resource"], "account": r["account"], "nanos": int(r["n"].split(".")[0])} for r in rows]}


def build(subscription: str, inventory: dict, cost: dict | None = None) -> list[dict]:
    """The topologies of one subscription: one per resource group, joined where resources name each other across groups."""
    mine = [r for r in inventory.get("resources") or [] if r.get("subscription") == subscription.lower()]
    group_of = {r["id"]: r["group"] for r in mine}
    laid, refs, links = {}, {}, []
    for r in mine:
        kind, column = kind_of(r["type"])
        laid.setdefault(r["group"], {"region": r["location"], "resources": []})["resources"].append(
            {"logical": r["id"], "end": r["id"], "type": r["type"], "kind": kind, "column": column, "label": r["name"], "hidden": bool(GLUE.search(r["type"]))})
    for r in mine:
        for other in r["refs"]:
            if other not in group_of:
                continue  # in another subscription, or gone
            if group_of[other] == r["group"]:
                refs.setdefault(r["group"], []).append((r["id"], other))
            else:
                links.append((r["id"], other, ""))
    return topology.build(subscription, {"laid": laid, "links": links, "names": {}}, refs, cost, origin="resource group", glue="network cards, identities and other glue")
