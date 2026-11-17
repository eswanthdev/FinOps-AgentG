"""Release the workflow on existing pilot resources, with explicit rollback artifacts.

No new host, bucket, database service, telemetry subscription or resource-remediation
permission is created. Each command is a bounded independently reviewable stage.
"""
import argparse
import hashlib
import io
import json
import os
from pathlib import Path
import tarfile
import urllib.request
import zipfile
from datetime import datetime, timezone
import boto3

ROOT = Path(__file__).resolve().parents[2]
ACCOUNT, REGION = "207423186978", "eu-central-1"


def save(path, value):
    path.write_text(json.dumps(value, indent=2, default=str)+"\n", encoding="utf-8")


class Release:
    def __init__(self, profile):
        self.session = boto3.Session(profile_name=profile, region_name=REGION)
        if self.session.client("sts").get_caller_identity()["Account"] != ACCOUNT:
            raise ValueError("Wrong deployment account.")
        self.pilot = json.loads((ROOT/"var/scoped-pilot-deployment.json").read_text())
        self.modules = json.loads((ROOT/"var/module-agents-deployment.json").read_text())
        self.scope = json.loads((ROOT/"var/scoped-athena.json").read_text())
        self.bucket = self.pilot["results_bucket"]
        self.snapshot = f"s3://{self.bucket}/workflow/current.json"
        self.path = ROOT/"var/workflow-release.json"
        self.state = json.loads(self.path.read_text()) if self.path.exists() else {}
        cf = self.session.client("cloudformation")
        outputs = {v["OutputKey"]: v["OutputValue"] for v in cf.describe_stacks(StackName="costlens-demo")["Stacks"][0]["Outputs"]}
        self.instance, self.pool = outputs["ServerId"], outputs["UserPoolId"]
        self.role = cf.describe_stack_resource(StackName="costlens-demo", LogicalResourceId="ServerRole")["StackResourceDetail"]["PhysicalResourceId"]

    def command(self, script, comment, timeout=1200):
        result = self.session.client("ssm").send_command(InstanceIds=[self.instance], DocumentName="AWS-RunShellScript",
                 Parameters={"commands": [script], "executionTimeout": [str(timeout)]}, TimeoutSeconds=timeout, Comment=comment)
        self.state["command_id"] = result["Command"]["CommandId"]
        self.state["instance_id"] = self.instance
        save(self.path, self.state)
        print(json.dumps({"command_id": self.state["command_id"], "instance_id": self.instance, "stage": comment}))

    def status(self):
        r = self.session.client("ssm").get_command_invocation(CommandId=self.state["command_id"], InstanceId=self.instance)
        print(json.dumps({"status": r["Status"], "output": r.get("StandardOutputContent", "")[-7000:], "errors": r.get("StandardErrorContent", "")[-2000:]}))

    def inspect(self):
        self.command("""set -eu
docker inspect costlens --format '{{.Config.Image}}'
docker exec costlens python - <<'PY'
PY
df -h /data
docker ps --format '{{.Names}} {{.Status}}'
""", "Inspect existing workflow host", 60)

    def prepare(self):
        from costlens.agent.module_eval import release_gate
        release_gate(ROOT/"var/workflow-release-evals.json")
        package = io.BytesIO()
        with tarfile.open(fileobj=package, mode="w:gz") as archive:
            for path in sorted((ROOT/"costlens").rglob("*")):
                if path.is_file() and "__pycache__" not in path.parts and path.suffix != ".pyc":
                    archive.add(path, arcname=path.relative_to(ROOT).as_posix())
            archive.add(ROOT/"Dockerfile.cloud", arcname="Dockerfile.cloud")
        body = package.getvalue()
        digest = hashlib.sha256(body).hexdigest()
        key = f"artifacts/workflow-{digest[:20]}.tar.gz"
        self.session.client("s3").put_object(Bucket=self.bucket, Key=key, Body=body, ExpectedBucketOwner=ACCOUNT, ServerSideEncryption="AES256")
        self.state.update(source_sha256=digest, source_key=key, image=f"{ACCOUNT}.dkr.ecr.{REGION}.amazonaws.com/costlens:workflow-{digest[:20]}")
        save(self.path, self.state)
        self.session.client("iam").put_role_policy(RoleName=self.role, PolicyName="costlens-workflow-artifacts", PolicyDocument=json.dumps({"Version": "2012-10-17", "Statement": [
            {"Effect": "Allow", "Action": ["s3:GetObject"], "Resource": f"arn:aws:s3:::{self.bucket}/artifacts/workflow-*"},
            {"Effect": "Allow", "Action": ["s3:PutObject"], "Resource": f"arn:aws:s3:::{self.bucket}/workflow/*"},
            {"Effect": "Allow", "Action": ["pricing:GetProducts"], "Resource": "*"}]}))
        script = f"""set -euo pipefail
DIR='/var/lib/costlens-deployments/workflow-{digest[:20]}'
install -d -m 700 "$DIR"
for attempt in 1 2 3; do
  if aws s3 cp 's3://{self.bucket}/{key}' "$DIR/source.tar.gz" --region {REGION} --only-show-errors; then break; fi
  sleep 5
done
echo '{digest}  '"$DIR/source.tar.gz" | sha256sum -c -
tar -xzf "$DIR/source.tar.gz" -C "$DIR"
docker build --build-arg ENABLE_OBSERVABILITY=true -f "$DIR/Dockerfile.cloud" -t '{self.state['image']}' "$DIR"
docker image inspect '{self.state['image']}' --format '{{{{.Id}}}}'
"""
        self.command(script, "Build immutable workflow image on existing host")

    def agents(self):
        from costlens.agent.cloud_tools import SPECS, gateway_schema
        from costlens.agent.coordinator import active_contracts
        os.environ["COSTLENS_WORKFLOW_ENABLED"] = "true"
        from deploy.aws.deploy_module_agents import Deployment
        deployment = Deployment(self.session)
        # Recover a locally stale deployment ledger only from the live runtime's
        # registered, content-addressed artifact; never trust an arbitrary zip.
        current_artifact = self.session.client("bedrock-agentcore-control").get_agent_runtime(
            agentRuntimeId=self.modules["runtimes"]["coordinator"]["id"])["agentRuntimeArtifact"]
        cached_digest = hashlib.sha256((ROOT/"var/module-runtime.zip").read_bytes()).hexdigest()[:20]
        if current_artifact["codeConfiguration"]["code"]["s3"]["prefix"].endswith(cached_digest+".zip"):
            deployment.state["artifact"] = current_artifact
        deployment.artifact(ROOT/"var/runtime-linux-arm64", reuse_sdk=True)
        self.modules["artifact"] = deployment.state["artifact"]
        core, lamb, iam = (self.session.client(s) for s in ("bedrock-agentcore-control", "lambda", "iam"))
        function = lamb.get_function(FunctionName=self.pilot["lambda_arn"])
        with urllib.request.urlopen(function["Code"]["Location"], timeout=30) as response:
            original = response.read(50_000_001)
        if len(original) > 50_000_000:
            raise ValueError("Existing tool package exceeds bound.")
        if not (ROOT/"var/workflow-previous-tools.zip").exists():
            (ROOT/"var/workflow-previous-tools.zip").write_bytes(original)
            save(ROOT/"var/workflow-previous-tool-config.json", function["Configuration"])
        package = io.BytesIO()
        with zipfile.ZipFile(io.BytesIO(original)) as old, zipfile.ZipFile(package, "w", zipfile.ZIP_DEFLATED) as out:
            for name in old.namelist():
                if not name.startswith("costlens/"):
                    out.writestr(name, old.read(name))
            for path in (ROOT/"costlens").rglob("*.py"):
                out.write(path, path.relative_to(ROOT).as_posix())
        lamb.update_function_code(FunctionName=self.pilot["lambda_arn"], ZipFile=package.getvalue())
        lamb.get_waiter("function_updated_v2").wait(FunctionName=self.pilot["lambda_arn"])
        env = {**function["Configuration"].get("Environment", {}).get("Variables", {}), "COSTLENS_WORKFLOW_SNAPSHOT_URI": self.snapshot,
               "COSTLENS_WORKFLOW_ENABLED": "true", "COSTLENS_WORKSPACE_ID": self.scope["workspace_id"],
               "COSTLENS_COLLECTOR_CONFIG": json.dumps({"accounts": [ACCOUNT], "regions": [REGION]})}
        lamb.update_function_configuration(FunctionName=self.pilot["lambda_arn"], Environment={"Variables": env})
        iam.put_role_policy(RoleName=function["Configuration"]["Role"].split("/")[-1], PolicyName="costlens-workflow-read", PolicyDocument=json.dumps({"Version": "2012-10-17", "Statement": [{"Effect": "Allow", "Action": ["s3:GetObject"], "Resource": f"arn:aws:s3:::{self.bucket}/workflow/*"}]}))
        iam.put_role_policy(RoleName=function["Configuration"]["Role"].split("/")[-1], PolicyName="costlens-native-read-collectors", PolicyDocument=json.dumps({"Version": "2012-10-17", "Statement": [
            {"Effect": "Allow", "Action": ["ec2:DescribeInstances", "ec2:DescribeVolumes", "ec2:DescribeAddresses", "ec2:DescribeNatGateways", "ec2:DescribeReservedInstances", "rds:DescribeDBInstances", "rds:DescribeReservedDBInstances", "cloudwatch:GetMetricStatistics",
                "ce:GetSavingsPlansCoverage", "ce:GetSavingsPlansUtilization", "ce:GetReservationCoverage", "ce:GetReservationUtilization", "ce:GetSavingsPlansPurchaseRecommendation", "ce:GetReservationPurchaseRecommendation", "savingsplans:DescribeSavingsPlans"], "Resource": "*"}]}))
        previous_path = ROOT/"var/workflow-previous-runtimes.json"
        previous = json.loads(previous_path.read_text()) if previous_path.exists() else {}
        for role in ("visualize", "optimize", "operate", "coordinator"):
            runtime = self.modules["runtimes"][role]
            current = core.get_agent_runtime(agentRuntimeId=runtime["id"])
            previous.setdefault(role, {k: current[k] for k in ("agentRuntimeArtifact", "roleArn", "environmentVariables", "networkConfiguration", "protocolConfiguration")})
            save(ROOT/"var/workflow-previous-runtimes.json", previous)
            if role != "coordinator":
                gateway = self.modules["gateways"][role]
                names = active_contracts()[role].tools | ({"dashboard_query", "dashboard_dimensions", "dashboard_status"} if role == "visualize" else set())
                core.update_gateway_target(gatewayIdentifier=gateway["id"], targetId=gateway["target_id"], name="finops",
                    targetConfiguration={"mcp": {"lambda": {"lambdaArn": self.pilot["lambda_arn"], "toolSchema": {"inlinePayload": [
                        {"name": s["name"], "description": s["description"], "inputSchema": gateway_schema(s["input_schema"])} for s in SPECS if s["name"] in names]}}}},
                    credentialProviderConfigurations=[{"credentialProviderType": "GATEWAY_IAM_ROLE"}])
            env = {**current["environmentVariables"], "COSTLENS_WORKFLOW_ENABLED": "true", "COSTLENS_WORKSPACE_ID": self.scope["workspace_id"]}
            result = core.update_agent_runtime(agentRuntimeId=runtime["id"], roleArn=current["roleArn"], agentRuntimeArtifact=deployment.state["artifact"],
                       environmentVariables=env, networkConfiguration=current["networkConfiguration"], protocolConfiguration=current["protocolConfiguration"], requestHeaderConfiguration={"requestHeaderAllowlist": ["traceparent"]})
            self.state.setdefault("runtime_versions", {})[role] = result["agentRuntimeVersion"]
            self.modules["runtimes"][role]["version"] = result["agentRuntimeVersion"]
            self.modules["runtimes"][role]["artifact"] = deployment.state["artifact"]
            save(ROOT/"var/module-agents-deployment.json", self.modules)
            save(self.path, self.state)
            deployment.wait_runtime(runtime["id"])
            print(role+" updated", flush=True)
        evaluation = io.BytesIO()
        with zipfile.ZipFile(evaluation, "w", zipfile.ZIP_DEFLATED) as archive:
            archive.write(ROOT/"costlens/agent/online_eval.py", "online_eval.py")
        lamb.update_function_code(FunctionName="costlens-module-contract-eval", ZipFile=evaluation.getvalue())

    def ui(self):
        elb = self.session.client("elbv2")
        lb = next(v for v in elb.describe_load_balancers()["LoadBalancers"] if v["DNSName"].startswith("costle-LoadB-"))
        listener = next(v for v in elb.describe_listeners(LoadBalancerArn=lb["LoadBalancerArn"])["Listeners"] if v["Port"] == 443)
        auth = next(v["AuthenticateCognitoConfig"] for v in listener["DefaultActions"] if v["Type"] == "authenticate-cognito")
        users = self.session.client("cognito-idp").list_users(UserPoolId=self.pool)["Users"]
        subjects = [next(a["Value"] for a in u["Attributes"] if a["Name"] == "sub") for u in users if u["Enabled"] and u["UserStatus"] == "CONFIRMED"]
        if len(subjects) != 1:
            raise ValueError("This pilot migration expects its one existing owner; configure roles explicitly for additional users.")
        env = {"COSTLENS_WORKFLOW_ENABLED": "true", "COSTLENS_WORKSPACE_ID": self.scope["workspace_id"],
               "COSTLENS_ALB_ARN": lb["LoadBalancerArn"], "COSTLENS_OIDC_CLIENT": auth["UserPoolClientId"],
               "COSTLENS_OIDC_ISSUER": f"https://cognito-idp.{REGION}.amazonaws.com/{self.pool}",
               "COSTLENS_NATIVE_PRICING": "true", "COSTLENS_ACCESS_POLICY": json.dumps({subjects[0]: {"role": "administrator", "all_accounts": True}})}
        worker = {"sources": [], "publication": {"uri": self.snapshot, "region": REGION, "account_id": ACCOUNT}, "backup_directory": "/data/backups"}
        stamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
        config = json.dumps({"environment": env, "worker": worker})
        import base64
        encoded = base64.b64encode(config.encode()).decode()
        script = r"""set -euo pipefail
DIR='/var/lib/costlens-deployments/workflow-__DIGEST__'
IMAGE='__IMAGE__'
BACKUP='costlens-before-workflow-__STAMP__'
IMAGE=$(docker image inspect "$IMAGE" --format '{{.Id}}')
docker inspect costlens > "$DIR/previous-container.json"
docker inspect costlens --format '{{range .Config.Env}}{{println .}}{{end}}' > "$DIR/previous.env"
chmod 600 "$DIR/previous.env" "$DIR/previous-container.json"
printf '%s' '__CONFIG__' | base64 -d > "$DIR/config.json"
python3 - "$DIR" <<'PY'
import json,sys,pathlib
root=pathlib.Path(sys.argv[1]); config=json.loads((root/'config.json').read_text())
old=dict(line.split('=',1) for line in (root/'previous.env').read_text().splitlines() if '=' in line)
old.update(config['environment'])
(root/'workflow.env').write_text(''.join(k+'='+v+'\n' for k,v in old.items()))
pathlib.Path('/data/workflow-config.json').write_text(json.dumps(config['worker']))
PY
chmod 600 "$DIR/workflow.env"
chmod 644 /data/workflow-config.json
rollback() {
  if docker inspect 'costlens-worker-before-__STAMP__' >/dev/null 2>&1; then
    docker stop costlens-workflow-worker >/dev/null 2>&1 || true
    docker rename costlens-workflow-worker 'costlens-worker-failed-__STAMP__' >/dev/null 2>&1 || true
    docker rename 'costlens-worker-before-__STAMP__' costlens-workflow-worker
    docker start costlens-workflow-worker
  fi
  if docker inspect "$BACKUP" >/dev/null 2>&1; then
    docker stop costlens >/dev/null 2>&1 || true
    docker rename costlens 'costlens-failed-workflow-__STAMP__' >/dev/null 2>&1 || true
    docker rename "$BACKUP" costlens
  fi
  docker start costlens
}
trap 'rollback' ERR
if docker inspect costlens-workflow-worker >/dev/null 2>&1; then
  docker stop costlens-workflow-worker
  docker rename costlens-workflow-worker 'costlens-worker-before-__STAMP__'
fi
docker stop costlens
docker run --rm -v /data:/data --entrypoint python "$IMAGE" -c "import sqlite3; s=sqlite3.connect('/data/costlens-demo.sqlite'); d=sqlite3.connect('/data/workflow-backup-__STAMP__.sqlite'); s.backup(d); assert d.execute('pragma integrity_check').fetchone()[0]=='ok'; print('Transactional backup and restore integrity verified')"
docker rename costlens "$BACKUP"
docker run -d --name costlens --restart unless-stopped -p 8765:8765 -v /data:/data --env-file "$DIR/workflow.env" --log-driver awslogs --log-opt awslogs-region=eu-central-1 --log-opt awslogs-group=/costlens/demo "$IMAGE"
for attempt in $(seq 1 30); do if curl -fsS http://127.0.0.1:8765/healthz >/dev/null; then break; fi; sleep 2; done
curl -fsS http://127.0.0.1:8765/healthz
test "$(curl -s -o /dev/null -w '%{http_code}' -H 'Host: costlens.cloudaip.com' -H 'x-amzn-oidc-identity: deployment-check' http://127.0.0.1:8765/api/workflow/overview)" = '403'
docker run --rm -v /data:/data --env-file "$DIR/workflow.env" --entrypoint python "$IMAGE" -m costlens workflow-worker --db /data/costlens-demo.sqlite --config /data/workflow-config.json --once
docker run --rm -v /data:/data --entrypoint python "$IMAGE" -c "import sqlite3; c=sqlite3.connect('/data/costlens-demo.sqlite'); failures=c.execute(\"select kind,last_error from wf_jobs where status in ('failed','pending') and last_error!=''\").fetchall(); print('Worker failures:', failures); assert not failures"
docker run -d --name costlens-workflow-worker --restart unless-stopped -v /data:/data --env-file "$DIR/workflow.env" --log-driver awslogs --log-opt awslogs-region=eu-central-1 --log-opt awslogs-group=/costlens/demo --entrypoint python "$IMAGE" -m costlens workflow-worker --db /data/costlens-demo.sqlite --config /data/workflow-config.json
trap - ERR
printf 'Workflow healthy; unauthenticated API rejected. Rollback: %s\n' "$BACKUP"
"""
        for key, value in {"__DIGEST__": self.state["source_sha256"][:20], "__IMAGE__": self.state["image"], "__STAMP__": stamp, "__CONFIG__": encoded}.items():
            script = script.replace(key, value)
        self.state["rollback_container"] = "costlens-before-workflow-"+stamp
        self.state["database_backup"] = "/data/workflow-backup-"+stamp+".sqlite"
        save(self.path, self.state)
        self.command(script, "Enable verified workflow and persistent worker")

    def enforce(self):
        """Enable only after the authenticated application is successfully verified."""
        core, lamb = self.session.client("bedrock-agentcore-control"), self.session.client("lambda")
        from deploy.aws.deploy_module_agents import Deployment
        deployment = Deployment(self.session)
        for role in ("visualize", "optimize", "operate", "coordinator"):
            runtime = self.modules["runtimes"][role]
            current = core.get_agent_runtime(agentRuntimeId=runtime["id"])
            result = core.update_agent_runtime(agentRuntimeId=runtime["id"], roleArn=current["roleArn"], agentRuntimeArtifact=current["agentRuntimeArtifact"],
                environmentVariables={**current["environmentVariables"], "COSTLENS_REQUIRE_ACCESS_CONTEXT": "true"},
                networkConfiguration=current["networkConfiguration"], protocolConfiguration=current["protocolConfiguration"], requestHeaderConfiguration={"requestHeaderAllowlist": ["traceparent"]})
            self.state.setdefault("runtime_versions", {})[role] = result["agentRuntimeVersion"]
            self.modules["runtimes"][role]["version"] = result["agentRuntimeVersion"]
            save(self.path, self.state)
            save(ROOT/"var/module-agents-deployment.json", self.modules)
            deployment.wait_runtime(runtime["id"])
            print(role+" requires trusted context", flush=True)
        function = lamb.get_function_configuration(FunctionName=self.pilot["lambda_arn"])
        lamb.update_function_configuration(FunctionName=self.pilot["lambda_arn"], Environment={"Variables": {
            **function["Environment"]["Variables"], "COSTLENS_REQUIRE_ACCESS_CONTEXT": "true"}})
        self.state["trusted_context_required"] = True
        save(self.path, self.state)


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("stage", choices=["inspect", "prepare", "agents", "ui", "enforce", "status"])
    p.add_argument("--profile", default="costlens-demo")
    args = p.parse_args()
    getattr(Release(args.profile), args.stage)()


if __name__ == "__main__":
    main()
