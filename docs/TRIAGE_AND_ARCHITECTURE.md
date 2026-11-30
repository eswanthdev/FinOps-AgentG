# Quick triage and architecture context

The [company/product context stage](COMPANY_PRODUCT_CONTEXT.md) extends the library
below with product-linked diagrams, requirements and a separate read-only AWS
discovery view. The earlier image-upload behavior and authorization remain in place.

Deployed to the existing synthetic pilot from `feature/investigator-agent` on
30 November 2026. Customer-data validation and live diagram interpretation remain
pending. See the [UI release record](UI_DESIGN.md) for release evidence.

## Quick triage

Choose **Quick triage** on an Optimize finding, a resource, an Action, or a result
under **Govern → Continuous policies**. Operators save a versioned assessment;
viewers get a read-only preview. Saved assessments are available in **Actions →
Triage**. The first release is user-triggered; automatic alert triage, anomaly
subscriptions and adaptive background investigations are not implemented here.

The assessment checks current resource observations, freshness, failed deliveries,
source blockers, policy versions, exceptions and related Actions. It distinguishes:

| Outcome | Meaning |
|---|---|
| Needs evidence | Observations are unavailable, stale, incomplete or inconsistent. |
| Investigate further | A provider proposal, alternative or resource needs more analysis. |
| Ready for review | The finding can be reviewed by an engineer; no implementation approval is implied. |
| Already tracked | Related Actions exist; review them before opening more work. |
| Monitor | The current recorded policy result is compliant or covered by an unexpired exception. |

Missing benefit is **unknown**, never zero. Counted monthly estimates and unverified
provider claims remain distinct from realized savings. Priority uses only the
available monthly estimate: high at `COSTLENS_TRIAGE_HIGH_MONTHLY_USD` (default USD
1,000), normal below it, unknown without an estimate. This is a configurable queue
heuristic, not incident severity, an AWS recommendation or a measured financial result.
Triage does not assign, approve, dismiss, change compliance or execute infrastructure.

Quick triage itself makes no model calls. It reads existing application evidence;
legacy findings may require the existing published-report read. It does not collect
new configuration, run Athena scans or enable telemetry. Use the existing refresh
controls when evidence is missing.

Opening a saved assessment rechecks its supporting evidence. Changed resources,
policy evaluations, Action revisions, expired observations and matching architecture
changes invalidate the assessment. Disappearing findings do not establish resolution.
Previous revisions are retained. Mutation requests use idempotency keys and version
checks. Account/team scope is enforced again when saved evidence is read.

**Investigate further** rechecks freshness, records an explicit handoff request and
opens a separate conversation in the existing Bedrock/AgentCore investigator. It
passes resource/account identifiers and bounded, quoted architecture notes. The
existing tool permissions, grounding checks and model budgets remain authoritative.
The triage record marks the handoff *requested*, not completed; results and traces
remain in the existing conversation/Agent runs workflow. The existing aggregate chat
restriction still applies to account/team-limited users, who can use scoped triage
but cannot launch that chat. No model-enabled runtime means no deep-investigation
button. Customer or paid-model validation must be performed separately.

## Architecture library

Open **Workspace → Architecture**. Add:

- Product/application architecture.
- Shared network and traffic-path diagrams.
- Organization/multi-account architecture.

Each entry has a title, owner, covered AWS account IDs, optional team/service/resource
scope, dependency notes, last review date and review interval. Upload PNG, JPEG,
WebP or PDF files up to 5 MiB, provide an HTTPS document link, or both. Images preview
inside the app; PDFs download as attachments. External links are never fetched by
the server. SVG/HTML uploads and embedded credentials in links are rejected.

An operator can edit, replace or archive a reference. Every change creates an audit
revision with optimistic concurrency checks. File bytes are content-addressed in the
persistent SQLite database (`wf_files`, migration 2), so existing transactional
database backups include the diagrams. Raw uploads do not enter workflow S3
publication, investigation tools or request-history JSON. Only the separately
enabled diagram interpretation worker sends the original bytes to its configured
Bedrock model. Retained file versions remain in backups; this release does not
provide a file garbage collector.

A diagram is visible only when the reader has access to **every account it covers**
and its team scope. File downloads enforce the same checks and use `no-store`.
An account-scoped user cannot see an organization-wide diagram by knowing its ID.

Matching, unarchived references appear in triage according to account, service and
optional resource identifiers. The first 10 matching documents are shown with a
truncation notice. Product names organize the library; they do not infer resource
ownership. Overdue reviews are explicit. Diagrams and notes are authored reference
context, not current AWS topology or proof of savings/compliance. Image/PDF contents
can now be interpreted by the separately enabled
[diagram interpretation worker](DIAGRAM_MEMORY.md). Human-reviewed interpretations
are versioned documentary evidence, with their source references retained in saved
triage. A handoff includes up to three bounded note excerpts within the investigator's
2,000-character question limit. A product-selected agent request also receives the
current reviewed product context through an authenticated, scope-checked tool.

## API and release controls

- `GET /api/workflow/triage/preview?source=...&source_id=...`
- `GET /api/workflow/triage` and `GET /api/workflow/triage/{id}`
- `POST /api/workflow/triage` and `POST /api/workflow/triage/{id}/handoff`
- `GET/POST /api/workflow/architecture` and `/api/workflow/architecture/{id}`
- `GET /api/workflow/architecture/{id}/file`

Add `triage` and `architecture` to `COSTLENS_WORKFLOW_STAGES` when an installation
uses an explicit stage allow-list. They are included when all stages are enabled.
The overall `COSTLENS_WORKFLOW_ENABLED` flag still applies. Deploy a new immutable
application image after a transactional backup. This release does not require a new
AgentCore runtime or new AWS permissions. Rollback must retain the expanded database
or restore a tested backup; older code ignores the additive tables/objects.

## Validation

`tests/test_triage.py`, `tests/test_architecture.py` and `tests/test_triage_ui.py`
cover financial grounding, missing/stale/incomplete evidence, source disappearance,
scope changes, duplicate requests, concurrent edits, restart persistence, governance
reevaluation, scoped downloads, upload validation, matching architecture, explicit
handoffs, safe text rendering and desktop/mobile flows. Investigator calls in browser
tests are mocked; no customer AWS resources or paid model calls are exercised.

Local verification on 2026-11-23:

```text
python -m pytest tests/test_architecture.py tests/test_triage.py tests/test_triage_ui.py -q -p no:cacheprovider --basetemp var/triage-final-review-2
36 passed
```

Targeted workflow, coverage, coordinator and server regressions also passed. The
combined run initially reported 129 passed and one failure caused by a browser test
using a CSP-blocked evaluation helper. Replacing that helper with the equivalent
Playwright locator assertion, then running
`python -m pytest tests/test_workflow_ui.py::test_commitments_show_aws_reports_with_selected_filters -q`
passed. The final 36-test feature run above includes two additional architecture
security/backup checks and the saved-triage scope fix.

JavaScript syntax checks and `git diff --check` passed. Desktop and mobile triage
and architecture screenshots were visually reviewed. This is targeted validation,
not a full-suite run or a deployed smoke test.
