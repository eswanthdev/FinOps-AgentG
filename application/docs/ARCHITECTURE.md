# Architecture

## Target data flow

```text
CUR / FOCUS ───────────────┐
S3 Storage Lens ───────────┤
Compute Optimizer ─────────┤──> S3 data lake -> Athena -> Investigation Agent
Cost Optimization Hub ─────┘
```

The source accounts, buckets, Glue tables, workgroup, and permissions are operator-owned. The model receives neither
source locations nor SQL authority.

## Code paths

- `costlens/ingest/` validates local CUR, Cost Optimization Hub, Compute Optimizer, and registered S3 deliveries.
- `costlens/query/model.py` defines the validated `CostQuery`. `query/engine.py` runs local queries;
  `query/athena.py` compiles scoped Athena queries.
- `costlens/agent/cloud_runtime.py` validates cloud requests and delegates to fixed tools. `coordinator.py` routes
  questions to bounded Visualize, Optimize, and Operate contracts.
- `costlens/workflow/` owns durable application state, authorization, refresh jobs, resource evidence, and review
  history. Resource changes and commitment purchases are not executed by the agent.
- `costlens/server.py` serves the local API and static UI; `cloud_app.py` is the browser-to-AgentCore boundary.

## Evidence rules

All amounts use integer nano-USD internally. Queries accept typed dimensions, filters, and dates only. Results retain
source/query evidence; unknown billing finality and missing telemetry are surfaced rather than guessed. Estimated
savings and measured post-change savings remain separate.

## Integration boundary

This repository holds no customer export files; deployment-specific source registrations live in the git-ignored
`var/` folder. Confirm the actual delivery schema, account
scope, freshness rules, and Athena table locations before enabling a live integration.
