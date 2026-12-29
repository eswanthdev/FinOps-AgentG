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


def test_an_autoscaler_floor_that_holds_idle_pods_can_come_down_and_frees_what_they_ask_for():
    scaler = {"min": 6, "max": 20, "metrics": ["cpu"]}
    idle = container("shop", "Deployment", "web", cpu=500, p95=100, cpu_max=140, mem=256 * MI, mem_max=240 * MI, pods=6, scaler=scaler)
    idle.update(pods_min=6, pods_max=6)
    busy = container("shop", "Deployment", "busy", cpu=500, p95=400, cpu_max=450, mem=256 * MI, mem_max=240 * MI, pods=6, scaler=scaler)
    busy.update(pods_min=6, pods_max=6)
    scaled = container("shop", "Deployment", "scaled", cpu=500, p95=100, cpu_max=140, mem=256 * MI, mem_max=240 * MI, pods=7, scaler=scaler)
    scaled.update(pods_min=6, pods_max=11)
    cards = [c for c in kr.check([summary([idle, busy, scaled])], BILL, "aws")["cards"] if c["rule_id"] == "k8s-hpa-floor"]
    assert [c["workload"] for c in cards] == ["web"]  # busy uses its pods, scaled rose above its floor
    card = cards[0]
    assert card["hpa"]["min"] == 6 and card["hpa"]["proposed"] == 2 and card["hpa"]["busy"] == "20%"  # 6 × 20% / 70% → 2 (never below 2)
    assert card["frees"]["cpu_m"] == 4 * 500 and card["monthly_savings_nanos"] is None and card["counted"]
    assert '"minReplicas":2' in card["change"]
    old = container("shop", "Deployment", "old", cpu=500, p95=100, cpu_max=140, mem=256 * MI, mem_max=240 * MI, pods=6, scaler=scaler)  # no pods_max yet
    assert not [c for c in kr.check([summary([old])], BILL, "aws")["cards"] if c["rule_id"] == "k8s-hpa-floor"]


def test_spot_is_offered_for_replicated_deployments_on_on_demand_nodes_and_never_priced():
    s = summary([container("shop", "Deployment", "api", pods=3), container("shop", "StatefulSet", "db", pods=3), container("shop", "Deployment", "solo", pods=1)])
    card = next(c for c in kr.check([s], BILL, "gcp")["cards"] if c["rule_id"] == "k8s-spot")
    assert card["workloads"] == ["shop/api"] and "2 other workloads" in card["why"]
    assert card["monthly_savings_nanos"] is None and not card["counted"] and "--spot" in card["change"] and "gke-spot" in card["change"]
    for n in s["nodes"][:1]:
        n["spot"] = True
    assert not [c for c in kr.check([s], BILL, "gcp")["cards"] if c["rule_id"] == "k8s-spot"]  # Spot is in use already


def test_graviton_is_priced_at_list_prices_and_never_added_to_the_total():
    from decimal import Decimal
    s = summary([container("shop", "Deployment", f"w{i}") for i in range(4)], nodes=4)
    asks = kr.price_asks([s], "aws")
    assert {a["instance_type"] for a in asks} == {"m6i.xlarge", "m7g.xlarge"} and kr.price_asks([s], "gcp") == []
    prices = {("m6i.xlarge", "us-east-1"): Decimal("0.192"), ("m7g.xlarge", "us-east-1"): Decimal("0.1632")}
    found = kr.check([s], BILL, "aws", prices)
    card = next(c for c in found["cards"] if c["rule_id"] == "k8s-graviton")
    assert card["graviton"][0]["to"] == "m7g.xlarge" and card["graviton"][0]["nodes"] == 4
    assert card["monthly_savings_nanos"] == 4 * 730 * 28_800_000 and not card["counted"]  # 4 nodes × 730 h × $0.0288
    assert found["totals"]["monthly_savings_nanos"] == 200 * 10**9  # only the fewer-nodes card counts
    assert next(c for c in kr.check([s], BILL, "aws")["cards"] if c["rule_id"] == "k8s-graviton")["monthly_savings_nanos"] is None  # no price, no amount
    for n in s["nodes"]:
        n["arch"] = "arm64"
    assert not [c for c in kr.check([s], BILL, "aws", prices)["cards"] if c["rule_id"] == "k8s-graviton"]


