# Cloud-connected application

Govern is connected in the latest hosted release. See [cloud governance](CLOUD_GOVERNANCE.md)
for the synthetic policy checks, published report and disabled mutation workflows.

Current AWS release: the hosted app targets the separately deployed
`costlens_coordinator-LWrSxhBsKJ`, with independent Visualize, Optimize and Operate
runtimes. See [deployment and verification](DEPLOYED_MODULE_AGENTS.md).

The hosted app connects chat to AgentCore and dashboards to Athena through authenticated MCP. Export-backed
pilot views use synthetic data. Anomalies, Budgets and forecasting use live AWS billing APIs in the hosting account.
The existing application database keeps conversations, memory, reports, feedback and pins.

Anomalies shows AWS findings, expected and actual spend, impact, and root causes including usage type.
Cost monitors and alert subscriptions are read from AWS. Users can create monitors, rename them, create or
edit alert subscriptions, and submit AWS anomaly assessments. AWS owns detection and notification delivery.
Email confirmation and SNS publishing policies follow AWS requirements. The app can display 7, 30 or 90 days
of anomalies. The current setup supports managed dimensions and customer-managed linked account, tag and
cost category monitors. AWS validates account eligibility and quotas.

The browser calls the authenticated server, which calls Cost Explorer in us-east-1 using the instance role.
Account identity is checked against the configured runtime account. The release option
`--native-anomalies` grants the server the specific CE read, create, update and feedback actions.
Use `check_cloud_ui.py --anomalies` to verify the deployed read path. Mocked tests exercise configuration
changes without creating subscriptions or sending notifications.

Budgets reads existing AWS cost, usage and other budgets, including actual and forecasted balances. Users can
create cost, usage, reservation and Savings Plans budgets, update their settings, and delete a budget by
confirming its exact name. Advanced settings supports fixed, planned (12 monthly or 4 quarterly periods),
historical moving-average and forecast-based automatic limits, recurring/custom periods and active dates.
Coverage/utilization budgets use AWS's fixed 100% base; configure target percentages with actual alerts.
AWS may reset calculated balances while refreshing an updated budget. Auto-adjustment eligibility and
available history remain controlled by AWS.

Updates preserve sections not selected for editing and reject stale revisions. The editor handles both
modern metric/filter expressions and legacy cost inclusion flags/filters without silently converting or
discarding them. Scope rules support dimensions, tags, cost categories and product attributes with nested
all/any/exclude groups. Legacy filters keep their exact AWS keys and values. Billing views are restricted
to ARNs in the hosting account. Product attribute and budget-type filter restrictions are validated by AWS.

Actual and forecast alerts support thresholds, email recipients and an SNS topic in this account. Existing
alert thresholds and individual recipients can be edited, added or removed. Recipient edits check the current
alert revision, enforce recipient counts and keep at least one subscriber. AWS delivers notifications and
enforces its confirmation, topic-policy, eligibility and quota requirements. No automatic budget actions run.

The Forecasting tab calls Cost Explorer GetCostForecast or GetUsageForecast with daily or monthly granularity,
an end date and prediction confidence. Optional service, linked account, region and usage-type filters apply
to creation and forecasts. Usage requires one usage type and, for budgets, an explicit AWS unit. The app
displays AWS totals and prediction bounds. Insufficient history produces AWS's unavailable response without
a local estimate. This UI bounds daily forecasts to 90 days and monthly forecasts to one year.

Native billing routes are authenticated and use the server role in the verified hosting account. AWS clients
use us-east-1; no AWS credentials reach the browser. `release_cloud_ui.py --native-budgets` grants ViewBudget,
account-scoped ModifyBudget and GetCostForecast/GetUsageForecast. It does not grant budget actions. Native
budget state lives in AWS, while the app records successful mutations in its existing audit log. Settings use
`POST /api/budgets/settings`; individual recipients use `POST /api/budgets/subscribers`. Advanced creation uses
the existing create route with a `settings` payload. Each write performs one AWS mutation, so a recipient
edit cannot partially replace an entire notification. These routes
call AWS directly without model requests; the export-backed AgentCore/MCP flows remain separate.

