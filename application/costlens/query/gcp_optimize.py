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

from .athena import _literal
from .gcp_backend import PROJECT
from .gcp_topology import bucket, collection

KEY = "gcp/recommender/recommendations.json"
WINDOW_DAYS = 30
CHUNK = 100
MAX_RECS = 2000
PAISA = 10_000_000  # nano-units: one paisa or cent, the smallest cost a check reports
OLD_SNAPSHOT_DAYS = 90  # the owner's choice (24 December 2026)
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
CHECKED = {"compute engine", "cloud sql"}  # services Google's Recommender has cost findings for, among those CostLens reads
CHECKS = {"compute engine"}  # services CostLens's own checks look at
COMMITMENTS = "Committed use discounts"
# CostLens's own checks: resources that cost money and do nothing, found in Google's hourly resource list (ingest/gcp_resources)
# and priced with the resource's own cost in the last 30 days of the billing export. A check fires only where the export shows a cost.
# id: (title, action, confidence, why the confidence, risk, effort, kind of resource)
RULES = {
    "gcp-disk-unattached": ("Persistent disk attached to no VM", "Delete the disk, after a snapshot if its data may be needed", "high",
                            "Google reports no VM using the disk", "medium", "Low", "Persistent disk"),
    "gcp-ip-unused": ("Static IP address no one uses", "Release the static address", "high",
                      "Google reports the address as reserved and not in use; an unused static address is charged by the hour", "low", "Low", "Static IP address"),
    "gcp-vm-stopped-disks": ("Stopped VM still paying for its disks and addresses", "Delete the VM and its disks, or keep a snapshot and delete the disks",
                             "medium", "The VM had no compute cost in 30 days; it may be kept on purpose", "medium", "Medium", "VM"),
    "gcp-snapshot-old": (f"Disk snapshot older than {OLD_SNAPSHOT_DAYS} days", "Delete the snapshot if it is no longer needed", "medium",
                         "Old snapshots are often forgotten backups, but some are kept on purpose", "medium", "Low", "Disk snapshot"),
    "gcp-vm-nonprod-hours": ("Non-production VM running all week", "Stop it outside working hours with an instance schedule, or move it to Spot",
                             "medium", "Read from the environment label; check nobody uses it at night", "low", "Low", "VM"),
}
_DOCS = "https://cloud.google.com/"
LEARN = {"gcp-disk-unattached": _DOCS + "compute/docs/disks/delete-persistent-disk", "gcp-ip-unused": _DOCS + "compute/docs/ip-addresses/reserve-static-external-ip-address",
         "gcp-vm-stopped-disks": _DOCS + "compute/docs/instances/stop-start-instance", "gcp-snapshot-old": _DOCS + "compute/docs/disks/snapshots",
         "gcp-vm-nonprod-hours": _DOCS + "compute/docs/instances/schedule-instance-start-stop"}
