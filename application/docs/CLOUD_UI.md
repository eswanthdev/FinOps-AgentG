# Cloud UI

The UI has three ways to run:

| Setup | Settings |
|---|---|
| Live site: agents inside the website's Lambda function | `COSTLENS_BACKEND=cloud`, `COSTLENS_RUNTIME=local` |
| Agents in a separate AgentCore runtime (not deployed) | `COSTLENS_BACKEND=cloud`, `COSTLENS_AGENTCORE_RUNTIME_ARN` |
| Local files only | none: the SQLite backend is the default |

The cloud boundary is in `costlens/cloud_app.py`. It reads its settings from the server-side environment
only, forwards bounded requests, and does not fall back to local data when cloud calls fail.

Cloud status, dashboards, Optimize and Govern query the registered data-lake tables through the agent. To run
the UI on your own machine, use `infrastructure/agentcore/run_local_ui.ps1`; see [AgentCore deployment](../../infrastructure/agentcore/README.md).

## Visualize

Visualize is one menu entry with the tabs Ask, Cost explorer, KPI dashboard, Business groups and Show/chargeback. AI costs are a page of the AI providers workspace (2 January 2027). Topology is part of Memory (1 January 2027). What-if is opened from Optimize (1 January 2027) (`#visualizeTabs`, `VISUALIZE` in `app.js`).

## KPI dashboard

The tab has two pages, after the AWS Cloud Intelligence "KPI Dashboard" (MIT-0): **KPI tracker** and **Set KPI goals**.
`costlens/query/kpi_tracker.py` holds its 19 KPIs with the published line tests, default goals and saving rates. `kpi_instances.json` is its list of
instance families; update it when AWS adds families. One Athena query gives a row of exact sums for each month, or for each of the 12 largest groups
(`/api/kpis?group=account`, `tag:…` or `vtag:…`). Goals are whole percentages in `kpi_targets`; `POST /api/kpis` with `{"reset": true}` brings the AWS defaults back.

Differences from the AWS dashboard, on purpose:

- Spend is before credits, like the rest of CostLens.
- Snapshots older than a year need 12 months of bills. Until then the KPI shows no value and says why, not 0%.
- A KPI on less than 1 cent of cost shows no percentage. Free usage leaves billionths of a dollar on the bill.
- The total of the savings counts only the largest saving for the same cost (for example Spot, Graviton and commitments all look at EC2).
- The total column of the savings is the sum of the months.

A saving is the possible saving × the distance to the goal, as AWS calculates it. The tracker needs the bill in Athena; the local database shows only the cards below.

### More KPIs for this month

`costlens/query/kpis.py` reads one row of exact sums per day for up to four months in a single Athena query, and turns them into 7 KPIs.
Every card shows its formula, target and trend. Days that are still being billed are left out. A KPI without evidence says
"Not enough data" and why. Targets are shared by the workspace (`kpi_targets`); changing one needs the operator role or higher.
Ratios use public on-demand prices. They are never added to savings from Cost Optimization Hub or Compute Optimizer.

## What-if

A question such as "what if I stop EC2 at night?" opens a What-if card instead of a dashboard. It reads the last 30 days of the bill
and works for anything that is charged: a service, an account, a Region, a tag value or part of a resource name.

- The What-if page (opened from Optimize) opens with sections (Compute, Storage, Network, Databases, AI, Monitoring, Security, Analytics, Other), each with its monthly cost
  and number of items. A section has groups such as Servers or Disks, and a search. Only the open section is read, so a large bill stays usable.
  `query/sections.py` holds the one list of rules; it runs in Athena and in Python. A question inside a section is about that section, or about
  the items that are ticked, unless it names something else. A question without a change is answered by the agent from the items of the section.
- Every item that costs money is listed, 80 on a page, most expensive first. Items that stopped are listed apart.
- Stopped servers come from EC2 itself (`CostLensReadOnly`), because a stopped server has no line on the bill. Their cost is that of their disks and
  fixed IP addresses, which are also counted under Storage and Network.
- New accounts of the organisation appear by themselves: the hourly job adds each account that has a line on the bill. Until then the page names them.
- `agent/whatif.py` reads the question. If it cannot tell what is meant, the card lists what is running and the person chooses.
- `query/whatif.py` does the arithmetic. Monthly cost is the cost since the item started (at most 30 days) per hour, times 730 hours.
  An item that ran all the time and has no charge for 12 hours counts as stopped; anything else after 3 days. Stopped items are no saving.
