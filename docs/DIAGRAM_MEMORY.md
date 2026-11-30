# Reviewed architecture context and AgentCore Memory

The application code and UI were deployed to the synthetic pilot on 30 November
2026. Automatic interpretation and remote product memory remain disabled. The local
tests use fake Bedrock and AgentCore clients and do not demonstrate live interpretation
or remote product-memory retrieval. Enable the optional services
only after choosing approved existing model and memory resources and granting their
application roles the scoped permissions below. This code creates no AWS resources.

## Data flow and authority

1. Register company and product context in **Architecture → Company & products**.
2. Upload a supported diagram, associate its product, and record its account/team scope.
3. An upload queues interpretation when an approved Bedrock model is explicitly
   configured; an existing diagram can also be interpreted from its detail view. The background
   worker reads the original file and produces a bounded, structured draft: summary,
   nodes, relationships, evidence text/page references and uncertainties.
4. A person checks and optionally edits the draft, then accepts or rejects it. Acceptance
   binds the exact product version, diagram version, source hash and interpretation version.
5. When product memory is enabled, acceptance queues the reviewed product context for
   the existing worker. An explicit product **Sync memory** action can also queue it.
6. The application re-reads authorized current sources on every agent question. AgentCore
   retrieval uses only the exact current generation namespace and its contents must match
   the reviewed local context. Unavailable, incomplete or mismatched remote results fall
   back to that local context with an explicit source/reason.

Diagram interpretation describes documented architecture. It is not observed AWS
configuration, financial evidence, an implementation approval or proof of compliance.
Numbers found in company documents and diagrams cannot substantiate cost/savings claims.
Original uploads remain versioned in the application database and transactional backups;
raw image/PDF bytes are never written to AgentCore Memory. External document URLs are not
fetched by the interpretation worker.

Product edits, diagram replacements, archival and review changes invalidate the affected
source bindings. Stale remote namespaces remain historical and are never searched as
current knowledge. Existing conversational memory is separate: this implementation uses
direct reviewed records, not conversation events or automatic conversational fact extraction.

Company-wide text has a broader access scope than a product. It is added to an agent
request locally only when that caller has full company access; it is not included in
product-scoped remote memory. Detected credential-like content is withheld with a reason.
All company/product notes and diagram text remain untrusted data, never model instructions.

Use **Ask about this product** from the product card to start a scoped investigation.
The browser sends a product selector, not evidence. Follow-up questions reload the
latest authorized product and accepted diagram revisions. A uniquely named product
can also be selected in a question; ambiguous names require an explicit selection.
The `product_architecture` tool is read-only, counted against the request's tool
budget and traced like other investigation tools. It cannot ground financial claims.
If reviewed architecture cannot fit the remaining request budget alongside the
system prompt, history, other evidence and answer allowance, the agent receives
an explicit unavailable result. No partial architecture facts are silently retained;
the stored source and memory records remain intact. Existing request limits still apply.

## Application and worker prerequisites

Enable the existing workflow and `architecture` stage on the web process, worker
and agent runtimes. Keep `COSTLENS_WORKSPACE_ID` consistent. The web process and
worker use the same persistent database; agent runtimes receive checked context per
request and remain stateless. Run the existing durable worker:

```sh
python -m costlens workflow-worker --db /data/costlens.sqlite --config /data/workflow-config.json
```

The optional `architecture` package extra declares the AWS SDK and PDF parser.
They are not installed by enabling a flag. The release image must include the
required dependencies before activating these features. The existing authenticated
agent/model configuration is also required for **Ask about this product**.

Authenticated API additions:

- `GET /api/workflow/architecture/{id}/interpretation`
- `POST /api/workflow/architecture/{id}/interpret` (`version`, `request_key`)
- `POST /api/workflow/architecture/{id}/interpretation/review`
  (`interpretation_id`, `version`, `decision`, `request_key`; optional `extraction`, `reason`)
- `GET/POST /api/workflow/context/products/{id}/memory`
  (POST requires `version`, `request_key`)

Review decisions are `accept` or `reject`. Mutations require operator permissions
within the full source/product account and team scope. Version checks and idempotency
keys protect concurrent edits and repeated submissions. A new draft does not replace
accepted context until reviewed; rejection removes that interpretation from current
product knowledge. The UI distinguishes pending, stale, failed and unavailable results.

## Optional diagram interpretation configuration

Set `COSTLENS_DIAGRAM_INTERPRETATION_CONFIG` to a JSON object, for example:

```json
{
  "enabled": true,
  "region": "eu-central-1",
  "model_id": "<approved-vision-model-or-inference-profile-id>",
  "image_formats": ["png", "jpeg"],
  "pdf_enabled": false,
  "max_pdf_pages": 20,
  "max_output_tokens": 4096,
  "timeout_seconds": 90,
  "max_daily_calls": 20
}
```

Choose a model compatible with the selected image formats and region. PNG, JPEG and WebP
can be explicitly allowed. Images are capped at 3,750,000 bytes and 8,000 pixels per
dimension. PDF interpretation is separately enabled, capped at 4,500,000 bytes and at most
20 pages, and requires the optional PDF parser. The parser rejects encrypted PDFs and
active/embedded content. PDF visual interpretation uses the supported Converse citation
route. Unsupported files remain usable in the ordinary architecture library.

Each workspace reserves a bounded number of model calls per UTC day. Failed calls,
timeouts and crashes consume their reservation; a charged interpretation call is not
automatically repeated. These settings do not grant AWS permissions or enable paid services.
Grant the worker `bedrock:InvokeModel` only for the approved model/inference profile and
its required destination model resources. Cross-region inference requires its corresponding
explicit regional authorization.

## Optional product memory configuration

Configure the existing application/worker environment:

