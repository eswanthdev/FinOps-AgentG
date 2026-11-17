# Deployed module agents

7 November update: [Governance](CLOUD_GOVERNANCE.md) is connected through Coordinator
and Operate, with published checks and read-only draft guardrails. The hosted image
and current validation record are documented there; the initial cutover below is historical.

AWS synthetic test account, Frankfurt (`eu-central-1`), 6 November 2026.
Production customer exports and remediation remain outside this deployment.

## Runtime boundaries

| Runtime | AgentCore ID | Execution role |
|---|---|---|
| Coordinator | costlens_coordinator-LWrSxhBsKJ | costlens-agent-coordinator |
| Visualize | costlens_visualize-L6J6aN6BBz | costlens-agent-visualize |
| Optimize | costlens_optimize-BzAYhL7GdL | costlens-agent-optimize |
| Operate | costlens_operate-bqTfxL98xJ | costlens-agent-operate |

All use IAM authentication. Each specialist has its own MCP gateway and tool
catalog; the coordinator can invoke only the three registered specialists and
has no direct model, Athena or source-bucket access. Specialist roles can invoke
only their gateway and the approved EU Nova profile/model destinations. Gateway
roles invoke the existing bounded read-only query Lambda. The shared Lambda's
source scope still represents one synthetic customer, not production tenant RBAC.

Direct dashboard requests route through the coordinator to the owning specialist
without a model call. Chat uses deterministic module routing, bounded specialist
loops and the existing financial-number checker. Operate proposes plans only.
It has no execution, approval or infrastructure-mutation authority.

The hosted app now targets the coordinator's DEFAULT endpoint. The cutover used
image `module-agents-20261106-v8` (digest
`sha256:fd976f038f280c75073f97c05a4bce045e08a619fbe50262a1f7ade3951247b2`).
Coordinator, Optimize and Operate are version 4; Visualize is version 5 after the
explicit-bill reliability fix. The retained rollback container
is `costlens-rollback-20261106-105903`; the prior app image and database were preserved.

Compound requests are projected into assigned module questions. Optimization
service context is not appended to an account-wide Visualize bill question.
For a named calendar month or explicit two-date exploration request, Visualize's
tool boundary pins the requested window. Explicit `no filters` requests cannot
be narrowed during model input repair. Comparison queries remain supported and
are not treated as a single-window exploration request. These controls do not
constitute a general semantic-correctness guarantee for all natural-language queries.

Explicit overall AWS bill requests with a recognized month/date window and no
requested account/service/team/region restriction use a typed query and a
code-formatted answer, with zero inference tokens. Scoped or ambiguous requests
continue through the bounded investigator. This avoids model parameter-repair
loops for an already explicit total without weakening date or money validation.

Optimize loads common opportunities for the registered workspace before model
reasoning. Operate loads published plan details before reasoning; its model view
includes prerequisites, rollback and blockers rather than unrelated report totals.
These required reads pass through the same tool allow-list, audit and financial
evidence checker as model-selected calls. The model cannot skip the initial read
or select a different workspace for it.

## CloudWatch and evaluations

CloudWatch Transaction Search is enabled. The prior account destination (`XRay`)
and the pilot's prior artifact/environment were retained in ignored deployment
state. Trace indexing is 1%; content-free spans are ingested into `aws/spans`.
Per-request trace IDs propagate across the application, coordinator, specialist,
model/tool wrappers and signed MCP calls. Gateway/Lambda/Athena platform spans
are not a claimed independently verified portion of this trace fabric.

The code evaluator `CostLensModuleContracts_v1-80MJBp3Ab5` checks observed successful
tool calls against agent contracts. Five online evaluation configurations are
ACTIVE/ENABLED: the combined pilot and each of the four new services. Test traffic
is sampled at 100%; no LLM judge is invoked. Results and score metrics go to
`/costlens/agent-evaluations` and `CostLens/AgentEvaluations`. Result-log retention
is 14 days. Automatic results can arrive several minutes after session inactivity;
the first verified online result arrived roughly eleven minutes after its trace.

Both a real CloudWatch trace and the automatic online result were verified for
pilot trace `a468ce556f59f01e05bff592e71275bf` (PASS). A distributed trace across
the four new services was also collected and evaluated. Follow-up answer-quality
checks exposed date/filter drift, which prompted the explicit scope controls above.
A tool-boundary PASS is not a financial-correctness or answer-quality score.

The corrected three-specialist smoke test verified the October synthetic bill
`$18,561.93`, inclusive start `2026-10-01`, exclusive end `2026-11-01`, successful
tool evidence for every specialist, an opportunity and published plan details.
CloudWatch trace `c1b7f82b72a1e7419fb39c4f03fc0432` contained all four service names
and received a managed contract-evaluation PASS.

Final hosted verification passed after the Visualize update: the chat and evidence
chart both returned `$18,561.93`; all 29 common opportunities, 26 published findings,
the `$3,272.06` counted estimate, and RDS/S3 service filtering matched the baseline.
The running app's coordinator ARN and `otel` mode were checked on the host.
Hosted trace `25bafd2735962494a0a6948f48bac22c` was found in CloudWatch across
`costlens-ui`, `costlens-coordinator` and `costlens-visualize`, including the
application request, handoff, MCP and tool spans. No model span is expected for
this typed bill request. The final verification record is
`var/module-final-verification.json` (ignored).

No managed conversation memory or LLM quality judge is configured. Conversations
continue to use the application's scoped SQLite state. Prompts, answers and tool
contents are excluded from operational span attributes.

## Deployment and verification

The deployment script runs offline replay evaluations before making AWS calls.
It uses a Linux ARM64/Python-3.12 dependency bundle, immutable versioned S3 artifacts,
saved runtime IDs and readiness polling. Never upload the local Windows SDK folder
as the runtime dependency bundle.

```powershell
python deploy/aws/deploy_module_agents.py --stage observability
python deploy/aws/check_module_agents.py --target combined --question '<approved synthetic test>' --verify-trace --evaluate
python deploy/aws/deploy_module_agents.py --stage split
python deploy/aws/check_module_agents.py --target coordinator --question '<approved synthetic test>' --verify-trace --evaluate
```

`--question` makes paid model calls. `--expected-total`, `--expected-start`,
`--expected-end` and `--require-agents` add business-result assertions; a runtime
`status=ok` alone is not the cutover gate. `--reuse-artifact` is only for resuming
an interrupted deployment without source changes.

The hosted image must be built with `ENABLE_OBSERVABILITY=true`. After a successful
coordinator smoke check, `release_cloud_ui.py --coordinator --image <immutable-tag>`
uses only the registered coordinator ARN, enables the app's trace exporter and
retains invocation permission for the pilot so rollback remains possible. It saves
the old container/environment, preserves `/data`, and rolls back failed startup.
`check_cloud_ui.py` verifies chart totals, common opportunities, Optimize totals
and service filtering; `--model` adds an explicitly approved paid chat check.

Deployment and verification records are under ignored `var/`, including
`module-agents-deployment.json`, `module-isolation-check.json`,
`module-observability-verified.json`, `module-last-check.json` and
`cloud-ui-release.json`. Do not publish generated state or credentials to GitHub.
