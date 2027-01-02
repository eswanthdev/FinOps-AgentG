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

from .. import rules_store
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
# CostLens's own checks for Azure: resources that cost money and do nothing, found in the resource list Azure Resource Graph gives
# every hour (azure_resources.facts) and priced with the resource's own cost in the last 30 days of the cost export. What each check
# is called and tells people, whether it is on, and its thresholds are in the rules table (rules_store, partition "azure"), never in
# the code (owner's decision, 29 December 2026). id: (title, action, confidence, why the confidence, risk, effort, kind of resource)
RULES = rules_store.Texts("azure")
# sizes that have a smaller size in the same tier, which is priced at half (P2v3 -> P1v3 -> P0v3, B3 -> B2 -> B1, and so on)
SMALLER = re.compile(r"^(B[23]|S[23]|P[23]|P[23]v2|P[1-3]v3|P[2-5]mv3|I[2-6]v2|I[2-5]mv2)$", re.I)
LEARN = rules_store.Links("azure")
# The rules above that have a measuring routine in checks(). Every other rule is advice unless its document carries a bill check.
MEASURED = frozenset((
    "az-appgw-empty", "az-cosmos-regions-nonprod", "az-cosmos-ru-low", "az-disk-unattached", "az-ip-unattached", "az-la-commitment-tier",
    "az-la-no-cap-nonprod", "az-la-retention", "az-lb-empty", "az-nat-unused", "az-plan-empty", "az-plan-scale-in", "az-plan-stopped",
    "az-plan-underused", "az-registry-unused", "az-snapshot-old", "az-sql-backup-local-nonprod", "az-sql-elastic-pool", "az-sql-hybrid-benefit",
    "az-sql-serverless-nonprod", "az-sql-underused", "az-sqlmi-stop-nonprod", "az-storage-grs-nonprod", "az-storage-no-lifecycle",
    "az-vm-deallocated-disks", "az-vm-hybrid-benefit", "az-vm-nonprod-hours", "az-vm-stopped", "az-vm-underused"))
# General bill checks (owner's decision, 29 December 2026): a rule document may carry "bill_check", a test the cost export alone can
# answer. The kind of resource is read from the resource id, time-billed cost from the export's unit column, and meter words only where
# they describe themselves; a finding lists the meters that were billed. The export is daily, so "always on" means billed by the hour on
# nearly every day with weekend days costing about as much as working days, and the saving claimed is what the weekend days cost.
# A check marked "gone" finds what is billed on the latest day of the bill although Azure's complete resource list no longer has it:
# a deleted Managed HSM or Foundry resource is billed until it is purged.
# Checks of the AI token lines (owner's request, 2 January 2027; query/ai_token_checks.py): each check and the rule it reports under.
TOKEN_RULES = {"caching": "az-openai-batch-caching", "batch": "az-openai-batch-caching", "premium": "az-openai-premium-short"}
TOKEN_ACTIONS = {"caching": "Put the fixed part of the prompt first so Azure's prompt caching can reuse it", "batch": "Send work that can wait through a Global Batch deployment",
                 "premium": ""}
BILL_TYPES = ("present", "non_prod_present", "always_on", "non_prod_always_on")
BILL_SAVINGS = ("cost", "weekends", "factor", "none")
PER_RULE = 25  # the largest items kept for each bill check
_BILL_PATTERN = re.compile(r"[a-z0-9%_ ./:|()+-]{1,160}")
def _stated(subscription) -> str | None:
    """What an administrator stated in Memory about this subscription's environment, if anything (workflow/environment.py)."""
    from . import environment_facts
    said = environment_facts.get("azure")["environment"]
    return said.get(str(subscription or "")) or said.get(str(subscription or "").lower())


_NON_PROD = ("dev", "development", "test", "testing", "qa", "uat", "staging", "stage", "sandbox", "sbx", "nonprod", "non-prod", "demo", "poc", "lab")