- Changes: stop, delete, off for some hours, use less or more, switch type or size, move to another Region. The last two use the AWS
  price list; without one exact list price the item keeps its cost and says so.
- Stopping a server keeps its disk cost. Usage covered by a Savings Plan or reservation shows no saving.
- `query/dependencies.py` answers "is it safe?" with live, read-only AWS calls through the role `CostLensReadOnly` (`COSTLENS_READ_ROLE`):
  what a resource is attached to, its use in the last 14 days, its DNS names, load balancers, snapshots and stack. A check that fails is
  shown as not checked, never as safe. Up to 12 items per question, kept for five minutes. Accounts outside the workspace are refused.
- The AI answer uses only that result and the tool `check_resource`, so it can follow a chain such as disk, server, load balancer. Its
  amounts are checked against the tool results, as in Ask. Questions typed on the What-if page are kept under Conversations.
- Not included: credits, tax, data transfer during a move, and new things that are not in the bill yet. Nothing is changed in AWS.

## Who did what

"Who created checkout-api?", "what changed yesterday?" and "who deleted the load balancer?" open an activity card: a sentence, the AI's
answer, and a list with time, person, method, resource, account and Region. Work done by CloudFormation is shown inside the deployment
that started it. What-if checks use the same records to say who created a resource.

- `agent/audit.py` reads the question; `query/audit.py` searches two Athena tables made by the stack `costlens-audit`: `audit_trail`
  (written by the organisation trail, a few minutes after each change) and `audit_history` (copied once, main account, up to 90 days back).
- The agent can search again with the typed tool `audit_events`. IP addresses, access keys and whole requests are never returned.
- Only users with access to the whole workspace can use it. `COSTLENS_AUDIT_LOCATION` names the bucket; without it the feature is off.
- The root user is a shared login, so the records cannot say which person used it. Data events, such as reading one S3 file, are not recorded.

## Business groups

Until 17 December 2026 the page called them virtual tags. The code, the API paths (`/api/virtual-tags`) and the key `vtag:` keep that name, so saved dashboards still work.

`costlens/query/virtual_tags.py` holds business groupings made of ordered rules. The first matching rule gives a bill line its group and the
rest goes to a default, so every line has one group and totals never change. Rules use fixed fields and comparisons; typed text only
becomes quoted literals, and there is no SQL or regular expression to write.

- A business group is the dimension `vtag:<key>`. Split, filter, drill-down, saved dashboards and questions all accept it. It is applied when a query
  runs, so a changed rule also regroups past cost.
- The definitions live in the application database (`virtual_tags`, with every version in `virtual_tag_versions`). The server sends those a query
  needs along with it, and the cloud tools check them again.
- The preview covers the last 30 days before credits. It shows the cost per rule, what an earlier rule already took, and whether the groups add up.
- A business group called Team, Owner or Cost centre counts as the owner in the KPI dashboard, before an AWS tag.
- Changing one needs the operator role or higher. One that a saved dashboard uses cannot be removed.
- The AI explanation does not know business groups yet, so those dashboards show figures without it.

## Ready-made dashboards and chart types

- `costlens/agent/boards.py` defines one dashboard per role plus one for AI. The server plans them for today's data with `POST /api/dashboard/plan`
  `{"board": "<id>"}`. They are normal dashboards: change them and save them. A board uses a business group for teams, applications and environments
  before an AWS tag, and says which one is missing.
- A board can hold up to four added splits ("Add a split"). Each one is one billing query; the other tiles share the trend result.
- Each tile can change its chart type without a new query: bars, treemap or table; columns or heatmap; bars or waterfall. Heatmap rows are shaded
  against their own highest day. A treemap cannot draw amounts below zero, so it lists them under the chart.
- In the current month, one tile shows the running total and repeats the average billed day to the month end. It draws the target of the KPI
  "Month at this pace", only when the dashboard covers the whole bill, unblended and before credits, which is what that KPI measures.
- The splits "AI model" and "AI caller" read the Bedrock resource ID and the caller identity of the export. Third-party models can be billed
  under their own AWS Marketplace product code; the AI board filters on AWS service codes and does not include those.

