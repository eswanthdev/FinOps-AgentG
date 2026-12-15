# AgentCore deployment (optional)

**Not what runs CostLens today.** The live site is in [`../us-east-1`](../us-east-1/RUNBOOK.md), where the agents run inside the
website's function. Use this setup to run the agents as separate AgentCore runtimes on an existing data lake. Run every command
from the top folder of the repository. Paths that start with `costlens/` are in `application/`.

```text
 Laptop                                  AWS eu-central-1
 ──────────────────────────────          ───────────────────────────────────────────────────────────────
 CostLens UI 127.0.0.1:8765  ──IAM──►  AgentCore Runtime  costlens_finops-*
 (infrastructure/agentcore/run_local_ui.ps1)           Investigation Agent: coordinator → Visualize / Optimize / Operate
                                         Model gateway: Haiku 4.5 / Sonnet 4.6 / Opus 5.5 per task (EU profiles, Converse)
                                                │ SigV4 MCP
                                                ▼
                                         AgentCore Gateway  costlens-finops-*  (AWS_IAM, fixed tool list)
                                                ▼
                                         Lambda  costlens-finops-tools  (costlens.agent.cloud_tools.lambda_handler)
                                                ▼
                                         Athena workgroup  costlens  (enforced results prefix, SSE-S3, 5 GB/query)
                                                ▼
                                         Glue  cur20db.data  +  finops_lake.{coh, storage_lens, co_ec2 … co_license}
                                                ▼
                                         S3 sources (read-only)
```

## Sources

| Source | Glue table | Format | Refresh |
|---|---|---|---|
| CUR 2.0 | `cur20db.data` (existing crawler) | Parquet, `billing_period` partitions | AWS Data Exports |
| Cost Optimization Hub | `finops_lake.coh` | Parquet, daily `date=` partitions | Register new partitions |
| Compute Optimizer | `finops_lake.co_<type>` | CSV snapshots; the latest export per account and region is used | New exports are read automatically |
| S3 Storage Lens | `finops_lake.storage_lens` | CSV, daily `dt=` partitions | Register new partitions |

Partitions are registered by `infrastructure/agentcore/finops_lake.py` (no crawler, no projection), so table locations stay pinned.
Run `partitions` after new daily deliveries; until then the agent reports the last registered snapshot date.

## Scripts

All deployment settings are in `var/finops-lake.json` (see [the example](finops-lake.example.json)).

| Command | Changes in AWS |
|---|---|
| `python infrastructure/agentcore/finops_lake.py --config var/finops-lake.json plan` | none |
| `... finops_lake.py ... apply` | Glue database/tables (metadata only) |
| `... finops_lake.py ... partitions` | Glue partitions for new daily deliveries |
| `... finops_lake.py ... scope` | none; one small account-discovery query, writes `var/athena-scope.json` |
| `python infrastructure/agentcore/deploy_agent.py --config var/finops-lake.json plan` | none; prints every IAM statement |
| `... deploy_agent.py ... roles` | three least-privilege IAM roles |
| `... deploy_agent.py ... tools` | Lambda, Gateway and target |
| `... deploy_agent.py ... runtime` | runtime code artifact and AgentCore Runtime |
| `... deploy_agent.py ... update` | code-only update of Lambda, Gateway tool schemas and runtime |
| `... deploy_agent.py ... check` | none; health and data status through the runtime |
| `python infrastructure/agentcore/rules_table.py --config var/finops-lake.json plan` | none; prints the rules table and its rules |
| `... rules_table.py ... create` | DynamoDB table `rules_table` (on-demand, point-in-time recovery, deletion protection) |
| `... rules_table.py ... fill` | adds missing rules and refreshes CostLens-owned fields; never overwrites edits |
| `... rules_table.py ... check` | none; table settings, rules per service, missing or disabled rules, invalid edits |