def bill_check(spec) -> dict | None:
    """A validated bill check, or None. Patterns become SQL LIKE literals, so only a small safe character set is accepted."""
    if not isinstance(spec, dict) or spec.get("type") not in BILL_TYPES:
        return None

    def patterns(value):
        value = ["%"] if value is None else [value] if isinstance(value, str) else value
        ok = isinstance(value, list) and 0 < len(value) <= 8 and all(isinstance(p, str) and _BILL_PATTERN.fullmatch(p) for p in value)
        return list(value) if ok else None

    resources, meters = patterns(spec.get("resource_like")), patterns(spec.get("meter_like"))
    if resources is None or meters is None or (resources == ["%"] and meters == ["%"]):
        return None
    factor = spec.get("factor_pct") if isinstance(spec.get("factor_pct"), (int, float)) and 0 < spec["factor_pct"] <= 100 else None
    savings = spec.get("savings") if spec.get("savings") in BILL_SAVINGS else "none"
    return {"type": spec["type"], "resources": resources, "meters": meters, "factor_pct": factor, "gone": spec.get("gone") is True,
            "savings": "none" if savings == "factor" and factor is None else savings}


def bill_checks_on() -> dict[str, tuple[dict, dict]]:
    """rule id -> (its document, its validated bill check), for the rules that are on."""
    found = {}
    for doc in rules_store.documents("azure"):
        check = None if str(doc.get("id", "_")).startswith("_") or doc.get("enabled", True) is False else bill_check(doc.get("bill_check"))
        if check:
            found[doc["id"]] = (doc, check)
    return found


def checked(doc: dict) -> bool:
    """Whether CostLens can make a finding for this rule: it has a measuring routine, or a bill check."""
    return doc.get("id") in MEASURED or doc.get("id") in TOKEN_RULES.values() or bill_check(doc.get("bill_check")) is not None


