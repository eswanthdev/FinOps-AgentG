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

NIGHTS = Decimal(108) / Decimal(168)  # off 20:00 to 08:00 on working days and all weekend, as decisions.NIGHTS

from .athena import _literal

KEY = "azure/advisor/recommendations.json"
WINDOW_DAYS = 30
CHUNK = 100
MAX_RECS = 2000

# Kinds of Azure service (the cost export's service names), first match wins. Anything else is "other".
SECTION_RULES = [
    ("ai", r"openai|cognitive|foundry|machine learning|ai services|ai search|cognitive search|bot service|health bot|copilot studio|applied ai|"
           r"document intelligence|form recognizer|content understanding|content safety|content moderator|video indexer|computer vision|custom vision|"
           r"speech|translator|language understanding|immersive reader|anomaly detector|metrics advisor|personalizer"),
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
CHECKS = {"virtual machines", "storage", "virtual network", "azure app service", "load balancer", "application gateway", "nat gateway", "sql database",
          "sql managed instance", "azure cosmos db", "log analytics", "container registry"}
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
    # from the customer's Azure optimization sheet, where the resource list and the bill are enough (no metrics)
    "az-vm-hybrid-benefit": ("Windows virtual machine without Azure Hybrid Benefit", "Apply Azure Hybrid Benefit if you hold Windows Server licences with Software Assurance",
                             "medium", "It saves only with licences you hold; count them against the machines first", "low", "Low", "Virtual machine"),
    "az-vm-nonprod-hours": ("Non-production virtual machine running all week", "Shut it down outside working hours (auto-shutdown or a schedule), or move it to Spot",
                            "medium", "Read from the environment tag; check nobody uses it at night", "low", "Low", "Virtual machine"),
    "az-storage-grs-nonprod": ("Geo-redundant storage for non-production data", "Change the redundancy to LRS or ZRS", "medium",
                               "Read from the environment tag; check a second region is not needed", "medium", "Low", "Storage account"),
    "az-storage-no-lifecycle": ("Storage account without a lifecycle policy", "Add a lifecycle policy that moves blobs to Cool, Cold or Archive and deletes old ones",
                                "medium", "Azure reports no lifecycle management rule", "low", "Low", "Storage account"),
    "az-sql-serverless-nonprod": ("Non-production SQL database on provisioned compute", "Move it to serverless with auto-pause", "medium",
                                  "Read from the environment tag; serverless suits databases idle for long periods", "low", "Low", "SQL database"),
    "az-sql-hybrid-benefit": ("SQL with the licence included", "Apply Azure Hybrid Benefit if you hold SQL Server licences with Software Assurance", "medium",
                              "It saves only with licences you hold", "low", "Low", "SQL database"),
    "az-sql-backup-local-nonprod": ("Geo-redundant backups for a non-production database", "Change backup storage redundancy to locally redundant", "medium",
                                    "Read from the environment tag", "low", "Low", "SQL database"),
    "az-sql-elastic-pool": ("Several single databases on one server", "Consider an elastic pool for databases busy at different times", "low",
                            "A pool saves only when the databases' peaks do not overlap; check their use first", "medium", "Medium", "SQL server"),
    "az-sqlmi-stop-nonprod": ("Non-production managed instance running all week", "Stop it outside working hours with a start and stop schedule", "medium",
                              "Read from the environment tag; General Purpose instances can be stopped", "low", "Low", "SQL managed instance"),
    "az-cosmos-regions-nonprod": ("Non-production Cosmos DB in several regions", "Remove the extra regions", "medium",
                                  "Read from the environment tag; check nobody reads it from another region", "medium", "Low", "Cosmos DB account"),
    "az-la-retention": ("Log Analytics data kept past the included 31 days", "Lower the retention, or move old data to the long-term (archive) tier", "medium",
                        "Longer retention may be needed for audits; check first", "medium", "Low", "Log Analytics workspace"),
    "az-la-no-cap-nonprod": ("Non-production workspace without a daily cap", "Set a daily ingestion cap", "medium", "Read from the environment tag", "low", "Low",
                             "Log Analytics workspace"),
    "az-la-commitment-tier": ("Log Analytics ingestion large enough for a commitment tier", "Move the workspace to a commitment tier", "high",
                              "Its own ingestion in the bill passes 100 GB a day", "low", "Low", "Log Analytics workspace"),
}
RULES.update({
    # from the sheet, where Azure Monitor's figures decide (the hourly read keeps 30 days of them)
    "az-plan-underused": ("App Service plan larger than its load", "Move the plan to the next smaller size of its tier", "medium",
                          "Read from 30 days of processor and memory; check the busiest hours of the week first", "medium", "Low", "App Service plan"),
    "az-plan-scale-in": ("App Service plan with more instances than its load needs", "Remove one instance, or add autoscale rules", "medium",
                         "Read from 30 days of processor; autoscale keeps the busiest hours covered", "low", "Low", "App Service plan"),
    "az-vm-underused": ("Virtual machine almost idle", "Shut it down, or move it to a smaller size", "medium",
                        "Read from 30 days of processor; programs inside may need it at times the figures do not show", "medium", "Medium", "Virtual machine"),
    "az-registry-unused": ("Container registry nobody pulls from", "Delete the registry, after exporting any images you need", "high",
                           "Azure Monitor counted no image pulls or pushes", "medium", "Low", "Container registry"),
    "az-sql-underused": ("SQL database almost idle", "Scale it down, or move it to serverless", "medium",
                         "Read from 30 days of processor", "low", "Low", "SQL database"),
    "az-cosmos-ru-low": ("Cosmos DB throughput far above its use", "Lower the provisioned throughput, or switch to autoscale", "medium",
                         "Read from 30 days of normalized RU use", "low", "Low", "Cosmos DB account"),
})
MEASURED_DAYS = 14  # a figure counts only when Azure Monitor has at least this many days of it
# sizes that have a smaller size in the same tier, which is priced at half (P2v3 -> P1v3 -> P0v3, B3 -> B2 -> B1, and so on)
SMALLER = re.compile(r"^(B[23]|S[23]|P[23]|P[23]v2|P[1-3]v3|P[2-5]mv3|I[2-6]v2|I[2-5]mv2)$", re.I)
_DOCS = "https://learn.microsoft.com/en-us/azure/"
LEARN = {
    "az-disk-unattached": _DOCS + "virtual-machines/disks-find-unattached-portal", "az-vm-stopped": _DOCS + "virtual-machines/states-billing",
    "az-vm-deallocated-disks": _DOCS + "virtual-machines/states-billing", "az-plan-empty": _DOCS + "app-service/overview-hosting-plans",
    "az-plan-stopped": _DOCS + "app-service/overview-hosting-plans", "az-vm-hybrid-benefit": _DOCS + "virtual-machines/windows/hybrid-use-benefit-licensing",
    "az-vm-nonprod-hours": _DOCS + "virtual-machines/auto-shutdown-vm", "az-storage-grs-nonprod": _DOCS + "storage/common/storage-redundancy",
    "az-storage-no-lifecycle": _DOCS + "storage/blobs/lifecycle-management-overview", "az-sql-serverless-nonprod": _DOCS + "azure-sql/database/serverless-tier-overview",
    "az-sql-hybrid-benefit": _DOCS + "azure-sql/azure-hybrid-benefit", "az-sql-backup-local-nonprod": _DOCS + "azure-sql/database/automated-backups-overview",
    "az-sql-elastic-pool": _DOCS + "azure-sql/database/elastic-pool-overview", "az-sqlmi-stop-nonprod": _DOCS + "azure-sql/managed-instance/instance-stop-start-how-to",
    "az-cosmos-regions-nonprod": _DOCS + "cosmos-db/optimize-cost-regions", "az-la-retention": _DOCS + "azure-monitor/logs/data-retention-configure",
    "az-la-no-cap-nonprod": _DOCS + "azure-monitor/logs/daily-cap", "az-la-commitment-tier": _DOCS + "azure-monitor/logs/cost-logs",
    "az-plan-underused": _DOCS + "app-service/manage-scale-up", "az-plan-scale-in": _DOCS + "app-service/manage-automatic-scaling",
    "az-vm-underused": _DOCS + "advisor/advisor-cost-recommendations", "az-registry-unused": _DOCS + "container-registry/container-registry-skus",
    "az-sql-underused": _DOCS + "azure-sql/database/serverless-tier-overview", "az-cosmos-ru-low": _DOCS + "cosmos-db/optimize-cost-throughput",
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

    def meters(self, window, ids):
        """For each resource: the cost of its data stored, its log retention and its log ingestion, and the GB ingested, in the window."""
        where, params = self._scope()
        n, out = self.backend._nanos("cost"), {}
        q = "CAST(coalesce(nullif(quantity, ''), '0') AS DECIMAL(28,10))"
        for i in range(0, len(ids), CHUNK):
            chunk = ids[i:i + CHUNK]
            rows = self._run(f"SELECT lower(resource_id) AS rid, "
                             f"CAST(SUM(CASE WHEN lower(meter) LIKE '%data stored%' THEN {n} ELSE 0 END) AS VARCHAR) AS stored, "
                             f"CAST(SUM(CASE WHEN lower(meter) LIKE '%retention%' THEN {n} ELSE 0 END) AS VARCHAR) AS retention, "
                             f"CAST(SUM(CASE WHEN lower(meter) LIKE '%data ingestion%' THEN {n} ELSE 0 END) AS VARCHAR) AS ingest, "
                             f"CAST(SUM(CASE WHEN lower(meter) LIKE '%data ingestion%' THEN {q} ELSE 0 END) AS VARCHAR) AS ingest_gb "
                             f"FROM {self.backend._table('azure')} WHERE day >= ? AND day < ? AND {where} AND lower(resource_id) IN ("
                             + ",".join("?" for _ in chunk) + ") GROUP BY 1",
                             [_literal(window["start"].isoformat()), _literal((window["through"] + timedelta(days=1)).isoformat()), *params,
                              *map(_literal, chunk)])
            for r in rows:
                out[r["rid"]] = {"stored": int(Decimal(r["stored"] or 0)), "retention": int(Decimal(r["retention"] or 0)),
                                 "ingest": int(Decimal(r["ingest"] or 0)), "ingest_gb": Decimal(r["ingest_gb"] or 0)}
        return out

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
        sites, databases = {}, {}
        for r in items:
            if r["type"] == "microsoft.web/sites":
                for ref in r.get("refs") or []:
                    sites.setdefault(ref, []).append(r)
            if r["type"] == "microsoft.sql/servers/databases":
                databases.setdefault(r["id"].split("/databases/")[0], []).append(r)
        oldest = (self.today - timedelta(days=OLD_SNAPSHOT_DAYS)).isoformat()
        # (rule, resource, ids whose cost is counted, what Azure reports, how the saving is worked out)
        # saving: "all" (the cost goes), ("share", fraction, why), ("meter", name, fraction, why), or None (not estimated, with why)
        found = []
        add = lambda rule, r, seen, saving="all", ids=None: found.append((rule, r, ids or [r["id"]], seen, saving))  # noqa: E731
        for r in items:
            f, kind = r.get("facts") or {}, r["type"]
            nonprod = f.get("env") == "nonprod"
            if kind == "microsoft.compute/disks" and f.get("state") == "Unattached":
                add("az-disk-unattached", r, f"Disk state {f['state']}" + (f", {f['size_gb']} GB" if f.get("size_gb") else "") + (f", {f['sku']}" if f.get("sku") else "") + ".")
            elif kind == "microsoft.network/publicipaddresses" and f.get("attached") is False:
                add("az-ip-unattached", r, "No network card, load balancer or NAT gateway uses this address.")
            elif kind == "microsoft.compute/virtualmachines":
                if f.get("power") == "stopped":
                    add("az-vm-stopped", r, "Power state stopped (not deallocated).")
                elif f.get("power") == "deallocated":
                    disks = [x for x in r.get("refs") or [] if (by_id.get(x) or {}).get("type") == "microsoft.compute/disks"]
                    if disks:
                        add("az-vm-deallocated-disks", r, f"Power state deallocated; {len(disks)} disk{'s' if len(disks) != 1 else ''} still billed.", ids=disks)
                if f.get("power") == "running" and f.get("os") == "Windows" and f.get("license") not in ("Windows_Server", "Windows_Client"):
                    add("az-vm-hybrid-benefit", r, f"Windows machine{' (' + f['size'] + ')' if f.get('size') else ''} billed with the Windows licence.",
                        saving=(None, "Not estimated: the licence share depends on the size, and Hybrid Benefit applies only to licences you hold."))
                if f.get("power") == "running" and nonprod and not f.get("spot"):
                    add("az-vm-nonprod-hours", r, "Tagged as a non-production machine and running all week.",
                        saving=("share", NIGHTS, f"{int(NIGHTS * 100)}% of its cost: off 20:00 to 08:00 on working days and all weekend. Disks are still billed."))
            elif kind == "microsoft.compute/snapshots" and f.get("created") and f["created"] < oldest:
                add("az-snapshot-old", r, f"Created on {f['created']}.")
            elif kind == "microsoft.web/serverfarms" and f.get("sites") == 0 and not sites.get(r["id"]):
                add("az-plan-empty", r, "Azure reports 0 apps on this plan" + (f" ({f['sku']})" if f.get("sku") else "") + ".")
            elif kind == "microsoft.web/serverfarms" and sites.get(r["id"]) and all((x.get("facts") or {}).get("state") == "Stopped" for x in sites[r["id"]]):
                apps = sites[r["id"]]
                add("az-plan-stopped", r, f"{len(apps)} app{'s' if len(apps) != 1 else ''} on the plan, all stopped: " + ", ".join(x["name"] for x in apps[:5]) + ".")
            elif kind == "microsoft.network/loadbalancers" and f.get("backends") == 0:
                add("az-lb-empty", r, "No backend in any pool.")
            elif kind == "microsoft.network/applicationgateways" and f.get("backends") == 0:
                add("az-appgw-empty", r, "No backend in any pool.")
            elif kind == "microsoft.network/natgateways" and f.get("subnets") == 0:
                add("az-nat-unused", r, "No subnet uses it.")
            elif kind == "microsoft.storage/storageaccounts":
                if nonprod and re.search(r"GRS|GZRS", f.get("sku") or ""):
                    add("az-storage-grs-nonprod", r, f"Tagged as non-production, with {f['sku']} redundancy.",
                        saving=("meter", "stored", Decimal("0.5"), "Half of its data stored cost: locally redundant storage is priced about half of geo-redundant."))
                if f.get("lifecycle") is False and f.get("kind") in ("StorageV2", "BlobStorage"):
                    add("az-storage-no-lifecycle", r, "No lifecycle management policy" + (f"; default access tier {f['tier']}" if f.get("tier") else "") + ".",
                        saving=(None, "Not estimated: it depends on how often the data is read. The data stored cost is shown as the cost."), ids=None)
            elif kind == "microsoft.sql/servers/databases":
                if nonprod and f.get("vcore") and not f.get("serverless") and not f.get("pool"):
                    add("az-sql-serverless-nonprod", r, f"Tagged as non-production, provisioned {f.get('sku') or 'vCore'}.",
                        saving=(None, "Not estimated: serverless bills by use and pauses when idle, so the saving depends on how much it is used."))
                if f.get("vcore") and not f.get("serverless") and f.get("license") == "LicenseIncluded":
                    add("az-sql-hybrid-benefit", r, "vCore database with the SQL Server licence included.",
                        saving=(None, "Not estimated: Hybrid Benefit applies only to SQL Server licences with Software Assurance that you hold."))
                if nonprod and f.get("backup") in ("Geo", "GeoZone"):
                    add("az-sql-backup-local-nonprod", r, f"Tagged as non-production, with {f['backup']} backup storage.",
                        saving=(None, "Not estimated: backup storage is billed by size."))
            elif kind == "microsoft.sql/managedinstances":
                if nonprod and f.get("tier") == "GeneralPurpose":
                    add("az-sqlmi-stop-nonprod", r, "Tagged as non-production, on General Purpose, which can be stopped.",
                        saving=("share", NIGHTS, f"{int(NIGHTS * 100)}% of its cost: stopped 20:00 to 08:00 on working days and all weekend. Storage is still billed."))
                if f.get("license") == "LicenseIncluded":
                    add("az-sql-hybrid-benefit", r, "Managed instance with the SQL Server licence included.",
                        saving=(None, "Not estimated: Hybrid Benefit applies only to SQL Server licences with Software Assurance that you hold."))
            elif kind == "microsoft.documentdb/databaseaccounts" and nonprod and (f.get("regions") or 0) > 1:
                n = f["regions"]
                add("az-cosmos-regions-nonprod", r, f"Tagged as non-production, in {n} regions.",
                    saving=("share", Decimal(n - 1) / Decimal(n), f"{n - 1} of {n} parts of its cost: each region is billed for the same throughput and storage."))
            elif kind == "microsoft.operationalinsights/workspaces":
                if (f.get("retention") or 0) > 31:
                    add("az-la-retention", r, f"Data kept {f['retention']} days; the first 31 days are included in the price.",
                        saving=("meter", "retention", Decimal(1), "Its data retention cost in the 30 days."))
                if nonprod and f.get("cap") is None:
                    add("az-la-no-cap-nonprod", r, "Tagged as non-production, with no daily ingestion cap.",
                        saving=(None, "Not estimated: a cap stops runaway ingestion; it saves only when ingestion would pass it."))
                if f.get("sku") == "PerGB2018":
                    add("az-la-commitment-tier", r, "Pay-as-you-go ingestion.", saving=("tier", None, None, ""))
        # what Azure Monitor measured: only figures with at least MEASURED_DAYS days count
        from . import azure_load as load
        for r in items:
            f, kind = r.get("facts") or {}, r["type"]
            cpu = lambda name: (load.average(r, name), load.busiest(r, name)) if load.measured(r, name) >= MEASURED_DAYS else (None, None)  # noqa: E731
            if kind == "microsoft.web/serverfarms":
                running = [x for x in sites.get(r["id"], []) if (x.get("facts") or {}).get("state") == "Running"]
                avg, top = cpu("CpuPercentage")
                memory = load.average(r, "MemoryPercentage") if load.measured(r, "MemoryPercentage") >= MEASURED_DAYS else None
                if running and avg is not None and avg < 10 and top < 40 and (memory is None or memory < 50) and SMALLER.match(f.get("sku") or ""):
                    add("az-plan-underused", r, f"{f['sku']} plan: processor {avg:.1f}% on average and {top:.1f}% at the busiest minute"
                        + (f", memory {memory:.1f}% on average" if memory is not None else "") + " over 30 days.",
                        saving=("share", Decimal("0.5"), "Half of its cost: the next smaller size of a tier is priced at half."))
                elif running and avg is not None and (f.get("workers") or 1) > 1 and avg < 20 and top < 60:
                    n = f["workers"]
                    add("az-plan-scale-in", r, f"{n} instances; processor {avg:.1f}% on average and {top:.1f}% at the busiest minute over 30 days.",
                        saving=("share", Decimal(1) / Decimal(n), f"One of its {n} instances."))
            elif kind == "microsoft.compute/virtualmachines" and f.get("power") == "running":
                avg, top = cpu("Percentage CPU")
                if avg is not None and avg < 5 and top < 20:
                    add("az-vm-underused", r, f"Processor {avg:.1f}% on average and {top:.1f}% at the busiest minute over 30 days.",
                        saving=("share", Decimal("0.5"), "Half of its cost: the next smaller size of a series is priced at half. Shutting it down saves all of it."))
            elif kind == "microsoft.containerregistry/registries":
                pulls, pushes = load.total(r, "TotalPullCount"), load.total(r, "TotalPushCount")
                if load.measured(r, "TotalPullCount") >= MEASURED_DAYS and pulls == 0 and (pushes or 0) == 0:
                    add("az-registry-unused", r, f"No image pulled or pushed on any of {load.measured(r, 'TotalPullCount')} days measured.")
            elif kind == "microsoft.sql/servers/databases" and f.get("vcore") and not f.get("serverless"):
                avg, top = cpu("cpu_percent")
                if avg is not None and avg < 5 and top < 20:
                    add("az-sql-underused", r, f"Processor {avg:.1f}% on average and {top:.1f}% at the busiest minute over 30 days.",
                        saving=("share", Decimal("0.5"), "Half of its cost: half the vCores are priced at half."))
            elif kind == "microsoft.documentdb/databaseaccounts" and not f.get("serverless"):
                avg, top = cpu("NormalizedRUConsumption")
                if top is not None and top < 30:
                    add("az-cosmos-ru-low", r, f"Normalized RU use {avg:.1f}% on average and {top:.1f}% at the busiest minute over 30 days.",
                        saving=(None, f"Not estimated: the busiest minute used {top:.1f}% of the throughput; how far to lower it depends on growth."))
        # an elastic pool for servers with three or more single databases, provisioned (not serverless)
        for server, dbs in databases.items():
            single = [d for d in dbs if not (d.get("facts") or {}).get("pool") and not (d.get("facts") or {}).get("serverless")]
            if len(single) >= 3:
                owner = by_id.get(server) or {**single[0], "id": server, "name": server.rsplit("/", 1)[-1], "type": "microsoft.sql/servers"}
                add("az-sql-elastic-pool", owner, f"{len(single)} single databases on this server: " + ", ".join(d["name"] for d in single[:5]) + ".",
                    saving=(None, "Not estimated: a pool saves when the databases are busy at different times."), ids=[d["id"] for d in single])
        if not found:
            return []
        wanted = sorted({i for _, r, ids, _, _ in found for i in [*ids, r["id"]]})
        costs = self.resource_costs(window, wanted)
        metered = self.meters(window, sorted({r["id"] for _, r, _, _, s in found if isinstance(s, tuple) and s[0] in ("meter", "tier")} |
                                             {r["id"] for rule, r, *_ in found if rule == "az-storage-no-lifecycle"}))
        through, read = window["through"].isoformat(), (doc.get("read_at") or "")[:10]
        recs = []
        for rule, r, ids, seen, saving in found:
            if rule == "az-vm-deallocated-disks" and (costs.get(r["id"]) or {}).get("nanos", 0) >= PAISA:
                continue  # it ran in the window, so it may be stopped only for now
            nanos = sum((costs.get(i) or {}).get("nanos", 0) for i in ids)
            if nanos < PAISA:
                continue  # nothing billed for it in 30 days: nothing to claim
            m = metered.get(r["id"]) or {}
            cost_shown = m.get("stored") if rule == "az-storage-no-lifecycle" and m.get("stored") else nanos
            if saving == "all":
                save, note = nanos, "The resource's cost in the last 30 days of the Azure cost export" + (", disks included" if ids != [r["id"]] else "") + "."
            elif saving[0] == "share":
                save, note = int((Decimal(nanos) * saving[1]).quantize(Decimal(1), ROUND_HALF_EVEN)), saving[2]
            elif saving[0] == "meter":
                part = m.get(saving[1], 0)
                if part < PAISA:
                    continue  # the part this check is about costs nothing here
                save, note = int((Decimal(part) * saving[2]).quantize(Decimal(1), ROUND_HALF_EVEN)), saving[3]
            elif saving[0] == "tier":
                per_day = (m.get("ingest_gb") or Decimal(0)) / WINDOW_DAYS
                if per_day < 100:
                    continue  # commitment tiers start at 100 GB a day
                seen = f"Pay-as-you-go ingestion of about {per_day.quantize(Decimal(1))} GB a day; commitment tiers start at 100 GB a day."
                save, note = None, "Not estimated here: commitment tiers save up to 30% on Analytics Logs ingestion. The workspace's Usage and estimated costs page shows each tier."
            else:
                save, note = None, saving[1]
            title, action, confidence, why, risk, effort, kind = RULES[rule]
            service = max(((costs[i]["service"], costs[i]["nanos"]) for i in ids if i in costs), key=lambda x: (x[1], x[0]))[0]
            recs.append({
                "id": f"azrule-{rule}-{hashlib.sha256(r['id'].encode()).hexdigest()[:16]}", "service": service_key(service), "section": section_of(service),
                "kind": "resource", "source_type": "costlens_rule", "rule_id": rule, "recommendation_source": f"CostLens rule {rule}",
                "evidence_source": ["Azure Resource Graph", "Azure cost export"], "title": title, "action": action,
                "logic": f"{seen} Azure Resource Graph, read on {read}. Cost from the 30 days to {through}.",
                "resource_id": r["name"], "resource_arn": r["id"], "resource_key": r["id"], "resource_type": kind,
                "account_id": r["subscription"], "account": names.get(r["subscription"], r["subscription"]), "region": r.get("location") or "",
                "current": None, "recommended": None, "current_monthly_cost_usd": _units(cost_shown),
                "monthly_savings_usd": None if save is None else _units(save), "savings_note": note,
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
                                          "load balancers, old snapshots), and settings that cost more than needed (Windows and SQL licences, "
                                          "non-production machines running all week, geo-redundant non-production storage and backups, missing "
                                          "lifecycle policies, Log Analytics retention and tiers), found in the resource list Azure Resource Graph gives every hour.",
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

