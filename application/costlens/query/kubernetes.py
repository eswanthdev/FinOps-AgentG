"""Kubernetes cost from the bill alone (phase 1): clusters, namespaces, workloads and idle capacity. Read only.

Each cloud puts a different amount of Kubernetes in its bill:

- AWS: with split cost allocation data, CUR 2.0 has one row per pod, CPU or memory, and hour. Its cost is split_line_item_split_cost,
  and the share of the node that no pod requested is split_line_item_unused_cost. The tags aws:eks:cluster-name, aws:eks:namespace,
  aws:eks:workload-name and aws:eks:workload-type name the pod (CUR 2.0 writes them aws_eks_...). The node itself stays one EC2 row, so
  nothing is counted twice: pods are read from the split columns, everything else from the line item cost. The control plane is the
  AmazonEKS line of each cluster.
- Google Cloud: with GKE cost allocation, the detailed export labels each VM and disk line with goog-k8s-cluster-name, k8s-namespace,
  k8s-workload-name and k8s-workload-type. kube:unallocated is capacity no pod requested, kube:system-overhead is what Kubernetes keeps
  for itself, and goog-k8s-unknown or goog-k8s-unsupported-sku could not be split.
- Azure: the cost export names the cluster (the aks-managed-cluster-name tag, or the MC_ node resource group) and the node pool, but not
  namespaces: those come only from the collector (phase 2), or are shown in the Azure portal.

Amounts are in the bill's currency, in nano-units, before credits.
"""
from __future__ import annotations

import re
from datetime import date, timedelta

from .athena import _literal
from .model import CostQuery
from .money_text import money

PERIODS = (7, 30, 90)
MAX_MACHINES = 3000  # machines kept per cluster for the Nodes view
MAX_NAMESPACES, MAX_WORKLOADS = 200, 200
IDLE, OVERHEAD, UNSPLIT = "(idle)", "(system overhead)", "(not split)"
GKE_IDLE, GKE_OVERHEAD = "kube:unallocated", "kube:system-overhead"
GKE_UNSPLIT = ("goog-k8s-unknown", "goog-k8s-unsupported-sku")
USED = ("Usage", "DiscountedUsage", "SavingsPlanCoveredUsage")


def check_days(value) -> int:
    if isinstance(value, bool) or value not in PERIODS:
        raise ValueError("Choose 7, 30 or 90 days.")
    return value


def _query(days: int, today: date) -> CostQuery:
    return CostQuery.from_dict({"start": (today - timedelta(days=days)).isoformat(), "end": (today + timedelta(days=1)).isoformat(),
                                "group_by": None, "credits": "exclude"})


def _tag(backend, key: str) -> str:
    """One CUR 2.0 tag, by its written name (aws:eks:cluster-name is aws_eks_cluster_name)."""
    if backend._describe("cur")[0].get("resource_tags", "string").startswith("map"):
        return f"nullif(element_at(resource_tags, {_literal(key)}), '')"
    return f"nullif(element_at(try_cast(json_parse(resource_tags) AS map(varchar,varchar)), {_literal(key)}), '')"


# One shape for every cloud: part, cluster, account, region, namespace, workload, kind, n (cost), m (the unused share, AWS only)
COLUMNS = ("part", "cluster", "account", "region", "namespace", "workload", "kind", "n", "m")


