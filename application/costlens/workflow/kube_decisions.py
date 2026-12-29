"""Kubernetes decisions confirmed from what the CostLens collector reports. Reads only; nothing in a cluster is changed.

The hourly look reads each cluster's 30-day summary (kube_reports.rollup) and, for every Kubernetes decision marked done, checks that the
change shows: the containers ask for no more than was proposed, a killed container has its higher memory limit, a deleted claim is gone,
or the cluster runs on the proposed number of nodes. A change that is undone later is noticed. A summary older than FRESH_HOURS says
nothing, so a collector that stopped is never read as a cluster that changed.

A saving is not measured here: the "fewer nodes" card carries the only amount, and the node cost after the change is read on the bill
like any other resource once the export has 30 days of it.
"""
from __future__ import annotations

from datetime import datetime, timedelta

from . import decisions as made

FRESH_HOURS = 3
SLACK = 1.1  # a request within a tenth of the proposal counts as the proposal


def _fresh(summary: dict | None, now: datetime) -> bool:
    try:
        return now - datetime.fromisoformat(summary["made_at"]) <= timedelta(hours=FRESH_HOURS)
    except (KeyError, TypeError, ValueError):
        return False


def _container(summary: dict, k: dict, name: str) -> dict | None:
    return next((c for c in summary.get("containers") or [] if (c["namespace"], c["kind"], c["workload"], c["container"]) == (k["namespace"], k["kind"], k["workload"], name)), None)


def shows(choice: str, k: dict, summary: dict) -> bool | None:
    """True when the summary shows the change, False when it does not, None when it cannot say (the workload is not in it)."""
    if choice in ("rightsize", "set_requests", "raise_memory"):
        seen = [(row, _container(summary, k, row.get("container"))) for row in k.get("containers") or []]
        if not seen or any(c is None for _, c in seen):
            return None
        for row, c in seen:
            if choice == "raise_memory":
                want = row.get("memory_limit_proposed_bytes")
                if want and (c.get("memory_limit") or 0) < want:
                    return False
                if row.get("memory_proposed_bytes") and (c.get("memory_request") or 0) < row["memory_proposed_bytes"]:
                    return False
                continue
            for have, want in ((c.get("cpu_request_m"), row.get("cpu_proposed_m")), (c.get("memory_request"), row.get("memory_proposed_bytes"))):
                if want is None:
                    continue
                if have is None or have > want * SLACK:
                    return False
        return True
    if choice == "change":  # a general collector check: the change is made when the check no longer makes the card
        from ..query import kubernetes_rules
        found = kubernetes_rules.still_found(str(k.get("id") or ""), str(k.get("rule") or ""), summary, str(k.get("cloud") or "aws")) if k.get("rule") else None
        return None if found is None else not found
    if choice == "snapshot_delete":
        return not any(v.get("namespace") == k["namespace"] and v.get("claim") == k["workload"] for v in summary.get("volumes") or [])
    if choice == "lower_min":
        want = (k.get("hpa") or {}).get("proposed")
        seen = [c for c in summary.get("containers") or [] if (c["namespace"], c["kind"], c["workload"]) == (k["namespace"], k["kind"], k["workload"])]
        if not want or not seen or not (seen[0].get("autoscaler") or {}).get("min"):
            return None
        return seen[0]["autoscaler"]["min"] <= want
    servers = [n for n in summary.get("nodes") or [] if n.get("compute") not in ("fargate", "autopilot", "virtual")]
    if choice == "use_spot":
        return None if not servers else any(n.get("spot") for n in servers)
    if choice == "use_arm":
        old = {r.get("from") for r in k.get("graviton") or []}
        return None if not servers or not old else not any(n.get("instance_type") in old for n in servers)
    if choice == "larger_nodes":
        old = (k.get("nodes") or {}).get("instance_type")
        return None if not servers or not old else not any(n.get("instance_type") == old for n in servers)
    if choice == "fewer_nodes":
        needed = (k.get("nodes") or {}).get("needed")
        return None if not needed else len(summary.get("nodes") or []) <= needed
    return None


def check_all(conn, summaries: list[dict], now: datetime) -> dict:
    """The hourly look for Kubernetes decisions in every cloud."""
    by_cluster = {s.get("cluster"): s for s in summaries}
    rows = [made._row(conn, r[0]) for r in conn.execute("SELECT recommendation_id FROM decisions WHERE status IN ('approved', 'done', 'confirmed', 'measured')")]
    stamp, count = now.isoformat(timespec="seconds"), {"confirmed": 0, "came_back": 0}
    for d in rows:
        if not d or not str(d.get("family") or "").startswith("k8s_") or not d.get("k8s"):
            continue
        summary = by_cluster.get(d["k8s"].get("cluster"))
        if not _fresh(summary, now):
            continue
        seen = shows(d["choice"], {**d["k8s"], "id": d.get("recommendation_id"), "cloud": d.get("cloud")}, summary)
        if d["status"] in ("approved", "done") and seen:
            made.implemented(d, stamp, "the cluster by the CostLens collector")
            count["confirmed"] += 1
        elif d["status"] in ("confirmed", "measured") and seen is False and not d.get("came_back_at"):
            d["came_back_at"] = stamp
            made._event(d, "the change came back", "CostLens", stamp)
            count["came_back"] += 1
        else:
            continue
        d["updated_at"] = stamp
        made._put(conn, d)
    return count