The runtime artifact needs a vendored `boto3` for Linux:
`pip install --target var/runtime-sdk --only-binary=:all: --python-version 3.12 --platform manylinux2014_x86_64 --implementation cp boto3`.

## Permissions

- The IAM policy files below are templates, not deployable policies. Copy them to the ignored `var/` directory and
  replace every `<...>` placeholder with the target account, region, buckets, Glue names and source prefixes before
  use. Enter prefixes without a leading or trailing slash; retain any required wildcard in the Compute Optimizer
  prefix. Keep each bucket and prefix scoped to the intended data, review the resulting permissions, and do not
  commit the populated copies.
- The deploying user needs the permissions in [finops-agent-user-policy.json](iam/finops-agent-user-policy.json):
  only the three CostLens roles, the tools Lambda and its log group, AgentCore gateway/runtime, runtime artifacts,
  the `finops_lake` Glue metadata, scope discovery in workgroup `costlens` and the rules table. It has no Bedrock model,
  Cost Explorer or Budgets access, and S3 listing is limited to the source and results prefixes.
- Day-to-day users need only [finops-agent-operator-policy.json](iam/finops-agent-operator-policy.json):
  `bedrock-agentcore:InvokeAgentRuntime` on the CostLens runtime, read-only Anomalies and forecasts (`ce:GetAnomalies`,
  `ce:GetAnomalyMonitors`, `ce:GetAnomalySubscriptions`, `ce:GetCostForecast`, `ce:GetUsageForecast`),
  `budgets:ViewBudget` and reading the agent log groups. Running the agent locally against Bedrock instead of
  AgentCore additionally needs `bedrock:InvokeModel` on the configured inference profile.
- The Anomalies and Budgets pages are read-only by default. The server refuses every create, update, delete or feedback
  call with 403 unless `COSTLENS_AWS_WRITES=true` is set, and the pages hide those controls.
- The Lambda role reads only the registered source prefixes and Glue tables, runs queries only in workgroup `costlens`,
  writes only Athena results and caches under the CostLens results prefix, and reads AWS Budgets (`budgets:ViewBudget`) for
  budget coverage. For Optimize and Commitments it may call the read-only Cost Explorer commitment APIs (`ce:GetSavingsPlansUtilization`,
  `ce:GetSavingsPlansUtilizationDetails`, `ce:GetSavingsPlansCoverage`, `ce:GetSavingsPlansPurchaseRecommendation`,
  `ce:GetReservationUtilization`, `ce:GetReservationCoverage`, `ce:GetReservationPurchaseRecommendation`), the free
  `savingsplans:DescribeSavingsPlans` and the Price List (`pricing:GetProducts`).
  These APIs have no resource-level permissions, so their resource is `*`. It reads the Optimize rules with
  `dynamodb:Scan` on the rules table only. It has no Organizations or write permissions on sources.
- The runtime role may invoke only `costlens-finops-*` gateways and the configured Claude inference profile.
- The AgentCore gateway and runtime trust policies are restricted to this account, region and their respective
  `costlens-finops-*` gateway or `costlens_finops-*` runtime. The gateway may invoke only the tools Lambda.
  The runtime reads only `runtime-*.zip` artifacts in its configured artifact prefix and writes logs only to
  its named runtime log groups. These roles do not grant budget or anomaly modifications; the tools role still
  needs write access to the isolated Athena results and cache prefix.
- `plan` prints the generated permissions; `roles` applies them and changes trust policies in AWS. Review first,
  including any other attached policies, resource policies, permissions boundaries, SCPs and KMS key permissions.
  Wildcard resource scopes remain where needed for service APIs or generated resource identifiers. Validate
  the narrowed trust, artifact access, logging and representative queries in the target account before rollout;
  local tests do not establish effective AWS permissions. The deployment-user and hosted UI policies are separate.

## Behaviour and limits