def aws_sql(backend, days: int, today: date) -> tuple[str, list]:
    where, params = backend._where(_query(days, today))
    columns = backend._describe("cur")[0]
    split = "split_line_item_parent_resource_id" in columns
    cluster = f"coalesce({_tag(backend, 'aws_eks_cluster_name')}, {_tag(backend, 'user_eks_cluster_name')}, {_tag(backend, 'user_alpha_eksctl_io_cluster_name')})"
    money_ = backend._nanos(f"coalesce({backend._workflow_amortized()}, 0)")
    used = f"line_item_line_item_type IN ({','.join(map(_literal, USED))})"
    region = "coalesce(product_region_code, '')" if "product_region_code" in columns else "''"
    control = (f"SELECT 'control' AS part, regexp_extract(coalesce(line_item_resource_id, ''), 'cluster/([^/]+)', 1) AS cluster, line_item_usage_account_id AS account, "
               f"{region} AS region, '' AS namespace, '' AS workload, coalesce(line_item_usage_type, '') AS kind, CAST(SUM({money_}) AS VARCHAR) AS n, '0' AS m "
               f"FROM {backend._table('cur')} WHERE {where} AND {used} AND line_item_product_code = 'AmazonEKS' "
               f"AND regexp_like(coalesce(line_item_resource_id, ''), 'cluster/') {'AND split_line_item_parent_resource_id IS NULL' if split else ''} GROUP BY 2, 3, 4, 7")
    if not split:  # split cost allocation data is off: clusters, their control plane and tagged nodes only
        nodes = (f"SELECT 'node', {cluster}, line_item_usage_account_id, {region}, '', '', coalesce(line_item_resource_id, ''), CAST(SUM({money_}) AS VARCHAR), '0' "
                 f"FROM {backend._table('cur')} WHERE {where} AND {used} AND {cluster} IS NOT NULL AND line_item_product_code <> 'AmazonEKS' GROUP BY 2, 3, 4, 7")
        return f"{control} UNION ALL {nodes}", params + params
    pod = lambda column: backend._nanos(f"coalesce({column}, 0)")  # noqa: E731
    pods = (f"WITH p AS (SELECT {cluster} AS cluster, line_item_usage_account_id AS account, {region} AS region, coalesce({_tag(backend, 'aws_eks_namespace')}, '') AS namespace, "
            f"coalesce({_tag(backend, 'aws_eks_workload_name')}, {_tag(backend, 'aws_eks_deployment')}, '') AS workload, coalesce({_tag(backend, 'aws_eks_workload_type')}, '') AS kind, "
            f"split_line_item_parent_resource_id AS parent, {pod('split_line_item_split_cost')} AS n, {pod('split_line_item_unused_cost')} AS m "
            f"FROM {backend._table('cur')} WHERE {where} AND split_line_item_parent_resource_id IS NOT NULL AND {cluster} IS NOT NULL), "
            "parents AS (SELECT DISTINCT parent, cluster FROM p), "
            f"infra AS (SELECT coalesce(parents.cluster, {cluster}) AS cluster, line_item_usage_account_id AS account, {region} AS region, "
            f"coalesce(line_item_resource_id, '') AS resource, {money_} AS n "
            f"FROM {backend._table('cur')} LEFT JOIN parents ON line_item_resource_id = parents.parent WHERE {where} AND {used} "
            f"AND split_line_item_parent_resource_id IS NULL AND line_item_product_code <> 'AmazonEKS' AND (parents.parent IS NOT NULL OR {cluster} IS NOT NULL)) "
            "SELECT 'pod' AS part, cluster, account, region, namespace, workload, kind, CAST(SUM(n) AS VARCHAR) AS n, CAST(SUM(m) AS VARCHAR) AS m FROM p GROUP BY 2, 3, 4, 5, 6, 7 "
            "UNION ALL SELECT 'node', cluster, account, region, '', '', resource, CAST(SUM(n) AS VARCHAR), '0' FROM infra GROUP BY 2, 3, 4, 7 "
            f"UNION ALL {control}")
    return pods, params + params + params


def gcp_sql(backend, days: int, today: date) -> tuple[str, list]:
    from .gcp_backend import PROJECT
    where, params = backend._where(_query(days, today))
    label = lambda key: f"nullif(json_extract_scalar(coalesce(labels, '{{}}'), {_literal('$[\"' + key + '\"]')}), '')"  # noqa: E731
    cluster, namespace = label("goog-k8s-cluster-name"), label("k8s-namespace")
    gke = "regexp_like(coalesce(service, ''), '(?i)^kubernetes engine$')"
    name = f"coalesce({cluster}, nullif(resource_name, ''), nullif(regexp_extract(coalesce(resource_id, ''), 'clusters/([^/]+)', 1), ''))"
    sql = (f"SELECT CASE WHEN {gke} THEN 'control' WHEN {namespace} IS NULL THEN 'node' ELSE 'pod' END AS part, "
           f"CASE WHEN {gke} THEN {name} ELSE {cluster} END AS cluster, {PROJECT} AS account, coalesce(location, '') AS region, "
           f"coalesce({namespace}, '') AS namespace, coalesce({label('k8s-workload-name')}, '') AS workload, "
           f"CASE WHEN {namespace} IS NULL AND NOT {gke} THEN coalesce(resource_name, '') ELSE coalesce({label('k8s-workload-type')}, '') END AS kind, "  # a node row: its VM
           f"CAST(SUM({backend._nanos('cost')}) AS VARCHAR) AS n, '0' AS m FROM {backend._table('gcp')} "
           f"WHERE {where} AND currency = {_literal(backend.currency)} AND ({cluster} IS NOT NULL OR {gke}) GROUP BY 1, 2, 3, 4, 5, 6, 7")
    return sql, params