Run `check_cloud_ui.py --budgets` for live reads and one forecast request. Adding `--budget-lifecycle` creates
a uniquely named temporary budget without alerts, changes its limit and deletes it, leaving existing budgets
untouched. Mocked API and Chrome tests cover limit preservation, stale revisions, confirmation, alert creation,
forecast responses and unavailable history. `--advanced-budgets` checks planned and automatic limits,
custom dates and all six budget types using temporary budgets without alerts, then verifies cleanup and
unchanged pre-existing settings. No live recipient notification is sent during smoke checks. Budget actions,
SNS topic policies and billing-view creation are separate AWS administration features, not budget settings.

Implementation follows the [AWS Budget schema](https://docs.aws.amazon.com/aws-cost-management/latest/APIReference/API_budgets_Budget.html),
[auto-adjustment options](https://docs.aws.amazon.com/aws-cost-management/latest/APIReference/API_budgets_HistoricalOptions.html),
[filter expressions](https://docs.aws.amazon.com/aws-cost-management/latest/APIReference/API_budgets_Expression.html) and
[subscriber updates](https://docs.aws.amazon.com/aws-cost-management/latest/APIReference/API_budgets_UpdateSubscriber.html).

Verified on 11 November 2026: 27 focused native billing, cloud API and Chrome tests passed. Hosted release
`native-budgets-20261111-v1` deployed successfully with tracing and the existing coordinator retained. The
live check read the existing `costlens-demo` budget, returned a daily unblended-cost forecast for the next
30 days, and created, updated and deleted a unique temporary budget without alerts. Cleanup was verified;
the existing budget was not modified. The anomaly read and existing dashboard/optimization checks also
passed. Verification command: `dee87a12-9143-4c8a-a275-f87aa398d7c3`. No live alert was sent by these tests.

Advanced settings verified on 12 November 2026: release `advanced-budgets-20261112-v3`, digest
`sha256:dfae51f773752fe2f10cbf17851e6811e5f8f15afd9a8ee2a25db6dbab4e6e8c`. The 24 budget API and browser
checks passed, including responsive layout, stale edits and scope preservation. Live command
`373e3a81-7763-433c-90b8-20b9de1b042b` passed monthly and quarterly plans, both auto-adjustment methods,
custom dates, conversion back to fixed limits, usage, RI utilization/coverage and Savings Plans
utilization/coverage. All six temporary budgets were deleted; pre-existing budget revisions were unchanged.
The hosted forecast and existing export-backed dashboard checks also passed. Recipient changes were tested
with a fake AWS client, without sending live notifications.

AWS-specific request normalization: only one of BudgetLimit, PlannedBudgetLimits or AutoAdjustData is sent.
Describe responses can contain a calculated BudgetLimit alongside the selected method, so that calculated
limit and nested auto-adjustment output fields are removed before updates. Coverage/utilization uses unit
`PERCENTAGE`, displayed as `%`, with a 100 base and actual, below-target alert defaults. Revision checking
excludes AWS-calculated amounts and timestamps but includes the editable budget configuration.

```text
Browser -> existing proxy-protected HTTP app
  chat -> Coordinator -> scoped specialist runtimes -> MCP -> bounded evidence tools
  chart/filter/status -> Coordinator -> owning specialist -> MCP -> Athena (no model call)
  personal/workspace state -> existing persistent application database
  anomalies/budgets/forecasts -> native Cost Explorer and AWS Budgets APIs
```

## Configuration

`COSTLENS_BACKEND=cloud` selects this path. `COSTLENS_AGENTCORE_RUNTIME_ARN` identifies the one registered runtime.
The server uses its AWS role; the browser receives no AWS credentials. Local development may set
`COSTLENS_AWS_PROFILE=costlens-demo`. The default backend remains local.

```powershell
$env:COSTLENS_BACKEND = 'cloud'
$env:COSTLENS_AGENTCORE_RUNTIME_ARN = '<registered-runtime-arn>'
$env:COSTLENS_AWS_PROFILE = 'costlens-demo'
python -m costlens serve --db var/cloud-ui-state.sqlite --port 8765
```

Install the optional `cloud` dependency group for the AWS SDK. Dashboard responses preserve the existing chart,
table and filter contract, with exact money conversion and Athena query IDs. Missing days are not filled with
zero and billing finality remains unknown. Variance charts do not yet include resource-level drivers.

## Behaviour

- The top bar shows `AI-assisted · Cloud` and `Synthetic data`.
- Cost investigations automatically open their first evidence query as an adjustable dashboard.
- Filters, saved dashboards, CSV data and saved-report refreshes use the cloud result path.
- Optimize restores the original summary cards, phase tabs, expandable evidence, confidence, risks and action plans.
  Its validated estimates are calculated from the verified S3 export snapshot and published with source checksums.
  The common deduplicated source view remains available separately. Planning/implementation mutations are still disabled.
- The server passes only the requesting user's bounded recent history and saved preferences to the runtime.
- Govern uses the published synthetic report and authored guardrails. Anomalies and Budgets use native AWS
  billing APIs with explicit live-data labels. Legacy local fixture mutations remain blocked in cloud mode.
- Cloud failures show errors. No local billing dataset is silently substituted.

The runtime has no durable personal state. The app checks its existing monthly token limit before model requests.
Direct operator invocation of the runtime bypasses app-level workflow controls and should remain restricted.

## Hosted release and rollback

`Dockerfile.cloud` runs the UI as a non-root user and serves the existing database without generating fixtures at
startup. The server role gains scoped runtime invocation and the enabled native billing API permissions,
without raw S3 or Athena access. Cognito, HTTPS and the load-balancer-only inbound network rule remain in place.

`deploy/aws/release_cloud_ui.py` deploys a previously published immutable image through Systems Manager. It
preserves `/data`, retains the previous stopped container and automatically rolls back if cloud-status checking
fails. Actual release IDs and rollback names are in ignored `var/cloud-ui-release.json`. Original container
metadata is saved in a root-only `/var/lib/costlens-deployments/<release>/` directory on the host.

To roll back, stop and retain the new container, rename the recorded rollback container to `costlens` and start
it. Do not delete the data directory. The previous image and container have not been removed.

## Verification on 6 November 2026

- 547 non-browser tests and three cloud browser flows passed.
- Chrome verified chat/chart rendering, pinning, report refreshes, source labels and disabled navigation using a
  fake transport, with no paid AWS calls.
- Live app status and dimensions returned the scoped S3 source metadata and eight services.
- Hosted `/api/query` returned the synthetic October bill of $18,561.93 with eight chart series.
- Hosted `/api/opportunities` returned 29 common opportunities.
- A paid hosted chat smoke check answered: "Our total unblended AWS cost in October 2026 was $18,561.93. This is
  synthetic data." Opening its evidence through `/api/query` returned the same amount.

The hosted smoke command is recorded in `var/cloud-ui-check.json`. Run read/query checks with
`python deploy/aws/check_cloud_ui.py --profile costlens-demo`. Adding `--model` runs one explicitly approved
paid chat investigation and verifies its evidence chart.

Production native schemas, managed workflow state, per-user resource authorization and the remaining FinOps
modules still need separate work. This release is the live synthetic pilot.

## Optimize restoration

The initial cloud UI reduced Optimize to a bare list. The richer original layout is restored using a deterministic
report built by `costlens/ingest/optimization_report.py` from freshly fetched, checksum-verified S3 Parquet files.
It uses the existing optimization pipeline and overlap rules, yielding 26 findings and the $3,272.06 monthly
counted synthetic estimate. The common source database still contains 29 canonical source opportunities; these
are a different layer and are not added to the validated total.

The application-only `dashboard_optimization` MCP tool serves the published report, checks its account/source
locations against the configured workspace, and refuses it outside synthetic mode. No new model tool or source
write permission is introduced. The page shows the source snapshot time explicitly. Rebuild/redeploy the report
when source snapshots change; it is not recomputed from Athena on each page request.

Planning decisions and implementation recording remain unavailable in cloud mode, and their buttons are not shown.
The restored page was checked in Chrome, including phase filtering, expandable evidence/calculation sections and
the absence of unavailable mutation controls. The focused UI/report/optimization suite passed 83 tests.

## Service tabs

Optimize now offers All services, EC2, EBS, RDS, S3 and any additional services represented in the report, including
Savings Plans. A service selection resets the phase to All, filters recommendations and recalculates the monetary
summary with the existing exact-money rules. Phase tabs then narrow that selected service. EBS recommendations
are separated from EC2 even though their billing product is EC2. Services without recommendations display an
explicit empty state; no findings are generated to fill a tab. Report-wide source-quality checks remain labelled
as report-wide. Read-only cloud workflow controls are unchanged.
