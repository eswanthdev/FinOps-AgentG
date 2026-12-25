"""Kubernetes collector reports: checked, kept, and rolled up into what each workload asks for and uses. Nothing in a cluster is changed.

Each collector sends one report an hour (POST /pipeline/kubernetes with a pipeline key). The report is rebuilt from the fields CostLens
knows, so nothing else a collector sends is kept, and stored as kubernetes/<cluster>/hours/<hour>.json in the CostLens state bucket
(a folder beside the database when running locally). Once an hour the jobs function rolls the last 30 days of each cluster into
kubernetes/<cluster>/summary.json: per container, the latest requests and limits, the median of the hourly p50s, the 95th percentile of
the hourly p95s, the highest use, and the restarts and out-of-memory kills. The Kubernetes page reads only the summaries.
"""
from __future__ import annotations

import json
import os
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path

PREFIX = "kubernetes/"
CLUSTER = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,99}")
NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:/-]{0,252}")
MAX_WORKLOADS, MAX_NODES, MAX_VOLUMES, MAX_CONTAINERS, MAX_LABELS = 5000, 2000, 5000, 20, 20
COMPUTE = ("fargate", "auto", "autopilot", "virtual")  # how a node is run, when it is not a plain server
KEEP_DAYS, MAX_HOURS_READ = 30, 24 * 30
MAX_BODY, MAX_EXPANDED = 4_000_000, 40_000_000


class ReportError(ValueError):
    """What to tell the collector's operator."""


def _num(value, high=10**16) -> int | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not 0 <= value <= high:
        return None
    return int(value)


def _text(value, pattern=NAME, size=253) -> str:
    text = str(value or "")[:size]
    return text if not text or pattern.fullmatch(text) else ""


def _use(value) -> dict | None:
    if not isinstance(value, dict):
        return None
    got = {k: _num(value.get(k)) for k in ("p50", "p95", "max")}
    return got if all(v is not None for v in got.values()) else None


