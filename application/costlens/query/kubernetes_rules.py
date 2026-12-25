"""What to change in Kubernetes (phase 3): CostLens's own checks on what the collector measured, priced only from the bill. Read only.

Each check reads the 30-day summary the hourly job makes from the collector's reports (workflow/kube_reports.rollup) and, for a saving,
the node cost of the cluster in the last 30 days of the bill (query/kubernetes.report). Nothing here changes a cluster: a card gives the
exact change, a person makes it where the workload is defined (its manifest, Helm values or GitOps repository), and the collector shows
whether it was made (workflow/kube_decisions).

Money is counted once. Lower requests save money only when the cluster then runs on fewer nodes, so the saving sits on one card per
cluster ("fewer nodes"), worked out from the requests after every proposed change; the workload cards say how much they free and carry no
amount of their own. Where the bill has no node cost for the cluster, or its nodes are not all of one size, nothing is priced.

A check fires only on a container measured for MIN_HOURS hours, so a quiet first day is not read as a quiet workload. System namespaces
(kube-system and the cloud's own add-ons) are left out: their requests are set by the cloud or the add-on, not by the team.
"""
from __future__ import annotations

import hashlib
import math
import re
from decimal import ROUND_HALF_EVEN, Decimal

from .money_text import money

MIN_HOURS = 24                 # a day of measurements before any check fires
CPU_HEADROOM = Decimal("1.25")  # proposed CPU request: the p95 of hourly p95s, plus a quarter
MEMORY_HEADROOM = Decimal("1.15")  # proposed memory request: the highest use seen, plus 15%
CPU_FLOOR_M, MEMORY_FLOOR = 10, 32 * 2**20
CPU_STEP_M, MEMORY_STEP = 5, 16 * 2**20
MIN_FREED_CPU_M, MIN_FREED_MEMORY = 50, 64 * 2**20  # per pod: smaller changes are not worth a card
OVER = Decimal("1.5")          # the request is at least this many times what is proposed
NODE_FILL = Decimal("0.75")    # nodes are planned to be at most three quarters full of requests
OOM_LIMIT = Decimal("1.5")     # a killed container's memory limit goes up by half
SYSTEM = re.compile(r"^(kube-system|kube-public|kube-node-lease|gke-.+|gmp-.+|calico-.+|tigera-.+|aks-.+|azure-.+|amazon-.+|aws-.+|cattle-.+)$")
KINDS = {"Deployment": "deployment", "StatefulSet": "statefulset", "DaemonSet": "daemonset", "ReplicaSet": "replicaset", "Job": "job"}
LEARN = {
    "k8s-rightsize": "https://kubernetes.io/docs/concepts/configuration/manage-resources-containers/",
    "k8s-requests-unset": "https://kubernetes.io/docs/concepts/workloads/pods/pod-qos/",
    "k8s-oom": "https://kubernetes.io/docs/tasks/configure-pod-container/assign-memory-resource/",
    "k8s-volume-unused": "https://kubernetes.io/docs/concepts/storage/persistent-volumes/#reclaiming",
    "k8s-fewer-nodes": "https://kubernetes.io/docs/concepts/cluster-administration/node-autoscaling/",
}
SERVERLESS = ("fargate", "autopilot", "virtual")  # billed per pod, not per node
FAMILY = {"k8s-rightsize": "k8s_workload", "k8s-requests-unset": "k8s_workload", "k8s-oom": "k8s_workload",
          "k8s-volume-unused": "k8s_volume", "k8s-fewer-nodes": "k8s_cluster"}


def _up(value: Decimal, step: int, floor: int) -> int:
    return max(floor, int(math.ceil(value / step)) * step)


def _cpu(m: int | None) -> str:
    return "not set" if m is None else f"{m}m" if m < 1000 or m % 1000 else f"{m // 1000}"


def _mem(n: int | None) -> str:
    if n is None:
        return "not set"
    return f"{n // 2**30}Gi" if n >= 2**30 and n % 2**30 == 0 else f"{-(-n // 2**20)}Mi"


def _cores(m: int) -> str:
    return f"{m / 1000:.2f} cores"


def _gib(n: int) -> str:
    return f"{n / 2**30:.2f} GiB"


def rec_id(cloud: str, rule: str, *parts: str) -> str:
    return "k8srule-" + hashlib.sha256("|".join((cloud, rule) + parts).encode()).hexdigest()[:20]


