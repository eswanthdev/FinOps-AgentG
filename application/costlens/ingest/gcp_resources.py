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
    # the rest of Google's cost recommenders (docs: recommender/docs/recommenders); a place a recommender does not serve answers 400 or 404
    "google.container.DiagnosisRecommender": ("zone", "region"),
    "google.run.service.CostRecommender": "region",
    "google.storage.bucket.SoftDeleteRecommender": ("global", "region", "wide"),
    "google.bigquery.capacityCommitments.Recommender": ("wide", "region"),
    "google.bigquery.table.PartitionClusterRecommender": ("wide", "region"),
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


# ------------------------------------------------------------------ settings CostLens's own checks read (query/gcp_optimize.RULES)
DETAIL_TYPES = ("storage.googleapis.com/Bucket", "sqladmin.googleapis.com/Instance", "container.googleapis.com/Cluster", "logging.googleapis.com/LogBucket",
                "run.googleapis.com/Service")
BALANCER_TYPES = "compute.googleapis.com/.*(ForwardingRule|BackendService|UrlMap|Target.*Proxy|TargetPool)"
MAX_DETAIL_PAGES = 20


def _listed(google: Google, project: str, types) -> list[dict]:
    """Cloud Asset Inventory's assets.list with each resource's own settings (contentType RESOURCE). Read with Cloud Asset Viewer."""
    import urllib.parse
    found, token = [], None
    for _ in range(MAX_DETAIL_PAGES):
        query = [("contentType", "RESOURCE"), ("pageSize", "500"), *(("assetTypes", t) for t in types), *([("pageToken", token)] if token else [])]
        page = google.call(f"{ASSETS}/projects/{project}/assets?" + urllib.parse.urlencode(query))
        found += [a for a in page.get("assets") or [] if isinstance(a, dict)]
        token = page.get("nextPageToken")
        if not token:
            break
    return found


def _int(value) -> int | None:
    try:
        return int(str(value).rstrip("s").split(".")[0])
    except (TypeError, ValueError):
        return None