def azure_sql(backend, days: int, today: date) -> tuple[str, list]:
    where, params = backend._where(_query(days, today))
    tag = lambda key: f"nullif(json_extract_scalar(coalesce(tags, '{{}}'), {_literal('$[\"' + key + '\"]')}), '')"  # noqa: E731
    group = "lower(coalesce(resource_group, ''))"
    from_group = f"nullif(regexp_extract({group}, '^mc_(.+)_([^_]+)_([a-z0-9]+)$', 2), '')"  # MC_<group>_<cluster>_<region>, when the cluster tag is missing
    control = "regexp_like(lower(coalesce(resource_id, '')), '/providers/microsoft.containerservice/managedclusters/[^/]+$')"
    cluster = (f"CASE WHEN {control} THEN regexp_extract(lower(resource_id), 'managedclusters/([^/]+)$', 1) "
               f"ELSE coalesce(lower({tag('aks-managed-cluster-name')}), {from_group}) END")
    sql = (f"SELECT CASE WHEN {control} THEN 'control' ELSE 'node' END AS part, {cluster} AS cluster, coalesce(subscription_id, '') AS account, "
           f"lower(coalesce(location, '')) AS region, '' AS namespace, coalesce({tag('aks-managed-poolName')}, '') AS workload, "
           "coalesce(regexp_extract(lower(coalesce(resource_id, '')), 'virtualmachinescalesets/([^/]+)', 1), '') AS kind, "  # the scale set under a node pool
           f"CAST(SUM({backend._nanos('cost')}) AS VARCHAR) AS n, '0' AS m FROM {backend._table('azure')} "
           f"WHERE {where} AND currency = {_literal(backend.currency)} AND ({control} OR {tag('aks-managed-cluster-name')} IS NOT NULL OR regexp_like({group}, '^mc_')) "
           "GROUP BY 1, 2, 3, 4, 6, 7")
    return sql, params


def athena_facts(backend, days: int, today: date) -> dict:
    cloud = getattr(backend, "source", "cur")
    cloud = "aws" if cloud == "cur" else cloud
    days = check_days(days)
    sql, params = {"aws": aws_sql, "gcp": gcp_sql, "azure": azure_sql}[cloud](backend, days, today)
    rows, evidence = backend._execute({"aws": "cur", "gcp": "gcp", "azure": "azure"}[cloud], sql, params)
    split = cloud == "aws" and "split_line_item_parent_resource_id" in backend._describe("cur")[0]
    return {"cloud": cloud, "days": days, "start": (today - timedelta(days=days)).isoformat(), "end": today.isoformat(),
            "currency": getattr(backend, "currency", "USD"), "split_columns": split if cloud == "aws" else None,
            "rows": [_row(r) for r in rows if r.get("cluster")], "evidence": [evidence]}


def _row(r: dict) -> dict:
    whole = lambda text: int(str(text or "0").split(".")[0] or 0)  # noqa: E731
    return {k: (whole(r.get(k)) if k in ("n", "m") else str(r.get(k) or "")) for k in COLUMNS}


def local_facts(conn, days: int, today: date) -> dict:
    """The local engine has no split rows or labels: Kubernetes needs the cloud backend."""
    days = check_days(days)
    return {"cloud": "aws", "days": days, "start": (today - timedelta(days=days)).isoformat(), "end": today.isoformat(), "currency": "USD",
            "split_columns": False, "rows": [], "evidence": [], "local": True}


def _namespace(cloud: str, name: str) -> str:
    if cloud == "gcp":
        return IDLE if name == GKE_IDLE else OVERHEAD if name == GKE_OVERHEAD else UNSPLIT if name in GKE_UNSPLIT else name
    return name or UNSPLIT


