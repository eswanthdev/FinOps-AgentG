"""Read what runs in Google Cloud, Google's cost recommendations and the commitments held, into the CostLens data lake.

The jobs function signs in as the read-only service account and reads, for the configured project:
- Cloud Asset Inventory (every resource, its type, location, labels and state) -> gcp/resources/inventory.json;
- Compute Engine commitments (committed use discounts held) -> in the same file;
- the Recommender API's cost recommendations (idle VMs, disks, addresses and images, machine types, Cloud SQL, commitments
  to buy) -> gcp/recommender/recommendations.json.

Nothing is written to Google Cloud: no recommendation is marked claimed, succeeded or dismissed from here. A source that is
switched off or not permitted is noted with Google's reason and the others are still read.
"""
from __future__ import annotations

import json
import os
import re
from datetime import datetime, timedelta, timezone
from decimal import Decimal

from .gcp_export import GcpCallError, GcpError, Google, config, connect

INVENTORY_KEY = "gcp/resources/inventory.json"
RECOMMENDATIONS_KEY = "gcp/recommender/recommendations.json"
ASSETS = "https://cloudasset.googleapis.com/v1"
RECOMMENDER = "https://recommender.googleapis.com/v1"
COMPUTE = "https://compute.googleapis.com/compute/v1"
MAX_ASSET_PAGES = 40
MAX_RECOMMENDER_CALLS = 300
# recommender -> where it lives: a zone, a region or global
RECOMMENDERS = {
    "google.compute.instance.IdleResourceRecommender": "zone",
    "google.compute.instance.MachineTypeRecommender": "zone",
    "google.compute.instanceGroupManager.MachineTypeRecommender": "zone",
    "google.compute.disk.IdleResourceRecommender": "zone",
    "google.compute.address.IdleResourceRecommender": "region",
    "google.compute.image.IdleResourceRecommender": "global",
    "google.compute.commitment.UsageCommitmentRecommender": "region",
    "google.cloudsql.instance.IdleRecommender": "region",
    "google.cloudsql.instance.OverprovisionedRecommender": "region",
    "google.resourcemanager.projectUtilization.Recommender": "global",
}
_ZONE = re.compile(r"[a-z]+-[a-z]+\d+-[a-z]")
_REGION = re.compile(r"[a-z]+-[a-z]+\d+")
ATTRIBUTES = ("machineType", "status", "sizeGb", "type", "tier", "databaseVersion", "storageClass", "address", "addressType",
              "users", "networkTier", "diskSizeGb", "instanceType", "storageType", "nodeCount")


def _text(value, limit=300):
    if value is None:
        return None
    text = str(value).strip()
    return text[:limit] if text else None


def _short(value):
    """The last part of a Google resource path ('.../machineTypes/e2-small' -> 'e2-small')."""
    text = _text(value, 500)
    return text.rstrip("/").rsplit("/", 1)[-1] if text else None


def assets(google: Google, project: str) -> list[dict]:
    found, token = [], None
    for _ in range(MAX_ASSET_PAGES):
        page = google.get(f"{ASSETS}/projects/{project}:searchAllResources", pageSize=500, pageToken=token)
        for item in page.get("results") or []:
            extra = item.get("additionalAttributes") if isinstance(item.get("additionalAttributes"), dict) else {}
            labels = item.get("labels") if isinstance(item.get("labels"), dict) else {}
            found.append({
                "id": _text(item.get("name"), 600), "type": _text(item.get("assetType"), 120), "name": _text(item.get("displayName"), 200),
                "location": _text(item.get("location"), 60), "project": _text(item.get("project"), 80), "state": _text(item.get("state"), 40),
                "created": _text(item.get("createTime"), 40), "updated": _text(item.get("updateTime"), 40),
                "labels": {str(k)[:128]: str(v)[:256] for k, v in list(labels.items())[:50]},
                "attributes": {k: (_short(v) if k == "machineType" else _text(v, 200)) for k, v in extra.items() if k in ATTRIBUTES},
            })
        token = page.get("nextPageToken")
        if not token:
            break
    return found


