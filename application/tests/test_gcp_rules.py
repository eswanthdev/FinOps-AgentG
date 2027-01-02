"""CostLens's own optimization rules for Google Cloud: what the reader takes from Google, how the bill and the resource list meet, and
every rule on a bill shaped like Google's real export. No call reaches Google. All data is made up; figures are worked by hand in comments."""
from datetime import date, datetime, timezone

import pytest

from costlens.ingest import gcp_resources as gr
from tests.test_gcp_workspace import PROJECT, backend

N = "720947642775"  # the bill names resources by project number, the resource list by project ID
TODAY = date(2026, 12, 27)


def test_the_bill_and_the_resource_list_use_one_word_for_a_kind():
    from costlens.query.gcp_optimize import name_key
    from costlens.query.gcp_topology import collection
    assert collection(f"//compute.googleapis.com/projects/{N}/zones/us-central1-a/disk/3671443480523472866") == "disks" == collection(f"//compute.googleapis.com/projects/{PROJECT}/zones/us-central1-a/disks/old-data")
    assert collection(f"//compute.googleapis.com/projects/{N}/global/snapshot/30") == "snapshots" and collection(f"//compute.googleapis.com/projects/{N}/regions/r/forwardingRules/5") == "forwardingrules"
    assert collection("//storage.googleapis.com/logs-archive") == "buckets" == collection("//storage.googleapis.com/projects/_/buckets/logs-archive")
    assert collection(f"//cloudsql.googleapis.com/projects/{PROJECT}/instances/orders") == "sqlinstances" != collection(f"//compute.googleapis.com/projects/{PROJECT}/zones/z/instances/orders")
    assert collection(f"//logging.googleapis.com/projects/{PROJECT}/locations/global/buckets/_Default") == "logbuckets"
    assert name_key(f"//compute.googleapis.com/projects/{N}/zones/z/disk/1", "old-data") == name_key(f"//compute.googleapis.com/projects/{PROJECT}/zones/z/disks/old-data")


def test_only_the_settings_a_check_needs_are_kept():
    bucket = gr.detail_facts("storage.googleapis.com/Bucket", {"storageClass": "STANDARD", "locationType": "multi-region", "versioning": {"enabled": True},
                                                               "lifecycle": {"rule": [{"action": {"type": "Delete"}, "condition": {"age": 400}}]},
                                                               "softDeletePolicy": {"retentionDurationSeconds": "604800"}, "encryption": {"defaultKmsKeyName": "secret"}})
    assert bucket == {"storage_class": "STANDARD", "location_type": "multi-region", "lifecycle_rules": 1, "noncurrent_rule": False, "versioning": True, "autoclass": False, "soft_delete_days": 7}
    assert gr.detail_facts("storage.googleapis.com/Bucket", {"lifecycle": {"rule": [{"condition": {"numNewerVersions": 3}}]}})["noncurrent_rule"] is True
    sql = gr.detail_facts("sqladmin.googleapis.com/Instance", {"state": "RUNNABLE", "databaseVersion": "POSTGRES_16", "rootPassword": "x", "instanceType": "CLOUD_SQL_INSTANCE",
                                                               "settings": {"tier": "db-custom-2-7680", "activationPolicy": "ALWAYS", "availabilityType": "REGIONAL", "dataDiskSizeGb": "100"}})
    assert sql == {"state": "RUNNABLE", "tier": "db-custom-2-7680", "activation": "ALWAYS", "availability": "REGIONAL", "disk_gb": 100, "edition": None, "engine": "POSTGRES_16", "replica": False}
    cluster = gr.detail_facts("container.googleapis.com/Cluster", {"currentNodeCount": 2, "status": "RUNNING", "masterAuth": {"clusterCaCertificate": "x"},
                                                                   "nodePools": [{"name": "default-pool", "config": {"machineType": "e2-medium"}, "autoscaling": {}}]})
    assert cluster == {"autopilot": False, "nodes": 2, "status": "RUNNING", "pools": [{"name": "default-pool", "autoscaling": False, "spot": False, "machine_type": "e2-medium"}]}
    assert gr.detail_facts("logging.googleapis.com/LogBucket", {"retentionDays": 90, "lifecycleState": "ACTIVE"}) == {"retention_days": 90, "state": "ACTIVE", "locked": False}
    old = gr.detail_facts("run.googleapis.com/Service", {"spec": {"template": {"metadata": {"annotations": {"autoscaling.knative.dev/minScale": "2", "run.googleapis.com/cpu-throttling": "false"}}}}})
    new = gr.detail_facts("run.googleapis.com/Service", {"template": {"scaling": {"minInstanceCount": 1}, "containers": [{"resources": {"cpuIdle": True}}]}})
    assert old == {"min_instances": 2, "cpu_always": True} and new == {"min_instances": 1, "cpu_always": False}
    assert gr.detail_facts("pubsub.googleapis.com/Topic", {}) is None


