"""Read-only checks against the deployed coordinator and scoped MCP tools."""
import argparse
import json
import uuid
import time
from pathlib import Path
import boto3

ROOT = Path(__file__).resolve().parents[2]


def verify_traces(session, modules, results, started_ms):
    logs, sdk = session.client("logs"), session.client("bedrock-agentcore")
    proof = []
    for item in results:
        spans = []
        for attempt in range(6):
            token, spans = None, []
            for page in range(20):
                response = logs.filter_log_events(logGroupName="aws/spans", startTime=started_ms-60_000,
                    filterPattern='"'+item["trace_id"]+'"', limit=200, **({"nextToken": token} if token else {}))
                spans.extend(json.loads(e["message"]) for e in response["events"])
                next_token = response.get("nextToken")
                if not next_token or next_token == token:
                    break
                token = next_token
            if any(s.get("name") == "tool.execute" for s in spans):
                break
            time.sleep(5)
        evaluation = sdk.evaluate(evaluatorId=modules["evaluator_id"], evaluationInput={"sessionSpans": spans}) if spans else {}
        row = dict(tool=item["tool"], trace_id=item["trace_id"], span_names=sorted({s.get("name", "") for s in spans}),
            services=sorted({s.get("resource", {}).get("attributes", {}).get("service.name", "") for s in spans}),
            evaluation=[e.get("label") for e in evaluation.get("evaluationResults", [])])
        proof.append(row)
        print(json.dumps(row), flush=True)
    (ROOT/"var/workflow-trace-verification.json").write_text(json.dumps(proof, indent=2)+"\n")
    if not all("tool.execute" in r["span_names"] and "PASS" in r["evaluation"] for r in proof):
        raise RuntimeError("Workflow traces or managed contract evaluation are incomplete.")


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--profile", default="costlens-demo")
    p.add_argument("--verify-traces", action="store_true", help="verify CloudWatch correlation and evaluate actual tool spans")
    args = p.parse_args()
    modules = json.loads((ROOT/"var/module-agents-deployment.json").read_text())
    scope = json.loads((ROOT/"var/scoped-athena.json").read_text())
    session = boto3.Session(profile_name=args.profile, region_name=scope["region"])
    sdk = session.client("bedrock-agentcore")
    pilot = json.loads((ROOT/"var/scoped-pilot-deployment.json").read_text())
    from botocore.exceptions import ClientError
    resource, account = "vol-0a1b0001", scope["accounts"][0]
    try:
        body = session.client("s3").get_object(Bucket=pilot["results_bucket"], Key="workflow/current.json")["Body"]
        snapshot = json.loads(body.read(4_000_001)); body.close()
        candidates = [r for r in snapshot["records"].get("resource", []) if r.get("account_id") in scope["accounts"]]
        selected = next((r for r in candidates if r["service"] == "ebs"), candidates[0] if candidates else None)
        if selected:
            resource, account = selected["resource_id"], selected["account_id"]
    except ClientError as exc:
        if exc.response["Error"]["Code"] not in ("NoSuchKey", "AccessDenied"):
            raise
    context = dict(user_id="release-verifier", workspace_id=scope["workspace_id"], role="viewer", accounts=list(scope["accounts"]), teams=[], unrestricted=False)
    results = []
    started_ms = int(time.time()*1000)
    for name, arguments in [("list_actions", {}), ("resource_evidence", {"resource": resource}),
                             ("measure_resource", {"account": account, "resource": resource, "start": "2026-10-01", "end": "2026-11-01"}),
                             ("allocation_costs", {"start": "2026-10-01", "end": "2026-11-01"})]:
        payload = dict(operation="workflow", tool=name, arguments=arguments, _access_context=context)
        response = sdk.invoke_agent_runtime(agentRuntimeArn=modules["runtimes"]["coordinator"]["arn"], runtimeSessionId=str(uuid.uuid4()),
                      contentType="application/json", accept="application/json", payload=json.dumps(payload).encode())
        result = json.loads(response["response"].read())
        evidence = result.get("result", {})
        item = dict(tool=name, status=result.get("status"), result_status=evidence.get("status"), trace_id=result.get("trace_id"),
                    records=len(evidence.get("records", evidence.get("rows", []))), days_with_usage=evidence.get("days_with_usage"), reason=evidence.get("reason"), budget_usage=result.get("_budget_usage"))
        results.append(item)
        print(json.dumps(item), flush=True)
    (ROOT/"var/workflow-cloud-verification.json").write_text(json.dumps(results, indent=2)+"\n")
    if any(r["status"] != "ok" or r["result_status"] not in ("ok", "unavailable") for r in results):
        raise SystemExit(1)
    if args.verify_traces:
        verify_traces(session, modules, results, started_ms)


if __name__ == "__main__":
    main()
