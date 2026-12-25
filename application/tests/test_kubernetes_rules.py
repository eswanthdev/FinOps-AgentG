"""Kubernetes cards (phase 3): what fires, what is proposed, that money is counted once, and that decisions are confirmed by the collector."""
from __future__ import annotations

from datetime import date, datetime, timedelta, timezone

from costlens.query import kubernetes_rules as kr
from costlens.store import connect
from costlens.workflow import decisions as made
from costlens.workflow import kube_decisions

MI, GI = 2**20, 2**30
NOW = datetime(2026, 12, 26, 12, tzinfo=timezone.utc)


def container(ns, kind, name, c="app", cpu=1000, mem=2 * GI, p95=100, cpu_max=150, mem_max=300 * MI, hours=48, pods=2, oom=0, limit=None, scaler=None):
    return {"namespace": ns, "kind": kind, "workload": name, "container": c, "labels": {}, "autoscaler": scaler, "cpu_request_m": cpu, "cpu_limit_m": None,
            "memory_request": mem, "memory_limit": limit, "hours": hours, "restarts": 0, "oom_kills": oom, "samples": hours * 60, "last_seen": "",
            "pods": pods, "measured_hours": hours, "cpu_used_m": {"p50": p95 // 2, "p95": p95, "max": cpu_max},
            "memory_used": {"p50": mem_max // 2, "p95": mem_max - MI, "max": mem_max}}


def summary(containers, nodes=4, volumes=(), made_at=NOW):
    return {"version": 1, "cluster": "shop", "provider": "aws", "region": "us-east-1", "made_at": made_at.isoformat(), "hours": 48,
            "containers": containers, "volumes": list(volumes),
            "nodes": [{"name": f"n{i}", "instance_type": "m6i.xlarge", "pool": "general", "cpu_allocatable_m": 3920, "memory_allocatable": 15 * GI} for i in range(nodes)]}


BILL = {"status": "ok", "clusters": [{"name": "shop", "account": "111122223333", "nodes_nanos": 400 * 10**9}]}


def test_requests_far_above_use_get_a_card_with_the_change_and_no_amount_of_their_own():
    s = summary([container("shop", "Deployment", "api"), container("kube-system", "Deployment", "coredns"),
                 container("shop", "Deployment", "busy", cpu=200, p95=180, cpu_max=190, mem=512 * MI, mem_max=480 * MI)])
    found = kr.check([s], BILL, "aws")
    right = [c for c in found["cards"] if c["rule_id"] == "k8s-rightsize"]
    assert [c["workload"] for c in right] == ["api"]  # kube-system is the cloud's, busy uses what it asks for
    card = right[0]
    assert card["monthly_savings_nanos"] is None and card["family"] == "k8s_workload" and card["id"].startswith("k8srule-")
    assert card["containers"][0]["cpu_proposed"] == "125m" and card["containers"][0]["memory_proposed"] == "352Mi"
    assert card["change"] == "kubectl -n shop set resources deployment/api -c app --requests=cpu=125m,memory=352Mi"
    assert card["frees"]["cpu_m"] == (1000 - 125) * 2


def test_fewer_nodes_carries_the_only_saving_from_the_bill_node_cost():
    s = summary([container("shop", "Deployment", f"w{i}") for i in range(4)], nodes=4)
    found = kr.check([s], BILL, "aws")
    nodes = [c for c in found["cards"] if c["rule_id"] == "k8s-fewer-nodes"]
    assert len(nodes) == 1 and nodes[0]["nodes"]["now"] == 4 and nodes[0]["nodes"]["needed"] == 2
    assert nodes[0]["monthly_savings_nanos"] == 200 * 10**9  # 2 of 4 nodes' cost in the last 30 days
    assert found["totals"]["monthly_savings_nanos"] == 200 * 10**9 and found["totals"]["priced"] == 1
    unpriced = kr.check([s], {"status": "no_data"}, "aws")
    assert [c["monthly_savings_nanos"] for c in unpriced["cards"] if c["rule_id"] == "k8s-fewer-nodes"] == [None]
    assert "aws eks update-nodegroup-config --cluster-name shop --nodegroup-name general" in nodes[0]["change"]
    fargate = summary([container("shop", "Deployment", f"w{i}") for i in range(4)], nodes=4)
    for n in fargate["nodes"]:
        n["compute"] = "fargate"
    assert not [c for c in kr.check([fargate], BILL, "aws")["cards"] if c["rule_id"] == "k8s-fewer-nodes"]  # billed per pod: no nodes to remove
    auto = summary([container("shop", "Deployment", f"w{i}") for i in range(4)], nodes=4)
    for n in auto["nodes"]:
        n["compute"] = "auto"
    assert "EKS Auto Mode removes the nodes by itself" in next(c for c in kr.check([auto], BILL, "aws")["cards"] if c["rule_id"] == "k8s-fewer-nodes")["change"]


def test_a_short_day_waits_and_unset_requests_oom_and_unused_volumes_fire():
    assert kr.check([summary([container("shop", "Deployment", "api", hours=5)])], BILL, "aws")["waiting"][0]["hours"] == 5
    s = summary([container("shop", "Deployment", "loose", cpu=None, mem=None), container("shop", "StatefulSet", "db", oom=3, limit=GI, mem=GI, mem_max=GI)],
                volumes=[{"namespace": "shop", "claim": "old-data", "storage_class": "gp3", "size": 50 * GI, "phase": "Bound", "in_use": False}])
    rules = {c["rule_id"]: c for c in kr.check([s], BILL, "aws")["cards"]}
    assert rules["k8s-requests-unset"]["containers"][0]["cpu_proposed"] == "125m"
    assert rules["k8s-oom"]["containers"][0]["memory_limit_proposed"] == "1536Mi" and rules["k8s-oom"]["severity"] == "high"
    assert rules["k8s-volume-unused"]["volume"]["size"] == "50.00 GiB" and "delete pvc old-data" in rules["k8s-volume-unused"]["change"]


def test_a_decision_on_a_card_is_confirmed_when_the_collector_sees_the_new_requests(tmp_path):
    s = summary([container("shop", "Deployment", "api")])
    card = next(c for c in kr.check([s], BILL, "gcp")["cards"] if c["rule_id"] == "k8s-rightsize")
    conn = connect(str(tmp_path / "t.sqlite"))
    opts = made.options(card)
    assert opts["family"] == "k8s_workload" and opts["recommended_choice"] == "rightsize" and opts["cloud"] == "gcp"
    assert [c["key"] for c in opts["choices"]] == ["rightsize", "keep", "snooze", "hand_off", "wrong"]  # only the card's own change
    saved = made.decide(conn, card, {"recommendation_id": card["id"], "service": "kubernetes", "choice": "rightsize"}, "a@b.co", True, date(2026, 12, 26), NOW.isoformat())
    assert saved["status"] == "approved" and saved["cloud"] == "gcp" and saved["k8s"]["workload"] == "api"
    assert [d["recommendation_id"] for d in made.listing(conn, date(2026, 12, 26), "gcp")] == [card["id"]] and not made.listing(conn, date(2026, 12, 26), "aws")
    made.done(conn, card["id"], "a@b.co", "2026-12-26", date(2026, 12, 26), NOW.isoformat())
    assert kube_decisions.check_all(conn, [s], NOW) == {"confirmed": 0, "came_back": 0}  # still asks for 1000m
    changed = summary([container("shop", "Deployment", "api", cpu=125, mem=352 * MI)])
    stale = summary([container("shop", "Deployment", "api", cpu=125, mem=352 * MI)], made_at=NOW - timedelta(hours=5))
    assert kube_decisions.check_all(conn, [stale], NOW)["confirmed"] == 0  # an old summary says nothing
    assert kube_decisions.check_all(conn, [changed], NOW)["confirmed"] == 1 and made.get(conn, card["id"])["status"] == "confirmed"
    assert kube_decisions.check_all(conn, [s], NOW)["came_back"] == 1
