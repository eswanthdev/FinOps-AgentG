"""Optimize for Google Cloud: Google's Recommender findings and CostLens's own checks, next to 30 days of the billing export.

The report has the same shape as the AWS and Azure Optimize reports (optimize_lake.Report.build, azure_optimize.Report.build), so the
Optimize page renders it unchanged. Field names ending in _usd hold the bill's currency (the report says which in "currency").

Cost here is what the resource costs after Google's discounts (sustained use and committed use credits), before promotional and
free-trial credits: those end, and a resource left running then costs this. Counting follows the AWS page: each resource counts
once, with its largest estimate; commitments are shown but never added to the total; an estimate in another currency is not counted.

The billing export names a VM by its number and the resource list by its name, so a resource's cost is matched by its kind and name.
Read only: nothing here writes to Google Cloud.
"""
from __future__ import annotations

import hashlib
import json
import re
import threading
import time
from datetime import date, datetime, timedelta
from decimal import ROUND_HALF_EVEN, Decimal

from .. import rules_store
from .athena import _literal
from .gcp_backend import PROJECT
from .gcp_topology import bucket, collection

KEY = "gcp/recommender/recommendations.json"
WINDOW_DAYS = 30
CHUNK = 100
MAX_RECS = 2000
PAISA = 10_000_000  # nano-units: one paisa or cent, the smallest cost a check reports
NIGHTS = Decimal(108) / Decimal(168)  # off 20:00 to 08:00 on working days and all weekend, as decisions.NIGHTS
NONPROD = re.compile(r"^(dev|devel|development|test|testing|qa|uat|stage|staging|sandbox|nonprod|non-prod|demo|lab)$", re.I)
# cost after discounts, before promotional and free-trial credits
REAL = ("(CAST(cost AS DECIMAL(28,10)) + CAST(coalesce(nullif(credit_commitment, ''), '0') AS DECIMAL(28,10))"
        " + CAST(coalesce(nullif(credit_sustained, ''), '0') AS DECIMAL(28,10)))")

# Kinds of Google service (the billing export's service names), first match wins. Anything else is "other".
SECTION_RULES = [
    ("ai", r"vertex|gemini|generative|cloud ai|document ai|vision|speech|natural language|translat|dialogflow|notebooks"),
    ("security", r"key management|kms|secret manager|security command|cloud armor|identity|recaptcha|certificate"),
    ("analytics", r"bigquery|dataflow|dataproc|pub/?sub|composer|data fusion|looker|dataplex|datastream"),
    ("databases", r"cloud sql|alloydb|spanner|bigtable|firestore|datastore|memorystore"),
    ("storage", r"cloud storage|filestore|artifact registry|container registry|backup"),
    ("network", r"networking|cloud dns|cloud cdn|load balanc|nat|vpn|interconnect|network"),
    ("monitoring", r"logging|monitoring|trace|stackdriver|error reporting|profiler"),
    ("compute", r"compute engine|kubernetes|gke|cloud run|functions|app engine|batch"),
]
RECOMMENDER_SERVICE = {"compute": "Compute Engine", "cloudsql": "Cloud SQL", "resourcemanager": "Project"}
RECOMMENDER_SERVICE.update({"container": "Kubernetes Engine", "run": "Cloud Run", "storage": "Cloud Storage", "bigquery": "BigQuery"})
CHECKED = {"compute engine", "cloud sql", "kubernetes engine", "cloud run", "cloud storage", "bigquery"}  # services Google's Recommender has cost findings for
CHECKS = {"compute engine", "kubernetes engine", "cloud storage", "cloud sql", "cloud run", "networking", "cloud monitoring", "cloud logging"}  # CostLens's own checks
ONE = 1_000_000_000  # nano-units: one unit of the bill's currency, the least a bill-wide check reports
COMMITMENTS = "Committed use discounts"
# CostLens's own checks: resources that cost money and do nothing, found in Google's hourly resource list (ingest/gcp_resources)
# and priced with the resource's own cost in the last 30 days of the billing export. What each check is called, whether it is on and
# its thresholds are in the rules table (rules_store, partition "gcp"), never in the code (owner's decision, 29 December 2026).
# id: (title, action, confidence, why the confidence, risk, effort, kind of resource)
RULES = rules_store.Texts("gcp")
BILL_RULES = {  # rule: (service in the bill, the SKUs it is about)
    "gcp-prometheus-samples": ("cloud monitoring", re.compile(r"prometheus samples", re.I)),
    "gcp-log-retention": ("cloud logging", re.compile(r"retention", re.I)),
    "gcp-log-volume": ("cloud logging", re.compile(r"log (volume|storage)|logging storage|logs? ingest", re.I)),
}
# The checks with a measuring routine in checks() and bill_checks(). Any other rule document needs a general bill check to make a finding;
# one with neither is advice and makes none (as for Azure, owner's decision of 29 December 2026).
MEASURED = frozenset((
    "gcp-bucket-multiregion-nonprod", "gcp-bucket-no-lifecycle", "gcp-bucket-versions-kept", "gcp-disk-unattached", "gcp-gke-no-autoscaling",
    "gcp-gke-nodes-underused", "gcp-gke-nonprod-spot", "gcp-ip-unused", "gcp-lb-no-backends", "gcp-log-retention", "gcp-log-volume",
    "gcp-prometheus-samples", "gcp-run-min-instances-nonprod", "gcp-snapshot-old", "gcp-sql-ha-nonprod", "gcp-sql-idle", "gcp-sql-nonprod-hours",
    "gcp-sql-stopped", "gcp-sql-underused", "gcp-vm-nonprod-hours", "gcp-vm-stopped-disks", "gcp-vm-underused"))
# A general bill check is a test the billing export alone can answer, kept in the rule document as "bill_check":
#   {"type": present | non_prod_present | always_on | non_prod_always_on, "sku_like": [...], "resource_like": [...],
#    "savings": cost | weekends | factor | none, "factor_pct": n, "by": "project"}
# sku_like is matched against "<service> | <SKU>" in lower case, resource_like against the bill's resource name (//service/projects/...).
# A finding is one resource where the export names it, otherwise (or with "by": "project") the project's lines for those SKUs. The export kept here is daily, so
# "always on" means billed by the hour or second on nearly every day with weekends costing about as much as working days, and only
# the weekend cost is claimed. Non-production is the line's own env, environment, stage or tier label, or else the project's name.
# Checks of the AI token lines (owner's request, 2 January 2027; query/ai_token_checks.py): each check and the rule it reports under.
TOKEN_RULES = {"caching": "gcp-gemini-caching", "batch": "gcp-gemini-batch-for-offline-work", "premium": "gcp-gemini-premium-short"}
SKU_TYPES = ("present", "non_prod_present", "always_on", "non_prod_always_on")
SKU_SAVINGS = ("cost", "weekends", "factor", "none")
PER_RULE = 25  # the largest items kept for each bill check
_SKU_PATTERN = re.compile(r"[a-z0-9% ./:|()+-]{1,160}")
def _stated(project) -> str | None:
    """What an administrator stated in Memory about this project's environment, if anything (workflow/environment.py)."""
    from . import environment_facts
    return environment_facts.get("gcp")["environment"].get(str(project or ""))