class Google:
    """Cloud Asset Inventory's assets.list and Cloud Monitoring's timeSeries.list, as far as the reader calls them."""
    def __init__(self, assets=(), series=None):
        self.assets, self.series, self.urls = list(assets), series or {}, []

    def call(self, url, body=None, timeout=90):
        import urllib.parse
        self.urls.append(url)
        parts = urllib.parse.urlsplit(url)
        asked = urllib.parse.parse_qs(parts.query)
        if parts.hostname == "cloudasset.googleapis.com":
            assert asked["contentType"] == ["RESOURCE"] and body is None
            import re
            return {"assets": [a for a in self.assets if any(re.fullmatch(t, a["assetType"]) for t in asked["assetTypes"])]}
        assert parts.hostname == "monitoring.googleapis.com" and asked["aggregation.alignmentPeriod"] == ["86400s"]
        return {"timeSeries": self.series.get((asked["filter"][0].split('"')[1], asked["aggregation.perSeriesAligner"][0]), [])}


def link(path):
    return "https://www.googleapis.com/compute/v1/" + path


def test_a_forwarding_rule_is_followed_to_its_backends():
    p = f"projects/{PROJECT}"
    asset = lambda kind, path, **data: {"name": f"//compute.googleapis.com/{p}/{path}", "assetType": f"compute.googleapis.com/{kind}", "resource": {"data": {"selfLink": link(f"{p}/{path}"), **data}}}  # noqa: E731
    google = Google([
        asset("ForwardingRule", "regions/us-central1/forwardingRules/empty-fr", backendService=link(f"{p}/regions/us-central1/backendServices/empty"), loadBalancingScheme="INTERNAL"),
        asset("RegionBackendService", "regions/us-central1/backendServices/empty", backends=[]),
        asset("GlobalForwardingRule", "global/forwardingRules/web-fr", target=link(f"{p}/global/targetHttpsProxies/web"), loadBalancingScheme="EXTERNAL_MANAGED"),
        asset("TargetHttpsProxy", "global/targetHttpsProxies/web", urlMap=link(f"{p}/global/urlMaps/web")),
        asset("UrlMap", "global/urlMaps/web", defaultService=link(f"{p}/global/backendServices/web"), pathMatchers=[{"defaultService": link(f"{p}/global/backendServices/api")}]),
        asset("BackendService", "global/backendServices/web", backends=[{"group": "x"}, {"group": "y"}]), asset("BackendService", "global/backendServices/api", backends=[{"group": "z"}]),
        asset("ForwardingRule", "regions/us-east4/forwardingRules/psc", target=link(f"{p}/regions/us-east4/serviceAttachments/partner")),  # Private Service Connect: not followed
        asset("ForwardingRule", "regions/us-east4/forwardingRules/old-fr", target=link(f"{p}/regions/us-east4/targetPools/old")),
        asset("TargetPool", "regions/us-east4/targetPools/old", instances=[])])
    found = gr.balancers(google, PROJECT)
    counts = {k.rsplit("/", 1)[-1]: v["facts"]["backends"] for k, v in found.items()}
    assert counts == {"empty-fr": 0, "web-fr": 3, "psc": None, "old-fr": 0} and "BackendService" in google.urls[0]


