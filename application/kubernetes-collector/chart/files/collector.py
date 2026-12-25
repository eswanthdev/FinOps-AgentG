"""CostLens Kubernetes collector: reads a cluster and sends an hourly usage summary to CostLens. Read only, outbound only.

It runs as one small pod with a service account that may only get and list. Every minute it reads the CPU and memory each pod is
using (metrics.k8s.io, from metrics-server). Every hour it reads the workloads, their requests, limits and autoscalers, the nodes and
the volumes, and sends one summary: per container, the requests, limits and the p50, p95 and highest use of that hour. Pod names, the
contents of pods, environment variables, secrets, config maps, annotations and logs are never read or sent. Only the label keys named
in COSTLENS_LABELS are sent. Python standard library only, so the script can be read in full before it is installed.

Settings (environment): COSTLENS_URL (https://<your CostLens>/pipeline/kubernetes), COSTLENS_KEY (a CostLens pipeline key),
COSTLENS_CLUSTER (the cluster's name, as the bill knows it), COSTLENS_SAMPLE_SECONDS (60), COSTLENS_REPORT_SECONDS (3600),
COSTLENS_LABELS (app,team,owner,env,environment,cost-center,app.kubernetes.io/name,app.kubernetes.io/part-of),
COSTLENS_GZIP (1 to gzip the report; off by default, because a gateway in front of CostLens may not pass binary bodies).
"""
from __future__ import annotations

import gzip
import json
import os
import re
import ssl
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone

VERSION = 1
API = "https://kubernetes.default.svc"
ACCOUNT = "/var/run/secrets/kubernetes.io/serviceaccount"
MAX_SAMPLES = 120  # per container per report: one an hour at a minute apart, with room
LABELS = ("app", "team", "owner", "env", "environment", "cost-center", "app.kubernetes.io/name", "app.kubernetes.io/part-of")
_SUFFIX = {"n": 1e-9, "u": 1e-6, "m": 1e-3, "": 1, "k": 1e3, "K": 1e3, "M": 1e6, "G": 1e9, "T": 1e12, "P": 1e15, "E": 1e18,
           "Ki": 2**10, "Mi": 2**20, "Gi": 2**30, "Ti": 2**40, "Pi": 2**50, "Ei": 2**60}
_QUANTITY = re.compile(r"^([+-]?[0-9.]+(?:[eE][+-]?[0-9]+)?)(n|u|m|k|K|M|G|T|P|E|Ki|Mi|Gi|Ti|Pi|Ei)?$")


def quantity(text) -> float | None:
    """A Kubernetes quantity as a number of units: '250m' CPU is 0.25 cores, '128Mi' memory is 134217728 bytes."""
    if text in (None, ""):
        return None
    found = _QUANTITY.match(str(text).strip())
    return float(found[1]) * _SUFFIX[found[2] or ""] if found else None


def millicores(text) -> int | None:
    value = quantity(text)
    return None if value is None else round(value * 1000)


def nbytes(text) -> int | None:
    value = quantity(text)
    return None if value is None else round(value)


