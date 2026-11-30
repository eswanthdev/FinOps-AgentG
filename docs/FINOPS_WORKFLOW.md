# FinOps workflow: single-host release

Branch: `feature/investigator-agent`. The authenticated application owns decisions,
reviews, history and versioned evidence in SQLite on the existing persistent EC2
volume. Coordinator, Visualize, Optimize and Operate remain stateless AgentCore
runtimes with scoped read-only MCP tools. Customer source buckets and infrastructure
stay read-only. Engineers apply resource changes and commitment purchases externally.

## Implemented capabilities

Released extension: [Quick triage and architecture context](TRIAGE_AND_ARCHITECTURE.md)
adds scoped assessments, explicit investigation handoffs and versioned diagram
references. These extensions and the [UI refresh](UI_DESIGN.md) were deployed to
the existing synthetic pilot on 30 November 2026. Customer-source validation and
activation of optional diagram interpretation/product memory remain pending.

| Stage | Application capability | Evidence boundary |
| --- | --- | --- |
| Foundations | Native source registrations, exact money, RI/SP amortization, CE reconciliation, durable refresh jobs, signed ALB identity, role/account/team checks and checked backups | Customer-native deliveries and Athena schemas still require validation |
| Actions | Overview, Work queue, Savings, Activity; assignment, bulk assignment, due dates, priorities, plans, reviews, comments, deferral/dismissal | Closure cannot verify savings |
| Savings | Local/Athena providers, baseline/post-change observations, usage/rate/credit/commitment attribution and assessment history | Final billing and matching current configuration are required |
| Resources | Search, canonical identities, spend queries, facts/provenance, relationships, related work/policies, configuration and metric collectors | Synthetic IDs cannot be sent to AWS; topology cannot establish traffic attribution |
| Governance | English drafts, previews, activation, effective versions, exceptions/expiry, recurring violations and notifications | Missing, failed or stale observations yield unknown |
| Economics | Ordered editable ownership rules, fixed/usage shares, conserved allocation, CSV/S3 business metrics and unit costs | Missing/zero or misaligned denominators are unavailable |
| Commitments | Native AWS evidence, saved demand scenarios, selected optimization Actions and linked reviews | Requires dated hourly eligible demand after existing coverage |
| Change previews | Dashboard/CLI Terraform JSON review, dated AWS prices, proposed guardrail checks and linked Actions | Raw plans/sensitive fields are not retained or sent to models; partial pricing is explicit |
| Agent efficiency | Tokens, tools, latency, scans, failures, feedback, pricing, request budgets and scoped caching | Unknown usage/pricing is not zero; completion is distinct from correctness |

The earlier regression run passed 666 tests with 12 skips. A later focused run
passed 142 tests with two skips. Metering follow-ups passed 100 workflow/agent tests
(two optional telemetry skips) and 108 session/investigator tests. The final Agent
runs compatibility fix passed 68 workflow/session tests. The offline release gate also
exercises every workflow tool through its owning specialist, rejects cross-module
calls and requires trusted identity. These are scripted contract evaluations, not
a claim about live-model answer accuracy.

The synthetic acceptance scenario covers gp2 finding → assigned Action → review →
approval → recorded engineer implementation → gp3 observation → compliant policy
result → measured savings. A billing revision creates another assessment and can
withdraw final verification without losing the earlier calculation.

Release-specific AWS results live in ignored `var/workflow-release.json`,
`var/workflow-cloud-verification.json` and the hosted-verification record. Local
tests alone do not establish deployment or customer validation.

## Verified pilot deployment — 17 November 2026

The signed-in application in the existing synthetic pilot uses the
existing EC2 host and persistent database. The final application image is
`sha256:1c6adef9996c962810f950fcd8adc29ee7de7c877a858e5ee7055c19cb4d760e`;
the deployment starts this resolved local image ID. It is not an ECR publication.
The rollout passed health, transactional backup integrity, worker-job and forged
identity-only request checks. The latter returned HTTP 403. The rollback database
is `/data/workflow-backup-20261117-105728.sqlite`.

AgentCore versions are coordinator 11, Visualize 10, Optimize 9 and Operate 12.
All four runtimes and MCP require trusted access context. CloudWatch contained
correlated `runtime.invoke`, `agent.remote`, `mcp.request` and `tool.execute`
spans for Actions, resource evidence, savings measurements and allocations.
The managed contract evaluator returned PASS for all four checks; this verifies
the traced contracts rather than general answer correctness.