def test_daily_usage_figures_from_cloud_monitoring():
    vm = lambda name, values: {"metric": {"labels": {"instance_name": name}}, "resource": {"labels": {"zone": "us-central1-f", "instance_id": "9"}},  # noqa: E731
                               "points": [{"value": {"doubleValue": v}} for v in values]}
    db = lambda values, key="doubleValue": {"resource": {"labels": {"database_id": f"{PROJECT}:orders-dev"}}, "points": [{"value": {key: v}} for v in values]}  # noqa: E731
    google = Google(series={("compute.googleapis.com/instance/cpu/utilization", "ALIGN_MEAN"): [vm("batch-1", [0.02, 0.04, 0.03])],
                            ("compute.googleapis.com/instance/cpu/utilization", "ALIGN_MAX"): [vm("batch-1", [0.05, 0.09, 0.07])],
                            ("cloudsql.googleapis.com/database/cpu/utilization", "ALIGN_MEAN"): [db([0.01, 0.03])],
                            ("cloudsql.googleapis.com/database/network/connections", "ALIGN_MAX"): [db(["0", "3"], "int64Value")]})
    found = gr.load(google, PROJECT, datetime(2026, 12, 27, 6, tzinfo=timezone.utc))
    assert found[f"//compute.googleapis.com/projects/{PROJECT}/zones/us-central1-f/instances/batch-1"] == {"days": 3, "cpu_avg": 3.0, "cpu_max": 9.0}
    assert found[f"//cloudsql.googleapis.com/projects/{PROJECT}/instances/orders-dev"] == {"days": 2, "cpu_avg": 2.0, "connections_max": 3.0}
    assert all("interval.startTime=2026-11-27T06%3A00%3A00Z" in u for u in google.urls) and len(google.urls) == len(gr.LOAD_METRICS)


# ------------------------------------------------------------------ every rule, on a bill shaped like Google's export
COLUMNS = ("day", "billing_period", "billing_account_id", "project_id", "project_name", "location", "service", "sku", "resource_id", "resource_name", "cost_type", "cost", "credits",
           "credit_commitment", "credit_sustained", "credit_promotion", "credit_other", "currency", "quantity", "unit", "labels", "list_cost", "pricing_model")
