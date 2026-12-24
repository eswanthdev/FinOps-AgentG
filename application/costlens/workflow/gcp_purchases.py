"""Buying a Google Cloud committed use discount: the one place where CostLens spends money in Google Cloud.

A resource-based commitment buys an amount of vCPUs and memory of one machine series in one region, for one or three years. It
cannot be cancelled. The rails are those of the AWS and Azure purchases (workflow/purchases.py, workflow/azure_purchases.py): only a
person with the administrator role, who typed the number of vCPUs again to confirm it, written down before and after Google is
asked, and never an agent tool. The owner chose no amount limit for Google Cloud (24 December 2026); an operator can still set one
with COSTLENS_BUY_GCP_MAX_VCPU. Google takes the order's number as its requestId, so the same order sent twice is one purchase.

It signs in as its own identity, costlens-buyer, not the read-only reader: a service account with a custom role that may only create
and read Compute Engine commitments, reached with no key through workload identity federation from the web function's AWS role only
(COSTLENS_GCP_BUY names the project, the provider and the account). Without it, buying is not set up and the page says how.
COSTLENS_BUY_GCP_COMMITMENTS=off switches buying off. Spend-based commitments are bought in the Google Cloud console.
"""
from __future__ import annotations

import json
import os
import re

PLANS = {"TWELVE_MONTH": "1 year", "THIRTY_SIX_MONTH": "3 years"}
# machine series a resource-based commitment can be for, as Google names them
TYPES = {"GENERAL_PURPOSE": "N1", "GENERAL_PURPOSE_E2": "E2", "GENERAL_PURPOSE_N2": "N2", "GENERAL_PURPOSE_N2D": "N2D", "GENERAL_PURPOSE_N4": "N4",
         "GENERAL_PURPOSE_C3": "C3", "GENERAL_PURPOSE_C3D": "C3D", "GENERAL_PURPOSE_C4": "C4", "GENERAL_PURPOSE_T2D": "T2D",
         "COMPUTE_OPTIMIZED": "C2", "COMPUTE_OPTIMIZED_C2D": "C2D", "COMPUTE_OPTIMIZED_H3": "H3", "MEMORY_OPTIMIZED": "M1 and M2",
         "MEMORY_OPTIMIZED_M3": "M3", "STORAGE_OPTIMIZED_Z3": "Z3"}
FIELDS = {"project", "region", "plan", "type", "vcpu", "memory_gb"}
REGION = re.compile(r"[a-z]+-[a-z]+\d{1,2}")
UUID = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")
COMPUTE = "https://compute.googleapis.com/compute/v1"
SETUP = ("Buying is not set up for Google Cloud. It needs its own service account, costlens-buyer, that may only create Compute Engine "
         "commitments and is reached from the CostLens web function's AWS role, and the GcpBuyer setting of the costlens stack.")
NOTE = ("Google bills a resource-based commitment every month for its whole term, whether the vCPUs and memory are used or not. "
        "The monthly price is Google's committed use price for this series and region; it cannot be cancelled.")


class NotAllowed(Exception):
    """The purchase is refused before Google is asked."""


def enabled() -> bool:
    return os.environ.get("COSTLENS_BUY_GCP_COMMITMENTS", "on").strip().lower() not in ("off", "false", "0", "no")


def settings() -> dict | None:
    raw = os.environ.get("COSTLENS_GCP_BUY", "").strip()
    if not raw:
        return None
    found = json.loads(raw)
    if not isinstance(found, dict) or set(found) != {"project", "audience", "buyer"}:
        raise NotAllowed("COSTLENS_GCP_BUY must name the project, the provider and the buyer, and nothing else.")
    return found


def configured() -> bool:
    try:
        return settings() is not None
    except (NotAllowed, ValueError):
        return False


def limit() -> int | None:
    """The most vCPUs one purchase may commit to, when the operator set a limit. The owner set none for Google Cloud."""
    raw = os.environ.get("COSTLENS_BUY_GCP_MAX_VCPU", "").strip()
    return int(raw) if raw.isdigit() and int(raw) > 0 else None


