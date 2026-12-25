"""Kubernetes cost from the bill (phase 1): EKS split cost allocation rows, GKE cost allocation labels and AKS cluster tags."""
from __future__ import annotations

import re
from datetime import date

import pytest

from costlens.query import kubernetes as k
from costlens.query.athena import AthenaBackend

TODAY = date(2026, 12, 24)


class Fake:
    """Enough of a backend to build the SQL; _execute returns the rows given and keeps the SQL."""
    currency = "USD"

    def __init__(self, source, rows=(), split=True):
        self.source, self.rows, self.split, self.sql = source, list(rows), split, []

    def _where(self, q):
        return "day >= ?", ["'x'"]

    def _describe(self, source):
        columns = {"resource_tags": "map<string,string>", "product_region_code": "string"}
        if self.split:
            columns["split_line_item_parent_resource_id"] = "string"
        return columns, ["billing_period"]

    _nanos = staticmethod(AthenaBackend._nanos)

    def _table(self, source):
        return f'"db"."{source}"'

    def _workflow_amortized(self):
        return "line_item_unblended_cost"

    def _execute(self, source, sql, params):
        self.sql.append((source, sql, params))
        assert re.sub(r"'[^']*'", "", sql).count("?") == len(params)  # every placeholder outside a literal has its value
        return self.rows, {"query": source}


def row(part, cluster, n, namespace="", workload="", kind="", m=0, account="111122223333", region="us-east-1"):
    return {"part": part, "cluster": cluster, "account": account, "region": region, "namespace": namespace, "workload": workload, "kind": kind, "n": str(n), "m": str(m)}


def test_eks_pods_come_from_the_split_columns_and_nodes_from_the_line_items():
    rows = [row("control", "shop", 2_400_000_000, kind="USE1-AmazonEKS-Hours:perCluster"),
            row("node", "shop", 24_960_000_000),
            row("pod", "shop", 9_000_000_000, "payments", "api", "ReplicaSet", m=3_000_000_000),
            row("pod", "shop", 6_000_000_000, "kube-system", "coredns", "ReplicaSet", m=2_000_000_000),
            row("pod", "shop", 3_000_000_000, "payments", "worker", "Job", m=960_000_000)]
    b = Fake("cur", rows)
    facts = k.athena_facts(b, 30, TODAY)
    source, sql, params = b.sql[0]
    assert source == "cur" and "split_line_item_split_cost" in sql and "split_line_item_unused_cost" in sql and "aws_eks_namespace" in sql
    assert "line_item_product_code = 'AmazonEKS'" in sql and "split_line_item_parent_resource_id IS NULL" in sql  # pods never counted twice
    page = k.report(facts)
    c = page["clusters"][0]
    assert page["status"] == "ok" and c["name"] == "shop" and c["total_nanos"] == 27_360_000_000  # control plane + node line items
    assert (c["allocated_nanos"], c["idle_nanos"], c["idle_share"]) == (18_000_000_000, 5_960_000_000, "25%")
    ns = {n["namespace"]: n for n in page["namespaces"]}
    assert ns["payments"]["cost"] == "$12.00" and ns["payments"]["workloads"] == 2 and ns["payments"]["idle"] == "$3.96"
    assert [w["workload"] for w in page["workloads"]] == ["api", "coredns", "worker"] and page["workloads"][2]["kind"] == "Job"
    assert page["totals"]["split"] is True and page["notes"] == []


def test_without_split_columns_eks_stops_at_the_cluster_and_says_how_to_get_pods():
    b = Fake("cur", [row("control", "shop", 2_400_000_000), row("node", "shop", 10_000_000_000)], split=False)
    page = k.report(k.athena_facts(b, 7, TODAY))
    assert "split_line_item" not in b.sql[0][1] and "user_eks_cluster_name" in b.sql[0][1]
    assert page["clusters"][0]["total"] == "$12.40" and page["clusters"][0]["split"] is False and page["totals"]["split"] is False
    assert "split cost allocation data" in page["notes"][0]