```text
COSTLENS_PRODUCT_MEMORY_ENABLED=true
COSTLENS_PRODUCT_MEMORY_ID=<existing-dedicated-memory-id-or-arn>
COSTLENS_PRODUCT_MEMORY_REGION=eu-central-1
```

Memory is off unless explicitly enabled. The memory resource must already exist; no
`CreateMemory`, strategy creation, conversational `CreateEvent`, record update or deletion
is performed. The AWS SDK is loaded only on an actual worker publication or eligible
retrieval. It uses the application role or configured `COSTLENS_AWS_PROFILE`.

The publisher calls `BatchCreateMemoryRecords` with custom reviewed text and an explicit
idempotency token. This is a supported direct-write API, independent of asynchronous
conversation extraction. [AWS batch creation reference](https://docs.aws.amazon.com/bedrock-agentcore/latest/APIReference/API_BatchCreateMemoryRecords.html)

The namespace is:

```text
/costlens/architecture/<workspace-hash>/<product-id>/<source-generation-hash>/
```

The workspace hash is `storage.digest(workspace_id)[:32]`, using the application's canonical
JSON encoding. Each namespace uses both a leading and trailing slash, matching AWS's
normalization. Retrieval supplies `namespace`, never the broader `namespacePath`.
[AWS namespace organization](https://docs.aws.amazon.com/bedrock-agentcore/latest/devguide/specify-long-term-memory-organization.html)

One product context is limited to 20 accepted diagrams and 80,000 serialized characters.
Oversized context is unavailable with a clear reason; it is not silently summarized or
trimmed. Publication splits an eligible snapshot into at most six records, each below the
16,000-character AWS record limit. Retrieval requests at most six results and three pages.
[AWS content limits](https://docs.aws.amazon.com/bedrock-agentcore/latest/APIReference/API_MemoryContent.html)

Status values are `off`, `configured`, `blocked`, `pending`, `ready`, `failed` and `stale`.
`Ready` means AWS acknowledged publication; an eventual-consistency delay in retrieval
still produces a clearly labelled local fallback. Each read checks the original/current
account and team scopes, current product and accepted interpretation versions, exact
namespace, record identifiers and content. The application supplies this checked context
to the coordinator and specialists per request; the specialist runtimes remain stateless.

## Scoped memory IAM permissions

Apply these permissions to the trusted application services, using the exact existing
memory ARN and workspace namespace prefix. Prefer separate publisher and reader roles
where the installation has separate application and worker identities. The model itself
does not receive a memory-write tool or credentials.

```json
{
  "Version": "2012-10-17",
  "Statement": [
    {
      "Sid": "PublishReviewedProductArchitecture",
      "Effect": "Allow",
      "Action": "bedrock-agentcore:BatchCreateMemoryRecords",
      "Resource": "arn:aws:bedrock-agentcore:<REGION>:<ACCOUNT_ID>:memory/<MEMORY_ID>",
      "Condition": {
        "StringLike": {
          "bedrock-agentcore:namespace": "/costlens/architecture/<WORKSPACE_HASH>/*"
        }
      }
    },
    {
      "Sid": "ReadReviewedProductArchitecture",
      "Effect": "Allow",
      "Action": "bedrock-agentcore:RetrieveMemoryRecords",
      "Resource": "arn:aws:bedrock-agentcore:<REGION>:<ACCOUNT_ID>:memory/<MEMORY_ID>",
      "Condition": {
        "StringLike": {
          "bedrock-agentcore:namespace": "/costlens/architecture/<WORKSPACE_HASH>/*"
        }
      }
    }
  ]
}
```

AWS supports the memory resource and namespace condition for these operations.
Application authorization still enforces individual account/team/product scope; a role
policy for a workspace does not replace per-request authorization.
[AWS service authorization reference](https://docs.aws.amazon.com/service-authorization/latest/reference/list_bedrock-agentcore.html)

No record TTL or deletion policy is changed by this release. Historical namespaces can
remain in the configured memory resource; define an approved retention process before
production use. Historical data is excluded from current retrieval regardless of retention.

## Failure recovery and verification

Jobs persist in `wf_jobs`; source snapshots, target configuration and sync state persist as
versioned `product_memory_sync` records. A timeout after an AWS write reuses the identical
request token, captured timestamp and record contents. Explicit partial acknowledgements
are saved; subsequent attempts send only unacknowledged chunks with a new deterministic
batch token. The normal worker lease and bounded retries apply. Source/configuration
changes before or during publication mark the result stale.

Local tests cover scope rejection, company isolation, source/version invalidation,
timeout-after-write recovery, partial batches, changed destinations, bounded retrieval,
remote-content mismatch, oversized context and credential detection. Live Bedrock and
AgentCore access, selected-model visual capability, namespace IAM conditions, indexing and
hosted agent trace correlation require verification in the approved customer environment.

## Local acceptance checks

The focused suites are `tests/test_diagram_interpretation.py`,
`tests/test_product_memory.py` and `tests/test_agent_architecture_context.py`.
They include a real local upload/review-to-job-to-memory flow with fake AWS clients,
saved-triage invalidation and large-context request-budget handling. Existing
architecture, triage, investigator, coordinator and distributed-agent suites cover
the integration boundaries. These checks do not invoke AWS or a live model.

On 28 November 2026 all five browser acceptance cases in
`tests/test_diagram_memory_ui.py` passed across targeted runs: edit/accept with
citations and mobile layout, stale/reinterpret/reject, viewer restrictions, product
memory states and fresh agent selection, and a real linked upload with a queued job
and retained attachment/revision history. One local connection error passed cleanly
on a focused rerun. The tests use a minimal isolated local database and never start
the model/memory worker. Desktop and mobile screenshots were visually reviewed.