def system(namespace: str) -> bool:
    return bool(SYSTEM.match(namespace or ""))


def _proposal(c: dict) -> dict:
    """What one container should ask for, from what it used. None for a dimension that was not measured."""
    cpu = c.get("cpu_used_m") or {}
    mem = c.get("memory_used") or {}
    return {"cpu_request_m": _up(Decimal(cpu["p95"]) * CPU_HEADROOM, CPU_STEP_M, CPU_FLOOR_M) if cpu.get("p95") is not None else None,
            "memory_request": _up(Decimal(mem["max"]) * MEMORY_HEADROOM, MEMORY_STEP, MEMORY_FLOOR) if mem.get("max") is not None else None}


def _command(namespace: str, kind: str, name: str, container: str, requests: dict, limits: dict | None = None) -> str:
    """One kubectl line, for a quick check on a test cluster. The lasting change belongs where the workload is defined."""
    resource = KINDS.get(kind)
    parts = [f"{k}={v}" for k, v in (("cpu", requests.get("cpu")), ("memory", requests.get("memory"))) if v]
    lim = [f"{k}={v}" for k, v in ((limits or {}).items()) if v]
    if resource is None:  # a CronJob or a kind kubectl set resources does not take: the manifest is the place
        return (f"# {kind} {namespace}/{name}, container {container}: set in its manifest\n"
                "resources:\n  requests:\n" + "".join(f"    {p.split('=')[0]}: {p.split('=')[1]}\n" for p in parts)
                + ("  limits:\n" + "".join(f"    {p.split('=')[0]}: {p.split('=')[1]}\n" for p in lim) if lim else ""))
    line = f"kubectl -n {namespace} set resources {resource}/{name} -c {container}"
    if parts:
        line += " --requests=" + ",".join(parts)
    if lim:
        line += " --limits=" + ",".join(lim)
    return line


def _workloads(summary: dict) -> dict:
    """Containers grouped by workload: (namespace, kind, name) -> [container, ...]."""
    out: dict = {}
    for c in summary.get("containers") or []:
        out.setdefault((c["namespace"], c["kind"], c["workload"]), []).append(c)
    return out


def _bill_cluster(bill: dict | None, name: str) -> dict | None:
    if not bill or bill.get("status") != "ok":
        return None
    return next((c for c in bill.get("clusters") or [] if c.get("name") == name), None)


def check(summaries: list[dict], bill: dict | None, cloud: str) -> dict:
    """The cards for every cluster of one cloud, the clusters still being measured, and the total saving (counted once)."""
    cards, waiting, notes = [], [], []
    for s in summaries:
        cluster = s["cluster"]
        measured = max((c.get("measured_hours") or 0 for c in s.get("containers") or []), default=0)
        if measured < MIN_HOURS:
            waiting.append({"cluster": cluster, "hours": measured, "needs": MIN_HOURS,
                            "text": f"{cluster}: measured for {measured} of the {MIN_HOURS} hours the checks need."})
            continue
        found = _cluster_cards(s, _bill_cluster(bill, cluster), cloud)
        cards += found["cards"]
        notes += found["notes"]
    priced = [c for c in cards if c.get("monthly_savings_nanos")]
    total = sum(c["monthly_savings_nanos"] for c in priced)
    cards.sort(key=lambda c: (-(c.get("monthly_savings_nanos") or 0), {"high": 0, "medium": 1, "low": 2}[c["severity"]], c["cluster"], c["title"]))
    return {"cards": cards, "waiting": waiting, "notes": notes, "min_hours": MIN_HOURS,
            "totals": {"cards": len(cards), "priced": len(priced), "monthly_savings_nanos": total, "monthly_savings": money(total) if priced else None}}


def _card(cloud: str, rule: str, s: dict, bill: dict | None, key: tuple, **fields) -> dict:
    cluster = s["cluster"]
    resource = "/".join((cluster,) + key)
    saving = fields.pop("monthly_savings_nanos", None)
    return {"id": rec_id(cloud, rule, cluster, *key), "service": "kubernetes", "cloud": cloud, "rule_id": rule, "family": FAMILY[rule],
            "cluster": cluster, "region": s.get("region") or "", "account_id": (bill or {}).get("account") or "",
            "resource_id": resource, "resource_arn": "k8s:" + resource, "learn": LEARN[rule],
            "monthly_savings_nanos": saving, "monthly_savings": money(saving) if saving else None,
            "monthly_savings_usd": float((Decimal(saving) / Decimal(10**9)).quantize(Decimal("0.01"), ROUND_HALF_EVEN)) if saving else None,
            "current_monthly_cost_usd": None, **fields}


