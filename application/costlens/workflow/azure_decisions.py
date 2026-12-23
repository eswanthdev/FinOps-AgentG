"""Azure decisions: confirmed from Azure's own resource list, measured on the Azure cost export. Reads only; nothing is changed in Azure.

The hourly look does what it does for AWS (decisions.check_all), from the file the jobs function writes each hour
(azure_resources): it notes each resource's settings before the change, confirms a change once the resource list shows it,
notices when it comes back, and measures the saving once the change has had a whole 30 days on the bill. A resource is taken as
deleted only when the resource list was read in full. A change the resource list cannot show (a shutdown schedule) is never
confirmed; it is still measured on the bill.
"""
from __future__ import annotations

from datetime import date, datetime, timedelta

from . import decisions as made

# (kind of resource, choice) -> what the resource list must show
CHECKS = {
    ("az_vm", "rightsize"): "size", ("az_vm", "hybrid_benefit"): "license", ("az_vm", "deallocate"): "deallocated", ("az_vm", "delete"): "gone",
    ("az_disk", "snapshot_delete"): "gone", ("az_disk", "delete"): "gone", ("az_disk", "change_tier"): "sku",
    ("az_snapshot", "delete"): "gone", ("az_ip", "delete"): "gone",
    ("az_plan", "delete"): "gone", ("az_plan", "move_free"): "gone", ("az_plan", "scale_down"): "smaller",
    ("az_sql", "rightsize"): "sku", ("az_sql", "serverless"): "serverless", ("az_sql", "hybrid_benefit"): "license",
    ("az_sql", "elastic_pool"): "pool", ("az_sql", "backup_local"): "backup_local",
    ("az_storage", "lifecycle"): "lifecycle", ("az_storage", "redundancy"): "redundancy",
}
KEPT = ("power", "size", "license", "state", "sku", "workers", "serverless", "pool", "backup", "lifecycle")
LICENSED = {"windows_server", "windows_client", "baseprice"}  # Azure Hybrid Benefit on a machine, and on SQL
FRESH_HOURS = 3  # an older resource list is not trusted to say a resource is gone


def _license(state: dict) -> bool:
    return str(state.get("license") or "").lower() in LICENSED


def _geo(state: dict) -> bool:
    return "grs" in str(state.get("sku") or "").lower()


def confirmed(check: str, before: dict | None, now: dict | None, complete: bool) -> bool:
    """Whether the resource list shows the change."""
    if check == "gone":
        return now is None and complete
    if now is None:
        return False
    before = before or {}
    return {"deallocated": lambda: now.get("power") == "deallocated",
            "size": lambda: bool(before.get("size")) and now.get("size") != before["size"],
            "sku": lambda: bool(before.get("sku")) and now.get("sku") != before["sku"],
            "smaller": lambda: bool(before.get("sku")) and (now.get("sku") != before["sku"] or (now.get("workers") or 1) < (before.get("workers") or 1)),
            "license": lambda: _license(now), "serverless": lambda: now.get("serverless") is True, "pool": lambda: now.get("pool") is True,
            "backup_local": lambda: str(now.get("backup") or "").lower() == "local", "lifecycle": lambda: now.get("lifecycle") is True,
            "redundancy": lambda: bool(now.get("sku")) and not _geo(now)}.get(check, lambda: False)()


def came_back(check: str, before: dict | None, now: dict | None) -> bool:
    """Whether a confirmed change was undone."""
    if now is None or check == "gone":
        return False
    before = before or {}
    return {"deallocated": lambda: now.get("power") == "running",
            "size": lambda: bool(before.get("size")) and now.get("size") == before["size"],
            "sku": lambda: bool(before.get("sku")) and now.get("sku") == before["sku"],
            "smaller": lambda: bool(before.get("sku")) and now.get("sku") == before["sku"] and (now.get("workers") or 1) >= (before.get("workers") or 1),
            "license": lambda: not _license(now), "serverless": lambda: now.get("serverless") is False, "pool": lambda: now.get("pool") is False,
            "backup_local": lambda: bool(now.get("backup")) and str(now["backup"]).lower() != "local", "lifecycle": lambda: now.get("lifecycle") is False,
            "redundancy": lambda: _geo(now)}.get(check, lambda: False)()


def _state(resource: dict | None) -> dict | None:
    if resource is None:
        return None
    facts = resource.get("facts") or {}
    return {k: facts[k] for k in KEPT if k in facts}