- **AWS Network Firewall:** 41 customer-defined rules are in the service-wise catalogue. Only cost growth and
  resource-ID coverage are implemented; the other 39 are explicitly marked not evaluated. Cost growth compares the
  latest and preceding seven complete CUR days and reports observed billing labels, conservatively grouping unrecognized
  labels as unmapped. The coverage rule is a governance finding. Neither estimates savings or authorizes remediation.
  The former generic inactive-firewall deletion check is superseded. Validate any action with network and security owners.
- **Amazon RDS and Aurora:** 64 customer-defined rules (`costlens/query/rds_rules.py`, catalogue
  `costlens/query/rds_catalogue.json`, ids `rds-*`). 62 are evaluated; `rds-license-optimization-scenario` and
  `rds-aurora-serverless-vs-provisioned-scenario` are marked not evaluated (licensing terms and provisioned Aurora prices are
  not connected). Evidence: four CUR queries (63 days of hourly CUR per resource and normalized component, same-hour 28-day
  spike baselines and Serverless ACU statistics, reservation fee and covered-usage rows, and 8 months of per-resource billing
  history for snapshot age and the new-resource catalogue) plus the latest Compute Optimizer RDS export per account and
  Region (all files of that export; older exports are never mixed in, and rows older than 7 days are not used). CO rows join
  CUR by ARN; unjoined CO findings are `PARTIAL_EVIDENCE`. Costs use effective cost (RI and Savings Plan covered usage) and
  exclude tax, credits and refunds; projected monthly cost is latest 7 days × 30/7. Savings are counted only for Compute
  Optimizer estimates and idle instance hours; scenarios (`SCENARIO_ONLY`: schedules, Single-AZ, reader removal, Aurora
  storage configuration) show modelled savings in the finding text and are never added to totals. Risk, data-quality and
  tagging findings (Single-AZ production, allocation tags, resource-ID and Compute Optimizer coverage, stale export, unmapped
  usage types) appear on Govern. Missing Compute Optimizer metrics are never read as zero, and every finding has
  `automatic_remediation: false`. The rules supersede the older overlapping RDS checks (`rds-aurora-io-optimized`,
  `rds-nightly-shutdown`, `rds-single-az-dev`, `rds-storage-autoscaling-gp3` and six not-evaluated PDF rules); the Cost
  Explorer check `rds-reservation-coverage` stays. New rules reach a deployed table only after
  `infrastructure/agentcore/rules_table.py ... fill`.
- **Recommendation investigation:** every Optimize recommendation (service tab) has *Investigate with agent*. The runtime
  operation `investigate_recommendation` (`costlens/agent/cloud_runtime.py`) runs the number-checked investigator on the
  `investigation` model tier with its own contract: `recommendation_detail` (the recommendation and its rule definition),
  `resource_usage` (30 days of daily cost and usage per usage type, a 14-day hourly profile and billing tags for one
  resource), `peer_resources` (same billing product in the account and Region), plus `query_costs` and `data_coverage`
  (`costlens/query/resource_evidence.py`). The first three are preloaded. A playbook per service
  (`costlens/agent/recommendation_playbooks.py`; ELB and S3 in detail, a generic one otherwise) states the checks, the limits of
  billing evidence, the owner's read-only next checks and the verdict rules. For S3 the investigation uses the bucket name
  (how CUR bills S3) and preloads `bucket_profile`: Storage Lens metrics per storage class (noncurrent versions, delete
  markers, incomplete uploads and the part older than 7 days, versioning, Object Lock, replication), the export date and
  age, and monthly estimates from the bucket's own CUR rate per storage class. It checks freshness, minimum storage
  durations and recent multipart activity. The answer starts with
  `Verdict: Likely waste | Likely needed | Inconclusive` and a confidence. Every amount must come from a tool result, or
  the answer is rejected. Runs are recorded in Agent runs and count against the monthly token cap (about $0.07 and
  40–60 s per ELB investigation with a warm report cache). Reviewers record an outcome per recommendation (Confirmed
  waste, Keep (justified), Needs owner) with a note; investigations and outcomes are kept in the application database
  (`rec_investigations`, `rec_outcomes`; `costlens/recommendation_reviews.py`) and shown as badges. Nothing changes in
  AWS. The three new tools are registered on the Gateway by `infrastructure/agentcore/deploy_agent.py ... update`.
