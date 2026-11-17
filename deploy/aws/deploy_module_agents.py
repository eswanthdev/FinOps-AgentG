"""Authorized synthetic pilot rollout: observability first, then four scoped runtimes.

State/rollback snapshots are retained under ignored var/. This never writes to
customer export buckets and does not change the hosted application's routing.
"""
import argparse
import hashlib
import io
import json
from pathlib import Path
import time
import zipfile

import boto3
from botocore.exceptions import ClientError

from costlens.agent.cloud_tools import SPECS, gateway_schema
from costlens.agent.coordinator import CONTRACTS
from costlens.agent.module_eval import release_gate

ROOT = Path(__file__).resolve().parents[2]
ACCOUNT = "207423186978"
REGION = "eu-central-1"
OUTPUT = "/costlens/agent-evaluations"
TAGS = {"Project": "CostLens", "DataClass": "Synthetic", "Component": "ModuleAgents"}


def allow(actions, resources):
    return {"Effect": "Allow", "Action": actions, "Resource": resources}


def policy(statements):
    return {"Version": "2012-10-17", "Statement": statements}


class Deployment:
    def __init__(self, session):
        if session.client("sts").get_caller_identity()["Account"] != ACCOUNT:
            raise ValueError("Only the registered synthetic AWS account is allowed")
        self.session = session
        self.core, self.iam, self.logs, self.s3, self.lamb, self.xray = [session.client(s) for s in
            ("bedrock-agentcore-control", "iam", "logs", "s3", "lambda", "xray")]
        self.pilot = json.loads((ROOT/"var/scoped-pilot-deployment.json").read_text())
        if self.pilot["account"] != ACCOUNT or self.pilot["region"] != REGION:
            raise ValueError("Pilot scope mismatch")
        self.path = ROOT/"var/module-agents-deployment.json"
        self.state = json.loads(self.path.read_text()) if self.path.exists() else {"account": ACCOUNT, "region": REGION, "runtimes": {}, "gateways": {}}

    def save(self):
        self.path.write_text(json.dumps(self.state, indent=2, default=str)+"\n")

    def log_group(self, name):
        try:
            self.logs.create_log_group(logGroupName=name, tags=TAGS)
        except self.logs.exceptions.ResourceAlreadyExistsException:
            pass
        self.logs.put_retention_policy(logGroupName=name, retentionInDays=14)

    def role(self, name, service, statements):
        trust = policy([{"Effect": "Allow", "Principal": {"Service": service}, "Action": "sts:AssumeRole",
                         "Condition": {"StringEquals": {"aws:SourceAccount": ACCOUNT}}}])
        if service == "lambda.amazonaws.com":
            trust["Statement"][0].pop("Condition")
        try:
            arn = self.iam.create_role(RoleName=name, AssumeRolePolicyDocument=json.dumps(trust),
                                       Tags=[{"Key": k, "Value": v} for k, v in TAGS.items()])["Role"]["Arn"]
        except self.iam.exceptions.EntityAlreadyExistsException:
            arn = self.iam.get_role(RoleName=name)["Role"]["Arn"]
        self.iam.put_role_policy(RoleName=name, PolicyName="CostLensModuleScope", PolicyDocument=json.dumps(policy(statements)))
        return arn

    def artifact(self, sdk_dir, reuse_sdk=False):
        path = ROOT/"var/module-runtime.zip"
        cached = None
        if reuse_sdk:
            previous = path.read_bytes()
            digest = hashlib.sha256(previous).hexdigest()[:20]
            if not self.state["artifact"]["codeConfiguration"]["code"]["s3"]["prefix"].endswith(digest+".zip"):
                raise ValueError("Cached SDK archive does not match the registered artifact")
            cached = zipfile.ZipFile(io.BytesIO(previous))
        with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as archive:
            for file in (ROOT/"costlens").rglob("*.py"):
                archive.write(file, file.relative_to(ROOT).as_posix())
            if cached:
                for info in cached.infolist():
                    if not info.filename.startswith("costlens/") and info.filename != "cloud_entry.py":
                        archive.writestr(info, cached.read(info.filename))
                cached.close()
            else:
                for file in sdk_dir.rglob("*"):
                    if file.is_file() and "__pycache__" not in file.parts and file.suffix != ".pyc":
                        archive.write(file, file.relative_to(sdk_dir).as_posix())
            archive.writestr("cloud_entry.py", "from costlens.agent.cloud_runtime import main\nmain()\n")
        key = "artifacts/module-runtime-"+hashlib.sha256(path.read_bytes()).hexdigest()[:20]+".zip"
        response = self.s3.put_object(Bucket=self.pilot["results_bucket"], Key=key, Body=path.read_bytes(),
                                     ExpectedBucketOwner=ACCOUNT, ServerSideEncryption="AES256")
        self.state["artifact"] = {"codeConfiguration": {"code": {"s3": {"bucket": self.pilot["results_bucket"], "prefix": key,
                                                   "versionId": response["VersionId"]}}, "runtime": "PYTHON_3_12", "entryPoint": ["cloud_entry.py"]}}
        self.save()

    def observability(self):
        previous = self.xray.get_trace_segment_destination()
        self.state.setdefault("previous_trace_destination", previous.get("Destination"))
        self.save()
        resources = [f"arn:aws:logs:{REGION}:{ACCOUNT}:log-group:{name}:*" for name in ("aws/spans", "/aws/application-signals/data")]
        resource_policy = policy([{"Effect": "Allow", "Principal": {"Service": "xray.amazonaws.com"},
            "Action": "logs:PutLogEvents", "Resource": resources,
            "Condition": {"StringEquals": {"aws:SourceAccount": ACCOUNT}, "ArnLike": {"aws:SourceArn": f"arn:aws:xray:{REGION}:{ACCOUNT}:*"}}}])
        self.logs.put_resource_policy(policyName="CostLensTransactionSearch", policyDocument=json.dumps(resource_policy))
        self.log_group(OUTPUT)
        self.xray.update_trace_segment_destination(Destination="CloudWatchLogs")
        self.xray.update_indexing_rule(Name="Default", Rule={"Probabilistic": {"DesiredSamplingPercentage": 1}})
        trace_policy = policy([allow(["xray:PutSpans", "xray:PutTraceSegments"], "*")])
        self.iam.put_role_policy(RoleName="costlens-scoped-runtime", PolicyName="CostLensTracing", PolicyDocument=json.dumps(trace_policy))
        runtime = self.core.get_agent_runtime(agentRuntimeId=self.pilot["runtime_id"])
        self.state.setdefault("previous_combined_runtime", {k: runtime[k] for k in
            ("agentRuntimeArtifact", "environmentVariables", "roleArn", "networkConfiguration", "protocolConfiguration")})
        self.save()
        env = {**runtime["environmentVariables"], "COSTLENS_TRACING": "otel", "OTEL_SERVICE_NAME": "costlens-combined"}
        response = self.core.update_agent_runtime(agentRuntimeId=self.pilot["runtime_id"], roleArn=runtime["roleArn"],
            agentRuntimeArtifact=self.state["artifact"], environmentVariables=env,
            networkConfiguration=runtime["networkConfiguration"], protocolConfiguration=runtime["protocolConfiguration"])
        self.state["combined_version"] = response["agentRuntimeVersion"]
        self.save()
        self.wait_runtime(self.pilot["runtime_id"])
        self.evaluations()

    def wait_runtime(self, runtime_id):
        for _ in range(90):
            result = self.core.get_agent_runtime(agentRuntimeId=runtime_id)
            if result["status"] == "READY":
                return result
            if result["status"] in {"CREATE_FAILED", "UPDATE_FAILED"}:
                raise RuntimeError("AgentCore runtime failed: "+str(result.get("failureReason")))
            time.sleep(4)
        raise TimeoutError("Runtime not ready; state retained for retry")

    def evaluations(self):
        name = "costlens-module-contract-eval"
        function_arn = f"arn:aws:lambda:{REGION}:{ACCOUNT}:function:{name}"
        self.log_group("/aws/lambda/"+name)
        role = self.role(name, "lambda.amazonaws.com", [allow(["logs:CreateLogStream", "logs:PutLogEvents"],
            f"arn:aws:logs:{REGION}:{ACCOUNT}:log-group:/aws/lambda/{name}:*")])
        package = io.BytesIO()
        with zipfile.ZipFile(package, "w", zipfile.ZIP_DEFLATED) as archive:
            archive.write(ROOT/"costlens/agent/online_eval.py", "online_eval.py")
        try:
            self.lamb.get_function(FunctionName=name)
            self.lamb.update_function_code(FunctionName=name, ZipFile=package.getvalue())
        except self.lamb.exceptions.ResourceNotFoundException:
            time.sleep(10)
            self.lamb.create_function(FunctionName=name, Runtime="python3.12", Role=role, Handler="online_eval.lambda_handler",
                Code={"ZipFile": package.getvalue()}, Timeout=30, MemorySize=128, Tags=TAGS)
        self.lamb.get_waiter("function_active_v2").wait(FunctionName=name)
        if not self.state.get("evaluator_id"):
            result = self.core.create_evaluator(evaluatorName="CostLensModuleContracts_v1", level="TRACE",
                description="Content-free role/tool boundary checks; not an answer-quality score",
                evaluatorConfig={"codeBased": {"lambdaConfig": {"lambdaArn": function_arn, "lambdaTimeoutInSeconds": 30}}}, tags=TAGS)
            self.state["evaluator_id"] = result["evaluatorId"]
            self.save()
        execution_role = self.role("costlens-module-evaluations", "bedrock-agentcore.amazonaws.com", [
            allow(["lambda:InvokeFunction", "lambda:GetFunction"], function_arn),
            allow(["logs:StartQuery", "logs:FilterLogEvents", "logs:GetLogEvents", "logs:DescribeIndexPolicies", "logs:PutIndexPolicy"],
                  [f"arn:aws:logs:{REGION}:{ACCOUNT}:log-group:aws/spans", f"arn:aws:logs:{REGION}:{ACCOUNT}:log-group:aws/spans:*"]),
            allow(["logs:DescribeLogGroups", "logs:GetQueryResults", "logs:DescribeLogStreams"], "*"),
            allow(["logs:CreateLogGroup", "logs:CreateLogStream", "logs:PutLogEvents", "logs:PutIndexPolicy", "logs:PutRetentionPolicy"],
                  [f"arn:aws:logs:{REGION}:{ACCOUNT}:log-group:{OUTPUT}", f"arn:aws:logs:{REGION}:{ACCOUNT}:log-group:{OUTPUT}:*"]),
            allow("cloudwatch:PutMetricData", "*")])
        self.state.setdefault("online_evaluations", {})
        time.sleep(10)
        for service in ["costlens-combined", *["costlens-"+role for role in ("coordinator", *CONTRACTS)]]:
            if service in self.state["online_evaluations"]:
                continue
            result = self.core.create_online_evaluation_config(onlineEvaluationConfigName=service.replace("-", "_")+"_contracts_v1",
                description="Synthetic pilot role/tool contracts; no LLM judge or content logging",
                rule={"samplingConfig": {"samplingPercentage": 100.0}, "sessionConfig": {"sessionTimeoutMinutes": 1}},
                dataSourceConfig={"cloudWatchLogs": {"logGroupNames": ["aws/spans"],
                    "serviceNames": [service]}},
                evaluators=[{"evaluatorId": self.state["evaluator_id"]}], evaluationExecutionRoleArn=execution_role,
                outputConfig={"cloudWatchConfig": {"logGroupName": OUTPUT, "metricsNamespace": "CostLens/AgentEvaluations",
                                                   "resultDestination": "DEDICATED_LOG_GROUP"}}, enableOnCreate=True, tags=TAGS)
            self.state["online_evaluations"][service] = result["onlineEvaluationConfigId"]
            self.save()
        print("Tracing and online code-evaluation resources configured", flush=True)

    def split(self, roles=None):
        proof = json.loads((ROOT/"var/module-observability-verified.json").read_text())
        if proof.get("evaluation") != "PASS" or "tool.execute" not in proof.get("span_names", []):
            raise ValueError("Verify real CloudWatch tool spans and the managed evaluator before splitting")
        base_env = self.state["previous_combined_runtime"]["environmentVariables"]
        model_resources = [f"arn:aws:bedrock:{REGION}:{ACCOUNT}:inference-profile/eu.amazon.nova-lite-v1:0",
            *[f"arn:aws:bedrock:{r}::foundation-model/amazon.nova-lite-v1:0" for r in (REGION, "eu-west-1", "eu-west-3", "eu-north-1")]]
        for role in roles or (*CONTRACTS, "coordinator"):
            statements = [allow(["xray:PutSpans", "xray:PutTraceSegments"], "*"),
                allow(["s3:GetObject", "s3:GetObjectVersion"], f"arn:aws:s3:::{self.pilot['results_bucket']}/artifacts/*"),
                allow(["logs:CreateLogGroup", "logs:CreateLogStream", "logs:DescribeLogStreams", "logs:PutLogEvents"],
                      f"arn:aws:logs:{REGION}:{ACCOUNT}:log-group:/aws/bedrock-agentcore/runtimes/costlens_{role}-*")]
            env = {**base_env, "COSTLENS_TRACING": "otel", "OTEL_SERVICE_NAME": "costlens-"+role, "COSTLENS_AGENT_ROLE": role}
            if role != "coordinator":
                gateway = self.gateway(role)
                env["COSTLENS_GATEWAY_URL"] = gateway["url"]
                statements += [allow("bedrock-agentcore:InvokeGateway", gateway["arn"]), allow("bedrock:InvokeModel", model_resources)]
            else:
                env.pop("COSTLENS_GATEWAY_URL", None)
                env.pop("COSTLENS_MODEL_PROVIDER", None)
                arns = {name: self.state["runtimes"][name]["arn"] for name in CONTRACTS}
                env["COSTLENS_SPECIALIST_ARNS"] = json.dumps(arns)
                statements += [allow("bedrock-agentcore:InvokeAgentRuntime", [item for arn in arns.values() for item in (arn, arn+"/runtime-endpoint/DEFAULT")])]
            execution_role = self.role("costlens-agent-"+role, "bedrock-agentcore.amazonaws.com", statements)
            args = dict(roleArn=execution_role, agentRuntimeArtifact=self.state["artifact"], environmentVariables=env,
                        networkConfiguration={"networkMode": "PUBLIC"}, protocolConfiguration={"serverProtocol": "HTTP"},
                        requestHeaderConfiguration={"requestHeaderAllowlist": ["traceparent"]})
            time.sleep(10)
            if role in self.state["runtimes"]:
                response = self.core.update_agent_runtime(agentRuntimeId=self.state["runtimes"][role]["id"], **args)
            else:
                response = self.core.create_agent_runtime(agentRuntimeName="costlens_"+role, **args,
                    lifecycleConfiguration={"idleRuntimeSessionTimeout": 60, "maxLifetime": 900}, tags=TAGS)
            self.state["runtimes"][role] = {"id": response["agentRuntimeId"], "arn": response["agentRuntimeArn"],
                                           "version": response["agentRuntimeVersion"], "role": execution_role}
            self.save()
            self.wait_runtime(response["agentRuntimeId"])
            self.log_group("/aws/bedrock-agentcore/runtimes/"+response["agentRuntimeId"]+"-DEFAULT")
            print(role+" runtime READY", flush=True)

    def gateway(self, role):
        if self.state["gateways"].get(role, {}).get("target_id"):
            return self.state["gateways"][role]
        gateway_role = self.role("costlens-mcp-"+role, "bedrock-agentcore.amazonaws.com",
                                [allow("lambda:InvokeFunction", self.pilot["lambda_arn"])])
        time.sleep(10)
        if role in self.state["gateways"]:
            gateway = self.state["gateways"][role]
        else:
            result = self.core.create_gateway(name="costlens-"+role, roleArn=gateway_role, authorizerType="AWS_IAM", protocolType="MCP", tags=TAGS)
            gateway = {"id": result["gatewayId"], "arn": result["gatewayArn"], "url": result["gatewayUrl"]}
        self.state["gateways"][role] = gateway
        self.save()
        for _ in range(60):
            status = self.core.get_gateway(gatewayIdentifier=gateway["id"])["status"]
            if status == "READY":
                break
            if status in {"FAILED", "CREATE_FAILED"}:
                raise RuntimeError("Gateway creation failed")
            time.sleep(3)
        else:
            raise TimeoutError("Gateway not ready; retry using retained state")
        extras = {"visualize": {"dashboard_query", "dashboard_dimensions", "dashboard_status"}, "optimize": set(), "operate": set()}
        names = CONTRACTS[role].tools | extras[role]
        result = self.core.create_gateway_target(gatewayIdentifier=gateway["id"], name="finops",
            targetConfiguration={"mcp": {"lambda": {"lambdaArn": self.pilot["lambda_arn"], "toolSchema": {"inlinePayload": [
                {"name": spec["name"], "description": spec["description"], "inputSchema": gateway_schema(spec["input_schema"])}
                for spec in SPECS if spec["name"] in names]}}}},
            credentialProviderConfigurations=[{"credentialProviderType": "GATEWAY_IAM_ROLE"}])
        gateway["target_id"] = result["targetId"]
        self.save()
        return gateway

    def governance(self, data_root):
        from costlens.ingest.governance_report import build
        from costlens.ingest.optimization_report import build as build_optimization
        from costlens.parquet_fixtures import _extra_sources
        report = build(data_root)
        package = io.BytesIO()
        with zipfile.ZipFile(package, "w", zipfile.ZIP_DEFLATED) as archive:
            for file in (ROOT/"costlens").rglob("*.py"):
                archive.write(file, file.relative_to(ROOT).as_posix())
            archive.writestr("storage_fixture.json", json.dumps(_extra_sources()["storage-lens"]))
            archive.writestr("optimization_summary.json", json.dumps(build_optimization(data_root)))
            archive.writestr("governance_summary.json", json.dumps(report))
        self.lamb.update_function_code(FunctionName=self.pilot["lambda_arn"], ZipFile=package.getvalue())
        self.lamb.get_waiter("function_updated_v2").wait(FunctionName=self.pilot["lambda_arn"])
        gateway = self.state["gateways"]["operate"]
        for gateway_id, target_id, names in [(gateway["id"], gateway["target_id"], CONTRACTS["operate"].tools),
            (self.pilot["gateway_id"], self.pilot["target_id"], {s["name"] for s in SPECS})]:
            self.core.update_gateway_target(gatewayIdentifier=gateway_id, targetId=target_id, name="finops",
                targetConfiguration={"mcp": {"lambda": {"lambdaArn": self.pilot["lambda_arn"], "toolSchema": {"inlinePayload": [
                    {"name": spec["name"], "description": spec["description"], "inputSchema": gateway_schema(spec["input_schema"])}
                    for spec in SPECS if spec["name"] in names]}}}},
                credentialProviderConfigurations=[{"credentialProviderType": "GATEWAY_IAM_ROLE"}])
        self.state["governance_report"] = {"source_snapshot_as_of": report["source_snapshot_as_of"],
            "policy_sha256": report["policy_sha256"], "totals": report["totals"]}
        self.save()
        self.evaluations()
        print(json.dumps({"governance_report": self.state["governance_report"]}), flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--stage", choices=["observability", "split", "governance"], required=True)
    parser.add_argument("--data-root", default="var/s3-optimize-refresh-20261106")
    parser.add_argument("--sdk-dir", default="var/runtime-linux-arm64")
    parser.add_argument("--reuse-artifact", action="store_true")
    parser.add_argument("--reuse-sdk", action="store_true", help="Reuse the verified unchanged Linux dependencies, rebuilding application code")
    parser.add_argument("--roles", nargs="+", choices=[*CONTRACTS, "coordinator"], help="Update selected registered module runtimes")
    args = parser.parse_args()
    release_gate(ROOT/"var/module-eval-deployment.json")
    deployment = Deployment(boto3.Session(profile_name="costlens-demo", region_name=REGION))
    if args.stage == "governance":
        deployment.governance(ROOT/args.data_root)
        return
    if not args.reuse_artifact:
        deployment.artifact(ROOT/args.sdk_dir, args.reuse_sdk)
    elif "artifact" not in deployment.state:
        raise ValueError("No previously built artifact to reuse")
    if args.stage == "observability":
        deployment.observability()
    else:
        deployment.split(args.roles)


if __name__ == "__main__":
    main()
