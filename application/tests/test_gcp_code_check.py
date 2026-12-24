"""The pull-request code check reads google_ Terraform: Google Cloud policies (gcp1:) check it, and Google's list prices price it."""
from __future__ import annotations

from decimal import Decimal

from costlens.agent import code_check, gcp_policy
from costlens.ingest import gcp_prices
from costlens.query import policy_costs

MAIN = '''
provider "google" {
  project = "shop-prod"
  region  = "asia-south1"
  zone    = "asia-south1-a"
}

variable "size" {
  default = "e2-standard-4"
}

resource "google_compute_instance" "web" {
  name         = "web-1"
  machine_type = var.size
  labels = {
    owner = "payments"
    env   = "prod"
  }
  boot_disk {
    initialize_params {
      type = "pd-balanced"
      size = 20
    }
  }
  network_interface {
    network = "default"
    access_config {}
  }
}

resource "google_compute_instance" "batch" {
  name         = "batch-1"
  machine_type = "n2-standard-8"
  zone         = "us-central1-b"
  scheduling {
    provisioning_model = "SPOT"
  }
  boot_disk {}
  network_interface {
    network = "default"
  }
}

resource "google_compute_disk" "data" {
  name = "data"
  type = "pd-ssd"
  size = 100
}

resource "google_compute_attached_disk" "data" {
  disk     = google_compute_disk.data.id
  instance = google_compute_instance.web.id
}

resource "google_compute_disk" "spare" {
  name = "spare"
  size = 50
}

resource "google_compute_address" "spare" {
  name = "spare"
}

resource "google_storage_bucket" "logs" {
  name     = "shop-logs"
  location = "ASIA-SOUTH1"
}
'''

CATALOG = [
    {"description": "E2 Instance Core running in Mumbai", "category": {"usageType": "OnDemand"}, "serviceRegions": ["asia-south1"],
     "pricingInfo": [{"pricingExpression": {"usageUnit": "h", "tieredRates": [{"unitPrice": {"units": "0", "nanos": 25_000_000}}]}}]},
    {"description": "E2 Instance Ram running in Mumbai", "category": {"usageType": "OnDemand"}, "serviceRegions": ["asia-south1"],
     "pricingInfo": [{"pricingExpression": {"usageUnit": "GiBy.h", "tieredRates": [{"unitPrice": {"units": "0", "nanos": 3_000_000}}]}}]},
    {"description": "E2 Instance Core running in Mumbai", "category": {"usageType": "Commit1Yr"}, "serviceRegions": ["asia-south1"],
     "pricingInfo": [{"pricingExpression": {"usageUnit": "h", "tieredRates": [{"unitPrice": {"units": "0", "nanos": 1_000}}]}}]},
    {"description": "Balanced PD Capacity in Mumbai", "category": {"usageType": "OnDemand"}, "serviceRegions": ["asia-south1"],
     "pricingInfo": [{"pricingExpression": {"usageUnit": "GiBy.mo", "tieredRates": [{"unitPrice": {"units": "0", "nanos": 110_000_000}}]}}]},
    {"description": "SSD backed PD Capacity in Mumbai", "category": {"usageType": "OnDemand"}, "serviceRegions": ["asia-south1"],
     "pricingInfo": [{"pricingExpression": {"usageUnit": "GiBy.mo", "tieredRates": [{"unitPrice": {"units": "0", "nanos": 187_000_000}}]}}]},
    {"description": "Storage PD Capacity in Mumbai", "category": {"usageType": "OnDemand"}, "serviceRegions": ["asia-south1"],
     "pricingInfo": [{"pricingExpression": {"usageUnit": "GiBy.mo", "tieredRates": [{"unitPrice": {"units": "0", "nanos": 48_000_000}}]}}]},
    {"description": "Static Ip Charge in Mumbai", "category": {"usageType": "OnDemand"}, "serviceRegions": ["asia-south1"],
     "pricingInfo": [{"pricingExpression": {"usageUnit": "h", "tieredRates": [{"unitPrice": {"units": "0", "nanos": 0}}, {"startUsageAmount": 0, "unitPrice": {"units": "0", "nanos": 10_000_000}}]}}]},
    {"description": "Storage PD Capacity", "category": {"usageType": "OnDemand"}, "serviceRegions": ["us-central1"],
     "pricingInfo": [{"pricingExpression": {"usageUnit": "GiBy.mo", "tieredRates": [{"unitPrice": {"units": "0", "nanos": 40_000_000}}]}}]},
    {"description": "Static Ip Charge", "category": {"usageType": "OnDemand"}, "serviceRegions": ["us-central1"],
     "pricingInfo": [{"pricingExpression": {"usageUnit": "h", "tieredRates": [{"unitPrice": {"units": "0", "nanos": 10_000_000}}]}}]},
    {"description": "Regional Storage PD Capacity", "category": {"usageType": "OnDemand"}, "serviceRegions": ["us-central1"],
     "pricingInfo": [{"pricingExpression": {"usageUnit": "GiBy.mo", "tieredRates": [{"unitPrice": {"units": "0", "nanos": 80_000_000}}]}}]},
    {"description": "E2 Instance Core running in Frankfurt", "category": {"usageType": "OnDemand"}, "serviceRegions": ["europe-west3"],
     "pricingInfo": [{"pricingExpression": {"usageUnit": "h", "tieredRates": [{"unitPrice": {"units": "0", "nanos": 30_000_000}}]}}]},
]