- **Visualize:** queries prune `billing_period` partitions and fold long-tail groups into `Other` inside Athena.
  Amortized cost passes discount line items (for example `SppDiscount`, `BundledDiscount`) through at billed amounts.
- **Optimize** (`costlens/query/optimize_lake.py`, `commitments.py`, `pricing.py`) combines two sources:
  - *Source A, AWS-native:* Cost Optimization Hub (latest daily export), Compute Optimizer exports and Cost Explorer
    Savings Plans/Reservations utilization, coverage and purchase recommendations. AWS figures are shown as reported.
  - *Source B, CostLens rules:* checks from the AWS_cost_Optimization catalogue. Only rules whose evidence is connected
    run, using CUR, Storage Lens, Compute Optimizer CloudWatch maxima and the Price List. They cover idle load balancers,
    duplicate CloudTrail copies, RDS gp2 and Single-AZ, EFS lifecycle/One Zone/throughput,
    FSx Multi-AZ, Fargate Spot, Lambda arm64, S3 noncurrent versions and incomplete uploads, idle EC2, and RDS
    reservation coverage. From AWS documentation, CUR also measures billed-but-unused resources: KMS customer managed keys
    with no requests, WAF web ACLs with no requests, secrets with no API calls (30 days; AWS Config's default is 90),
    Network Firewalls with no traffic and VPC interface endpoints with 0 bytes in 30 days (Trusted Advisor checks). It also
    checks Aurora with I/O at 25% or more of Aurora spend, x86 Fargate, Glue Standard jobs in non-production accounts,
    and the EC2 rules (idle by AWS's test, stopped, nightly shutdown, Spot candidates, Graviton/AMD policy labels).
    Transit Gateway attachments cannot be tested: CUR bills hours on attachments but bytes on the gateway. Every other rule
    is listed per service as "not evaluated" with the reason; nothing is guessed.
  - *Rules table:* the catalogue is stored in DynamoDB (`rules_table`, default `costlens-optimization-rules`), one
    item per rule, partition key `service`, sort key `rule_id`: 451 rules in 54 services. 370 come from the PDF; 81 come
    from official AWS documentation (pricing pages, user guides, Trusted Advisor checks, Well-Architected), each with
    `source` "AWS documentation", `source_url`, `source_title` and a short `basis`. The 40/60 Savings Plan split
    is not stored; it stays a card on the Commitments page. Billing product codes map to these service keys
    (for example `awskms` → `kms`), so every billed service with rules gets a tab. The table is the source of truth:
    - Edit `enabled` (true/false) to switch a rule off, or a value in `parameters` to change a threshold, for example
      `max_gb_processed_30d` for unused NAT gateways or `non_prod_account_words` for the non-production rules. Edits are
      picked up within a minute (the rules are re-read at most once a minute), and the report is then rebuilt, which takes
      about a minute, because its cache key includes a digest of the rules.
    - Invalid values (wrong type or out of range) are ignored, the default is used, and the page shows a data note.
    - The checks are code (`costlens/query/optimization_rules.py` `CHECKS`). A rule added to the table without a check
      is listed as not evaluated; the stored `check_status` is informational and never makes a rule run.
    - Every rule has a reviewed definition in `costlens/query/optimization_definitions.json` (bundled with the code,
      written to the table as `definition` and `category`, never read back from it): title, testable condition,
      evidence needed, savings method, risk and effort, plus a specific reason when it cannot be measured. Thresholds come
      only from the PDF or the AWS source; when none is stated the definition says so.
    - Categories: `cost` rules (212) appear in Optimize; `governance` rules (72: tagging, access, security, reporting,
      coverage) appear on Govern → Catalogue rules with their findings (for example accounts and Regions without Compute
      Optimizer data); `guidance` rules (167) are advice without a single resource test.
    - Generic CUR checks (`cur_check` in a definition) cover five patterns: `waste_present`, `non_prod_present`,
      `non_prod_always_on`, `multi_region`, `billed_unused`. Patterns must match usage types billed for that service and
      a safe character set; each has a `min_cost_usd_30d` noise floor (default $1) in `parameters`.
    - CloudWatch uses 28 customer-defined cost rules (`costlens/query/cloudwatch_rules.py`, ids `cloudwatch-*`). One
      Athena query over the last 35 complete days of hourly CUR computes, per account and Region: latest vs previous
      7-day cost and usage, projected monthly cost (latest 7 days × 30/7), same-hour 28-day baselines, consecutive-hour
      spike and usage runs, days with usage in every hour, off-hours share (Mon–Fri 08:00–18:00 UTC is business time),
      account percentile and organization share, and the non-production share. Every threshold is a parameter in the
      rules table. A partial last CUR day is excluded. Two sub-conditions are not measurable from CUR and are skipped
      (Database Insights against RDS usage, RUM against business usage). The earlier PDF CloudWatch checks are superseded.
    - EC2-Other replaces the EBS tab. It holds the AmazonEC2 usage that is not instance hours, plus the VPC public IPv4
      charges, and splits them into components: EBS volumes, EBS snapshots, Public IPv4, NAT gateways, Data transfer, CPU
      credits and Other EBS features. 45 customer-defined rules (`costlens/query/ec2_other_rules.py`) run on the shared
      signal engine (`costlens/query/signal_engine.py`, also used by CloudWatch) in five query groups, plus dedicated
      queries:
      - per-volume cost and storage runs, joined with the Compute Optimizer EBS and idle exports: unattached volumes,
        gp2 → gp3, capacity, IOPS and throughput rightsizing, with savings = CUR cost × (1 − recommended / current
        price);
      - 13 months of snapshot billing history: snapshot age, orphan candidates, archive candidates and retrieval;
      - NAT processing next to S3 and DynamoDB usage (gateway-endpoint candidates).
      Compute Optimizer coverage and unmapped usage types are governance findings. The superseded checks are
      `ebs-gp2-to-gp3`, `ebs-old-snapshots`, `vpc-unused-nat-gateways` and `gov-eip-removal-ssm`. Moved rules keep their
      old table partition (`ebs`, `vpc`); the code maps them to `ec2_other`.
    - VPC / Networking runs 58 customer-defined rules (`costlens/query/vpc_rules.py`) on the same signal engine, in ten
      query groups. It covers interface and GWLB endpoints, Transit Gateway, VPC peering, Site-to-Site and Client VPN,
      Direct Connect, IPAM, Traffic Mirroring, network analysis, VPC Lattice, VPC Flow Logs and networking data transfer.
      - Scope: NAT gateways and public IPv4 stay in EC2-Other, and so does data transfer billed under AmazonEC2. Flow-log
        cost is billed under CloudWatch; it is attributed by the `vpc-flow-log` ARN or a flow-log log group name, and
        Lambda log groups are excluded.
      - Transit Gateway processing is billed on the gateway, not the attachment, so the attachment rules use the account
        and Region total.
      - Findings carry an evidence class (INVESTIGATE, POSSIBLY_UNUSED, PARTIAL_EVIDENCE, SCENARIO_ONLY).
      - Five scenario rules need modelled prices or traffic that CUR does not hold; they are listed as not evaluated with
        the reason. `vpc-inactive-interface-endpoints` and `vpc-transit-gateway-idle-attachments` are superseded.
    - EC2-Other and VPC/Networking rules have plain-English explanations (`ec2_other_plain.py`, `vpc_plain.py`): what the
      rule looks at, when it flags, why it matters and what to do. Thresholds are filled in from the rules table.
    - Athena inlines CTEs, so each CTE that re-reads CUR scans it again. The signal engine therefore computes every
      signal in one chain of window stages over a single CUR scan, plus one scan for the parent total: about 0.3 GB per
      query instead of 3.6 GB, well inside the workgroup's 5 GiB per-query limit. Percentiles use `percent_rank`, and
      tied costs share a rank.
    - `rules_table.py fill` adds missing rules and refreshes `check_status`, `check_test`, `check_evidence` and
      `updated_at`. It never overwrites the PDF text, `enabled` or `parameters`.
    - If the table cannot be read, the copy bundled with the code (`costlens/query/optimization_catalogue.json`, also
      the seed) is used and a data note says so.
  - Every recommendation records its recommendation source, evidence source, logic, resource, savings (or "not
    calculable"), confidence, and risk/effort. Each resource is counted once, by its largest estimate. A rule for a
    resource that AWS already covers is an alternative. Commitments are shown apart and never added to resource savings.
  - Service tabs come from the services billed in CUR (monthly cost > $1). A billed service with no findings shows
    "No optimization opportunities currently identified."
  - The UI loads bounded views (`/api/optimize?view=overview|commitments|service:<key>`). The full report is cached
    in S3 (`costlens/reports/`) for `COSTLENS_OPT_REPORT_HOURS` (default 6) and takes about 60 s to build.
  - Cost Explorer responses are cached in S3 for `COSTLENS_CE_CACHE_HOURS` (default 24). Calls are capped at
    `COSTLENS_CE_MONTHLY_USD` (default $10, 1,000 calls at $0.01). Once the cap is reached, the last cached data is shown.
    With the local runtime (`COSTLENS_RUNTIME=local`) responses and the call count are also kept on disk in
    `var/ce-cache/` (override with `COSTLENS_CE_CACHE_DIR`), so restarts do not repeat paid calls.
  - Limits: workloads run in member accounts, so CloudWatch, Describe/List APIs and AWS Config are not reachable.
    Compute Optimizer exports cover one region per account. The Storage Lens export is dated, so S3 findings are low confidence.
- **Govern:** configured policies (`governance` in `var/finops-lake.json`) are evaluated in Athena over the last 30 days.
  Each account lists its 5 largest affected resources. No guardrail drafts are produced. Unknown evidence, such as unreadable
  Budgets, is reported as unknown, never compliant. CUR has no user tags activated, so required-tag policies flag
  every resource until tags are activated in Billing → Cost allocation tags.
- Reports are cached for an hour per Lambda container (`COSTLENS_REPORT_CACHE_SECONDS`).
- Each question has a 60k-token budget. The local UI also enforces a monthly cap (`run_local_ui.ps1 -MonthlyTokens`).
- **Visualize model:** `visualize_model` is Amazon Ergo 1.0 (`global.amazon.ergo-1.0`). It has no EU profile, so prompts can be processed
  outside the EU. Remove the key to use the tiers below for Visualize too.
- **Model gateway** (`costlens/agent/model_gateway.py`): each specialist task is routed by a fixed rule to a model tier set
  in `model_tiers` (`var/finops-lake.json`): summaries, breakdowns and lists use Haiku 4.5; comparisons and trends use
  Sonnet 4.6; root-cause investigations, plans and governance use Opus 5.5. Plain bill totals are answered by code without a model. If an answer fails the
  money check, the task is retried once on the next tier; if a model is unavailable, it falls back to the top tier. The
  runtime role may invoke only the configured tier models. Prompt caching is on for Claude (`COSTLENS_PROMPT_CACHE=false`
  turns it off).
- **Agent runs** shows an estimated cost per run and per month, using the `pricing` list prices in `var/finops-lake.json`
  (model input/output per million tokens, Athena per TB with a 10 MB minimum per query). It is an estimate, not the
  AWS invoice; update the prices if the model or AWS pricing changes.
- The account policy denies setting log retention, so log groups use the default retention (never expire).
