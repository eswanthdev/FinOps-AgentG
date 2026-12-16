"""Deploy the CostLens Investigation Agent: Lambda tools -> AgentCore Gateway (MCP, AWS_IAM) -> AgentCore Runtime.

    python infrastructure/agentcore/deploy_agent.py --config var/finops-lake.json plan      # print roles/policies, change nothing
    python infrastructure/agentcore/deploy_agent.py --config var/finops-lake.json roles     # 3 least-privilege IAM roles
    python infrastructure/agentcore/deploy_agent.py --config var/finops-lake.json tools     # Lambda + Gateway + target
    python infrastructure/agentcore/deploy_agent.py --config var/finops-lake.json runtime   # AgentCore runtime (code artifact)
    python infrastructure/agentcore/deploy_agent.py --config var/finops-lake.json update    # code-only update of Lambda and runtime
    python infrastructure/agentcore/deploy_agent.py --config var/finops-lake.json check     # health/status through the runtime

Requires var/athena-scope.json (infrastructure/agentcore/finops_lake.py scope) and, for the runtime, a vendored
boto3 in var/runtime-sdk (pip install --target var/runtime-sdk boto3). State: var/agent-deployment.json.
Every resource is tagged Project=CostLens, Component=FinOpsAgent; existing resources without that tag are refused.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import sys
import time
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
APPLICATION = ROOT / "application"
sys.path.insert(0, str(APPLICATION))
STATE = ROOT / "var/agent-deployment.json"
TAGS = {"Project": "CostLens", "Component": "FinOpsAgent"}
NAME = "costlens-finops"
RUNTIME_NAME = "costlens_finops"
EU_REGIONS = ("eu-central-1", "eu-central-2", "eu-west-1", "eu-west-2", "eu-west-3", "eu-north-1", "eu-south-1", "eu-south-2")


def allow(actions, resources, **extra):
    return {"Effect": "Allow", "Action": actions, "Resource": resources, **extra}


def trust_policy(service, kind, account, region):
    trust = {"Effect": "Allow", "Principal": {"Service": service}, "Action": "sts:AssumeRole"}
    if kind:
        name = {"gateway": NAME, "runtime": RUNTIME_NAME}[kind]
        trust["Condition"] = {"StringEquals": {"aws:SourceAccount": account},
                              "ArnLike": {"aws:SourceArn": f"arn:aws:bedrock-agentcore:{region}:{account}:{kind}/{name}-*"}}
    return {"Version": "2012-10-17", "Statement": [trust]}


def split(uri):
    bucket, _, key = uri[len("s3://"):].partition("/")
    return bucket, key


class Deployment:
    def __init__(self, config, session, scope_file):
        self.c, self.session = config, session
        self.region, self.account = config["region"], config["account_id"]
        self.scope_raw = json.loads(Path(scope_file).read_text())
        from costlens.query.athena import AthenaScope
        self.scope = AthenaScope.from_dict(self.scope_raw)
        if (self.scope.account_id, self.scope.region) != (self.account, self.region):
            raise ValueError("scope file belongs to another account or region")
        self.model = config.get("model", "eu.anthropic.claude-opus-5-5")
        self.tiers = config.get("model_tiers") or {"summary": self.model, "variance": self.model, "investigation": self.model}
        self.artifact_bucket, self.artifact_prefix = split(config.get("artifact_uri", self.scope.results_uri.replace("/costlens/", "/costlens-artifacts/")))
        self.state = json.loads(STATE.read_text()) if STATE.exists() else {}
        self.function = NAME + "-tools"
        self.function_arn = f"arn:aws:lambda:{self.region}:{self.account}:function:{self.function}"

    def save(self, **values):
        self.state.update(values, account=self.account, region=self.region)
        STATE.parent.mkdir(parents=True, exist_ok=True)
        STATE.write_text(json.dumps(self.state, indent=2))

    def environment(self):
        variables = {"COSTLENS_ATHENA_SCOPE_FILE": "/var/task/athena-scope.json", "COSTLENS_GATEWAY_TARGET": "finops",
                     "COSTLENS_GOVERNANCE_FILE": "/var/task/governance-policies.json"}
        if self.c.get("rules_table"):
            variables["COSTLENS_RULES_TABLE"] = self.c["rules_table"]
        return {"Variables": variables}

    # ---------------------------------------------------------------- IAM
    def policies(self):
        r, a, s = self.region, self.account, self.scope
        glue = {f"arn:aws:glue:{r}:{a}:catalog"}
        for source, value in s.tables.items():
            database, table = value.split(".") if "." in value else (s.database, value)
            glue |= {f"arn:aws:glue:{r}:{a}:database/{database}", f"arn:aws:glue:{r}:{a}:table/{database}/{table}"}
        results_bucket, results_prefix = split(s.results_uri)
        tools = [
            allow(["athena:GetWorkGroup", "athena:StartQueryExecution", "athena:GetQueryExecution",
                   "athena:GetQueryResults", "athena:StopQueryExecution"], f"arn:aws:athena:{r}:{a}:workgroup/{s.workgroup}"),
            allow(["glue:GetDatabase", "glue:GetTable", "glue:GetPartition", "glue:GetPartitions", "glue:BatchGetPartition"], sorted(glue)),
            allow(["s3:GetObject"], sorted({f"arn:aws:s3:::{b}/{p}*" for b, p in map(split, s.locations.values())})),
            allow(["s3:GetBucketLocation"], sorted({f"arn:aws:s3:::{split(u)[0]}" for u in [*s.locations.values(), s.results_uri]})),
            allow(["s3:PutObject", "s3:GetObject", "s3:AbortMultipartUpload", "s3:ListMultipartUploadParts"],
                  f"arn:aws:s3:::{results_bucket}/{results_prefix}*"),
            allow(["s3:ListBucket"], f"arn:aws:s3:::{results_bucket}", Condition={"StringLike": {"s3:prefix": [results_prefix, results_prefix + "*"]}}),
            allow(["logs:CreateLogStream", "logs:PutLogEvents"], f"arn:aws:logs:{r}:{a}:log-group:/aws/lambda/{self.function}:*")]
        by_bucket = {}
        for bucket, prefix in map(split, s.locations.values()):
            by_bucket.setdefault(bucket, []).extend([prefix, prefix + "*"])
        tools += [allow(["s3:ListBucket"], f"arn:aws:s3:::{b}", Condition={"StringLike": {"s3:prefix": sorted(p)}}) for b, p in sorted(by_bucket.items())]
        governance = self.c.get("governance") or {}
        # Optimize: Cost Explorer commitment data (read-only, capped by COSTLENS_CE_MONTHLY_USD) and Price List for rule savings.
        # These APIs have no resource-level permissions, so the resource must be "*".
        tools.append(allow(["ce:GetSavingsPlansUtilization", "ce:GetSavingsPlansUtilizationDetails", "ce:GetSavingsPlansCoverage",
                            "ce:GetSavingsPlansPurchaseRecommendation", "savingsplans:DescribeSavingsPlans",
                            "ce:GetReservationUtilization", "ce:GetReservationCoverage", "ce:GetReservationPurchaseRecommendation",
                            "pricing:GetProducts"], "*"))
        if self.c.get("rules_table"):
            # Optimize reads its rules (text, enabled flag, thresholds) from this one table; read-only.
            tools.append(allow("dynamodb:Scan", f"arn:aws:dynamodb:{r}:{a}:table/{self.c['rules_table']}"))
        if governance.get("budget_coverage"):
            tools.append(allow("budgets:ViewBudget", f"arn:aws:budgets::{a}:budget/*"))
        if governance.get("organization"):
            tools.append(allow(["organizations:DescribeOrganization", "organizations:ListRoots", "organizations:ListOrganizationalUnitsForParent",
                                "organizations:ListAccountsForParent", "organizations:ListPolicies", "organizations:ListTargetsForPolicy"], "*"))
        gateway = [allow("lambda:InvokeFunction", self.function_arn)]
        models = sorted({*self.tiers.values(), *([self.c["visualize_model"]] if self.c.get("visualize_model") else [])})
        foundation = sorted({m.split(".", 1)[1] if m.split(".", 1)[0] in ("eu", "us", "apac", "global") else m for m in models})
        runtime = [
            allow("bedrock-agentcore:InvokeGateway", f"arn:aws:bedrock-agentcore:{r}:{a}:gateway/{NAME}-*"),
            allow(["s3:GetObject"], f"arn:aws:s3:::{self.artifact_bucket}/{self.artifact_prefix}runtime-*.zip"),
            allow("bedrock:InvokeModel", [*(f"arn:aws:bedrock:{r}:{a}:inference-profile/{m}" for m in models),
                                          *(f"arn:aws:bedrock:{region}::foundation-model/{m}" for m in foundation for region in EU_REGIONS),
                                          # A global profile also needs the model in any Region and the Region-less ARN.
                                          *(arn + m.split(".", 1)[1] for m in models if m.startswith("global.")
                                            for arn in ("arn:aws:bedrock:*::foundation-model/", "arn:aws:bedrock:::foundation-model/"))]),
            allow(["logs:CreateLogGroup", "logs:CreateLogStream", "logs:DescribeLogStreams", "logs:PutLogEvents"],
                  f"arn:aws:logs:{r}:{a}:log-group:/aws/bedrock-agentcore/runtimes/{RUNTIME_NAME}-*")]
        return {NAME + "-tools": ("lambda.amazonaws.com", None, tools),
                NAME + "-gateway": ("bedrock-agentcore.amazonaws.com", "gateway", gateway),
                NAME + "-runtime": ("bedrock-agentcore.amazonaws.com", "runtime", runtime)}

    def plan(self):
        for name, (service, kind, statements) in self.policies().items():
            print(f"\nIAM role {name}:")
            print("  trust:", json.dumps(trust_policy(service, kind, self.account, self.region)))
            for st in statements:
                print("  ", st["Action"], "->", st["Resource"], st.get("Condition", ""))
        print(f"\nLambda {self.function}: python3.12, 512 MB, 150 s, package = costlens/*.py + athena-scope.json, environment {self.environment()['Variables']}")
        print(f"Gateway {NAME}: MCP, AWS_IAM auth, target 'finops' -> {self.function}")
        print(f"Runtime costlens_finops: model tiers {self.tiers}, artifact s3://{self.artifact_bucket}/{self.artifact_prefix}")

    def roles(self):
        iam = self.session.client("iam")
        arns = {}
        for name, (service, kind, statements) in self.policies().items():
            document = json.dumps(trust_policy(service, kind, self.account, self.region))
            try:
                role = iam.create_role(RoleName=name, AssumeRolePolicyDocument=document, Description="CostLens FinOps agent (least privilege)",
                                       Tags=[{"Key": k, "Value": v} for k, v in TAGS.items()])["Role"]
                print(f"created role {name}")
            except iam.exceptions.EntityAlreadyExistsException:
                role = iam.get_role(RoleName=name)["Role"]
                if {t["Key"]: t["Value"] for t in role.get("Tags", [])}.get("Component") != TAGS["Component"]:
                    raise ValueError(f"existing role {name} is not owned by this deployment")
                iam.update_assume_role_policy(RoleName=name, PolicyDocument=document)
                print(f"updated role {name}")
            iam.put_role_policy(RoleName=name, PolicyName="CostLensFinOps",
                                PolicyDocument=json.dumps({"Version": "2012-10-17", "Statement": statements}))
            arns[name] = role["Arn"]
        self.save(roles=arns)

    # ---------------------------------------------------------------- Lambda + Gateway
    def package(self, path, extra=None, sdk=None):
        path.parent.mkdir(parents=True, exist_ok=True)
        with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as archive:
            for file in sorted((APPLICATION / "costlens").rglob("*")):
                if file.suffix in (".py", ".json") and file.is_file() and "__pycache__" not in file.parts and "web" not in file.parts:
                    archive.write(file, file.relative_to(APPLICATION).as_posix())
            for name, text in (extra or {}).items():
                archive.writestr(name, text)
            if sdk:
                for file in sorted(sdk.rglob("*")):
                    if file.is_file() and "__pycache__" not in file.parts and file.suffix != ".pyc":
                        archive.write(file, file.relative_to(sdk).as_posix())
        return path.read_bytes()

    def lambda_code(self):
        extra = {"athena-scope.json": json.dumps(self.scope_raw)}
        if self.c.get("governance"):
            extra["governance-policies.json"] = json.dumps(self.c["governance"])
        return self.package(ROOT / "var/agent-tools.zip", extra)

    def tools(self):
        roles = self.state.get("roles") or sys.exit("run the roles stage first")
        lamb, logs = self.session.client("lambda"), self.session.client("logs")
        try:
            logs.create_log_group(logGroupName="/aws/lambda/" + self.function, tags=TAGS)
        except logs.exceptions.ResourceAlreadyExistsException:
            pass
        try:
            logs.put_retention_policy(logGroupName="/aws/lambda/" + self.function, retentionInDays=14)
        except logs.exceptions.ClientError as exc:
            if exc.response["Error"]["Code"] != "AccessDeniedException":
                raise
            print("warning: log retention not set (denied by account policy); the log group keeps the default retention")
        environment = self.environment()
        code = self.lambda_code()
        for attempt in range(6):  # new IAM roles take a few seconds to become assumable
            try:
                lamb.create_function(FunctionName=self.function, Runtime="python3.12", Role=roles[NAME + "-tools"],
                                     Handler="costlens.agent.cloud_tools.lambda_handler", Code={"ZipFile": code},
                                     Timeout=150, MemorySize=512, Environment=environment, Tags=TAGS,
                                     Description="CostLens fixed FinOps tools over scoped Athena (read-only)")
                print(f"created Lambda {self.function}")
                break
            except lamb.exceptions.InvalidParameterValueException as exc:
                if "role" not in str(exc).lower() or attempt == 5:
                    raise
                time.sleep(10)
            except lamb.exceptions.ResourceConflictException:
                if lamb.list_tags(Resource=self.function_arn)["Tags"].get("Component") != TAGS["Component"]:
                    raise ValueError("existing Lambda is not owned by this deployment")
                lamb.update_function_code(FunctionName=self.function, ZipFile=code)
                lamb.get_waiter("function_updated_v2").wait(FunctionName=self.function)
                lamb.update_function_configuration(FunctionName=self.function, Role=roles[NAME + "-tools"], Environment=environment,
                                                   Timeout=150, MemorySize=512)
                print(f"updated Lambda {self.function}")
                break
        lamb.get_waiter("function_active_v2").wait(FunctionName=self.function)
        core = self.session.client("bedrock-agentcore-control")
        if not self.state.get("gateway_id"):
            gateway = core.create_gateway(name=NAME, roleArn=roles[NAME + "-gateway"], authorizerType="AWS_IAM", protocolType="MCP",
                                          description="CostLens fixed read-only FinOps tools", tags=TAGS)
            self.save(gateway_id=gateway["gatewayId"], gateway_arn=gateway["gatewayArn"], gateway_url=gateway["gatewayUrl"])
            print(f"created gateway {gateway['gatewayId']}")
        self.wait(lambda: core.get_gateway(gatewayIdentifier=self.state["gateway_id"]), "gateway")
        self.target(core)
        self.save(lambda_arn=self.function_arn)

    def target(self, core):
        from costlens.agent.cloud_tools import SPECS, gateway_schema
        args = dict(gatewayIdentifier=self.state["gateway_id"], name="finops",
                    targetConfiguration={"mcp": {"lambda": {"lambdaArn": self.function_arn, "toolSchema": {"inlinePayload": [
                        {"name": s["name"], "description": s["description"], "inputSchema": gateway_schema(s["input_schema"])} for s in SPECS]}}}},
                    credentialProviderConfigurations=[{"credentialProviderType": "GATEWAY_IAM_ROLE"}])
        if self.state.get("target_id"):
            core.update_gateway_target(targetId=self.state["target_id"], **args)
        else:
            self.save(target_id=core.create_gateway_target(**args)["targetId"])
        self.wait(lambda: core.get_gateway_target(gatewayIdentifier=self.state["gateway_id"], targetId=self.state["target_id"]), "gateway target")
        print(f"gateway target ready with {len(args['targetConfiguration']['mcp']['lambda']['toolSchema']['inlinePayload'])} tools")

    @staticmethod
    def wait(get, label, attempts=60):
        for _ in range(attempts):
            status = get().get("status")
            if status == "READY":
                return
            if status in ("FAILED", "UPDATE_UNSUCCESSFUL", "CREATE_FAILED", "UPDATE_FAILED"):
                raise RuntimeError(f"{label} failed: {get().get('statusReasons') or get().get('failureReason')}")
            time.sleep(5)
        raise TimeoutError(f"{label} not ready")

    # ---------------------------------------------------------------- Runtime
    def runtime_artifact(self, sdk_dir):
        sdk = ROOT / sdk_dir
        if not (sdk / "boto3").is_dir():
            sys.exit(f"vendored boto3 missing: pip install --target {sdk_dir} boto3")
        code = self.package(ROOT / "var/agent-runtime.zip", {"cloud_entry.py": "from costlens.agent.cloud_runtime import main\nmain()\n"}, sdk)
        key = f"{self.artifact_prefix}runtime-{hashlib.sha256(code).hexdigest()[:16]}.zip"
        self.session.client("s3").put_object(Bucket=self.artifact_bucket, Key=key, Body=code, ServerSideEncryption="AES256",
                                             ExpectedBucketOwner=self.account, Tagging="Project=CostLens&Component=FinOpsAgent")
        print(f"uploaded s3://{self.artifact_bucket}/{key} ({len(code) // 1024} KB)")
        return {"codeConfiguration": {"code": {"s3": {"bucket": self.artifact_bucket, "prefix": key}},
                                      "runtime": "PYTHON_3_12", "entryPoint": ["cloud_entry.py"]}}

    def runtime(self, sdk_dir):
        if not self.state.get("gateway_url"):
            sys.exit("run the tools stage first")
        core = self.session.client("bedrock-agentcore-control")
        artifact = self.runtime_artifact(sdk_dir)
        env = {"COSTLENS_GATEWAY_URL": self.state["gateway_url"], "COSTLENS_MODEL_PROVIDER": "bedrock-converse",
               "COSTLENS_BEDROCK_MODEL": self.model, "COSTLENS_BEDROCK_REGION": self.region, "COSTLENS_TRACING": "json",
               "COSTLENS_MODEL_TIERS": json.dumps(self.tiers, separators=(",", ":"))}
        if self.c.get("visualize_model"):
            env["COSTLENS_VISUALIZE_MODEL"] = self.c["visualize_model"]
        common = dict(agentRuntimeArtifact=artifact, roleArn=self.state["roles"][NAME + "-runtime"],
                      networkConfiguration={"networkMode": "PUBLIC"}, protocolConfiguration={"serverProtocol": "HTTP"},
                      environmentVariables=env)
        if self.state.get("runtime_id"):
            core.update_agent_runtime(agentRuntimeId=self.state["runtime_id"], **common)
            print("updated runtime")
        else:
            runtime = core.create_agent_runtime(agentRuntimeName=RUNTIME_NAME, tags=TAGS,
                                                lifecycleConfiguration={"idleRuntimeSessionTimeout": 300, "maxLifetime": 900},
                                                description="CostLens Investigation Agent over the FinOps data lake (read-only tools)", **common)
            self.save(runtime_id=runtime["agentRuntimeId"], runtime_arn=runtime["agentRuntimeArn"])
            print(f"created runtime {runtime['agentRuntimeArn']}")
        self.wait(lambda: core.get_agent_runtime(agentRuntimeId=self.state["runtime_id"]), "runtime", attempts=120)
        print(f"runtime ready: {self.state['runtime_arn']}")

    def update(self, sdk_dir):
        lamb = self.session.client("lambda")
        lamb.update_function_code(FunctionName=self.function, ZipFile=self.lambda_code())
        lamb.get_waiter("function_updated_v2").wait(FunctionName=self.function)
        lamb.update_function_configuration(FunctionName=self.function, Environment=self.environment())
        lamb.get_waiter("function_updated_v2").wait(FunctionName=self.function)
        self.target(self.session.client("bedrock-agentcore-control"))
        self.runtime(sdk_dir)

    def check(self):
        from botocore.config import Config
        import uuid
        client = self.session.client("bedrock-agentcore", config=Config(read_timeout=175, retries={"max_attempts": 0}))
        for operation in ("health", "status"):
            response = client.invoke_agent_runtime(agentRuntimeArn=self.state["runtime_arn"], runtimeSessionId=str(uuid.uuid4()),
                                                   contentType="application/json", accept="application/json",
                                                   payload=json.dumps({"operation": operation}).encode())
            body = json.loads(response["response"].read())
            if operation == "status":
                data = (body.get("result") or {}).get("data_status") or {}
                body = {"status": body.get("status"), "data_through": data.get("data_through"),
                        "sources": [(s["key"], s["state"]) for s in data.get("sources", [])], "accounts": len(data.get("accounts", []))}
            print(operation, json.dumps(body)[:800])


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--config", required=True)
    parser.add_argument("--scope-file", default=str(ROOT / "var/athena-scope.json"))
    parser.add_argument("--sdk-dir", default="var/runtime-sdk")
    parser.add_argument("action", choices=("plan", "roles", "tools", "runtime", "update", "check"))
    args = parser.parse_args()
    import boto3
    config = json.loads(Path(args.config).read_text())
    session = boto3.Session(profile_name=config.get("profile"), region_name=config["region"])
    if session.client("sts").get_caller_identity()["Account"] != config["account_id"]:
        sys.exit("AWS credentials do not belong to the configured account")
    deployment = Deployment(config, session, args.scope_file)
    if args.action in ("runtime", "update"):
        getattr(deployment, args.action)(args.sdk_dir)
    else:
        getattr(deployment, args.action)()


if __name__ == "__main__":
    main()