def asset_id(link: str | None) -> str | None:
    """A Compute Engine self link as the asset list names it: https://www.googleapis.com/compute/v1/projects/p/zones/z/disks/d
    -> //compute.googleapis.com/projects/p/zones/z/disks/d."""
    found = re.search(r"/compute/(?:v1|beta)/(projects/.+)$", str(link or ""))
    return f"//compute.googleapis.com/{found.group(1)}" if found else None


def _aggregated(google: Google, project: str, what: str) -> list[dict]:
    items, token = [], None
    for _ in range(20):
        page = google.get(f"{COMPUTE}/projects/{project}/aggregated/{what}", maxResults=500, pageToken=token)
        for scope in (page.get("items") or {}).values():
            items += (scope or {}).get(what) or []
        token = page.get("nextPageToken")
        if not token:
            break
    return items


def compute_facts(google: Google, project: str) -> dict:
    """What the asset list does not say: for each VM its state, size, disks and addresses; for each disk who uses it and since when it is
    free; for each address whether it is used; for each snapshot its age and size. Keyed by asset ID. Only names and states, never data."""
    out = {}
    for vm in _aggregated(google, project, "instances"):
        key = asset_id(vm.get("selfLink"))
        if not key:
            continue
        nets = [c for n in vm.get("networkInterfaces") or [] for c in n.get("accessConfigs") or []]
        out[key] = {"facts": {"state": _text(vm.get("status"), 20), "machine_type": _short(vm.get("machineType")), "stopped_at": _text(vm.get("lastStopTimestamp"), 40),
                              "started_at": _text(vm.get("lastStartTimestamp"), 40), "scheduling": "spot" if (vm.get("scheduling") or {}).get("provisioningModel") == "SPOT" else "standard",
                              "external_ips": [c.get("natIP") for c in nets if c.get("natIP")][:4]},
                    "refs": [x for x in (asset_id(d.get("source")) for d in vm.get("disks") or []) if x]}
    for disk in _aggregated(google, project, "disks"):
        key = asset_id(disk.get("selfLink"))
        if key:
            out[key] = {"facts": {"size_gb": _text(disk.get("sizeGb"), 12), "disk_type": _short(disk.get("type")), "status": _text(disk.get("status"), 20),
                                  "users": len(disk.get("users") or []), "attached_at": _text(disk.get("lastAttachTimestamp"), 40),
                                  "detached_at": _text(disk.get("lastDetachTimestamp"), 40), "created": _text(disk.get("creationTimestamp"), 40)},
                        "refs": [x for x in (asset_id(u) for u in disk.get("users") or []) if x]}
    for address in _aggregated(google, project, "addresses"):
        key = asset_id(address.get("selfLink"))
        if key:
            out[key] = {"facts": {"status": _text(address.get("status"), 20), "address_type": _text(address.get("addressType"), 20),
                                  "network_tier": _text(address.get("networkTier"), 20), "address": _text(address.get("address"), 60), "created": _text(address.get("creationTimestamp"), 40)},
                        "refs": [x for x in (asset_id(u) for u in address.get("users") or []) if x]}
    token = None
    for _ in range(20):
        page = google.get(f"{COMPUTE}/projects/{project}/global/snapshots", maxResults=500, pageToken=token)
        for snap in page.get("items") or []:
            key = asset_id(snap.get("selfLink"))
            if key:
                out[key] = {"facts": {"size_gb": _text(snap.get("storageBytes") and str(int(snap["storageBytes"]) // 1_073_741_824)), "disk_gb": _text(snap.get("diskSizeGb"), 12),
                                      "created": _text(snap.get("creationTimestamp"), 40), "status": _text(snap.get("status"), 20)},
                            "refs": [x for x in [asset_id(snap.get("sourceDisk"))] if x]}
        token = page.get("nextPageToken")
        if not token:
            break
    return out


def commitments(google: Google, project: str) -> list[dict]:
    page = google.get(f"{COMPUTE}/projects/{project}/aggregated/commitments", maxResults=500)
    held = []
    for scope in (page.get("items") or {}).values():
        for c in (scope or {}).get("commitments") or []:
            held.append({"name": _text(c.get("name"), 100), "region": _short(c.get("region")), "status": _text(c.get("status"), 30),
                         "plan": _text(c.get("plan"), 30), "type": _text(c.get("type"), 60), "category": _text(c.get("category"), 30),
                         "start": _text(c.get("startTimestamp"), 40), "end": _text(c.get("endTimestamp"), 40),
                         "auto_renew": bool(c.get("autoRenew")),
                         "resources": [{"type": _text(r.get("type"), 40), "amount": _text(r.get("amount"), 40)} for r in c.get("resources") or []][:10]})
    return held


def _money(cost: dict) -> tuple[str | None, str | None]:
    """Google's Money {units, nanos, currencyCode} as exact decimal text. Savings come negative; returned positive."""
    if not isinstance(cost, dict) or ("units" not in cost and "nanos" not in cost):
        return None, None
    amount = Decimal(str(cost.get("units") or 0)) + Decimal(int(cost.get("nanos") or 0)).scaleb(-9)
    return format(abs(amount).normalize(), "f"), _text(cost.get("currencyCode"), 3)


def _recommendation(item: dict, recommender: str, location: str) -> dict:
    impact = item.get("primaryImpact") or {}
    projection = impact.get("costProjection") or {}
    savings, currency = _money(projection.get("cost") or {})
    targets = []
    for group in (item.get("content") or {}).get("operationGroups") or []:
        for op in group.get("operations") or []:
            if op.get("resource") and op["resource"] not in targets:
                targets.append(op["resource"])
    targets = (item.get("targetResources") or targets)[:5]
    return {"id": _text(item.get("name"), 600), "recommender": recommender, "subtype": _text(item.get("recommenderSubtype"), 80),
            "description": _text(item.get("description"), 500), "state": _text((item.get("stateInfo") or {}).get("state"), 30),
            "priority": _text(item.get("priority"), 10), "location": location, "category": _text(impact.get("category"), 30),
            "savings": savings, "currency": currency, "period": _text(projection.get("duration"), 20),
            "refreshed": _text(item.get("lastRefreshTime"), 40), "resources": [_text(t, 600) for t in targets]}


def places(resources: list[dict]) -> dict:
    """Zones and regions that hold resources, for the recommenders that are read per place."""
    zones = sorted({r["location"] for r in resources if r.get("location") and _ZONE.fullmatch(r["location"])})
    regions = sorted({z.rsplit("-", 1)[0] for z in zones} | {r["location"] for r in resources if r.get("location") and _REGION.fullmatch(r["location"])})
    return {"zone": zones, "region": regions, "global": ["global"]}


def recommendations(google: Google, project: str, where: dict) -> tuple[list[dict], list[str]]:
    found, errors, calls = [], [], 0
    for recommender, kind in RECOMMENDERS.items():
        for location in where.get(kind) or []:
            if calls >= MAX_RECOMMENDER_CALLS:
                errors.append("stopped after reading recommendations in many places")
                return found, errors
            calls += 1
            try:
                page = google.get(f"{RECOMMENDER}/projects/{project}/locations/{location}/recommenders/{recommender}/recommendations", pageSize=200)
            except GcpCallError as exc:
                if exc.disabled:
                    return found, errors + ["the Recommender API is off in the project; turn it on to see Google's recommendations"]
                if exc.code in (400, 404):  # this recommender does not exist in that place
                    continue
                errors.append(f"{recommender.split('.', 1)[1]} in {location}: HTTP {exc.code}")
                continue
            found += [_recommendation(item, recommender, location) for item in page.get("recommendations") or []]
    return found, errors[:20]


LOGGING, ACTIVITY_DAYS, MAX_ACTIVITY, ACTIVITY_PAGES = "https://logging.googleapis.com/v2/entries:list", 30, 2000, 4


def activity(google: Google, project: str, now: datetime) -> list[dict]:
    """Google's Admin Activity audit log of the last 30 days: who created, changed or deleted what, and when. Read with Logs Viewer.

    Only the caller, the method, the resource, the place, the calling program and an error message are kept: no request and no address.
    A long-running operation writes a line when it starts and one when it ends; the first is kept. Kubernetes' own records are left out."""
    start = (now - timedelta(days=ACTIVITY_DAYS)).strftime("%Y-%m-%dT%H:%M:%SZ")
    body = {"resourceNames": [f"projects/{project}"], "orderBy": "timestamp desc", "pageSize": 1000,
            # Kubernetes writes thousands of its own records here: Google leaves them out, so the pages hold the project's changes
            "filter": f'logName="projects/{project}/logs/cloudaudit.googleapis.com%2Factivity" AND timestamp>="{start}" AND NOT protoPayload.serviceName="k8s.io"'}
    events = []
    for _ in range(ACTIVITY_PAGES):
        page = google.call(LOGGING, body)
        for item in page.get("entries") or []:
            load = item.get("protoPayload") if isinstance(item.get("protoPayload"), dict) else {}
            operation = item.get("operation") if isinstance(item.get("operation"), dict) else {}
            method = _text(load.get("methodName"), 160)
            if not method or load.get("serviceName") == "k8s.io" or (operation.get("last") and not operation.get("first")):
                continue
            labels = (item.get("resource") or {}).get("labels") if isinstance((item.get("resource") or {}).get("labels"), dict) else {}
            status = load.get("status") if isinstance(load.get("status"), dict) else {}
            events.append({"id": _text(item.get("insertId"), 80), "time": str(item.get("timestamp") or "")[:19], "operation": method, "service": _text(load.get("serviceName"), 80),
                           "resource": _text(load.get("resourceName"), 400) or "", "caller": _text((load.get("authenticationInfo") or {}).get("principalEmail"), 160) or "",
                           "agent": _text((load.get("requestMetadata") or {}).get("callerSuppliedUserAgent"), 120) or "",
                           "location": _text(labels.get("zone") or labels.get("location") or labels.get("region"), 60) or "",
                           "failed": _text(status.get("message"), 200) or "" if status.get("code") else ""})
        if not page.get("nextPageToken") or len(events) >= MAX_ACTIVITY:
            break
        body["pageToken"] = page["nextPageToken"]
    return events[:MAX_ACTIVITY]


def run() -> dict:
    """The scheduled step: read the inventory, commitments, recommendations and the activity log, write two files."""
    import boto3
    settings = config()
    google = connect(settings)
    project = settings["project"]
    now = datetime.now(timezone.utc).isoformat(timespec="seconds")
    errors = []
    try:
        resources = assets(google, project)
    except GcpCallError as exc:
        if exc.disabled:
            raise GcpError("the Cloud Asset API is off in the project; turn it on so CostLens can list resources") from None
        if exc.code == 403:
            raise GcpError(f"the reader may not list resources; give costlens-reader Cloud Asset Viewer ({exc.reason[:160]})") from None
        raise
    try:
        found = compute_facts(google, project)
        for r in resources:
            extra = found.get(r["id"] or "")
            if extra:
                r.update(extra)
    except GcpCallError as exc:
        errors.append("VM, disk and address details could not be read: " + ("the Compute Engine API is off" if exc.disabled else f"HTTP {exc.code}"))
    try:
        held = commitments(google, project)
    except GcpCallError as exc:
        held = []
        errors.append("commitments could not be read: " + ("the Compute Engine API is off" if exc.disabled else f"HTTP {exc.code}"))
    recs, rec_errors = recommendations(google, project, places(resources))
    try:
        changes = activity(google, project, datetime.now(timezone.utc))
    except GcpCallError as exc:
        changes = []
        errors.append("the activity log could not be read: " + ("the Cloud Logging API is off" if exc.disabled else f"HTTP {exc.code}; costlens-reader needs Logs Viewer" if exc.code == 403 else f"HTTP {exc.code}"))
    s3, owner = boto3.client("s3"), os.environ["COSTLENS_ACCOUNT"]
    s3.put_object(Bucket=settings["bucket"], Key=INVENTORY_KEY, ExpectedBucketOwner=owner, ContentType="application/json",
                  ServerSideEncryption="AES256", Body=json.dumps({"read_at": now, "project": project, "resources": resources,
                                                                  "commitments": held, "activity": changes, "errors": errors}, sort_keys=True).encode())
    s3.put_object(Bucket=settings["bucket"], Key=RECOMMENDATIONS_KEY, ExpectedBucketOwner=owner, ContentType="application/json",
                  ServerSideEncryption="AES256", Body=json.dumps({"read_at": now, "project": project, "recommendations": recs,
                                                                  "errors": rec_errors}, sort_keys=True).encode())
    return {"resources": len(resources), "commitments": len(held), "recommendations": len(recs), "activity": len(changes), "errors": errors + rec_errors}
