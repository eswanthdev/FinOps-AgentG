# Governance

Local governance evaluates configured typed policies against ingested billing and resource evidence. Findings expose
their evidence and limitations. Guardrail drafts are review material; they are not applied to AWS by the agent.

Cloud governance evaluates the policies configured under `governance` in `var/finops-lake.json` directly in Athena
over the last 30 days of CUR (see [AgentCore deployment](../../infrastructure/agentcore/README.md)). The cloud report produces no SCP or
guardrail drafts and makes no Organizations calls. Budget coverage reads AWS Budgets read-only; if it cannot be read,
the result is unknown. Do not publish a report from unverified or out-of-scope observations.

## Evidence requirements

- Keep account, region, resource, observation time, and source provenance with each observation.
- Missing, stale, failed, or conflicting evidence must remain unknown rather than pass.
- Evaluate each policy only against fields its source can establish; billing alone does not prove live configuration.
- Require human review before any remediation. This application does not apply SCPs, mutate resources, or approve
  policy changes.