def check(raw, projects: list[str]) -> dict:
    """One order with only known parts, or a ValueError that says what to change. Every choice is made by the person."""
    if not isinstance(raw, dict) or set(raw) - FIELDS:
        raise ValueError("unknown part in the order")
    project = raw.get("project")
    if not isinstance(project, str) or project not in projects or project == "(no project)":
        raise ValueError("Choose the project the commitment is for, from this workspace.")
    region, plan, kind = raw.get("region"), raw.get("plan"), raw.get("type")
    if not isinstance(region, str) or not REGION.fullmatch(region):
        raise ValueError("Choose a region, such as asia-south1. A commitment is for one region.")
    if plan not in PLANS:
        raise ValueError("The term must be TWELVE_MONTH (1 year) or THIRTY_SIX_MONTH (3 years).")
    if kind not in TYPES:
        raise ValueError("Choose the machine series the commitment is for.")
    vcpu = raw.get("vcpu")
    if not isinstance(vcpu, str) or not re.fullmatch(r"\s*\d{1,5}\s*", vcpu) or not 1 <= int(vcpu) <= 10_000:
        raise ValueError("The vCPUs must be a whole number from 1 to 10000.")
    memory = raw.get("memory_gb")
    if not isinstance(memory, str) or not re.fullmatch(r"\s*\d{1,6}(\.(0|00|25|5|50|75))?\s*", memory) or float(memory) <= 0:
        raise ValueError("The memory must be in GB, in steps of 0.25 GB, such as 4 or 7.5.")
    vcpu, memory_mb = int(vcpu), int(round(float(memory) * 1024))
    most = limit()
    if most is not None and vcpu > most:
        raise ValueError(f"The commitment is above the limit of {most} vCPUs that is set for purchases in CostLens.")
    return {"project": project, "region": region, "plan": plan, "type": kind, "vcpu": str(vcpu), "memory_gb": f"{memory_mb / 1024:g}"}


def body(valid: dict, token: str) -> dict:
    """The commitment as Google takes it."""
    return {"name": f"costlens-{token[:8]}", "description": "Bought through CostLens by an administrator", "plan": valid["plan"], "type": valid["type"],
            "category": "MACHINE", "resources": [{"type": "VCPU", "amount": valid["vcpu"]},
                                                 {"type": "MEMORY", "amount": str(int(round(float(valid["memory_gb"]) * 1024)))}]}


def summary(valid: dict) -> dict:
    return {"term": PLANS[valid["plan"]], "series": TYPES[valid["type"]], "vcpu": int(valid["vcpu"]), "memory_gb": valid["memory_gb"],
            "region": valid["region"], "billing": "monthly", "note": NOTE}


class Buyer:
    """The buying identity's few requests to Compute Engine: look at a region, and create a commitment. Nothing else."""

    def __init__(self, google):
        self.google = google

    def region(self, project: str, region: str) -> dict:
        return self.google.get(f"{COMPUTE}/projects/{project}/regions/{region}")

    def create(self, project: str, region: str, order: dict, token: str) -> dict:
        return self.google.call(f"{COMPUTE}/projects/{project}/regions/{region}/commitments?requestId={token}", order)


def _region_checked(buyer: Buyer, valid: dict) -> dict:
    """Google's answer about the region: it exists and is up, and the commitment quotas it has. Nothing is bought when it does not answer."""
    from ..ingest.gcp_export import GcpCallError, GcpError
    try:
        found = buyer.region(valid["project"], valid["region"])
    except GcpCallError as exc:
        if exc.code == 404:
            raise ValueError(f"Google has no region {valid['region']}.") from None
        raise ValueError(f"Google did not answer the check, so nothing was bought: HTTP {exc.code} {exc.reason}"[:400]) from None
    except GcpError as exc:
        raise ValueError(f"Google did not answer the check, so nothing was bought: {exc}"[:400]) from None
    if str(found.get("status") or "").upper() != "UP":
        raise ValueError(f"Google says the region {valid['region']} is {str(found.get('status') or 'not up').lower()}.")
    quotas = [{"metric": q.get("metric"), "limit": q.get("limit"), "usage": q.get("usage")} for q in found.get("quotas") or []
              if str(q.get("metric") or "").startswith("COMMITTED")]
    return {"region_up": True, "quotas": quotas[:12]}