def test_daemonsets_taking_a_large_share_of_small_nodes_suggest_larger_nodes():
    s = summary([container("shop", "Deployment", "api"), container("monitoring", "DaemonSet", "agent", cpu=800, p95=50, mem=GI, mem_max=200 * MI, pods=4)])
    card = next(c for c in kr.check([s], BILL, "aws")["cards"] if c["rule_id"] == "k8s-node-size")
    assert card["nodes"]["bigger"] == "m6i.2xlarge" and card["nodes"]["daemon_share"] == "20%" and not card["counted"]
    assert "m6i.2xlarge" in card["change"]


def test_nodes_that_ran_every_hour_for_a_week_point_to_a_commitment():
    s = summary([container("shop", "Deployment", "api")])
    assert not [c for c in kr.check([s], BILL, "aws")["cards"] if c["rule_id"] == "k8s-commitment"]  # no node history yet
    s.update(node_hours=200, node_floor={"m6i.xlarge": 3})
    card = next(c for c in kr.check([s], BILL, "aws")["cards"] if c["rule_id"] == "k8s-commitment")
    assert card["title"] == "3 nodes ran in every hour for 200 hours" and "Compute Savings Plan" in card["action"]
    assert card["monthly_savings_nanos"] is None and "$300.00" in card["why"]  # 3 of 4 nodes' cost


def test_the_new_choices_are_confirmed_from_the_collector():
    k = {"namespace": "shop", "kind": "Deployment", "workload": "web", "hpa": {"proposed": 2}}
    lowered = {"containers": [dict(container("shop", "Deployment", "web"), autoscaler={"min": 2})], "nodes": []}
    assert kube_decisions.shows("lower_min", k, lowered) is True
    assert kube_decisions.shows("use_spot", {}, {"nodes": [{"spot": True}]}) is True
    assert kube_decisions.shows("use_arm", {"graviton": [{"from": "m6i.xlarge"}]}, {"nodes": [{"instance_type": "m7g.xlarge"}]}) is True
    assert kube_decisions.shows("larger_nodes", {"nodes": {"instance_type": "m6i.xlarge"}}, {"nodes": [{"instance_type": "m6i.xlarge"}]}) is False
    rec = next(c for c in kr.check([summary([container("shop", "Deployment", "api", pods=3)])], BILL, "aws")["cards"] if c["rule_id"] == "k8s-spot")
    assert made.family(rec) == "k8s_cluster" and [o["key"] for o in made.options(rec)["choices"]][0] == "use_spot"


def test_node_checks_do_not_wait_for_a_day_of_measurements():
    from decimal import Decimal
    s = summary([container("shop", "Deployment", "api", pods=3, hours=5)])
    found = kr.check([s], BILL, "aws", {("m6i.xlarge", "us-east-1"): Decimal("0.192"), ("m7g.xlarge", "us-east-1"): Decimal("0.1632")})
    assert {c["rule_id"] for c in found["cards"]} == {"k8s-spot", "k8s-graviton"} and found["waiting"][0]["hours"] == 5
    assert found["totals"]["monthly_savings_nanos"] == 0  # neither is added to the total


# ------------------------------------------------------------------ rules from the official documentation and the general collector check
def docs():
    import json
    from pathlib import Path
    return json.loads((Path(__file__).parent / "fixtures" / "rules" / "k8s.json").read_text())


def cards_of(s, cloud="aws"):
    return {(c["rule_id"], c["resource_id"]): c for c in kr.check([s], BILL, cloud)["cards"]}


def week(c, **more):  # a container measured for a whole week, in every hour
    return {**c, "hours": 168, "measured_hours": 168, "pods_min": c["pods"], "pods_max": c["pods"], **more}


def test_every_new_rule_cites_an_official_page_and_is_a_check_or_advice():
    new = [d for d in docs() if d.get("added") == "2026-12-30"]
    assert len(new) == 23 and sum(1 for d in new if d.get("collector_check")) == 9
    for d in new:
        assert d["sources"] and all(u.startswith("https://") for u in d["sources"]) and d["title"] and d["action"] and d["criteria"], d["id"]
        assert (d["quality"] == "collector_check") == (kr.collector_check(d.get("collector_check")) is not None) == kr.checked(d), d["id"]
    old = [d for d in docs() if d["id"] in kr.MEASURED]
    assert len(old) == 10 and all(d["title"] and d["action"] and kr.checked(d) for d in old)  # their titles and actions are in the table now, not in the code
    assert kr._t("k8s-hpa-floor", "action", min=4, proposed=2) == "Lower the minimum from 4 to 2 pods" and kr._t("k8s-spot", "title", workloads="3 workloads") == "3 workloads could run on Spot nodes"


