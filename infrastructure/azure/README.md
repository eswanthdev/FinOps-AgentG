# Azure

CostLens reads one Azure subscription's costs from a daily Cost Management export. Nothing is written to Azure.

```text
Azure Cost Management export (Actual cost, daily, month to date)
   -> storage account costlensstrg / container costlensstrg
   -> CostLens jobs function, hourly, as the read-only identity costlens-reader
   -> s3://costlens-lake-azure-<account>/azure/cost/<YYYY-MM>.parquet   (Glue table azure_cost)
   -> Athena -> Azure workspace in CostLens (switch at the top right)
```

## In Azure (done once)

Run [`setup-costlens-azure.ps1`](setup-costlens-azure.ps1) on a computer with the Azure CLI. It creates the resource group,
storage account, container, the daily Actual cost export and the read-only identity `costlens-reader`, and can store that
identity's secret in AWS Secrets Manager as `costlens/azure-reader` (JSON: `tenant_id`, `client_id`, `client_secret`).
Pay-as-you-go subscriptions cannot export FOCUS, so the export is Actual cost.

| Item | Where it lives |
|---|---|
| Storage account and container | Resource group `costlens` |
| Cost export | The subscription (Cost Management, Exports) |
| `costlens-reader` | Entra ID app registration; Storage Blob Data Reader on the container, Reader on the subscription |

## In AWS

1. Update `costlens-lake` with [`../us-east-1/costlens-lake.yaml`](../us-east-1/costlens-lake.yaml): adds the bucket
   `costlens-lake-azure-<account>` and the Glue table `azure_cost`.
2. Build an image from the commit and update `costlens` with the new `ImageTag` and the Azure parameters:

   | Parameter | Value |
   |---|---|
   | `AzureStorageAccount` | `costlensstrg` |
   | `AzureContainer` | `costlensstrg` |
   | `AzurePrefix` | the export's folder and name: `costlensstrg/CUR-costlens` for the live export; `actual/costlens` for one made by the setup script with its defaults |
   | `AzureSecretName` | `costlens/azure-reader` |

   An empty `AzureStorageAccount` turns Azure off. With it set, the jobs function may read only that secret and write only
   `azure/cost/*` and `azure/state.json` in the Azure bucket.
3. Within an hour the jobs function copies every month whose newest export run changed, then refreshes the data scope; the
   Azure page then shows the costs. A failed copy is logged as `job azure failed: AzureExportError: <reason>`, without
   secrets or data.

Amounts stay in the billing currency (₹ for INR, with Indian digit grouping) and are before credits.

## Past months

The daily export covers the current month only, so "Last month", 90 days and the comparisons need history. Run
[`backfill-costlens-azure.ps1`](backfill-costlens-azure.ps1) once, on a computer with the Azure CLI. It runs the same daily
export once for each past month you choose (12 by default), one calendar month per run as Microsoft recommends. Azure writes
each month to its own dated folder, `<AzurePrefix>/<YYYYMMDD-YYYYMMDD>/`, next to the daily runs, so nothing changes in AWS:
the jobs function copies each new month within an hour of its files appearing.

The script changes no export setting and deletes nothing. It prints the folder it writes to; that must match `AzurePrefix`.
Months before the subscription existed, or older than Azure keeps, are reported and skipped, and a month that failed can be
run again by running the script again (the newest run of a month is the one copied).