CE, P, C = "Compute Engine", f"projects/{PROJECT}", f"//compute.googleapis.com/projects/{PROJECT}"
BILL = [  # service, SKU, the bill's resource ID, the bill's resource name, cost in the 30 days
    (CE, "Balanced PD Capacity", f"//compute.googleapis.com/projects/{N}/zones/us-central1-a/disk/111", "old-data", "11"),
    (CE, "E2 Instance Core running in Virginia", f"//compute.googleapis.com/projects/{N}/zones/us-east4-a/instances/901", f"projects/{N}/instances/gke-shop-pool-a", "200"),
    (CE, "Network Inter Zone Data Transfer Out", f"//compute.googleapis.com/projects/{N}/zones/us-east4-a/instances/901", "gke-shop-pool-a", "1"),  # the same VM, named both ways
    (CE, "E2 Instance Core running in Virginia", f"//compute.googleapis.com/projects/{N}/zones/us-east4-a/instances/902", f"projects/{N}/instances/gke-shop-pool-b", "201"),
    ("Kubernetes Engine", "Zonal Kubernetes Clusters", f"//container.googleapis.com/projects/{PROJECT}/locations/us-east4-a/clusters/shop", "shop", "600"),
    (CE, "E2 Instance Core running in Americas", f"//compute.googleapis.com/projects/{N}/zones/us-central1-f/instances/903", f"projects/{N}/instances/batch-1", "100"),
    ("Networking", "Network Private Service Connect Google Managed Service GKE Consumer Data Processing Primary", f"//container.googleapis.com/projects/{N}/locations/us-east4-a/clusters/shop", "shop", "0"),  # the same cluster, by project number
    ("Cloud Storage", "Standard Storage US Multi-region", "//storage.googleapis.com/projects/_/buckets/logs-archive", "logs-archive", "80"),
    ("Cloud SQL", "Cloud SQL for PostgreSQL: Regional - vCPU in Americas", f"//cloudsql.googleapis.com/projects/{PROJECT}/instances/orders-dev", f"{PROJECT}:orders-dev", "300"),
    ("Cloud SQL", "Cloud SQL for PostgreSQL: Regional - Standard storage in Americas", f"//cloudsql.googleapis.com/projects/{PROJECT}/instances/orders-dev", f"{PROJECT}:orders-dev", "60"),
    ("Cloud SQL", "Cloud SQL for MySQL: Zonal - Standard storage in Americas", f"//cloudsql.googleapis.com/projects/{PROJECT}/instances/old-db", f"{PROJECT}:old-db", "40"),
    ("Cloud Run", "CPU Allocation Time", f"//run.googleapis.com/projects/{PROJECT}/locations/us-central1/services/api-dev", "api-dev", "30"),
    ("Networking", "Network Load Balancing: Forwarding Rule Minimum Service Charge in Americas", f"//compute.googleapis.com/projects/{N}/regions/us-central1/forwardingRules/55", "web-fr", "150"),
    ("Cloud Monitoring", "Prometheus Samples Ingested", "", "", "103.49"),
    ("Cloud Logging", "Log Storage cost", "", "", "0.5"),  # under one rupee: not worth a line
    ("Cloud Logging", "Log Retention cost", "", "", "7"),
]
BUSY = {"days": 20, "cpu_avg": 10.0, "cpu_max": 30.0}
NODE = lambda name, load: {"id": f"{C}/zones/us-east4-a/instances/{name}", "name": name, "type": "compute.googleapis.com/Instance", "location": "us-east4-a", "load": load,  # noqa: E731
                           "labels": {"goog-k8s-cluster-name": "shop", "goog-k8s-cluster-location": "us-east4-a", "goog-gke-node": "", "goog-gke-node-pool-provisioning-model": "on-demand", "env": "dev"},
                           "facts": {"state": "RUNNING", "scheduling": "standard"}}
RESOURCES = [
    {"id": f"{C}/zones/us-central1-a/disks/old-data", "name": "old-data", "type": "compute.googleapis.com/Disk", "location": "us-central1-a", "facts": {"users": 0, "created": "2026-12-23T00:00:00Z"}},
    NODE("gke-shop-pool-a", BUSY), NODE("gke-shop-pool-b", {"days": 20, "cpu_avg": 12.0, "cpu_max": 40.0}),
    {"id": f"//container.googleapis.com/{P}/zones/us-east4-a/clusters/shop", "name": "shop", "type": "container.googleapis.com/Cluster", "location": "us-east4-a", "labels": {"env": "dev"},
     "facts": {"autopilot": False, "nodes": 2, "pools": [{"name": "default-pool", "autoscaling": False, "spot": False}]}},
    {"id": f"{C}/zones/us-central1-f/instances/batch-1", "name": "batch-1", "type": "compute.googleapis.com/Instance", "location": "us-central1-f", "labels": {"environment": "test"},
     "facts": {"state": "RUNNING", "scheduling": "standard"}, "load": {"days": 20, "cpu_avg": 2.0, "cpu_max": 9.0}},
    {"id": "//storage.googleapis.com/logs-archive", "name": "logs-archive", "type": "storage.googleapis.com/Bucket", "location": "us", "labels": {"env": "dev"},
     "facts": {"storage_class": "STANDARD", "location_type": "multi-region", "lifecycle_rules": 0, "noncurrent_rule": False, "versioning": True, "autoclass": False}},
    {"id": f"//cloudsql.googleapis.com/{P}/instances/orders-dev", "name": "orders-dev", "type": "sqladmin.googleapis.com/Instance", "location": "us-central1", "labels": {"env": "dev"},
     "facts": {"tier": "db-custom-2-7680", "activation": "ALWAYS", "availability": "REGIONAL", "replica": False}, "load": {"days": 20, "cpu_avg": 2.0, "cpu_max": 8.0, "connections_max": 3.0}},
    {"id": f"//cloudsql.googleapis.com/{P}/instances/old-db", "name": "old-db", "type": "sqladmin.googleapis.com/Instance", "location": "us-central1", "facts": {"activation": "NEVER", "disk_gb": 100}},
    {"id": f"//run.googleapis.com/{P}/locations/us-central1/services/api-dev", "name": "api-dev", "type": "run.googleapis.com/Service", "location": "us-central1", "labels": {"env": "dev"},
     "facts": {"min_instances": 1, "cpu_always": False}},
    {"id": f"{C}/regions/us-central1/forwardingRules/web-fr", "name": "web-fr", "type": "compute.googleapis.com/ForwardingRule", "location": "us-central1", "facts": {"backends": 0, "scheme": "EXTERNAL"}},
    {"id": f"//logging.googleapis.com/{P}/locations/global/buckets/_Default", "name": "_Default", "type": "logging.googleapis.com/LogBucket", "location": "global", "facts": {"retention_days": 90}},
]