def test_a_general_check_takes_only_known_facts_ops_and_plain_values():
    ok = kr.collector_check({"on": "workload", "hours": 168, "non_prod": True, "where": [["pods_min", "ge", 1], ["kind", "in", ["Deployment"]]]})
    assert ok == {"on": "workload", "where": [("pods_min", "ge", 1), ("kind", "in", ["Deployment"])], "non_prod": True, "clouds": [], "hours": 168}
    for bad in ({"on": "pod", "where": [["pods_min", "ge", 1]]}, {"on": "workload", "where": []}, {"on": "workload", "where": [["secret", "eq", 1]]},
                {"on": "workload", "where": [["pods_min", "like", 1]]}, {"on": "workload", "where": [["pods_min", "ge", "1; drop"]]}, {"on": "workload", "where": [["kind", "eq", "a'b"]]},
                {"on": "cluster", "where": [["nodes", "ge", 2]], "clouds": ["oracle"]}, {"on": "workload", "where": [["pods_min", "ge", 1]], "hours": 0}, None, "workload"):
        assert kr.collector_check(bad) is None
    assert kr.collector_check({"on": "node_pool", "non_prod": True, "where": [["nodes", "ge", 2]]})["non_prod"] is False  # a node pool has no namespace to judge by


def test_idle_and_non_production_workloads_need_a_week_and_carry_no_amount():
    idle = week(container("shop", "Deployment", "old-api", p95=2, pods=2))
    busy = week(container("shop", "Deployment", "api", p95=400, pods=2))
    dev = week(container("shop-dev", "Deployment", "web", p95=300, pods=2))
    labelled = week(container("payments", "StatefulSet", "db", p95=300, pods=1), labels={"env": "staging"})
    prod_label = week(container("lab", "Deployment", "site", p95=300, pods=1), labels={"environment": "production"})
    s = {**summary([idle, busy, dev, labelled, prod_label]), "hours": 168}
    found = cards_of(s)
    assert {k for k in found if k[0] in ("k8s-workload-idle", "k8s-nonprod-always-on")} == {
        ("k8s-workload-idle", "shop/shop/Deployment/old-api/k8s-workload-idle"), ("k8s-nonprod-always-on", "shop/shop-dev/Deployment/web/k8s-nonprod-always-on"),
        ("k8s-nonprod-always-on", "shop/payments/StatefulSet/db/k8s-nonprod-always-on")}  # a production label beats a namespace called lab
    card = found[("k8s-workload-idle", "shop/shop/Deployment/old-api/k8s-workload-idle")]
    assert card["monthly_savings_nanos"] is None and card["counted"] is False and card["family"] == "k8s_workload" and card["collector_check"] == "workload"
    assert "a pod uses 2m of CPU at the p95" in card["why"] and "running in 100% of the measured hours" in card["why"] and "KEDA" in card["why"]
    assert card["change"].startswith("kubectl -n shop scale deployment/old-api --replicas=0") and card["learn"].startswith("https://keda.sh/")
    assert "in a namespace named as non-production" in found[("k8s-nonprod-always-on", "shop/shop-dev/Deployment/web/k8s-nonprod-always-on")]["why"]
    assert "labelled as non-production" in found[("k8s-nonprod-always-on", "shop/payments/StatefulSet/db/k8s-nonprod-always-on")]["why"]
    short = {**summary([container("shop", "Deployment", "old-api", p95=2, pods=2)]), "hours": 48}  # two days: a quiet weekend is not an idle workload
    assert not [k for k in cards_of(short) if k[0] in ("k8s-workload-idle", "k8s-nonprod-always-on")]
    assert kr.check([s], BILL, "aws")["totals"]["monthly_savings_nanos"] == sum(c["monthly_savings_nanos"] or 0 for c in found.values() if c["rule_id"] == "k8s-fewer-nodes")


