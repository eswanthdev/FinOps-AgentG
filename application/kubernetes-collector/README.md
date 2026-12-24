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

```sh
helm install costlens-collector ./chart --namespace costlens --create-namespace \
  --set clusterName=<cluster name as the bill shows it> \
  --set costlens.url=https://<your CostLens>/pipeline/kubernetes \
  --set costlens.key=<a pipeline key from CostLens: Govern, Code, Pull requests>
```

Remove it with `helm uninstall costlens-collector --namespace costlens`.