The signed-in pilot checks exercised an assigned synthetic gp2 Action, an English
gp2 policy preview, October allocation conservation and a Terraform gp2-to-gp3
preview. The Action retained its owner, team, comment and revision history after
the final container restart; Agent runs and Agent efficiency loaded successfully.
The preview priced a 100 GiB volume at $11.90 versus $9.52 per month using
dated AWS prices, with excluded usage charges disclosed. No infrastructure change
was applied. The hosted October billing query returned $18,561.93 in synthetic
unblended cost and recorded one tool call and 4,499 Athena bytes scanned.

Native configuration and commitment API reads succeeded. Savings Plans coverage
and utilization returned AWS data-unavailable responses in this pilot; Storage
Lens metrics remain unavailable because publishing is not configured. The worker
publishes synthetic evidence and has no customer-native source registrations yet.
These checks do not establish production compliance or realized savings.

## Identity, access and decisions

Hosted APIs verify the ALB ES256 signature, expiry, expected signer, issuer and
OAuth client. The regional public key comes from a fixed AWS endpoint using a
validated key ID. Identity-only headers are insufficient. Unknown users are denied.
Set server-owned `COSTLENS_ACCESS_POLICY` to a mapping of Cognito subjects:

```json
{"example-subject":{"role":"operator","accounts":["123456789012"],"teams":["platform"]}}
```

Viewer reads; operator manages work; approver also approves and grants exceptions;
administrator also manages policies/configuration. Omit teams for account-wide
access. `all_accounts: true` grants explicit workspace-wide access. Local mode
remains a single-user administrator environment.

Trusted context follows the application → coordinator → specialists → MCP path;
models cannot replace it. Enable `COSTLENS_REQUIRE_ACCESS_CONTEXT=true` on all
runtimes and MCP Lambda after upgrading the calling application. Mutations require
record versions and idempotency keys. Approval binds to reviewed plan/evidence;
material changes revoke it. Agents have no authoritative workflow mutation tools.

Stored workflow records and cache responses enforce account/team scope. Legacy
aggregate screens and billing tools that cannot enforce team scope fail closed.
Multi-account allocation publications are restricted to unrestricted workspace
users. Consider these limits when assigning customer roles; they never silently
broaden access.

## Sources and scheduled work

Installation administrators can register and validate sources through the
[AWS onboarding wizard](AWS_ONBOARDING.md). All modules are enabled by default.
The wizard uses durable worker jobs, checks AWS access and native deliveries,
and requires successful, current validation before activating a connection.

```bash
python -m costlens workflow-worker --db /data/costlens-demo.sqlite --config /data/workflow-config.json
```

Use `--once` for one sweep. Jobs, leases, heartbeats, attempts and error classes are
persistent. Retries are bounded to five attempts. Discovery/normalization are
idempotent. Failed or incomplete refreshes retain last-good facts and withhold
current compliance. This release supports one persistent host.

Example configuration; replace scopes with authorized customer values:

```json
{
  "sources": [{
    "id":"customer-cur", "kind":"cur", "bucket":"customer-cost-exports",
    "prefix":"cur/", "accounts":["123456789012"], "region":"eu-central-1",
    "manifest_suffix":"Manifest.json", "interval_hours":6, "freshness_hours":48
  }],
  "publication": {
    "uri":"s3://application-evidence/workflow/current.json",
    "region":"eu-central-1", "account_id":"123456789012"
  },
  "backup_directory":"/data/backups"
}
```

Kinds: `cur`, `cost-optimization-hub`, `compute-optimizer`, `trusted-advisor` and
`business-metrics`. CSV/gzip and Parquet are bounded by object/file/row/decoded-byte
limits. Manifest references must remain inside their registered bucket/prefix;
ETag/version checks reject mixed or overwritten deliveries. Only one authoritative
CUR export is allowed per database to avoid overlapping period replacement.

Compute Optimizer supports `discovery: "compute-optimizer-jobs"` for completed
existing exports. CostLens does not request new exports. Trusted Advisor input
requires the registered manifest plus stable recommendation/account/resource IDs;
arbitrary console download formats are not all supported.

