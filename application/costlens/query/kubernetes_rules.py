"""What to change in Kubernetes (phase 3): CostLens's own checks on what the collector measured, priced only from the bill. Read only.

Each check reads the 30-day summary the hourly job makes from the collector's reports (workflow/kube_reports.rollup) and, for a saving,
the node cost of the cluster in the last 30 days of the bill (query/kubernetes.report). Nothing here changes a cluster: a card gives the
exact change, a person makes it where the workload is defined (its manifest, Helm values or GitOps repository), and the collector shows
whether it was made (workflow/kube_decisions).

Money is counted once. Lower requests save money only when the cluster then runs on fewer nodes, so the saving sits on one card per
cluster ("fewer nodes"), worked out from the requests after every proposed change; the workload cards say how much they free and carry no
amount of their own. Where the bill has no node cost for the cluster, or its nodes are not all of one size, nothing is priced.

A check fires only on a container measured for min_hours hours (a day), so a quiet first day is not read as a quiet workload. System namespaces
(kube-system and the cloud's own add-ons) are left out: their requests are set by the cloud or the add-on, not by the team.
"""
from __future__ import annotations

import hashlib
import math
import re
from decimal import ROUND_HALF_EVEN, Decimal

from .. import rules_store
from .money_text import money

# The thresholds (a day of measurements, headroom, floors and steps, what counts as over-requested, how full nodes are planned,
# and so on) and each check's links are in the rules table, partition "k8s" (rules_store), never in the code (owner's decision,
# 29 December 2026). _s(name) reads one; a check switched off there makes no card.
SYSTEM = re.compile(r"^(kube-system|kube-public|kube-node-lease|gke-.+|gmp-.+|calico-.+|tigera-.+|aks-.+|azure-.+|amazon-.+|aws-.+|cattle-.+)$")
KINDS = {"Deployment": "deployment", "StatefulSet": "statefulset", "DaemonSet": "daemonset", "ReplicaSet": "replicaset", "Job": "job"}
SERVERLESS = ("fargate", "autopilot", "virtual")  # billed per pod, not per node
FAMILY = {"k8s-rightsize": "k8s_workload", "k8s-requests-unset": "k8s_workload", "k8s-oom": "k8s_workload", "k8s-hpa-floor": "k8s_workload",
          "k8s-volume-unused": "k8s_volume", "k8s-fewer-nodes": "k8s_cluster", "k8s-spot": "k8s_cluster", "k8s-graviton": "k8s_cluster",
          "k8s-node-size": "k8s_cluster", "k8s-commitment": "k8s_cluster"}
HOURS_A_MONTH = 730
# x86 EC2 families and the Graviton family that does the same job, with the sizes the Graviton family has
GRAVITON = {**{f: "t4g" for f in ("t3", "t3a")}, **{f: "m7g" for f in ("m5", "m5a", "m6i", "m6a", "m7i", "m7a")},
            **{f: "c7g" for f in ("c5", "c5a", "c6i", "c6a", "c7i", "c7a")}, **{f: "r7g" for f in ("r5", "r5a", "r6i", "r6a", "r7i", "r7a")}}
GRAVITON_SIZES = {"t4g": ("nano", "micro", "small", "medium", "large", "xlarge", "2xlarge"),
                  **{f: ("medium", "large", "xlarge", "2xlarge", "4xlarge", "8xlarge", "12xlarge", "16xlarge") for f in ("m7g", "c7g", "r7g")}}
AWS_SIZES = ("nano", "micro", "small", "medium", "large", "xlarge", "2xlarge", "4xlarge", "8xlarge", "12xlarge", "16xlarge", "24xlarge")
COMMITMENT = {"aws": "a Compute Savings Plan", "gcp": "a committed use discount", "azure": "an Azure savings plan for compute"}
SPOT_LABEL = {"aws": "eks.amazonaws.com/capacityType: SPOT", "gcp": "cloud.google.com/gke-spot: \"true\"",
              "azure": "kubernetes.azure.com/scalesetpriority: spot (and its NoSchedule taint)"}


def _s(name: str):
    """One Kubernetes threshold from the rules table; fractions as Decimal, so money and requests stay exact."""
    value = rules_store.setting("k8s", name)
    if value is None:
        raise rules_store.RulesUnavailable(f"The Kubernetes setting {name} is not in the rules table.")
    return Decimal(str(value)) if isinstance(value, float) else value


def _t(rule: str, field: str, **values) -> str:
    """A rule's title or action as the rules table has it (owner's decision, 30 December 2026). {names} in it are filled with what the
    check measured; a text that names something the check does not give is shown as it is."""
    text = (rules_store.by_id("k8s").get(rule) or {}).get(field)
    if not text:
        raise rules_store.RulesUnavailable(f"The Kubernetes rule {rule} has no {field} in the rules table.")
    try:
        return str(text).format(**values)
    except (KeyError, IndexError, ValueError):
        return str(text)


def _n(count: int, noun: str) -> str:
    return f"{count} {noun}{'s' if count != 1 else ''}"


