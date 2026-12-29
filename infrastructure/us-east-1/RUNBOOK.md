# Hosting CostLens on AWS

## US East (us-east-1): real billing data, three templates

This is the live setup. What each folder holds is in the [infrastructure overview](../README.md).

Turn on Compute Optimizer and Cost Optimization Hub for the account, and create the service-linked role for
`bcm-data-exports.amazonaws.com`. Then deploy in this order:

| Stack | Template | Creates |
|---|---|---|
| `costlens-lake` | `costlens-lake.yaml` | One bucket per source, CUR 2.0 and Cost Optimization Hub exports, Storage Lens, Glue, Athena, daily refresh job |
| `costlens-build` | `costlens-build.yaml` | Image repository and image build |
| `costlens` | `costlens-app.yaml` | API Gateway, Lambda, login, state bucket, hourly job, alerts |

- **Build an image:** start the `costlens-image` CodeBuild project with `COMMIT` set to a full commit ID. The tag is its first 7 characters.
  The build refuses a commit that does not contain the commit now live, and says which commits are missing: merge them in, test, push and build again.
  To replace the live release on purpose, also set `REPLACES` to the live tag. A rollback needs no build and is not checked.
- **Release or roll back:** change `ImageTag` on the `costlens` stack. It applies at once.
- **DNS:** point the hostname at the `DnsTarget` output with a CNAME record. The API has no other address.
- **How a request runs:** API Gateway (REST, streaming) starts the `Web` function, which is the same container image as a server
  deployment with the Lambda Web Adapter in front. The application does the Cognito sign-in itself (`costlens/login.py`).
- **State:** conversations, saved dashboards, reports and actions are one SQLite file in the state bucket (`costlens/shared_store.py`).
  S3 conditional writes protect it from two functions saving at once. To restore, copy an older version of `state/costlens.sqlite`
  over the current one. Old versions are kept for 30 days.
- **Hourly job:** finds new accounts, tables and tags (`config/scope.json`), runs workflow jobs and removes expired conversations.
- **Users:** create them in the user pool and add each to one group: `administrator`, `approver`, `operator` or `viewer`. A user
  without a group can sign in but sees nothing. A session lasts 8 hours; removing a user takes effect when it ends.
- **Capacity:** one function environment serves one request. A new AWS account allows only 10 at a time, so raise the Lambda quota
  "Concurrent executions" (L-B99A9384). Until then the browser waits and tries again.
- AWS changes from the app are off (`COSTLENS_AWS_WRITES` is not set, and the role is read-only for billing).
- Compute Optimizer exports cover one region. Add a lake stack per region to cover more.

## Audit trail

The stack `costlens-audit` was created on 16 December 2026, after turning on trusted access for CloudTrail in AWS Organizations
(`organizations enable-aws-service-access --service-principal cloudtrail.amazonaws.com`). The first copy of management events is free; the
bucket costs a few cents a month.

`imported-history/` in the trail bucket holds changes from 7 October to 16 December 2026 11:40 UTC, copied once from the CloudTrail event
history of the main account: all changes in us-east-1, us-east-2 and us-west-2, and 46 kinds of change in eu-central-1. Routine events, such
as Athena queries and new log streams, were left out. CloudTrail did not write these files, so log file validation does not cover them.

When an account joins the organisation, its events are recorded at once, but add its ID to the `Accounts` parameter so they can be searched.

## Records lost or at risk

Since 29 December 2026 what people write (decisions, policies, dashboards, budgets, rules, access, purchases) is protected three ways:

- The state refuses to save a copy in which a kind of record lost more than half its rows with no DELETE asking for it (`StateShrinkRefused`).
- Every saved record is copied to the DynamoDB table `costlens-records`, one item per record. A delete marks the item (`d = true`) and keeps
  the row. The table has deletion protection, 35 days of point-in-time recovery and a daily AWS Backup kept 90 days. Its stream is
  written to the locked bucket `costlens-journal-<account>` (one year, governance mode).
- The hourly job counts every kind of record (metric `CostLens/Records` by `Table`) and compares the state with the copy; a record the
  state lost without a delete is marked and counted (`RecordsMissing`). The alarm `StateShrinkAlarm` mails the administrator.

