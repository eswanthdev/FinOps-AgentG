"""The read-only Kubernetes collector: quantities, owners, percentiles and the hourly report, against a fake cluster API."""
from __future__ import annotations

import gzip
import importlib.util
import json
from pathlib import Path

CHART = Path(__file__).resolve().parents[1] / "kubernetes-collector" / "chart"
spec = importlib.util.spec_from_file_location("collector", CHART / "files" / "collector.py")
collector = importlib.util.module_from_spec(spec)
spec.loader.exec_module(collector)


def pod(namespace, name, owner_kind, owner_name, containers, node="n1", phase="Running", statuses=(), claims=()):
    return {"metadata": {"namespace": namespace, "name": name, "labels": {"app": "shop", "team": "payments", "secret-ish": "x"},
                         "annotations": {"token": "never"}, "ownerReferences": [{"kind": owner_kind, "name": owner_name, "controller": True}]},
            "spec": {"nodeName": node, "containers": containers, "volumes": [{"name": "d", "persistentVolumeClaim": {"claimName": c}} for c in claims]},
            "status": {"phase": phase, "containerStatuses": list(statuses)}}


def container(name, cpu="500m", mem="512Mi", cpu_limit=None, mem_limit="1Gi", env=None):
    res = {"requests": {"cpu": cpu, "memory": mem}, "limits": {"memory": mem_limit} | ({"cpu": cpu_limit} if cpu_limit else {})}
    return {"name": name, "resources": res, "env": env or [{"name": "PASSWORD", "value": "hunter2"}]}


API = {
    "/api/v1/pods": {"items": [
        pod("shop", "api-7d9-abc", "ReplicaSet", "api-7d9", [container("api")], statuses=[{"name": "api", "restartCount": 2, "lastState": {"terminated": {"reason": "OOMKilled"}}}]),
        pod("shop", "api-7d9-def", "ReplicaSet", "api-7d9", [container("api")], node="n2"),
        pod("shop", "report-28911520-x", "Job", "report-28911520", [container("report", cpu="1")], claims=["data"]),
        pod("shop", "old", "Job", "once", [container("once")], phase="Succeeded"),
        {"metadata": {"namespace": "kube-system", "name": "loner"}, "spec": {"nodeName": "n1", "containers": [container("c", cpu=None, mem=None, mem_limit=None)]}, "status": {"phase": "Running"}}]},
    "/apis/apps/v1/replicasets": {"items": [{"metadata": {"namespace": "shop", "name": "api-7d9", "ownerReferences": [{"kind": "Deployment", "name": "api"}]}}]},
    "/api/v1/nodes": {"items": [{"metadata": {"name": "n1", "labels": {"node.kubernetes.io/instance-type": "m5.large", "topology.kubernetes.io/zone": "us-east-1a",
                                                                     "topology.kubernetes.io/region": "us-east-1", "eks.amazonaws.com/nodegroup": "general", "eks.amazonaws.com/capacityType": "SPOT"}},
                                 "spec": {"providerID": "aws:///us-east-1a/i-0abc"},
                                 "status": {"capacity": {"cpu": "2", "memory": "8023876Ki"}, "allocatable": {"cpu": "1930m", "memory": "7313476Ki"}}}]},
    "/apis/autoscaling/v2/horizontalpodautoscalers": {"items": [{"metadata": {"namespace": "shop"}, "spec": {"scaleTargetRef": {"kind": "Deployment", "name": "api"},
                                                                                                         "minReplicas": 2, "maxReplicas": 6, "metrics": [{"type": "Resource", "resource": {"name": "cpu"}}]}}]},
    "/api/v1/persistentvolumeclaims": {"items": [{"metadata": {"namespace": "shop", "name": "data"}, "spec": {"storageClassName": "gp3"}, "status": {"phase": "Bound", "capacity": {"storage": "100Gi"}}},
                                                 {"metadata": {"namespace": "shop", "name": "orphan"}, "spec": {"storageClassName": "gp2"}, "status": {"phase": "Bound", "capacity": {"storage": "50Gi"}}}]},
}