def percentiles(values: list[float]) -> dict | None:
    """p50, p95 and the highest value, nearest-rank."""
    if not values:
        return None
    ordered = sorted(values)
    rank = lambda p: ordered[max(0, min(len(ordered) - 1, -(-len(ordered) * p // 100) - 1))]  # noqa: E731
    return {"p50": round(rank(50)), "p95": round(rank(95)), "max": round(ordered[-1])}


def owner(pod: dict, replicasets: dict) -> tuple[str, str]:
    """The workload that runs a pod: a ReplicaSet's Deployment, a Job's CronJob, or the controller itself, or the pod alone."""
    refs = [r for r in (pod.get("metadata") or {}).get("ownerReferences") or [] if r.get("controller")]
    if not refs:
        return "Pod", (pod.get("metadata") or {}).get("name", "")
    kind, name = refs[0].get("kind", ""), refs[0].get("name", "")
    namespace = (pod.get("metadata") or {}).get("namespace", "")
    if kind == "ReplicaSet":
        parent = replicasets.get((namespace, name))
        return ("Deployment", parent) if parent else ("ReplicaSet", name)
    if kind == "Job":
        found = re.match(r"^(.*)-\d{8,}$", name)  # a CronJob's jobs are its name and a time
        return ("CronJob", found[1]) if found else ("Job", name)
    return kind, name


def _labels(metadata: dict, keep: tuple) -> dict:
    labels = metadata.get("labels") or {}
    return {k: str(labels[k])[:63] for k in keep if k in labels}


def _instance(provider_id: str) -> str:
    """What the bill calls the machine under a node: the EC2 instance id, the Compute Engine instance name, or the Azure scale set."""
    if not provider_id:
        return ""
    low = provider_id.lower()
    if "/virtualmachinescalesets/" in low:
        return low.split("/virtualmachinescalesets/", 1)[1].split("/", 1)[0][:100]
    return provider_id.rstrip("/").rsplit("/", 1)[-1][:100]


def _node_facts(node: dict) -> dict:
    meta, status = node.get("metadata") or {}, node.get("status") or {}
    labels = meta.get("labels") or {}
    provider = (node.get("spec") or {}).get("providerID", "")
    spot = (labels.get("eks.amazonaws.com/capacityType") == "SPOT" or labels.get("karpenter.sh/capacity-type") == "spot"
            or labels.get("cloud.google.com/gke-spot") == "true" or labels.get("cloud.google.com/gke-preemptible") == "true"
            or labels.get("kubernetes.azure.com/scalesetpriority") == "spot")
    # serverless capacity is billed per pod, not per node: EKS Fargate, GKE Autopilot (its nodes are named gk3-), AKS virtual nodes.
    # EKS Auto Mode nodes are EC2 instances AWS manages: still servers, billed per node.
    name = meta.get("name", "")
    compute = labels.get("eks.amazonaws.com/compute-type", "")
    compute = ("fargate" if compute == "fargate" or name.startswith("fargate-") else "auto" if compute == "auto"
               else "autopilot" if name.startswith("gk3-") else "virtual" if labels.get("type") == "virtual-kubelet" else "")
    return {"name": name, "provider": provider.split(":", 1)[0] if provider else "", "instance_id": _instance(provider), "compute": compute,
            "instance_type": labels.get("node.kubernetes.io/instance-type") or labels.get("beta.kubernetes.io/instance-type") or "",
            "zone": labels.get("topology.kubernetes.io/zone", ""), "region": labels.get("topology.kubernetes.io/region", ""),
            "pool": labels.get("eks.amazonaws.com/nodegroup") or labels.get("karpenter.sh/nodepool") or labels.get("cloud.google.com/gke-nodepool")
            or labels.get("kubernetes.azure.com/agentpool") or labels.get("agentpool") or "",
            "spot": bool(spot), "arch": labels.get("kubernetes.io/arch", ""),
            "cpu_capacity_m": millicores((status.get("capacity") or {}).get("cpu")), "memory_capacity": nbytes((status.get("capacity") or {}).get("memory")),
            "cpu_allocatable_m": millicores((status.get("allocatable") or {}).get("cpu")), "memory_allocatable": nbytes((status.get("allocatable") or {}).get("memory")),
            "gpus": int(quantity((status.get("allocatable") or {}).get("nvidia.com/gpu")) or 0)}


class Collector:
    """The state between reports: one minute's samples at a time. get(path) returns the parsed JSON of one API path."""

    def __init__(self, get, cluster: str, labels: tuple = LABELS, clock=time.time):
        self.get, self.cluster, self.labels, self.clock = get, cluster, labels, clock
        self.samples: dict = {}  # (namespace, pod, container) -> [(cpu millicores, memory bytes)]
        self.node_samples: dict = {}  # node -> [(cpu millicores, memory bytes)]
        self.started = clock()
        self.notes: list[str] = []

    def sample(self) -> None:
        """One reading of what every container and node uses now. A cluster without metrics-server still reports its requests."""
        try:
            pods = self.get("/apis/metrics.k8s.io/v1beta1/pods")
            nodes = self.get("/apis/metrics.k8s.io/v1beta1/nodes")
        except Exception as exc:  # noqa: BLE001 - kept as a note in the next report
            note = f"metrics.k8s.io could not be read ({type(exc).__name__}): usage is not measured. Install metrics-server."
            if note not in self.notes:
                self.notes.append(note)
            return
        for item in pods.get("items") or []:
            meta = item.get("metadata") or {}
            for c in item.get("containers") or []:
                usage = c.get("usage") or {}
                key = (meta.get("namespace", ""), meta.get("name", ""), c.get("name", ""))
                found = self.samples.setdefault(key, [])
                if len(found) < MAX_SAMPLES:
                    found.append((millicores(usage.get("cpu")) or 0, nbytes(usage.get("memory")) or 0))
        for item in nodes.get("items") or []:
            usage = item.get("usage") or {}
            found = self.node_samples.setdefault((item.get("metadata") or {}).get("name", ""), [])
            if len(found) < MAX_SAMPLES:
                found.append((millicores(usage.get("cpu")) or 0, nbytes(usage.get("memory")) or 0))

    def report(self) -> dict:
        """The hour's summary, and a fresh start for the next one."""
        now = self.clock()
        pods = self.get("/api/v1/pods").get("items") or []
        replicasets = {((r.get("metadata") or {}).get("namespace", ""), (r.get("metadata") or {}).get("name", "")):
                       next((o.get("name") for o in (r.get("metadata") or {}).get("ownerReferences") or [] if o.get("kind") == "Deployment"), None)
                       for r in self.get("/apis/apps/v1/replicasets").get("items") or []}
        nodes = [_node_facts(n) for n in self.get("/api/v1/nodes").get("items") or []]
        try:
            hpas = self.get("/apis/autoscaling/v2/horizontalpodautoscalers").get("items") or []
        except Exception:  # noqa: BLE001 - an old cluster: no autoscalers are reported
            hpas = []
        try:
            claims = self.get("/api/v1/persistentvolumeclaims").get("items") or []
        except Exception:  # noqa: BLE001
            claims = []
        workloads: dict = {}
        used_claims = set()
        on_node: dict = {}  # node -> [cpu requested, memory requested, pods]
        for pod in pods:
            meta, spec, status = pod.get("metadata") or {}, pod.get("spec") or {}, pod.get("status") or {}
            if status.get("phase") in ("Succeeded", "Failed"):
                continue
            namespace = meta.get("namespace", "")
            kind, name = owner(pod, replicasets)
            w = workloads.setdefault((namespace, kind, name), {"namespace": namespace, "kind": kind, "name": name, "pods": 0, "nodes": set(),
                                                               "labels": _labels(meta, self.labels), "containers": {}})
            w["pods"] += 1
            if spec.get("nodeName"):
                w["nodes"].add(spec["nodeName"])
                here = on_node.setdefault(spec["nodeName"], [0, 0, 0])
                here[2] += 1
                for c in spec.get("containers") or []:
                    req = (c.get("resources") or {}).get("requests") or {}
                    here[0] += millicores(req.get("cpu")) or 0
                    here[1] += nbytes(req.get("memory")) or 0
            states = {s.get("name"): s for s in status.get("containerStatuses") or []}
            for volume in spec.get("volumes") or []:
                if volume.get("persistentVolumeClaim"):
                    used_claims.add((namespace, volume["persistentVolumeClaim"].get("claimName")))
            for c in spec.get("containers") or []:
                res = c.get("resources") or {}
                req, lim = res.get("requests") or {}, res.get("limits") or {}
                box = w["containers"].setdefault(c.get("name", ""), {"name": c.get("name", ""), "cpu_request_m": millicores(req.get("cpu")),
                                                                    "cpu_limit_m": millicores(lim.get("cpu")), "memory_request": nbytes(req.get("memory")),
                                                                    "memory_limit": nbytes(lim.get("memory")), "cpu": [], "memory": [], "restarts": 0, "oom_kills": 0})
                state = states.get(c.get("name")) or {}
                box["restarts"] += int(state.get("restartCount") or 0)
                if ((state.get("lastState") or {}).get("terminated") or {}).get("reason") == "OOMKilled":
                    box["oom_kills"] += 1
                for cpu, memory in self.samples.get((namespace, meta.get("name", ""), c.get("name", "")), []):
                    box["cpu"].append(cpu)
                    box["memory"].append(memory)
        scalers = {}
        for h in hpas:
            spec = h.get("spec") or {}
            target = spec.get("scaleTargetRef") or {}
            scalers[((h.get("metadata") or {}).get("namespace", ""), target.get("kind", ""), target.get("name", ""))] = {
                "min": spec.get("minReplicas", 1), "max": spec.get("maxReplicas"),
                "metrics": sorted({(m.get("resource") or {}).get("name") or m.get("type", "").lower() for m in spec.get("metrics") or []})}
        out = []
        for key, w in sorted(workloads.items()):
            containers = []
            for box in w["containers"].values():
                containers.append({k: box[k] for k in ("name", "cpu_request_m", "cpu_limit_m", "memory_request", "memory_limit", "restarts", "oom_kills")}
                                  | {"samples": len(box["cpu"]), "cpu_used_m": percentiles(box["cpu"]), "memory_used": percentiles(box["memory"])})
            out.append({"namespace": w["namespace"], "kind": w["kind"], "name": w["name"], "pods": w["pods"], "nodes": len(w["nodes"]),
                        "labels": w["labels"], "autoscaler": scalers.get(key), "containers": containers})
        for n in nodes:
            n["cpu_requested_m"], n["memory_requested"], n["pods"] = on_node.get(n["name"], [0, 0, 0])
            got = self.node_samples.get(n["name"], [])
            n["cpu_used_m"] = percentiles([c for c, _ in got])
            n["memory_used"] = percentiles([m for _, m in got])
        volumes = [{"namespace": (c.get("metadata") or {}).get("namespace", ""), "claim": (c.get("metadata") or {}).get("name", ""),
                    "storage_class": (c.get("spec") or {}).get("storageClassName") or "", "size": nbytes(((c.get("status") or {}).get("capacity") or {}).get("storage")),
                    "phase": (c.get("status") or {}).get("phase", ""),
                    "in_use": ((c.get("metadata") or {}).get("namespace", ""), (c.get("metadata") or {}).get("name", "")) in used_claims} for c in claims]
        doc = {"version": VERSION, "cluster": self.cluster, "provider": next((n["provider"] for n in nodes if n["provider"]), ""),
               "region": next((n["region"] for n in nodes if n["region"]), ""),
               "window": {"start": _iso(self.started), "end": _iso(now)}, "nodes": nodes, "workloads": out, "volumes": volumes, "notes": list(self.notes)}
        self.samples, self.node_samples, self.started, self.notes = {}, {}, now, []
        return doc


def _iso(seconds: float) -> str:
    return datetime.fromtimestamp(seconds, timezone.utc).isoformat(timespec="seconds")


def in_cluster_get():
    """GET one path of the cluster's API with the pod's own service account token, checked against the cluster's certificate."""
    context = ssl.create_default_context(cafile=f"{ACCOUNT}/ca.crt")

    def get(path: str) -> dict:
        with open(f"{ACCOUNT}/token", encoding="utf-8") as f:  # read each time: the token is rotated
            token = f.read().strip()
        request = urllib.request.Request(API + path, headers={"Authorization": "Bearer " + token, "Accept": "application/json"})
        with urllib.request.urlopen(request, timeout=30, context=context) as response:  # noqa: S310 - the cluster's own API
            return json.loads(response.read())
    return get


def send(url: str, key: str, doc: dict, opener=urllib.request.urlopen, compress: bool = False) -> tuple[int, str]:
    """POST the report: plain JSON, or gzipped when compress is set (only where the route in front of CostLens passes binary bodies).
    The answer is a status code and, on an error, CostLens's reason, which is only printed."""
    if not url.startswith("https://"):
        raise ValueError("COSTLENS_URL must start with https://")
    body = json.dumps(doc, separators=(",", ":")).encode()
    headers = {"Authorization": "Bearer " + key, "Content-Type": "application/json", "User-Agent": f"costlens-collector/{VERSION}"}
    if compress:
        body, headers["Content-Encoding"] = gzip.compress(body), "gzip"
    request = urllib.request.Request(url, data=body, method="POST", headers=headers)
    try:
        with opener(request, timeout=60) as response:  # noqa: S310
            return response.status, ""
    except urllib.error.HTTPError as exc:
        try:
            reason = str(json.loads(exc.read(2000)).get("error", ""))[:200]
        except Exception:  # noqa: BLE001
            reason = ""
        return exc.code, reason


def main() -> None:
    url, key, cluster = os.environ["COSTLENS_URL"], os.environ["COSTLENS_KEY"], os.environ["COSTLENS_CLUSTER"]
    every = max(15, int(os.environ.get("COSTLENS_SAMPLE_SECONDS", "60")))
    report_every = max(300, int(os.environ.get("COSTLENS_REPORT_SECONDS", "3600")))
    labels = tuple(k.strip() for k in os.environ.get("COSTLENS_LABELS", ",".join(LABELS)).split(",") if k.strip())[:20]
    collector = Collector(in_cluster_get(), cluster, labels)
    print(f"costlens-collector {VERSION}: cluster {cluster}, a sample every {every}s, a report every {report_every}s", flush=True)
    next_report = time.time() + report_every
    while True:
        collector.sample()
        if time.time() >= next_report:
            try:
                status, reason = send(url, key, collector.report(), compress=os.environ.get("COSTLENS_GZIP") == "1")
                print(f"report sent: {status}" + (f" ({reason})" if reason else ""), flush=True)
            except Exception as exc:  # noqa: BLE001 - the next hour tries again; nothing is kept but counts
                print(f"report not sent: {type(exc).__name__}", file=sys.stderr, flush=True)
            next_report += report_every
        time.sleep(every)


if __name__ == "__main__":
    main()