def _named_non_prod(name: str, words) -> bool:
    words = {str(w).lower() for w in words} if isinstance(words, (list, tuple)) and words else set(_NON_PROD)
    text = (name or "").lower()
    return bool(set(re.split(r"[^a-z0-9]+", text)) & words) or any("-" in w and w in text for w in words)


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
        oldest = (self.today - timedelta(days=int(rules_store.param("azure", "az-snapshot-old", "old_snapshot_days", 90)))).isoformat()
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
        # what Azure Monitor measured: only figures with at least the rules table's measured_days count
        from . import azure_load as load
        for r in items:
            f, kind = r.get("facts") or {}, r["type"]
            measured_days = int(rules_store.setting("azure", "measured_days", 14))
            cpu = lambda name: (load.average(r, name), load.busiest(r, name)) if load.measured(r, name) >= measured_days else (None, None)  # noqa: E731
            if kind == "microsoft.web/serverfarms":
                running = [x for x in sites.get(r["id"], []) if (x.get("facts") or {}).get("state") == "Running"]
                avg, top = cpu("CpuPercentage")
                memory = load.average(r, "MemoryPercentage") if load.measured(r, "MemoryPercentage") >= measured_days else None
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
                if load.measured(r, "TotalPullCount") >= measured_days and pulls == 0 and (pushes or 0) == 0:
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
            if rule not in RULES:
                continue  # switched off in the rules table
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

    def bill_rows(self, window, checks):
        """For every bill check, its largest resources in the window: cost, time-billed cost on working days and on weekend days, days
        billed and the meters billed. Also the days of the window that have any cost."""
        where, params = self._scope()
        n = self.backend._nanos("cost")
        text = "lower(coalesce(service, '') || ' | ' || coalesce(service_detail, '') || ' | ' || coalesce(meter, ''))"
        any_of = lambda column, patterns: "(" + " OR ".join(f"{column} LIKE {_literal(p)}" for p in patterns) + ")"  # noqa: E731
        cases = ", ".join(f"CASE WHEN {any_of('lower(resource_id)', c['resources'])} AND {any_of(text, c['meters'])} THEN {_literal(rule)} END"
                          for rule, (_, c) in sorted(checks.items()))
        dates = [_literal(window["start"].isoformat()), _literal((window["through"] + timedelta(days=1)).isoformat())]
        table = self.backend._table("azure")
        # billed by time: the unit says hours, seconds or days ("1 Hour", "10 Hours", "100 Seconds", "1/Day"), or the meter says "Hour"
        timed = ("(lower(coalesce(unit, '')) LIKE '%hour%' OR lower(coalesce(unit, '')) LIKE '%second%' OR lower(coalesce(unit, '')) LIKE '%/day%' "
                 "OR lower(coalesce(meter, '')) LIKE '%hour%')")
        sql = (f"WITH f AS (SELECT t.rule, subscription_id, subscription_name, lower(resource_id) AS rid, location, service, meter, "
               f"substr(day, 1, 10) AS d, {timed} AS timed, "
               f"coalesce(day_of_week(TRY_CAST(substr(day, 1, 10) AS DATE)), 1) >= 6 AS weekend, {n} AS n "
               f"FROM {table} CROSS JOIN UNNEST(ARRAY[{cases}]) AS t(rule) "
               f"WHERE day >= ? AND day < ? AND {where} AND t.rule IS NOT NULL AND coalesce(resource_id, '') <> ''), "
               f"g AS (SELECT rule, subscription_id, rid, max(subscription_name) AS sub_name, max(location) AS location, max_by(service, n) AS service, "
               f"SUM(n) AS total, SUM(CASE WHEN timed AND NOT weekend THEN n ELSE DECIMAL '0' END) AS working, "
               f"SUM(CASE WHEN timed AND weekend THEN n ELSE DECIMAL '0' END) AS weekends, count(DISTINCT CASE WHEN timed THEN d END) AS days, "
               f"array_join(slice(array_sort(array_agg(DISTINCT meter)), 1, 6), '; ') AS meters, max(d) AS last_day "
               f"FROM f GROUP BY 1, 2, 3 HAVING SUM(n) > DECIMAL '0'), "
               # each check keeps only its largest items, so one check with many resources cannot crowd the others out
               f"r AS (SELECT g.*, row_number() OVER (PARTITION BY rule ORDER BY total DESC) AS rn FROM g) "
               f"SELECT rule, subscription_id, rid, sub_name, location, service, CAST(total AS VARCHAR) AS total, CAST(working AS VARCHAR) AS working, "
               f"CAST(weekends AS VARCHAR) AS weekends, days, meters, last_day FROM r WHERE rn <= {PER_RULE} ORDER BY rule, total DESC "
               f"LIMIT {self.backend.scope.max_rows}")
        rows = self._run(sql, [*dates, *params])
        if len(rows) >= self.backend.scope.max_rows:
            self.notes.append("The bill checks list only the largest items (row limit).")
        days = self._run(f"SELECT DISTINCT substr(day, 1, 10) AS d FROM {table} WHERE day >= ? AND day < ? AND {where}", [*dates, *params])
        return rows, sorted(r["d"] for r in days if r.get("d"))

    def bill_checks(self, window, names):
        """Findings of the general bill checks (see BILL_TYPES): what the cost export alone shows, never more."""
        checks = bill_checks_on()
        if not checks:
            return []
        rows, days = self.bill_rows(window, checks)
        weekend_days = sum(1 for d in days if date.fromisoformat(d).weekday() >= 5)
        working_days = len(days) - weekend_days
        env = {r["id"]: (r.get("facts") or {}).get("env") for r in (self.inventory or {}).get("resources") or []}
        listed = (self.inventory or {}).get("complete") is True  # only a complete resource list can say that something is gone
        read = ((self.inventory or {}).get("read_at") or "")[:10]
        read_subs = {str(x.get("id") or "").lower() for x in (self.inventory or {}).get("subscriptions") or [] if isinstance(x, dict)}
        through, recs = window["through"].isoformat(), []
        for row in rows:
            doc, check = checks.get(row["rule"]) or (None, None)
            if doc is None:
                continue
            rule, rid, params = doc["id"], row["rid"], doc.get("parameters") or {}
            total, working, weekends = (int(Decimal(row[k] or 0)) for k in ("total", "working", "weekends"))
            if total < PAISA:
                continue
            sub = row["subscription_id"]
            sub_name = row.get("sub_name") or names.get(sub, sub)
            seen = []
            if check["gone"]:
                # gone only if its subscription was listed, and the list was read on or after the bill's latest day
                if (not listed or rid in env or not days or row.get("last_day") != days[-1] or read < days[-1]
                        or str(row.get("subscription_id") or "").lower() not in read_subs):
                    continue  # still there, not billed on the latest day, or the resource list cannot tell
                seen.append(f"Billed on {days[-1]}, the latest day of the bill, but Azure's resource list (read {read}) no longer has it. "
                            "If it was deleted and purged after that day, nothing is left to do.")
            if check["type"].startswith("non_prod"):
                tagged = env.get(rid)
                if tagged == "nonprod":
                    seen.append("Tagged as non-production.")
                elif tagged == "prod":
                    continue
                elif _stated(row.get("subscription_id")):  # Memory says what this subscription is: the name is not asked
                    if _stated(row.get("subscription_id")) == "production":
                        continue
                    seen.append(f"In a subscription marked as non-production in Memory ({sub_name}).")
                elif _named_non_prod(sub_name, params.get("non_prod_words")):
                    seen.append(f"In a subscription named as non-production ({sub_name}).")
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
            if row.get("meters"):
                seen.append(f"Meters billed: {row['meters']}.")
            if check["savings"] == "cost":
                save, note = total, "The charge itself in the last 30 days of the Azure cost export."
            elif check["savings"] == "weekends":
                save, note = weekends, (f"What it cost by the hour on the {weekend_days} weekend days of the window, if it is stopped then. "
                                        "Nights are not visible in a daily bill and are not counted; storage is still billed.")
            elif check["savings"] == "factor":
                save = int((Decimal(total) * Decimal(str(check["factor_pct"])) / 100).quantize(Decimal(1), ROUND_HALF_EVEN))
                note = f"{check['factor_pct']:g}% of the charge, the share the source states."
            else:
                save, note = None, ("Not estimated: it is billed until it is purged." if check["gone"]
                                    else "Not estimated: the saving depends on what replaces it.")
            title, action, confidence, why, risk, effort, kind = RULES[rule]
            service = row.get("service") or "(no service)"
            recs.append({
                "id": f"azrule-{rule}-{hashlib.sha256(rid.encode()).hexdigest()[:16]}", "service": service_key(service), "section": section_of(service),
                "kind": "resource", "source_type": "costlens_rule", "rule_id": rule, "recommendation_source": f"CostLens rule {rule}",
                "evidence_source": ["Azure cost export"], "title": title, "action": action,
                "logic": " ".join(seen) + f" Azure cost export, 30 days to {through}.",
                "resource_id": rid.rsplit("/", 1)[-1], "resource_arn": rid, "resource_key": rid, "resource_type": kind,
                "account_id": sub, "account": names.get(sub) or sub_name, "region": row.get("location") or "",
                "current": None, "recommended": None, "current_monthly_cost_usd": _units(total),
                "monthly_savings_usd": None if save is None or save < PAISA else _units(save), "savings_note": note,
                "impact": None, "confidence": confidence, "confidence_reason": why, "risk": risk, "effort": effort, "component": None,
                "learn_more": LEARN.get(rule), "type_id": None, "last_evaluated": through, "counted": False, "overlaps": []})
        return recs

    def token_checks(self, window, names):
        """Caching, batch and premium-model checks on the token lines of Azure OpenAI and Foundry resources (query/ai_token_checks.py)."""
        from . import ai_token_checks, aicost
        rule_of = {c: r for c, r in TOKEN_RULES.items() if rules_store.on("azure", r)}
        if not rule_of:
            return []
        where, params = self._scope()
        n, table = self.backend._nanos("cost"), self.backend._table("azure")
        dates = [_literal(window["start"].isoformat()), _literal((window["through"] + timedelta(days=1)).isoformat())]
        q = "CAST(coalesce(nullif(quantity, ''), '0') AS DECIMAL(28,10))"
        weekend = "coalesce(day_of_week(TRY_CAST(substr(day, 1, 10) AS DATE)), 1) >= 6"
        rows = self._run(f"SELECT subscription_id, lower(resource_id) AS rid, max(location) AS location, max(service) AS service, meter, max(coalesce(unit, '')) AS unit, "
                         f"CAST(SUM({n}) AS VARCHAR) AS n, CAST(SUM({q}) AS VARCHAR) AS q, count(DISTINCT substr(day, 1, 10)) AS days, "
                         f"CAST(SUM(CASE WHEN {weekend} THEN {n} ELSE DECIMAL '0' END) AS VARCHAR) AS weekend, "
                         f"CAST(SUM(CASE WHEN {weekend} THEN DECIMAL '0' ELSE {n} END) AS VARCHAR) AS working "
                         f"FROM {table} WHERE day >= ? AND day < ? AND {where} AND lower(coalesce(meter, '')) LIKE '%token%' "
                         f"AND lower(coalesce(resource_id, '')) LIKE '%/providers/microsoft.cognitiveservices/accounts/%' "
                         f"GROUP BY 1, 2, 5 HAVING SUM({n}) > DECIMAL '0' LIMIT {self.backend.scope.max_rows}", [*dates, *params])
        days = self._run(f"SELECT DISTINCT substr(day, 1, 10) AS d FROM {table} WHERE day >= ? AND day < ? AND {where}", [*dates, *params])
        days = sorted(r["d"] for r in days if r.get("d"))
        weekend_days = sum(1 for d in days if date.fromisoformat(d).weekday() >= 5)
        lines = [{"key": r["rid"], "account": r["subscription_id"], "region": r.get("location") or "", "service": r.get("service") or "(no service)",
                  "meter": r["meter"] or "", "n": int(Decimal(r["n"] or 0)), "q": Decimal(r["q"] or 0) * aicost._per_unit(r.get("unit") or ""),
                  "days": int(r["days"] or 0), "weekend": int(Decimal(r["weekend"] or 0)), "working": int(Decimal(r["working"] or 0))} for r in rows]
        get = lambda check, name, default: rules_store.param("azure", rule_of[check], name, default)  # noqa: E731
        through, recs = window["through"].isoformat(), []
        for f in ai_token_checks.findings(lines, aicost.azure_token_line, "azure", len(days), weekend_days, get):
            if f["check"] not in rule_of:
                continue
            rule, rid = rule_of[f["check"]], f["key"]
            title, action, confidence, why, risk, effort, kind = RULES[rule]
            recs.append({
                "id": f"azrule-{rule}-{f['check']}-{hashlib.sha256((rid + '|' + f['model']).encode()).hexdigest()[:16]}", "service": service_key(f["service"]),
                "section": section_of(f["service"]), "kind": "resource", "source_type": "costlens_rule", "rule_id": rule,
                "recommendation_source": f"CostLens rule {rule}", "evidence_source": ["Azure cost export"], "title": title,
                "action": TOKEN_ACTIONS[f["check"]] if rule == TOKEN_RULES["batch"] else action,
                "logic": f["seen"] + f" Azure cost export, token lines, 30 days to {through}.",
                "resource_id": rid.rsplit("/", 1)[-1] + " · " + f["model"], "resource_arn": rid, "resource_key": rid + "|" + f["model"], "resource_type": kind,
                "account_id": f["account"], "account": names.get(f["account"], f["account"]), "region": f["region"],
                "current": f["model"], "recommended": None, "current_monthly_cost_usd": _units(f["n"]), "monthly_savings_usd": None,
                "savings_note": "Not estimated: what it saves depends on the prompts and on the quality the work needs, which the bill does not show.",
                "impact": None, "confidence": confidence, "confidence_reason": why, "risk": risk, "effort": effort, "component": None,
                "learn_more": LEARN.get(rule), "type_id": None, "last_evaluated": through, "counted": False, "overlaps": []})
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
        try:
            billed = self.bill_checks(window, names)
        except Exception as exc:  # noqa: BLE001 - a new kind of check must never take the whole page down
            import logging
            logging.getLogger(__name__).error("azure bill checks failed: %s", type(exc).__name__)
            billed = []
            self.notes.append("The bill checks could not be run this time, so their findings are missing.")
        try:
            tokens = self.token_checks(window, names)
        except Exception as exc:  # noqa: BLE001
            import logging
            logging.getLogger(__name__).error("azure token checks failed: %s", type(exc).__name__)
            tokens = []
            self.notes.append("The checks of the AI token lines could not be run this time, so their findings are missing.")
        recs = self.count(self.recommendations(window, names) + self.checks(window, names) + billed + tokens)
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
        ours = MEASURED | set(TOKEN_RULES.values()) | set(bill_checks_on())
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
            "catalogue": {"rules": len(RULES), "implemented": sorted(set(RULES) & ours), "source": rules_store.source("azure"),
                          "digest": "", "by_service": {}},
            "checks": [{"id": k, "title": v[0], "action": v[1], "resource": v[6]} for k, v in RULES.items() if k in ours],
            "notes": list(dict.fromkeys(self.notes)),
            "method": {"Source": "Azure Advisor's cost recommendations, as Azure reports them, read every hour by the CostLens jobs function.",
                       "CostLens checks": "Resources that cost money and do nothing (unattached disks and addresses, stopped machines, empty plans and "
                                          "load balancers, old snapshots), and settings that cost more than needed (Windows and SQL licences, "
                                          "non-production machines running all week, geo-redundant non-production storage and backups, missing "
                                          "lifecycle policies, Log Analytics retention and tiers), found in the resource list Azure Resource Graph gives every hour.",
                       "Bill checks": "Rules that the cost export alone can test: a kind of resource billed in a non-production subscription, a "
                                      "resource billed by the hour through weekends, or a charge whose meter names what it is. Each finding lists "
                                      "the meters billed. Nights cannot be seen in a daily bill, so only weekend cost is claimed as a saving.",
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