def _learn(rule: str, cloud: str) -> str | None:
    doc = rules_store.by_id("k8s").get(rule) or {}
    return (doc.get("sources_by_cloud") or {}).get(cloud) or next(iter(doc.get("sources") or []), None)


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
    return {"cpu_request_m": _up(Decimal(cpu["p95"]) * _s("cpu_headroom"), _s("cpu_step_m"), _s("cpu_floor_m")) if cpu.get("p95") is not None else None,
            "memory_request": _up(Decimal(mem["max"]) * _s("memory_headroom"), _s("memory_step"), _s("memory_floor")) if mem.get("max") is not None else None}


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


def check(summaries: list[dict], bill: dict | None, cloud: str, prices: dict | None = None) -> dict:
    """The cards for every cluster of one cloud, the clusters still being measured, and the total saving (counted once).
    prices: {(instance type, region): hourly list price in US dollars, or None}, for the types price_asks names."""
    cards, waiting, notes = [], [], []
    for s in summaries:
        cluster = s["cluster"]
        measured = max((c.get("measured_hours") or 0 for c in s.get("containers") or []), default=0)
        if measured < _s("min_hours"):  # the node checks read what the nodes are, not how they were used: they need no day of measurements
            waiting.append({"cluster": cluster, "hours": measured, "needs": _s("min_hours"),
                            "text": f"{cluster}: measured for {measured} of the {_s("min_hours")} hours the workload checks need. The node checks are below."})
            cards += _node_cards(s, _bill_cluster(bill, cluster), cloud, prices or {})
            cards += collector_cards(s, _bill_cluster(bill, cluster), cloud)
            continue
        found = _cluster_cards(s, _bill_cluster(bill, cluster), cloud, prices or {})
        cards += found["cards"] + collector_cards(s, _bill_cluster(bill, cluster), cloud)
        notes += found["notes"]
    cards = [c for c in cards if rules_store.on("k8s", c["rule_id"])]  # a check switched off in the rules table makes no card
    priced = [c for c in cards if c.get("monthly_savings_nanos") and c["counted"]]  # list-price estimates overlap the fewer-nodes card: shown, not added
    total = sum(c["monthly_savings_nanos"] for c in priced)
    cards.sort(key=lambda c: (-(c.get("monthly_savings_nanos") or 0), {"high": 0, "medium": 1, "low": 2}[c["severity"]], c["cluster"], c["title"]))  # the biggest saving first
    return {"cards": cards, "waiting": waiting, "notes": notes, "min_hours": _s("min_hours"),
            "totals": {"cards": len(cards), "priced": len(priced), "monthly_savings_nanos": total, "monthly_savings": money(total) if priced else None}}


def _card(cloud: str, rule: str, s: dict, bill: dict | None, key: tuple, **fields) -> dict:
    cluster = s["cluster"]
    resource = "/".join((cluster,) + key)
    saving = fields.pop("monthly_savings_nanos", None)
    family = fields.pop("family", None) or FAMILY[rule]
    return {"id": rec_id(cloud, rule, cluster, *key), "service": "kubernetes", "cloud": cloud, "rule_id": rule, "family": family,
            "cluster": cluster, "region": s.get("region") or "", "account_id": (bill or {}).get("account") or "",
            "resource_id": resource, "resource_arn": "k8s:" + resource, "learn": _learn(rule, cloud),
            "counted": True,
            "monthly_savings_nanos": saving, "monthly_savings": money(saving) if saving else None,
            "monthly_savings_usd": float((Decimal(saving) / Decimal(10**9)).quantize(Decimal("0.01"), ROUND_HALF_EVEN)) if saving else None,
            "current_monthly_cost_usd": None, **fields}


