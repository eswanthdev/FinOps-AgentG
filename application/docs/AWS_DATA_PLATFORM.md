# AWS data platform

The intended pipeline is:

```text
CUR / FOCUS ───────────────┐
S3 Storage Lens ───────────┤
Compute Optimizer ─────────┤──> customer S3 data lake -> Glue/Athena -> Investigation Agent
Cost Optimization Hub ─────┘
```

## Source boundaries

- Configure source buckets and prefixes explicitly; grant the query role read-only access.
- Register each source as Glue tables in an operator-managed database.
- Use a dedicated Athena workgroup with enforced result location, encryption, query timeout, scan limit, and row limit.
- Keep query results separate from source prefixes. Model input must never select catalog, table, workgroup, bucket,
  account scope, or IAM role.
- Storage Lens usage requires published metrics and a configured source table. Bucket configuration alone is not usage
  evidence.
- FOCUS and CUR schemas differ. Map their fields through explicit adapters; do not silently infer field equivalence.

## Current code boundary

`costlens/query/athena.py` provides typed, scoped Athena queries for registered tables: CUR 2.0, Cost Optimization
Hub, Compute Optimizer (eight export types) and S3 Storage Lens. Optimize and Govern reports are built live from these
tables. The registration and deployment steps are in [AgentCore deployment](../../infrastructure/agentcore/README.md). FOCUS is not
registered yet. Local ingestion supports the formats described in [Local AWS CUR](LOCAL_AWS_CUR.md).

## Required onboarding inputs

Before connecting a live account, obtain:

1. Source type, export format/version, bucket/prefix, and delivery cadence for each source.
2. Account IDs and authorized workspace/team mappings.
3. Glue database/table definitions and partition keys.
4. Athena workgroup, results destination, KMS requirements, scan budgets, and regional settings.
5. Finality/freshness rules and the owner for failed or incomplete refreshes.

Keep credentials and deployment state out of Git. Read access is not permission to change source data or workloads.
