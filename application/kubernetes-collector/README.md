# CostLens Kubernetes collector

One small read-only pod per cluster. It reads CPU and memory use every minute from metrics-server, and sends CostLens one summary an
hour: per container, the requests, limits, and the p50, p95 and highest use; per workload, its autoscaler; the nodes; and the volumes.

- **Read only.** Its ClusterRole may only `get` and `list` pods, nodes, namespaces, volumes, workloads, autoscalers and metrics. It
  cannot read secrets, config maps or logs, and cannot exec into a pod or change anything.
- **Outbound only.** It opens no port. The NetworkPolicy lets nothing in, and lets it reach only DNS, the cluster's API and CostLens.
- **No image of ours.** It runs the official `python:3.13-alpine` image with the script in `chart/files/collector.py` mounted read-only,
  as user 65534 with a read-only root filesystem. Read the script before you install it.
- **Never sent:** pod names, environment variables, annotations, command lines, logs. Only the label keys in `labels` are sent.
- **Needs** metrics-server (EKS add-on, on by default in GKE and AKS). Without it, requests and limits are still reported.

Connect a cluster on CostLens's Kubernetes page (an administrator's step): it makes the cluster's own key, shows it once, and gives the
commands, which come down to:

```sh
kubectl create namespace costlens
read -rsp 'CostLens key: ' COSTLENS_KEY && echo
kubectl -n costlens create secret generic costlens-collector-key --from-literal=key="$COSTLENS_KEY"; unset COSTLENS_KEY
helm upgrade --install costlens-collector costlens-collector --repo https://<your CostLens>/charts -n costlens \
  --set clusterName=<cluster name as the bill shows it> \
  --set costlens.url=https://<your CostLens>/pipeline/kubernetes --set costlens.existingSecret=costlens-collector-key
```

CostLens serves this chart itself at `/charts/` (an index and the package), so nothing needs this repository. A key made on the
Kubernetes page reports its own cluster only.

Remove it with `helm uninstall costlens-collector --namespace costlens`.
