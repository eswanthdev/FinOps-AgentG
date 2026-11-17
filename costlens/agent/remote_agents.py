"""IAM-only coordinator client. Runtime locations come exclusively from operator configuration."""
import json
import os
import re
import uuid

from .telemetry import session_id, span, trace_headers


class RemoteAgents:
    def __init__(self, sdk=None):
        self.arns = json.loads(os.environ["COSTLENS_SPECIALIST_ARNS"])
        if set(self.arns) != {"visualize", "optimize", "operate"}:
            raise ValueError("All three specialist runtimes must be configured")
        region = os.environ["AWS_REGION"]
        identities = []
        for arn in self.arns.values():
            match = re.fullmatch(r"arn:aws:bedrock-agentcore:" + re.escape(region) + r":(\d{12}):runtime/[A-Za-z0-9_-]+", arn)
            if not match:
                raise ValueError("Invalid specialist runtime scope")
            identities.append(match[1])
        if len(set(identities)) != 1:
            raise ValueError("Specialists must share the configured AWS account")
        if sdk is None:
            import boto3
            from botocore.config import Config
            sdk = boto3.client("bedrock-agentcore", region_name=region,
                               config=Config(connect_timeout=4, read_timeout=155, retries={"max_attempts": 0}))
        self.sdk = sdk

    def invoke(self, agent, payload):
        with span("agent.remote", agent=agent) as active:
            headers = trace_headers()
            response = self.sdk.invoke_agent_runtime(agentRuntimeArn=self.arns[agent],
                runtimeSessionId=session_id() or str(uuid.uuid4()), contentType="application/json", accept="application/json",
                payload=json.dumps(payload).encode(), **({"traceParent": headers["traceparent"]} if headers else {}))
            body = response["response"].read(1_048_577)
            if len(body) > 1_048_576:
                raise ValueError("Specialist response exceeds limit")
            result = json.loads(body)
            active.set(status=result.get("status", "failed"))
            return result

    def direct(self, operation, payload):
        agent = {"query": "visualize", "dimensions": "visualize", "status": "visualize",
                 "opportunities": "optimize", "optimization": "operate", "governance": "operate", "compile_policy": "operate"}[operation]
        return self.invoke(agent, payload)
