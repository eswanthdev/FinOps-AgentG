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

## Folders

| Folder | What it holds | Reaches AWS by |
|---|---|---|
| [`application/`](application) | The CostLens program: `costlens/` (code and web pages), `tests/`, `docs/`, and the Dockerfiles | Building a new image and releasing it |
| [`infrastructure/`](infrastructure/README.md) | What exists in AWS. Only `infrastructure/us-east-1/` is live | Updating a CloudFormation stack |

A change in one folder never needs a deployment of the other, unless the two depend on each other, such as a new setting or permission.

## Current implementation

Paths below are inside `application/`.

- Typed cost queries and exact nano-USD arithmetic in `costlens/query/`.
- Scoped Athena backend over the live data lake (`costlens/query/athena.py`): CUR 2.0, Cost Optimization Hub,
  Compute Optimizer (EC2, EBS, RDS, Lambda, ECS, idle, Auto Scaling, license) and S3 Storage Lens.
- Investigation Agent: a coordinator with Visualize, Optimize and Operate specialists and fixed read-only tools. On the live site
  they run inside the website's Lambda function. They can also run as separate AgentCore runtimes.
- Optimize and Govern pages built live from the lake (`costlens/query/optimize_lake.py`,
  `costlens/query/cloud_governance_report.py`). Optimize combines AWS-native recommendations (Cost Optimization Hub,
  Compute Optimizer, Cost Explorer commitments) with CostLens catalogue rules evaluated on connected evidence. The rules,
  their enabled flags and thresholds are stored in DynamoDB (`infrastructure/agentcore/rules_table.py`). Amazon RDS and Aurora use 64
  customer-defined rules (`costlens/query/rds_rules.py`) over hourly CUR and the Compute Optimizer RDS export.
  Governance is read-only: no SCP or guardrail drafts are produced.
- Local web UI, workflow APIs and CLI in `costlens/`.

Customer exports are never copied into the repository. Deployment-specific settings live in the git-ignored `var/` folder.

## Run against the live data lake

Requires Python 3.11+, `boto3`, and an AWS CLI profile for the data-lake account. Run from the top folder.

```powershell
python infrastructure/agentcore/finops_lake.py --config var/finops-lake.json partitions          # register new daily partitions
powershell -ExecutionPolicy Bypass -File infrastructure/agentcore/run_local_ui.ps1               # UI at http://127.0.0.1:8765
```

## Run with local files

Requires Python 3.11+. Run these from the `application` folder.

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

See [documentation index](application/docs/README.md) for ingestion, security, and workflow details. The repository does not
bundle customer billing records.
