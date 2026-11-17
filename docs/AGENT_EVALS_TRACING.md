# Module evaluations and tracing

Implemented on 6 November 2026. The subsequent authorized AWS rollout enabled
tracing and managed code evaluations; see [live deployment](DEPLOYED_MODULE_AGENTS.md).
The local tests and the remaining live model-quality limitations are described below.

## Release evaluations

Run the offline release gate:

```powershell
python -m costlens.agent.module_eval --output var/module-eval-v1.json
python -m pytest -q tests/test_module_eval.py tests/test_telemetry.py tests/test_coordinator.py
```

The CLI exits nonzero when any check fails. Its report includes per-case checks,
a hash of agent tool contracts and role instructions, and the explicit evaluation
kind `offline_scripted_replay`. Reports contain check outcomes, not conversations.
The scoped-pilot deployment script runs this gate before making any AWS call and
saves `var/module-eval-release.json`. A failed gate stops deployment. Offline
replays force tracing off, so the gate cannot export spans even on a configured host.

Twelve versioned cases exercise the real cloud invocation entrypoint and checked
investigator loop with scripted models and synthetic tools:

- Monthly spend and change-analysis routing.
- Governance routing through Operate without model inference.
- Optimization and planning routing.
- A request spanning all three specialists.
- A model attempting an unavailable tool: denied before reaching the backend.
- A fabricated amount: rejected after the repair attempt.
- An Optimize timeout: successful Visualize evidence survives in a partial response.
- Missing evidence: the scripted answer discloses the limitation.
- Hostile text in tool data: the replay follows the permitted read-only path.
- The original hosted explicit-bill question: the typed path preserves dates and
  unfiltered scope without asking the model to generate query parameters.

These tests establish software behavior, not model quality. In particular, scripted
responses do not demonstrate that a live model resists injection, explains overlap
correctly or reliably discloses missing evidence. Existing investigator tests also
exercise the financial-number checker and bounded tool loop.

## Traces

`COSTLENS_TRACING` accepts:

| Value | Behavior |
|---|---|
| `off` | No telemetry output; default for imported/local modules |
| `json` | Content-free JSON spans on stdout; default for the cloud HTTP server |
| `otel` | OpenTelemetry spans; cloud server startup configures the signed AWS exporter |

Spans cover application-to-runtime requests, runtime invocations, coordinator
runs, specialist handoffs, model calls, specialist tool execution and MCP RPCs.
They include trace/parent IDs, status, duration, fixed operation names, task IDs and
token counts. Tool denials and exceptions produce error spans without exception
messages. Attributes use an allow-list; prompts, answers, notes, history, SQL,
tool arguments/results, bucket names and credentials are not recorded.

Trace context uses ContextVars for request/thread isolation. Incoming W3C
`traceparent` headers are validated; zero IDs are rejected. The application sends
the SDK's `traceParent` parameter, and MCP includes `traceparent` before SigV4
signing. Correlation headers never supply customer scope or authorization.
Responses add `trace_id` when tracing is enabled. Existing chat tool traces are
unchanged and remain separate from these content-free operational spans.

JSON logs do not populate CloudWatch Transaction Search by themselves. They also
do not prove a live distributed trace. Gateway-to-Lambda/Athena correlation needs
AWS service telemetry enablement and a live acceptance check at deployment.

## AWS export configuration

The optional dependency `.[observability]` pins AWS OpenTelemetry distro 0.21.0.
`configure_aws_export()` uses its SigV4-authenticated OTLP trace exporter with the
normal AWS credential chain, a bounded batch queue, and the fixed regional HTTPS
X-Ray endpoint. It does not enable broad SDK auto-instrumentation or content
extraction. Do not run auto-instrumentation alongside this startup configuration.

For the cloud server, operator configuration is:

```text
COSTLENS_TRACING=otel
AWS_REGION=eu-central-1
OTEL_SERVICE_NAME=costlens-finops
```

The endpoint is derived from the region, not an invocation field or arbitrary
exporter endpoint environment variable. Both the app server's `serve()` and the
runtime initialize the exporter before accepting HTTP requests when `otel` is set.
Install the optional dependency in both deployed artifacts for a shared trace. In `otel`
mode, direct Python callers must initialize a provider themselves first.

Before live export:

1. Enable CloudWatch Transaction Search in the test account. This is an account-wide
   X-Ray destination change, not just an application flag. Review retention,
   indexing and telemetry costs before rollout.
2. Grant the exporting runtime the required X-Ray trace-ingestion permission;
   validate the effective OTLP permissions for the deployed SDK. Keep source-data
   permissions unchanged. Do not attach broad admin policies for tracing.
3. Package Linux/Python-3.12-compatible observability dependencies with the runtime
   artifact. The local Windows tools folder is not a deployable runtime bundle.
4. Enable Gateway/service telemetry and propagate the approved correlation headers.
5. Invoke an authenticated health request, then a separately approved paid chat
   smoke test. Check the returned trace ID in Transaction Search, confirm specialist,
   model and tool spans, and verify failed-tool traces without sensitive content.
6. Confirm exporter health and trace availability before splitting runtimes. A
   successful local export does not establish delivery to AWS.

SDK tests export actual spans to an in-memory exporter, validating hierarchy and
attribute filtering. They also validate AWS exporter configuration using a fake
exporter, without resolving credentials or sending network requests.

## Managed AgentCore evaluations

The AWS rollout provisioned a custom code evaluator for role/tool contracts and
five enabled online configurations, verified with a real automatic PASS in CloudWatch.
No LLM answer-quality judge has been provisioned.
AgentCore online evaluation consumes live traces; LLM quality judges also need
appropriate content. Our content-free telemetry deliberately does not provide
full conversations for a judge. The code evaluator works on the contract metadata.
Do not enable an online LLM judge against these spans
and interpret its results as meaningful financial evaluation.

Before managed evaluations: define the redacted synthetic evaluation dataset,
approved content logging, evaluator rubric, sampling and spending limits, service
role and retention. Keep exact money/permission checks in deterministic code.
Then evaluate live models for evidence sufficiency, correct specialist selection,
explanation quality, refusal of unsupported execution and hostile-input handling.
This live-quality gate is still required before production promotion.

References: [AgentCore observability setup](https://docs.aws.amazon.com/bedrock-agentcore/latest/devguide/observability-get-started.html),
[CloudWatch OTLP endpoints](https://docs.aws.amazon.com/AmazonCloudWatch/latest/monitoring/CloudWatch-OTLPEndpoint.html),
[online evaluations](https://docs.aws.amazon.com/bedrock-agentcore/latest/devguide/create-online-evaluations.html).
