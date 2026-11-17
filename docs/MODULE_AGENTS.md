# Coordinator and module agents

Implemented and deployed to the synthetic AWS account on 6 November 2026.
See [deployed module agents](DEPLOYED_MODULE_AGENTS.md) for runtime IDs,
IAM boundaries, tracing, evaluations and release verification.

The cloud chat entrypoint now delegates through `agent/coordinator.py`. There are
three bounded specialist definitions. They reuse the checked investigator loop
and are deployed as independent AgentCore runtimes behind an IAM-only coordinator.
The original combined runtime mode remains available for testing and rollback.
The existing local-mode orchestrator remains compatible.

| Agent | Tools | Authority |
|---|---|---|
| Coordinator | Invoke the three fixed specialists | Route and assemble checked answers; no infrastructure tools |
| Visualize | query_costs, data_coverage | Analyze billing evidence |
| Optimize | query_costs, data_coverage, list_opportunities, list_recommendations, storage_metrics | Investigate candidate opportunities; source claims remain unvalidated |
| Operate | data_coverage, list_opportunities, dashboard_optimization | Read published findings/plans and propose steps; cannot approve, execute, persist workflow changes or verify savings |

## Request flow and contracts

The runtime validates the request before coordinator routing. Fixed intent rules
select one to three specialists, each invoked at most once, in Visualize →
Optimize → Operate order. Ambiguous requests default to Visualize. This initial
router is intentionally limited: complex language and follow-up intent need
further evaluation before model-assisted routing is introduced.

Each specialist receives the original question, bounded conversation context and
its own role instruction. It gets only its declared schemas, and `ScopedTools`
also rejects out-of-role calls at execution time. The trusted MCP backend still
enforces the registered data scope. Deployed specialists also have separate IAM
roles and gateway catalogs. This is not production per-user tenant isolation.

Each specialist answer passes the existing financial-number checker. The
coordinator concatenates checked answers under their agent names, without an
additional model synthesis or new financial calculation. Prior specialist prose
is not forwarded as financial evidence. Structured dependency handoffs are a
later stage; specialists currently query their own allowed evidence.

Responses retain the chat contract and add `task_id` and `agents` (agent/status).
Tool traces carry agent and task identifiers. A failed specialist produces a
partial response when another succeeds, with an explicit limitation. Diagnostic
exception text is not exposed. All-failed requests remain unavailable.

A shared 150-second scheduling deadline prevents new handoffs and bounds the
remaining loop time passed to each investigator. Each retains its existing turn,
tool and token limits. This is not an interruptible hard deadline for an in-flight
SDK call. Up to three specialists may increase total model usage; no automatic
model calls are made by tests. No independent coordinator model call is needed.

Direct dashboard/status/report operations continue to bypass agent routing.

## Ordered next stages

Stage 2 local implementation: [evaluations and tracing](AGENT_EVALS_TRACING.md)
adds replay release gates and instrumented spans with optional AWS export. Cloud
enablement and live-quality evaluations are still required before separate deployment.

1. Add evaluation cases for routing, cross-module journeys and evidence sufficiency;
   instrument real end-to-end traces before deploying this change.
2. Introduce authenticated task scope, durable task/evidence contracts and validated
   dependency handoffs. Customer identity must come from the trusted application,
   never model-supplied task fields.
3. Extract specialist runtimes and separate IAM roles; use explicit service-to-service
   authorization and propagate trace IDs. Retain direct dashboard query paths.
4. Build Operate's durable planning/review/verification workflow. Production customer
   exports remain read-only. Actual execution requires a separately authorized executor.
5. Add scoped managed memory and retention controls. Memory never replaces financial
   evidence. Add a request-wide model/tool budget before production multi-agent use.

No managed memory, online evaluations, independent runtime roles, durable approvals,
new observability resources or execution capabilities are created by stage 1.
