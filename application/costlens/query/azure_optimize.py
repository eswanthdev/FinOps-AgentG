"""Optimize for Azure: Azure Advisor's cost recommendations next to 30 days of the Azure cost export.

The report has the same shape as the AWS Optimize report (optimize_lake.Report.build), so the Optimize page, its sections and
its service views render it unchanged; only the words differ. Field names ending in _usd hold the bill's currency here (the
report says which in "currency"). Amounts are what Advisor reports, and for CostLens's own checks (RULES) the resource's own cost in the export.

Counting follows the AWS page: each resource counts once, with its largest estimate; reservations and savings plans are shown
but never added to the total; an estimate in a currency other than the bill's is shown in its note and not counted.
Read only: nothing here writes to Azure.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import threading
import time
from datetime import date, timedelta
from decimal import ROUND_HALF_EVEN, Decimal

from .athena import _literal

KEY = "azure/advisor/recommendations.json"
WINDOW_DAYS = 30
CHUNK = 100
MAX_RECS = 2000

# Kinds of Azure service (the cost export's service names), first match wins. Anything else is "other".
SECTION_RULES = [
    ("ai", r"openai|cognitive|foundry|machine learning|ai services|ai search|cognitive search|bot service"),
    ("security", r"key vault|defender|sentinel|security center|advanced threat|entra|active directory|ddos"),
    ("analytics", r"synapse|data factory|databricks|event hubs|stream analytics|data explorer|power bi|hdinsight|fabric|purview|analysis services"),
    ("databases", r"sql|cosmos|database for|redis|mariadb"),
    ("storage", r"^storage$|storage|backup|netapp|container registry|site recovery"),
    ("network", r"bandwidth|virtual network|load balancer|application gateway|dns|vpn|front door|content delivery|cdn|network watcher|"
                r"expressroute|firewall|nat gateway|bastion|traffic manager|private link|ip address|api management"),
    ("monitoring", r"log analytics|monitor|application insights|insight and analytics|automation|azure arc"),
    ("compute", r"virtual machines|app service|functions|container|kubernetes|batch|cloud services|spring|virtual desktop|service fabric"),
]
# Resource types Advisor has cost checks for, and the cost export service they are billed under.
TYPE_SERVICE = {
    "microsoft.compute/virtualmachines": "Virtual Machines", "microsoft.compute/virtualmachinescalesets": "Virtual Machines",
    "microsoft.classiccompute/virtualmachines": "Virtual Machines", "microsoft.compute/disks": "Storage", "microsoft.compute/snapshots": "Storage",
    "microsoft.network/publicipaddresses": "Virtual Network", "microsoft.network/natgateways": "Virtual Network",
    "microsoft.network/expressroutecircuits": "ExpressRoute", "microsoft.network/virtualnetworkgateways": "VPN Gateway",
    "microsoft.network/applicationgateways": "Application Gateway", "microsoft.network/loadbalancers": "Load Balancer",
    "microsoft.web/sites": "Azure App Service", "microsoft.web/serverfarms": "Azure App Service",
    "microsoft.sql/servers/databases": "SQL Database", "microsoft.sql/servers": "SQL Database", "microsoft.sql/managedinstances": "SQL Managed Instance",
    "microsoft.documentdb/databaseaccounts": "Azure Cosmos DB", "microsoft.cache/redis": "Redis Cache", "microsoft.storage/storageaccounts": "Storage",
    "microsoft.kusto/clusters": "Azure Data Explorer", "microsoft.containerservice/managedclusters": "Azure Kubernetes Service",
    "microsoft.dbforpostgresql/flexibleservers": "Azure Database for PostgreSQL", "microsoft.dbforpostgresql/servers": "Azure Database for PostgreSQL",
    "microsoft.dbformysql/flexibleservers": "Azure Database for MySQL", "microsoft.dbformysql/servers": "Azure Database for MySQL",
    "microsoft.operationalinsights/workspaces": "Log Analytics", "microsoft.synapse/workspaces": "Azure Synapse Analytics",
    "microsoft.databricks/workspaces": "Azure Databricks", "microsoft.datafactory/factories": "Azure Data Factory v2",
    "microsoft.cognitiveservices/accounts": "Cognitive Services", "microsoft.netapp/netappaccounts": "Azure NetApp Files",
}
CHECKED = {name.lower() for name in TYPE_SERVICE.values()}
# services whose resources CostLens's own checks look at (RULES below), by the cost export's names
CHECKS = {"virtual machines", "storage", "virtual network", "azure app service", "load balancer", "application gateway", "nat gateway"}
# Advisor's reservation types -> the service the reservation covers.
RESERVED = {"virtualmachines": "Virtual Machines", "sqldatabases": "SQL Database", "cosmosdb": "Azure Cosmos DB", "rediscache": "Redis Cache",
            "postgresql": "Azure Database for PostgreSQL", "mysql": "Azure Database for MySQL", "appservice": "Azure App Service",
            "blockblob": "Storage", "manageddisk": "Storage", "azurefiles": "Storage", "dataexplorer": "Azure Data Explorer",
            "databricks": "Azure Databricks", "sqldatawarehouse": "Azure Synapse Analytics"}
SAVINGS_PLAN = "Savings plan (compute)"
PAISA = 10_000_000  # nano-units: one paisa or cent, the smallest cost a check reports
OLD_SNAPSHOT_DAYS = 90
# CostLens's own checks for Azure: resources that cost money and do nothing, found in the resource list Azure Resource Graph gives
# every hour (azure_resources.facts) and priced with the resource's own cost in the last 30 days of the cost export. The saving is
# that cost: what stops when the resource goes. A check fires only where the export shows a cost for the resource.
# id: (title, action, confidence, why the confidence, risk, effort, kind of resource)
RULES = {
    "az-disk-unattached": ("Managed disk attached to nothing", "Delete the disk, after a snapshot if its data may be needed", "high",
                           "Azure reports the disk as unattached", "medium", "Low", "Managed disk"),
    "az-ip-unattached": ("Public IP address attached to nothing", "Delete the public IP address", "high",
                         "Azure reports no network card, load balancer or NAT gateway using it", "low", "Low", "Public IP address"),
    "az-vm-stopped": ("Virtual machine stopped but not deallocated", "Deallocate it: Stop in the Azure portal, or az vm deallocate", "high",
                      "A machine stopped from inside the operating system keeps its compute billed until it is deallocated", "low", "Low", "Virtual machine"),
    "az-vm-deallocated-disks": ("Deallocated virtual machine still paying for its disks", "Delete the machine and its disks, or keep a snapshot and delete the disks",
                                "medium", "The machine had no compute cost in 30 days; it may be kept on purpose", "medium", "Medium", "Virtual machine"),
    "az-snapshot-old": (f"Disk snapshot older than {OLD_SNAPSHOT_DAYS} days", "Delete the snapshot if it is no longer needed", "medium",
                        "Old snapshots are often forgotten backups, but some are kept on purpose", "medium", "Low", "Disk snapshot"),
    "az-plan-empty": ("App Service plan with no apps", "Delete the App Service plan", "high", "Azure reports no app on the plan", "low", "Low", "App Service plan"),
    "az-plan-stopped": ("App Service plan whose apps are all stopped", "Delete the plan, or move its apps to a Free plan", "medium",
                        "A plan is billed while its apps are stopped; they may be stopped for a while on purpose", "medium", "Low", "App Service plan"),
    "az-lb-empty": ("Load balancer with no backends", "Delete the load balancer", "high", "Azure reports no backend in any of its pools", "low", "Low", "Load balancer"),
    "az-appgw-empty": ("Application gateway with no backends", "Delete the application gateway", "high", "Azure reports no backend in any of its pools",
                       "low", "Low", "Application gateway"),
    "az-nat-unused": ("NAT gateway with no subnets", "Delete the NAT gateway", "high", "Azure reports no subnet using it", "low", "Low", "NAT gateway"),
}


def section_of(service: str) -> str:
    name = (service or "").lower()
    return next((key for key, pattern in SECTION_RULES if re.search(pattern, name)), "other")


def service_key(service: str) -> str:
    return re.sub(r"[^a-z0-9]+", "_", (service or "").lower()).strip("_")[:40] or "other"


def _units(nanos: int) -> float:
    return float((Decimal(nanos) / Decimal(1_000_000_000)).quantize(Decimal("0.01"), ROUND_HALF_EVEN))


def _amount(text) -> Decimal | None:
    try:
        value = Decimal(str(text))
    except Exception:  # noqa: BLE001
        return None
    return value if value.is_finite() else None


# ------------------------------------------------------------------ reading Advisor's file from the lake
_DOC = {}
DOC_SECONDS = 300


def bucket() -> str | None:
    lake, account = os.environ.get("COSTLENS_LAKE", ""), os.environ.get("COSTLENS_ACCOUNT", "")
    name = f"{lake}-azure-{account}"
    return name if re.fullmatch(r"[a-z0-9][a-z0-9-]{1,40}-azure-\d{12}", name) else None


def load(s3=None) -> tuple[dict | None, str | None]:
    """(Advisor's file, None) or (None, why it is missing). Read again after five minutes."""
    hit = _DOC.get("value")
    if hit is not None and time.monotonic() - hit[0] < DOC_SECONDS:
        return hit[1]
    name = bucket()
    if name is None:
        return None, "Azure Advisor recommendations are not configured here (no lake bucket)."
    try:
        if s3 is None:
            import boto3
            s3 = boto3.client("s3")
        body = s3.get_object(Bucket=name, Key=KEY, ExpectedBucketOwner=os.environ["COSTLENS_ACCOUNT"])["Body"].read()
        found = (json.loads(body), None)
    except Exception as exc:  # noqa: BLE001
        code = (getattr(exc, "response", None) or {}).get("Error", {}).get("Code", type(exc).__name__)
        found = (None, "Azure Advisor has not been read yet. The jobs function reads it every hour." if code in ("NoSuchKey", "404")
                 else f"Azure Advisor recommendations could not be read from the lake ({code}).")
    _DOC["value"] = (time.monotonic(), found)
    return found


# ------------------------------------------------------------------ the report
class Report:
    def __init__(self, backend, advisor: dict | None, why_missing: str | None = None, today: date | None = None,
                 inventory: dict | None = None, inventory_why: str | None = None):
        self.backend, self.advisor, self.why_missing = backend, advisor, why_missing
        self.inventory, self.inventory_why = inventory, inventory_why
        self.today = today or date.fromisoformat(backend.scope.reference_date)
        self.currency = backend.currency
        self.notes = []

    def _run(self, sql, parameters):
        return self.backend._execute("azure", sql, parameters)[0]

    def _scope(self):
        subs = self.backend.scope.accounts
        return ("subscription_id IN (" + ",".join("?" for _ in subs) + ") AND currency = ?", [*map(_literal, subs), _literal(self.currency)])

    def window(self):
        where, params = self._scope()
        rows = self._run(f"SELECT max(substr(day, 1, 10)) AS through FROM {self.backend._table('azure')} WHERE day >= ? AND {where}",
                         [_literal((self.today - timedelta(days=60)).isoformat()), *params])
        through = (rows[0].get("through") if rows else None) or None
        if not through:
            return None
        end = date.fromisoformat(through)
        return {"start": end - timedelta(days=WINDOW_DAYS - 1), "through": end}

    def services(self, window):
        where, params = self._scope()
        n = self.backend._nanos("cost")
        rows = self._run(f"SELECT coalesce(nullif(service, ''), '(no service)') AS service, CAST(SUM({n}) AS VARCHAR) AS n, "
                         f"count(DISTINCT nullif(resource_id, '')) AS resources, count(DISTINCT subscription_id) AS subs "
                         f"FROM {self.backend._table('azure')} WHERE day >= ? AND day < ? AND {where} GROUP BY 1",
                         [_literal(window["start"].isoformat()), _literal((window["through"] + timedelta(days=1)).isoformat()), *params])
        return {r["service"]: {"nanos": int(r["n"] or 0), "resources": int(r["resources"] or 0), "subs": int(r["subs"] or 0)} for r in rows}

    def resource_costs(self, window, ids):
        """30-day cost and main service of each resource Advisor names, read in small batches."""
        where, params = self._scope()
        n, out = self.backend._nanos("cost"), {}
        for i in range(0, len(ids), CHUNK):
            chunk = ids[i:i + CHUNK]
            rows = self._run(f"SELECT lower(resource_id) AS rid, coalesce(nullif(service, ''), '(no service)') AS service, CAST(SUM({n}) AS VARCHAR) AS n "
                             f"FROM {self.backend._table('azure')} WHERE day >= ? AND day < ? AND {where} AND lower(resource_id) IN ("
                             + ",".join("?" for _ in chunk) + ") GROUP BY 1, 2",
                             [_literal(window["start"].isoformat()), _literal((window["through"] + timedelta(days=1)).isoformat()), *params,
                              *map(_literal, chunk)])
            for r in rows:
                seen = out.setdefault(r["rid"], {"nanos": 0, "by_service": {}})
                seen["nanos"] += int(r["n"] or 0)
                seen["by_service"][r["service"]] = seen["by_service"].get(r["service"], 0) + int(r["n"] or 0)
        return {rid: {"nanos": v["nanos"], "service": max(v["by_service"], key=lambda s: (v["by_service"][s], s))} for rid, v in out.items()}

    def _commitment(self, a):
        text = f"{a.get('solution') or ''} {a.get('problem') or ''}".lower()
        if a.get("reserved_type") or a.get("resource_type") == "microsoft.subscriptions/subscriptions" or "reserved instance" in text \
                or "reservation" in text or "savings plan" in text:
            return "savings_plan" if "savings plan" in text else "reservation"
        return None

    def _savings(self, a):
        """(monthly amount in the bill's currency, or None; the note that says where it came from)."""
        monthly, annual = _amount(a.get("savings")), _amount(a.get("annual_savings"))
        code = a.get("currency")
        if monthly is None and annual is not None:
            monthly, basis = annual / 12, f"Azure Advisor's annual estimate, divided by 12 ({annual} {code or ''} a year)."
        elif monthly is not None:
            basis = "Azure Advisor's estimate of the monthly saving."
        else:
            return None, "Azure Advisor gave no saving for this recommendation."
        if not code:
            return None, f"Azure Advisor gave {monthly.quantize(Decimal('0.01'))} without a currency, so it is not counted."
        if code != self.currency:
            return None, f"Azure Advisor estimates {monthly.quantize(Decimal('0.01'))} {code} a month. The bill is in {self.currency}, so it is not counted."
        return float(monthly.quantize(Decimal("0.01"), ROUND_HALF_EVEN)), basis

    def recommendations(self, window, names):
        doc = self.advisor or {}
        mine = set(self.backend.scope.accounts)
        items = [a for a in (doc.get("recommendations") or [])[:MAX_RECS] if a.get("subscription_id") in mine]
        outside = len(doc.get("recommendations") or []) - len(items)
        if outside > 0:
            self.notes.append(f"{outside} Advisor recommendations are for subscriptions without cost in this workspace and are left out.")
        ids = sorted({a["resource_id"].lower() for a in items if a.get("resource_id")})
        costs = self.resource_costs(window, ids) if ids else {}
        recs = []
        for a in items:
            kind = self._commitment(a)
            key = (a.get("resource_id") or "").lower()
            seen = costs.get(key)
            if kind == "savings_plan":
                service = SAVINGS_PLAN
            elif kind:
                service = RESERVED.get((a.get("reserved_type") or "").lower()) or TYPE_SERVICE.get(a.get("resource_type"), "Virtual Machines")
            else:
                service = seen["service"] if seen else TYPE_SERVICE.get(a.get("resource_type")) or "(no service)"
            savings, basis = self._savings(a)
            details = " · ".join(f"{k} = {v}" for k, v in (a.get("details") or {}).items())
            title = a.get("solution") or a.get("problem") or "Azure Advisor recommendation"
            recs.append({
                "id": "advisor-" + a["name"], "service": service_key(service), "section": "compute" if kind == "savings_plan" else section_of(service),
                "kind": "commitment" if kind else "resource", "source_type": "azure_native", "recommendation_source": "Azure Advisor",
                "evidence_source": ["Azure Advisor (cost)"] + (["Azure cost export"] if seen else []),
                "title": title, "action": a.get("solution") or title,
                "logic": " ".join(x for x in [a.get("problem"), f"Advisor rates the impact {a['impact']}." if a.get("impact") else None, details or None] if x),
                "resource_id": a.get("resource_name") or a.get("resource_id"), "resource_arn": a.get("resource_id"), "resource_key": key,
                "resource_type": a.get("resource_type"), "account_id": a["subscription_id"], "account": names.get(a["subscription_id"], a["subscription_id"]),
                "region": a.get("region") or "", "current": a.get("current"), "recommended": a.get("target") or ("Term " + a["term"] if a.get("term") else None),
                "current_monthly_cost_usd": _units(seen["nanos"]) if seen else None, "monthly_savings_usd": savings, "savings_note": basis,
                "impact": a.get("impact"), "confidence": None, "risk": None, "effort": None, "component": None,
                "learn_more": a.get("link"), "type_id": a.get("type_id"), "last_evaluated": a.get("updated"),
                "counted": False, "overlaps": []})
        return recs

    def checks(self, window, names):
        """CostLens's own checks (RULES) on the resource list, each with the resource's cost in the window."""
        doc = self.inventory
        if doc is None:
            if self.inventory_why:
                self.notes.append(self.inventory_why + " CostLens's own Azure checks wait for it.")
            return []
        mine = {a.lower() for a in self.backend.scope.accounts}
        items = [r for r in doc.get("resources") or [] if r.get("subscription") in mine]
        by_id = {r["id"]: r for r in items}
        sites = {}
        for r in items:
            if r["type"] == "microsoft.web/sites":
                for ref in r.get("refs") or []:
                    sites.setdefault(ref, []).append(r)
        oldest = (self.today - timedelta(days=OLD_SNAPSHOT_DAYS)).isoformat()
        found = []  # (rule, resource, ids whose cost is the saving, what Azure reports)
        for r in items:
            f, kind = r.get("facts") or {}, r["type"]
            if kind == "microsoft.compute/disks" and f.get("state") == "Unattached":
                found.append(("az-disk-unattached", r, [r["id"]], f"Disk state {f['state']}" + (f", {f['size_gb']} GB" if f.get("size_gb") else "") + (f", {f['sku']}" if f.get("sku") else "") + "."))
            elif kind == "microsoft.network/publicipaddresses" and f.get("attached") is False:
                found.append(("az-ip-unattached", r, [r["id"]], "No network card, load balancer or NAT gateway uses this address."))
            elif kind == "microsoft.compute/virtualmachines" and f.get("power") == "stopped":
                found.append(("az-vm-stopped", r, [r["id"]], "Power state stopped (not deallocated)."))
            elif kind == "microsoft.compute/virtualmachines" and f.get("power") == "deallocated":
                disks = [x for x in r.get("refs") or [] if (by_id.get(x) or {}).get("type") == "microsoft.compute/disks"]
                if disks:
                    found.append(("az-vm-deallocated-disks", r, disks, f"Power state deallocated; {len(disks)} disk{'s' if len(disks) != 1 else ''} still billed."))
            elif kind == "microsoft.compute/snapshots" and f.get("created") and f["created"] < oldest:
                found.append(("az-snapshot-old", r, [r["id"]], f"Created on {f['created']}."))
            elif kind == "microsoft.web/serverfarms" and f.get("sites") == 0 and not sites.get(r["id"]):
                found.append(("az-plan-empty", r, [r["id"]], "Azure reports 0 apps on this plan" + (f" ({f['sku']})" if f.get("sku") else "") + "."))
            elif kind == "microsoft.web/serverfarms" and sites.get(r["id"]) and all((x.get("facts") or {}).get("state") == "Stopped" for x in sites[r["id"]]):
                apps = sites[r["id"]]
                found.append(("az-plan-stopped", r, [r["id"]], f"{len(apps)} app{'s' if len(apps) != 1 else ''} on the plan, all stopped: " + ", ".join(x["name"] for x in apps[:5]) + "."))
            elif kind == "microsoft.network/loadbalancers" and f.get("backends") == 0:
                found.append(("az-lb-empty", r, [r["id"]], "No backend in any pool."))
            elif kind == "microsoft.network/applicationgateways" and f.get("backends") == 0:
                found.append(("az-appgw-empty", r, [r["id"]], "No backend in any pool."))
            elif kind == "microsoft.network/natgateways" and f.get("subnets") == 0:
                found.append(("az-nat-unused", r, [r["id"]], "No subnet uses it."))
        costs = self.resource_costs(window, sorted({i for _, r, ids, _ in found for i in [*ids, r["id"]]})) if found else {}
        through, read = window["through"].isoformat(), (doc.get("read_at") or "")[:10]
        recs = []
        for rule, r, ids, seen in found:
            if rule == "az-vm-deallocated-disks" and (costs.get(r["id"]) or {}).get("nanos", 0) >= PAISA:
                continue  # it ran in the window, so it may be stopped only for now
            nanos = sum((costs.get(i) or {}).get("nanos", 0) for i in ids)
            if nanos < PAISA:
                continue  # nothing billed for it in 30 days: no saving to claim
            title, action, confidence, why, risk, effort, kind = RULES[rule]
            service = max(((costs[i]["service"], costs[i]["nanos"]) for i in ids if i in costs), key=lambda x: (x[1], x[0]))[0]
            recs.append({
                "id": f"azrule-{rule}-{hashlib.sha256(r['id'].encode()).hexdigest()[:16]}", "service": service_key(service), "section": section_of(service),
                "kind": "resource", "source_type": "costlens_rule", "rule_id": rule, "recommendation_source": f"CostLens rule {rule}",
                "evidence_source": ["Azure Resource Graph", "Azure cost export"], "title": title, "action": action,
                "logic": f"{seen} Azure Resource Graph, read on {read}. Its cost in the 30 days to {through} is the saving.",
                "resource_id": r["name"], "resource_arn": r["id"], "resource_key": r["id"], "resource_type": kind,
                "account_id": r["subscription"], "account": names.get(r["subscription"], r["subscription"]), "region": r.get("location") or "",
                "current": None, "recommended": None, "current_monthly_cost_usd": _units(nanos), "monthly_savings_usd": _units(nanos),
                "savings_note": "The resource's cost in the last 30 days of the Azure cost export" + (", disks included" if len(ids) > 1 or ids != [r["id"]] else "") + ".",
                "impact": None, "confidence": confidence, "confidence_reason": why, "risk": risk, "effort": effort, "component": None,
                "learn_more": None, "type_id": None, "last_evaluated": read or through, "counted": False, "overlaps": []})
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
        if self.backend.other_currencies:
            self.notes.append("Lines billed in " + ", ".join(self.backend.other_currencies) + f" are left out; amounts are in {self.currency}.")
        window = self.window()
        if window is None:
            return {"state": "no_data", "reason": "No Azure cost in the last 60 days."}
        names = dict(self.backend.scope.account_names or {})
        services = self.services(window)
        if self.advisor is None:
            self.notes.append(self.why_missing or "Azure Advisor has not been read yet.")
        else:
            self.notes.extend(self.advisor.get("errors") or [])
            read = (self.advisor.get("read_at") or "")[:10]
            if read and read < (self.today - timedelta(days=2)).isoformat():
                self.notes.append(f"Azure Advisor was last read on {read}.")
        recs = self.count(self.recommendations(window, names) + self.checks(window, names))
        ruled = {r["service"] for r in recs if r["source_type"] == "costlens_rule"}
        rows = {}
        for name, s in services.items():
            if s["nanos"] < 10_000_000 and not any(r["service"] == service_key(name) for r in recs):
                continue  # less than one paisa or cent, as on the AWS page
            rows[service_key(name)] = {"key": service_key(name), "label": name, "section": section_of(name), "monthly_cost_usd": _units(s["nanos"]),
                                       "resources_total": s["resources"], "accounts": s["subs"], "has_logic": name.lower() in CHECKED or name.lower() in CHECKS,
                                       "checked_by": [w for w, on in (("Azure Advisor", name.lower() in CHECKED), ("CostLens", name.lower() in CHECKS)) if on]}
        for r in recs:
            if r["service"] not in rows:
                label = SAVINGS_PLAN if r["service"] == service_key(SAVINGS_PLAN) else next((n for n in services if service_key(n) == r["service"]), None) \
                    or next((n for n in [*TYPE_SERVICE.values(), *RESERVED.values()] if service_key(n) == r["service"]), r["service"])
                rows[r["service"]] = {"key": r["service"], "label": label, "section": r["section"], "monthly_cost_usd": None,
                                      "resources_total": 0, "accounts": 0, "has_logic": True, "checked_by": ["Azure Advisor"]}
        out = []
        for key, row in rows.items():
            items = [r for r in recs if r["service"] == key]
            out.append({**row, "resources_evaluated": None, "coverage_pct": None, "recommendation_count": len(items),
                        "potential_monthly_savings_usd": round(sum(r["monthly_savings_usd"] for r in items if r["counted"]), 2),
                        "last_evaluated": max([r["last_evaluated"] for r in items if r.get("last_evaluated")] or [None]),
                        "catalogue_rules": 0, "rules_evaluated": 0})
        out.sort(key=lambda r: (-(r["monthly_cost_usd"] or 0), r["key"]))
        tabs = [{"key": r["key"], "label": r["label"], "recommendation_count": r["recommendation_count"]} for r in out
                if r["monthly_cost_usd"] or r["recommendation_count"]]
        commitments = [r for r in recs if r["kind"] == "commitment"]
        plans = [r["monthly_savings_usd"] for r in commitments if r["service"] == service_key(SAVINGS_PLAN) and r["monthly_savings_usd"]]
        reservations = [r["monthly_savings_usd"] for r in commitments if r["service"] != service_key(SAVINGS_PLAN) and r["monthly_savings_usd"]]
        commitment_total = {"best_single_savings_plan_usd": round(max(plans), 2) if plans else 0.0, "reservations_usd": round(sum(reservations), 2)} \
            if plans or reservations else None
        read_at = (self.advisor or {}).get("read_at")
        return {
            "state": "ok", "version": 2, "cloud": "azure", "currency": self.currency, "generated": self.today.isoformat(),
            "window": {"start": window["start"].isoformat(), "end": window["through"].isoformat()},
            "services": out, "tabs": tabs, "recommendations": recs,
            "totals": {"potential_monthly_savings_usd": round(sum(r["potential_monthly_savings_usd"] for r in out), 2),
                       "recommendation_count": len(recs), "azure_advisor": sum(1 for r in recs if r["source_type"] == "azure_native"), "aws_native": 0,
                       "costlens_rules": sum(1 for r in recs if r["source_type"] == "costlens_rule"),
                       "monthly_cost_usd": round(sum(r["monthly_cost_usd"] or 0 for r in out), 2), "commitments": commitment_total},
            "commitments": {"azure_advisor": commitments},
            "hub_commitment_options": {"count": 0, "snapshot_date": None, "note": "Azure Advisor's reservation and savings plan recommendations are listed with the services they cover."},
            "sources": {"cost_export_through": window["through"].isoformat(), "azure_advisor": read_at[:10] if read_at else None,
                        "azure_resources": ((self.inventory or {}).get("read_at") or "")[:10] or None},
            "catalogue": {"rules": len(RULES), "implemented": sorted(RULES), "source": {"type": "code"}, "digest": "", "by_service": {}},
            "checks": [{"id": k, "title": v[0], "action": v[1], "resource": v[6]} for k, v in RULES.items()],
            "notes": list(dict.fromkeys(self.notes)),
            "method": {"Source": "Azure Advisor's cost recommendations, as Azure reports them, read every hour by the CostLens jobs function.",
                       "CostLens checks": "Resources that cost money and do nothing (unattached disks and addresses, stopped machines, empty plans and "
                                          "load balancers, old snapshots), found in the resource list Azure Resource Graph gives every hour.",
                       "Cost": f"The Azure cost export (actual cost) for the 30 days to {window['through'].isoformat()}, in {self.currency}.",
                       "Savings": "Advisor's monthly estimate, or for a CostLens check the resource's own cost in the 30 days. Each resource counts once (largest estimate). Reservations and savings plans are shown "
                                  "but never added to the total. An estimate in a currency other than the bill's is shown but not counted.",
                       "Changes": "Read-only. CostLens changes nothing in Azure."}}


_REPORT, _LOCK = {}, threading.Lock()


def report(backend) -> dict:
    """The Azure Optimize report, rebuilt when Advisor's file or the day changes (at most every five minutes)."""
    from .azure_topology import load as load_resources
    advisor, why = load()
    inventory, inventory_why = load_resources()
    key = (backend.scope.accounts, backend.scope.reference_date, backend.currency, (advisor or {}).get("read_at"), why,
           (inventory or {}).get("read_at"), inventory_why)
    with _LOCK:
        if _REPORT.get("key") == key:
            return _REPORT["value"]
    made = Report(backend, advisor, why, inventory=inventory, inventory_why=inventory_why).build()
    if made.get("state") == "ok":
        with _LOCK:
            _REPORT.update(key=key, value=made)
    return made