def _cluster_cards(s: dict, bill: dict | None, cloud: str, prices: dict | None = None) -> dict:
    cards, notes, after = [], [], {}
    for (ns, kind, name), containers in sorted(_workloads(s).items()):
        if system(ns) or kind == "Node":  # cloud and add-on components, and static pods
            continue
        rows, lines, freed_cpu, freed_mem, unset, oom = [], [], 0, 0, [], []
        scaled = (containers[0].get("autoscaler") or {}).get("metrics") or []
        pods = max((c.get("pods") or 0 for c in containers), default=0) or 1
        floor = _hpa_floor(containers)  # idle pods held by the autoscaler's floor: lower the floor, not the requests the autoscaler scales on
        for c in containers:
            if (c.get("measured_hours") or 0) < _s("min_hours"):
                continue
            want = _proposal(c)
            cpu_now, mem_now = c.get("cpu_request_m"), c.get("memory_request")
            after[(ns, kind, name, c["container"])] = {"cpu": cpu_now if cpu_now is not None else want["cpu_request_m"] or 0,
                                                       "mem": mem_now if mem_now is not None else want["memory_request"] or 0, "pods": pods, "kind": kind}
            if c.get("oom_kills"):
                limit = c.get("memory_limit")
                new_limit = _up(Decimal(limit) * _s("oom_limit"), _s("memory_step"), _s("memory_floor")) if limit else None
                new_req = max(mem_now or 0, want["memory_request"] or 0)
                oom.append((c, new_limit, new_req))
                continue
            if cpu_now is None or mem_now is None:
                unset.append((c, want))
                continue
            if floor:
                continue
            cpu_new = want["cpu_request_m"] if want["cpu_request_m"] and cpu_now >= want["cpu_request_m"] * _s("over") and cpu_now - want["cpu_request_m"] >= _s("min_freed_cpu_m") else None
            mem_new = want["memory_request"] if want["memory_request"] and mem_now >= want["memory_request"] * _s("over") and mem_now - want["memory_request"] >= _s("min_freed_memory") else None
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
                               title=_t("k8s-rightsize", "title"), action=_t("k8s-rightsize", "action"),
                               severity="medium", confidence="medium" if hpa else "high",
                               why=("An autoscaler scales this workload on CPU as a share of its request: lower its target utilisation with the request, or it adds pods."
                                    if hpa else f"Measured for {min(r['hours'] for r in rows)} hours or more; the proposal is the p95 CPU plus a quarter and the highest memory plus 15%."),
                               risk="low", effort="Low", containers=rows, change="\n".join(lines),
                               frees={"cpu": _cores(freed_cpu), "memory": _gib(freed_mem), "cpu_m": freed_cpu, "memory_bytes": freed_mem},
                               saving_basis="Saves money only when the cluster runs on fewer nodes: see the cluster's card."))
        if floor and not oom:
            for c in containers:
                if (ns, kind, name, c["container"]) in after:
                    after[(ns, kind, name, c["container"])]["pods"] = floor["proposed"]
            cmd = (f"kubectl -n {ns} get hpa  # the autoscaler of {kind}/{name}\n"
                   f"kubectl -n {ns} patch hpa <name> -p '{{\"spec\":{{\"minReplicas\":{floor['proposed']}}}}}'")
            cards.append(_card(cloud, "k8s-hpa-floor", s, bill, key + ("hpa",), namespace=ns, kind=kind, workload=name,
                               title=_t("k8s-hpa-floor", "title"), action=_t("k8s-hpa-floor", "action", min=floor["min"], proposed=floor["proposed"]),
                               severity="medium", confidence="medium", risk="low", effort="Low",
                               why=(f"In {floor['hours']} hours the workload never ran more than its minimum of {floor['min']} pods, and its busiest container used "
                                    f"{floor['busy']} of its CPU request at the p95. {floor['proposed']} pods would each use about {floor['after']}; the autoscaler still adds pods when load rises."),
                               containers=[], hpa=floor, change=cmd,
                               frees={"cpu": _cores(floor["freed_cpu_m"]), "memory": _gib(floor["freed_memory"]), "cpu_m": floor["freed_cpu_m"], "memory_bytes": floor["freed_memory"]},
                               saving_basis="Saves money only when the cluster runs on fewer nodes: see the cluster's card."))
        if unset:
            cards.append(_card(cloud, "k8s-requests-unset", s, bill, key + ("unset",), namespace=ns, kind=kind, workload=name,
                               title=_t("k8s-requests-unset", "title"), action=_t("k8s-requests-unset", "action"),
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
                               title=_t("k8s-oom", "title"), action=_t("k8s-oom", "action"),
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
                               workload=v["claim"], title=_t("k8s-volume-unused", "title"), action=_t("k8s-volume-unused", "action"),
                               severity="low", confidence="medium", risk="medium", effort="Low",
                               why="The claim is bound, so its disk is billed, but no running pod mounts it. A job that runs now and then may still need it.",
                               containers=[], volume={"size": _gib(v.get("size") or 0), "storage_class": v.get("storage_class") or ""},
                               change=f"kubectl -n {v['namespace']} delete pvc {v['claim']}\n# first: snapshot the disk; check the storage class's reclaim policy (Delete removes the disk)",
                               saving_basis="Not priced: the bill does not tie this disk to its claim."))
    fewer = _fewer_nodes(s, bill, cloud, after)
    if fewer.get("card"):
        cards.append(fewer["card"])
    notes += fewer.get("notes", [])
    cards += _node_cards(s, bill, cloud, prices or {})
    return {"cards": cards, "notes": notes}


def _node_cards(s: dict, bill: dict | None, cloud: str, prices: dict) -> list[dict]:
    return [c for c in (_spot(s, bill, cloud), _graviton(s, bill, cloud, prices), _node_size(s, bill, cloud), _commitment(s, bill, cloud)) if c]


def _hpa_floor(containers: list[dict]) -> dict | None:
    """An autoscaler whose minimum the workload never rose above, while its pods sat mostly idle: the floor can come down."""
    scaler = containers[0].get("autoscaler") or {}
    low = scaler.get("min")
    if not low or low < 3:  # two pods stay for availability, so a floor of 2 or less is left alone
        return None
    measured = [c for c in containers if (c.get("measured_hours") or 0) >= _s("min_hours") and c.get("cpu_request_m") and (c.get("cpu_used_m") or {}).get("p95") is not None]
    if not measured or any(c.get("pods_max") is None or c["pods_max"] > low for c in containers):
        return None
    busy = max(Decimal(c["cpu_used_m"]["p95"]) / Decimal(c["cpu_request_m"]) for c in measured)
    if busy > _s("hpa_busy"):
        return None
    proposed = max(2, int(math.ceil(Decimal(low) * busy / _s("hpa_target"))))
    if proposed >= low:
        return None
    gone = low - proposed
    return {"min": low, "proposed": proposed, "max": scaler.get("max"), "hours": min(c["measured_hours"] for c in measured),
            "busy": f"{int(busy * 100)}%", "after": f"{int(busy * low / proposed * 100)}%",
            "freed_cpu_m": gone * sum(c.get("cpu_request_m") or 0 for c in containers), "freed_memory": gone * sum(c.get("memory_request") or 0 for c in containers)}


