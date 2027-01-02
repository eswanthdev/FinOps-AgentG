# FinOps workflow

Application workflow state lives in SQLite. Agent tools are bounded and evidence-focused; they do not carry
authoritative write permissions for infrastructure.

## Boundaries

- **Visualize:** typed billing queries, coverage, and scoped dashboard dimensions.
- **Optimize:** recommendation evidence and validated resource-level analysis when the required source adapters are
  configured.
- **Operate:** reviewable plans, governance evidence, and workflow status. Execution and approval remain with people.
- **Savings:** distinguish estimates from measurements based on post-change billing evidence.

## Live source requirements

Configure read-only S3/Glue/Athena access and workspace/account/team scope outside model-controlled input. Durable
refresh jobs should retain last-known-good observations while reporting failed, incomplete, or stale refreshes.
Unknown evidence is not zero and must not be treated as compliant.

The actual export schemas, freshness rules, Storage Lens source, and cloud optimization/governance publishers remain
deployment inputs. See [AWS onboarding](AWS_ONBOARDING.md) and [AWS data platform](AWS_DATA_PLATFORM.md).

## Actions

People own assignment, review, implementation records, and exceptions. Every mutation must be authorized, versioned,
and idempotent. Infrastructure changes and purchases happen outside CostLens and must be independently verified.
