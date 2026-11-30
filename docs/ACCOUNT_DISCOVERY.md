# Registered read-only AWS discovery

Architecture account discovery observes configuration in explicitly registered
accounts and regions. It does not create AWS resources, inspect bucket objects,
enable telemetry, change infrastructure, classify compliance or calculate savings.
No AWS calls were made while implementing this stage; tests use fake clients.

## Authorization and registration

An application administrator registers an account ID, exact role ARN in that
account, selected regions, collector selection and optional ExternalId. AWS
administrators must create the role and its trust separately. Registration does
not prove that the role exists or that its permissions work.

The administrator must have access to the whole registered account. Operators
with account access can request a scan; viewers can inspect authorized results.
Team-scoped access is rejected because team attribution is not established for
the complete topology. Registrations, jobs, observations and reads are workspace
scoped. Role ARNs are visible only to administrators. ExternalIds are never
returned; blank or omitted values during edits retain the previous value.

`interval_hours: 0` is manual-only. Values 1–168 explicitly enable scheduled
scans when the existing workflow worker is running. Scheduling requires the
worker's explicit workspace ID. Disabling an account stops future work; old
observations remain historical evidence.

AWS credentials are never accepted as registration fields. The worker uses its
instance/task role, or the locally selected `COSTLENS_AWS_PROFILE` when set. It
always assumes the registered role, including for the hosting account. Each
regional session lasts 900 seconds, carries an explicit read-only session policy,
and is checked with STS for the expected account and role. There is no fallback
to host-account discovery if assumption fails.

## Coverage

| Collector | Configuration observed |
|---|---|
| EC2 | Instances, EBS volumes, attachment and location references |
| Network | VPCs, subnets, security groups, network interfaces, internet gateways, route tables, NAT gateways, allocated public IPs |
| RDS | DB instances, DB clusters and their declared configuration relationships |
| ELB | ELBv2 load balancers, target groups and registered instance/ALB targets |
| S3 (optional) | Region-filtered, paginated general-purpose bucket inventory only |

Classic load balancers, S3 directory buckets, network packet flows, application
dependencies, live utilization and ownership inferred from arbitrary tags are not
covered. IP/Lambda target registration is counted but is not mapped to an invented
EC2 resource. API configuration relationships do not prove traffic or inactivity.

`account_id` identifies the account through which evidence was observed and
authorized. `owner_account_id` can differ for shared networking. Actual OwnerId or
SubnetArn evidence is preserved. Missing ownership produces an `aws-ref:` reference,
not a fabricated ARN. References are resolved only against unique, authorized
observations included in the response; otherwise they remain explicitly unresolved.

## Generations, bounds and recovery

Each account/region/collector publishes a complete generation atomically. Denied,
malformed, truncated or failed refreshes retain the previous complete generation
and expose their status separately. Missing resources are not marked deleted or
compliant. Retries create new observation generations; older concurrent scans
cannot overwrite newer observation timestamps. Registration changes invalidate
queued scans and prevent in-flight results from being published under a new scope.

Limits are 20 pages, 2,000 resources and 10,000 relationships per collector, 250
collector API calls and a 240-second elapsed budget per scan, and 4 MiB per decoded
response. SDK network timeouts/retries additionally bound individual calls; an
in-flight call can finish after the elapsed budget. Regional STS checks are separate
from the collector call count. Limits produce incomplete coverage, not silent
success. Large accounts may require narrower region selections or a later
checkpointed discovery implementation.

Transient failures are recorded and handed to the existing leased worker's bounded
retry mechanism. Access denial and bounded incomplete results require correction
and a new scan. Failed collector output never masquerades as an empty account.
The inventory response is capped at 5,000 resources and 10,000 relationships and
contains explicit truncation flags. Full stored generations are retained; use the
account filter for narrower views. Coverage exposes observation times and freshness;
manual observations older than 24 hours are stale, as are scheduled observations
older than the greater of 24 hours or twice their configured interval.

Only selected descriptive fields and a small ownership/name tag allowlist are
stored. Raw AWS responses, credentials, user data, RDS master usernames and arbitrary
tags are not retained. Configuration evidence can still be sensitive; protect the
application database and its backups accordingly.

## Narrow IAM reference

The installation's worker identity needs only this role-assumption grant for each
registered customer role. Substitute exact ARNs; this is documentation, not an
automatically applied policy:

```json
{
  "Version": "2012-10-17",
  "Statement": [{
    "Effect": "Allow",
    "Action": "sts:AssumeRole",
    "Resource": "arn:aws:iam::CUSTOMER_ACCOUNT_ID:role/CostLensDiscovery"
  }]
}
```

The customer role trusts the exact worker principal, with the agreed ExternalId
when used. Do not trust an entire account/Organization without separately reviewing
that broader relationship:

```json
{
  "Version": "2012-10-17",
  "Statement": [{
    "Effect": "Allow",
    "Principal": {"AWS": "arn:aws:iam::INSTALLATION_ACCOUNT_ID:role/CostLensWorker"},
    "Action": "sts:AssumeRole",
    "Condition": {"StringEquals": {"sts:ExternalId": "REGISTERED_EXTERNAL_ID"}}
  }]
}
```

Its inventory policy can use this exact action list for all supported collectors.
Remove unselected collector actions and replace the explicit region list. These
inventory APIs require broad list/describe resource scope; no write or S3 object
access is granted. The runtime additionally intersects this role with a generated
session policy denying unlisted actions and unselected regions.

```json
{
  "Version": "2012-10-17",
  "Statement": [{
    "Effect": "Allow",
    "Action": [
      "ec2:DescribeInstances", "ec2:DescribeVolumes",
      "ec2:DescribeVpcs", "ec2:DescribeSubnets", "ec2:DescribeRouteTables",
      "ec2:DescribeNatGateways", "ec2:DescribeAddresses",
      "ec2:DescribeNetworkInterfaces", "ec2:DescribeSecurityGroups",
      "ec2:DescribeInternetGateways",
      "rds:DescribeDBInstances", "rds:DescribeDBClusters",
      "elasticloadbalancing:DescribeLoadBalancers",
      "elasticloadbalancing:DescribeTargetGroups",
      "elasticloadbalancing:DescribeTargetHealth",
      "s3:ListAllMyBuckets"
    ],
    "Resource": "*",
    "Condition": {"StringEquals": {"aws:RequestedRegion": ["eu-central-1"]}}
  }]
}
```

Permission boundaries, SCPs and other explicit denies still apply. In particular,
the hosting role must be permitted to assume the registered discovery role; a
runtime boundary that intentionally denies all STS role assumption must be reviewed
separately before enabling this capability.

AWS references: [AssumeRole session-policy limits](https://docs.aws.amazon.com/STS/latest/APIReference/API_AssumeRole.html),
[paginated regional ListBuckets](https://docs.aws.amazon.com/AmazonS3/latest/API/API_ListBuckets.html),
[EC2 actions](https://docs.aws.amazon.com/service-authorization/latest/reference/list_ec2.html),
[ELBv2 actions](https://docs.aws.amazon.com/service-authorization/latest/reference/list_elbv2.html).

The module API is `register`, `registrations`, `request_scan`, `schedule`, `run_scan`
and `inventory`. `register` participates in the authenticated API's transaction;
`request_scan` owns its idempotent mutation wrapper. `run_scan` is an internal worker
handler and must never be exposed as an unauthenticated HTTP operation.