def test_google_terraform_becomes_the_facts_google_policies_read():
    found, notes = code_check.read({"infra/main.tf": MAIN})
    by = {r["resource_id"]: r for r in found}
    web = by["google_compute_instance.web"]
    assert web["cloud"] == "gcp" and web["service"] == "compute_instance" and web["machine_type"] == "e2-standard-4" and web["assumed"] == ["size"]
    assert (web["location"], web["region"]) == ("asia-south1-a", "asia-south1")  # the provider's zone
    assert web["tag_owner"] == "payments" and web["has_owner"] is True and web["has_external_ip"] is True and web["boot_disk_type"] == "pd-balanced"
    assert by["google_compute_instance.batch"]["region"] == "us-central1" and by["google_compute_instance.batch"]["provisioning_model"] == "SPOT"
    assert by["google_compute_disk.data"]["attached"] is True and by["google_compute_disk.spare"]["attached"] is False
    assert (by["google_compute_disk.spare"]["disk_type"], by["google_compute_disk.spare"]["size_gb"]) == ("pd-standard", "50")  # Google's default type; size as text like the resource list
    assert by["google_compute_address.spare"]["status"] == "RESERVED" and by["google_compute_address.spare"]["address_type"] == "EXTERNAL"
    assert by["google_storage_bucket.logs"]["location"] == "asia-south1" and by["google_storage_bucket.logs"]["has_owner"] is False
    assert "google_compute_attached_disk.data" not in by


def test_only_google_policies_check_google_code_and_running_facts_wait():
    found, _ = code_check.read({"main.tf": MAIN})
    owner = {"service": "any_resource", "any_of": [[{"field": "has_owner", "op": "eq", "value": "false"}]]}
    ssd = {"service": "compute_disk", "any_of": [[{"field": "disk_type", "op": "eq", "value": "pd-ssd"}]]}
    idle = {"service": "compute_disk", "any_of": [[{"field": "unattached_days", "op": "gt", "value": "7"}]]}
    rules = [{"key": gcp_policy.key_for(spec), "text": text, "spec": gcp_policy.validate(spec)} for spec, text in
             ((owner, "Every resource has an owner label"), (ssd, "No SSD disks"), (idle, "No disk unattached for a week"))]
    aws = {"service": "ebs", "any_of": [[{"field": "volume_type", "op": "eq", "value": "gp2"}]]}
    from costlens.agent import policy_language
    rules.append({"key": policy_language.key_for(policy_language.validate(aws)), "text": "No gp2", "spec": policy_language.validate(aws)})
    made = code_check.evaluate(found, rules, None, "us-east-1", policy_costs.money)
    by = {i["id"]: i for i in made["resources"]}
    assert [b["text"] for b in by["google_storage_bucket.logs"]["breaches"]] == ["Every resource has an owner label"]
    assert {b["text"] for b in by["google_compute_disk.data"]["breaches"]} == {"Every resource has an owner label", "No SSD disks"}
    assert by["google_compute_instance.web"]["breaches"] == [] and by["google_compute_instance.web"]["cloud"] == "gcp"
    assert [p["later"] for p in made["policies"]] == [False, False, True]  # unattached days are known once the disk exists
    assert "No gp2" not in [p["text"] for p in made["policies"]]  # the AWS policy checked nothing in Google code


