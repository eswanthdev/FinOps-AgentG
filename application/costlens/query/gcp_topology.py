"""Topology for Google Cloud: the project's resources drawn as applications, from the Cloud Asset Inventory list the jobs function
reads hourly (ingest/gcp_resources.py), with the cost of the last 30 days of the GCP billing export.

Google has no resource group, so an application is what the resources' labels say: the value of the first of app, application,
service, component or the GKE cluster label. Resources without such a label are drawn together per location, so nothing is left
out. The drawing rules are the AWS ones (topology.build). The export names a VM by its number and the asset list by its name, so a
charge is matched to a resource by project and name. Read only.
"""
from __future__ import annotations

import json
import os
import re
import time
from datetime import date, timedelta

from . import topology
from .athena import _literal
from .gcp_backend import PROJECT
from .topology import DATA, ENTRY, RUNS, SUPPORT

KEY = "gcp/resources/inventory.json"
APP_LABELS = ("app", "application", "service", "component", "goog-k8s-cluster-name")
# asset type -> (kind in plain words, column). The kind names match the icons of the Topology page where one fits.
TYPES = {
    "compute.googleapis.com/Address": ("public address", ENTRY), "compute.googleapis.com/GlobalAddress": ("public address", ENTRY),
    "compute.googleapis.com/ForwardingRule": ("load balancer", ENTRY), "compute.googleapis.com/GlobalForwardingRule": ("load balancer", ENTRY),
    "compute.googleapis.com/BackendService": ("load balancer", ENTRY), "compute.googleapis.com/UrlMap": ("load balancer", ENTRY),
    "dns.googleapis.com/ManagedZone": ("DNS name", ENTRY), "apigateway.googleapis.com/Gateway": ("API", ENTRY), "pubsub.googleapis.com/Topic": ("topic", ENTRY),
    "compute.googleapis.com/Router": ("NAT gateway", ENTRY), "cloudscheduler.googleapis.com/Job": ("schedule", ENTRY),
    "compute.googleapis.com/Instance": ("server", RUNS), "compute.googleapis.com/InstanceGroup": ("server group", RUNS),
    "compute.googleapis.com/InstanceGroupManager": ("server group", RUNS), "container.googleapis.com/Cluster": ("container cluster", RUNS),
    "container.googleapis.com/NodePool": ("server group", RUNS), "run.googleapis.com/Service": ("container service", RUNS), "run.googleapis.com/Job": ("container service", RUNS),
    "cloudfunctions.googleapis.com/Function": ("function", RUNS), "cloudfunctions.googleapis.com/CloudFunction": ("function", RUNS),
    "appengine.googleapis.com/Service": ("web app", RUNS), "appengine.googleapis.com/Version": ("web app", RUNS), "dataflow.googleapis.com/Job": ("data job", RUNS),
    "aiplatform.googleapis.com/Endpoint": ("AI service", RUNS), "aiplatform.googleapis.com/Model": ("AI service", RUNS), "composer.googleapis.com/Environment": ("workflow", RUNS),
    "storage.googleapis.com/Bucket": ("bucket", DATA), "compute.googleapis.com/Disk": ("disk", DATA), "compute.googleapis.com/Snapshot": ("snapshot", DATA),
    "compute.googleapis.com/Image": ("image", DATA), "sqladmin.googleapis.com/Instance": ("database", DATA), "spanner.googleapis.com/Instance": ("database", DATA),
    "bigtableadmin.googleapis.com/Instance": ("database", DATA), "firestore.googleapis.com/Database": ("database", DATA), "redis.googleapis.com/Instance": ("cache", DATA),
    "bigquery.googleapis.com/Dataset": ("data warehouse", DATA), "bigquery.googleapis.com/Table": ("table", DATA), "artifactregistry.googleapis.com/Repository": ("image repository", DATA),
    "pubsub.googleapis.com/Subscription": ("queue", DATA), "file.googleapis.com/Instance": ("file share", DATA), "alloydb.googleapis.com/Cluster": ("database", DATA),
    "secretmanager.googleapis.com/Secret": ("key", SUPPORT), "cloudkms.googleapis.com/CryptoKey": ("key", SUPPORT), "compute.googleapis.com/Network": ("network", SUPPORT),
    "compute.googleapis.com/Subnetwork": ("network", SUPPORT), "compute.googleapis.com/Firewall": ("firewall rule", SUPPORT), "logging.googleapis.com/LogBucket": ("log", SUPPORT),
    "monitoring.googleapis.com/AlertPolicy": ("alarm", SUPPORT),
}
# Glue: not drawn, but still part of its application.
GLUE = re.compile(r"^(iam\.googleapis\.com/|serviceusage\.googleapis\.com/|cloudresourcemanager\.googleapis\.com/|compute\.googleapis\.com/(Route|InstanceTemplate|HealthCheck|TargetHttpProxy|TargetHttpsProxy|SslCertificate)$|logging\.googleapis\.com/LogSink$|bigquery\.googleapis\.com/Table$|cloudbilling)")
_DOC, _DOC_SECONDS = {}, 300


def kind_of(asset_type: str) -> tuple[str, int]:
    if asset_type in TYPES:
        return TYPES[asset_type]
    tail = asset_type.rsplit("/", 1)[-1]
    word = re.sub(r"(?<=[a-z])(?=[A-Z])", " ", tail).lower() or "resource"
    return word, SUPPORT


def bucket() -> str | None:
    lake, account = os.environ.get("COSTLENS_LAKE", ""), os.environ.get("COSTLENS_ACCOUNT", "")
    name = f"{lake}-gcp-{account}"
    return name if re.fullmatch(r"[a-z0-9][a-z0-9-]{1,40}-gcp-\d{12}", name) else None


