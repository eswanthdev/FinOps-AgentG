"""Google Cloud decisions: confirmed from Google's own resource list, measured on the billing export. Reads only; nothing is changed.

The hourly look does what azure_decisions does for Azure, from the list the jobs function writes each hour (ingest/gcp_resources):
it notes each resource's settings before the change, confirms a change once the list shows it, notices when it comes back, and
measures the saving once the change has had a whole 30 days on the bill. A resource is taken as gone only when the list is fresh and
its details were read. A shutdown schedule does not show in the list, so it is never confirmed; it is still measured on the bill.
The bill names a VM by its number, so a resource's cost is found by its kind and name.
"""
from __future__ import annotations

from datetime import date, datetime, timedelta

from . import decisions as made

CHECKS = {("gcp_vm", "rightsize"): "type", ("gcp_vm", "stop"): "stopped", ("gcp_vm", "delete"): "gone", ("gcp_disk", "snapshot_delete"): "gone",
          ("gcp_disk", "delete"): "gone", ("gcp_snapshot", "delete"): "gone", ("gcp_ip", "release"): "gone"}
KEPT = ("state", "status", "machine_type", "disk_type")
STOPPED = ("TERMINATED", "STOPPED", "SUSPENDED")
FRESH_HOURS = 3


def _state(resource: dict | None) -> dict | None:
    if resource is None:
        return None
    facts = resource.get("facts") or {}
    return {k: facts[k] for k in KEPT if k in facts}


def confirmed(check: str, before: dict | None, now: dict | None, complete: bool) -> bool:
    if check == "gone":
        return now is None and complete
    if now is None:
        return False
    if check == "stopped":
        return str(now.get("state") or "").upper() in STOPPED
    return check == "type" and bool((before or {}).get("machine_type")) and now.get("machine_type") != before["machine_type"]


def came_back(check: str, before: dict | None, now: dict | None) -> bool:
    if now is None or check == "gone":
        return False
    if check == "stopped":
        return str(now.get("state") or "").upper() == "RUNNING"
    return check == "type" and bool((before or {}).get("machine_type")) and now.get("machine_type") == before["machine_type"]


def _complete(doc: dict, now: datetime) -> bool:
    try:
        read = datetime.fromisoformat(doc["read_at"])
    except (KeyError, TypeError, ValueError):
        return False
    return not any("details could not be read" in e for e in doc.get("errors") or []) and now - read <= timedelta(hours=FRESH_HOURS)


def check_all(conn, doc: dict | None, costs, today: date, now: datetime) -> dict:
    """The hourly look for Google Cloud decisions. costs(resources, start, end) -> {resource path: nanos} on the billing export."""
    from ..query.gcp_safety import find
    rows = [made._row(conn, r[0]) for r in conn.execute(
        "SELECT recommendation_id FROM decisions WHERE status IN ('approved', 'done', 'confirmed', 'measured', 'awaiting_approval', 'waiting_owner')")]
    rows = [d for d in rows if d and made.cloud_of(d) == "gcp"]
    stamp, count = now.isoformat(timespec="seconds"), {"confirmed": 0, "came_back": 0, "measured": 0}
    if doc is not None:
        complete = _complete(doc, now)
        for d in rows:
            check = CHECKS.get((d["family"], d["choice"]))
            path = str(d.get("resource_arn") or "")
            if not path.startswith("//"):
                continue
            state, changed = _state(find(doc, path, str(d.get("resource_id") or ""))), False
            if d["status"] in ("approved", "done") and check and confirmed(check, d.get("from_state"), state, complete):
                made.implemented(d, stamp, "Google's resource list")  # before the state is noted again: the change is never taken for the state before it
                count["confirmed"] += 1
                changed = True
            elif d["status"] in ("waiting_owner", "awaiting_approval", "approved") and state is not None and d.get("from_state") != state:
                d["from_state"], changed = state, True  # the settings before the change, for comparing later
            elif d["status"] in ("confirmed", "measured") and check and not d.get("came_back_at") and came_back(check, d.get("from_state"), state):
                d["came_back_at"] = stamp
                made._event(d, "the change came back", "CostLens", stamp)
                count["came_back"] += 1
                changed = True
            if changed:
                d["updated_at"] = stamp
                made._put(conn, d)
    due = [d for d in rows if d["status"] in ("done", "confirmed") and d.get("done_on") and d.get("cost_before_nanos") is not None
           and str(d.get("resource_arn") or "").startswith("//") and date.fromisoformat(d["done_on"]) + timedelta(days=made.MEASURE_DAYS) <= today]
    if due and costs is not None:
        try:
            found = costs([{"id": d["resource_arn"], "name": d.get("resource_id") or ""} for d in due], today - timedelta(days=made.MEASURE_DAYS - 1), today + timedelta(days=1))
        except Exception:  # noqa: BLE001 - measured at a later look
            found = None
        for d in due if found is not None else []:
            after = int(found.get(d["resource_arn"], 0))  # a resource the bill no longer names costs nothing
            d.update(status="measured", measured_nanos=d["cost_before_nanos"] - after, measured_at=stamp, updated_at=stamp)
            made._event(d, "saving measured on the Google Cloud bill", "CostLens", stamp)
            made._put(conn, d)
            count["measured"] += 1
    return count


def athena_costs(backend, resources: list[dict], start: date, end: date) -> dict:
    """What each resource cost from start to end, after discounts and before promotional credits: resource path -> nanos."""
    from ..query.gcp_optimize import Report, name_key
    keys = {r["id"]: name_key(r["id"], r.get("name") or "") for r in resources[:500]}
    found = Report(backend, None, today=end).resource_costs({"start": start, "through": end - timedelta(days=1)}, set(keys.values()))
    return {rid: found[k]["nanos"] for rid, k in keys.items() if k in found}
