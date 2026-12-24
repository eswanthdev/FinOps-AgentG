# Google Cloud for CostLens

CostLens reads Google Cloud with one read-only service account and keeps everything it reads in the AWS data lake
(`costlens-lake-gcp-<account>`). Nothing is written to Google Cloud.

## In the Google Cloud console (the project that holds the billing export dataset)

1. APIs & Services → Library: turn on **Cloud Asset API**, **Recommender API**, **Cloud Resource Manager API**,
   **IAM Service Account Credentials API** and **Security Token Service API**.
2. IAM & Admin → Service Accounts → create `costlens-reader` with these roles on the project:
   BigQuery Job User, Cloud Asset Viewer, Recommender Viewer, Monitoring Viewer, Logs Viewer, Compute Viewer.
3. BigQuery → the billing export dataset → Share → Manage permissions: add `costlens-reader@<project>.iam.gserviceaccount.com`
   with **BigQuery Data Viewer** on that dataset only.

## Sign-in without a key (Workload Identity Federation)

4. IAM & Admin → Workload Identity Federation: create pool `costlens` with an **AWS** provider `costlens-aws` for account
   207423186978, keep the default mapping, and add the condition
   `attribute.aws_role == 'arn:aws:sts::207423186978:assumed-role/<the costlens stack's JobsRole name>'`.
5. In the pool, Grant access → service account impersonation → `costlens-reader`, for the principals whose `aws_role` is that
   role. This gives them **Workload Identity User** on costlens-reader and nothing else.
6. Stack `costlens`: set `GcpProject` (the project ID), `GcpDataset` (the billing export dataset) and `GcpAudience`
   (`//iam.googleapis.com/projects/<project number>/locations/global/workloadIdentityPools/costlens/providers/costlens-aws`).
   An empty `GcpProject` turns Google Cloud off.

No key is created or stored. Where an organization allows keys, a JSON key in Secrets Manager as `costlens/gcp-reader` with
an empty `GcpAudience` also works.

The jobs function then copies, every hour:
- each invoice month of the billing export that changed → `gcp/cost/<YYYY-MM>.parquet` (Glue table `gcp_cost`);
- Cloud Asset Inventory and Compute Engine commitments → `gcp/resources/inventory.json`;
- the Recommender API's cost recommendations → `gcp/recommender/recommendations.json`.

The detailed usage cost export (`gcp_billing_export_resource_v1_*`) is used when it exists, so each resource has its cost;
otherwise the standard export. BigQuery query charges apply in Google Cloud and are small for a small bill.