def load(s3=None, key: str = KEY) -> tuple[dict | None, str | None]:
    """(the resource list, None) or (None, why it is missing). Read again after five minutes."""
    hit = _DOC.get(key)
    if hit is not None and time.monotonic() - hit[0] < _DOC_SECONDS:
        return hit[1]
    name = bucket()
    if name is None:
        return None, "The Google Cloud resource list is not configured here (no lake bucket)."
    try:
        if s3 is None:
            import boto3
            s3 = boto3.client("s3")
        found = (json.loads(s3.get_object(Bucket=name, Key=key, ExpectedBucketOwner=os.environ["COSTLENS_ACCOUNT"])["Body"].read()), None)
    except Exception as exc:  # noqa: BLE001
        code = (getattr(exc, "response", None) or {}).get("Error", {}).get("Code", type(exc).__name__)
        found = (None, "Google Cloud resources have not been read yet. The jobs function reads them every hour." if code in ("NoSuchKey", "404")
                 else f"The Google Cloud resource list could not be read from the lake ({code}).")
    _DOC[key] = (time.monotonic(), found)
    return found


def forget() -> None:
    _DOC.clear()


def project_of(resource: dict) -> str:
    """The project ID of an asset: the asset list gives the project number, its name holds the ID."""
    found = re.search(r"/projects/([a-z][a-z0-9-]{4,28}[a-z0-9])/", resource.get("id") or "")
    return found.group(1) if found else ""


def bill(backend, today: date) -> dict:
    """Cost of each billed resource in the last 30 days, in the bill's currency, by project and resource name."""
    n = backend._nanos("cost")
    rows, _ = backend._execute("gcp", f"SELECT {PROJECT} AS project, regexp_extract(lower(resource_name), '[^/:]+$') AS name, lower(resource_id) AS resource, CAST(SUM({n}) AS VARCHAR) AS n "
                                      f"FROM {backend._table('gcp')} WHERE day >= ? AND day < ? AND currency = ? AND {PROJECT} IN ("
                                      + ",".join("?" for _ in backend.scope.accounts) + ") AND coalesce(resource_id, '') <> '' GROUP BY 1, 2, 3 "
                                      f"ORDER BY SUM({n}) DESC LIMIT {backend.scope.max_rows}",
                               [_literal((today - timedelta(days=30)).isoformat()), _literal((today + timedelta(days=1)).isoformat()), _literal(backend.currency),
                                *map(_literal, backend.scope.accounts)])
    return {"resources": [{"project": r["project"], "name": r["name"] or "", "resource": r["resource"], "nanos": int(r["n"].split(".")[0])} for r in rows]}


# the billing export names some kinds in the singular (…/zones/z/disk/123) where the resource list says disks: one word for both
_KINDS = {"disk": "disks", "snapshot": "snapshots", "image": "images", "address": "addresses", "instance": "instances", "cluster": "clusters",
          "bucket": "buckets", "forwardingrule": "forwardingrules", "service": "services"}


def collection(resource_id: str) -> str:
    """The kind part of a Google resource path: //compute.googleapis.com/projects/p/zones/z/instances/web-1 -> instances.
    The same word whether the path comes from the resource list or the bill, and never the same word for two services' resources:
    a Cloud SQL instance is sqlinstances, a log bucket logbuckets, a Cloud Storage bucket (//storage.googleapis.com/name) buckets."""
    parts = (resource_id or "").lower().rstrip("/").split("/")
    host = parts[2] if len(parts) > 3 and parts[:2] == ["", ""] else ""
    if host == "storage.googleapis.com":
        return "buckets"
    kind = _KINDS.get(parts[-2], parts[-2]) if len(parts) >= 2 else ""
    return {"cloudsql.googleapis.com": {"instances": "sqlinstances"}, "sqladmin.googleapis.com": {"instances": "sqlinstances"},
            "logging.googleapis.com": {"buckets": "logbuckets"}}.get(host, {}).get(kind, kind)


def application(resource: dict) -> str:
    labels = resource.get("labels") or {}
    for key in APP_LABELS:
        if labels.get(key):
            return str(labels[key])[:60]
    place = resource.get("location") or "global"
    return f"Unlabelled in {place.rsplit('-', 1)[0] if re.fullmatch(r'[a-z]+-[a-z]+[0-9]+-[a-z]', place) else place}"


def build(project: str, inventory: dict, cost: dict | None = None) -> list[dict]:
    """The topologies of one project: one per application label, and one per location for resources without one."""
    mine = [r for r in inventory.get("resources") or [] if project_of(r) == project and r.get("id") and r.get("type")]
    laid = {}
    by_name = {}
    for r in mine:
        kind, column = kind_of(r["type"])
        laid.setdefault(application(r), {"region": r.get("location") or "global", "resources": []})["resources"].append(
            {"logical": r["id"], "end": r["id"], "type": r["type"], "kind": kind, "column": column, "label": r.get("name") or r["id"].rsplit("/", 1)[-1],
             "hidden": bool(GLUE.search(r["type"]))})
        by_name.setdefault((collection(r["id"]), (r.get("name") or "").lower()), []).append(r["id"])
    priced = None
    if cost:
        priced = {"resources": []}
        for row in cost.get("resources") or []:
            if row.get("project") != project:
                continue
            ids = by_name.get((collection(row.get("resource") or ""), row.get("name") or ""), [])
            if len(ids) == 1:  # a VM and its boot disk share a name; the kind in the path tells them apart, and a tie is not guessed
                priced["resources"].append({"resource": ids[0], "account": project, "nanos": row["nanos"]})
    return topology.build(project, {"laid": laid, "links": [], "names": {}}, {}, priced, origin="application label",
                          glue="service accounts, routes, templates and other glue")
