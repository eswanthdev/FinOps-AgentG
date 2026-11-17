"""Live smoke and CloudWatch verification. --question explicitly makes paid model calls."""
import argparse
import json
from pathlib import Path
import time
import uuid

import boto3
from botocore.config import Config

ROOT = Path(__file__).resolve().parents[2]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--target", default="combined", choices=["combined", "coordinator", "visualize", "optimize", "operate"])
    parser.add_argument("--question")
    parser.add_argument("--verify-trace", action="store_true")
    parser.add_argument("--evaluate", action="store_true")
    parser.add_argument("--expected-total")
    parser.add_argument("--expected-start")
    parser.add_argument("--expected-end")
    parser.add_argument("--require-agents", type=int)
    args = parser.parse_args()
    state = json.loads((ROOT/"var/module-agents-deployment.json").read_text())
    pilot = json.loads((ROOT/"var/scoped-pilot-deployment.json").read_text())
    session = boto3.Session(profile_name="costlens-demo", region_name="eu-central-1")
    if session.client("sts").get_caller_identity()["Account"] != state["account"]:
        raise ValueError("Wrong AWS account")
    sdk = session.client("bedrock-agentcore", config=Config(read_timeout=175, retries={"max_attempts": 0}))
    arn = pilot["runtime_arn"] if args.target == "combined" else state["runtimes"][args.target]["arn"]
    payload = {"operation": "ask", "question": args.question} if args.question else {"operation": "health"}
    sid = str(uuid.uuid4())
    started = int(time.time()*1000)
    response = sdk.invoke_agent_runtime(agentRuntimeArn=arn, runtimeSessionId=sid, contentType="application/json",
        payload=json.dumps(payload).encode())
    result = json.loads(response["response"].read())
    record = {"target": args.target, "session_id": sid, "started_ms": started, "result": result}
    path = ROOT/"var/module-last-check.json"
    path.write_text(json.dumps(record, indent=2)+"\n")
    print(json.dumps(record, indent=2), flush=True)
    if result.get("status") not in {"ok", "partial"}:
        raise RuntimeError("Runtime check failed")
    if args.require_agents is not None:
        assert len(result.get("agents", [])) == args.require_agents
        assert all(agent["status"] == "ok" for agent in result["agents"])
        assert all(any(step.get("agent") == agent["agent"] and step.get("tool") and step["status"] == "ok"
                       for step in result.get("trace", [])) for agent in result["agents"]), "Each specialist must consult successful tool evidence"
    if args.expected_total:
        visual = result["message"].split("Optimize:")[0]
        assert args.expected_total in visual, "Visualize bill does not match the verified synthetic total"
        first = result["evidence_queries"][0]["query"]
        assert first["start"] == args.expected_start and first["end"] == args.expected_end, "Bill evidence changed the requested dates"
    if not args.verify_trace:
        return
    trace_id = result["trace_id"]
    logs = session.client("logs")
    spans = []
    for _ in range(24):
        events = logs.filter_log_events(logGroupName="aws/spans", startTime=started-60_000,
                                       filterPattern='"'+trace_id+'"', limit=200)["events"]
        spans = [json.loads(event["message"]) for event in events]
        if any(span.get("name") == "runtime.invoke" for span in spans):
            break
        time.sleep(5)
    record["cloudwatch_span_names"] = sorted({span.get("name", "") for span in spans})
    record["cloudwatch_services"] = sorted({span.get("resource", {}).get("attributes", {}).get("service.name", "") for span in spans})
    record["cloudwatch_trace_verified"] = bool(spans)
    path.write_text(json.dumps(record, indent=2)+"\n")
    print(json.dumps({"trace_id": trace_id, "cloudwatch_span_names": record["cloudwatch_span_names"]}), flush=True)
    if not spans:
        raise RuntimeError("Trace not found in CloudWatch yet")
    (ROOT/"var/module-cloudwatch-spans.json").write_text(json.dumps(spans, indent=2)+"\n")
    if args.evaluate:
        evaluation = sdk.evaluate(evaluatorId=state["evaluator_id"], evaluationInput={"sessionSpans": spans})
        record["evaluation"] = evaluation
        path.write_text(json.dumps(record, indent=2, default=str)+"\n")
        print(json.dumps(evaluation, indent=2, default=str), flush=True)
        assert any(item.get("label") == "PASS" for item in evaluation["evaluationResults"]), "Managed contract evaluation did not pass"


if __name__ == "__main__":
    main()