def test_gke_lines_are_split_by_label_and_idle_and_overhead_are_kept_apart():
    rows = [row("control", "web", 2_480_000_000, account="shop-prod", region="asia-south1-a"),
            row("pod", "web", 5_000_000_000, "checkout", "cart", "apps/v1-Deployment", account="shop-prod"),
            row("pod", "web", 3_000_000_000, "kube:unallocated", account="shop-prod"),
            row("pod", "web", 1_000_000_000, "kube:system-overhead", account="shop-prod"),
            row("pod", "web", 500_000_000, "goog-k8s-unknown", account="shop-prod")]
    b = Fake("gcp", rows)
    page = k.report(k.athena_facts(b, 30, TODAY))
    sql = b.sql[0][1]
    assert b.sql[0][0] == "gcp" and "goog-k8s-cluster-name" in sql and "k8s-namespace" in sql and "kubernetes engine" in sql
    c = page["clusters"][0]
    assert c["total_nanos"] == 11_980_000_000 and (c["allocated_nanos"], c["idle_nanos"]) == (5_000_000_000, 3_000_000_000) and c["overhead"] == "$1.00"
    assert c["unsplit"] == "$0.50" and c["idle_share"] == "32%"  # idle of what was split: 3 of 9.5
    names = [n["namespace"] for n in page["namespaces"]]
    assert names == ["checkout", "(idle)", "(system overhead)", "(not split)"] and page["namespaces"][1]["special"] is True
    assert page["workloads"] == [{"cluster": "web", "namespace": "checkout", "workload": "cart", "kind": "Deployment", "nanos": 5_000_000_000, "cost": "$5.00"}]


def test_aks_names_clusters_and_node_pools_and_says_namespaces_need_the_collector():
    rows = [row("control", "aks-prod", 2_200_000_000, account="sub-1", region="centralindia"),
            row("node", "aks-prod", 7_000_000_000, workload="system", account="sub-1"),
            row("node", "aks-prod", 13_000_000_000, workload="apps", account="sub-1")]
    b = Fake("azure", rows)
    page = k.report(k.athena_facts(b, 30, TODAY))
    sql = b.sql[0][1]
    assert "aks-managed-cluster-name" in sql and "managedclusters" in sql and "^mc_" in sql
    c = page["clusters"][0]
    assert c["total_nanos"] == 22_200_000_000 and [p["name"] for p in c["pools"]] == ["apps", "system"] and c["split"] is False
    assert page["namespaces"] == [] and "collector" in page["notes"][0]


def test_no_clusters_and_the_local_copy_say_so_plainly():
    page = k.report(k.athena_facts(Fake("cur", []), 30, TODAY))
    assert page["status"] == "no_clusters" and "No Kubernetes clusters" in page["reason"]
    local = k.report(k.local_facts(None, 30, TODAY))
    assert local["status"] == "no_data" and "cloud bill" in local["reason"]
    with pytest.raises(ValueError):
        k.check_days(60)


def test_the_page_and_the_tool_are_offered_in_every_cloud():
    from costlens import server
    from costlens.agent import cloud_tools
    assert "/api/kubernetes" in server.GCP_PATHS and "kubernetes.js" in server.STATIC
    assert "dashboard_kubernetes" in cloud_tools.GCP_TOOLS and "dashboard_kubernetes" in cloud_tools.AZURE_TOOLS
    assert any(t["name"] == "dashboard_kubernetes" for t in cloud_tools.SPECS)


def test_nodes_are_priced_from_the_bill_and_serverless_capacity_is_left_out():
    from costlens.query import kubernetes as kk
    GI = 2**30
    srv = lambda name, iid, cpu_r, mem_r, **kw: {"name": name, "instance_id": iid, "pool": "general", "instance_type": "m6i.large", "zone": "us-east-1a", "spot": False,
                                                 "compute": kw.get("compute", ""), "pods": 4, "cpu_allocatable_m": 2000, "memory_allocatable": 8 * GI,
                                                 "cpu_requested_m": cpu_r, "memory_requested": mem_r, "cpu_used_m": {"p50": 100, "p95": 300, "max": 400}, "memory_used": {"p50": 1, "p95": GI, "max": 2 * GI}}
    shop = {"cluster": "shop", "nodes": [srv("n1", "i-1", 1000, 2 * GI), srv("n2", "i-2", 500, 6 * GI), srv("f1", "", 250, GI, compute="fargate")]}
    lambda_only = {"cluster": "jobs", "nodes": [srv("fargate-1", "", 250, GI, compute="fargate")]}
    bill = {"status": "ok", "window": {"days": 30}, "clusters": [{"name": "shop", "machines": {"i-1": 100 * 10**9, "i-2": 80 * 10**9}}]}
    v = kk.nodes([shop, lambda_only], bill, "aws")
    by = {n["node"]: n for n in v["nodes"]}
    assert set(by) == {"n1", "n2"}  # Fargate is billed per pod: no node row
    assert by["n1"]["cost_nanos"] == 100 * 10**9 and by["n1"]["idle_nanos"] == 50 * 10**9  # half its CPU, a quarter of its memory asked for
    assert by["n2"]["idle_nanos"] == 20 * 10**9 and by["n2"]["memory_requested_share"] == "75%"  # memory is the fuller side
    cl = {c["cluster"]: c for c in v["clusters"]}
    assert cl["shop"]["servers"] == 2 and cl["shop"]["serverless"] == ["EKS Fargate"] and cl["jobs"]["servers"] == 0
    assert cl["shop"]["pools"][0]["cost_nanos"] == 180 * 10**9 and cl["shop"]["pools"][0]["cpu_requested_share"] == "38%"
    az = kk.nodes([{"cluster": "aks", "nodes": [srv("a1", "vmss-1", 0, 0), srv("a2", "vmss-1", 0, 0)]}],
                  {"status": "ok", "clusters": [{"name": "aks", "machines": {"vmss-1": 90}}]}, "azure")
    assert [n["cost_nanos"] for n in az["nodes"]] == [45, 45]  # a scale set's cost is shared by its nodes
    gke = kk.nodes([{"cluster": "g", "nodes": [{"name": "gke-g-pool-1", "cpu_allocatable_m": 1000, "memory_allocatable": GI}]}],
                   {"status": "ok", "clusters": [{"name": "g", "machines": {"gke-g-pool-1": 12}}]}, "gcp")
    assert gke["nodes"][0]["cost_nanos"] == 12 and gke["clusters"][0]["requests_known"] is False  # an older collector: priced by the node's name