def clean(doc) -> dict:
    """The report as CostLens keeps it: only known fields, every number checked, every name a plain name."""
    if not isinstance(doc, dict) or doc.get("version") != 1:
        raise ReportError("This is not a CostLens collector report (version 1).")
    cluster = str(doc.get("cluster") or "")
    if not CLUSTER.fullmatch(cluster):
        raise ReportError("Set clusterName to the cluster's name as the bill shows it: letters, digits, dots, dashes and underscores.")
    workloads, nodes, volumes = doc.get("workloads") or [], doc.get("nodes") or [], doc.get("volumes") or []
    if not all(isinstance(x, list) for x in (workloads, nodes, volumes)) or len(workloads) > MAX_WORKLOADS or len(nodes) > MAX_NODES or len(volumes) > MAX_VOLUMES:
        raise ReportError("The report has more workloads, nodes or volumes than CostLens takes in one report.")
    window = doc.get("window") or {}
    try:
        end = datetime.fromisoformat(str(window.get("end")))
        start = datetime.fromisoformat(str(window.get("start")))
    except ValueError as exc:
        raise ReportError("The report has no time window.") from exc
    out_workloads = []
    for w in workloads:
        if not isinstance(w, dict):
            continue
        scaler = w.get("autoscaler") if isinstance(w.get("autoscaler"), dict) else None
        containers = [c for c in (w.get("containers") or [])[:MAX_CONTAINERS] if isinstance(c, dict)]
        labels = w.get("labels") if isinstance(w.get("labels"), dict) else {}
        out_workloads.append({
            "namespace": _text(w.get("namespace")), "kind": _text(w.get("kind"), size=40), "name": _text(w.get("name")),
            "pods": _num(w.get("pods"), 100_000) or 0, "nodes": _num(w.get("nodes"), 100_000) or 0,
            "labels": {_text(k, size=63): _text(v, re.compile(r"[A-Za-z0-9 ._:/@-]{0,63}"), 63) for k, v in list(labels.items())[:MAX_LABELS] if _text(k, size=63)},
            "autoscaler": {"min": _num(scaler.get("min"), 100_000), "max": _num(scaler.get("max"), 100_000),
                           "metrics": [_text(m, size=40) for m in (scaler.get("metrics") or [])[:10] if isinstance(m, str)]} if scaler else None,
            "containers": [{"name": _text(c.get("name"), size=63), "cpu_request_m": _num(c.get("cpu_request_m")), "cpu_limit_m": _num(c.get("cpu_limit_m")),
                            "memory_request": _num(c.get("memory_request")), "memory_limit": _num(c.get("memory_limit")),
                            "restarts": _num(c.get("restarts"), 10**9) or 0, "oom_kills": _num(c.get("oom_kills"), 10**9) or 0,
                            "samples": _num(c.get("samples"), 10**6) or 0, "cpu_used_m": _use(c.get("cpu_used_m")), "memory_used": _use(c.get("memory_used"))}
                           for c in containers]})
    out_nodes = [{"name": _text(n.get("name")), "provider": _text(n.get("provider"), size=20), "instance_type": _text(n.get("instance_type"), size=60),
                  "instance_id": _text(n.get("instance_id"), size=100), "compute": n.get("compute") if n.get("compute") in COMPUTE else "",
                  "cpu_requested_m": _num(n.get("cpu_requested_m")), "memory_requested": _num(n.get("memory_requested")), "pods": _num(n.get("pods"), 100_000),
                  "zone": _text(n.get("zone"), size=60), "region": _text(n.get("region"), size=60), "pool": _text(n.get("pool"), size=100),
                  "spot": n.get("spot") is True, "arch": _text(n.get("arch"), size=20), "gpus": _num(n.get("gpus"), 1000) or 0,
                  **{k: _num(n.get(k)) for k in ("cpu_capacity_m", "memory_capacity", "cpu_allocatable_m", "memory_allocatable")},
                  "cpu_used_m": _use(n.get("cpu_used_m")), "memory_used": _use(n.get("memory_used"))} for n in nodes if isinstance(n, dict)]
    out_volumes = [{"namespace": _text(v.get("namespace")), "claim": _text(v.get("claim")), "storage_class": _text(v.get("storage_class"), size=100),
                    "size": _num(v.get("size")), "phase": _text(v.get("phase"), size=20), "in_use": v.get("in_use") is True} for v in volumes if isinstance(v, dict)]
    return {"version": 1, "cluster": cluster, "provider": _text(doc.get("provider"), size=20), "region": _text(doc.get("region"), size=60),
            "window": {"start": start.isoformat(), "end": end.isoformat()}, "nodes": out_nodes, "workloads": out_workloads, "volumes": out_volumes,
            "notes": [str(n)[:300] for n in (doc.get("notes") or [])[:10] if isinstance(n, str)]}


