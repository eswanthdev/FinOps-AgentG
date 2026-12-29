# Infrastructure

What exists in AWS for CostLens. The program itself is in [`../application`](../application).

## Live: `us-east-1/`

Nine CloudFormation stacks from seven files. The first three are CostLens, deployed in this order. Nothing else in this folder is deployed.

| # | Stack | File | Creates | Deploy it again when |
|---|---|---|---|---|
| 1 | `costlens-lake` | [`us-east-1/costlens-lake.yaml`](us-east-1/costlens-lake.yaml) | The data: 5 buckets, CUR 2.0 and Cost Optimization Hub exports, Storage Lens, tables, Athena workgroup, daily refresh | A data source or table changes |
| 2 | `costlens-build` | [`us-east-1/costlens-build.yaml`](us-east-1/costlens-build.yaml) | The image repository and the image build | The way images are built changes |
| 3 | `costlens` | [`us-east-1/costlens-app.yaml`](us-east-1/costlens-app.yaml) | The site: API Gateway, 2 functions, sign-in, state bucket, hourly job, alerts, budget. Since 29 December 2026 also the safety net for records: the `costlens-records` table (second copy, 35 days of point-in-time recovery, daily backups kept 90 days), the locked `costlens-journal` bucket (every change for a year) and its function. Also the `costlens-rules` table: every Optimize rule of every cloud, edited by the CostLens team only (`RuleEditors`) | Settings, permissions or the released image change |
| 4 | `costlens-testbed` | [`us-east-1/costlens-testbed.yaml`](us-east-1/costlens-testbed.yaml) | Development only: small real workloads so the bill has teams, tags and waste to show. About 21 USD a month | The test workloads change. Delete it to stop the cost |
| 5 | `costlens-audit` | [`us-east-1/costlens-audit.yaml`](us-east-1/costlens-audit.yaml) | The organisation trail for every account and Region, its bucket (kept 400 days) and the two tables CostLens searches | An account joins the organisation: add it to `Accounts` |
| 6 | `demo-shop`, `demo-events`, `demo-notify` | [`us-east-1/costlens-testbed-apps.yaml`](us-east-1/costlens-testbed-apps.yaml) | Development only, created on 20 December 2026: three small serverless applications (12 functions, 8 tables, 3 buckets, a queue, a topic, hourly schedules) so Govern has more resources of each kind, with a few deliberate outliers. One file, one stack per application (parameter `App`). Under 1 USD a month for all three | The test applications change. Delete the three stacks to stop the cost (empty the buckets first) |
| 7 | `costlens-k8s` | [`us-east-1/costlens-kubernetes-test.yaml`](us-east-1/costlens-kubernetes-test.yaml) | Development only, created on 24 December 2026: one EKS cluster (2 t3.small nodes, 4 add-ons in their own namespaces) so the bill has Kubernetes pod rows, and a CodeBuild job that installs the CostLens collector with Helm (cluster admin only while `InstallerAccess` is `on`). About 3.50 USD a day; meant to live a few days | Delete it once the Kubernetes page is checked against the bill |

The agents (Coordinator, Visualize, Optimize and Operate) have no resources of their own here. They run inside the site's function.

## Every account: `all-accounts/`

[`all-accounts/costlens-read-role.yaml`](all-accounts/costlens-read-role.yaml) creates the role `CostLensReadOnly`. Administrators and the
CostLens functions in the payer account are trusted to use it. It shows resources and settings; it cannot change anything or read stored data,
secrets or logs. The payer account has it as the stack `costlens-read-role`. production-1, production-2, staging-1 and staging-2 get it from the StackSet
`costlens-read-role`, created on 16 December 2026 with trusted access between CloudFormation and Organizations. New accounts are not added on their own. The site's function may assume it since 16 December 2026 (What-if checks). The four new accounts do not have the role yet: AWS answers that they are not activated for its services.

## A customer's account: `customer/`

For a company whose data stays in its own account while CostLens runs in ours. Written on 20 December 2026; not deployed yet.

| Where it runs | File | Creates |
|---|---|---|
| The customer's account, us-east-1, once | [`customer/customer-account.yaml`](customer/customer-account.yaml) | 4 buckets, the CUR 2.0, Cost Optimization Hub, Compute Optimizer and Storage Lens exports, a step that turns on Cost Optimization Hub and Compute Optimizer, a daily start of the Compute Optimizer exports, and the read-only role. Only our roles for that customer may read the buckets or use the role, and the role opens only with the external ID |
| Our account, same Region | [`customer/costlens-customer-lake.yaml`](customer/costlens-customer-lake.yaml) | Glue database, Athena workgroup, results bucket and the daily registration of the customer's new data |
| Our account, same Region | [`us-east-1/costlens-app.yaml`](us-east-1/costlens-app.yaml) with `CustomerAccountId`, `ExternalId` and `SecondFactor: ON` | The site for that customer. Billing and live reads go through the customer's role. Buying is off |

Order: build stack, customer stack (the customer runs it), customer-lake stack, then the site stack. The stack names in our account must
start with the `CostLensRolePrefix` given to the customer, because their bucket policies and role trust only roles that start with it.

## Which change needs what

| You changed | What to deploy |
|---|---|
| `application/costlens/**` or `application/Dockerfile.cloud` | Build an image from the commit, then set `ImageTag` on the `costlens` stack |
| `application/tests/**` or `application/docs/**` | Nothing |
| `infrastructure/us-east-1/<file>.yaml` | Update that one stack |
| Anything else in `infrastructure/` | Nothing |

`ImageTag` is the first 7 characters of the Git commit, so the stack always shows which code is running. Steps, rollback and daily
operation are in the [runbook](us-east-1/RUNBOOK.md).

## Not deployed

| Folder | Status |
|---|---|
| [`agentcore/`](agentcore/README.md) | Optional. Scripts that run the agents as separate AgentCore runtimes on an existing data lake |
| [`retired-eu-central-1/`](retired-eu-central-1/RUNBOOK.md) | Deleted from AWS on 15 December 2026. Reference only, do not deploy |
| `tests/` | Checks on the templates and policies in this folder |
