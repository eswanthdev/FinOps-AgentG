# AWS onboarding wizard

Open **Workspace → AWS onboarding**. All application modules are enabled by
default; there is no module-selection step. Existing deployment release flags and
user authorization remain in force. Module availability is distinct from evidence
readiness: missing data does not establish compliance or verified savings.

## Customer flow

1. **AWS connection:** enter the deployment account, region, expected billing
   account IDs, Athena workgroup/database/CUR table and exact table/results locations.
2. **Export buckets:** register exactly one authoritative CUR export and up to nine
   additional native recommendation or business-metric sources. Each source has an
   explicit bucket/prefix, provider type and freshness expectation. Compute Optimizer
   supports completed-export-job discovery as well as supported manifest deliveries.
3. **Validation:** save and run checks. The existing host worker reads the persisted
   job; the browser may be closed and reopened. Each check reports its result and a
   correction. Restart validation queues a new version; obsolete jobs cannot approve
   edited configuration. Athena validation can incur a small query charge.
4. **Finish:** becomes available only after all required checks pass. Activation
   registers sources with the running worker and queues ingestion. It does not
   require a worker restart. The previous active configuration remains in service
   while a replacement draft is being validated.

## Validation and readiness contract

The wizard checks:

- STS identity against the deployment account, using the actual worker credentials.
- Compatibility with existing source registrations and the authoritative CUR export.
  A customer with a different account or billing export needs a separate installation
  or an operator-reviewed migration; the wizard cannot erase or replace tenant data.
- Bounded discovery of the latest completed provider delivery. Manifest freshness,
  every referenced object's readability/decryption, object identity and consistent
  versions are checked by the existing native adapters. New invalid deliveries cannot
  fall back to an older valid delivery to claim readiness.
- Native CSV/gzip/Parquet schema and rows, using the real ingestion adapter against
  an isolated in-memory SQLite database. Validation does not publish findings or
  replace billing periods in the application database.
- Expected CUR account coverage and billing observation freshness. Empty, missing
  or stale evidence remains **Waiting for data**. Unsupported schemas, denied access,
  inconsistent deliveries and scope conflicts remain **Needs attention**.
- A read query against the registered CUR table through the existing scoped Athena
  backend: exact external-table location, allowed partition locations, enforced
  workgroup output, expected result-bucket owner, encryption, a scan cutoff no greater
  than 10 MB, a 30-second query deadline and successful result retrieval.

Customer source buckets are never written to. Athena results and application
publication must use separate application-owned buckets. Validation does not create
exports, IAM roles, Glue tables, partitions, workgroups, paid telemetry or resources.

Checks expire after at most 24 hours, or earlier when a validated export becomes
stale. Finish rejects expired results. The worker revalidates activated connections
when their checks expire; matching successful configurations return to **Ready**.
Failed checks preserve active sources and prior evidence. Existing ingestion and
governance freshness rules continue to determine whether evidence can be used.
Waiting or failed validation checks are retried hourly by the worker, so an arriving
export or corrected permission can be picked up without resubmitting the wizard.
An initial successful connection still requires the administrator to select Finish.

**Ready means the registered data connection passed these checks.** It does not
certify every module's API permissions, Bedrock access, forecasting availability,
financial reconciliation, finalized billing, telemetry coverage or realized savings.
These retain their existing feature-specific availability and verification rules.
Ingestion/publication runs after activation; it is not implied to have finished when
the connection first becomes ready.

## Installation prerequisites

This wizard runs inside the existing per-customer installation. CloudFormation
bootstrap, IAM provisioning and cross-account role creation remain deployment work.
It uses the host worker's IAM role (or the operator's configured local AWS profile);
the browser accepts no access keys, arbitrary role ARNs, endpoints or SQL.

- Run the application and `workflow-worker` against the same persistent database.
- Give the worker scoped STS/S3/KMS/Glue/Athena access to the registered sources and
  output destinations. The worker must be able to start, inspect, stop and retrieve
  results for queries in the registered workgroup.
- Configure native exports in the schemas supported by `costlens/ingest/native.py`.
  This release retains its existing native-adapter limits (100 files, 200,000 rows,
  128 MiB per delivery). Onboarding additionally bounds discovery to 100 deliveries;
  larger exports require narrowing or extending the ingestion architecture.
- For a hosted installation, set `COSTLENS_ATHENA_SCOPE` on the worker to the same
  operator-managed scope deployed to the specialist tools. Account scope, region,
  database, workgroup, CUR table/location and results location must match the wizard.
  This is a configuration consistency check, not remote attestation of a Lambda's
  current environment. The wizard never rewrites deployed AgentCore/MCP scopes.
- Existing collector/API roles remain deployment-managed. Storage Lens stays on its
  CloudWatch-backed collector and is not offered as an export source.

Only an authenticated installation administrator with unrestricted account access
and no team restriction can read or change onboarding. Viewers/operators and scoped
administrators are denied by the API. Hosted authentication uses the existing signed
ALB identity checks. All mutations require a record version and idempotency key and
are recorded in the existing SQLite revisions and audit tables.

## APIs and persistence

| Endpoint | Purpose |
| --- | --- |
| `GET /api/workflow/onboarding` | Saved draft, check results, job progress and all-enabled module list |
| `POST /api/workflow/onboarding/save` | Validate and save configuration; invalidate previous checks |
| `POST /api/workflow/onboarding/validate` | Queue durable validation for the saved version |
| `POST /api/workflow/onboarding/finish` | Activate the same successfully validated configuration |

POST bodies require `version` and `request_key`; only `save` accepts `config`.
The server owns status, check results, expiry and activation. Configuration and
results live in versioned `onboarding` objects; the last activated source settings
live in `onboarding_active`. The existing `wf_jobs` leases and bounded retries apply.

## Verification

`tests/test_onboarding.py` exercises actual native parsing with fake AWS services,
authorization, destination isolation, duplicate submissions, stale versions,
incomplete/stale/unsupported deliveries, account mismatch, query restrictions,
restart persistence and activation. `tests/test_onboarding_ui.py` covers the actual
save/queue APIs, readiness controls, permission explanations and mobile layout.

Tests do not establish deployment or customer-source validation. Live checks must
be run in the customer installation using the intended runtime role and buckets.

Local verification on 23 November 2026 passed 91 selected onboarding, workflow,
Athena, server and browser checks. The separate Commitments browser test fails in
its existing `wait_for_function` helper under the application's CSP; the failure was
also reproduced with the onboarding script disabled. That unrelated test is excluded
from this count. Mobile layout checks include component bounds, not only page width.
