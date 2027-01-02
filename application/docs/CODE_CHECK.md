# Code check

CostLens checks infrastructure code against the written policies before it is deployed, and estimates what it would cost a month.
It reads Terraform files and CloudFormation (and SAM) templates as text. Nothing is run, no plan and no state file is read, and
no model is used: the same code gives the same answer every time.

## Where it shows

- **Govern, Code tab.** Every resource in the connected repositories: which saved policies it would break, what is not known, and
  its monthly list price. Route: `GET /api/govern/code`.
- **Pull requests.** A GitHub Action sends the files before and after a change. CostLens answers with the breaches the change adds,
  what it fixes and the change in monthly cost, as one comment. Route: `POST /pipeline/code-check`.

## What is read

| Kind | Terraform | CloudFormation |
|---|---|---|
| Server | `aws_instance` | `AWS::EC2::Instance` |
| Disk | `aws_ebs_volume`, disks declared inside a server | `AWS::EC2::Volume`, `BlockDeviceMappings` |
| Database | `aws_db_instance` | `AWS::RDS::DBInstance` |
| Function | `aws_lambda_function` | `AWS::Lambda::Function`, `AWS::Serverless::Function` |
| Table | `aws_dynamodb_table` | `AWS::DynamoDB::Table` |
| Bucket | `aws_s3_bucket` | `AWS::S3::Bucket` |
| Public address | `aws_eip` | `AWS::EC2::EIP` |
| NAT gateway | `aws_nat_gateway` | `AWS::EC2::NatGateway` |
| Load balancer | `aws_lb` | `AWS::ElasticLoadBalancingV2::LoadBalancer` |

The facts have the same names as the live facts (`costlens/agent/policy_facts.py`), so one policy works on both.

## Rules it keeps

- **A missing fact is "not known", never a pass.** A reference, a function, a condition or a variable without a default is not worked out.
- **A default is used and named.** A value that comes from a variable's or a parameter's default is shown with that name, because a
  pipeline can set another value.
- **A policy about usage, age or state is checked after deployment.** It is listed apart and does not make a resource "not known".
- **Resources inside a Terraform module are not read.** The number of modules is shown.
- **Secrets are not kept.** Attributes whose name says password, secret, token, private key or user data are dropped while reading.
  The text of the code is not stored and is not returned: only names, file, line, policy and price.

## Prices

`costlens/query/code_prices.py` asks the AWS Price List through the typed tool `dashboard_code_prices`. An ask is a kind of price from
a fixed list with a Region and a size; the filters are built in CostLens. Prices are on-demand list prices for 730 hours, before
discounts, Savings Plans and the free tier. Functions, buckets and on-demand tables are billed by use and are not priced. A price
AWS does not give as one figure (for example Aurora, or a licensed database engine) is "not priced".

## Pipeline keys

A pipeline key is the only way into CostLens without a signed-in person. It opens `POST /pipeline/code-check` and nothing else.

- Made by an administrator in Govern, Code, Pull requests. Shown once. Only its SHA-256 is stored.
- 120 checks an hour for each key. Every use is recorded with the repository and the result, and in the audit log.
- Revoking a key stops it at once.
- A request is 4 MB at most: 400 files and 1.5 MB of text on each side.

## The GitHub Action

`pull-request-check/` holds the Action: `action.yml` and `check.js`, with no packages. It gathers `.tf` files and the YAML and JSON
files that are CloudFormation templates, at the base commit and in the checkout, and sends them with the key. It writes the answer as
one comment (replaced on every push), as notes on the changed lines and in the job summary. It fails the job only when a policy set
to "block the merge" would be newly broken. A pull request from a fork has no key and is not checked.

Each policy can warn (default), block the merge or be ignored in pull requests.

## Credit to developers

`costlens/agent/code_credit.py` keeps one row per pull request. The Action sends the GitHub name of who opened it, and tells CostLens
when it is merged or closed (the workflow listens for `closed` too).

- **Avoided:** a breach CostLens flagged on the pull request that a later push removed.
- **Fixed:** a breach that was already on the base branch and that the pull request removes.
- **Saving:** the drop in the monthly list price of that resource, counted once for each resource. It counts when the pull request is merged.

The figures are estimates from the code. They are shown in Govern, Code, and are never added to the measured savings of the ledger.

## Not built yet

- Reading a Terraform plan, which gives the exact values set through variables and modules.
- Linking a merged pull request to the measured change on the bill.
- A GitHub App, and an address for coding agents.