_NON_PROD_WORDS = ("dev", "development", "test", "testing", "qa", "uat", "staging", "stage", "sandbox", "sbx", "nonprod", "non-prod", "demo", "poc", "lab")
_ENV_LABELS = ("env", "environment", "stage", "tier")
_PROD = "^(prod|production|prd|live)$"


def sku_check(spec) -> dict | None:
    """A validated general bill check, or None. Patterns become SQL LIKE literals, so only a small safe character set is accepted."""
    if not isinstance(spec, dict) or spec.get("type") not in SKU_TYPES:
        return None

    def patterns(value):
        value = ["%"] if value is None else [value] if isinstance(value, str) else value
        ok = isinstance(value, list) and 0 < len(value) <= 8 and all(isinstance(p, str) and _SKU_PATTERN.fullmatch(p) for p in value)
        return list(value) if ok else None

    resources, skus = patterns(spec.get("resource_like")), patterns(spec.get("sku_like"))
    if resources is None or skus is None or (resources == ["%"] and skus == ["%"]):
        return None
    factor = spec.get("factor_pct") if isinstance(spec.get("factor_pct"), (int, float)) and 0 < spec["factor_pct"] <= 100 else None
    savings = spec.get("savings") if spec.get("savings") in SKU_SAVINGS else "none"
    return {"type": spec["type"], "resources": resources, "skus": skus, "factor_pct": factor, "by_project": spec.get("by") == "project",
            "savings": "none" if savings == "factor" and factor is None else savings}


def sku_checks_on() -> dict[str, tuple[dict, dict]]:
    """rule id -> (its document, its validated bill check), for the rules that are on."""
    found = {}
    for doc in rules_store.documents("gcp"):
        check = None if str(doc.get("id", "_")).startswith("_") or doc.get("enabled", True) is False else sku_check(doc.get("bill_check"))
        if check and doc["id"] not in MEASURED:
            found[doc["id"]] = (doc, check)
    return found


def checked(doc: dict) -> bool:
    """Whether CostLens can make a finding for this rule: it has a measuring routine, or a bill check."""
    return doc.get("id") in MEASURED or doc.get("id") in TOKEN_RULES.values() or sku_check(doc.get("bill_check")) is not None


def sku_matcher(check: dict):
    """A test of "<service> | <SKU>" against a check's SKU patterns, as SQL LIKE reads them."""
    tests = [re.compile(".*".join(map(re.escape, p.split("%"))), re.S) for p in check["skus"]]
    return lambda service, sku: any(t.fullmatch(f"{service or ''} | {sku or ''}".lower()) for t in tests)


def _named_non_prod(name: str, words) -> bool:
    words = {str(w).lower() for w in words} if isinstance(words, (list, tuple)) and words else set(_NON_PROD_WORDS)
    text = (name or "").lower()
    return bool(set(re.split(r"[^a-z0-9]+", text)) & words) or any("-" in w and w in text for w in words)


NOT_RUNNING = "storage|backup|ip address|network|egress|disk|pd capacity"  # SKUs still billed while an instance is stopped
_DOCS = "https://cloud.google.com/"
LEARN = rules_store.Links("gcp")
TITLES = {  # Google's recommenders, in plain words
    "google.compute.instance.IdleResourceRecommender": "Idle VM", "google.compute.instance.MachineTypeRecommender": "VM larger than its load",
    "google.compute.instanceGroupManager.MachineTypeRecommender": "Instance group with larger VMs than its load",
    "google.compute.disk.IdleResourceRecommender": "Idle persistent disk", "google.compute.address.IdleResourceRecommender": "Idle IP address",
    "google.compute.image.IdleResourceRecommender": "Unused disk image", "google.compute.commitment.UsageCommitmentRecommender": "Committed use discount",
    "google.cloudsql.instance.IdleRecommender": "Idle Cloud SQL instance", "google.cloudsql.instance.OverprovisionedRecommender": "Cloud SQL instance larger than its load",
    "google.resourcemanager.projectUtilization.Recommender": "Project with little activity",
    "google.container.DiagnosisRecommender": "GKE cluster finding", "google.run.service.CostRecommender": "Cloud Run service paying for idle processor",
    "google.storage.bucket.SoftDeleteRecommender": "Bucket keeping deleted objects longer than needed",
    "google.bigquery.capacityCommitments.Recommender": "BigQuery slot commitment", "google.bigquery.table.PartitionClusterRecommender": "BigQuery table to partition or cluster",
}


def section_of(service: str) -> str:
    name = (service or "").lower()
    return next((key for key, pattern in SECTION_RULES if re.search(pattern, name)), "other")


def service_key(service: str) -> str:
    return re.sub(r"[^a-z0-9]+", "_", (service or "").lower()).strip("_")[:40] or "other"


def _units(nanos: int) -> float:
    return float((Decimal(nanos) / Decimal(1_000_000_000)).quantize(Decimal("0.01"), ROUND_HALF_EVEN))


def _days_since(stamp: str | None, today: date) -> int | None:
    try:
        return (today - datetime.fromisoformat(str(stamp).replace("Z", "+00:00")).date()).days
    except (TypeError, ValueError):
        return None


def name_key(resource_id: str, name: str = "") -> tuple[str, str]:
    """(kind, name) of a resource: how the bill and the resource list meet."""
    return collection(resource_id), (name or (resource_id or "").rstrip("/").rsplit("/", 1)[-1]).lower()


def monthly_saving(a: dict, currency: str) -> tuple[float | None, str]:
    """(Google's saving over 30 days in the bill's currency, or None; the note that says where it came from)."""
    try:
        amount = Decimal(str(a.get("savings"))) if a.get("savings") is not None else None
    except Exception:  # noqa: BLE001
        amount = None
    if amount is None or not amount.is_finite():
        return None, "Google gave no saving for this recommendation."
    seconds = re.fullmatch(r"(\d+)(?:\.\d+)?s", str(a.get("period") or ""))
    monthly = amount * Decimal(2_592_000) / Decimal(seconds.group(1)) if seconds and int(seconds.group(1)) > 0 else amount
    code = a.get("currency")
    basis = "Google's estimate of the saving over 30 days" + (f" (scaled from {int(seconds.group(1)) // 86400} days)." if seconds and seconds.group(1) != "2592000" else ".")
    if code and code != currency:
        return None, f"Google estimates {monthly.quantize(Decimal('0.01'))} {code} a month. The bill is in {currency}, so it is not counted."
    return float(monthly.quantize(Decimal("0.01"), ROUND_HALF_EVEN)), basis


# ------------------------------------------------------------------ reading Google's recommendations from the lake
_DOC = {}
DOC_SECONDS = 300


def load(s3=None) -> tuple[dict | None, str | None]:
    """(the recommendations file, None) or (None, why it is missing). Read again after five minutes."""
    import os
    hit = _DOC.get("value")
    if hit is not None and time.monotonic() - hit[0] < DOC_SECONDS:
        return hit[1]
    name = bucket()
    if name is None:
        return None, "Google's recommendations are not configured here (no lake bucket)."
    try:
        if s3 is None:
            import boto3
            s3 = boto3.client("s3")
        found = (json.loads(s3.get_object(Bucket=name, Key=KEY, ExpectedBucketOwner=os.environ["COSTLENS_ACCOUNT"])["Body"].read()), None)
    except Exception as exc:  # noqa: BLE001
        code = (getattr(exc, "response", None) or {}).get("Error", {}).get("Code", type(exc).__name__)
        found = (None, "Google's recommendations have not been read yet. The jobs function reads them every hour." if code in ("NoSuchKey", "404")
                 else f"Google's recommendations could not be read from the lake ({code}).")
    _DOC["value"] = (time.monotonic(), found)
    return found


