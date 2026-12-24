# Google Cloud for CostLens

CostLens reads Google Cloud with one read-only service account and keeps everything it reads in the AWS data lake
(`costlens-lake-gcp-<account>`). Nothing is written to Google Cloud.

## In the Google Cloud console (the project that holds the billing export dataset)

1. APIs & Services → Library: turn on **Cloud Asset API**, **Recommender API** and **Cloud Resource Manager API**.
2. IAM & Admin → Service Accounts → create `costlens-reader` with these roles on the project:
   BigQuery Job User, Cloud Asset Viewer, Recommender Viewer, Monitoring Viewer, Logs Viewer, Compute Viewer.
3. BigQuery → the billing export dataset → Share → Manage permissions: add `costlens-reader@<project>.iam.gserviceaccount.com`
   with **BigQuery Data Viewer** on that dataset only.
4. costlens-reader → Keys → Add key → JSON.

## In AWS (us-east-1)

5. Secrets Manager → Store a new secret → Other type → Plaintext: paste the whole JSON key, name it `costlens/gcp-reader`.
   Delete the downloaded file.
6. Stack `costlens`: set `GcpProject` (the project ID) and `GcpDataset` (the billing export dataset). An empty `GcpProject`
   turns Google Cloud off.

The jobs function then copies, every hour:
- each invoice month of the billing export that changed → `gcp/cost/<YYYY-MM>.parquet` (Glue table `gcp_cost`);
- Cloud Asset Inventory and Compute Engine commitments → `gcp/resources/inventory.json`;
- the Recommender API's cost recommendations → `gcp/recommender/recommendations.json`.

The detailed usage cost export (`gcp_billing_export_resource_v1_*`) is used when it exists, so each resource has its cost;
otherwise the standard export. BigQuery query charges apply in Google Cloud and are small for a small bill.