def metrics(cpu_api, cpu_report="900m"):
    return {"items": [{"metadata": {"namespace": "shop", "name": "api-7d9-abc"}, "containers": [{"name": "api", "usage": {"cpu": cpu_api, "memory": "200Mi"}}]},
                      {"metadata": {"namespace": "shop", "name": "api-7d9-def"}, "containers": [{"name": "api", "usage": {"cpu": "100000000n", "memory": "180Mi"}}]},
                      {"metadata": {"namespace": "shop", "name": "report-28911520-x"}, "containers": [{"name": "report", "usage": {"cpu": cpu_report, "memory": "1Gi"}}]}]}


def test_quantities_and_percentiles():
    assert collector.millicores("250m") == 250 and collector.millicores("2") == 2000 and collector.millicores("123456789n") == 123
    assert collector.nbytes("128Mi") == 134217728 and collector.nbytes("1G") == 10**9 and collector.nbytes("8023876Ki") == 8023876 * 1024
    assert collector.quantity("nonsense") is None and collector.millicores(None) is None
    assert collector.percentiles([5, 1, 3, 2, 4]) == {"p50": 3, "p95": 5, "max": 5} and collector.percentiles([]) is None
    assert collector.percentiles(list(range(1, 101)))["p95"] == 95


def test_an_hourly_report_names_workloads_not_pods_and_sends_nothing_private():
    tick = iter(range(0, 10_000, 60))
    def get(path):
        if path == "/apis/metrics.k8s.io/v1beta1/pods":
            return metrics(next(cpu))
        if path == "/apis/metrics.k8s.io/v1beta1/nodes":
            return {"items": [{"metadata": {"name": "n1"}, "usage": {"cpu": "700m", "memory": "3Gi"}}]}
        return API[path]
    c = collector.Collector(get, "shop-prod", clock=lambda: float(next(tick)))
    cpu = iter(["50m", "60m", "70m", "400m"])
    for _ in range(4):
        c.sample()
    doc = c.report()
    text = json.dumps(doc)
    assert "hunter2" not in text and "PASSWORD" not in text and "never" not in text and "api-7d9-abc" not in text and "secret-ish" not in text
    by = {(w["namespace"], w["kind"], w["name"]): w for w in doc["workloads"]}
    assert set(by) == {("shop", "Deployment", "api"), ("shop", "CronJob", "report"), ("kube-system", "Pod", "loner")}  # finished pods are left out
    api = by[("shop", "Deployment", "api")]
    assert api["pods"] == 2 and api["nodes"] == 2 and api["autoscaler"] == {"min": 2, "max": 6, "metrics": ["cpu"]} and api["labels"] == {"app": "shop", "team": "payments"}
    box = api["containers"][0]
    assert (box["cpu_request_m"], box["memory_request"], box["memory_limit"], box["cpu_limit_m"]) == (500, 536870912, 1073741824, None)
    assert box["samples"] == 8 and box["cpu_used_m"] == {"p50": 100, "p95": 400, "max": 400} and box["restarts"] == 2 and box["oom_kills"] == 1
    assert by[("kube-system", "Pod", "loner")]["containers"][0]["cpu_request_m"] is None  # no requests set
    node = doc["nodes"][0]
    assert (node["provider"], node["instance_type"], node["pool"], node["spot"], node["cpu_allocatable_m"]) == ("aws", "m5.large", "general", True, 1930)
    assert node["cpu_used_m"] == {"p50": 700, "p95": 700, "max": 700} and doc["provider"] == "aws" and doc["region"] == "us-east-1"
    assert (node["instance_id"], node["compute"], node["cpu_requested_m"], node["memory_requested"], node["pods"]) == ("i-0abc", "", 1500, 2**30, 3)
    assert {v["claim"]: v["in_use"] for v in doc["volumes"]} == {"data": True, "orphan": False}
    assert doc["window"] == {"start": "1970-01-01T00:00:00+00:00", "end": "1970-01-01T00:01:00+00:00"} and c.samples == {}


