"""Connecting a cluster from the Kubernetes page: the chart served by CostLens, one key per cluster, and what each cluster still lacks."""
from __future__ import annotations

import gzip
import hashlib
import io
import tarfile
from datetime import datetime, timedelta, timezone

import pytest

from costlens.store import connect
from costlens.workflow import kube_connect, pipeline_keys

NOW = datetime(2026, 12, 25, 12, tzinfo=timezone.utc)


def test_the_chart_is_packed_the_same_way_every_time_and_the_index_points_at_it():
    file, body = kube_connect.package()
    assert file.startswith("costlens-collector-") and file.endswith(".tgz")
    assert kube_connect.package.__wrapped__() == (file, body)  # deterministic, not only cached
    names = tarfile.open(fileobj=io.BytesIO(gzip.decompress(body))).getnames()
    assert "costlens-collector/Chart.yaml" in names and "costlens-collector/files/collector.py" in names
    assert all(n.startswith("costlens-collector/") and "__pycache__" not in n and not n.endswith(".pyc") for n in names)
    index = kube_connect.index("https://costlens.example.com")
    assert f"digest: {hashlib.sha256(body).hexdigest()}" in index and f'- "https://costlens.example.com/charts/{file}"' in index
    yaml = pytest.importorskip("yaml")
    entry = yaml.safe_load(index)["entries"]["costlens-collector"][0]
    assert entry["name"] == "costlens-collector" and entry["urls"] == [f"https://costlens.example.com/charts/{file}"]


def test_connecting_makes_one_key_per_cluster_and_commands_that_never_hold_the_key(tmp_path):
    conn = connect(str(tmp_path / "t.sqlite"))
    m = kube_connect.connect(conn, "shop-prod", "gcp", "https://costlens.example.com", "a@b.co")
    assert m["key"].startswith("clk_") and m["key"] not in m["install"] and "read -rsp" in m["install"]
    assert "--repo https://costlens.example.com/charts" in m["install"] and "clusterName=shop-prod" in m["install"]
    assert "--enable-cost-allocation" in m["bill_step"]["command"]
    assert kube_connect.key_cluster(pipeline_keys.verify(conn, m["key"])["name"]) == "shop-prod"
    with pytest.raises(kube_connect.ConnectError, match="already has a key"):
        kube_connect.connect(conn, "shop-prod", "gcp", "https://costlens.example.com", "a@b.co")
    for bad in ("", "bad name", "x" * 60, None):
        with pytest.raises(kube_connect.ConnectError):
            kube_connect.connect(conn, bad, "aws", "https://costlens.example.com", "a@b.co")
    assert kube_connect.key_cluster("my-repo") is None


def test_each_cluster_says_what_it_still_lacks(tmp_path):
    conn = connect(str(tmp_path / "t.sqlite"))
    kube_connect.connect(conn, "new-one", "aws", "https://c.example.com", "a@b.co")
    key = pipeline_keys.verify(conn, kube_connect.connect(conn, "shop", "aws", "https://c.example.com", "a@b.co")["key"])
    pipeline_keys.used(conn, key, "kubernetes/shop", "stored", NOW - timedelta(minutes=20))
    old = pipeline_keys.verify(conn, kube_connect.connect(conn, "quiet", "aws", "https://c.example.com", "a@b.co")["key"])
    pipeline_keys.used(conn, old, "kubernetes/quiet", "stored", NOW - timedelta(hours=5))
    summaries = [{"cluster": "shop", "nodes": [{}, {}]}, {"cluster": "quiet", "nodes": [{}]}]
    bill = {"status": "ok", "clusters": [{"name": "shop", "split": False}, {"name": "quiet", "split": True}, {"name": "billed-only", "split": True}]}
    found = {c["cluster"]: c for c in kube_connect.clusters(conn, summaries, bill, "aws", NOW)}
    assert set(found) == {"new-one", "shop", "quiet", "billed-only"}
    assert found["new-one"]["todo"][0].startswith("No collector report yet. Install") and not found["new-one"]["in_bill"]
    assert found["shop"]["reporting"] and found["shop"]["nodes"] == 2 and any("split cost allocation" in t for t in found["shop"]["todo"])
    assert not found["quiet"]["reporting"] and found["quiet"]["todo"] == ["No collector report in 3 hours: check the pod with kubectl -n costlens logs deploy/costlens-collector."]
    assert found["billed-only"]["todo"][0].startswith("No collector report yet. Connect")
    assert kube_connect.clusters(conn, [], {"status": "ok", "clusters": [{"name": "shop", "split": True}]}, "aws", NOW)[0]["cluster"] == "new-one"
    empty = {c["cluster"]: c for c in kube_connect.clusters(conn, summaries, {"status": "no_clusters", "clusters": []}, "gcp", NOW)}
    assert empty["shop"]["todo"] == ["Not in the last 30 days of the bill yet: a new cluster appears the day after it starts."]
    waits = {c["cluster"]: c for c in kube_connect.clusters(conn, summaries, {"status": "no_data"}, "gcp", NOW)}
    assert waits["shop"]["todo"] == []  # a bill that waits says nothing yet