def _servers(s: dict) -> list[dict]:
    return [n for n in s.get("nodes") or [] if n.get("compute") not in SERVERLESS]


def _one_size(nodes: list[dict]) -> tuple | None:
    shapes = {(n.get("instance_type"), n.get("cpu_allocatable_m"), n.get("memory_allocatable")) for n in nodes}
    return next(iter(shapes)) if len(shapes) == 1 else None


def _spot(s: dict, bill: dict | None, cloud: str) -> dict | None:
    """A cluster on on-demand nodes only, running workloads that can lose a pod: a Spot node pool takes them for less."""
    nodes = _servers(s)
    if not nodes or any(n.get("spot") for n in nodes) or all(n.get("gpus") for n in nodes):
        return None
    movable, stay = [], 0
    for (ns, kind, name), containers in sorted(_workloads(s).items()):
        if system(ns) or kind in ("DaemonSet", "Node"):
            continue
        if kind in ("Deployment", "ReplicaSet") and max((c.get("pods") or 0) for c in containers) >= 2:
            movable.append(f"{ns}/{name}")
        else:
            stay += 1
    if not movable:
        return None
    cluster, auto = s["cluster"], any(n.get("compute") == "auto" for n in nodes)
    kind_ = (_one_size(nodes) or (nodes[0].get("instance_type"),))[0] or "<machine type>"
    pool_cmd = {"aws": (f"eksctl create nodegroup --cluster {cluster} --name spot --spot --instance-types {kind_},<a second type of the same size> --nodes-min 0 --nodes-max {len(nodes)}"
                        if not auto else "# EKS Auto Mode: allow Spot in the NodePool's requirements: karpenter.sh/capacity-type In [spot, on-demand]"),
                "gcp": f"gcloud container node-pools create spot --cluster {cluster} --spot --machine-type {kind_} --enable-autoscaling --min-nodes 0 --max-nodes {len(nodes)}",
                "azure": (f"az aks nodepool add --cluster-name {cluster} --resource-group <group> --name spot --priority Spot --eviction-policy Delete "
                          f"--spot-max-price -1 --node-vm-size {kind_} --enable-cluster-autoscaler --min-count 0 --max-count {len(nodes)}")}[cloud]
    return _card(cloud, "k8s-spot", s, bill, ("spot",), namespace="", kind="Cluster", workload=cluster,
                 title=_t("k8s-spot", "title", workloads=_n(len(movable), "workload")), action=_t("k8s-spot", "action"),
                 severity="medium", confidence="medium", risk="medium", effort="Medium",
                 why=(f"Every node of the cluster is on-demand. These workloads run two or more pods of a Deployment, so losing one Spot node at two minutes' "
                      f"notice leaves the others serving. {stay} other workload{'s' if stay != 1 else ''} (one pod, stateful or a job) stay on on-demand nodes."),
                 containers=[], workloads=movable[:20], more_workloads=max(0, len(movable) - 20),
                 change=pool_cmd + f"\n# then let the workloads go there: a node affinity or selector for {SPOT_LABEL[cloud]}, and a PodDisruptionBudget for each",
                 counted=False, saving_basis="Not priced: Spot prices change by zone and by the hour. The cloud's Spot price history shows today's discount for this type.")


def graviton_type(instance_type: str) -> str | None:
    family, _, size = (instance_type or "").partition(".")
    target = GRAVITON.get(family)
    return f"{target}.{size}" if target and size in GRAVITON_SIZES[target] else None


def price_asks(summaries: list[dict], cloud: str) -> list[dict]:
    """The node types whose list prices the checks need: each x86 EKS node type and its Graviton twin."""
    if cloud != "aws":
        return []
    asks = []
    for s in summaries:
        for n in _servers(s):
            twin = graviton_type(n.get("instance_type"))
            if twin and (n.get("arch") or "") in ("", "amd64"):
                asks += [{"instance_type": n["instance_type"], "region": n.get("region") or s.get("region") or ""}, {"instance_type": twin, "region": n.get("region") or s.get("region") or ""}]
    return asks