def quote(buyer: Buyer, raw, projects: list[str]) -> dict:
    valid = check(raw, projects)
    return {"order": valid, "summary": summary(valid), "limit": limit(), "checked_by_google": _region_checked(buyer, valid)}


def record(conn, token: str, user: str, valid: dict, now: str) -> bool:
    made = conn.execute("INSERT OR IGNORE INTO gcp_cud_purchases(token, user_id, order_json, status, created_at) VALUES (?,?,?,?,?)",
                        (token, user, json.dumps(valid, sort_keys=True), "asked", now))
    conn.commit()
    return made.rowcount == 1


def settle(conn, token: str, status: str, commitment: str = "", error: str = "") -> None:
    conn.execute("UPDATE gcp_cud_purchases SET status = ?, commitment = ?, error = ? WHERE token = ?", (status, commitment[:200], error[:500], token))
    conn.commit()


def listing(conn) -> list[dict]:
    rows = conn.execute("SELECT * FROM gcp_cud_purchases ORDER BY id DESC LIMIT 100").fetchall()
    return [{"token": r["token"], "user": r["user_id"], "order": json.loads(r["order_json"]), "summary": summary(json.loads(r["order_json"])),
             "status": r["status"], "commitment": r["commitment"], "error": r["error"], "created_at": r["created_at"]} for r in rows]


def buy(conn, buyer: Buyer, user: str, raw, token, confirm, projects: list[str], now: str) -> dict:
    """Buys one commitment. The order is checked again here and the region by Google, and the typed vCPUs must match."""
    from ..ingest.gcp_export import GcpCallError
    if not enabled():
        raise NotAllowed("Buying is switched off in CostLens.")
    if not isinstance(token, str) or not UUID.fullmatch(token):
        raise ValueError("The order has no valid number. Review it again.")
    valid = check(raw, projects)
    if not isinstance(confirm, str) or confirm.strip() != valid["vcpu"]:
        raise ValueError(f"To confirm, type the number of vCPUs exactly: {valid['vcpu']}")
    _region_checked(buyer, valid)
    if not record(conn, token, user, valid, now):
        raise ValueError("This order was already sent. Look at the purchases below before you order again.")
    order = body(valid, token)
    try:
        found = buyer.create(valid["project"], valid["region"], order, token)
    except GcpCallError as exc:
        said = f"HTTP {exc.code} {exc.reason}"[:400]
        if exc.code >= 500 or exc.code == 409:  # Google may have made it: nobody knows yet
            settle(conn, token, "unknown", order["name"], said)
            raise ValueError("Google did not finish the answer, so it is not known whether the commitment was bought. Look at Inventory in an hour before you order again. " + said) from None
        settle(conn, token, "refused", error=said)
        raise ValueError("Google did not accept the commitment, so nothing was bought. " + said) from None
    except Exception as exc:  # noqa: BLE001 - no answer: nobody knows whether the purchase went through
        settle(conn, token, "unknown", order["name"], type(exc).__name__)
        raise ValueError("Google did not answer, so it is not known whether the commitment was bought. Look at Inventory in an hour before you order again.") from None
    error = (found or {}).get("error") or {}
    if error:
        reason = "; ".join(str(e.get("message") or e.get("code") or "") for e in error.get("errors") or [])[:400] or "no reason given"
        settle(conn, token, "failed", order["name"], reason)
        raise ValueError(f"Google says the commitment failed, so nothing was bought: {reason}")
    status = "bought" if str((found or {}).get("status") or "").upper() == "DONE" else "pending"
    settle(conn, token, status, order["name"])
    return {"commitment": order["name"], "order": valid, "summary": summary(valid), "status": status}


def buyer() -> Buyer:
    """The buying identity, with no key: the web function's own AWS role is exchanged for a short-lived token of costlens-buyer."""
    found = settings()
    if found is None:
        raise NotAllowed(SETUP)
    from ..ingest.gcp_export import Federated
    return Buyer(Federated(found["audience"], found["buyer"], region=os.environ.get("AWS_REGION", "us-east-1")))
