"""Connecting a Kubernetes cluster from the Kubernetes page: one key per cluster, the commands to install the collector, the chart served
by CostLens itself, and what each cluster still lacks.

A key made here is named "kubernetes/<cluster>" and may only report that cluster (server._kubernetes_report). Its secret is shown once.
The commands read the key from the terminal, so it is never typed into a command line or kept in shell history.

The chart is the one in application/kubernetes-collector/chart, packed the way `helm package` packs it and served at /charts/ with an
index, so a customer installs with `helm --repo https://<CostLens>/charts` and never clones this repository. It holds no secret.
"""
from __future__ import annotations

import gzip
import hashlib
import io
import re
import tarfile
from datetime import datetime, timedelta, timezone
from functools import lru_cache
from pathlib import Path

from . import kube_reports, pipeline_keys

CHART_DIR = Path(__file__).resolve().parents[2] / "kubernetes-collector" / "chart"
NAME = "costlens-collector"
KEY_PREFIX = "kubernetes/"
MAX_CLUSTER = 60 - len(KEY_PREFIX)  # a key name is at most 60 characters
QUIET_HOURS = 3                     # no report for this long: the collector has stopped
CREATED = "2026-12-25T00:00:00Z"    # fixed, so the index does not change from one start to the next
SKIP = re.compile(r"(^|/)(__pycache__|\.)|\.pyc$")


class ConnectError(ValueError):
    """What to tell the person connecting a cluster."""


def cluster_name(value) -> str:
    name = value.strip() if isinstance(value, str) else ""
    if not kube_reports.CLUSTER.fullmatch(name) or len(name) > MAX_CLUSTER:
        raise ConnectError(f"Give the cluster's name as the cloud shows it: up to {MAX_CLUSTER} letters, digits, dots, dashes or underscores.")
    return name


def key_cluster(key_name: str) -> str | None:
    """The one cluster a key made on the Kubernetes page may report; None for any other key."""
    return key_name[len(KEY_PREFIX):] if isinstance(key_name, str) and key_name.startswith(KEY_PREFIX) else None


# ------------------------------------------------------------------ the chart
def _version(chart: Path = CHART_DIR) -> str:
    for line in (chart / "Chart.yaml").read_text().splitlines():
        if line.startswith("version:"):
            return line.split(":", 1)[1].strip().strip('"')
    raise RuntimeError("Chart.yaml has no version")


@lru_cache(maxsize=2)
def package(chart: Path = CHART_DIR) -> tuple[str, bytes]:
    """(file name, .tgz) of the chart, the same bytes every time for the same files."""
    version = _version(chart)
    raw = io.BytesIO()
    with tarfile.open(fileobj=raw, mode="w", format=tarfile.PAX_FORMAT) as tar:
        for path in sorted(p for p in chart.rglob("*") if p.is_file()):
            rel = path.relative_to(chart).as_posix()
            if SKIP.search(rel):
                continue
            data = path.read_bytes()
            info = tarfile.TarInfo(f"{NAME}/{rel}")
            info.size, info.mode, info.mtime, info.uid, info.gid, info.uname, info.gname = len(data), 0o644, 0, 0, 0, "", ""
            tar.addfile(info, io.BytesIO(data))
    out = io.BytesIO()
    with gzip.GzipFile(fileobj=out, mode="wb", mtime=0) as gz:
        gz.write(raw.getvalue())
    return f"{NAME}-{version}.tgz", out.getvalue()


def index(base: str, chart: Path = CHART_DIR) -> str:
    """The chart repository's index.yaml, pointing at the package on this site."""
    file, body = package(chart)
    meta = {}
    for line in (chart / "Chart.yaml").read_text().splitlines():
        if ":" in line and not line.startswith(" "):
            k, v = line.split(":", 1)
            meta[k.strip()] = v.strip().strip('"')
    q = lambda v: '"' + str(v).replace("\\", "\\\\").replace('"', '\\"') + '"'
    return "\n".join([
        "apiVersion: v1",
        "entries:",
        f"  {NAME}:",
        f"  - apiVersion: {meta.get('apiVersion', 'v2')}",
        f"    appVersion: {q(meta.get('appVersion', '1'))}",
        f"    created: {q(CREATED)}",
        f"    description: {q(meta.get('description', ''))}",
        f"    digest: {hashlib.sha256(body).hexdigest()}",
        f"    name: {NAME}",
        f"    type: {meta.get('type', 'application')}",
        "    urls:",
        f"    - {q(base.rstrip('/') + '/charts/' + file)}",
        f"    version: {q(meta.get('version'))}",
        f"generated: {q(CREATED)}",
        "",
    ])


# ------------------------------------------------------------------ connecting one cluster
def connect(conn, cluster, cloud: str, base: str, user: str) -> dict:
    """A new key for one cluster, and the commands that install the collector with it. The key is returned this once."""
    name = cluster_name(cluster)
    taken = [k for k in pipeline_keys.listing(conn) if k["name"] == KEY_PREFIX + name and not k["revoked_at"]]
    if taken:
        raise ConnectError(f"{name} already has a key ({'…' + taken[0]['hint']}). Revoke it on this page first to make a new one.")
    try:
        made = pipeline_keys.create(conn, KEY_PREFIX + name, user)
    except pipeline_keys.KeyError_ as exc:
        raise ConnectError(str(exc)) from exc
    return {"cluster": name, "key": made["key"], "hint": made["hint"], **steps(name, cloud, base)}