Native CUR finality requires a closed period with `bill_invoice_id` on every
delivered row. Final reports remain revisable. See [AWS finalized-report guidance](https://docs.aws.amazon.com/cur/latest/userguide/view-finalized-cur.html).
Unsupported amortization or incomplete coverage prevents authoritative totals.
CE reconciliation retains exact differences across equivalent date, account,
currency and unblended/amortized scopes.

Optional worker entries `collectors`, `reconciliations` and `evidence_imports`
schedule observations, comparisons and operator-supplied dated evidence.
`COSTLENS_COLLECTOR_CONFIG` pins accounts/regions and optional account-to-read-only
role mappings. Its optional `storage_lens` map registers bucket-specific CloudWatch
metric definitions. Storage Lens only reads already-published metrics; CostLens
never enables paid telemetry. Missing datapoints or Flow Logs cannot prove inactivity.

The pilot starts with no customer-native registrations and publishes its existing
synthetic reports. Tests exercise native adapters with synthetic deliveries.
Production buckets must be registered and validated separately. Source permissions
are scoped List/Get; publication/query results/backups use application destinations.

## Evidence and calculations

Canonical identity includes workspace/account/region/service/resource. Provider
claims retain source/delivery references; duplicate sources and alternative changes
are not additive. Actions reference immutable evidence instead of independently
copying its authority. Legacy decisions, changes and rules migrate without inventing
historical approvals.

Workflow: Identified → In review → Approved → Implemented → Measuring → Closed.
Deferral/dismissal require reasons. Record external implementation date and notes.
Savings states are Waiting, Provisional, Verified, Partly realized, Not realized or
Cannot verify. The initial method uses up to 14 baseline days and at least seven
subsequent days, separates usage/rate/credits/commitments, attributes overlapping
changes once, and retains calculation inputs and billing generation. Monthly
potential/approved estimates stay separate from measured-window savings.

Editing active governance keeps the previous activated version effective until
the draft is activated. Exceptions bind to an effective version and expire.
Reevaluation can update a linked Action's evidence and revoke approval; it cannot
apply infrastructure enforcement.

Allocation uses exact-money largest remainders and conserves the selected bill.
Business CSV columns: `metric,team,start,end,value,unit`; end dates are exclusive.
Commitment imports need dated residual hourly demand after existing coverage and
validated matching hourly reductions for selected Actions. Monthly rightsizing
savings never substitute for hourly demand.

## Terraform previews and agent costs

```bash
python -m costlens plan-review --file plan.json --region eu-central-1 --aws-prices --profile customer-readonly
python -m costlens plan-review --file plan.json --region eu-central-1 --rates dated-quotes.json
```

Exit 0 means all supported configurations are priced; 2 means partial coverage.
Allowlisted extraction removes secrets, raw addresses and unknown values. Native
prices initially cover Linux/shared EC2 compute, explicit gp2/gp3 EBS, and selected
MySQL/PostgreSQL/MariaDB RDS configurations with gp2 storage. Quotes include dated
components and exclusions. Transfer, licenses, backup and usage-dependent charges
remain separately disclosed. Terraform is never executed.

Request limits default to eight model calls, 24 tool calls and 24,000 tokens across
handoffs, alongside monthly limits. A failed remote call with unknown usage
forfeits remaining allowance without inventing consumed tokens. Cache keys include
trusted scope, query and generation. Operator `model_pricing` imports enable dated
cost estimates; missing pricing remains unknown. Athena scans require query IDs
and bytes from the provider. Shared infrastructure charges are excluded from
precisely attributable model estimates.

## Release and recovery

`COSTLENS_WORKFLOW_ENABLED` gates the family. `COSTLENS_WORKFLOW_STAGES` optionally
selects comma-separated `foundations,actions,savings,resources,governance,economics,
commitments,previews,efficiency`. APIs and navigation honor these flags.

```bash
python -m deploy.aws.release_workflow prepare
python -m deploy.aws.release_workflow status
python -m deploy.aws.release_workflow agents
python -m deploy.aws.check_workflow
python -m deploy.aws.release_workflow ui
python -m deploy.aws.release_workflow status
# After successful signed-in browser verification:
python -m deploy.aws.release_workflow enforce
python -m deploy.aws.check_workflow --verify-traces
```

The helper reuses the existing pilot resources. Source archives are content-addressed;
containers start the resolved immutable image ID. It retains previous container/env,
Lambda package/config and runtime artifacts. A transactional SQLite backup and
integrity check precede migration. Startup/worker failure rolls back the container.
For database restore, stop application and worker, preserve the current database,
restore the checked backup with matching ownership and start the matching image.
Never copy a live SQLite database without the backup API.

Actual customer exports, schemas, access, billing reconciliation and finality remain
pending customer buckets and permissions. Customer telemetry and hourly demand/rate
evidence are required for related investigations and scenarios. Synthetic evidence
cannot establish production savings or compliance. High availability is outside
the accepted single-host budget.
