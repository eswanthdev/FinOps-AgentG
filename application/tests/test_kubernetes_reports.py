"""Collector reports: the ingest route with a pipeline key, what is kept, the 30-day rollup, and the usage on the Kubernetes page."""
from __future__ import annotations

import gzip
import http.client
import json
import threading
from datetime import datetime, timedelta, timezone

import pytest

from costlens.query import kubernetes as k
from costlens.workflow import kube_reports as kr

NOW = datetime(2026, 12, 24, 12, 5, tzinfo=timezone.utc)


def report(hour: int, cpu_p95=120, mem_p95=300 * 2**20, extra=None):
    end = NOW.replace(hour=hour, minute=0)
    doc = {"version": 1, "cluster": "costlens-k8s", "provider": "aws", "region": "us-east-1",
           "window": {"start": (end - timedelta(hours=1)).isoformat(), "end": end.isoformat()},
           "nodes": [{"name": "ip-1", "instance_type": "t3.small", "pool": "general", "spot": False, "cpu_allocatable_m": 1930, "memory_allocatable": 1_500_000_000,
                      "cpu_used_m": {"p50": 300, "p95": 500, "max": 700}, "memory_used": {"p50": 1, "p95": 2, "max": 3}, "secret": "x"},
                     {"name": "ip-2", "instance_type": "t3.small", "spot": True, "cpu_allocatable_m": 1930, "memory_allocatable": 1_500_000_000}],
           "workloads": [{"namespace": "shop", "kind": "Deployment", "name": "api", "pods": 2, "nodes": 2, "labels": {"team": "payments", "bad key!": "x"},
                          "autoscaler": {"min": 2, "max": 6, "metrics": ["cpu"]},
                          "containers": [{"name": "api", "cpu_request_m": 500, "memory_request": 512 * 2**20, "memory_limit": 2**30, "restarts": 1, "oom_kills": 0, "samples": 60,
                                          "cpu_used_m": {"p50": 80, "p95": cpu_p95, "max": cpu_p95 + 30}, "memory_used": {"p50": 200 * 2**20, "p95": mem_p95, "max": mem_p95 + 10},
                                          "env": [{"name": "PASSWORD", "value": "hunter2"}]}]},
                         {"namespace": "kube-system", "kind": "DaemonSet", "name": "aws-node", "pods": 2,
                          "containers": [{"name": "aws-node", "cpu_request_m": None, "memory_request": None, "samples": 0, "cpu_used_m": None, "memory_used": None}]}],
           "volumes": [{"namespace": "shop", "claim": "orphan", "storage_class": "gp2", "size": 50 * 2**30, "phase": "Bound", "in_use": False}], "notes": []}
    return doc | (extra or {})


def test_only_known_fields_are_kept_and_bad_reports_are_refused(tmp_path):
    storage = kr.Storage(folder=tmp_path)
    kept = kr.store(storage, report(10), NOW)
    assert kept == {"cluster": "costlens-k8s", "hour": "2026-12-24T10", "workloads": 2, "nodes": 2}
    doc = storage.get("costlens-k8s/hours/2026-12-24T10.json")
    text = json.dumps(doc)
    assert "hunter2" not in text and "secret" not in text and "bad key!" not in text and doc["workloads"][0]["labels"] == {"team": "payments"}
    for bad, word in ((report(10, extra={"version": 2}), "version 1"), (report(10, extra={"cluster": "../etc"}), "clusterName"),
                      (report(10, extra={"window": {}}), "time window"), (report(10, extra={"workloads": [{}] * 5001}), "more workloads")):
        with pytest.raises(kr.ReportError, match=word):
            kr.store(storage, bad, NOW)
    future = report(10, extra={"window": {"start": "2027-01-01T00:00:00+00:00", "end": "2027-01-01T01:00:00+00:00"}})
    with pytest.raises(kr.ReportError, match="future"):
        kr.store(storage, future, NOW)


