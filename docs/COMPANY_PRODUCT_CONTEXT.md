# Company context, product architecture and account discovery

This first stage extends the existing Architecture library on
`feature/investigator-agent`. Its application code was deployed to the existing
synthetic pilot on 30 November 2026; customer-account discovery remains unverified.
No IAM roles or telemetry are created by registering an account. See the
[UI release record](UI_DESIGN.md) for the deployed revision and verification.

## Using the application

Open **Workspace → Architecture**. The four views are:

1. **Company & products**: record company priorities and compliance requirements,
   then products, owners, account scope, environments, business metrics,
   availability/performance/recovery requirements and maintenance windows.
2. **Diagrams**: upload PNG, JPEG, WebP or PDF (maximum 5 MiB), or save an HTTPS
   reference. Link an entry to a registered product. Account/team scope must be
   compatible; changing a linked product's scope requires unlinking its diagrams.
3. **Linked accounts**: administrators register an existing read-only role, account
   ID, approved regions and collectors. A manual discovery request queues durable
   work. Scheduled discovery is opt-in; an interval of zero means manual only.
4. **Discovered resources**: inspect collected resource configuration,
   relationships, observation timestamps and coverage. A denied or incomplete
   collector does not replace its last complete inventory.

Shared network resources retain the observed owner when AWS supplies it, separately
from the account used to collect the evidence. Connections with unknown owners stay
unresolved until a visible observation establishes the identity. Resource and
relationship lists have explicit response limits; select an account to narrow a
large view. Coverage includes observation age and freshness.

The repository URL and IaC directory are references only in this stage. CostLens
does not clone customer repositories, parse Terraform, create PRs or deploy changes.
Product-to-account membership is declared context, not proof that every resource
in that account belongs to the product.

## Data and permissions

Company profiles require an unrestricted, non-team-scoped reader. Only an
administrator with that scope can edit them. Product and diagram reads require
access to every covered account and the assigned team; operators can edit records
within their own scope. Company and product records include workspace identity.

Mutation APIs require a record version and idempotency key. Concurrent edits fail
with a conflict; each successful save retains revision/audit history. Existing
architecture entries without product links continue to work.

The current single-host application keeps context and diagram bytes in its
persistent SQLite database. Existing transactional backups include them. This
stage reuses that storage instead of provisioning a new S3 bucket or database.
Raw diagram bytes do not enter ordinary investigation prompts or published workflow
snapshots. The separately enabled [diagram interpretation worker](DIAGRAM_MEMORY.md)
sends supported image/PDF bytes to the configured Bedrock model. Reviewed text,
with its source citations, can then enter product-scoped AgentCore Memory.

Product-linked diagrams contribute bounded, explicitly documented product
constraints to quick triage and its investigation handoff. Changes to those
constraints invalidate a saved assessment's evidence hash. Saved triage rechecks
the product's full scope before returning its context.

## Discovery setup

See [read-only account discovery](ACCOUNT_DISCOVERY.md) for the supported service
coverage and customer-role policies. The application worker needs permission to
assume only the explicitly registered roles. Discovery uses an additional scoped
read-only session policy. It reads infrastructure metadata; it does not read
application objects, secrets, database rows or parameter values.

The existing host worker must be running against the same persistent database:

```sh
python -m costlens workflow-worker --db /data/costlens.sqlite --config /data/workflow-config.json
```

Its normal configuration may include existing sources, publication, collectors
and backups. A discovery-only local configuration can be `{}`. Set
`COSTLENS_WORKSPACE_ID` consistently on the web process and worker. AWS credentials
come from the host role or the existing SDK credential chain, never form fields.
The optional `boto3` dependency is needed by the worker for live discovery.

Account registration does not contact AWS. **Discover now** and an explicitly
enabled schedule authorize the worker to call the registered read-only APIs.
No paid telemetry is enabled. Team-scoped inventory access remains unavailable
until resource team attribution can be enforced reliably.

## API and release

- `GET/POST /api/workflow/context/company`
- `GET/POST /api/workflow/context/products`
- `GET/POST /api/workflow/context/products/{id}`
- `GET/POST /api/workflow/context/accounts`
- `POST /api/workflow/context/accounts/{account_id}`
- `POST /api/workflow/context/accounts/{account_id}/discover`
- `GET /api/workflow/context/topology` (optional `?account=123456789012`)

Company/product/account mutations use
`{"metadata": {...}, "version": 0, "request_key": "unique-request-key"}`.
Discovery requests use `{"request_key": "unique-request-key"}`.
The existing diagram API accepts an optional `metadata.product_id`; omitting it
on an older client's update preserves the association, and an empty string
explicitly unlinks it.

This stage uses the existing `architecture` release flag and overall
`COSTLENS_WORKFLOW_ENABLED` gate. If an explicit stage list is configured, include
`architecture` for both the web process and worker. Back up and restore-check the
database before releasing an immutable application image. Existing objects are
extended additively; no source evidence or previous diagram versions are deleted.

## Validation and next stages

Local tests cover access boundaries, conflicting edits, duplicate submissions,
restart/backup persistence, linked diagram visibility, failed discovery retention,
bounded pagination and read-only client operations. Browser tests exercise company,
product, diagram and linked-account flows without contacting AWS.

Validation on 28 November 2026: the combined context/discovery/architecture/triage
backend suite passed 90 tests. Five new browser acceptance tests and four existing
diagram/triage browser regressions passed across targeted desktop/mobile runs.
All 16 collector request shapes were checked against the existing local AWS SDK
models. These checks used fake AWS responses; they do not establish live IAM access.

Live cross-account IAM validation remains pending until approved customer roles
are configured. [Reviewed diagram interpretation and AgentCore Memory](DIAGRAM_MEMORY.md)
are now implemented locally as an optional next stage; live model/memory validation
remains pending. Verified IaC mapping, change-event assessments, efficiency findings
and reviewed PR delivery remain subsequent stages. Discovery results do not establish
compliance, resource inactivity, traffic attribution or verified savings.

The wider existing workflow regression also requires the optional AWS SDK
(`boto3`/`botocore`). A missing SDK is an environment limitation, not permission to
fall back to host credentials or simulated inventory. Collector initialization
failures are recorded as unavailable coverage while retaining previous evidence.
