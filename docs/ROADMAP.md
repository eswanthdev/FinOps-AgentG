# Roadmap

## Current foundations

- Typed cost query model and exact money arithmetic.
- Local CUR and recommendation ingestion.
- Scoped Athena query backend and bounded agent contracts.
- Workflow state, authorization primitives, refresh jobs, and review history.

## Live-data integration

Done:
- CUR 2.0, Cost Optimization Hub, Compute Optimizer and Storage Lens are registered in Glue and queried through the
  scoped Athena workgroup.
- The agent, tools and gateway are deployed on AgentCore with least-privilege roles.
- The Optimize source list and Govern policy checks are built live from the lake.

Next:
1. Schedule daily partition registration for Cost Optimization Hub and Storage Lens.
2. Activate cost-allocation tags in CUR so that ownership and tag policies become meaningful.
3. Re-enable a daily Storage Lens export (the latest export is from 2026-06-10).
4. Register FOCUS if it is required alongside CUR 2.0.
5. Validate Optimize estimates against CUR run-rate (the full pipeline) instead of the source list.
6. Run acceptance checks with finance before relying on figures for decisions.

Do not infer production readiness from a passing local test or an available runtime.