def steps(cluster: str, cloud: str, base: str) -> dict:
    """What to run, in order: the bill side for this cloud, then the collector."""
    site = base.rstrip("/")
    bill = {
        "aws": ("Turn on EKS split cost allocation data, once per payer account",
                "In the AWS console of the payer account: Billing and Cost Management, Cost Management preferences, Split cost allocation data: tick "
                "Amazon Elastic Kubernetes Service and save. Costs per pod appear in the bill about a day later.", None),
        "gcp": ("Turn on GKE cost allocation for this cluster",
                "Google adds namespace and workload labels to the detailed billing export within three days, from that day on.",
                f"gcloud container clusters update {cluster} --location <zone or region> --enable-cost-allocation"),
        "azure": ("Nothing to turn on in the bill",
                  "The Azure cost export already names the cluster and its node pools. Namespaces come from the collector.", None),
    }[cloud if cloud in ("aws", "gcp", "azure") else "aws"]
    install = "\n".join([
        "kubectl create namespace costlens --dry-run=client -o yaml | kubectl apply -f -",
        "read -rsp 'CostLens key: ' COSTLENS_KEY && echo",
        "kubectl -n costlens create secret generic costlens-collector-key --from-literal=key=\"$COSTLENS_KEY\" --dry-run=client -o yaml | kubectl apply -f -",
        "unset COSTLENS_KEY",
        f"helm upgrade --install {NAME} {NAME} --repo {site}/charts -n costlens \\",
        f"  --set clusterName={cluster} --set costlens.url={site}/pipeline/kubernetes --set costlens.existingSecret=costlens-collector-key",
    ])
    return {"bill_step": {"title": bill[0], "text": bill[1], "command": bill[2]},
            "install": install, "check": "kubectl -n costlens logs deploy/costlens-collector --tail=5",
            "needs": ["metrics-server in the cluster (an EKS add-on; built into GKE and AKS)",
                      f"outbound HTTPS from the cluster to {site.split('://')[-1]}",
                      "kubectl and Helm 3 on the computer that runs the commands, signed in to the cluster"]}


# ------------------------------------------------------------------ what each cluster still lacks
def clusters(conn, summaries: list[dict], bill: dict | None, cloud: str, now: datetime | None = None) -> list[dict]:
    """Every cluster this cloud knows of (from the bill, the collector or a key made on this page), and what each still lacks."""
    now = now or datetime.now(timezone.utc)
    keys = {key_cluster(k["name"]): k for k in pipeline_keys.listing(conn) if key_cluster(k["name"]) and not k["revoked_at"]}
    last = {r[0][len(KEY_PREFIX):]: r[1] for r in conn.execute(
        "SELECT repository, max(used_at) FROM pipeline_key_uses WHERE repository LIKE 'kubernetes/%' AND result = 'stored' GROUP BY repository")}
    readable = (bill or {}).get("status") in ("ok", "no_clusters")  # the bill was read: a cluster missing from it is missing
    billed = {c["name"]: c for c in ((bill or {}).get("clusters") or [])} if readable else {}
    measured = {s["cluster"]: s for s in summaries}
    names = sorted(set(billed) | set(measured) | {k for k in keys if k not in last})  # an unused key's cluster is not tied to a cloud yet
    out = []
    for name in names:
        seen = last.get(name)
        try:
            quiet = seen is None or now - datetime.fromisoformat(seen) > timedelta(hours=QUIET_HOURS)
        except ValueError:
            quiet = True
        todo = []
        if name not in measured and seen is None:
            todo.append("No collector report yet." + (" Install the collector with the commands for its key." if name in keys else " Connect the cluster to make its key and commands."))
        elif quiet:
            todo.append(f"No collector report in {QUIET_HOURS} hours: check the pod with kubectl -n costlens logs deploy/costlens-collector.")
        b = billed.get(name)
        if readable:
            if b is None:
                todo.append("Not in the last 30 days of the bill yet: a new cluster appears the day after it starts.")
            elif not b.get("split") and cloud == "aws":
                todo.append("No pod costs in the bill: turn on EKS split cost allocation data in Cost Management preferences (they start the next day).")
            elif not b.get("split") and cloud == "gcp":
                todo.append("No namespace labels in the bill: turn on GKE cost allocation for this cluster (labels start within three days).")
        out.append({"cluster": name, "key": ("…" + keys[name]["hint"]) if name in keys else None, "key_id": keys[name]["id"] if name in keys else None,
                    "last_report": seen, "reporting": not quiet, "in_bill": b is not None, "pods_in_bill": bool(b and b.get("split")),
                    "nodes": len((measured.get(name) or {}).get("nodes") or []) or None, "todo": todo, "ready": not todo})
    return out