def lake(lines):
    duckdb, sqlglot = pytest.importorskip("duckdb"), pytest.importorskip("sqlglot")
    from tests.test_azure_whatif import bind
    b = backend()
    database, table = b._parts("gcp")
    db = duckdb.connect()
    db.execute(f'CREATE SCHEMA "{database}"')
    db.execute(f'CREATE TABLE "{database}"."{table}" (' + ", ".join(f"{c} VARCHAR" for c in COLUMNS) + ")")
    rows = [{**dict.fromkeys(COLUMNS, "0"), "day": "2026-12-26", "billing_period": "2026-12", "project_id": PROJECT, "location": "us", "service": service, "sku": sku,
             "resource_id": rid, "resource_name": name, "cost": cost, "currency": "INR", "labels": "{}", "pricing_model": "OnDemand"} for service, sku, rid, name, cost in lines]
    db.executemany(f'INSERT INTO "{database}"."{table}" VALUES (' + ", ".join("?" for _ in COLUMNS) + ")", [[r[c] for c in COLUMNS] for r in rows])

    def execute(source, sql, params):
        found = db.execute(sqlglot.transpile(bind(sql, params), read="athena", write="duckdb")[0])
        names = [d[0] for d in found.description]
        return [{k: None if v is None else str(v) for k, v in zip(names, row)} for row in found.fetchall()], {}
    b._execute = execute
    return b