To put back records a bad save removed, find the version pairs around the shrink (old versions of `state/costlens.sqlite` are kept 180
days) and invoke the jobs function directly; nothing is written without `"apply": true`:

```json
{"maintenance": "inspect", "versions": [["<version id>"]]}
{"maintenance": "recover", "versions": [["<last good version>", "<version that lost records>"]], "apply": false}
{"maintenance": "reconcile"}
```

Only records the bad save removed come back; records made since stay as they are.

The second copy decides whether a record exists. Every delete a person makes is marked there before the answer is sent, so a
live item the state lacks was lost: the hourly check alarms at once (`RecordsMissing`) and puts it back an hour later if it is
still missing (`RecordsHealed`). Kinds trimmed by age (audit, conversations, agent runs) are never put back. To put every lost
record back at once, for instance after the state file itself was lost: `{"maintenance": "restore-from-records", "apply": true}`.

Every month the hourly job restores `costlens-records` into the scratch table `costlens-records-drill`, compares the two and deletes
the scratch table (`RestoreDrillFailed`, alarm `RecordCopyAlarm`). The result is kept in the state's `meta` row `restore_drill`.

The made-up SaaS and AI provider rows the bad saves left behind can be listed, and removed with `"apply": true`:

```json
{"maintenance": "clear-sample", "apply": false}
```

## Hourly jobs and owner emails

The schedule starts the jobs function once an hour. It puts one message per workspace (aws, kubernetes, ai, saas, azure, gcp,
upkeep) on the jobs queue, and each runs as its own invocation, at most three at once. A failed step is recorded and counted
(`JobStepsFailed`, alarm `JobsErrorsAlarm`); an invocation that fails twice lands in the dead-letter queue (`JobsDeadLetterAlarm`).
If the queue refuses, the function does all the work itself as before.

Owner emails are written to the `mail_outbox` table first and then sent. One that fails is tried again by the `upkeep` job (after 5
minutes, 15 minutes, 1 hour, then every 3 hours, eight times in all); one given up raises `RecordCopyAlarm`. The one-time link in an
email is blanked once it is sent or given up.

## Ask conversations

Since 29 December 2026 Ask conversations are kept in the DynamoDB table `costlens-conversations` (one item per message, point-in-time
recovery, deletion protection), not in the state file. Items expire by themselves: a conversation after the chat retention since
its last message, a message three times that. Which workspace a conversation belongs to stays in the state (`cloud_items`). The
conversations still in the state were moved with `{"maintenance": "move-conversations", "apply": true}`, which copies, checks
every message, and only then removes them from the state.



## Optimize rules (costlens-rules)

Every Optimize rule of AWS, Azure, Google Cloud and Kubernetes is one item in the DynamoDB table `costlens-rules`: `pk` is the cloud
(`aws`, `azure`, `gcp`, `k8s`), `sk` the rule id, and each earlier version is kept as `<id>#v000001` and so on. Nothing of the rules is
in the code since 29 December 2026; the program keeps only the measuring and each threshold's allowed range.
The index `by-service` gives one service's rules in one query: its key `svc` is `<cloud>#<service>` (`aws#rds`,
`azure#virtual-machine`, `k8s#k8s-workload`), set only on the current version of each rule, worked out by `rules_store.service_of`.

- Who edits: the emails in the stack parameter `RuleEditors` (the CostLens team), from Optimize > Rules. Customers and their
  administrators can read the rules, never change them. Every edit is a new version with who and why, refused if someone saved first.
- Safety: point-in-time recovery (35 days), deletion protection, daily backup with the records, every change in the locked journal under
  `journal/rules/`. Each successful read is also kept in the state bucket at `rules/<cloud>.json`.
- If the table cannot be read, CostLens uses that last copy and the alarm `RecordCopyAlarm` fires (metric `RulesUnavailable`).
- To roll a rule back: open it in Optimize > Rules, read its earlier versions, and save the old values as a new version.
- First fill: put the documents of `application/tests/fixtures/rules/<cloud>.json` with `attribute_not_exists(sk)`, so a rule already
  in the table, edited or not, is never overwritten (rules_store.seed does the same).