def report(facts: dict) -> dict:
    """The page: every amount comes from facts; nothing is estimated."""
    cloud, rows = facts["cloud"], facts["rows"]
    window = {"days": facts["days"], "start": facts["start"], "end": facts["end"], "periods": list(PERIODS)}
    if facts.get("local"):
        return {"status": "no_data", "cloud": cloud, "window": window, "reason": "Kubernetes costs are read from the cloud bill, which this local copy does not have."}
    clusters: dict = {}
    for r in rows:
        c = clusters.setdefault((r["cluster"], r["account"]), {"name": r["cluster"], "account": r["account"], "regions": set(), "control": 0, "nodes": 0,
                                                            "allocated": 0, "idle": 0, "overhead": 0, "unsplit": 0, "pools": {}, "machines": {}})
        if r["region"]:
            c["regions"].add(r["region"])
        if r["part"] == "control":
            c["control"] += r["n"]
        elif r["part"] == "node":
            c["nodes"] += r["n"]
            if r["kind"]:  # the machine under a node, as the bill names it: an EC2 instance, a Compute Engine VM, an Azure scale set
                c["machines"][r["kind"]] = c["machines"].get(r["kind"], 0) + r["n"]
            if r["workload"]:  # Azure: the node pool
                c["pools"][r["workload"]] = c["pools"].get(r["workload"], 0) + r["n"]
        else:
            name = _namespace(cloud, r["namespace"])
            if cloud == "aws":
                c["allocated"] += r["n"]
                c["idle"] += r["m"]
            elif name == IDLE:
                c["idle"] += r["n"]
            elif name == OVERHEAD:
                c["overhead"] += r["n"]
            elif name == UNSPLIT:
                c["unsplit"] += r["n"]
            else:
                c["allocated"] += r["n"]
    if not clusters:
        return {"status": "no_clusters", "cloud": cloud, "window": window, "notes": _notes(cloud, facts, False),
                "reason": f"No Kubernetes clusters are in the last {facts['days']} days of the bill."}
    out = []
    for c in clusters.values():
        split = c["allocated"] + c["idle"] + c["overhead"] + c["unsplit"]
        # AWS: the node's EC2 rows already hold what the pods split; Google Cloud: the pod lines are the node lines
        total = c["control"] + c["nodes"] + (0 if cloud == "aws" else split)
        out.append({"name": c["name"], "account": c["account"], "regions": sorted(c["regions"]), "total_nanos": total, "total": money(total),
                    "nodes_nanos": c["nodes"] if cloud == "aws" else c["nodes"] + split,
                    "control": money(c["control"]), "nodes": money(c["nodes"] if cloud == "aws" else c["nodes"] + split),
                    "allocated_nanos": c["allocated"], "allocated": money(c["allocated"]), "idle_nanos": c["idle"], "idle": money(c["idle"]),
                    "overhead": money(c["overhead"]), "unsplit": money(c["unsplit"]), "split": split > 0,
                    "idle_share": _share(c["idle"], split), "pools": [{"name": k, "cost": money(v)} for k, v in sorted(c["pools"].items(), key=lambda kv: -kv[1])],
                    "machines": dict(sorted(c["machines"].items(), key=lambda kv: -kv[1])[:MAX_MACHINES])})
    out.sort(key=lambda c: -c["total_nanos"])
    namespaces, workloads = _breakdown(cloud, rows)
    total = sum(c["total_nanos"] for c in out)
    idle = sum(c["idle_nanos"] for c in out)
    return {"status": "ok", "cloud": cloud, "window": window, "currency": facts.get("currency", "USD"),
            "totals": {"clusters": len(out), "cost_nanos": total, "cost": money(total), "idle_nanos": idle, "idle": money(idle),
                       "allocated": money(sum(c["allocated_nanos"] for c in out)), "split": any(c["split"] for c in out)},
            "clusters": out, "namespaces": namespaces, "workloads": workloads, "notes": _notes(cloud, facts, any(c["split"] for c in out)),
            "evidence": facts.get("evidence", [])}


def _share(part: int, whole: int) -> str | None:
    return f"{round(100 * part / whole)}%" if whole > 0 else None