def test_every_rule_on_a_bill_shaped_like_googles():
    from costlens.query import gcp_optimize as go
    doc = {"read_at": "2026-12-27T06:00:00Z", "project": PROJECT, "resources": RESOURCES}
    report = go.Report(lake(BILL), {"read_at": "2026-12-27T06:00:00Z", "project": PROJECT, "recommendations": [], "errors": []}, today=TODAY, inventory=doc).build()
    assert report["state"] == "ok" and report["totals"]["google_recommender"] == 0
    recs = {(r["rule_id"], r["resource_id"]): r for r in report["recommendations"]}
    saved = {k: (r["monthly_savings_usd"], r["counted"]) for k, r in recs.items()}
    assert saved == {
        ("gcp-disk-unattached", "old-data"): (11.0, True),  # the bill says …/disk/111, the list …/disks/old-data
        ("gcp-gke-no-autoscaling", "shop"): (None, False),
        ("gcp-gke-nonprod-spot", "shop"): (241.2, True),  # 60% of the two nodes' 201 + 201; the largest of the cluster's three counts
        ("gcp-gke-nodes-underused", "shop"): (201.0, False),  # one of two nodes
        ("gcp-vm-nonprod-hours", "batch-1"): (64.29, True),  # 108 of 168 hours of 100
        ("gcp-vm-underused", "batch-1"): (50.0, False),
        ("gcp-bucket-no-lifecycle", "logs-archive"): (None, False), ("gcp-bucket-multiregion-nonprod", "logs-archive"): (None, False), ("gcp-bucket-versions-kept", "logs-archive"): (None, False),
        ("gcp-sql-nonprod-hours", "orders-dev"): (192.86, True),  # 108 of 168 hours of the 300 for vCPUs; the 60 of storage stays
        ("gcp-sql-ha-nonprod", "orders-dev"): (150.0, False), ("gcp-sql-underused", "orders-dev"): (150.0, False),
        ("gcp-sql-stopped", "old-db"): (40.0, True),
        ("gcp-run-min-instances-nonprod", "api-dev"): (None, False),
        ("gcp-lb-no-backends", "web-fr"): (150.0, True),
        ("gcp-prometheus-samples", "My Shop"): (None, False),  # charges no resource carries: the project's
        ("gcp-net-inter-zone-transfer", "My Shop"): (None, False),  # a general bill check: the SKU is billed
        ("gcp-log-retention", "My Shop"): (7.0, True),
    }
    assert report["totals"]["potential_monthly_savings_usd"] == 706.35 and report["totals"]["costlens_rules"] == 18  # 11 + 241.2 + 64.29 + 192.86 + 40 + 150 + 7
    cluster = recs[("gcp-gke-no-autoscaling", "shop")]
    assert cluster["current_monthly_cost_usd"] == 1002.0 and cluster["service"] == "kubernetes_engine" and "2 nodes running" in cluster["logic"]  # the cluster fee and both nodes
    assert recs[("gcp-vm-underused", "batch-1")]["evidence_source"] == ["Google Cloud resource list", "Cloud Monitoring", "Cloud Billing export"]
    assert "2.0% on average and 9.0% at the busiest minute over 20 days" in recs[("gcp-vm-underused", "batch-1")]["logic"]
    assert recs[("gcp-prometheus-samples", "My Shop")]["current_monthly_cost_usd"] == 103.49 and "GKE cluster shop" in recs[("gcp-prometheus-samples", "My Shop")]["logic"]
    assert "_Default (90 days)" in recs[("gcp-log-retention", "My Shop")]["logic"] and recs[("gcp-log-retention", "My Shop")]["service"] == "cloud_logging"
    assert {s["key"]: s["has_logic"] for s in report["services"]} == dict.fromkeys(["compute_engine", "kubernetes_engine", "cloud_sql", "networking", "cloud_monitoring", "cloud_storage", "cloud_run", "cloud_logging"], True)
    assert len(report["checks"]) == len(go.MEASURED | set(go.TOKEN_RULES.values()) | set(go.sku_checks_on())) and len(go.MEASURED) == 22 and set(go.LEARN) == set(go.RULES)


def test_too_few_days_measured_or_a_busy_resource_is_left_alone():
    from costlens.query import gcp_optimize as go
    import copy
    resources = copy.deepcopy(RESOURCES)
    for r in resources:
        r["labels"] = {k: v for k, v in (r.get("labels") or {}).items() if k not in ("env", "environment")}  # production: no label
        if r.get("load"):
            r["load"]["days"] = 4  # a four-day-old project
    resources[3]["facts"]["pools"][0]["autoscaling"] = True
    report = go.Report(lake(BILL), None, "not read", today=TODAY, inventory={"read_at": "2026-12-27T06:00:00Z", "project": PROJECT, "resources": resources}).build()
    assert sorted({r["rule_id"] for r in report["recommendations"]}) == ["gcp-bucket-no-lifecycle", "gcp-bucket-versions-kept", "gcp-disk-unattached", "gcp-lb-no-backends",
                                                                         "gcp-log-retention", "gcp-net-inter-zone-transfer", "gcp-prometheus-samples", "gcp-sql-stopped"]