class Storage:
    """Where the reports are kept: the state bucket in the cloud, a folder when running locally."""

    def __init__(self, bucket: str | None = None, folder: Path | None = None, s3=None):
        self.bucket, self.folder, self._s3 = bucket, folder, s3

    @classmethod
    def default(cls, db_path: str | None = None) -> "Storage":
        uri = os.environ.get("COSTLENS_STATE_URI", "").strip()
        if uri.startswith("s3://"):
            return cls(bucket=uri[5:].split("/", 1)[0])
        return cls(folder=Path(os.environ.get("COSTLENS_KUBE_DIR") or (Path(db_path).resolve().parent if db_path else Path(".")) / "kubernetes"))

    def s3(self):
        if self._s3 is None:
            import boto3
            self._s3 = boto3.client("s3")
        return self._s3

    def put(self, key: str, doc: dict) -> None:
        body = json.dumps(doc, separators=(",", ":"), sort_keys=True).encode()
        if self.bucket:
            extra = {"ExpectedBucketOwner": os.environ["COSTLENS_ACCOUNT"]} if os.environ.get("COSTLENS_ACCOUNT") else {}
            self.s3().put_object(Bucket=self.bucket, Key=PREFIX + key, Body=body, ContentType="application/json", ServerSideEncryption="AES256", **extra)
        else:
            path = self.folder / key
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(body)

    def get(self, key: str) -> dict | None:
        try:
            if self.bucket:
                extra = {"ExpectedBucketOwner": os.environ["COSTLENS_ACCOUNT"]} if os.environ.get("COSTLENS_ACCOUNT") else {}
                return json.loads(self.s3().get_object(Bucket=self.bucket, Key=PREFIX + key, **extra)["Body"].read())
            return json.loads((self.folder / key).read_bytes())
        except Exception:  # noqa: BLE001 - not there
            return None

    def keys(self, prefix: str) -> list[str]:
        if self.bucket:
            out = []
            for page in self.s3().get_paginator("list_objects_v2").paginate(Bucket=self.bucket, Prefix=PREFIX + prefix):
                out += [o["Key"][len(PREFIX):] for o in page.get("Contents") or []]
            return sorted(out)
        base = self.folder / prefix
        return sorted(str(p.relative_to(self.folder)) for p in base.rglob("*.json")) if base.exists() else []

    def clusters(self) -> list[str]:
        if self.bucket:
            out = []
            for page in self.s3().get_paginator("list_objects_v2").paginate(Bucket=self.bucket, Prefix=PREFIX, Delimiter="/"):
                out += [p["Prefix"][len(PREFIX):].rstrip("/") for p in page.get("CommonPrefixes") or []]
            return sorted(c for c in out if CLUSTER.fullmatch(c))
        return sorted(p.name for p in self.folder.iterdir() if p.is_dir() and CLUSTER.fullmatch(p.name)) if self.folder.exists() else []


def store(storage: Storage, doc, now: datetime | None = None) -> dict:
    """Check one report and keep it under its hour. A second report for the same hour replaces the first."""
    kept = clean(doc)
    hour = datetime.fromisoformat(kept["window"]["end"]).astimezone(timezone.utc).strftime("%Y-%m-%dT%H")
    moment = (now or datetime.now(timezone.utc))
    if hour > (moment + timedelta(hours=1)).strftime("%Y-%m-%dT%H"):
        raise ReportError("The report's time is in the future. Check the cluster's clock.")
    storage.put(f"{kept['cluster']}/hours/{hour}.json", kept)
    return {"cluster": kept["cluster"], "hour": hour, "workloads": len(kept["workloads"]), "nodes": len(kept["nodes"])}