def test_the_catalogue_is_picked_for_on_demand_prices_and_machine_shapes():
    found = gcp_prices.pick(CATALOG, {"asia-south1"})
    assert found == {"asia-south1": {"core": {"E2": "0.025"}, "ram": {"E2": "0.003"}, "disk": {"pd-balanced": "0.11", "pd-ssd": "0.187", "pd-standard": "0.048"}, "address": "0.01"}}
    assert gcp_prices.shape("e2-standard-4") == ("E2", Decimal(4), Decimal(16)) and gcp_prices.shape("e2-micro")[1:] == (Decimal("0.25"), Decimal(1))
    assert gcp_prices.shape("n1-highmem-2") == ("N1", Decimal(2), Decimal("13.0")) and gcp_prices.shape("n2-custom-4-16384") == ("N2", Decimal(4), Decimal(16))
    assert gcp_prices.shape("a2-ultragpu-1g") is None
    assert gcp_prices.pick(CATALOG, {"us-central1"})["us-central1"] == {"core": {}, "ram": {}, "disk": {"pd-standard": "0.04"}, "address": "0.01"}  # names without "in <city>"
    doc = {"regions": found}
    assert gcp_prices.prices([{"what": "gcp_vm", "region": "asia-south1", "size": "e2-standard-4"}, {"what": "gcp_vm", "region": "asia-south1", "size": "n2-standard-2"},
                              {"what": "gcp_ip", "region": "asia-south1"}, {"what": "gcp_disk", "region": "us-east1", "size": "pd-ssd"}], doc) == ["0.148", None, "0.01", None]


def test_google_code_is_priced_at_list_price_in_us_dollars():
    found, _ = code_check.read({"main.tf": MAIN})
    asks = code_check.asks(found, "us-east-1")
    assert {"what": "gcp_vm", "region": "asia-south1", "size": "e2-standard-4"} in asks and not any(a.get("size") == "n2-standard-8" for a in asks)  # Spot is not priced
    doc = {"regions": gcp_prices.pick(CATALOG, {"asia-south1"})}
    prices = dict(zip((tuple(sorted(a.items())) for a in asks), gcp_prices.prices(asks, doc)))
    made = code_check.evaluate(found, [], prices, "us-east-1", policy_costs.money)
    by = {i["id"]: i for i in made["resources"]}
    assert by["google_compute_instance.web"]["monthly_nanos"] == 110_240_000_000  # 0.148 x 730 + 0.11 x 20 GiB boot disk
    assert by["google_compute_disk.data"]["monthly_nanos"] == 18_700_000_000 and by["google_compute_disk.spare"]["monthly_nanos"] == 2_400_000_000
    assert by["google_compute_address.spare"]["monthly_nanos"] == 7_300_000_000
    assert by["google_storage_bucket.logs"]["price_note"] == "depends on usage" and by["google_compute_instance.batch"]["price_note"] == "not priced"
    found_pr = code_check.pull_request([], found, [], {}, prices, "us-east-1", policy_costs.money)
    assert found_pr["gcp"] is True and found_pr["cost"]["nanos"] == 138_640_000_000
    text = code_check.comment(found_pr)
    assert "AWS and Google Cloud, in US dollars" in text and "Google Cloud resources are priced at Google's on-demand list price" in text


def test_the_daily_step_reads_the_catalogue_once_a_day_and_keeps_only_prices(monkeypatch):
    import json
    from datetime import datetime, timezone
    monkeypatch.setenv("COSTLENS_GCP", json.dumps({"project": "shop-prod", "dataset": "billing", "bucket": "lake-gcp"}))
    monkeypatch.setenv("COSTLENS_ACCOUNT", "111122223333")
    written = {}

    class S3:
        def get_object(self, Bucket, Key, ExpectedBucketOwner):
            if Key == gcp_prices.KEY and Key in written:
                from io import BytesIO
                return {"LastModified": datetime.now(timezone.utc), "Body": BytesIO(json.dumps(written[Key]).encode())}
            if Key == "gcp/resources/inventory.json":
                from io import BytesIO
                return {"Body": BytesIO(json.dumps({"resources": [{"location": "europe-west3-b"}]}).encode())}
            raise KeyError(Key)

        def put_object(self, **kw):
            written[kw["Key"]] = json.loads(kw["Body"])

    class Google:
        calls = []

        def get(self, url, **params):
            self.calls.append(params)
            return {"skus": CATALOG[:4], "nextPageToken": "next"} if not params.get("pageToken") else {"skus": CATALOG[4:]}

    google = Google()
    done = gcp_prices.run(s3=S3(), google=google)
    assert done["skus"] == len(CATALOG) and "europe-west3" in done["regions"] and len(google.calls) == 2 and google.calls[0]["currencyCode"] == "USD"
    kept = written[gcp_prices.KEY]["regions"]
    assert kept["europe-west3"]["core"] == {"E2": "0.03"} and kept["asia-south1"]["address"] == "0.01"
    assert gcp_prices.run(s3=S3(), google=google) == {"skipped": "read less than a day ago"} and len(google.calls) == 2
    written[gcp_prices.KEY]["version"] = 1  # a file of an older format is read again
    gcp_prices.run(s3=S3(), google=google)
    assert len(google.calls) == 4