def _breakdown(cloud: str, rows: list[dict]) -> tuple[list, list]:
    by_ns: dict = {}
    by_workload: dict = {}
    per_cluster: dict = {}
    for r in rows:
        if r["part"] != "pod":
            continue
        name = _namespace(cloud, r["namespace"])
        cost = r["n"]
        key = (r["cluster"], name)
        ns = by_ns.setdefault(key, {"cluster": r["cluster"], "namespace": name, "nanos": 0, "idle_nanos": 0, "workloads": set()})
        ns["nanos"] += cost
        ns["idle_nanos"] += r["m"]
        per_cluster[r["cluster"]] = per_cluster.get(r["cluster"], 0) + cost + r["m"]
        if r["workload"] and name not in (IDLE, OVERHEAD, UNSPLIT):
            ns["workloads"].add(r["workload"])
            w = by_workload.setdefault((r["cluster"], name, r["workload"]), {"cluster": r["cluster"], "namespace": name, "workload": r["workload"],
                                                                               "kind": _kind(r["kind"]), "nanos": 0})
            w["nanos"] += cost
    namespaces = sorted(by_ns.values(), key=lambda x: -x["nanos"])[:MAX_NAMESPACES]
    shown = [{"cluster": n["cluster"], "namespace": n["namespace"], "cost": money(n["nanos"]), "nanos": n["nanos"],
              "idle": money(n["idle_nanos"]) if n["idle_nanos"] else None, "share": _share(n["nanos"], per_cluster.get(n["cluster"], 0)),
              "workloads": len(n["workloads"]), "special": n["namespace"] in (IDLE, OVERHEAD, UNSPLIT)} for n in namespaces]
    top = sorted(by_workload.values(), key=lambda x: -x["nanos"])[:MAX_WORKLOADS]
    return shown, [{**w, "cost": money(w["nanos"])} for w in top]


def _kind(text: str) -> str:
    """apps/v1-Deployment, ReplicaSet, batch/v1-Job -> Deployment, ReplicaSet, Job."""
    return re.sub(r"^.*[-/]", "", text or "")


def _notes(cloud: str, facts: dict, split: bool) -> list[str]:
    if cloud == "aws":
        if not facts.get("split_columns"):
            return ["The bill export does not include split cost allocation data, so EKS costs stop at the cluster: turn it on in Cost Management "
                    "preferences and in the export, and pods appear the next day."]
        return [] if split else ["No pod rows yet. AWS adds them about a day after split cost allocation data is turned on for EKS in Cost Management preferences."]
    if cloud == "gcp":
        return [] if split else ["No namespace labels yet. Turn on GKE cost allocation for each cluster; Google adds the labels to the detailed export "
                                 "within three days and does not fill in earlier days."]
    return ["The Azure cost export names clusters and node pools, not namespaces. Namespaces need the CostLens collector, "
            "or the AKS cost analysis add-on in the Azure portal."]