# ------------------------------------------------------------------ the report
class Report:
    def __init__(self, backend, recommender: dict | None, why_missing: str | None = None, today: date | None = None,
                 inventory: dict | None = None, inventory_why: str | None = None):
        self.backend, self.recommender, self.why_missing = backend, recommender, why_missing
        self.inventory, self.inventory_why = inventory, inventory_why
        self.today = today or date.fromisoformat(backend.scope.reference_date)
        self.currency = backend.currency
        self.notes = []

    def _run(self, sql, parameters):
        return self.backend._execute("gcp", sql, parameters)[0]

    def _scope(self):
        projects = self.backend.scope.accounts
        return (f"{PROJECT} IN (" + ",".join("?" for _ in projects) + ") AND currency = ?", [*map(_literal, projects), _literal(self.currency)])

    def _between(self, window):
        return [_literal(window["start"].isoformat()), _literal((window["through"] + timedelta(days=1)).isoformat())]

    def window(self):
        where, params = self._scope()
        rows = self._run(f"SELECT max(substr(day, 1, 10)) AS through FROM {self.backend._table('gcp')} WHERE day >= ? AND {where}",
                         [_literal((self.today - timedelta(days=60)).isoformat()), *params])
        through = (rows[0].get("through") if rows else None) or None
        if not through:
            return None
        end = date.fromisoformat(through)
        return {"start": end - timedelta(days=WINDOW_DAYS - 1), "through": end}

    def services(self, window):
        where, params = self._scope()
        n = self.backend._nanos(REAL)
        rows = self._run(f"SELECT coalesce(nullif(service, ''), '(no service)') AS service, CAST(SUM({n}) AS VARCHAR) AS n, "
                         f"count(DISTINCT nullif(resource_id, '')) AS resources, count(DISTINCT {PROJECT}) AS projects "
                         f"FROM {self.backend._table('gcp')} WHERE day >= ? AND day < ? AND {where} GROUP BY 1", [*self._between(window), *params])
        return {r["service"]: {"nanos": int(Decimal(r["n"] or 0)), "resources": int(r["resources"] or 0), "projects": int(r["projects"] or 0)} for r in rows}

    def resource_costs(self, window, keys):
        """30-day cost and main service of each (kind, name), read in small batches by name. A name used by two resources of one kind is
        not priced: the bill cannot tell them apart."""
        where, params = self._scope()
        n, out, names = self.backend._nanos(REAL), {}, sorted({k[1] for k in keys})
        rows_seen = {}
        for i in range(0, len(names), CHUNK):
            chunk = names[i:i + CHUNK]
            # the bill names a VM both web-1 and projects/123/instances/web-1: the last part is the name
            last = "regexp_extract(lower(resource_name), '[^/:]+$')"
            rows = self._run(f"SELECT lower(resource_id) AS rid, {last} AS name, coalesce(nullif(service, ''), '(no service)') AS service, "
                             f"CAST(SUM({n}) AS VARCHAR) AS n, CAST(SUM(CASE WHEN regexp_like(lower(sku), '{NOT_RUNNING}') THEN 0 ELSE {n} END) AS VARCHAR) AS run "
                             f"FROM {self.backend._table('gcp')} WHERE day >= ? AND day < ? AND {where} "
                             f"AND {last} IN (" + ",".join("?" for _ in chunk) + ") GROUP BY 1, 2, 3",
                             [*self._between(window), *params, *map(_literal, chunk)])
            for r in rows:
                key = name_key(r["rid"] or "", r["name"] or "")
                if key not in keys:
                    continue
                seen = out.setdefault(key, {"nanos": 0, "run": 0, "by_service": {}})
                rows_seen.setdefault(key, set()).add(re.sub(r"/projects/[^/]+/", "/projects/_/", r["rid"] or ""))  # one resource, by project ID or number
                seen["nanos"] += int(Decimal(r["n"] or 0))
                seen["run"] += int(Decimal(r.get("run") or r["n"] or 0))
                seen["by_service"][r["service"]] = seen["by_service"].get(r["service"], 0) + int(Decimal(r["n"] or 0))
        return {k: {"nanos": v["nanos"], "run": v["run"], "service": max(v["by_service"], key=lambda s: (v["by_service"][s], s))} for k, v in out.items()
                if len(rows_seen.get(k, ())) == 1}

    def _savings(self, a):
        return monthly_saving(a, self.currency)

    def recommendations(self, window, names):
        doc = self.recommender or {}
        project = doc.get("project") or ""
        if project and project not in self.backend.scope.accounts:
            self.notes.append(f"Google's recommendations are for project {project}, which has no cost in this workspace.")
            return []
        items = [a for a in (doc.get("recommendations") or [])[:MAX_RECS] if (a.get("state") or "ACTIVE") == "ACTIVE"
                 and (a.get("category") in (None, "", "COST") or a.get("savings"))]
        keys = {name_key(t) for a in items for t in (a.get("resources") or [])[:1] if t}
        costs = self.resource_costs(window, keys) if keys else {}
        recs = []
        for a in items:
            target = (a.get("resources") or [""])[0] or ""
            commitment = "commitment" in (a.get("recommender") or "")
            area = (a.get("recommender") or "google.compute").split(".")[1]
            seen = costs.get(name_key(target)) if target else None
            service = COMMITMENTS if commitment else seen["service"] if seen else RECOMMENDER_SERVICE.get(area, "Compute Engine")
            savings, basis = self._savings(a)
            title = TITLES.get(a.get("recommender"), "Google recommendation")
            recs.append({
                "id": "gcprec-" + hashlib.sha256(str(a.get("id")).encode()).hexdigest()[:24], "service": service_key(service),
                "section": "compute" if commitment else section_of(service), "kind": "commitment" if commitment else "resource",
                "source_type": "gcp_native", "recommendation_source": "Google Recommender", "evidence_source": ["Google Recommender"] + (["Cloud Billing export"] if seen else []),
                "title": title, "action": a.get("description") or title,
                "logic": " ".join(x for x in [a.get("description"), f"Google rates the priority {a['priority']}." if a.get("priority") else None,
                                               f"Subtype {a['subtype']}." if a.get("subtype") else None] if x),
                "resource_id": target.rstrip("/").rsplit("/", 1)[-1] if target else (a.get("location") or project), "resource_arn": target or None,
                "resource_key": "|".join(name_key(target)) if target else "", "resource_type": collection(target) or None,
                "account_id": project, "account": names.get(project, project), "region": a.get("location") or "",
                "current": None, "recommended": None, "current_monthly_cost_usd": _units(seen["nanos"]) if seen else None,
                "monthly_savings_usd": savings, "savings_note": basis, "impact": a.get("priority"), "confidence": None, "risk": None, "effort": None,
                "component": None, "learn_more": _DOCS + "recommender/docs/recommenders", "type_id": a.get("recommender"),
                "last_evaluated": (a.get("refreshed") or "")[:10] or None, "counted": False, "overlaps": []})
        return recs

    def checks(self, window, names):
        """CostLens's own checks (RULES) on the resource list, each with the resource's cost in the window."""
        doc = self.inventory
        if doc is None:
            if self.inventory_why:
                self.notes.append(self.inventory_why + " CostLens's own Google Cloud checks wait for it.")
            return []
        project = doc.get("project") or ""
        if project not in self.backend.scope.accounts:
            return []
        items = [r for r in doc.get("resources") or [] if r.get("id") and r.get("facts") is not None]
        by_id = {r["id"]: r for r in items}
        found = []  # (rule, resource, resources whose cost is counted, what Google reports, saving)
        add = lambda rule, r, seen, saving="all", parts=None: found.append((rule, r, parts or [r], seen, saving))  # noqa: E731
        low = lambda r: {k.lower(): str(v) for k, v in (r.get("labels") or {}).items()}  # noqa: E731
        vms = [r for r in items if collection(r["id"]) == "instances"]

        def measured(r, *names):
            """The resource's usage figures, when Cloud Monitoring has enough days of each."""
            load = r.get("load") or {}
            return load if (load.get("days") or 0) >= int(rules_store.setting("gcp", "measured_days", 14)) and all(load.get(n) is not None for n in names) else None

        for r in items:
            f, kind, labels = r.get("facts") or {}, collection(r["id"]), low(r)
            nonprod = any(NONPROD.match(labels.get(k, "")) for k in ("env", "environment", "stage", "tier"))
            if kind == "disks" and f.get("users") == 0:
                days = _days_since(f.get("detached_at") or f.get("created"), self.today)
                add("gcp-disk-unattached", r, "No VM uses the disk" + (f", for {days} days" if days is not None else "") + (f"; {f['size_gb']} GB" if f.get("size_gb") else "")
                    + (f", {f['disk_type']}" if f.get("disk_type") else "") + ".")
            elif kind == "addresses" and str(f.get("status") or "").upper() == "RESERVED":
                add("gcp-ip-unused", r, f"Status RESERVED (not in use)" + (f", {f['address_type'].lower()} address" if f.get("address_type") else "") + ".")
            elif kind == "snapshots":
                days = _days_since(f.get("created"), self.today)
                if days is not None and days > int(rules_store.param("gcp", "gcp-snapshot-old", "old_snapshot_days", 90)):
                    add("gcp-snapshot-old", r, f"Taken {days} days ago" + (f", {f['size_gb']} GB stored" if f.get("size_gb") else "") + ".")
            elif kind == "instances":
                state = str(f.get("state") or "").upper()
                node = any(k.startswith("goog-gke-") or k.startswith("goog-k8s-") for k in labels)  # a GKE node: its cluster is checked, not the VM
                if state in ("TERMINATED", "STOPPED", "SUSPENDED"):
                    parts = [by_id[x] for x in r.get("refs") or [] if x in by_id]
                    parts += [a for a in items if collection(a["id"]) == "addresses" and r["id"] in (a.get("refs") or [])]
                    if parts:
                        days = _days_since(f.get("stopped_at"), self.today)
                        add("gcp-vm-stopped-disks", r, f"State {state}" + (f" for {days} days" if days is not None else "")
                            + f"; {len(parts)} disk{'s' if len(parts) != 1 else ''} or address{'es' if len(parts) != 1 else ''} still billed.", parts=parts)
                elif state == "RUNNING" and not node:
                    if nonprod and f.get("scheduling") != "spot":
                        add("gcp-vm-nonprod-hours", r, "Labelled as non-production and running all week.",
                            saving=("share", NIGHTS, f"{int(NIGHTS * 100)}% of its cost: off 20:00 to 08:00 on working days and all weekend. Disks are still billed."))
                    load = measured(r, "cpu_avg", "cpu_max")
                    if load and load["cpu_avg"] < 5 and load["cpu_max"] < 20:
                        add("gcp-vm-underused", r, f"Processor {load['cpu_avg']:.1f}% on average and {load['cpu_max']:.1f}% at the busiest minute over {load['days']} days.",
                            saving=("share", Decimal("0.5"), "Half of its cost: the next smaller size of a machine series is priced at half. Stopping it saves all of it."))
            elif kind == "clusters" and not f.get("autopilot"):
                nodes = [v for v in vms if low(v).get("goog-k8s-cluster-name") == (r.get("name") or "").lower()
                         and low(v).get("goog-k8s-cluster-location", (r.get("location") or "").lower()) == (r.get("location") or "").lower()
                         and str((v.get("facts") or {}).get("state") or "").upper() == "RUNNING"]
                pools = f.get("pools") or []
                if pools and not any(p.get("autoscaling") for p in pools):
                    add("gcp-gke-no-autoscaling", r, f"{len(pools)} node pool{'s' if len(pools) != 1 else ''}, none with the cluster autoscaler"
                        + (f"; {len(nodes)} node{'s' if len(nodes) != 1 else ''} running" if nodes else "") + ".", parts=[r, *nodes],
                        saving=(None, "Not estimated: the autoscaler removes a node only when its pods fit on the others."))
                steady = [v for v in nodes if low(v).get("goog-gke-node-pool-provisioning-model", "on-demand") == "on-demand" and (v.get("facts") or {}).get("scheduling") != "spot"]
                if nonprod and steady:
                    add("gcp-gke-nonprod-spot", r, f"Labelled as non-production; {len(steady)} on-demand node{'s' if len(steady) != 1 else ''}.", parts=steady,
                        saving=("share", Decimal("0.6"), "60% of its on-demand nodes' cost: Google prices Spot VMs 60% to 91% below on demand."))
                loads = [measured(v, "cpu_avg", "cpu_max") for v in nodes]
                if len(nodes) > 1 and all(loads):
                    avg, top = sum(x["cpu_avg"] for x in loads) / len(loads), max(x["cpu_max"] for x in loads)
                    if avg < 20 and top < 60:
                        add("gcp-gke-nodes-underused", r, f"{len(nodes)} nodes; processor {avg:.1f}% on average and {top:.1f}% at the busiest minute over "
                            f"{min(x['days'] for x in loads)} days.", parts=nodes, saving=("share", Decimal(1) / Decimal(len(nodes)), f"One of its {len(nodes)} nodes."))
            elif kind == "buckets":
                if not f.get("lifecycle_rules") and not f.get("autoclass"):
                    add("gcp-bucket-no-lifecycle", r, f"No lifecycle rule and no Autoclass" + (f"; {f['storage_class'].title()} storage" if f.get("storage_class") else "") + ".",
                        saving=(None, "Not estimated: it depends on how old the objects are. Nearline, Coldline and Archive storage are priced below Standard."))
                if nonprod and str(f.get("location_type") or "").lower() in ("multi-region", "dual-region"):
                    add("gcp-bucket-multiregion-nonprod", r, f"Labelled as non-production, stored as {f['location_type']} in {r.get('location') or 'several regions'}.",
                        saving=(None, "Not estimated: storage in one region is priced below multi-region and dual-region storage."))
                if f.get("versioning") and not f.get("noncurrent_rule"):
                    add("gcp-bucket-versions-kept", r, "Object versioning is on and no lifecycle rule deletes old versions.",
                        saving=(None, "Not estimated: every old version is billed as its own object until a rule deletes it."))
            elif kind == "sqlinstances":
                tier = f.get("tier") or ""
                if str(f.get("activation") or "").upper() == "NEVER":
                    add("gcp-sql-stopped", r, "Stopped (activation policy NEVER)" + (f"; {f['disk_gb']} GB of storage still billed" if f.get("disk_gb") else "") + ".")
                    continue
                if nonprod and not f.get("replica"):
                    add("gcp-sql-nonprod-hours", r, "Labelled as non-production and running all week.",
                        saving=("run", NIGHTS, f"{int(NIGHTS * 100)}% of its processor and memory cost: stopped 20:00 to 08:00 on working days and all weekend. "
                                               "Storage and addresses are still billed."))
                    if str(f.get("availability") or "").upper() == "REGIONAL":
                        add("gcp-sql-ha-nonprod", r, "Labelled as non-production, with high availability (a standby in a second zone).",
                            saving=("run", Decimal("0.5"), "Half of its processor and memory cost: Google prices a high-availability instance at twice a single-zone one."))
                quiet, load = measured(r, "connections_max"), measured(r, "cpu_avg", "cpu_max")
                if quiet and quiet["connections_max"] == 0 and not f.get("replica"):
                    add("gcp-sql-idle", r, f"No connection on any of {quiet['days']} days measured.")
                elif load and load["cpu_avg"] < 5 and load["cpu_max"] < 20 and not re.search(r"micro|small", tier):
                    add("gcp-sql-underused", r, f"{tier or 'Instance'}: processor {load['cpu_avg']:.1f}% on average and {load['cpu_max']:.1f}% at the busiest minute over {load['days']} days.",
                        saving=("run", Decimal("0.5"), "Half of its processor and memory cost: half the vCPUs and memory are priced at half."))
            elif kind == "services" and nonprod and (f.get("min_instances") or 0) > 0:
                add("gcp-run-min-instances-nonprod", r, f"Labelled as non-production, with {f['min_instances']} instance{'s' if f['min_instances'] != 1 else ''} always kept warm.",
                    saving=(None, "Not estimated: an idle minimum instance is billed all month, at the idle rate when it serves nothing."))
            elif kind == "forwardingrules" and f.get("backends") == 0:
                add("gcp-lb-no-backends", r, "No backend behind the forwarding rule" + (f" ({f['scheme'].lower().replace('_', ' ')})" if f.get("scheme") else "") + ".")
        through, read = window["through"].isoformat(), (doc.get("read_at") or "")[:10]
        recs = self.bill_checks(window, names, project, [r for r in doc.get("resources") or [] if r.get("id")], through)
        if not found:
            return recs
        # a disk or address flagged on its own is not counted again among a stopped VM's parts: savings never overlap
        alone = {r["id"] for rule, r, *_ in found if rule != "gcp-vm-stopped-disks"}
        found = [(rule, r, [x for x in parts if rule != "gcp-vm-stopped-disks" or x["id"] not in alone], seen, saving) for rule, r, parts, seen, saving in found]
        found = [f for f in found if f[2]]
        wanted = {name_key(x["id"], x.get("name") or "") for _, r, parts, _, _ in found for x in [*parts, r]}
        costs = self.resource_costs(window, wanted)
        for rule, r, parts, seen, saving in found:
            own = costs.get(name_key(r["id"], r.get("name") or ""))
            if rule == "gcp-vm-stopped-disks" and own and own["nanos"] >= PAISA:
                continue  # the VM itself ran in the window, so it may be stopped only for now
            priced = [costs[k] for k in {name_key(x["id"], x.get("name") or "") for x in parts} if k in costs]
            nanos = sum(c["nanos"] for c in priced)
            if nanos < PAISA:
                continue  # nothing billed for it in 30 days: nothing to claim
            if saving == "all":
                save, note = nanos, "The resource's cost in the last 30 days of the billing export, after discounts" + (", its disks and addresses included" if parts != [r] else "") + "."
            elif saving[0] in ("share", "run"):
                base = nanos if saving[0] == "share" else sum(c.get("run", c["nanos"]) for c in priced)
                if base < PAISA:
                    continue  # the part this check is about costs nothing here
                save, note = int((Decimal(base) * saving[1]).quantize(Decimal(1), ROUND_HALF_EVEN)), saving[2]
            else:
                save, note = None, saving[1]
            service = "Kubernetes Engine" if rule.startswith("gcp-gke-") else max(((c["service"], c["nanos"]) for c in priced), key=lambda x: (x[1], x[0]))[0]
            usage = rule in ("gcp-vm-underused", "gcp-sql-idle", "gcp-sql-underused", "gcp-gke-nodes-underused")
            if rule not in RULES:
                continue  # switched off in the rules table
            recs.append(self._rec(rule, r["id"], r.get("name") or r["id"].rsplit("/", 1)[-1], "|".join(name_key(r["id"], r.get("name") or "")), r.get("location") or "",
                                  service, nanos, save, note, f"{seen} Google Cloud resource list{' and Cloud Monitoring' if usage else ''}, read on {read}. Cost from the 30 days to {through}.",
                                  ["Google Cloud resource list", *(["Cloud Monitoring"] if usage else []), "Cloud Billing export"], read or through, project, names))
        return recs

    def _rec(self, rule, rid, name, key, region, service, nanos, save, note, logic, evidence, evaluated, project, names):
        title, action, confidence, why, risk, effort, kind = RULES[rule]
        return {"id": f"gcprule-{rule}-{hashlib.sha256(rid.encode()).hexdigest()[:16]}", "service": service_key(service), "section": section_of(service),
                "kind": "resource", "source_type": "costlens_rule", "rule_id": rule, "recommendation_source": f"CostLens rule {rule}",
                "evidence_source": evidence, "title": title, "action": action, "logic": logic,
                "resource_id": name, "resource_arn": rid, "resource_key": key,
                "resource_type": kind, "account_id": project, "account": names.get(project, project), "region": region,
                "current": None, "recommended": None, "current_monthly_cost_usd": _units(nanos), "monthly_savings_usd": None if save is None else _units(save),
                "savings_note": note, "impact": None, "confidence": confidence, "confidence_reason": why, "risk": risk, "effort": effort, "component": None,
                "learn_more": LEARN.get(rule), "type_id": None, "last_evaluated": evaluated, "counted": False, "overlaps": []}

    def bill_checks(self, window, names, project, resources, through):
        """Checks on charges no single resource carries (BILL_RULES): the project's own lines for a service, by SKU."""
        where, params = self._scope()
        n = self.backend._nanos(REAL)
        services = sorted({service for service, _ in BILL_RULES.values()})
        rows = self._run(f"SELECT lower(coalesce(service, '')) AS service, coalesce(sku, '') AS sku, CAST(SUM({n}) AS VARCHAR) AS n FROM {self.backend._table('gcp')} "
                         f"WHERE day >= ? AND day < ? AND {where} AND {PROJECT} = ? AND lower(coalesce(service, '')) IN (" + ",".join("?" for _ in services) + ") GROUP BY 1, 2",
                         [*self._between(window), *params, _literal(project), *map(_literal, services)])
        spent = {}
        for row in rows:
            rule = next((k for k, (service, sku) in BILL_RULES.items() if row.get("service") == service and sku.search(row.get("sku") or "")), None)
            if rule:
                spent[rule] = spent.get(rule, 0) + int(Decimal(row["n"] or 0))
        long_kept = sorted((f"{r.get('name')} ({r['facts']['retention_days']} days)" for r in resources if collection(r["id"]) == "logbuckets"
                            and ((r.get("facts") or {}).get("retention_days") or 0) > 30))
        clusters = sorted(str(r.get("name")) for r in resources if collection(r["id"]) == "clusters" and str(r.get("type") or "").startswith("container."))
        said = {"gcp-prometheus-samples": ("Prometheus samples are billed by the sample" + (f"; they come from GKE cluster{'s' if len(clusters) != 1 else ''} {', '.join(clusters[:3])}" if clusters else "") + ".",
                                           "Not estimated: Google counts a sample at every scrape, so going from a 30 to a 60 second interval halves them."),
                "gcp-log-volume": ("Log volume above the free 50 GiB a project a month is billed by the GiB.", "Not estimated: it depends on which logs are excluded."),
                "gcp-log-retention": ("Logs kept past the 30 days included are billed by the GiB each month" + (f"; kept longer: {', '.join(long_kept[:3])}" if long_kept else "") + ".",
                                      "The retention charge in the 30 days: logs kept 30 days carry none.")}
        recs = []
        for rule, nanos in sorted(spent.items()):
            if rule not in RULES:
                continue  # switched off in the rules table
            if nanos < (PAISA if rule == "gcp-log-retention" else ONE):
                continue
            service = next(s for s in ("Cloud Monitoring", "Cloud Logging") if s.lower() == BILL_RULES[rule][0])
            seen, note = said[rule]
            recs.append(self._rec(rule, f"//cloudresourcemanager.googleapis.com/projects/{project}#{rule}", names.get(project, project), f"{project}|{rule}", "", service, nanos,
                                  nanos if rule == "gcp-log-retention" else None, note, f"{seen} Cloud Billing export, the 30 days to {through}.",
                                  ["Cloud Billing export"], through, project, names))
        return recs

    def sku_rows(self, window, checks):
        """For every general bill check, its largest items in the window: cost, time-billed cost on working days and on weekend days,
        days billed, the SKUs billed and what the lines' own labels say of the environment. Also the days of the window that have cost."""
        where, params = self._scope()
        n = self.backend._nanos(REAL)
        text = "lower(coalesce(service, '') || ' | ' || coalesce(sku, ''))"
        RID, NAME = "lower(coalesce(resource_id, ''))", "lower(coalesce(resource_name, ''))"  # noqa: N806
        any_of = lambda column, patterns: "(" + " OR ".join(f"{column} LIKE {_literal(p)}" for p in patterns) + ")"  # noqa: E731
        cases = ", ".join(f"CASE WHEN {any_of(RID, c['resources'])} AND {any_of(text, c['skus'])} THEN {_literal(rule)} END"
                          for rule, (_, c) in sorted(checks.items()))
        env = "lower(coalesce(" + ", ".join(f"json_extract_scalar(labels, '$.{k}')" for k in _ENV_LABELS) + ", ''))"
        timed = "(lower(coalesce(unit, '')) LIKE '%hour%' OR lower(coalesce(unit, '')) LIKE '%second%')"  # billed by time, not by amount
        table = self.backend._table("gcp")
        whole = [_literal(rule) for rule, (_, c) in sorted(checks.items()) if c["by_project"]]  # one finding for the project, not one a resource
        own = f"CASE WHEN t.rule IN ({', '.join(whole)}) THEN '' ELSE " + "{} END" if whole else "{}"
        sql = (f"WITH f AS (SELECT t.rule, {PROJECT} AS project, project_name, {own.format(RID)} AS rid, "
               f"{own.format(NAME)} AS name, "
               f"location, service, sku, substr(day, 1, 10) AS d, {timed} AS timed, "
               f"coalesce(day_of_week(TRY_CAST(substr(day, 1, 10) AS DATE)), 1) >= 6 AS weekend, {env} AS env, {n} AS n "
               f"FROM {table} CROSS JOIN UNNEST(ARRAY[{cases}]) AS t(rule) WHERE day >= ? AND day < ? AND {where} AND t.rule IS NOT NULL), "
               f"g AS (SELECT rule, project, rid, max(project_name) AS project_name, max(name) AS name, max(location) AS location, max_by(service, n) AS service, "
               f"SUM(n) AS total, SUM(CASE WHEN timed AND NOT weekend THEN n ELSE DECIMAL '0' END) AS working, "
               f"SUM(CASE WHEN timed AND weekend THEN n ELSE DECIMAL '0' END) AS weekends, count(DISTINCT CASE WHEN timed THEN d END) AS days, "
               f"array_join(array_agg(DISTINCT sku), '; ') AS skus, "
               f"max(CASE WHEN regexp_like(env, {_literal(NONPROD.pattern.lower())}) THEN 1 ELSE 0 END) AS nonprod, "
               f"max(CASE WHEN regexp_like(env, {_literal(_PROD)}) THEN 1 ELSE 0 END) AS prod "
               f"FROM f GROUP BY 1, 2, 3 HAVING SUM(n) > DECIMAL '0'), "
               # each check keeps only its largest items, so one check with many resources cannot crowd the others out
               f"r AS (SELECT g.*, row_number() OVER (PARTITION BY rule ORDER BY total DESC) AS rn FROM g) "
               f"SELECT rule, project, rid, project_name, name, location, service, CAST(total AS VARCHAR) AS total, CAST(working AS VARCHAR) AS working, "
               f"CAST(weekends AS VARCHAR) AS weekends, days, skus, nonprod, prod FROM r WHERE rn <= {PER_RULE} ORDER BY rule, total DESC "
               f"LIMIT {self.backend.scope.max_rows}")
        rows = self._run(sql, [*self._between(window), *params])
        if len(rows) >= self.backend.scope.max_rows:
            self.notes.append("The bill checks list only the largest items (row limit).")
        days = self._run(f"SELECT DISTINCT substr(day, 1, 10) AS d FROM {table} WHERE day >= ? AND day < ? AND {where}", [*self._between(window), *params])
        return rows, sorted(r["d"] for r in days if r.get("d"))

    def sku_checks(self, window, names):
        """Findings of the general bill checks (SKU_TYPES): what the billing export alone shows, never more."""
        checks = sku_checks_on()
        if not checks:
            return []
        rows, days = self.sku_rows(window, checks)
        weekend_days = sum(1 for d in days if date.fromisoformat(d).weekday() >= 5)
        working_days = len(days) - weekend_days
        through, recs = window["through"].isoformat(), []
        for row in rows:
            doc, check = checks.get(row["rule"]) or (None, None)
            if doc is None or doc["id"] not in RULES:
                continue
            rule, rid, params, project = doc["id"], row.get("rid") or "", doc.get("parameters") or {}, row["project"]
            total, working, weekends = (int(Decimal(row[k] or 0)) for k in ("total", "working", "weekends"))
            if total < ONE:
                continue
            project_name = names.get(project) or row.get("project_name") or project
            seen = []
            if check["type"].startswith("non_prod"):
                if str(row.get("nonprod") or "0") == "1":
                    seen.append("Labelled as non-production.")
                elif str(row.get("prod") or "0") == "1":
                    continue
                elif _stated(project):  # Memory says what this project is: the name is not asked
                    if _stated(project) == "production":
                        continue
                    seen.append(f"In a project marked as non-production in Memory ({project_name}).")
                elif _named_non_prod(project_name, params.get("non_prod_words")) or _named_non_prod(project, params.get("non_prod_words")):
                    seen.append(f"In a project named as non-production ({project_name}).")
                else:
                    continue
            if check["type"].endswith("always_on"):
                billed_days = int(row["days"] or 0)
                if weekend_days < 2 or working_days < 3 or billed_days < Decimal(str(params.get("min_days_share_pct", 95))) / 100 * len(days):
                    continue  # too little of the window to compare weekends with working days, or not billed on nearly every day
                level = Decimal(str(params.get("weekend_level_pct", 90))) / 100
                if working < PAISA or Decimal(weekends) / weekend_days < level * Decimal(working) / working_days:
                    continue  # weekends cost clearly less than working days: it is already scaled down or stopped then
                seen.append(f"Billed by the hour on {billed_days} of {len(days)} days; the {weekend_days} weekend days cost "
                            f"{_units(weekends):,.2f} {self.currency}, about as much a day as working days.")
            else:
                seen.append(f"Billed {_units(total):,.2f} {self.currency} in the 30 days.")
            skus = sorted(x for x in str(row.get("skus") or "").split("; ") if x)
            if skus:
                seen.append("SKUs billed: " + "; ".join(skus[:6]) + (f" and {len(skus) - 6} more" if len(skus) > 6 else "") + ".")
            if check["savings"] == "cost":
                save, note = total, "The charge itself in the last 30 days of the billing export, after discounts."
            elif check["savings"] == "weekends":
                save, note = weekends, (f"What it cost by the hour on the {weekend_days} weekend days of the window, if it is stopped then. "
                                        "Nights are not visible in a daily bill and are not counted; storage is still billed.")
            elif check["savings"] == "factor":
                save = int((Decimal(total) * Decimal(str(check["factor_pct"])) / 100).quantize(Decimal(1), ROUND_HALF_EVEN))
                note = f"{check['factor_pct']:g}% of the charge, the share the source states."
            else:
                save, note = None, "Not estimated: the saving depends on what replaces it."
            service = row.get("service") or "(no service)"
            if rid:
                name = re.split(r"[/:]", (row.get("name") or rid).rstrip("/"))[-1]
                full, key = rid, "|".join(name_key(rid, name))
            else:  # the export names no resource for these lines: the project's own
                name, full, key = project_name, f"//cloudresourcemanager.googleapis.com/projects/{project}#{rule}", f"{project}|{rule}"
            rec = self._rec(rule, full, name, key, row.get("location") or "", service, total, None if save is None or save < PAISA else save, note,
                            " ".join(seen) + f" Cloud Billing export, the 30 days to {through}.", ["Cloud Billing export"], through, project, names)
            recs.append({**rec, "bill_check": check["type"]})
        return recs

    def token_checks(self, window, names):
        """Caching, batch and premium-model checks on the Gemini and other Vertex AI token lines of each project (query/ai_token_checks.py)."""
        from . import ai_token_checks, aicost
        from .gcp_aicost import AI_ALL
        rule_of = {c: r for c, r in TOKEN_RULES.items() if rules_store.on("gcp", r)}
        if not rule_of:
            return []
        where, params = self._scope()
        n, table = self.backend._nanos(REAL), self.backend._table("gcp")
        q = "coalesce(try_cast(quantity AS DECIMAL(28,10)), 0)"
        weekend = "coalesce(day_of_week(TRY_CAST(substr(day, 1, 10) AS DATE)), 1) >= 6"
        rows = self._run(f"SELECT {PROJECT} AS project, max(location) AS location, max(service) AS service, sku, max(coalesce(unit, '')) AS unit, "
                         f"CAST(SUM({n}) AS VARCHAR) AS n, CAST(SUM({q}) AS VARCHAR) AS q, count(DISTINCT substr(day, 1, 10)) AS days, "
                         f"CAST(SUM(CASE WHEN {weekend} THEN {n} ELSE DECIMAL '0' END) AS VARCHAR) AS weekend, "
                         f"CAST(SUM(CASE WHEN {weekend} THEN DECIMAL '0' ELSE {n} END) AS VARCHAR) AS working "
                         f"FROM {table} WHERE day >= ? AND day < ? AND {where} AND regexp_like(coalesce(service, ''), {_literal('(?i)' + AI_ALL)}) "
                         f"AND regexp_like(lower(coalesce(sku, '')), 'input|output|token|character') "
                         f"GROUP BY 1, 4 HAVING SUM({n}) > DECIMAL '0' LIMIT {self.backend.scope.max_rows}", [*self._between(window), *params])
        days = self._run(f"SELECT DISTINCT substr(day, 1, 10) AS d FROM {table} WHERE day >= ? AND day < ? AND {where}", [*self._between(window), *params])
        days = sorted(r["d"] for r in days if r.get("d"))
        weekend_days = sum(1 for d in days if date.fromisoformat(d).weekday() >= 5)
        lines = [{"key": r["project"], "account": r["project"], "region": r.get("location") or "", "service": r.get("service") or "(no service)",
                  "meter": r["sku"] or "", "n": int(Decimal(r["n"] or 0)), "q": Decimal(r["q"] or 0) * aicost._per_unit(r.get("unit") or ""),
                  "days": int(r["days"] or 0), "weekend": int(Decimal(r["weekend"] or 0)), "working": int(Decimal(r["working"] or 0))} for r in rows]
        get = lambda check, name, default: rules_store.param("gcp", rule_of[check], name, default)  # noqa: E731
        through, recs = window["through"].isoformat(), []
        for f in ai_token_checks.findings(lines, aicost.gcp_token_line, "gcp", len(days), weekend_days, get):
            if f["check"] not in rule_of:
                continue
            rule, project = rule_of[f["check"]], f["key"]
            key = f"{project}|{f['model']}"
            rec = self._rec(rule, key, f"{f['model']} in {names.get(project, project)}", key, f["region"], f["service"], f["n"], None,
                            "Not estimated: what it saves depends on the prompts and on the quality the work needs, which the bill does not show.",
                            f["seen"] + f" Billing export, token lines of the project, 30 days to {through}.", ["Billing export"], through, project, names)
            rec["id"] = f"gcprule-{rule}-{f['check']}-{hashlib.sha256(key.encode()).hexdigest()[:16]}"
            rec["current"] = f["model"]
            recs.append(rec)
        return recs

    @staticmethod
    def count(recs):
        """Each resource counts once: its largest saving in the bill's currency."""
        by_resource = {}
        for r in recs:
            if r["kind"] == "resource":
                by_resource.setdefault(r["resource_key"] or r["id"], []).append(r)
        for group in by_resource.values():
            countable = [r for r in group if r["monthly_savings_usd"]]
            if countable:
                max(countable, key=lambda r: (r["monthly_savings_usd"], r["id"]))["counted"] = True
            for r in group:
                r["overlaps"] = [o["id"] for o in group if o is not r]
        return recs

    def build(self):
        if getattr(self.backend, "other_currencies", None):
            self.notes.append("Lines billed in " + ", ".join(self.backend.other_currencies) + f" are left out; amounts are in {self.currency}.")
        window = self.window()
        if window is None:
            return {"state": "no_data", "reason": "No Google Cloud cost in the last 60 days."}
        names = dict(self.backend.scope.account_names or {})
        services = self.services(window)
        if self.recommender is None:
            self.notes.append(self.why_missing or "Google's recommendations have not been read yet.")
        else:
            self.notes.extend(self.recommender.get("errors") or [])
            read = (self.recommender.get("read_at") or "")[:10]
            if read and read < (self.today - timedelta(days=2)).isoformat():
                self.notes.append(f"Google's recommendations were last read on {read}.")
        try:
            from_bill = self.sku_checks(window, names)
        except Exception:  # noqa: BLE001 - a failed bill check must not take the report down
            from_bill = []
            self.notes.append("The bill checks could not be run this time, so their findings are missing.")
        try:
            from_bill += self.token_checks(window, names)
        except Exception:  # noqa: BLE001 - a failed check must not take the report down
            self.notes.append("The checks of the AI token lines could not be run this time, so their findings are missing.")
        recs = self.count(self.recommendations(window, names) + self.checks(window, names) + from_bill)
        rows = {}
        for name, s in services.items():
            if s["nanos"] < PAISA and not any(r["service"] == service_key(name) for r in recs):
                continue
            rows[service_key(name)] = {"key": service_key(name), "label": name, "section": section_of(name), "monthly_cost_usd": _units(s["nanos"]),
                                       "resources_total": s["resources"], "accounts": s["projects"], "has_logic": name.lower() in CHECKED or name.lower() in CHECKS,
                                       "checked_by": [w for w, on in (("Google Recommender", name.lower() in CHECKED), ("CostLens", name.lower() in CHECKS)) if on]}
        for r in recs:
            if r["service"] not in rows:
                label = next((n for n in [*services, COMMITMENTS, *RECOMMENDER_SERVICE.values()] if service_key(n) == r["service"]), r["service"])
                rows[r["service"]] = {"key": r["service"], "label": label, "section": r["section"], "monthly_cost_usd": None,
                                      "resources_total": 0, "accounts": 0, "has_logic": True, "checked_by": ["Google Recommender"]}
        out = []
        for key, row in rows.items():
            items = [r for r in recs if r["service"] == key]
            out.append({**row, "resources_evaluated": None, "coverage_pct": None, "recommendation_count": len(items),
                        "potential_monthly_savings_usd": round(sum(r["monthly_savings_usd"] for r in items if r["counted"]), 2),
                        "last_evaluated": max([r["last_evaluated"] for r in items if r.get("last_evaluated")] or [None]),
                        "catalogue_rules": 0, "rules_evaluated": 0})
        out.sort(key=lambda r: (-(r["monthly_cost_usd"] or 0), r["key"]))
        tabs = [{"key": r["key"], "label": r["label"], "recommendation_count": r["recommendation_count"]} for r in out if r["monthly_cost_usd"] or r["recommendation_count"]]
        commitments = [r for r in recs if r["kind"] == "commitment"]
        best = [r["monthly_savings_usd"] for r in commitments if r["monthly_savings_usd"]]
        read_at = (self.recommender or {}).get("read_at")
        can = MEASURED | set(TOKEN_RULES.values()) | set(sku_checks_on())  # the rules that can make a finding; the others are advice
        return {
            "state": "ok", "version": 2, "cloud": "gcp", "currency": self.currency, "generated": self.today.isoformat(),
            "window": {"start": window["start"].isoformat(), "end": window["through"].isoformat()},
            "services": out, "tabs": tabs, "recommendations": recs,
            "totals": {"potential_monthly_savings_usd": round(sum(r["potential_monthly_savings_usd"] for r in out), 2),
                       "recommendation_count": len(recs), "google_recommender": sum(1 for r in recs if r["source_type"] == "gcp_native"), "aws_native": 0,
                       "costlens_rules": sum(1 for r in recs if r["source_type"] == "costlens_rule"),
                       "monthly_cost_usd": round(sum(r["monthly_cost_usd"] or 0 for r in out), 2),
                       "commitments": {"best_single_savings_plan_usd": 0.0, "reservations_usd": round(sum(best), 2)} if best else None},
            "commitments": {"google_recommender": commitments},
            "hub_commitment_options": {"count": 0, "snapshot_date": None, "note": "Google's committed use discount recommendations are listed under Committed use discounts."},
            "sources": {"cost_export_through": window["through"].isoformat(), "google_recommender": read_at[:10] if read_at else None,
                        "gcp_resources": ((self.inventory or {}).get("read_at") or "")[:10] or None},
            "catalogue": {"rules": len(RULES), "implemented": sorted(k for k in RULES if k in can), "source": rules_store.source("gcp"), "digest": "", "by_service": {}},
            "checks": [{"id": k, "title": v[0], "action": v[1], "resource": v[6]} for k, v in RULES.items() if k in can],
            "notes": list(dict.fromkeys(self.notes)),
            "method": {"Source": "Google's Recommender (idle VMs, disks, addresses and images, VM and Cloud SQL sizes, committed use discounts), read every hour by the CostLens jobs function.",
                       "Bill checks": f"{len(sku_checks_on())} more checks read the billing export alone: a SKU that is billed, in a non-production project, or by the "
                                      "hour through weekends. They say what the bill shows, and only the weekend cost or the charge itself is claimed as a saving.",
                       "CostLens checks": f"{len([k for k in RULES if k in MEASURED])} checks on Compute Engine, GKE, Cloud Storage, Cloud SQL, Cloud Run, load balancers, logging and monitoring: resources "
                                          f"that cost money and do nothing, settings that cost more than needed, and VMs, nodes and databases that Cloud Monitoring shows almost "
                                          f"idle over at least {rules_store.setting('gcp', 'measured_days', 14)} days. Found in the resource list and settings Google gives every hour; nothing is read from inside a resource.",
                       "Cost": f"The Cloud Billing export for the 30 days to {window['through'].isoformat()}, in {self.currency}, after sustained use and committed use "
                               "discounts and before promotional and free-trial credits.",
                       "Savings": "Google's estimate, or for a CostLens check the resource's own cost in the 30 days. Each resource counts once (largest estimate). "
                                  "Committed use discounts are shown but never added to the total. An estimate in a currency other than the bill's is shown but not counted.",
                       "Changes": "Read-only. CostLens changes nothing in Google Cloud."}}