def test_workloads_group_by_a_label_and_unlabelled_ones_are_kept():
    from costlens.query import kubernetes as kk
    c = lambda ns, name, labels, cpu: {"namespace": ns, "kind": "Deployment", "workload": name, "container": "app", "labels": labels, "pods": 2,
                                       "cpu_request_m": cpu, "memory_request": 2**30, "cpu_used_m": {"p50": 1, "p95": cpu // 4, "max": cpu}}
    s = {"cluster": "shop", "containers": [c("a", "api", {"team": "pay", "app": "api"}, 500), c("b", "web", {"team": "pay"}, 300), c("b", "cron", {}, 100)]}
    bill = {"status": "ok", "workloads": [{"cluster": "shop", "namespace": "a", "workload": "api", "nanos": 7}, {"cluster": "shop", "namespace": "b", "workload": "web", "nanos": 3}]}
    found = kk.by_label([s], bill)
    assert found["keys"] == ["team", "app"] and found["priced"] and found["workloads"] == 3
    team = {g["value"]: g for g in found["groups"]["team"]}
    assert team["pay"]["cost_nanos"] == 10 and team["pay"]["workloads"] == 2 and team["pay"]["cpu_requested"] == "1.60 cores"
    assert team["(no label)"]["workloads"] == 1 and found["groups"]["team"][-1]["none"]
    assert kk.by_label([s], {"status": "no_data"})["groups"]["team"][0]["cost"] is None



def test_without_a_bill_nodes_are_priced_at_list_price_and_marked_so():
    from decimal import Decimal
    from costlens.query import kube_prices
    from costlens.query import kubernetes as kk
    kube_prices._CACHE.clear()
    asked = []

    def lookup(cloud, asks):
        asked.append((cloud, asks))
        return ["0.096" if a["size"] == "m5.large" else None for a in asks]
    nodes = [{"name": "n1", "instance_type": "m5.large", "region": "us-east-1", "cpu_allocatable_m": 2000, "memory_allocatable": 2**33},
             {"name": "n2", "instance_type": "odd.size", "region": "us-east-1", "cpu_allocatable_m": 2000, "memory_allocatable": 2**33}]
    prices = kube_prices.hourly("aws", nodes, lookup)
    assert prices == {("m5.large", "us-east-1"): Decimal("0.096"), ("odd.size", "us-east-1"): None}
    assert kube_prices.hourly("aws", nodes, lookup) == prices and len(asked) == 1  # kept for six hours
    v = kk.nodes([{"cluster": "only-k8s", "nodes": nodes}], {"status": "no_data"}, "aws", prices)
    by = {n["node"]: n for n in v["nodes"]}
    assert by["n1"]["cost"] is None and by["n1"]["list_monthly_nanos"] == 70_080_000_000 and by["n1"]["list_monthly"] == "$70.08"  # 730 hours
    assert "list_monthly" not in by["n2"]  # no single list price: not priced
    assert v["clusters"][0]["list_monthly"] == "$70.08" and v["clusters"][0]["pools"][0]["list_monthly"] == "$70.08"
    billed = kk.nodes([{"cluster": "c", "nodes": [dict(nodes[0], instance_id="i-1")]}], {"status": "ok", "clusters": [{"name": "c", "machines": {"i-1": 5}}]}, "aws", prices)
    assert billed["nodes"][0]["cost_nanos"] == 5 and "list_monthly" not in billed["nodes"][0]  # the bill wins
