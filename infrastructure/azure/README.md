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

Amounts stay in the billing currency (₹ for INR, with Indian digit grouping). The usage export has actual cost only: no
amortized cost and no credit lines.

## Past months

The daily export covers the current month only, so "Last month", 90 days and the comparisons need history. Run
[`backfill-costlens-azure.ps1`](backfill-costlens-azure.ps1) once, on a computer with the Azure CLI. It runs the same daily
export once for each past month you choose (12 by default), one calendar month per run as Microsoft recommends. Azure writes
each month to its own dated folder, `<AzurePrefix>/<YYYYMMDD-YYYYMMDD>/`, next to the daily runs, so nothing changes in AWS:
the jobs function copies each new month within an hour of its files appearing.

The script changes no export setting and deletes nothing. It prints the folder it writes to; that must match `AzurePrefix`.
Months before the subscription existed, or older than Azure keeps, are reported and skipped, and a month that failed can be
run again by running the script again (the newest run of a month is the one copied).

## The Azure workspace in CostLens

The AWS / Azure switch at the top right changes the whole workspace. The browser sends `X-CostLens-Cloud: azure` with every
request, and the server then answers from the Azure cost export only (`costlens/clouds.py`, `query/azure_backend.py`). The
Azure workspace has the same menu as AWS, with only the pages that already work on Azure data:

| Page | On Azure |
|---|---|
| Visualize: Ask | The same planner and dashboards; the AI agent is an Azure specialist with the cost query and coverage tools only |
| Visualize: Business groups | Rules over Subscription, Location, Resource group, Meter, Service, Charge type, Resource and Azure tags |
| Visualize: Overview | Totals, daily cost by service, breakdowns and the largest resources |
| Saved dashboards | Saved Azure dashboards, and ready-made boards in Azure terms |
| Data & coverage | The Azure export, its subscriptions and the months copied |
| Conversations, Reports, Memory | As on AWS |

Built for Azure since: What-if, AI costs, KPI dashboard, Optimize and Commitments. Not built for Azure yet: Govern, Anomalies,
Budgets, Actions and Agent runs. They stay hidden in the Azure workspace, and the server refuses their tools for Azure.

## Buying savings plans from CostLens (optional)

Commitments can buy an Azure compute savings plan, with the rails of the AWS purchase: only an administrator, Azure checks the
order first, the hourly amount is typed again to confirm, a limit per purchase (`COSTLENS_BUY_AZURE_MAX_HOURLY`, default 10 an
hour in rupees or 0.10 in dollars), and each order is written down before and after Azure is asked. No agent can buy.

The read-only identity `costlens-reader` cannot buy. Buying needs a second identity, made only if you want it:

1. Create an app registration, for example `costlens-buyer`, and a client secret for it.
2. Give it the right to buy savings plans on the billing scope: the **Savings plan Purchaser** role on the billing account or
   billing profile (Enterprise Agreement, Microsoft Customer Agreement), or **Owner** on the subscription for a
   pay-as-you-go subscription. Azure Sponsorship and other offers that cannot buy savings plans will refuse the order.
3. Store `{"tenant_id": "...", "client_id": "...", "client_secret": "..."}` in AWS Secrets Manager, for example as
   `costlens/azure-buyer`. Never paste it into a chat.
4. Set `AzureBuyerSecretName` on the `costlens` stack to that name. Only then may the web function read that one secret.

Leaving `AzureBuyerSecretName` empty keeps buying off: the page says it is not set up and links to the Azure portal.
`COSTLENS_BUY_AZURE_SAVINGS_PLANS=off` switches it off at any time.

Queries keep the AWS field names: `account` is the subscription, `region` the location, `usage_type` the meter,
`line_item_type` the charge type and `operation` the meter subcategory; `resource_group` exists only on Azure. Labels show
the Azure words. Conversations, reports, saved dashboards and business groups made in the Azure workspace are listed only
there (table `cloud_items`); nothing that existed before changes.

## Releasing an update

Put `feature-azure.bundle` (from Claude) in the FinOps-AgentG folder and run
[`release-azure.ps1`](release-azure.ps1). It pushes only `feature/azure`, updates `costlens-lake`, builds the image of the
newest commit and releases it, then copies the Azure export once. It prints the version that was live before, with the
command to go back to it.

A colleague works on `feature/visualize-live-dashboards`, and both branches release to the same site. So before each bundle,
Claude fetches GitHub, merges `origin/feature/visualize-live-dashboards` (and any new `origin/feature/azure`) into
`feature/azure`, and runs the tests. The script checks this before it pushes: if either branch on GitHub has work the release
lacks, it lists those commits and stops with nothing changed. Azure releases never push to `feature/visualize-live-dashboards`.

## Ask in Teams

[`setup-costlens-teams.ps1`](setup-costlens-teams.ps1) registers the CostLens bot for one tenant (an app registration, a free Azure
Bot resource with the Teams channel on, and the bot's secret stored in AWS Secrets Manager as `costlens/teams-bot`). The bot gets no
Graph permission and no Azure role. See [Ask in chat](../../application/docs/CHAT.md).