def _graviton(s: dict, bill: dict | None, cloud: str, prices: dict) -> dict | None:
    """EKS nodes on x86 types that have a Graviton twin: the same job for less, once every image is built for arm64."""
    if cloud != "aws":
        return None
    groups: dict = {}
    for n in _servers(s):
        twin = graviton_type(n.get("instance_type"))
        if twin and (n.get("arch") or "") in ("", "amd64") and not n.get("gpus"):
            region = n.get("region") or s.get("region") or ""
            groups.setdefault((n["instance_type"], twin, region), []).append(n)
    if not groups:
        return None
    rows, saving, complete = [], 0, True
    for (now, twin, region), nodes in sorted(groups.items()):
        old, new = prices.get((now, region)), prices.get((twin, region))
        each = (old - new) * HOURS_A_MONTH if old is not None and new is not None else None
        if each is None:
            complete = False
        elif each > 0:
            saving += int((each * len(nodes) * 10**9).to_integral_value(ROUND_HALF_EVEN))
        rows.append({"from": now, "to": twin, "nodes": len(nodes), "region": region,
                     "from_hourly": f"${old}" if old is not None else None, "to_hourly": f"${new}" if new is not None else None})
    count = sum(r["nodes"] for r in rows)
    cluster = s["cluster"]
    change = ("# 1. every image must have an arm64 build: docker manifest inspect <image> | grep arm64\n"
              + "\n".join(f"eksctl create nodegroup --cluster {cluster} --name arm-{r['to'].replace('.', '-')} --instance-types {r['to']} --nodes {r['nodes']}" for r in rows)
              + "\n# 2. move the workloads (kubectl drain the old nodes), then delete the old node group")
    return _card(cloud, "k8s-graviton", s, bill, ("graviton",), namespace="", kind="Cluster", workload=cluster,
                 title=_t("k8s-graviton", "title", nodes=_n(count, "node")), action=_t("k8s-graviton", "action"),
                 severity="medium", confidence="medium" if complete else "low", risk="medium", effort="Medium",
                 why="Graviton instances do the same work as these x86 types for a lower hourly price. Images must be built for arm64 (multi-architecture), or their pods will not start.",
                 containers=[], graviton=rows, change=change, counted=False,
                 monthly_savings_nanos=saving if saving and complete else None,
                 saving_basis=("At on-demand list prices for 730 hours, in US dollars, before your discounts and Savings Plans. Not added to the total: "
                               "it overlaps the fewer-nodes card, and a Savings Plan already lowers what x86 costs you." if saving and complete else
                               "Not priced: the AWS price list gave no single price for one of the types."))


def _next_size(instance_type: str, cloud: str) -> str | None:
    if cloud != "aws":
        return None
    family, _, size = (instance_type or "").partition(".")
    return f"{family}.{AWS_SIZES[AWS_SIZES.index(size) + 1]}" if size in AWS_SIZES[:-1] else None


def _node_size(s: dict, bill: dict | None, cloud: str) -> dict | None:
    """Small nodes where what runs on every node (DaemonSets) takes a large share: fewer, larger nodes carry that share fewer times."""
    nodes = _servers(s)
    shape = _one_size(nodes)
    if len(nodes) < 3 or not shape or not shape[1] or not shape[2]:
        return None
    daemons = [c for c in s.get("containers") or [] if c.get("kind") == "DaemonSet"]
    cpu = sum(c.get("cpu_request_m") or 0 for c in daemons)
    mem = sum(c.get("memory_request") or 0 for c in daemons)
    share = max(Decimal(cpu) / Decimal(shape[1]), Decimal(mem) / Decimal(shape[2]))
    if share < _s("daemon_share"):
        return None
    cluster, bigger = s["cluster"], _next_size(shape[0], cloud)
    pct = f"{int(share * 100)}%"
    spent = int((Decimal((bill or {}).get("nodes_nanos") or 0) * share).to_integral_value(ROUND_HALF_EVEN))
    target = bigger or "<a type with twice the CPU and memory>"
    change = {"aws": f"eksctl create nodegroup --cluster {cluster} --name larger --instance-types {target} --nodes {max(1, len(nodes) // 2)}",
              "gcp": f"gcloud container node-pools create larger --cluster {cluster} --machine-type {target} --num-nodes {max(1, len(nodes) // 2)}",
              "azure": f"az aks nodepool add --cluster-name {cluster} --resource-group <group> --name larger --node-vm-size {target} --node-count {max(1, len(nodes) // 2)}"}[cloud]
    return _card(cloud, "k8s-node-size", s, bill, ("node-size",), namespace="", kind="Cluster", workload=cluster,
                 title=_t("k8s-node-size", "title", share=pct, node_type=shape[0]),
                 action=_t("k8s-node-size", "action", bigger=f" ({bigger})" if bigger else ""),
                 severity="low", confidence="medium", risk="medium", effort="Medium",
                 why=(f"{len(daemons)} DaemonSet container{'s' if len(daemons) != 1 else ''} ask for {_cpu(cpu)} CPU and {_mem(mem)} on each of the {len(nodes)} nodes. "
                      f"On nodes twice the size they run half as many times, so their share falls to about {int(share * 50)}%."
                      + (f" In the last 30 days that share was about {money(spent)} of the node cost." if spent else "")),
                 containers=[], nodes={"now": len(nodes), "instance_type": shape[0], "bigger": bigger, "daemon_share": pct},
                 change=change + "\n# move the workloads (kubectl drain the old nodes), then remove the old pool",
                 counted=False, saving_basis="Not priced: larger nodes cost more each, and how the pods pack onto them decides the rest.")