def _cluster_cards(s: dict, bill: dict | None, cloud: str) -> dict:
    cards, notes, after = [], [], {}
    for (ns, kind, name), containers in sorted(_workloads(s).items()):
        if system(ns) or kind == "Node":  # cloud and add-on components, and static pods
            continue
        rows, lines, freed_cpu, freed_mem, unset, oom = [], [], 0, 0, [], []
        scaled = (containers[0].get("autoscaler") or {}).get("metrics") or []
        pods = max((c.get("pods") or 0 for c in containers), default=0) or 1
        for c in containers:
            if (c.get("measured_hours") or 0) < MIN_HOURS:
                continue
            want = _proposal(c)
            cpu_now, mem_now = c.get("cpu_request_m"), c.get("memory_request")
            after[(ns, kind, name, c["container"])] = {"cpu": cpu_now if cpu_now is not None else want["cpu_request_m"] or 0,
                                                       "mem": mem_now if mem_now is not None else want["memory_request"] or 0, "pods": pods, "kind": kind}
            if c.get("oom_kills"):
                limit = c.get("memory_limit")
                new_limit = _up(Decimal(limit) * OOM_LIMIT, MEMORY_STEP, MEMORY_FLOOR) if limit else None
                new_req = max(mem_now or 0, want["memory_request"] or 0)
                oom.append((c, new_limit, new_req))
                continue
            if cpu_now is None or mem_now is None:
                unset.append((c, want))
                continue
            cpu_new = want["cpu_request_m"] if want["cpu_request_m"] and cpu_now >= want["cpu_request_m"] * OVER and cpu_now - want["cpu_request_m"] >= MIN_FREED_CPU_M else None
            mem_new = want["memory_request"] if want["memory_request"] and mem_now >= want["memory_request"] * OVER and mem_now - want["memory_request"] >= MIN_FREED_MEMORY else None
            if mem_new and c.get("memory_limit") and mem_new > c["memory_limit"]:
                mem_new = None
            if not (cpu_new or mem_new):
                continue
            after[(ns, kind, name, c["container"])].update(cpu=cpu_new or cpu_now, mem=mem_new or mem_now)
            freed_cpu += (cpu_now - (cpu_new or cpu_now)) * pods
            freed_mem += (mem_now - (mem_new or mem_now)) * pods
            rows.append({"container": c["container"], "cpu_proposed_m": cpu_new or cpu_now, "memory_proposed_bytes": mem_new or mem_now,
                         "cpu_request": _cpu(cpu_now), "cpu_proposed": _cpu(cpu_new or cpu_now),
                         "memory_request": _mem(mem_now), "memory_proposed": _mem(mem_new or mem_now),
                         "cpu_p95": _cpu(c["cpu_used_m"]["p95"]), "cpu_max": _cpu(c["cpu_used_m"]["max"]),
                         "memory_p95": _mem((c.get("memory_used") or {}).get("p95")), "memory_max": _mem((c.get("memory_used") or {}).get("max")),
                         "hours": c["measured_hours"]})
            lines.append(_command(ns, kind, name, c["container"], {"cpu": _cpu(cpu_new) if cpu_new else None, "memory": _mem(mem_new) if mem_new else None}))
        key = (ns, kind, name)
        if rows:
            hpa = "cpu" in scaled
            cards.append(_card(cloud, "k8s-rightsize", s, bill, key, namespace=ns, kind=kind, workload=name,
                               title="Requests far above what the workload uses",
                               action="Lower the requests to what it used, plus headroom",
                               severity="medium", confidence="medium" if hpa else "high",
                               why=("An autoscaler scales this workload on CPU as a share of its request: lower its target utilisation with the request, or it adds pods."
                                    if hpa else f"Measured for {min(r['hours'] for r in rows)} hours or more; the proposal is the p95 CPU plus a quarter and the highest memory plus 15%."),
                               risk="low", effort="Low", containers=rows, change="\n".join(lines),
                               frees={"cpu": _cores(freed_cpu), "memory": _gib(freed_mem), "cpu_m": freed_cpu, "memory_bytes": freed_mem},
                               saving_basis="Saves money only when the cluster runs on fewer nodes: see the cluster's card."))
        if unset:
            cards.append(_card(cloud, "k8s-requests-unset", s, bill, key + ("unset",), namespace=ns, kind=kind, workload=name,
                               title="Containers without requests",
                               action="Set requests from what the containers used",
                               severity="medium", confidence="high", risk="low", effort="Low",
                               why="Without requests the scheduler cannot plan for these pods, they are the first evicted when a node is short, and their cost cannot be split fairly.",
                               containers=[{"container": c["container"], "cpu_proposed_m": c.get("cpu_request_m") or w["cpu_request_m"],
                                            "memory_proposed_bytes": c.get("memory_request") or w["memory_request"],
                                            "cpu_request": _cpu(c.get("cpu_request_m")), "cpu_proposed": _cpu(c.get("cpu_request_m") or w["cpu_request_m"]),
                                            "memory_request": _mem(c.get("memory_request")), "memory_proposed": _mem(c.get("memory_request") or w["memory_request"]),
                                            "cpu_p95": _cpu((c.get("cpu_used_m") or {}).get("p95")), "cpu_max": _cpu((c.get("cpu_used_m") or {}).get("max")),
                                            "memory_p95": _mem((c.get("memory_used") or {}).get("p95")), "memory_max": _mem((c.get("memory_used") or {}).get("max")),
                                            "hours": c["measured_hours"]} for c, w in unset],
                               change="\n".join(_command(ns, kind, name, c["container"], {"cpu": None if c.get("cpu_request_m") is not None else _cpu(w["cpu_request_m"]),
                                                                                         "memory": None if c.get("memory_request") is not None else _mem(w["memory_request"])})
                                                for c, w in unset),
                               saving_basis="Not a saving: requests make the cluster's cost and capacity readable."))
        if oom:
            cards.append(_card(cloud, "k8s-oom", s, bill, key + ("oom",), namespace=ns, kind=kind, workload=name,
                               title="Container killed for running out of memory",
                               action="Raise the memory limit, and the request to the highest use seen",
                               severity="high", confidence="high", risk="low", effort="Low",
                               why="The kernel stopped the container because it reached its memory limit. Each kill restarts it.",
                               containers=[{"container": c["container"], "memory_limit_proposed_bytes": lim, "memory_proposed_bytes": req,
                                            "oom_kills": c["oom_kills"], "memory_limit": _mem(c.get("memory_limit")),
                                            "memory_limit_proposed": _mem(lim) if lim else "set one above the highest use",
                                            "memory_request": _mem(c.get("memory_request")), "memory_proposed": _mem(req), "memory_max": _mem((c.get("memory_used") or {}).get("max")),
                                            "hours": c["measured_hours"]} for c, lim, req in oom],
                               change="\n".join(_command(ns, kind, name, c["container"], {"memory": _mem(req) if req else None}, {"memory": _mem(lim) if lim else None})
                                                for c, lim, req in oom),
                               saving_basis="Costs a little more: the container is given the memory it needs."))
    for v in s.get("volumes") or []:
        if v.get("phase") == "Bound" and v.get("in_use") is False and not system(v.get("namespace") or ""):
            cards.append(_card(cloud, "k8s-volume-unused", s, bill, (v["namespace"], "pvc", v["claim"]), namespace=v["namespace"], kind="PersistentVolumeClaim",
                               workload=v["claim"], title="Volume no pod uses", action="Take a snapshot, then delete the claim",
                               severity="low", confidence="medium", risk="medium", effort="Low",
                               why="The claim is bound, so its disk is billed, but no running pod mounts it. A job that runs now and then may still need it.",
                               containers=[], volume={"size": _gib(v.get("size") or 0), "storage_class": v.get("storage_class") or ""},
                               change=f"kubectl -n {v['namespace']} delete pvc {v['claim']}\n# first: snapshot the disk; check the storage class's reclaim policy (Delete removes the disk)",
                               saving_basis="Not priced: the bill does not tie this disk to its claim."))
    fewer = _fewer_nodes(s, bill, cloud, after)
    if fewer.get("card"):
        cards.append(fewer["card"])
    notes += fewer.get("notes", [])
    return {"cards": cards, "notes": notes}