# ------------------------------------------------------------------ usage, from the CostLens collector (phase 2)
def usage(summaries: list[dict], limit: int = MAX_WORKLOADS) -> dict | None:
    """What each workload asks for against what it used, from the collector's 30-day summaries. None when no collector reports."""
    if not summaries:
        return None
    clusters, workloads = [], []
    for s in summaries:
        nodes = s.get("nodes") or []
        alloc_cpu = sum(n.get("cpu_allocatable_m") or 0 for n in nodes)
        alloc_mem = sum(n.get("memory_allocatable") or 0 for n in nodes)
        by: dict = {}
        for c in s.get("containers") or []:
            w = by.setdefault((c["namespace"], c["kind"], c["workload"]), {"cluster": s["cluster"], "namespace": c["namespace"], "kind": c["kind"], "name": c["workload"],
                                                                          "pods": c.get("pods") or 0, "cpu_request_m": 0, "cpu_p95_m": 0, "cpu_max_m": 0,
                                                                          "memory_request": 0, "memory_p95": 0, "memory_max": 0, "unset": False, "oom_kills": 0,
                                                                          "restarts": 0, "measured_hours": 0, "autoscaler": c.get("autoscaler"), "containers": []})
            pods = c.get("pods") or 0
            w["pods"] = max(w["pods"], pods)
            if c.get("cpu_request_m") is None or c.get("memory_request") is None:
                w["unset"] = True
            w["cpu_request_m"] += (c.get("cpu_request_m") or 0) * pods
            w["memory_request"] += (c.get("memory_request") or 0) * pods
            if c.get("cpu_used_m"):
                w["cpu_p95_m"] += c["cpu_used_m"]["p95"] * pods
                w["cpu_max_m"] += c["cpu_used_m"]["max"] * pods
            if c.get("memory_used"):
                w["memory_p95"] += c["memory_used"]["p95"] * pods
                w["memory_max"] += c["memory_used"]["max"] * pods
            w["oom_kills"] += c.get("oom_kills") or 0
            w["restarts"] += c.get("restarts") or 0
            w["measured_hours"] = max(w["measured_hours"], c.get("measured_hours") or 0)
            w["containers"].append({"name": c["container"], "cpu_request": _milli(c.get("cpu_request_m")), "cpu_limit": _milli(c.get("cpu_limit_m")),
                                    "cpu_p95": _milli((c.get("cpu_used_m") or {}).get("p95")), "cpu_max": _milli((c.get("cpu_used_m") or {}).get("max")),
                                    "memory_request": _mib(c.get("memory_request")), "memory_limit": _mib(c.get("memory_limit")),
                                    "memory_p95": _mib((c.get("memory_used") or {}).get("p95")), "memory_max": _mib((c.get("memory_used") or {}).get("max")),
                                    "restarts": c.get("restarts") or 0, "oom_kills": c.get("oom_kills") or 0})
        requested = sum(w["cpu_request_m"] for w in by.values())
        used = sum(w["cpu_p95_m"] for w in by.values())
        clusters.append({"name": s["cluster"], "provider": s.get("provider") or "", "region": s.get("region") or "", "nodes": len(nodes),
                         "hours": s.get("hours") or 0, "first_hour": s.get("first_hour"), "last_hour": s.get("last_hour"),
                         "cpu_allocatable": _cores(alloc_cpu), "cpu_requested": _cores(requested), "cpu_used_p95": _cores(used),
                         "memory_allocatable": _gib(alloc_mem), "memory_requested": _gib(sum(w["memory_request"] for w in by.values())),
                         "memory_used_p95": _gib(sum(w["memory_p95"] for w in by.values())),
                         "requested_share": _share(requested, alloc_cpu), "used_of_requested": _share(used, requested),
                         "spot_nodes": sum(1 for n in nodes if n.get("spot")), "notes": s.get("notes") or []})
        for w in by.values():
            w["idle_cpu_m"] = max(0, w["cpu_request_m"] - w["cpu_max_m"]) if w["measured_hours"] else None
            workloads.append({**w, "cpu_request": _cores(w["cpu_request_m"]), "cpu_p95": _cores(w["cpu_p95_m"]), "cpu_max": _cores(w["cpu_max_m"]),
                              "memory_requested": _gib(w["memory_request"]), "memory_p95_text": _gib(w["memory_p95"]), "memory_max_text": _gib(w["memory_max"]),
                              "used_of_requested": _share(w["cpu_p95_m"], w["cpu_request_m"]) if w["measured_hours"] else None})
    workloads.sort(key=lambda w: (-(w["idle_cpu_m"] or 0), w["cluster"], w["namespace"], w["name"]))
    return {"clusters": clusters, "workloads": workloads[:limit]}


def _milli(m) -> str:
    return "not set" if m is None else f"{m}m"


def _mib(n) -> str:
    return "not set" if n is None else f"{-(-n // 2**20)} MiB"


def _cores(millicores: int) -> str:
    return f"{millicores / 1000:.2f} cores"


def _gib(n: int) -> str:
    return f"{n / 2**30:.1f} GiB"


# ------------------------------------------------------------------ nodes, and cost by label (25 December 2026)
SERVERLESS = {"fargate": "EKS Fargate", "autopilot": "GKE Autopilot", "virtual": "AKS virtual nodes"}
COMPUTE_TEXT = {"auto": "EKS Auto Mode", **SERVERLESS}
LABEL_KEYS = ("team", "app", "app.kubernetes.io/name", "app.kubernetes.io/part-of", "owner", "env", "environment", "cost-center")
NO_LABEL = "(no label)"


def _usd(nanos: int) -> str:
    from .. import clouds
    with clouds.bill("USD"):
        return money(nanos)