def _commitment(s: dict, bill: dict | None, cloud: str) -> dict | None:
    """On-demand nodes that ran in every hour reported for a week or more: steady use a commitment covers for less."""
    hours, floor = s.get("node_hours") or 0, s.get("node_floor") or {}
    steady = sum(floor.values())
    nodes = [n for n in _servers(s) if not n.get("spot")]
    if hours < _s("commit_hours") or not steady or not nodes:
        return None
    cluster = s["cluster"]
    spent = int((Decimal((bill or {}).get("nodes_nanos") or 0) * min(steady, len(nodes)) / len(nodes)).to_integral_value(ROUND_HALF_EVEN)) if (bill or {}).get("nodes_nanos") else 0
    types = ", ".join(f"{n} × {t}" for t, n in sorted(floor.items()))
    return _card(cloud, "k8s-commitment", s, bill, ("commitment",), namespace="", kind="Cluster", workload=cluster,
                 title=_t("k8s-commitment", "title", nodes=_n(steady, "node"), hours=hours),
                 action=_t("k8s-commitment", "action", commitment=COMMITMENT[cloud]),
                 severity="low", confidence="medium", risk="low", effort="Low",
                 why=(f"On-demand nodes that never stopped in {hours} hours: {types}. Steady use like this is what a commitment is for. "
                      + (f"About {money(spent)} of the last 30 days' node cost was theirs. " if spent else "")
                      + "The Commitments page of this cloud shows the coverage you already have and the commitment to buy; buying is done there."),
                 containers=[], steady=floor,
                 change=f"# Commitments page of the {'AWS' if cloud == 'aws' else 'Azure' if cloud == 'azure' else 'Google Cloud'} workspace: "
                        "it sizes the commitment from all compute, these nodes included",
                 counted=False, saving_basis="Not priced here: the commitment covers all compute in the account, so the Commitments page prices it once.")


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
    room_cpu, room_mem = Decimal(cpu_node) * _s("node_fill") - ds_cpu, Decimal(mem_node) * _s("node_fill") - ds_mem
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
                 title=_t("k8s-fewer-nodes", "title", needed=needed, count=count), action=_t("k8s-fewer-nodes", "action", needed=needed),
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


# ------------------------------------------------------------------ general collector checks
# A rule document may carry "collector_check": a test on what the collector measured, with no routine of its own here (owner's
# decision, 30 December 2026):
#   {"on": workload | node_pool | volume | cluster, "where": [[fact, op, value], ...], "non_prod": true, "clouds": [...], "hours": n}
# Every condition must hold. The facts are the fixed lists in FACTS, worked out below from the 30-day summary; ops are OPS. A workload
# is tested only after "hours" measured hours (a day by default), never in a system namespace. non_prod keeps a workload or volume only
# when its env or environment label, or else its namespace's name, says non-production. A general check carries no amount: what it
# frees saves money only when the cluster runs on fewer nodes, and that saving sits on the cluster's own card.
MEASURED = frozenset(FAMILY)  # the checks with a routine of their own above
CHECK_ON = {"workload": "k8s_workload", "node_pool": "k8s_cluster", "volume": "k8s_volume", "cluster": "k8s_cluster"}
OPS = {"lt": lambda a, b: a < b, "le": lambda a, b: a <= b, "gt": lambda a, b: a > b, "ge": lambda a, b: a >= b,
       "eq": lambda a, b: a == b, "ne": lambda a, b: a != b, "in": lambda a, b: a in b}
_ENV_LABELS = ("env", "environment")
_PROD = ("prod", "production", "prd", "live")
_NON_PROD = ("dev", "development", "test", "testing", "qa", "uat", "staging", "stage", "sandbox", "sbx", "nonprod", "non-prod", "demo", "poc", "lab")
_WORD = re.compile(r"[A-Za-z0-9 ._:/-]{0,60}")
_yes = lambda yes, no: lambda v: yes if v else no  # noqa: E731
# fact -> how it reads on a card, for each thing a check can look at
FACTS = {
    "workload": {
        "kind": lambda v: f"a {v}", "pods_min": lambda v: f"never fewer than {_n(v, 'pod')}", "pods_max": lambda v: f"never more than {_n(v, 'pod')}",
        "pods_fixed": _yes("the number of pods never changed", "the number of pods changed"),
        "autoscaled": _yes("it has an autoscaler", "it has no autoscaler"), "hpa_min": lambda v: f"autoscaler minimum {v}", "hpa_max": lambda v: f"autoscaler maximum {v}",
        "hpa_fixed": _yes("the autoscaler's minimum equals its maximum", "the autoscaler has room to scale"),
        "hpa_on_cpu": _yes("the autoscaler scales on CPU", "the autoscaler does not scale on CPU"),
        "cpu_request_unset": _yes("a container has no CPU request", "every container has a CPU request"),
        "cpu_p95_m": lambda v: f"a pod uses {_cpu(v)} of CPU at the p95", "cpu_use_pct": lambda v: f"it uses {v}% of the CPU it asks for at the p95",
        "memory_use_pct": lambda v: f"its highest memory use is {v}% of what it asks for", "hours": lambda v: f"seen in {v} hours",
        "seen_pct": lambda v: f"running in {v}% of the measured hours", "restarts": lambda v: f"{_n(v, 'restart')}"},
    "node_pool": {
        "nodes": lambda v: _n(v, "node"), "spot": _yes("on Spot", "on demand"), "arch": lambda v: f"{v} nodes", "gpus": lambda v: _n(v, "GPU"),
        "cpu_request_pct": lambda v: f"pods ask for {v}% of its CPU", "memory_request_pct": lambda v: f"pods ask for {v}% of its memory"},
    "volume": {
        "phase": lambda v: f"phase {v}", "in_use": _yes("a pod mounts it", "no pod mounts it"), "storage_class": lambda v: f"storage class {v or 'default'}",
        "size_gib": lambda v: f"{v} GiB"},
    "cluster": {
        "nodes": lambda v: _n(v, "node"), "pools": lambda v: _n(v, "node pool"), "arm_nodes": lambda v: f"{_n(v, 'node')} on Arm",
        "spot_nodes": lambda v: f"{_n(v, 'node')} on Spot", "workloads": lambda v: _n(v, "workload"),
        "autoscaled_workloads": lambda v: f"{_n(v, 'workload')} with an autoscaler", "hours": lambda v: f"measured for {v} hours"},
}


