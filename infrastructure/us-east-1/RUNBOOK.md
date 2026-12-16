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
