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
- The agents run inside the website's Lambda function in `us-east-1`, with read-only access to billing data.
- The Optimize source list and Govern policy checks are built live from the lake.

Next:
1. Activate cost-allocation tags in CUR so that ownership and tag policies become meaningful.
2. Confirm the first Cost Optimization Hub and Storage Lens deliveries; none had arrived by 15 December 2026.
3. Register FOCUS if it is required alongside CUR 2.0.
4. Validate Optimize estimates against CUR run-rate (the full pipeline) instead of the source list.
5. Run acceptance checks with finance before relying on figures for decisions.

Do not infer production readiness from a passing local test or an available runtime.