_REPORT, _LOCK = {}, threading.Lock()


def report(backend) -> dict:
    """The Google Cloud Optimize report, rebuilt when the recommendations, the resource list or the day change."""
    from .gcp_topology import load as load_resources
    recommender, why = load()
    inventory, inventory_why = load_resources()
    key = (backend.scope.accounts, backend.scope.reference_date, backend.currency, (recommender or {}).get("read_at"), why,
           (inventory or {}).get("read_at"), inventory_why)
    with _LOCK:
        if _REPORT.get("key") == key:
            return _REPORT["value"]
    made = Report(backend, recommender, why, inventory=inventory, inventory_why=inventory_why).build()
    if made.get("state") == "ok":
        with _LOCK:
            _REPORT.update(key=key, value=made)
    return made


def costs(backend, resources: list[dict], names: dict | None = None) -> dict:
    """{"costs": [{"nanos"} or None, one per resource]}: each resource's cost in the last 30 days of the billing export, matched by its kind
    and name, as Actions and Govern price what they find. names: resource ID -> name, when the ID does not end in the name."""
    report = Report(backend, None, today=date.fromisoformat(backend.scope.reference_date))
    window = report.window()
    if window is None:
        return {"costs": [None for _ in resources], "left_out": 0}
    keys = [name_key(str(r["id"]), (names or {}).get(r["id"], "")) for r in resources]
    found = report.resource_costs(window, set(keys))
    return {"costs": [{"nanos": found[k]["nanos"]} if k in found else None for k in keys], "left_out": 0}
