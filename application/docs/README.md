# Documentation

CostLens targets a read-only FinOps data lake queried through Athena:

```text
CUR / FOCUS, Storage Lens, Compute Optimizer, Cost Optimization Hub
                         -> S3 -> Athena -> Investigation Agent
```

No customer source registration, export files, or credentials are included in this repository. Deployment must be
configured with the actual AWS accounts, bucket prefixes, Glue tables, workgroup, and IAM permissions.

## Guides

| Guide | Covers |
|---|---|
| [FinOps workflow](FINOPS_WORKFLOW.md) | Workflow boundaries, authorization, refresh jobs, and operational limits |
| [What is deployed](../../infrastructure/README.md) | Live stacks, order, releases |
| [AWS onboarding](AWS_ONBOARDING.md) | Source registration and validation requirements |
| [Local AWS CUR adapter](LOCAL_AWS_CUR.md) | Local CUR CSV ingestion |
| [AWS platform design](AWS_DATA_PLATFORM.md) | Source contracts and data-lake architecture |
| [Architecture](ARCHITECTURE.md) | Local app and agent request flow |
| [Data contracts](DATA_CONTRACTS.md) | Ingestion and agent-state contracts |
| [Common database](COMMON_DATABASE.md) | Resource identity, evidence, and recommendation deduplication |
| [Cloud UI](CLOUD_UI.md) | Cloud UI and runtime configuration |
| [Cloud governance](CLOUD_GOVERNANCE.md) | Governance boundaries and source requirements |
| [Code check](CODE_CHECK.md) | Policies and cost for Terraform and CloudFormation before deployment; pipeline keys; the GitHub Action |
| [Ask in chat](CHAT.md) | Questions asked in Microsoft Teams: the door's checks, who gets an answer, channel scope, switching it on |
| [Module agents](MODULE_AGENTS.md) | Coordinator and specialist contracts |
| [Security](SECURITY.md) | Security controls and remaining requirements |
| [Roadmap](ROADMAP.md) | Implemented capabilities and outstanding integration work |
| [AWS operations runbook](../../infrastructure/us-east-1/RUNBOOK.md) | Operating the live site |
| [AgentCore deployment](../../infrastructure/agentcore/README.md) | Optional: agents as separate AgentCore runtimes |