def _complete(doc: dict, now: datetime) -> bool:
    try:
        read = datetime.fromisoformat(doc["read_at"])
    except (KeyError, TypeError, ValueError):
        return False
    return doc.get("complete") is True and now - read <= timedelta(hours=FRESH_HOURS)


def check_all(conn, doc: dict | None, costs, today: date, now: datetime) -> dict:
    """The hourly look for Azure decisions. doc is the resource list; costs(ids, start, end) gives each resource's cost on the
    Azure cost export, in nanos of the bill's currency; today is the last day the export covers."""
    rows = [made._row(conn, r[0]) for r in conn.execute(
        "SELECT recommendation_id FROM decisions WHERE status IN ('approved', 'done', 'confirmed', 'measured', 'awaiting_approval', 'waiting_owner')")]
    rows = [d for d in rows if d and made.cloud_of(d) == "azure"]
    stamp, count = now.isoformat(timespec="seconds"), {"confirmed": 0, "came_back": 0, "measured": 0}
    if doc is not None:
        listed, complete = {r["id"]: r for r in doc.get("resources") or []}, _complete(doc, now)
        for d in rows:
            check = CHECKS.get((d["family"], d["choice"]))
            rid = str(d.get("resource_arn") or "").lower()
            if not rid.startswith("/subscriptions/"):
                continue
            state, changed = _state(listed.get(rid)), False
            if d["status"] in ("waiting_owner", "awaiting_approval", "approved") and state is not None and d.get("from_state") != state:
                d["from_state"], changed = state, True  # the settings before the change, for comparing later
            elif d["status"] == "done" and check and confirmed(check, d.get("from_state"), state, complete):
                d.update(status="confirmed", confirmed_at=stamp, confirm_note="Seen in Azure's resource list")
                made._event(d, "confirmed in Azure", "CostLens", stamp)
                count["confirmed"] += 1
                changed = True
            elif d["status"] in ("confirmed", "measured") and check and not d.get("came_back_at") and came_back(check, d.get("from_state"), state):
                d["came_back_at"] = stamp
                made._event(d, "the change came back", "CostLens", stamp)
                count["came_back"] += 1
                changed = True
            if changed:
                d["updated_at"] = stamp
                made._put(conn, d)
    due = [d for d in rows if d["status"] in ("done", "confirmed") and d.get("done_on") and d.get("cost_before_nanos") is not None
           and str(d.get("resource_arn") or "").lower().startswith("/subscriptions/")
           and date.fromisoformat(d["done_on"]) + timedelta(days=made.MEASURE_DAYS) <= today]
    if due and costs is not None:
        try:  # the 30 whole days before the export's last day, all after the change
            found = costs([str(d["resource_arn"]).lower() for d in due], today - timedelta(days=made.MEASURE_DAYS - 1), today + timedelta(days=1))
        except Exception:  # noqa: BLE001 - measured at a later look
            found = None
        for d in due if found is not None else []:
            after = int(found.get(str(d["resource_arn"]).lower(), 0))  # a resource the bill no longer names costs nothing
            d.update(status="measured", measured_nanos=d["cost_before_nanos"] - after, measured_at=stamp, updated_at=stamp)
            made._event(d, "saving measured on the Azure bill", "CostLens", stamp)
            made._put(conn, d)
            count["measured"] += 1
    return count


def athena_costs(backend, ids: list[str], start: date, end: date) -> dict:
    """What each resource cost on the Azure cost export from start to end (end not included): lower-case ID -> nanos."""
    from ..query.athena import _literal
    from ..query.model import CostQuery
    from ..query.optimize_apps import _money, _source, _table
    wanted = list(dict.fromkeys(i for i in ids if i.startswith("/subscriptions/")))[:500]
    if not wanted:
        return {}
    where, params = backend._where(CostQuery(start=start, end=end, group_by=None, credits="exclude"))
    sql = (f"SELECT resource, CAST(SUM(n) AS VARCHAR) AS nanos FROM (SELECT lower({backend._dimension('resource')}) AS resource, {_money(backend)} AS n "
           f"FROM {_table(backend)} WHERE {where} AND lower({backend._dimension('resource')}) IN ({', '.join('?' for _ in wanted)})) x GROUP BY 1")
    rows, _ = backend._execute(_source(backend), sql, [*params, *map(_literal, wanted)])
    return {r["resource"]: int(r["nanos"]) for r in rows}