def test_without_metrics_server_requests_are_still_reported_with_a_note():
    def get(path):
        if "metrics.k8s.io" in path:
            raise OSError("404")
        return API[path]
    c = collector.Collector(get, "x")
    c.sample()
    doc = c.report()
    assert doc["workloads"] and doc["workloads"][0]["containers"][0]["samples"] == 0 and "metrics-server" in doc["notes"][0]


def test_the_report_is_sent_gzipped_with_the_key_and_only_over_https():
    seen = {}

    class Answer:
        status = 202
        def __enter__(self): return self
        def __exit__(self, *a): return False

    def opener(request, timeout):
        seen.update(url=request.full_url, headers=dict(request.header_items()), body=json.loads(gzip.decompress(request.data)))
        return Answer()
    assert collector.send("https://costlens.example.com/pipeline/kubernetes", "clk_x", {"cluster": "a"}, opener, compress=True) == (202, "")
    assert seen["headers"]["Authorization"] == "Bearer clk_x" and seen["headers"]["Content-encoding"] == "gzip" and seen["body"] == {"cluster": "a"}

    def plain(request, timeout):
        seen.update(headers=dict(request.header_items()), raw=json.loads(request.data))
        return Answer()
    assert collector.send("https://costlens.example.com/pipeline/kubernetes", "clk_x", {"cluster": "b"}, plain) == (202, "")
    assert "Content-encoding" not in seen["headers"] and seen["raw"] == {"cluster": "b"}  # plain JSON unless asked
    import pytest
    with pytest.raises(ValueError):
        collector.send("http://costlens.example.com/x", "k", {})


def test_the_chart_is_read_only_and_runs_only_the_script():
    rbac = (CHART / "templates" / "rbac.yaml").read_text()
    deploy = (CHART / "templates" / "deployment.yaml").read_text()
    verbs = {line.strip() for line in rbac.splitlines() if line.strip().startswith("verbs:")}
    resources = " ".join(line for line in rbac.splitlines() if line.strip().startswith("resources:"))
    assert verbs == {"verbs: [get, list]"} and not any(word in resources for word in ("secrets", "configmaps", "pods/log", "pods/exec"))
    assert "readOnlyRootFilesystem: true" in deploy and "runAsNonRoot: true" in deploy and "ingress: []" in deploy
    assert 'Files.Get "files/collector.py"' in deploy and "python, -I, -B, -u, /opt/costlens/collector.py" in deploy


def test_the_machine_under_a_node_and_serverless_nodes_are_named():
    node = lambda name, labels, provider: collector._node_facts({"metadata": {"name": name, "labels": labels}, "spec": {"providerID": provider}, "status": {}})
    assert node("gke-a-pool-1", {}, "gce://proj/us-east4-a/gke-a-pool-1")["instance_id"] == "gke-a-pool-1"
    az = node("aks-np-1", {"kubernetes.azure.com/agentpool": "np"}, "azure:///subscriptions/s/resourceGroups/MC_g/providers/Microsoft.Compute/virtualMachineScaleSets/aks-np-123-vmss/virtualMachines/1")
    assert az["instance_id"] == "aks-np-123-vmss" and az["compute"] == ""
    assert node("fargate-ip-10-0-1-2.ec2.internal", {"eks.amazonaws.com/compute-type": "fargate"}, "aws:///us-east-1a/x")["compute"] == "fargate"
    assert node("i-0123", {"eks.amazonaws.com/compute-type": "auto"}, "aws:///us-east-1a/i-0123")["compute"] == "auto"
    assert node("gk3-auto-pool-1-abc", {}, "gce://p/z/gk3-auto-pool-1-abc")["compute"] == "autopilot"
    assert node("virtual-node-aci-linux", {"type": "virtual-kubelet"}, "")["compute"] == "virtual"