## Saved dashboards

*Save* keeps the whole dashboard (`costlens/dashboards.py`). Periods such as "this month" and "last 30 days" move with the calendar, and
the owner can fix them. A dashboard is private until its owner shares it with everybody who can sign in. `/?d=<number>` opens one, also
after signing in. Viewers can open shared dashboards but cannot save.

## Optimize navigation

Use the Services dropdown to open the all-services overview or a specific service's recommendations. Commitments
is a separate view beside the dropdown; Savings Plan and reservation estimates remain separate from resource savings.
On smaller screens, service and recommendation tables use stacked, labeled rows.

## Commitments module

The Commitments sidebar module mirrors the AWS Billing and Cost Management console pages for Savings Plans
(Overview, Inventory, Recommendations, Utilization report, Coverage report) and Reservations (the same five pages).
`/api/commitments?page=<page>&<selector>=<value>` serves one page; pages and selector values are a fixed list in
`costlens/query/commitments_console.py`, and anything else is rejected before an AWS call. Data is payer level and
comes straight from Cost Explorer (plus the free `savingsplans:DescribeSavingsPlans`, used for queued and retired plans
when permitted). Cost Explorer reports a new Savings Plan one to two days after purchase, so the inventory also lists plans
already billed in CUR (fee rows, cached 3 hours), marked "CUR (Cost Explorer pending)" until Cost Explorer has their utilization.
It shares the Optimize Cost Explorer cache and monthly call cap. Purchasing is not offered: buy
commitments in the AWS console. Savings Plans coverage can be grouped only by service, Region or instance family
(a Cost Explorer limit). Every table has a CSV download.

## Live governance evidence

Workspace guardrails use live, read-only AWS inventory for EBS volumes and ELBv2 load balancers wherever
live access is configured. Accounts and regions without live access fall back to CUR billing evidence for
EBS volume types (the latest billed day of each volume in the governance window). CUR evidence is labelled,
cannot show unbilled volumes, later changes, or attachment state, and never overrides a live observation.
Load-balancer target-group attachments are not in CUR, so ELB guardrails await live access. EBS
fields include `volume_type`, `state`, `attached`, `size_gib`, `iops`, and `throughput_mibps`; ELB fields
include `attached_target_group_count`, `load_balancer_type`, and `state`. Both include `account`, `region`,
and `resource_id`. Classic Load Balancers are not included. Other services or unavailable fields remain
unknown; they are not assumed compliant.

Set `COSTLENS_COLLECTOR_CONFIG` on the UI server to a JSON object with explicit `accounts`, `regions`,
and a `roles` map of account IDs to approved read-only cross-account role ARNs. The server credentials must
be able to assume those roles; the roles need `ec2:DescribeVolumes`, `elasticloadbalancing:DescribeLoadBalancers`,
and `elasticloadbalancing:DescribeTargetGroups` as applicable. The collector intersects those accounts with
the governance scope and respects trusted access restrictions. Account/region errors, missing permissions,
and collector pagination or resource limits are shown as incomplete coverage. Only registered regions are
checked; inventory is a point-in-time observation and is not an enforcement mechanism. Restart the server
after configuring it. No AWS resources are changed.

## Live dashboards in Visualize

A question first goes to `/api/dashboard/plan` (`costlens/agent/dashboard_plan.py`). Fixed rules turn it into at most four
validated `CostQuery` widgets, and the browser runs them through `/api/query` and draws each one as it arrives. No model is used, so
the dashboard still builds when Bedrock throttles or fails. The model's written explanation, when one is configured, follows below it.

- A dashboard runs up to six Athena queries. Filter values are cached for 30 minutes per server process.
- Spend is shown before AWS credits, because credits hide what was used. A line under the numbers adds up to the billed amount.
  Questions about credits, charge types or the invoice include credits. The "AWS credits" control switches between the two.
- For an unfinished month, the comparison uses the same days of the month before.
- "Why" questions also show where the change comes from: service, usage type, account and the day it started. Billing data shows
  where and when cost moved, not who changed something.
- An identical query is answered from memory for 10 minutes.
- A follow-up starts from the dashboard on screen. "The biggest one", "the second one" or "the one that grew the most" mean a group
  in it, and "what about load balancers?" keeps its period and split. The browser sends back group names only, never amounts.
  Questions about the conversation itself get a written answer without a dashboard.
