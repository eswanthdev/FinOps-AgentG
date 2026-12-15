# Hosting CostLens on AWS

## US East (us-east-1): real billing data, three templates

This is the current setup. The sections after this one describe the older `eu-central-1` deployment with AgentCore agents.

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

## Older setup: eu-central-1

This stack hosts the application UI behind an HTTPS load balancer and Cognito. It does not configure customer
source exports, S3/Glue/Athena access, Storage Lens telemetry, or cloud recommendation publishers. Follow
[AWS onboarding](../../docs/AWS_ONBOARDING.md) and [Cloud UI](../../docs/CLOUD_UI.md) before enabling live data.
The deployment has not been validated against your AWS account; review the template and permissions before use.

Every step below creates or changes paid AWS resources. Each one needs explicit approval first. Do not put credentials
in code or chat: sign in on your own machine with `aws sso login`.

## What you need first

- A separate non-production AWS account, region `eu-central-1`.
- The AWS CLI v2 and Docker on the machine that deploys.
- A domain or subdomain whose DNS you control, for example `costlens.example.com`.

## 1. Certificate

Request an ACM certificate for the domain in `eu-central-1`, add the DNS validation record, and wait until it is issued.

## 2. Image repository

```bash
aws cloudformation deploy --region eu-central-1 --stack-name costlens-ecr --template-file deploy/aws/costlens-ecr.yaml
```

## 3. Build and push the image

Tags are immutable, so use a new tag for every build, such as the short commit id. Build for `linux/amd64`.
On Windows, run the login below in Git Bash: Windows PowerShell 5.1 pipes broke it with a 400 error.

```bash
aws ecr get-login-password --region eu-central-1 | docker login --username AWS --password-stdin <account>.dkr.ecr.eu-central-1.amazonaws.com
docker build --platform linux/amd64 --build-arg WITH_BEDROCK=true -t <repository-uri>:<tag> .
docker push <repository-uri>:<tag>
```

## 4. Main stack

```bash
aws cloudformation deploy --region eu-central-1 --stack-name costlens-demo --template-file deploy/aws/costlens-demo.yaml --capabilities CAPABILITY_IAM --parameter-overrides DomainName=<domain> CertificateArn=<arn> ImageUri=<repository-uri>:<tag> RepositoryArn=<arn> CognitoDomainPrefix=<prefix> BudgetEmail=<email>
```

The investigator uses Amazon Ergo 1.0 through the `global.amazon.ergo-1.0` inference profile and the Converse API. Model calls
are paid per use. Two things to know before the update:

- **Data location:** Ergo has no EU profile. The global profile can process prompts in any commercial Region, and prompts hold
  account names and cost figures. Confirm that this is acceptable for each customer.
- **Request shape:** Ergo rejects `temperature` and `cachePoint`. Effort is set with `COSTLENS_REASONING_EFFORT` (default `low`).

### Switch the deployed Visualize agent

The live site answers through AgentCore, so the model is set on the `costlens_visualize` runtime, not on the web server:

1. Allow `bedrock:InvokeModel` on the runtime's role for `arn:aws:bedrock:eu-central-1:<account>:inference-profile/global.amazon.ergo-1.0`,
   `arn:aws:bedrock:*::foundation-model/amazon.ergo-1.0` and `arn:aws:bedrock:::foundation-model/amazon.ergo-1.0`.
2. Update the runtime code, with `COSTLENS_MODEL_PROVIDER=bedrock-converse` and `COSTLENS_BEDROCK_MODEL=global.amazon.ergo-1.0`.
   Update the code too: the old code allows a specialist 45 seconds, and Ergo test calls took 8 to 19 seconds each (Dec 2026).
3. Release the web image, then ask three questions in one conversation.

Point the domain at the `LoadBalancerDns` output with a CNAME record.

## 5. Add users

Sign-up is off. Add each person in the Cognito user pool. Cognito sends them a temporary password.

## 6. Check before sharing the link

- [ ] `http://<domain>` redirects to HTTPS.
- [ ] Opening the site asks for a login.
- [ ] Port 8765 on the server's public IP does not answer.
- [ ] The target group shows the server as healthy.
- [ ] The app reports the expected backend and current source coverage.
- [ ] Logs appear in the `/costlens/demo` log group.
- [ ] The scheduled volume backup is present; it backs up application state only.
- [ ] The budget alert email address is right.
- [ ] The top bar says "AI-assisted mode", and a question shows "What the agent did".
- [ ] With the model turned off, answers fall back to fixed rules and say so.

## Update

Push a new tag, then open a session with `aws ssm start-session --target <ServerId>` and replace the container with the
new image. Changing `ImageUri` on the stack alone does not do this, because the start script only runs on first boot.
Expect a short outage.

## Rollback

Run the previous image tag the same way. If the server is lost, restore a snapshot.

## Remove everything

```bash
aws cloudformation delete-stack --region eu-central-1 --stack-name costlens-demo
```

The ECR stack needs its images deleted first. Snapshots made by the lifecycle policy stay until they are deleted by hand.

## Known limits

- One server, so updates and failures cause downtime.
- All users share one workspace and see each other's changes.
- MFA is off in the template. Turn it on if your company requires it.
- The login is not linked to app records, so "Approved" and "Implemented" stay unverified.
- The server has a public IP for outbound traffic only. The security group is what blocks inbound access, and the app
  trusts that, so never add an inbound rule to it.
- Costs in the plan were estimates from memory. Check the AWS pricing calculator first.