def test_autoscaler_checks_and_fixed_pods():
    fixed = week(container("shop", "Deployment", "web", p95=200, pods=4))
    scaled = week(container("shop", "Deployment", "api", p95=200, pods=3), autoscaler={"min": 3, "max": 3, "metrics": ["cpu"]})
    blind = [week(container("shop", "Deployment", "jobs", p95=200, pods=2), autoscaler={"min": 1, "max": 5, "metrics": ["cpu"]}),
             week(container("shop", "Deployment", "jobs", c="sidecar", cpu=None, p95=20, pods=2), autoscaler={"min": 1, "max": 5, "metrics": ["cpu"]}, pods_min=1)]
    found = cards_of({**summary([fixed, scaled, *blind]), "hours": 168})
    rules = {k[0] for k in found}
    assert {"k8s-fixed-pods-no-autoscaler", "k8s-hpa-min-equals-max", "k8s-hpa-without-requests"} <= rules and "k8s-no-workload-autoscaling" not in rules
    assert found[("k8s-fixed-pods-no-autoscaler", "shop/shop/Deployment/web/k8s-fixed-pods-no-autoscaler")]["change"] == "kubectl -n shop autoscale deployment/web --min=2 --max=<today's number of pods> --cpu-percent=70"
    assert "the autoscaler's minimum equals its maximum" in found[("k8s-hpa-min-equals-max", "shop/shop/Deployment/api/k8s-hpa-min-equals-max")]["why"]
    assert ("k8s-hpa-without-requests", "shop/shop/Deployment/jobs/k8s-hpa-without-requests") in found
    plain = {**summary([container("shop", "Deployment", f"svc{i}", p95=600) for i in range(5)]), "hours": 48}
    assert ("k8s-no-workload-autoscaling", "shop/cluster/k8s-no-workload-autoscaling") in cards_of(plain)


def test_node_pool_volume_and_cloud_only_checks():
    s = summary([container("shop", "Deployment", "api", p95=600)], volumes=[{"namespace": "shop", "claim": "data", "storage_class": "gp2", "size": 100 * GI, "phase": "Bound", "in_use": True}])
    for n in s["nodes"]:
        n.update(cpu_requested_m=500, memory_requested=2 * GI, arch="amd64", pool="general")
    found = cards_of(s)
    pool = found[("k8s-pool-mostly-empty", "shop/pool/general/k8s-pool-mostly-empty")]
    assert pool["family"] == "k8s_cluster" and "pods ask for 12% of its CPU" in pool["why"] and pool["kind"] == "NodePool"
    assert ("k8s-volume-gp2", "shop/shop/pvc/data/check/k8s-volume-gp2") in found and ("k8s-no-arm-nodes", "shop/cluster/k8s-no-arm-nodes") not in found  # the Arm rule is Azure's
    azure = cards_of(s, "azure")
    assert ("k8s-no-arm-nodes", "shop/cluster/k8s-no-arm-nodes") in azure and not [k for k in azure if k[0] == "k8s-volume-gp2"]
    for n in s["nodes"]:
        n.update(cpu_requested_m=None)  # a collector too old to say what pods ask for: nothing is claimed
    assert not [k for k in cards_of(s) if k[0] == "k8s-pool-mostly-empty"]


def test_a_general_card_offers_its_change_and_is_confirmed_when_the_check_no_longer_finds_it(tmp_path):
    idle = week(container("shop", "Deployment", "old-api", p95=2, pods=2))
    s = {**summary([idle]), "hours": 168, "made_at": NOW.isoformat()}
    card = next(c for c in kr.check([s], BILL, "aws")["cards"] if c["rule_id"] == "k8s-workload-idle")
    offered = made.options(card)
    assert offered["family"] == "k8s_workload" and offered["recommended_choice"] == "change" and [c["key"] for c in offered["choices"] if c["primary"]] == ["change"]
    assert offered["choices"][0]["key"] == "change" and offered["choices"][0]["seen"] is True  # the collector confirms it, so nobody marks it done
    k = {"cluster": "shop", "namespace": "shop", "kind": "Deployment", "workload": "old-api", "rule": "k8s-workload-idle", "id": card["id"], "cloud": "aws"}
    assert kube_decisions.shows("change", k, s) is False  # still idle: the change has not been made
    gone = {**summary([week(container("shop", "Deployment", "api", p95=400, pods=2))]), "hours": 168}
    assert kube_decisions.shows("change", k, gone) is True and kube_decisions.shows("change", {**k, "rule": "k8s-not-a-rule"}, gone) is None