def test_the_hourly_read_adds_settings_and_usage_and_keeps_going_when_one_is_refused(monkeypatch):
    import io
    import json
    import sys
    import types
    from costlens.ingest.gcp_export import GcpCallError
    bucket_asset = {"name": "//storage.googleapis.com/logs-archive", "assetType": "storage.googleapis.com/Bucket", "resource": {"data": {"storageClass": "STANDARD"}}}

    class Reader(Google):
        def get(self, url, **params):
            if "searchAllResources" in url:
                return {"results": [{"name": "//storage.googleapis.com/logs-archive", "assetType": "storage.googleapis.com/Bucket", "displayName": "logs-archive", "location": "us"},
                                    {"name": f"{C}/zones/us-central1-f/instances/batch-1", "assetType": "compute.googleapis.com/Instance", "displayName": "batch-1", "location": "us-central1-f"}]}
            return {}

        def call(self, url, body=None, timeout=90):
            if url.startswith("https://logging.googleapis.com"):
                return {}
            if "ForwardingRule" in url:
                raise GcpCallError(400, "cloudasset", "bad type")
            return super().call(url, body, timeout)

    put = {}

    class S3:
        def __init__(self, before=None):
            self.before = before

        def get_object(self, **kw):
            if self.before is None:
                raise KeyError("no earlier copy")
            return {"Body": io.BytesIO(json.dumps(self.before).encode())}

        def put_object(self, **kw):
            put[kw["Key"]] = json.loads(kw["Body"])
    cpu = lambda v: [{"metric": {"labels": {"instance_name": "batch-1"}}, "resource": {"labels": {"zone": "us-central1-f"}}, "points": [{"value": {"doubleValue": v}}]}]  # noqa: E731
    google = Reader([bucket_asset], {("compute.googleapis.com/instance/cpu/utilization", "ALIGN_MEAN"): cpu(0.02), ("compute.googleapis.com/instance/cpu/utilization", "ALIGN_MAX"): cpu(0.09)})
    monkeypatch.setattr(gr, "config", lambda: {"project": PROJECT, "bucket": "lake"})
    monkeypatch.setattr(gr, "connect", lambda settings: google)
    monkeypatch.setenv("COSTLENS_ACCOUNT", "111122223333")
    store = S3()
    monkeypatch.setitem(sys.modules, "boto3", types.SimpleNamespace(client=lambda name: store))
    done = gr.run()
    doc = put[gr.INVENTORY_KEY]
    by_name = {r["name"]: r for r in doc["resources"]}
    assert by_name["logs-archive"]["facts"]["storage_class"] == "STANDARD" and by_name["batch-1"]["load"] == {"days": 1, "cpu_avg": 2.0, "cpu_max": 9.0}
    assert "load balancer details could not be read: HTTP 400" in done["errors"] and doc["load_read_at"] == doc["read_at"]
    # within six hours the usage figures are carried over, not read again
    store.before, calls = doc, len(google.urls)
    google.series = {}
    gr.run()
    again = put[gr.INVENTORY_KEY]
    assert {r["name"]: r.get("load") for r in again["resources"]}["batch-1"] == {"days": 1, "cpu_avg": 2.0, "cpu_max": 9.0} and again["load_read_at"] == doc["load_read_at"]
    assert not any("monitoring.googleapis.com" in u for u in google.urls[calls:])


def test_recommenders_are_asked_only_where_their_resources_are():
    net = [{"type": "compute.googleapis.com/Subnetwork", "location": f"us-west{i}"} for i in range(1, 5)]
    found = gr.places(net + [{"type": "compute.googleapis.com/Instance", "location": "us-east4-a"}, {"type": "storage.googleapis.com/Bucket", "location": "us"},
                             {"type": "run.googleapis.com/Service", "location": "europe-west1"}])
    assert found == {"zone": ["us-east4-a"], "region": ["europe-west1", "us-east4"], "global": ["global"], "wide": ["us"]}
    calls = sum(len([x for kind in ((kinds,) if isinstance(kinds, str) else kinds) for x in found[kind]]) for kinds in gr.RECOMMENDERS.values())
    assert calls < gr.MAX_RECOMMENDER_CALLS / 4