TITLES = {  # Google's recommenders, in plain words
    "google.compute.instance.IdleResourceRecommender": "Idle VM", "google.compute.instance.MachineTypeRecommender": "VM larger than its load",
    "google.compute.instanceGroupManager.MachineTypeRecommender": "Instance group with larger VMs than its load",
    "google.compute.disk.IdleResourceRecommender": "Idle persistent disk", "google.compute.address.IdleResourceRecommender": "Idle IP address",
    "google.compute.image.IdleResourceRecommender": "Unused disk image", "google.compute.commitment.UsageCommitmentRecommender": "Committed use discount",
    "google.cloudsql.instance.IdleRecommender": "Idle Cloud SQL instance", "google.cloudsql.instance.OverprovisionedRecommender": "Cloud SQL instance larger than its load",
    "google.resourcemanager.projectUtilization.Recommender": "Project with little activity",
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
            rows = self._run(f"SELECT lower(resource_id) AS rid, lower(resource_name) AS name, coalesce(nullif(service, ''), '(no service)') AS service, "
                             f"CAST(SUM({n}) AS VARCHAR) AS n FROM {self.backend._table('gcp')} WHERE day >= ? AND day < ? AND {where} "
                             f"AND lower(resource_name) IN (" + ",".join("?" for _ in chunk) + ") GROUP BY 1, 2, 3",
                             [*self._between(window), *params, *map(_literal, chunk)])
            for r in rows:
                key = name_key(r["rid"] or "", r["name"] or "")
                if key not in keys:
                    continue
                seen = out.setdefault(key, {"nanos": 0, "by_service": {}})
                rows_seen.setdefault(key, set()).add(r["rid"])
                seen["nanos"] += int(Decimal(r["n"] or 0))
                seen["by_service"][r["service"]] = seen["by_service"].get(r["service"], 0) + int(Decimal(r["n"] or 0))
        return {k: {"nanos": v["nanos"], "service": max(v["by_service"], key=lambda s: (v["by_service"][s], s))} for k, v in out.items()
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
        for r in items:
            f, kind, labels = r.get("facts") or {}, collection(r["id"]), {k.lower(): str(v) for k, v in (r.get("labels") or {}).items()}
            nonprod = any(NONPROD.match(labels.get(k, "")) for k in ("env", "environment", "stage", "tier"))
            if kind == "disks" and f.get("users") == 0:
                days = _days_since(f.get("detached_at") or f.get("created"), self.today)
                add("gcp-disk-unattached", r, "No VM uses the disk" + (f", for {days} days" if days is not None else "") + (f"; {f['size_gb']} GB" if f.get("size_gb") else "")
                    + (f", {f['disk_type']}" if f.get("disk_type") else "") + ".")
            elif kind == "addresses" and str(f.get("status") or "").upper() == "RESERVED":
                add("gcp-ip-unused", r, f"Status RESERVED (not in use)" + (f", {f['address_type'].lower()} address" if f.get("address_type") else "") + ".")
            elif kind == "snapshots":
                days = _days_since(f.get("created"), self.today)
                if days is not None and days > OLD_SNAPSHOT_DAYS:
                    add("gcp-snapshot-old", r, f"Taken {days} days ago" + (f", {f['size_gb']} GB stored" if f.get("size_gb") else "") + ".")
            elif kind == "instances":
                state = str(f.get("state") or "").upper()
                if state in ("TERMINATED", "STOPPED", "SUSPENDED"):
                    parts = [by_id[x] for x in r.get("refs") or [] if x in by_id]
                    parts += [a for a in items if collection(a["id"]) == "addresses" and r["id"] in (a.get("refs") or [])]
                    if parts:
                        days = _days_since(f.get("stopped_at"), self.today)
                        add("gcp-vm-stopped-disks", r, f"State {state}" + (f" for {days} days" if days is not None else "")
                            + f"; {len(parts)} disk{'s' if len(parts) != 1 else ''} or address{'es' if len(parts) != 1 else ''} still billed.", parts=parts)
                elif state == "RUNNING" and nonprod and f.get("scheduling") != "spot":
                    add("gcp-vm-nonprod-hours", r, "Labelled as non-production and running all week.",
                        saving=("share", NIGHTS, f"{int(NIGHTS * 100)}% of its cost: off 20:00 to 08:00 on working days and all weekend. Disks are still billed."))
        if not found:
            return []
        # a disk or address flagged on its own is not counted again among a stopped VM's parts: savings never overlap
        alone = {r["id"] for rule, r, *_ in found if rule != "gcp-vm-stopped-disks"}
        found = [(rule, r, [x for x in parts if rule != "gcp-vm-stopped-disks" or x["id"] not in alone], seen, saving) for rule, r, parts, seen, saving in found]
        found = [f for f in found if f[2]]
        wanted = {name_key(x["id"], x.get("name") or "") for _, r, parts, _, _ in found for x in [*parts, r]}
        costs = self.resource_costs(window, wanted)
        through, read = window["through"].isoformat(), (doc.get("read_at") or "")[:10]
        recs = []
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
            else:
                save, note = int((Decimal(nanos) * saving[1]).quantize(Decimal(1), ROUND_HALF_EVEN)), saving[2]
            title, action, confidence, why, risk, effort, kind = RULES[rule]
            service = max(((c["service"], c["nanos"]) for c in priced), key=lambda x: (x[1], x[0]))[0]
            recs.append({
                "id": f"gcprule-{rule}-{hashlib.sha256(r['id'].encode()).hexdigest()[:16]}", "service": service_key(service), "section": section_of(service),
                "kind": "resource", "source_type": "costlens_rule", "rule_id": rule, "recommendation_source": f"CostLens rule {rule}",
                "evidence_source": ["Google Cloud resource list", "Cloud Billing export"], "title": title, "action": action,
                "logic": f"{seen} Google Cloud resource list, read on {read}. Cost from the 30 days to {through}.",
                "resource_id": r.get("name") or r["id"].rsplit("/", 1)[-1], "resource_arn": r["id"], "resource_key": "|".join(name_key(r["id"], r.get("name") or "")),
                "resource_type": kind, "account_id": project, "account": names.get(project, project), "region": r.get("location") or "",
                "current": None, "recommended": None, "current_monthly_cost_usd": _units(nanos), "monthly_savings_usd": _units(save), "savings_note": note,
                "impact": None, "confidence": confidence, "confidence_reason": why, "risk": risk, "effort": effort, "component": None,
                "learn_more": LEARN.get(rule), "type_id": None, "last_evaluated": read or through, "counted": False, "overlaps": []})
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
        recs = self.count(self.recommendations(window, names) + self.checks(window, names))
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
            "catalogue": {"rules": len(RULES), "implemented": sorted(RULES), "source": {"type": "code"}, "digest": "", "by_service": {}},
            "checks": [{"id": k, "title": v[0], "action": v[1], "resource": v[6]} for k, v in RULES.items()],
            "notes": list(dict.fromkeys(self.notes)),
            "method": {"Source": "Google's Recommender (idle VMs, disks, addresses and images, VM and Cloud SQL sizes, committed use discounts), read every hour by the CostLens jobs function.",
                       "CostLens checks": f"Resources that cost money and do nothing (unused disks and static addresses, stopped VMs still paying for disks, snapshots "
                                          f"older than {OLD_SNAPSHOT_DAYS} days) and non-production VMs running all week, found in the resource list Google gives every hour.",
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
