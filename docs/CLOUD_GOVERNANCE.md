# Cloud governance

Connected in the hosted synthetic pilot on 7 November 2026. Refresh the app and
open **Govern**. The existing violations, guardrail drafts and policies tabs now
read a published cloud report rather than the app's local demo database.

## What is connected

The Govern page also shows resource-level checks for EBS volumes. The pilot uses a labeled synthetic inventory snapshot with an account, region and observation date. Each volume gets independent results for its storage type and attachment. An observed `gp2` volume is non-compliant. An `available` volume with an explicitly empty attachment list is non-compliant. Missing or transitional attachment evidence yields `Unknown`. These inventory results have their own table and do not contribute to the billing-policy spend totals. Production coverage requires authorized volume inventory for each account and region.

`Application → Coordinator → Operate → authenticated MCP → published governance report`

- `GET /api/govern` returns the scoped report.
- Governance chat uses the same report and deterministic reply builder. It makes
  no model call. Supported examples include missing-owner checks, policy violations,
  and the GPU guardrail draft for sandbox.
- Evidence buttons query the registered CUR source through scoped Athena.
- Draft JSON can be viewed and copied. Approvals, exceptions, policy toggles and
  AWS enforcement are unavailable; cloud mutation endpoints remain blocked.

The three example checks are required team tags, approved regions and restricted
GPU instance families in sandbox. Budget coverage is excluded because cloud budget
evidence is not connected. Live resource inventory and AWS Organizations policies
are not read or assessed. The page labels the organization and policies as synthetic
examples and describes the snapshot time; these are not production compliance results.

## Evidence and scope

The report is calculated from the verified S3 Parquet snapshot using the existing
policy-check, impact, risk and drafting pipeline. CUR supplies billing evidence;
related optimization context comes from the existing snapshot pipeline. Other
validated source manifests are retained as lineage, not additional policy findings.

The current evidence window is **4 October–2 November 2026**, with source snapshot
as of **3 November 2026**. The report is republished during deployment; it does not
recompute or inspect AWS Organizations on every page visit.

The current synthetic report has **2 open findings**, **4 affected resources**,
**$808.07 of spend touched**, **3 policies** and **3 guardrail drafts**. Spend touched
is deduplicated by resource and is not a savings estimate. It must not be added to
Optimize's monthly savings estimates.

Source manifests and file hashes are checked before building the report. The
published report carries source paths/hashes and a hash of its example policy
configuration. Runtime validation checks synthetic/read-only markers, exact account
scope, allowed draft targets and registered source paths. Recommendation tables
point to a snapshot-date partition; only that registered partition's exact export
root is accepted for manifest lineage. Arbitrary ancestor prefixes are rejected.
Organization-root examples are limited to the registered synthetic account list.

Policy configuration fingerprint:
`48b97aa3d7016bff5f66f6503ea51fce4e22a1f1c789ad7719f3cb89f3d4659f`

## Release and verification

Hosted image: `governance-cloud-20261106-v9`, digest
`sha256:c0b09e34f3377462f596e0a169692b7782535d7c4e4392d9b9fe1da8f8e2a3b3`.
The previous container is retained as `costlens-rollback-20261107-030054`; `/data`
was preserved. No AWS organization policy or source export was modified.

Validation included:

- 599 non-browser regression tests, followed by focused partition-scope checks.
- Browser checks for tabs, findings, draft JSON and absence of cloud write controls.
- A real Coordinator → Operate request, CloudWatch trace
  `00d37c58d341773b05dcbb1a5e146d05`, and managed tool-contract evaluation PASS.
- Hosted API verification: report/draft retrieval, evidence spend matching Athena,
  policy mutation returning 501, and unchanged dashboard/Optimize totals and tabs.
  Hosted governance trace ID: `fa1b735139a8a421f16de511f312f2de`.

The managed evaluator checks tool boundaries; it is not an answer-quality or
AWS-policy-validity certification. Draft checks are format/example checks and do
not establish that a document is appropriate for a real organization.

## Refresh procedure

Use a newly verified snapshot directory when evidence changes:

```powershell
python deploy/aws/deploy_module_agents.py --stage governance --data-root <verified-snapshot-directory>
python deploy/aws/check_module_agents.py --target coordinator --question 'Draft a guardrail for GPUs in sandbox' --verify-trace --evaluate
python deploy/aws/check_cloud_ui.py --governance
```

The publication updates the scoped tool Lambda's reports, the Operate gateway's
read-only catalog and the contract evaluator. Runtime/UI code changes require
their normal release procedures. Production onboarding requires customer policy
configuration, native data adapters and separately authorized read-only organization
context; this synthetic builder refuses production scope.
# Service-level resource checks

In Govern, describe a violation under **Workspace guardrails** and select **Save guardrail**. The coordinator routes dynamic authoring to Operate. Bedrock translates the sentence into a service and a set of field comparisons joined by AND or OR. Each comparison can use a literal or a second field. The server validates the policy, persists it in the workspace database, and evaluates it on each Govern reload. The card shows the interpreted comparisons, evidence requirements and failed resources. The original gp2 and unattached-volume instructions remain compatible with saved pilot rules.

For example, “flag network transfers between different regions” compares the source region with the destination region. “Flag unused public IP addresses” checks association evidence. Both policies can be saved before those feeds are connected. A resource with inconclusive evidence is Unknown. A service with no observations shows Awaiting resource evidence. Billing region alone cannot establish both transfer endpoints. Current pilot inputs include scoped billed resource identities, window amortized usage spend, and synthetic EBS inventory. The interpreter supports resource-level comparisons; time-series or aggregate policies need corresponding measured fields.

Govern groups billed resources by service, account, region and resource ID. The service selector defaults to EC2 and shows non-compliant checks first. Choose Unknown to see gaps in the evidence. Each row identifies its source. A resource can fail several checks. These rows are separate from account-level policy totals.

The existing team tag, approved region and sandbox GPU policies use billed usage within the displayed CUR window. A missing tag on any usage in that window flags the resource. A historical billing finding can persist after someone fixes the tag. Global or unspecified regions have an unknown regional result.

Two additional pilot thresholds trigger review. EC2 requires both maximum CPU and maximum memory below 10% across at least 14 days, with a Compute Optimizer refresh on the last billing day or the preceding day. Missing metrics yield Unknown. S3 flags buckets with at least 10 GiB in incomplete multipart uploads on the last billing day, using the scoped synthetic storage metrics supplied by the MCP tool. Missing or conflicting observations yield Unknown. This metric does not give the age of an upload. EBS type and attachment results use the separately dated synthetic inventory.