def detail_facts(kind: str, data: dict) -> dict | None:
    """The few settings a cost check reads, from one resource as Google describes it. Names and settings only, never data or keys."""
    if kind == "storage.googleapis.com/Bucket":
        rules = [r for r in ((data.get("lifecycle") or {}).get("rule") or []) if isinstance(r, dict)]
        old = ("isLive", "numNewerVersions", "daysSinceNoncurrentTime", "noncurrentTimeBefore")
        return {"storage_class": _text(data.get("storageClass"), 30), "location_type": _text(data.get("locationType"), 20), "lifecycle_rules": len(rules),
                "noncurrent_rule": any(k in (r.get("condition") or {}) for r in rules for k in old),
                "versioning": bool((data.get("versioning") or {}).get("enabled")), "autoclass": bool((data.get("autoclass") or {}).get("enabled")),
                "soft_delete_days": (_int((data.get("softDeletePolicy") or {}).get("retentionDurationSeconds")) or 0) // 86400}
    if kind == "sqladmin.googleapis.com/Instance":
        settings = data.get("settings") or {}
        return {"state": _text(data.get("state"), 30), "tier": _text(settings.get("tier"), 60), "activation": _text(settings.get("activationPolicy"), 20),
                "availability": _text(settings.get("availabilityType"), 20), "disk_gb": _int(settings.get("dataDiskSizeGb")), "edition": _text(settings.get("edition"), 30),
                "engine": _text(data.get("databaseVersion"), 40), "replica": data.get("instanceType") == "READ_REPLICA_INSTANCE"}
    if kind == "container.googleapis.com/Cluster":
        pools = [p for p in data.get("nodePools") or [] if isinstance(p, dict)]
        return {"autopilot": bool((data.get("autopilot") or {}).get("enabled")), "nodes": _int(data.get("currentNodeCount")), "status": _text(data.get("status"), 20),
                "pools": [{"name": _text(p.get("name"), 60), "autoscaling": bool((p.get("autoscaling") or {}).get("enabled")),
                           "spot": bool((p.get("config") or {}).get("spot") or (p.get("config") or {}).get("preemptible")),
                           "machine_type": _text((p.get("config") or {}).get("machineType"), 40)} for p in pools[:20]]}
    if kind == "logging.googleapis.com/LogBucket":
        return {"retention_days": _int(data.get("retentionDays")), "state": _text(data.get("lifecycleState"), 20), "locked": bool(data.get("locked"))}
    if kind == "run.googleapis.com/Service":
        template = (data.get("spec") or {}).get("template") or data.get("template") or {}
        notes = (template.get("metadata") or {}).get("annotations") or template.get("annotations") or {}
        scaling = template.get("scaling") or {}
        least = _int(notes.get("autoscaling.knative.dev/minScale")) if notes.get("autoscaling.knative.dev/minScale") is not None else _int(scaling.get("minInstanceCount"))
        idle = [c.get("resources", {}).get("cpuIdle") for c in template.get("containers") or [] if isinstance(c, dict) and isinstance(c.get("resources"), dict)]
        return {"min_instances": least or 0, "cpu_always": notes.get("run.googleapis.com/cpu-throttling") == "false" or (bool(idle) and idle[0] is False)}
    return None


def details(google: Google, project: str) -> dict:
    """Asset ID -> {"facts": ...} for buckets, Cloud SQL instances, GKE clusters, log buckets and Cloud Run services."""
    out = {}
    for asset in _listed(google, project, DETAIL_TYPES):
        data = (asset.get("resource") or {}).get("data")
        facts = detail_facts(str(asset.get("assetType")), data) if isinstance(data, dict) else None
        if facts is not None and asset.get("name"):
            out[str(asset["name"])[:600]] = {"facts": facts}
    return out


def balancers(google: Google, project: str) -> dict:
    """Asset ID of each load balancer forwarding rule -> {"facts": {"backends": how many backends it reaches, or None when it leads
    somewhere CostLens does not follow (a bucket, a Private Service Connect service, a VPN gateway)}}."""
    data = {}
    for asset in _listed(google, project, (BALANCER_TYPES,)):
        body = (asset.get("resource") or {}).get("data")
        if isinstance(body, dict) and asset.get("name"):
            data[str(asset["name"])] = (str(asset.get("assetType") or "").rsplit("/", 1)[-1], body)

    def services(link, depth=0):
        """Backend services behind a link, or None when one cannot be followed."""
        kind, body = data.get(asset_id(link) or "", (None, None))
        if kind is None or depth > 3:
            return None
        if kind.endswith("BackendService"):
            return [body]
        if kind.endswith("UrlMap"):
            links = [body.get("defaultService")] + [m.get("defaultService") for m in body.get("pathMatchers") or []] \
                + [r.get("service") for m in body.get("pathMatchers") or [] for r in m.get("pathRules") or []]
            found = [services(x, depth + 1) for x in links if x]
            return None if not found or any(f is None for f in found) else [b for f in found for b in f]
        if "Proxy" in kind:
            return services(body.get("urlMap") or body.get("service"), depth + 1)
        return None

    out = {}
    for name, (kind, body) in data.items():
        if not kind.endswith("ForwardingRule"):
            continue
        target = data.get(asset_id(body.get("target")) or "", (None, None))
        if target[0] == "TargetPool":
            count = len(target[1].get("instances") or [])
        else:
            behind = services(body.get("backendService") or body.get("target"))
            count = None if behind is None else sum(len(b.get("backends") or []) for b in behind)
        out[name[:600]] = {"facts": {"backends": count, "scheme": _text(body.get("loadBalancingScheme"), 30), "created": _text(body.get("creationTimestamp"), 40)}}
    return out


# ------------------------------------------------------------------ how busy VMs and databases were (Cloud Monitoring, read with Monitoring Viewer)
MONITORING, LOAD_DAYS, LOAD_HOURS = "https://monitoring.googleapis.com/v3", 30, 6
LOAD_METRICS = (("cpu_avg", "compute.googleapis.com/instance/cpu/utilization", "ALIGN_MEAN"), ("cpu_max", "compute.googleapis.com/instance/cpu/utilization", "ALIGN_MAX"),
                ("cpu_avg", "cloudsql.googleapis.com/database/cpu/utilization", "ALIGN_MEAN"), ("cpu_max", "cloudsql.googleapis.com/database/cpu/utilization", "ALIGN_MAX"),
                ("connections_max", "cloudsql.googleapis.com/database/network/connections", "ALIGN_MAX"))


def _series(google: Google, project: str, metric: str, aligner: str, start: str, end: str) -> list[dict]:
    import urllib.parse
    found, token = [], None
    for _ in range(10):
        query = [("filter", f'metric.type="{metric}"'), ("interval.startTime", start), ("interval.endTime", end), ("aggregation.alignmentPeriod", "86400s"),
                 ("aggregation.perSeriesAligner", aligner), ("pageSize", "1000"), *([("pageToken", token)] if token else [])]
        page = google.call(f"{MONITORING}/projects/{project}/timeSeries?" + urllib.parse.urlencode(query))
        found += page.get("timeSeries") or []
        token = page.get("nextPageToken")
        if not token:
            break
    return found


def load(google: Google, project: str, now: datetime) -> dict:
    """Asset ID -> {"days", "cpu_avg", "cpu_max", "connections_max"}: one figure a day for 30 days, as Cloud Monitoring measured it.
    cpu figures are percentages; days is how many days have a figure. A VM is matched by zone and name, a database by its name."""
    start, end = (now - timedelta(days=LOAD_DAYS)).strftime("%Y-%m-%dT%H:%M:%SZ"), now.strftime("%Y-%m-%dT%H:%M:%SZ")
    out = {}
    for fact, metric, aligner in LOAD_METRICS:
        for series in _series(google, project, metric, aligner, start, end):
            labels, named = (series.get("resource") or {}).get("labels") or {}, (series.get("metric") or {}).get("labels") or {}
            if metric.startswith("compute."):
                key = f"//compute.googleapis.com/projects/{project}/zones/{labels.get('zone')}/instances/{named.get('instance_name')}" if named.get("instance_name") else None
            else:
                key = f"//cloudsql.googleapis.com/projects/{project}/instances/{str(labels.get('database_id') or '').split(':')[-1]}" if labels.get("database_id") else None
            values = []
            for point in series.get("points") or []:
                value = point.get("value") or {}
                number = value.get("doubleValue", value.get("int64Value"))
                if number is not None:
                    values.append(float(number))
            if not key or not values:
                continue
            seen = out.setdefault(key, {"days": 0})
            seen["days"] = max(seen["days"], len(values))
            scale = 100 if fact.startswith("cpu") else 1
            seen[fact] = round((sum(values) / len(values) if aligner == "ALIGN_MEAN" else max(values)) * scale, 2)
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


PLACED = re.compile(r"(compute\.googleapis\.com/(Instance|Disk|Address|Image|InstanceGroupManager|Commitment|Reservation)|(sqladmin|container|run|storage|bigquery)\.googleapis\.com/.+)$")


def places(resources: list[dict]) -> dict:
    """Zones and regions that hold resources a recommender looks at, for the recommenders that are read per place. A default network has
    a subnet in every region: those are not places to ask about."""
    resources = [r for r in resources if PLACED.match(r.get("type") or "")]
    zones = sorted({r["location"] for r in resources if r.get("location") and _ZONE.fullmatch(r["location"])})
    regions = sorted({z.rsplit("-", 1)[0] for z in zones} | {r["location"] for r in resources if r.get("location") and _REGION.fullmatch(r["location"])})
    wide = sorted({r["location"].lower() for r in resources if r.get("location") and re.fullmatch(r"[A-Za-z]{2,4}\d?", r["location"])})  # us, eu, asia, nam4
    return {"zone": zones, "region": regions, "global": ["global"], "wide": wide}


def recommendations(google: Google, project: str, where: dict) -> tuple[list[dict], list[str]]:
    found, errors, calls = [], [], 0
    for recommender, kinds in RECOMMENDERS.items():
        for location in [x for kind in ((kinds,) if isinstance(kinds, str) else kinds) for x in where.get(kind) or []]:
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
    for what, read in (("bucket, database, cluster and log settings", details), ("load balancer details", balancers)):
        try:
            found = read(google, project)
            for r in resources:
                if r["id"] in found and r.get("facts") is None:
                    r.update(found[r["id"]])
        except GcpError as exc:
            errors.append(f"{what} could not be read: " + (f"HTTP {exc.code}" if isinstance(exc, GcpCallError) else str(exc)[:120]))
    s3, owner = boto3.client("s3"), os.environ["COSTLENS_ACCOUNT"]
    measured, measured_at = None, None
    try:  # usage figures are read every few hours: the last copy is kept in between
        before = json.loads(s3.get_object(Bucket=settings["bucket"], Key=INVENTORY_KEY, ExpectedBucketOwner=owner)["Body"].read())
        if before.get("load_read_at") and datetime.now(timezone.utc) - datetime.fromisoformat(before["load_read_at"]) < timedelta(hours=LOAD_HOURS):
            measured, measured_at = {r["id"]: r["load"] for r in before.get("resources") or [] if r.get("load")}, before["load_read_at"]
    except Exception:  # noqa: BLE001 - no earlier copy, or it may not be read: measure now
        pass
    if measured is None:
        try:
            measured, measured_at = load(google, project, datetime.now(timezone.utc)), now
        except GcpError as exc:
            measured = {}
            errors.append("usage figures could not be read: " + (str(exc)[:120] if not isinstance(exc, GcpCallError) else "the Cloud Monitoring API is off" if exc.disabled
                                                                 else f"HTTP {exc.code}; costlens-reader needs Monitoring Viewer" if exc.code == 403 else f"HTTP {exc.code}"))
    for r in resources:
        if r["id"] in measured:
            r["load"] = measured[r["id"]]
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
    s3.put_object(Bucket=settings["bucket"], Key=INVENTORY_KEY, ExpectedBucketOwner=owner, ContentType="application/json",
                  ServerSideEncryption="AES256", Body=json.dumps({"read_at": now, "project": project, "resources": resources,
                                                                  "commitments": held, "activity": changes, "errors": errors, "load_read_at": measured_at}, sort_keys=True).encode())
    s3.put_object(Bucket=settings["bucket"], Key=RECOMMENDATIONS_KEY, ExpectedBucketOwner=owner, ContentType="application/json",
                  ServerSideEncryption="AES256", Body=json.dumps({"read_at": now, "project": project, "recommendations": recs,
                                                                  "errors": rec_errors}, sort_keys=True).encode())
    return {"resources": len(resources), "commitments": len(held), "recommendations": len(recs), "activity": len(changes), "errors": errors + rec_errors}