def _fewer_nodes(s: dict, bill: dict | None, cloud: str, after: dict) -> dict:
    """How many nodes the requests need once every proposed change is made, and what the rest cost on the bill."""
    nodes = [n for n in s.get("nodes") or [] if n.get("compute") not in SERVERLESS]  # serverless capacity is billed per pod: no nodes to remove
    cluster = s["cluster"]
    if not nodes:
        return {}
    auto = any(n.get("compute") == "auto" for n in nodes)
    shapes = {(n.get("instance_type"), n.get("cpu_allocatable_m"), n.get("memory_allocatable")) for n in nodes}
    if len(shapes) != 1:
        return {"notes": [f"{cluster}: nodes of more than one size, so the number of nodes needed is not worked out."]}
    _, cpu_node, mem_node = next(iter(shapes))
    if not cpu_node or not mem_node:
        return {}
    measured = {(c["namespace"], c["kind"], c["workload"], c["container"]) for c in s.get("containers") or []}
    for c in s.get("containers") or []:  # system and unmeasured containers keep what they ask for now
        k = (c["namespace"], c["kind"], c["workload"], c["container"])
        if k not in after:
            after[k] = {"cpu": c.get("cpu_request_m") or 0, "mem": c.get("memory_request") or 0, "pods": c.get("pods") or 1, "kind": c["kind"]}
    if not measured:
        return {}
    per_node = [v for v in after.values() if v["kind"] in ("DaemonSet", "Node")]
    rest = [v for v in after.values() if v["kind"] not in ("DaemonSet", "Node")]
    ds_cpu, ds_mem = sum(v["cpu"] for v in per_node), sum(v["mem"] for v in per_node)  # one pod of each on every node
    room_cpu, room_mem = Decimal(cpu_node) * NODE_FILL - ds_cpu, Decimal(mem_node) * NODE_FILL - ds_mem
    if room_cpu <= 0 or room_mem <= 0:
        return {"notes": [f"{cluster}: the add-ons on every node already fill three quarters of it, so fewer nodes are not worked out."]}
    need_cpu = sum(Decimal(v["cpu"]) * Decimal(str(v["pods"])) for v in rest)
    need_mem = sum(Decimal(v["mem"]) * Decimal(str(v["pods"])) for v in rest)
    count = len(nodes)
    needed = max(int(math.ceil(need_cpu / room_cpu)), int(math.ceil(need_mem / room_mem)), 2 if count >= 2 else 1)
    if needed >= count:
        return {}
    node_nanos = (bill or {}).get("nodes_nanos") or 0
    saving = int((Decimal(node_nanos) * (count - needed) / count).quantize(Decimal(1), ROUND_HALF_EVEN)) if node_nanos > 0 else None
    pool = next(iter({n.get("pool") for n in nodes}), "") or ""
    card = _card(cloud, "k8s-fewer-nodes", s, bill, ("nodes",), namespace="", kind="Cluster", workload=cluster,
                 title=f"{needed} nodes would hold what runs on {count}",
                 action=f"Run on {needed} nodes: let the cluster autoscaler remove the rest, or lower the node pool's size",
                 severity="high" if saving else "medium", confidence="medium", risk="medium", effort="Medium",
                 why=(f"Requests after the proposed changes fill {needed} nodes of this size to three quarters, counting the add-ons that run on every node. "
                      "Make the workload changes first: the nodes are freed by them."),
                 containers=[], nodes={"now": count, "needed": needed, "instance_type": next(iter(shapes))[0], "pool": pool,
                                       "cpu_requested": _cores(int(need_cpu) + ds_cpu * count), "memory_requested": _gib(int(need_mem) + ds_mem * count)},
                 change=("# EKS Auto Mode removes the nodes by itself once the requests are lower: make the workload changes" if auto else
                         "# with the cluster autoscaler or Karpenter, removing pods' excess requests lets it remove nodes on its own\n"
                         + {"aws": f"aws eks update-nodegroup-config --cluster-name {cluster} --nodegroup-name {pool or '<node group>'} --scaling-config minSize={needed},desiredSize={needed}",
                            "gcp": f"gcloud container clusters resize {cluster} --node-pool {pool or '<node pool>'} --num-nodes {needed}",
                            "azure": f"az aks nodepool scale --cluster-name {cluster} --name {pool or '<node pool>'} --node-count {needed} --resource-group <group>"}[cloud]),
                 monthly_savings_nanos=saving,
                 saving_basis=(f"{count - needed} of {count} nodes' cost in the last 30 days of the bill." if saving else
                               "Not priced: the bill has no node cost for this cluster yet."))
    return {"card": card}
