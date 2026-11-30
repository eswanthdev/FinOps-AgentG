# Service recommendation coverage

Implemented on `feature/investigator-agent` and deployed to the existing pilot on 23 November 2026. Hosted verification confirmed all 36 service choices and the EFS coverage view.

Requirements reference: [AWS service wise Optimization](https://docs.google.com/spreadsheets/d/10ECgEwo055H-2wVsvm-G_y8HctpGBFUc0FW_eV1wxHQ/edit#gid=0). The source spreadsheet was read, not modified. Duplicate ideas were consolidated. Sheet notes are not executable instructions or prices.

## User flow

Choose a service in Optimize. The selector includes every service group from the sheet, separate EBS and public IPv4 views, and the additional resource families now covered by AWS recommendation services. Governance/automation ideas remain in Govern and Actions.

The service panel shows configuration findings, imported provider proposals and the last complete Cost Optimization Hub snapshot. Expand a finding to inspect evidence and create an Action. Creating an Action does not approve or implement a change. Existing snapshot estimates and verified savings remain separate.

Expand **Checks and evidence coverage** to inspect the required inputs and AWS documentation. No inventory, missing/stale facts, failed refreshes and architecture reviews are different states. No records is never presented as proof that a service is optimized.

## Implemented scope

36 service choices and 76 catalogue entries:

| Execution type | Count | Behavior |
| --- | ---: | --- |
| Configuration/evidence checks | 12 | Evaluate supplied resource facts; only matching, fresh, complete evidence creates a review finding. |
| AWS resource recommendation entries | 12 | Use scoped Cost Optimization Hub snapshots. Actual AWS support/enrollment determines available results. |
| Commitment links | 7 | Continue to the existing AWS-native Commitments module. |
| Architecture/application reviews | 44 | Explain applicability and required evidence; do not assert automated findings. |
| Governance link | 1 | Deployment permissions and guardrails belong in Govern; no direct savings claim. |

The 12 evaluators cover missing EC2 ownership tags, EBS gp2, unattached EBS, RDS gp2, non-production Multi-AZ review, S3 incomplete multipart bytes, noncurrent version share, early-delete charges, EFS lifecycle configuration, unassociated public IPs, effective CloudWatch retention and ECR lifecycle configuration. Configuration-only findings never fabricate savings. Thresholds such as 10% noncurrent versions are review heuristics from the requirements, not AWS requirements or deletion policies.

The remaining catalogue entries are explicitly **review guidance**, not completed automated detectors. Examples include traffic attribution, database query patterns, backup retention requirements, Spot interruption tolerance, FSx throughput comparisons, and security-control changes. These need workload-specific evidence and review. Customer exports and comprehensive workload telemetry remain pending.

## Data and API boundaries

- `GET /api/workflow/optimization?service=AmazonEFS` returns scoped service checks, evidence findings, provider proposals and available collector scopes. Canonical keys such as `efs` also work.
- `POST /api/workflow/optimization/refresh` accepts `account`, `region` and `request_key`. It calls only `cost-optimization-hub:ListRecommendations`, filtering the requested account/region. The billing service client uses `us-east-1`; the requested region is the resource filter.
- Refresh is bounded to five pages / 500 records. A partial or failed refresh retains the last complete snapshot with a visible degraded status. No partial snapshot replaces valid evidence. Repeated page tokens are rejected as incomplete.
- Roles and configured accounts/regions are checked before AWS access. Team-only identities cannot run account-wide refreshes. Response rows outside the requested scope are rejected. Source estimates are excluded from counted savings, and alternative proposals retain a shared resource conflict group.
- `POST /api/workflow/actions` with `source=optimization` resolves the finding on the server; clients cannot submit arbitrary evidence or savings. Duplicate submissions reuse the action. Approval and implementation recheck the evidence; opening a changed action invalidates its approval. The bulk path enforces the same rule.
- Export normalization preserves nested ECS/service and ECR/repository identities and maps service/resource aliases consistently. Published workflow findings expose these proposals and configuration checks to the Optimize specialist through the existing read-only MCP tool.

New bounded configuration collectors support EFS, ECR, Lambda, DynamoDB, FSx and CloudWatch log groups. They extend the existing Resource investigations refresh action and registered worker collectors. They do not discover an entire account automatically. Inventory must come from registered exports or resource evidence. Lambda environment variables and code are never retained. ECR access denial is not treated as a missing lifecycle policy. CloudWatch effective retention stays unknown when an account-level policy needs selection resolution.

Additional collector reads: `elasticfilesystem:DescribeFileSystems`, `elasticfilesystem:DescribeLifecycleConfiguration`, `ecr:GetLifecyclePolicy`, `lambda:GetFunctionConfiguration`, `dynamodb:DescribeTable`, `fsx:DescribeFileSystems`, `logs:DescribeLogGroups`, `logs:DescribeAccountPolicies`. Pilot release configuration includes these reads for the tools Lambda and `cost-optimization-hub:ListRecommendations` for the app role. Customer role policies must independently allow the required reads within their authorized scope.

Storage Lens still uses registered CloudWatch publishing. This release does not turn on paid metrics or derive object inactivity from CUR. S3 analytical facts require suitable normalized telemetry; catalogue presence does not mean those facts have been collected.

## Corrections made during AWS documentation review

| Sheet idea | Implemented treatment |
| --- | --- |
| Compare network bytes/sec and disk MB/sec to a CPU-like percentage | Use native AWS idle recommendations; custom schedule review requires unit-correct, complete metric histories. |
| Remove every idle/unattached resource | Create a review finding; require ownership, recovery and dependency checks. |
| Always change EFS Provisioned to Elastic | Compare observed workload shape and pricing; no fixed savings amount. |
| Redshift or managed MSK Spot instances; EMR Spot Blocks | Excluded. Redshift pause/resume, MSK sizing and EMR managed scaling/fleets are the reviewed alternatives. |
| Filter CloudTrail or suppress findings to reduce GuardDuty ingestion | Excluded. GuardDuty consumes independent sources; inspect protection-plan usage. |
| Stop logging, remove encryption, or delete keys after no recent requests | Excluded as automatic savings rules. Preserve audit/security requirements and encrypted-data dependencies. |
| Universal 50% savings, old free tiers, unsupported reserved-capacity products | No fixed financial claims. Use AWS billing/recommendations and dated price evidence. |
| Apply lifecycle rules identically across FSx, S3 and backups | Require service-specific capabilities, retention and lock constraints. |
| Route 53 hosted zones are free | Excluded. Only supported alias-query cases receive the corresponding pricing treatment. |
| QuickSight dashboard copies imply additional paid users | Excluded. Review actual subscriptions and complete user activity. |
| Lambda power tuning as a read-only check | Review guidance only: tuning executes the function and requires a separately authorized workload test. |

Primary AWS references are attached to each entry in `costlens/optimization_catalog.py`. Key references: [Compute Optimizer coverage](https://docs.aws.amazon.com/compute-optimizer/latest/ug/supported-resources.html), [idle criteria](https://docs.aws.amazon.com/compute-optimizer/latest/ug/view-idle-recommendations.html), [EFS throughput](https://docs.aws.amazon.com/efs/latest/ug/performance.html), [CloudTrail cost management](https://docs.aws.amazon.com/awscloudtrail/latest/userguide/cloudtrail-trail-manage-costs.html), [GuardDuty usage](https://docs.aws.amazon.com/guardduty/latest/ug/monitoring_costs.html), [DynamoDB optimization](https://docs.aws.amazon.com/amazondynamodb/latest/developerguide/bp-cost-optimization.html), [S3 multipart lifecycle](https://docs.aws.amazon.com/AmazonS3/latest/userguide/mpu-abort-incomplete-mpu-lifecycle-config.html), and [FSx cost guidance](https://docs.aws.amazon.com/prescriptive-guidance/latest/well-architected-best-practices-fsx-windows/cost-optimization.html).

## Validation

Local validation: 206 backend/regression tests passed, and nine browser tests passed (including the existing Optimize flows). A further 74 targeted tests passed after the final evidence freshness, identity and approval changes. A read-only call using the pilot profile reached AWS Cost Optimization Hub, which returned `AccessDeniedException: AWS account is not enrolled for recommendations`. Enrollment was not changed; live AWS recommendation records remain unverified.

Hosted release verification (23 November 2026):

- Source artifact SHA-256: `866bd18e4e4373e0a22a0a61e78d513961d921d3cd7d5e9f61d14bff4f56c908`.
- Image: `costlens:workflow-866bd18e4e4373e0a22a`, built on the existing host with image ID `sha256:9adaa3ac174517e086bce1e1c1da66d18dfa0377b1b140102279548e53df2f4b`.
- SSM deployment `cd560db2-2581-4127-a49b-0c9502b21a54` succeeded. Health returned `ok`, forged unauthenticated API access was rejected, and the worker completed with no failed jobs.
- Transactional SQLite backup and integrity check passed: `/data/workflow-backup-20261123-133907.sqlite`. Rollback container: `costlens-before-workflow-20261123-133907`.
- Shared read-only tools Lambda updated with the added collectors. Agent runtime versions and contracts were retained.
- The authenticated hosted browser showed 36 service options plus All services. Selecting EFS loaded its three coverage entries, accurately showing missing inventory and architecture-review guidance. The small service tab row remains shortcuts; the full list is in **Choose a service**.
- CloudWatch recorded the new optimization endpoint requests. No paid model invocation was needed for this service-selector verification.

`tests/test_optimization_coverage.py` covers service aliases, exact provider money, nested identities, missing/stale/incomplete evidence, typed conditions, account/team isolation, pagination, AWS access failure behavior, approval revalidation and secret-free collectors. `tests/test_optimization_coverage_ui.py` covers selecting a new service, reviewing synthetic EFS evidence, creating an Action and mobile layout. Existing Optimize, workflow, server and cloud-app tests remain part of the release gate.

No customer-resource changes, paid telemetry activation, AWS recommendation enrollment or commitment purchases are performed by this feature.