def collector_check(spec) -> dict | None:
    """A validated general check, or None: only known facts, known ops and plain values."""
    if not isinstance(spec, dict) or spec.get("on") not in CHECK_ON:
        return None
    where, facts = spec.get("where"), FACTS[spec["on"]]
    if not isinstance(where, list) or not 0 < len(where) <= 8:
        return None

    def plain(v):
        return isinstance(v, (bool, int)) or (isinstance(v, str) and bool(_WORD.fullmatch(v)))
    tests = []
    for cond in where:
        if not (isinstance(cond, list) and len(cond) == 3 and cond[0] in facts and cond[1] in OPS):
            return None
        value = cond[2]
        if cond[1] == "in":
            if not (isinstance(value, list) and 0 < len(value) <= 12 and all(plain(v) for v in value)):
                return None
        elif not plain(value) or (cond[1] in ("lt", "le", "gt", "ge") and (isinstance(value, bool) or not isinstance(value, int))):
            return None
        tests.append((cond[0], cond[1], value))
    clouds = spec.get("clouds") or []
    hours = spec.get("hours")
    if not (isinstance(clouds, list) and all(c in COMMITMENT for c in clouds)) or not (hours is None or (isinstance(hours, int) and not isinstance(hours, bool) and 1 <= hours <= 720)):
        return None
    return {"on": spec["on"], "where": tests, "non_prod": spec.get("non_prod") is True and spec["on"] in ("workload", "volume"), "clouds": list(clouds), "hours": hours}


def collector_checks_on() -> dict[str, tuple[dict, dict]]:
    """rule id -> (its document, its validated check), for the rules that are on and have no routine of their own."""
    found = {}
    for doc in rules_store.documents("k8s"):
        rule = str(doc.get("id", "_"))
        check = None if rule.startswith("_") or rule in MEASURED or doc.get("enabled", True) is False else collector_check(doc.get("collector_check"))
        if check:
            found[rule] = (doc, check)
    return found


def checked(doc: dict) -> bool:
    """Whether CostLens can make a card for this rule: it has a routine of its own, or a general check."""
    return doc.get("id") in MEASURED or collector_check(doc.get("collector_check")) is not None


def _non_prod(namespace: str, labels: dict, words) -> bool:
    words = {str(w).lower() for w in words} if isinstance(words, (list, tuple)) and words else set(_NON_PROD)
    said = next((str(labels[k]).lower() for k in _ENV_LABELS if labels.get(k)), "")
    if said:
        return said in words and said not in _PROD
    text = (namespace or "").lower()
    return bool(set(re.split(r"[^a-z0-9]+", text)) & words) or any("-" in w and w in text for w in words)


def _pct(part, whole) -> int | None:
    return int(Decimal(part) * 100 / Decimal(whole)) if part is not None and whole else None