def nodes(summaries: list[dict], bill: dict | None, cloud: str, prices: dict | None = None) -> dict:
    """Each server node: what it holds, what is asked of it and used, and what the bill says it cost. Serverless capacity (Fargate,
    Autopilot, virtual nodes) is billed per pod, so it is counted and left out of the node rows."""
    billed = {c["name"]: c for c in (bill or {}).get("clusters") or []} if (bill or {}).get("status") == "ok" else {}
    days = ((bill or {}).get("window") or {}).get("days")
    out_clusters, rows = [], []
    for s in summaries:
        all_nodes = s.get("nodes") or []
        servers = [n for n in all_nodes if n.get("compute") not in SERVERLESS]
        serverless = [n for n in all_nodes if n.get("compute") in SERVERLESS]
        machines = (billed.get(s["cluster"]) or {}).get("machines") or {}
        per_set: dict = {}
        iid_of = lambda n: n.get("instance_id") or (n.get("name") or "" if cloud == "gcp" else "")  # noqa: E731 - a GKE node is named after its VM
        for n in servers:  # Azure bills a scale set, not its machines: its cost is shared equally by the nodes on it
            per_set[iid_of(n)] = per_set.get(iid_of(n), 0) + 1
        known = "cpu_requested_m" in (servers[0] if servers else {}) and servers[0].get("cpu_requested_m") is not None
        pools: dict = {}
        for n in servers:
            iid = iid_of(n)
            cost = machines.get(iid) if iid else None
            if cost is not None and cloud == "azure":
                cost = cost // max(per_set.get(iid, 1), 1)
            cpu_a, mem_a = n.get("cpu_allocatable_m") or 0, n.get("memory_allocatable") or 0
            cpu_r, mem_r = n.get("cpu_requested_m"), n.get("memory_requested")
            asked = max(cpu_r / cpu_a if cpu_a and cpu_r is not None else 0, mem_r / mem_a if mem_a and mem_r is not None else 0)
            idle = int(cost * (1 - min(asked, 1))) if cost is not None and cpu_r is not None else None
            row = {"cluster": s["cluster"], "node": n.get("name") or "", "pool": n.get("pool") or "", "instance_type": n.get("instance_type") or "",
                   "zone": n.get("zone") or "", "spot": bool(n.get("spot")), "compute": COMPUTE_TEXT.get(n.get("compute") or "", ""), "pods": n.get("pods"),
                   "cpu_allocatable": _cores(cpu_a), "cpu_requested": _cores(cpu_r) if cpu_r is not None else None,
                   "cpu_used_p95": _cores((n.get("cpu_used_m") or {}).get("p95") or 0) if n.get("cpu_used_m") else None,
                   "memory_allocatable": _gib(mem_a), "memory_requested": _gib(mem_r) if mem_r is not None else None,
                   "memory_used_p95": _gib((n.get("memory_used") or {}).get("p95") or 0) if n.get("memory_used") else None,
                   "cpu_requested_share": _share(cpu_r, cpu_a) if cpu_r is not None else None,
                   "memory_requested_share": _share(mem_r, mem_a) if mem_r is not None else None,
                   "cpu_used_share": _share((n.get("cpu_used_m") or {}).get("p95") or 0, cpu_a) if n.get("cpu_used_m") else None,
                   "cost_nanos": cost, "cost": money(cost) if cost is not None else None, "idle_nanos": idle, "idle": money(idle) if idle is not None else None}
            listed = (prices or {}).get((n.get("instance_type") or "", n.get("region") or "")) if cost is None else None
            if listed is not None:  # no bill for this node: a month at its public list price, in US dollars, marked as such
                from .kube_prices import monthly_nanos
                row["list_monthly_nanos"] = monthly_nanos(listed)
                row["list_monthly"] = _usd(row["list_monthly_nanos"])
            rows.append(row)
            p = pools.setdefault(row["pool"] or "(no pool)", {"pool": row["pool"] or "(no pool)", "nodes": 0, "spot": 0, "types": set(), "cpu_a": 0, "cpu_r": 0,
                                                              "mem_a": 0, "mem_r": 0, "cost": 0, "priced": 0, "idle": 0, "list": 0})
            p["nodes"] += 1
            p["list"] += row.get("list_monthly_nanos") or 0
            p["spot"] += row["spot"]
            p["types"].add(row["instance_type"])
            p["cpu_a"] += cpu_a
            p["mem_a"] += mem_a
            p["cpu_r"] += cpu_r or 0
            p["mem_r"] += mem_r or 0
            if cost is not None:
                p["cost"] += cost
                p["priced"] += 1
                p["idle"] += idle or 0
        out_clusters.append({
            "cluster": s["cluster"], "servers": len(servers), "serverless_nodes": len(serverless),
            "serverless": sorted({SERVERLESS[n["compute"]] for n in serverless}),
            "serverless_pods": sum(n.get("pods") or 0 for n in serverless) if serverless and "pods" in serverless[0] else None,
            "requests_known": known, "priced": sum(1 for r in rows if r["cluster"] == s["cluster"] and r["cost_nanos"] is not None),
            "list_monthly": _usd(sum(r.get("list_monthly_nanos") or 0 for r in rows if r["cluster"] == s["cluster"]))
            if any(r.get("list_monthly_nanos") for r in rows if r["cluster"] == s["cluster"]) else None,
            "pools": [{"pool": p["pool"], "nodes": p["nodes"], "spot": p["spot"], "instance_types": sorted(t for t in p["types"] if t),
                       "cpu_requested_share": _share(p["cpu_r"], p["cpu_a"]) if known else None,
                       "memory_requested_share": _share(p["mem_r"], p["mem_a"]) if known else None,
                       "cost": money(p["cost"]) if p["priced"] else None, "idle": money(p["idle"]) if p["priced"] and known else None,
                       "cost_nanos": p["cost"] if p["priced"] else None, "list_monthly": _usd(p["list"]) if p["list"] else None} for p in sorted(pools.values(), key=lambda p: (-p["cost"], p["pool"]))]})
    rows.sort(key=lambda r: (-(r["idle_nanos"] or 0), -(r["cost_nanos"] or 0), r["cluster"], r["node"]))
    return {"clusters": out_clusters, "nodes": rows, "days": days}


