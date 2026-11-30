# Documentation index

New Optimize service coverage: [reviewed checks, AWS sources and implementation limits](OPTIMIZATION_COVERAGE.md).

Current application release: 30 November 2026; see the [UI release record](UI_DESIGN.md).
The workflow foundation was released on 17 November 2026. Start with the
[FinOps workflow runbook](FINOPS_WORKFLOW.md) for current capabilities, authorization,
source/worker configuration, validation boundaries and rollback. The earlier guides
below retain historical details; the workflow runbook supersedes their older
statements that workflow, native adapters or scoped authorization are unimplemented.

## What is running

The existing synthetic hosted installation uses AgentCore chat, authenticated MCP and scoped Athena queries
over synthetic Parquet in S3. Five export buckets hold CUR, COH, Compute Optimizer, Trusted Advisor and Savings Plans.
Storage uses a labelled synthetic MCP fixture, not an export bucket. No real customer billing is connected.

The common model retains 50 source records and presents 29 canonical opportunities. The validated Optimize report
has 26 findings and a $3,272.06 monthly counted estimate. These represent different layers; do not combine their
numbers. October's synthetic unblended bill is $18,561.93.

Optimize has service tabs, phase filters, filtered monetary summaries and expandable evidence, confidence, risks
and plans. Its report is calculated from the verified S3 snapshot and republished with the tools deployment;
it is not recalculated from Athena on every page visit. The new Actions dashboard owns
review decisions and engineer-recorded implementations; infrastructure changes remain external.
Governance is now connected through Operate using published synthetic policy checks
and draft guardrails. Anomalies, budgets and forecasting use native AWS billing APIs in the cloud UI.

## Guides

| Guide | Covers |
|---|---|
| [FinOps workflow](FINOPS_WORKFLOW.md) | Complete internal workflow, native adapters, signed identity, scoped permissions, worker, tests and release procedures |
| [AWS onboarding](AWS_ONBOARDING.md) | All-enabled setup wizard, source registration, AWS/export validation, readiness gates and installation prerequisites |
| [Cloud governance](CLOUD_GOVERNANCE.md) | Connected Govern page/chat, policy-source limits, read-only drafts and live verification |
| [Deployed module agents](DEPLOYED_MODULE_AGENTS.md) | Separate AWS runtimes, scoped roles, live tracing/evaluations, rollout and verification |
| [Module agents](MODULE_AGENTS.md) | Locally implemented coordinator and three bounded specialists; deployment status and next stages |
| [Agent evaluations and tracing](AGENT_EVALS_TRACING.md) | Offline release gates, content-free traces, AWS exporter and live rollout requirements |
| [Cloud UI](CLOUD_UI.md) | Chat/dashboards, service tabs, report refresh, configuration, releases and rollback |
| [Scoped Athena / MCP / AgentCore](SCOPED_ATHENA_AGENTCORE.md) | Query boundaries, IAM, tools, runtime and live checks |
| [Common database](COMMON_DATABASE.md) | Resource identity, deduplication, alternatives, evidence and refresh rules |
| [Synthetic S3 pilot](SYNTHETIC_S3_PILOT.md) | Parquet schemas, publishing/fetching, source markers and checksums |
| [Local AWS CUR adapter](LOCAL_AWS_CUR.md) | CSV/gzip adapter and unsupported native manifest/Parquet ingestion |
| [AWS platform design](AWS_DATA_PLATFORM.md) | Source contracts, proposed production architecture and acceptance gates |
| [Architecture](ARCHITECTURE.md) | Original local architecture with links to the deployed cloud extension |
| [Data contracts](DATA_CONTRACTS.md) | Implemented fixture and agent-state contracts |
| [Security](SECURITY.md) | Implemented controls and remaining production requirements |
| [Roadmap](ROADMAP.md) | Current implementation versus future native production onboarding |
| [AWS operations runbook](../deploy/aws/RUNBOOK.md) | Original hosting bootstrap; links to current release procedures |

## Operational records

Current deployment identifiers, destinations, release commands, rollback containers and smoke-check references
are saved in ignored `var/` JSON files. They are local operational records, not version-controlled configuration.
The host also retains root-only release metadata and stopped rollback containers; the persistent `/data` database
is preserved. Do not put credentials into docs, deployment state or Git.

Relevant scripts: `publish-synthetic.ps1`, `fetch-synthetic.ps1`, `deploy_scoped_pilot.py`,
`check_scoped_pilot.py`, `release_cloud_ui.py` and `check_cloud_ui.py`, all under `deploy/aws/`.
For an updated Optimize snapshot, fetch registered sources into a new local folder and run
`deploy_scoped_pilot.py --code-only --data-root <that-folder>` after validation and AWS authorization.
UI changes need a new immutable image tag and the reversible release script described in the cloud UI guide.

## Quick triage and architecture library — 30 November 2026 release

[UI design refresh](UI_DESIGN.md) records the shared visual system, responsive
layouts, keyboard navigation and local browser verification across the application.
This refresh is deployed to the existing synthetic pilot.

[Company and product context](COMPANY_PRODUCT_CONTEXT.md) extends this library with
versioned product requirements, linked diagrams and read-only account discovery.
See its setup and validation boundaries before enabling live collectors.

[Reviewed diagram interpretation and AgentCore Memory](DIAGRAM_MEMORY.md) adds
optional background interpretation, an editable review step, isolated product
memory and current-context handoffs to agents. Its code is deployed; automatic
interpretation and remote product memory remain disabled pending live configuration
and validation.

[Quick triage and architecture context](TRIAGE_AND_ARCHITECTURE.md) adds saved
assessments before deeper investigations and a scoped library for product, shared
network and multi-account diagrams. These additions are included in the 30 November
application release; the older ledger below describes the previous pilot baseline.

## Verification ledger and remaining work

The cloud app baseline passed 547 non-browser tests and three browser flows. The Optimize restoration passed
83 focused tests. The later service-tab change passed 17 relevant tests, including browser service switching and
exact-money reconciliation. Hosted checks verified RDS filtering, an empty S3 recommendation state, chart totals,
the Optimize estimate and one chat-to-evidence flow. These are recorded runs, not a claim that the whole latest
suite was rerun after every small UI change.

Native adapters, scoped workflow permissions, durable application state, scheduled normalization
and internal Actions are implemented. Production validation against customer deliveries, real
storage telemetry and hourly eligible-demand evidence remains pending. Legacy aggregate screens
that cannot enforce team scope fail closed. High availability is outside the single-host release.
Source buckets in production will be supplied by the customer with read-only access and a scoped Athena workgroup;
derived state and query-result destinations require explicit configuration.

The UI refresh, triage, company/product context and supporting architecture code
are pushed to `feature/investigator-agent` and deployed to the synthetic pilot.
Customer discovery, live automatic diagram interpretation and remote product-memory
validation remain pending. Separate customer deployment scaffolding is still local
work and is not part of this application release.