- A question about a month before the first bill says when the data starts and offers this month, without asking a model.
- Selecting a bar opens it: service, usage type, account, then resource. Split, period and cost type re-plan the dashboard.
- If the data is not connected, the topic is not in the bill, or the engine lacks the split, the answer says so. It never shows
  a different view as if it were the answer.
- Commitment, savings, budget and anomaly questions are passed to their own modules.
- AWS topics are listed in `_TOPICS`, and missing data in `_UNAVAILABLE`. Add customer wording there, with a test.

## Voice input in Visualize

Select the microphone beside the question field and allow microphone access when prompted. Select it again to
stop. The transcript updates as you speak and is not sent until you submit the question. Typing in the question
while listening stops voice input so your edits are preserved.
Voice input requires HTTPS or localhost and a browser with Web Speech recognition support. Availability varies
by browser and configuration. The browser's speech recognition provider may receive audio and may require a
network connection; use typed input if that is not acceptable. Leaving Visualize cancels an active session.

## Local run

```powershell
python -m costlens ingest --source <delivery-folder> --db <database-file>
python -m costlens serve --db <database-file> --port 8765
```

## Hosting

`Dockerfile.cloud` runs the application as a non-root user. Keep the existing authentication proxy as the only
public path; configure `COSTLENS_BEHIND_AUTH_PROXY=true` and `COSTLENS_ALLOWED_HOSTS` only when that proxy is
actually enforced. Use the [AWS runbook](../../infrastructure/us-east-1/RUNBOOK.md) for the application host.

Do not treat a healthy UI or runtime as proof that all source tables are current or complete. Verify source freshness,
Athena scope, and evidence returned for each requested question.

## AI costs

Since 2 January 2027 (owner's decision) every AI cost is in the AI providers workspace. Each connected cloud has a page there,
"AI through AWS" (or Azure, Google Cloud), with three parts: Visualize, which is the page described below, Govern, which only says that nothing is built for AI yet, and Optimize, which is that
cloud's Optimize report for the AI kind of service alone (`query/optimize_ai.py`, views asked as `ai/<view>`). The cloud's own
Visualize has no AI costs tab and its Optimize shows everything but AI; both link across. A cloud's AI stays in that cloud's
total and currency and is never added to what is bought directly. Ask still answers AI questions about the cloud's bill.

The AI costs page reads the bill only (`query/aicost.py`, operation `aicost`, `GET /api/ai-costs?days=30|60|90`).

- **AI charges:** Amazon Bedrock, Bedrock AgentCore, SageMaker, Amazon Q, Kiro, and models bought through AWS Marketplace. Usage before credits and tax.
- **Where the money goes in each agent** (`query/agent_parts.py`): every AgentCore charge, every model call and the CloudWatch logs and traces of agents, sorted into a part (Model, Runtime,
  Gateway, Memory, Browser, Code interpreter, Knowledge base, Policy, Identity, Observability, Evaluations) and a sub-part. A charge with an unknown name is kept under "Other AgentCore charges".
  A charge belongs to an agent when the names are equal apart from generic words and generated endings; with no match or two, it is shown as not tied to one agent. AWS has no charge for the harness.
  Observability is charged by CloudWatch, so it is in this section and not in the AI total.
  The page lists the five dearest agents, one line for all others, and a search for any agent; details open for one agent at a time. The query reads the 5,000 largest charges, packed 25 to a
  result row; what is smaller stays in the total as one sum. The page gets up to 2,000 agents.
- **Paid while idle:** cost of agent runtimes on days when the account was billed for no model call. The newest billed day is never counted. It does not prove that an agent did no other work.
- **Prompt cache:** cost of all prompt text compared with the same text at the uncached price in the same bill. Without that price the result is "not enough data".
- **Around your AI apps:** other cost whose app tag appears in the name of an AI caller or agent. It is a match by name, shown apart and never added to the AI total.
- **Owner:** a business group such as Team, or else an AWS tag. Business groups can use the field AI caller.
- **What one answer costs** (`query/answers.py`): the recorded tokens of each AI answer of CostLens, at the token prices in the bill. Failed tries are part of the cost. The result is compared
  with the model charges of CostLens's own role on days that the bill has in full. Questions of other people are never shown.