def _subjects(s: dict, on: str):
    """(key, card fields, facts, labels, measured hours) for everything of one kind in a cluster's summary."""
    cluster, total_hours = s["cluster"], s.get("hours") or 0
    servers = _servers(s)
    if on == "workload":
        for (ns, kind, name), cs in sorted(_workloads(s).items()):
            if system(ns) or kind == "Node":
                continue
            scaler = cs[0].get("autoscaler") or None
            asked_cpu = None if any(c.get("cpu_request_m") is None for c in cs) else sum(c["cpu_request_m"] for c in cs)
            asked_mem = None if any(c.get("memory_request") is None for c in cs) else sum(c["memory_request"] for c in cs)
            used = [(c.get("cpu_used_m") or {}).get("p95") for c in cs]
            cpu = None if any(u is None for u in used) else sum(used)
            mem = [(c.get("memory_used") or {}).get("max") for c in cs]
            hours = max((c.get("hours") or 0 for c in cs), default=0)
            facts = {"kind": kind, "pods_min": min((c.get("pods_min") if c.get("pods_min") is not None else c.get("pods") or 0) for c in cs),
                     "pods_max": max((c.get("pods_max") if c.get("pods_max") is not None else c.get("pods") or 0) for c in cs),
                     "autoscaled": bool(scaler), "hpa_min": (scaler or {}).get("min"), "hpa_max": (scaler or {}).get("max"),
                     "pods_fixed": all(c.get("pods_min") is not None and c.get("pods_min") == c.get("pods_max") for c in cs),
                     "hpa_fixed": bool(scaler and scaler.get("min") and scaler.get("min") == scaler.get("max")) if scaler else None,
                     "hpa_on_cpu": ("cpu" in (scaler.get("metrics") or [])) if scaler else None,
                     "cpu_request_unset": any(c.get("cpu_request_m") is None for c in cs), "cpu_p95_m": cpu, "cpu_use_pct": _pct(cpu, asked_cpu),
                     "memory_use_pct": None if any(m is None for m in mem) else _pct(sum(mem), asked_mem), "hours": hours,
                     "seen_pct": _pct(hours, total_hours), "restarts": max((c.get("restarts") or 0 for c in cs), default=0)}
            yield (ns, kind, name), {"namespace": ns, "kind": kind, "workload": name}, facts, cs[0].get("labels") or {}, min((c.get("measured_hours") or 0 for c in cs), default=0)
    elif on == "node_pool":
        pools: dict = {}
        for n in servers:
            pools.setdefault(n.get("pool") or "(no pool)", []).append(n)
        for pool, nodes in sorted(pools.items()):
            arch = {n.get("arch") or "" for n in nodes}
            facts = {"nodes": len(nodes), "spot": all(n.get("spot") for n in nodes), "arch": next(iter(arch)) if len(arch) == 1 else "mixed",
                     "gpus": sum(n.get("gpus") or 0 for n in nodes),
                     "cpu_request_pct": None if any(n.get("cpu_requested_m") is None for n in nodes) else _pct(sum(n["cpu_requested_m"] for n in nodes), sum(n.get("cpu_allocatable_m") or 0 for n in nodes)),
                     "memory_request_pct": None if any(n.get("memory_requested") is None for n in nodes) else _pct(sum(n["memory_requested"] for n in nodes), sum(n.get("memory_allocatable") or 0 for n in nodes))}
            yield ("pool", pool), {"namespace": "", "kind": "NodePool", "workload": pool}, facts, {}, None
    elif on == "volume":
        for v in s.get("volumes") or []:
            ns = v.get("namespace") or ""
            if system(ns) or not v.get("claim"):
                continue
            facts = {"phase": v.get("phase") or "", "in_use": v.get("in_use") is True, "storage_class": v.get("storage_class") or "", "size_gib": int((v.get("size") or 0) // 2**30)}
            yield (ns, "pvc", v["claim"], "check"), {"namespace": ns, "kind": "PersistentVolumeClaim", "workload": v["claim"]}, facts, {}, None
    else:
        ours = [k for k in _workloads(s) if not system(k[0]) and k[1] not in ("Node", "DaemonSet")]
        facts = {"nodes": len(servers), "pools": len({n.get("pool") or "" for n in servers}), "arm_nodes": sum(1 for n in servers if n.get("arch") == "arm64"),
                 "spot_nodes": sum(1 for n in servers if n.get("spot")), "workloads": len(ours),
                 "autoscaled_workloads": sum(1 for k in ours if _workloads(s)[k][0].get("autoscaler")), "hours": total_hours}
        yield ("cluster",), {"namespace": "", "kind": "Cluster", "workload": cluster}, facts, {}, None


def collector_cards(s: dict, bill: dict | None, cloud: str, only: str | None = None) -> list[dict]:
    """The cards of the general checks for one cluster. only: one rule."""
    cards = []
    for rule, (doc, check) in sorted(collector_checks_on().items()):
        if (only and rule != only) or (check["clouds"] and cloud not in check["clouds"]):
            continue
        say, params = FACTS[check["on"]], doc.get("parameters") or {}
        for key, fields, facts, labels, measured in _subjects(s, check["on"]):
            if check["on"] == "workload" and (measured or 0) < (check["hours"] or _s("min_hours")):
                continue  # not measured long enough to say
            if check["non_prod"] and not _non_prod(fields["namespace"], labels, params.get("non_prod_words")):
                continue
            if not all(facts.get(f) is not None and OPS[op](facts[f], value) for f, op, value in check["where"]):
                continue  # a fact that could not be measured never makes a card
            seen = [say[f](facts[f]) for f in dict.fromkeys(f for f, _, _ in check["where"])]
            if check["non_prod"]:
                seen.append("labelled as non-production" if any(labels.get(k) for k in _ENV_LABELS) else "in a namespace named as non-production")
            names = {"cluster": s["cluster"], "namespace": fields["namespace"], "name": fields["workload"], "kind": KINDS.get(fields["kind"], fields["kind"].lower())}
            try:
                change = str(doc.get("command") or "").format(**names)
            except (KeyError, IndexError, ValueError):
                change = str(doc.get("command") or "")
            what = f"{fields['kind']} {fields['namespace'] + '/' if fields['namespace'] else ''}{fields['workload']}"
            cards.append(_card(cloud, rule, s, bill, key + (rule,), family=CHECK_ON[check["on"]], **fields,
                               title=_t(rule, "title"), action=_t(rule, "action"), severity=doc.get("severity") if doc.get("severity") in ("high", "medium", "low") else "low",
                               confidence=doc.get("confidence") or "medium", risk=doc.get("risk") or "low", effort=doc.get("effort") or "Low",
                               why=f"{what}: " + "; ".join(seen) + "." + (f" {doc['criteria']}" if doc.get("criteria") else ""),
                               containers=[], change=change or "# the change is made where this is defined: its manifest, Helm values or GitOps repository",
                               collector_check=check["on"], counted=False,
                               saving_basis=doc.get("saving_basis") or "Not priced: capacity it frees saves money only when the cluster runs on fewer nodes."))
    return cards


def still_found(card_id: str, rule: str, summary: dict, cloud: str) -> bool | None:
    """Whether a general check still makes this card from the summary. None when the rule has no general check any more."""
    if rule not in collector_checks_on():
        return None
    return any(c["id"] == card_id for c in collector_cards(summary, None, cloud, only=rule))
