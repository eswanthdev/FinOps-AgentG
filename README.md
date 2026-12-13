# CostLens

CostLens is an evidence-backed FinOps investigation agent for AWS. The target data flow is:

```text
CUR / FOCUS ───────────────┐
S3 Storage Lens ───────────┤
Compute Optimizer ─────────┤──> S3 data lake -> Athena -> Investigation Agent
Cost Optimization Hub ─────┘
```

The agent should use scoped, read-only queries over registered source data. Resource changes, approvals, and
commitment purchases remain human-controlled.

## Current implementation

- Typed cost queries and exact nano-USD arithmetic in `costlens/query/`.
- Scoped Athena backend over the live data lake (`costlens/query/athena.py`): CUR 2.0, Cost Optimization Hub,
  Compute Optimizer (EC2, EBS, RDS, Lambda, ECS, idle, Auto Scaling, license) and S3 Storage Lens.
- Investigation Agent (coordinator with Visualize, Optimize and Operate specialists) on Amazon Bedrock AgentCore,
  with fixed read-only tools behind an IAM-authenticated AgentCore Gateway and a Lambda function.
- Optimize and Govern pages built live from the lake (`costlens/query/optimize_lake.py`,
  `costlens/query/cloud_governance_report.py`). Optimize combines AWS-native recommendations (Cost Optimization Hub,
  Compute Optimizer, Cost Explorer commitments) with CostLens catalogue rules evaluated on connected evidence. The rules,
  their enabled flags and thresholds are stored in DynamoDB (`deploy/aws/rules_table.py`). Amazon RDS and Aurora use 64
  customer-defined rules (`costlens/query/rds_rules.py`) over hourly CUR and the Compute Optimizer RDS export.
  Governance is read-only: no SCP or guardrail drafts are produced.
- Local web UI, workflow APIs and CLI in `costlens/`.

Customer exports are never copied into the repository. Deployment-specific settings live in the git-ignored `var/`
folder. See [AWS live deployment](docs/LIVE_DEPLOYMENT.md) for the deployed architecture and operations.

## Run against the live data lake

Requires Python 3.11+, `boto3`, and an AWS CLI profile for the data-lake account.

```powershell
python deploy/aws/finops_lake.py --config var/finops-lake.json partitions   # register new daily partitions
powershell -ExecutionPolicy Bypass -File deploy/aws/run_local_ui.ps1        # UI at http://127.0.0.1:8765
```

## Run with local files

Requires Python 3.11+.

Ingest a local CUR delivery folder:

```powershell
python -m costlens ingest --source <delivery-folder> --db <database-file>
python -m costlens status --db <database-file>
python -m costlens serve --db <database-file> --port 8765
```

For an explicitly listed local CUR CSV snapshot:

```powershell
python -m costlens ingest-aws-cur --source <folder> --file <csv-file> --db <database-file> `
  --export-name <export-name> --execution-id <execution-id> --billing-period YYYY-MM `
  --generated-at <timestamp>
```

See [documentation index](docs/README.md) for ingestion, security, and workflow details. The repository does not
bundle customer billing records.
