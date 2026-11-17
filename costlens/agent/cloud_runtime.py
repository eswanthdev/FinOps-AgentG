"""AgentCore HTTP entrypoint: IAM-protected runtime -> signed MCP -> Athena.

No durable state is kept here. Caller application owns conversations/reports.
"""
from __future__ import annotations

import json
import os
import time
from datetime import date
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from ..store import connect
from .cloud_tools import SPECS
from .coordinator import CONTRACTS, ScopedTools, assigned_question, coordinate, explicit_bill_query, plan
from .orchestrator import AuditLog
from .investigator import SYSTEM_PROMPT, investigate, make_client
from .mcp_client import GatewayTools
from .telemetry import configure_aws_export, remote_parent, span


def invoke(payload: dict, *, tools=None, client=None):
    with span("runtime.invoke", operation=payload.get("operation", "ask") if isinstance(payload, dict) else "unknown") as active:
        result = _invoke(payload, tools=tools, client=client)
        active.set(status=result.get("status", "unknown"))
        if active.trace_id:
            result["trace_id"] = active.trace_id
        return result


def _invoke(payload: dict, *, tools=None, client=None):
    if not isinstance(payload, dict):
        raise ValueError("invocation must be an object")
    operation = payload.get("operation","ask")
    allowed = {"ask":{"question","previous","operation","history","notes"},"health":{"operation"},
               "query":{"operation","query"},"dimensions":{"operation"},"status":{"operation"},"optimization":{"operation"},"governance":{"operation"},"opportunities":{"operation","account"}}
    allowed["compile_policy"] = {"operation", "instruction"}
    if operation not in allowed or set(payload)-allowed[operation]:
        raise ValueError("unsupported invocation fields")
    role = os.environ.get("COSTLENS_AGENT_ROLE", "combined")
    if role not in {"combined", "coordinator", *CONTRACTS}:
        raise ValueError("Invalid configured agent role")
    if role == "coordinator":
        from .remote_agents import RemoteAgents
        remote = RemoteAgents()
        if operation == "health":
            return {"status": "ok", "role": role, "specialists": sorted(remote.arns), "synthetic_data": True}
        if operation != "ask":
            return remote.direct(operation, payload)
    if role in CONTRACTS:
        direct = {"visualize": {"query", "dimensions", "status"}, "optimize": {"opportunities"}, "operate": {"optimization", "governance", "compile_policy"}}
        if operation not in {"ask", "health", *direct[role]}:
            raise PermissionError("Operation is outside this specialist role")
    if operation == "compile_policy":
        from .policy_language import translate
        instruction = payload.get("instruction")
        if not isinstance(instruction, str) or not 0 < len(instruction.strip()) <= 1200:
            raise ValueError("Invalid guardrail instruction")
        try:
            result = {"policy": translate(instruction, client or make_client())}
        except ValueError as exc:
            result = {"clarification": str(exc)}
        return {"status": "ok", "result": result}
    if role != "coordinator":
        tools = tools or GatewayTools(os.environ["COSTLENS_GATEWAY_URL"], os.environ["AWS_REGION"])
        tools.initialize()
    if payload.get("operation") == "health":
        return {"status": "ok", "tools": sorted(CONTRACTS[role].tools) if role in CONTRACTS else tools.discover(),
                "role": role, "synthetic_data": os.environ.get("COSTLENS_SYNTHETIC", "true") == "true"}
    if operation in ("query","dimensions","status","opportunities","optimization","governance"):
        name = {"query":"dashboard_query","dimensions":"dashboard_dimensions","status":"dashboard_status","optimization":"dashboard_optimization","governance":"dashboard_governance","opportunities":"list_opportunities"}[operation]
        arguments = {"query":payload.get("query")} if operation=="query" else {"account":payload.get("account","")} if operation=="opportunities" else {}
        backend = ScopedTools(tools, CONTRACTS["operate"]) if operation == "governance" else tools
        return {"status":"ok","result":backend.call(name,**arguments)}
    question = payload.get("question")
    if not isinstance(question, str) or not 0 < len(question.strip()) <= 2000:
        raise ValueError("question must be 1-2000 characters")
    history = payload.get("history",[])
    notes = payload.get("notes",[])
    if (not isinstance(history,list) or len(history)>16 or any(not isinstance(m,dict) or set(m)!={"role","content"}
        or m["role"] not in ("user","assistant") or not isinstance(m["content"],str) for m in history)
        or sum(len(m["content"]) for m in history)>12_000 or not isinstance(notes,list) or len(notes)>50
        or any(not isinstance(note,str) or len(note)>300 for note in notes)):
        raise ValueError("invalid bounded conversation context")
    from . import cloud_governance
    if cloud_governance.REQUEST.search(question) and (role == "operate" or plan(question) == ("operate",)):
        if role == "coordinator":
            result = remote.direct("governance", {"operation": "governance"})["result"]
        elif role in {"operate", "combined"}:
            result = ScopedTools(tools, CONTRACTS["operate"]).call("dashboard_governance")
        else:
            raise PermissionError("Governance is owned by Operate")
        return cloud_governance.reply(result, question)
    if role == "coordinator":
        return {**coordinate(question, lambda contract: remote.invoke(contract.name, {**payload, "question": assigned_question(question, contract.name)})), "synthetic_data": True,
                "mode": {"mode": "model", "label": "AI-assisted mode", "detail": "Coordinator with separately deployed IAM-scoped specialists"}}
    client = client or make_client()
    if client is None:
        return {"status": "unavailable", "message": "No supported model is configured"}
    conn = connect(":memory:")
    try:
        deadline = time.monotonic() + (45 if role in CONTRACTS else 150)
        def execute(contract):
            assigned = question if role in CONTRACTS else assigned_question(question, contract.name)
            query = explicit_bill_query(assigned) if contract.name == "visualize" else None
            if query:
                result = ScopedTools(tools, contract, assigned).call("query_costs", **query)
                AuditLog(conn).record("tool.call", {"worker": "visualize", "tool": "query_costs", "status": result.get("status")})
                step = {"tool": "query_costs", "input": json.dumps(query)[:300], "status": result.get("status", "failed")}
                base = {"trace": [step], "tokens": 0, "input_tokens": 0, "output_tokens": 0, "turns": 0, "repaired": False}
                if result.get("status") != "ok" or not result.get("total_display"):
                    return {**base, "status": "failed", "note": "No verified bill is available for the requested window"}
                from ..query.model import CostQuery
                evidence_query = result.get("evidence_query") or CostQuery.from_dict({**query, "filters": {}}).to_dict()
                answer = (f"{query['metric'].capitalize()} AWS cost for {query['start']} to {query['end']} (exclusive): {result['total_display']}.")
                if result.get("synthetic_data"):
                    answer += " This is synthetic data."
                return {**base, "status": "ok", "answer": answer,
                        "evidence_queries": [{"title": "Verified bill", "query": evidence_query}]}
            return investigate(conn, client, assigned, payload.get("previous"),
                             tool_backend=ScopedTools(tools, contract, assigned),history=history,notes=notes,
                             tool_specs=[{**spec, "strict": True} for spec in SPECS if spec["name"] in contract.tools],
                             max_seconds=max(0, deadline-time.monotonic()),
                             initial_tools=([{"type": "tool_use", "id": "required_evidence", "name": "list_opportunities", "input": {"account": ""}}]
                                if contract.name == "optimize" else [{"type": "tool_use", "id": "required_evidence", "name": "dashboard_optimization", "input": {}}]
                                if contract.name == "operate" else None),
                             reference_date=date.fromisoformat(os.environ["COSTLENS_REFERENCE_DATE"]),
                             system_prompt=SYSTEM_PROMPT + "\nYou are the " + contract.name + " specialist. " + contract.instruction +
                             "\nAnswer only the part of the user's request within your role. "
                             "Use list_opportunities first for savings questions when it is available. It is the common deduplicated view. "
                             "list_recommendations is raw supporting evidence, not extra savings. Canonical claims are still unvalidated. "
                             "Never sum alternatives or source claims. No realised-savings, governance or budget tool is connected in this cloud pilot. "
                             "Dates use an inclusive start and EXCLUSIVE end. A full month ends on the first day of the next month. "
                             "For total bills call query_costs with granularity total and group_by service, then copy total_display. "
                             "top_n must be between 1 and 30; use 8 for total bills. For explore set compare_start and compare_end to empty strings. "
                             "Never change requested start/end dates while repairing other invalid tool fields. "
                             "Required evidence may already be loaded in the conversation. Use it to answer; do not repeat successful calls unnecessarily. "
                             "For list_opportunities and list_recommendations the account value for the configured workspace is the empty string, never '*' or 'configured_workspace'. "
                             "Published plans are available for Operate to describe as proposals. Planning is supported; executing and approving plans are unavailable. "
                             "If a tool rejects your input, correct it and retry. Unknown billing finality does not mean not-final.")
        if role in CONTRACTS:
            return execute(CONTRACTS[role])
        result = coordinate(question, execute)
        return {**result, "synthetic_data": os.environ.get("COSTLENS_SYNTHETIC", "true") == "true",
                "mode": {"mode": "model", "label": "AI-assisted mode", "detail": "AgentCore with scoped Athena tools through IAM-authenticated MCP"},
                "tokens": result["tokens"], "input_tokens": result["input_tokens"], "output_tokens": result["output_tokens"]}
    finally:
        conn.close()


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def send_json(self, status, value):
        body = json.dumps(value).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        self.send_json(200 if self.path == "/ping" else 404, {"status": "Healthy" if self.path == "/ping" else "not_found"})

    def do_POST(self):
        if self.path != "/invocations":
            return self.send_json(404, {"status": "not_found"})
        try:
            length = int(self.headers.get("Content-Length", "0"))
            if not 0 < length <= 65_536:
                raise ValueError("invalid request size")
            with remote_parent(self.headers.get("traceparent"), self.headers.get("X-Amzn-Bedrock-AgentCore-Runtime-Session-Id")):
                self.send_json(200, invoke(json.loads(self.rfile.read(length))))
        except (ValueError, TypeError):
            self.send_json(400, {"status": "rejected", "message": "Invalid invocation"})
        except Exception as exc:
            print(json.dumps({"event": "cloud_runtime_error", "type": type(exc).__name__}), flush=True)
            self.send_json(500, {"status": "unavailable", "message": "Cloud investigation failed; no unverified answer was returned"})


def main():
    os.environ.setdefault("COSTLENS_TRACING", "json")
    configure_aws_export()
    ThreadingHTTPServer(("0.0.0.0", 8080), Handler).serve_forever()


if __name__ == "__main__":
    main()