def test_the_rollup_takes_the_p95_of_the_hours_and_the_page_ranks_unused_requests(tmp_path):
    storage = kr.Storage(folder=tmp_path)
    for hour, p95 in zip(range(0, 12), [100, 110, 120, 130, 140, 150, 160, 170, 180, 190, 200, 400]):
        kr.store(storage, report(hour, cpu_p95=p95), NOW)
    kr.store(kr.Storage(folder=tmp_path), report(1, cpu_p95=999) | {"cluster": "other"}, NOW)
    assert kr.rollup_all(storage, NOW) == {"clusters": [{"cluster": "costlens-k8s", "hours": 12, "containers": 2}, {"cluster": "other", "hours": 1, "containers": 2}]}
    s = storage.get("costlens-k8s/summary.json")
    api = next(c for c in s["containers"] if c["workload"] == "api")
    assert api["cpu_used_m"] == {"p50": 80, "p95": 400, "max": 430} and api["measured_hours"] == 12 and api["pods"] == 2 and api["restarts"] == 1
    assert (s["first_hour"], s["last_hour"], s["hours"]) == ("2026-12-24T00", "2026-12-24T11", 12)
    assert (api["pods_min"], api["pods_max"]) == (2, 2)
    assert s["node_hours"] == 12 and s["node_floor"] == {"t3.small": 1}  # the Spot node is not counted for a commitment
    u = k.usage(kr.summaries(storage))
    c = next(x for x in u["clusters"] if x["name"] == "costlens-k8s")
    assert (c["cpu_allocatable"], c["cpu_requested"], c["cpu_used_p95"], c["spot_nodes"]) == ("3.86 cores", "1.00 cores", "0.80 cores", 1)
    assert c["requested_share"] == "26%" and c["used_of_requested"] == "80%"
    w = u["workloads"][0]
    assert (w["name"], w["cpu_request"], w["cpu_p95"], w["used_of_requested"], w["idle_cpu_m"]) == ("api", "1.00 cores", "0.80 cores", "80%", 140)
    daemon = next(x for x in u["workloads"] if x["name"] == "aws-node")
    assert daemon["unset"] is True and daemon["measured_hours"] == 0 and daemon["idle_cpu_m"] is None
    assert k.usage([]) is None


def test_the_route_takes_a_gzipped_report_with_a_pipeline_key_only(tmp_path, monkeypatch):
    from costlens.server import serve
    from costlens.store import connect
    from costlens.workflow import pipeline_keys
    monkeypatch.setenv("COSTLENS_KUBE_DIR", str(tmp_path / "k8s"))
    db = str(tmp_path / "t.sqlite")
    httpd = serve(db, "127.0.0.1", 0)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    try:
        conn = connect(db)
        key = pipeline_keys.create(conn, "kubernetes/costlens-k8s", "admin")["key"]
        conn.commit()
        conn.close()

        def post(body, headers):
            c = http.client.HTTPConnection("127.0.0.1", httpd.server_address[1])
            c.request("POST", "/pipeline/kubernetes", body=body, headers={"Content-Type": "application/json", "Host": "127.0.0.1", **headers})
            r = c.getresponse()
            return r.status, json.loads(r.read() or b"{}")
        body = gzip.compress(json.dumps(report(9, extra={"window": {"start": "2026-12-24T08:00:00+00:00", "end": datetime.now(timezone.utc).isoformat()}})).encode())
        assert post(body, {"Content-Encoding": "gzip"})[0] == 401
        assert post(body, {"Content-Encoding": "gzip", "Authorization": "Bearer clk_" + "x" * 48})[0] == 401
        status, answer = post(body, {"Content-Encoding": "gzip", "Authorization": "Bearer " + key})
        assert status == 202 and answer["stored"] is True and answer["cluster"] == "costlens-k8s"
        assert list((tmp_path / "k8s" / "costlens-k8s" / "hours").glob("*.json"))
        assert post(b"not gzip", {"Content-Encoding": "gzip", "Authorization": "Bearer " + key})[0] == 400
        plain = json.dumps(report(10, extra={"window": {"start": "2026-12-24T09:00:00+00:00", "end": datetime.now(timezone.utc).isoformat()}})).encode()
        assert post(plain, {"Authorization": "Bearer " + key})[0] == 202  # the collector's default: plain JSON through the gateway
        conn = connect(db)
        other = pipeline_keys.create(conn, "kubernetes/another-cluster", "admin")["key"]
        conn.commit()
        conn.close()
        status, answer = post(plain, {"Authorization": "Bearer " + other})
        assert status == 403 and "another-cluster" in answer["error"]  # a cluster's own key reports that cluster only

        def get(path):
            c = http.client.HTTPConnection("127.0.0.1", httpd.server_address[1])
            c.request("GET", path, headers={"Host": "127.0.0.1"})
            r = c.getresponse()
            return r.status, r.getheader("Content-Type"), r.read()
        status, kind, index = get("/charts/index.yaml")
        assert status == 200 and kind.startswith("text/yaml") and b"costlens-collector" in index
        tgz = index.decode().split("/charts/")[1].split('"')[0]
        status, kind, body = get("/charts/" + tgz)
        assert status == 200 and kind == "application/gzip" and gzip.decompress(body)
        assert get("/charts/../server.py")[0] == 404 and get("/charts/other.tgz")[0] == 404
    finally:
        httpd.shutdown()
        httpd.server_close()