def _pct(values: list[int], p: int) -> int | None:
    if not values:
        return None
    ordered = sorted(values)
    return ordered[max(0, min(len(ordered) - 1, -(-len(ordered) * p // 100) - 1))]


def rollup(storage: Storage, cluster: str, now: datetime | None = None) -> dict:
    """The last 30 days of one cluster, per container: what it asks for and what it used."""
    moment = now or datetime.now(timezone.utc)
    since = (moment - timedelta(days=KEEP_DAYS)).strftime("%Y-%m-%dT%H")
    hours = [k for k in storage.keys(f"{cluster}/hours/") if k.rsplit("/", 1)[-1][:-5] >= since][-MAX_HOURS_READ:]
    boxes: dict = {}
    latest_nodes, latest_volumes, notes, provider, region = [], [], [], "", ""
    floor: dict = {}  # on-demand server nodes of each type in every hour: the fewest seen is what a commitment could cover
    node_hours = 0
    for key in hours:
        doc = storage.get(key)
        if not doc:
            continue
        provider, region = doc.get("provider") or provider, doc.get("region") or region
        latest_nodes, latest_volumes, notes = doc.get("nodes") or [], doc.get("volumes") or [], doc.get("notes") or []
        if latest_nodes:
            node_hours += 1
            seen: dict = {}
            for n in latest_nodes:
                if not n.get("spot") and n.get("compute") not in ("fargate", "autopilot", "virtual") and n.get("instance_type"):
                    seen[n["instance_type"]] = seen.get(n["instance_type"], 0) + 1
            floor = dict(seen) if node_hours == 1 else {t: min(floor.get(t, 0), seen.get(t, 0)) for t in set(floor) | set(seen)}
        for w in doc.get("workloads") or []:
            for c in w.get("containers") or []:
                b = boxes.setdefault((w["namespace"], w["kind"], w["name"], c["name"]), {"hours": 0, "cpu50": [], "cpu95": [], "cpumax": 0, "mem50": [], "mem95": [], "memmax": 0,
                                                                                       "restarts": 0, "oom_kills": 0, "samples": 0, "pods": []})
                b.update(namespace=w["namespace"], kind=w["kind"], workload=w["name"], container=c["name"], labels=w.get("labels") or {}, autoscaler=w.get("autoscaler"),
                         cpu_request_m=c.get("cpu_request_m"), cpu_limit_m=c.get("cpu_limit_m"), memory_request=c.get("memory_request"), memory_limit=c.get("memory_limit"),
                         last_seen=doc["window"]["end"])
                b["hours"] += 1
                b["pods"].append(w.get("pods") or 0)
                b["restarts"] = max(b["restarts"], c.get("restarts") or 0)  # restart counts only grow while a pod lives
                b["oom_kills"] += c.get("oom_kills") or 0
                b["samples"] += c.get("samples") or 0
                for use, short in (("cpu_used_m", "cpu"), ("memory_used", "mem")):
                    if c.get(use):
                        b[short + "50"].append(c[use]["p50"])
                        b[short + "95"].append(c[use]["p95"])
                        b[short + "max"] = max(b[short + "max"], c[use]["max"])
    containers = []
    for b in boxes.values():
        measured = bool(b["cpu95"])
        containers.append({k: b[k] for k in ("namespace", "kind", "workload", "container", "labels", "autoscaler", "cpu_request_m", "cpu_limit_m",
                                              "memory_request", "memory_limit", "hours", "restarts", "oom_kills", "samples", "last_seen")}
                          | {"pods": round(sum(b["pods"]) / len(b["pods"]), 2) if b["pods"] else 0, "measured_hours": len(b["cpu95"]),
                             "pods_min": min(b["pods"]) if b["pods"] else 0, "pods_max": max(b["pods"]) if b["pods"] else 0,
                             "cpu_used_m": {"p50": _pct(b["cpu50"], 50), "p95": _pct(b["cpu95"], 95), "max": b["cpumax"]} if measured else None,
                             "memory_used": {"p50": _pct(b["mem50"], 50), "p95": _pct(b["mem95"], 95), "max": b["memmax"]} if b["mem95"] else None})
    summary = {"version": 1, "cluster": cluster, "provider": provider, "region": region, "made_at": moment.isoformat(timespec="seconds"),
               "first_hour": hours[0].rsplit("/", 1)[-1][:-5] if hours else None, "last_hour": hours[-1].rsplit("/", 1)[-1][:-5] if hours else None,
               "hours": len(hours), "containers": containers, "nodes": latest_nodes, "volumes": latest_volumes, "notes": notes,
               "node_hours": node_hours, "node_floor": {t: n for t, n in sorted(floor.items()) if n}}
    storage.put(f"{cluster}/summary.json", summary)
    return {"cluster": cluster, "hours": len(hours), "containers": len(containers)}


def rollup_all(storage: Storage, now: datetime | None = None) -> dict:
    return {"clusters": [rollup(storage, c, now) for c in storage.clusters()]}


def summaries(storage: Storage) -> list[dict]:
    return [s for s in (storage.get(f"{c}/summary.json") for c in storage.clusters()) if s]