def by_label(summaries: list[dict], bill: dict | None) -> dict:
    """Workloads grouped by a label the collector sends (team, app, environment...): what they ask for, use and, where the bill splits
    cost by workload, what they cost. Workloads without the label are counted under NO_LABEL, never dropped."""
    billed = {(w["cluster"], w["namespace"], w["workload"]): w["nanos"] for w in (bill or {}).get("workloads") or []} if (bill or {}).get("status") == "ok" else {}
    priced = bool(billed)
    seen: dict = {}  # label key -> workloads carrying it
    work: dict = {}
    for s in summaries:
        for c in s.get("containers") or []:
            key = (s["cluster"], c["namespace"], c["workload"])
            w = work.setdefault(key, {"labels": c.get("labels") or {}, "cpu_r": 0, "cpu_u": 0, "mem_r": 0, "kind": c["kind"]})
            pods = c.get("pods") or 0
            w["cpu_r"] += (c.get("cpu_request_m") or 0) * pods
            w["mem_r"] += (c.get("memory_request") or 0) * pods
            w["cpu_u"] += ((c.get("cpu_used_m") or {}).get("p95") or 0) * pods
    for w in work.values():
        for k in w["labels"]:
            seen[k] = seen.get(k, 0) + 1
    keys = [k for k in LABEL_KEYS if k in seen] + sorted(k for k in seen if k not in LABEL_KEYS)
    groups = {}
    for k in keys:
        by: dict = {}
        for (cluster, ns, name), w in work.items():
            value = w["labels"].get(k) or NO_LABEL
            g = by.setdefault(value, {"value": value, "workloads": 0, "namespaces": set(), "cpu_r": 0, "cpu_u": 0, "mem_r": 0, "nanos": 0})
            g["workloads"] += 1
            g["namespaces"].add(ns)
            g["cpu_r"] += w["cpu_r"]
            g["cpu_u"] += w["cpu_u"]
            g["mem_r"] += w["mem_r"]
            g["nanos"] += billed.get((cluster, ns, name), 0)
        groups[k] = [{"value": g["value"], "workloads": g["workloads"], "namespaces": len(g["namespaces"]), "cpu_requested": _cores(g["cpu_r"]),
                      "cpu_used_p95": _cores(g["cpu_u"]), "memory_requested": _gib(g["mem_r"]), "used_of_requested": _share(g["cpu_u"], g["cpu_r"]),
                      "cost_nanos": g["nanos"] if priced else None, "cost": money(g["nanos"]) if priced else None, "none": g["value"] == NO_LABEL}
                     for g in sorted(by.values(), key=lambda g: (g["value"] == NO_LABEL, -g["nanos"], -g["cpu_r"], g["value"]))]
    return {"keys": keys, "groups": groups, "priced": priced, "workloads": len(work)}
