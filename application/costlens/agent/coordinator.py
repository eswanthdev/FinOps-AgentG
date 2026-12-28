"""Bounded module orchestration. Authorization remains in the trusted tool backend.

These are in-process specialists, not independent AgentCore deployments. Routing
is deterministic and never grants an agent additional customer permissions.
"""
from __future__ import annotations

import logging
import re
import os
import time
from datetime import date
from dataclasses import dataclass
from types import MappingProxyType
from uuid import uuid4
from .telemetry import span, traced

log = logging.getLogger("costlens.coordinator")


@dataclass(frozen=True)
class AgentContract:
    name: str
    tools: frozenset[str]
    instruction: str


CONTRACTS = MappingProxyType({
    "visualize": AgentContract("visualize", frozenset({"query_costs", "data_coverage"}),
        "Analyze spend and coverage. Return evidence-backed explanations. Do not recommend actions without optimization evidence."),
    "optimize": AgentContract("optimize", frozenset({"query_costs", "data_coverage", "list_opportunities", "list_recommendations", "storage_metrics"}),
        "Investigate optimization opportunities. Use list_opportunities first. Source claims remain unvalidated; never sum overlapping claims or alternatives. "
        "Do not produce implementation or execution plans; Operate owns those. Do not answer unrelated bill-total questions."),
    "operate": AgentContract("operate", frozenset({"data_coverage", "list_opportunities", "dashboard_optimization", "dashboard_governance"}),
        "Prepare reviewable plans using published evidence and existing plans. You cannot execute, approve, record a change, or verify realised savings. "
        "Say these capabilities are unavailable. Distinguish proposed steps from completed actions. Never claim an action occurred. "
        "Do not answer bill-total or billing-finality questions; Visualize owns those. Unknown finality is not evidence that a bill is not final."),
})

_OPTIMIZE = re.compile(r"\b(optimi[sz]\w*|rightsiz\w*|idle|waste\w*|recommend\w*|savings? plans?|save|savings? opportunit\w*|reduce\w*|lower|cut)\b", re.I)
_OPERATE = re.compile(r"\b(operat\w*|implement\w*|execute\w*|remediat\w*|rollback|roll back|approv\w*|change plan|action plan|reali[sz]ed|verify|verification|apply|delete|stop|resize|governan\w*|polic(?:y|ies)|violations?|guardrails?|scps?|compliance|untagged|no owner|without an? owner|who owns)\b", re.I)
_VISUALIZE = re.compile(r"\b(visuali[sz]\w*|chart\w*|graph\w*|trend\w*|breakdown|break down|why|compare|increas\w*|spike\w*)\b", re.I)
_SPEND_QUERY = re.compile(r"\b(show|plot|calculate)\b[^.?!]*\b(costs?|bills?|spend(?:ing)?)\b|\bwhat (was|is|were|are)\b[^.?!]*\b(costs?|bills?|spend(?:ing)?)\b", re.I)


def active_contracts():
    if os.environ.get("COSTLENS_WORKFLOW_ENABLED") != "true":
        return CONTRACTS
    from ..workflow.tools import OWNERS
    return MappingProxyType({name: AgentContract(name, contract.tools | frozenset(t for t, owner in OWNERS.items() if owner == name),
                            contract.instruction + " Use published workflow evidence when requested; workflow writes remain unavailable.")
                             for name, contract in CONTRACTS.items()})


def plan(question: str) -> tuple[str, ...]:
    """At most one invocation per specialist; ambiguous requests default to analysis."""
    if not isinstance(question, str) or not 0 < len(question.strip()) <= 2000:
        raise ValueError("question must be 1-2000 characters")
    selected = []
    if os.environ.get("COSTLENS_WORKFLOW_ENABLED") == "true":
        if re.search(r"\b(resources?|commitments?|scenarios?)\b", question, re.I):
            selected.append("optimize")
        if re.search(r"\b(actions?|work queue|verified savings|exceptions?)\b", question, re.I):
            selected.append("operate")
    if _VISUALIZE.search(question) or _SPEND_QUERY.search(question):
        selected.append("visualize")
    if _OPTIMIZE.search(question):
        selected.append("optimize")
    if _OPERATE.search(question):
        selected.append("operate")
    return tuple(dict.fromkeys(selected or ["visualize"]))


class ScopedTools:
    """Enforce permission even when a model calls a tool absent from its schema."""
    def __init__(self, backend, contract: AgentContract, question=""):
        self.backend = backend
        self.contract = contract
        from .investigator import ANOMALY
        # Root cause names the anomaly's dates in its question, but the analysis must look at the days before it as well
        self.window = requested_window(question) if contract.name == "visualize" and not ANOMALY.get() else None
        self.no_filters = contract.name == "visualize" and bool(re.search(r"\bno filters\b", question, re.I))
        self.question = question

    def call(self, name: str, **arguments):
        with span("tool.execute", agent=self.contract.name, tool=name) as active:
            if name not in self.contract.tools:
                active.set(status="rejected", reason="permission")
                raise PermissionError(f"Tool is unavailable to {self.contract.name}")
            if name == "query_costs" and self.window:
                if arguments.get("kind", "explore") != "explore" or (arguments.get("start"), arguments.get("end")) != self.window:
                    raise ValueError("Preserve the requested date window: start="+self.window[0]+", exclusive end="+self.window[1]+". Repair only the rejected field.")
            if name == "query_costs" and self.no_filters and arguments.get("filters") not in ([], {}):
                raise ValueError("The assigned request explicitly requires no filters. Use an empty filters list.")
            result = self.backend.call(name, **arguments)
            active.set(status=result.get("status", "ok"))
            if name == "dashboard_optimization" and self.contract.name == "operate" and result.get("status") == "ok":
                report = result["summary"]
                if "top_recommendations" in report:
                    items = report["top_recommendations"]
                    wanted = {key for key, word in (("ec2", "EC2"), ("ebs", "EBS"), ("rds", "RDS"), ("s3", "S3"), ("lambda", "Lambda"),
                                                    ("ecs", "ECS|Fargate"), ("vpc", "NAT|VPC"), ("elb", "load balancer|ELB"))
                              if re.search(r"\b(" + word + r")\b", self.question, re.I)}
                    if wanted:
                        items = [item for item in items if item.get("service") in wanted]
                    return {"status": "ok", "workflow_read_only": True, "data_window": report.get("window"),
                            "candidates": [{key: item.get(key) for key in ("id", "service", "title", "action", "account", "region", "resource_id",
                                            "monthly_savings_usd", "risk", "effort", "confidence", "recommendation_source", "evidence_source", "logic")}
                                           for item in items[:5]],
                            "note": "Recommendations from AWS and CostLens rules. Plans are proposals; CostLens executes nothing."}
                opportunities = report.get("opportunities", [])
                if re.search(r"\bEC2\b", self.question, re.I):
                    opportunities = [item for item in opportunities if item.get("service") == "AmazonEC2"]
                return {"status": "ok", "workflow_read_only": True,
                        "source_snapshot_as_of": report.get("source_snapshot_as_of"),
                        "published_plans": [{"opportunity_id": item["id"], "title": item["title"],
                            "plan": item.get("action_plan"), "blockers": item.get("blockers", [])}
                            for item in opportunities[:3]]}
            return result


def requested_window(question):
    """Pin an explicit two-date or named-calendar-month spend request."""
    if re.search(r"\b(compare|variance|versus|vs)\b", question, re.I):
        return None
    dates = re.findall(r"\b\d{4}-\d{2}-\d{2}\b", question)
    if len(dates) == 2:
        try:
            if date.fromisoformat(dates[0]) < date.fromisoformat(dates[1]):
                return tuple(dates)
        except ValueError:
            return None
    months = "january february march april may june july august september october november december".split()
    match = re.search(r"\b("+"|".join(months)+r")\s+(20\d{2})\b", question, re.I)
    if match and re.search(r"\b(costs?|bills?|spend(?:ing)?)\b", question, re.I):
        month, year = months.index(match[1].lower())+1, int(match[2])
        return date(year, month, 1).isoformat(), date(year+(month==12), month%12+1, 1).isoformat()
    return None


def explicit_bill_query(question):
    """Deterministic shortcut only for an explicit, unfiltered overall AWS bill."""
    window = requested_window(question)
    if not window or not re.search(r"\btotal\b[^.?!]*\bAWS\b[^.?!]*\b(bill|cost|spend)\b", question, re.I):
        return None
    if re.search(r"\b(EC2|EBS|RDS|S3|Lambda|Glue|CloudWatch|account|region|team|tags?|owner|prod|production|dev|staging)\b|\b\d{12}\b", question, re.I):
        return None
    return {"kind": "explore", "start": window[0], "end": window[1],
            "metric": "amortized" if re.search(r"\bamorti[sz]ed\b", question, re.I) else "unblended",
            "granularity": "total", "group_by": "service", "filters": [], "top_n": 8, "compare_start": "", "compare_end": "",
            "credits": "exclude"}


def assigned_question(question, agent):
    """Project compound requests into bounded module tasks, keeping service context."""
    if len(plan(question)) == 1:
        return question
    parts = re.split(r"[.?!;]\s+|\b(?:and\s+)?then\s+|(?:\band\s+|,\s*)(?=(?:optimi[sz]e|prepare|implement|execute|verify)\b)"
                     r"|,?\s+and\s+(?=(?:what|which|how|show|list|give|why|where|who|find)\b)", question, flags=re.I)
    selected = []
    owner = None
    for part in parts:
        if not part.strip():
            continue
        if _OPERATE.search(part):
            owner = "operate"
        elif _OPTIMIZE.search(part):
            owner = "optimize"
        elif _VISUALIZE.search(part) or _SPEND_QUERY.search(part):
            owner = "visualize"
        if owner == agent:
            selected.append(part.strip())
    fallback = {"visualize": "Analyze the requested cost period and coverage.",
                "optimize": "Investigate common optimization opportunities; do not produce an implementation plan.",
                "operate": "Prepare a short proposed action plan; execution and approvals are unavailable."}
    services = sorted(set(re.findall(r"\b(?:EC2|EBS|RDS|S3|Lambda|Savings Plans)\b", question, re.I)))
    # The fallback keeps the original request so periods, accounts and services are never lost.
    text = " ".join(selected) if selected else fallback[agent] + "\nOriginal request (answer only your part): " + question
    accounts = [a for a in dict.fromkeys(re.findall(r"\b\d{12}\b", question)) if a not in text]
    if accounts:
        text += "\nAccount context: " + ", ".join(accounts)
    return (text + ("\nService context: "+", ".join(services) if services and agent != "visualize" else ""))[:2000]


@traced("coordinator.run")
def coordinate(question: str, execute, *, clock=time.monotonic, timeout_seconds=150, agents=None) -> dict:
    """Run bounded specialists and assemble checked text without new financial claims.

    execute receives a contract. It must return the existing checked investigator
    result. Previous answers are never forwarded to another specialist as evidence.
    The deadline prevents additional handoffs; each investigator also has a deadline.
    """
    agents = tuple(agents) if agents else plan(question)  # the Azure workspace has one specialist
    task_id = str(uuid4())
    started = clock()
    outputs = []
    trace = []
    evidence = []
    messages = []
    tokens = {key: 0 for key in ("tokens", "input_tokens", "output_tokens", "cache_read_tokens", "cache_write_tokens")}
    last = started
    for name in agents:
        last = clock()
        if last - started >= timeout_seconds:
            outputs.append({"agent": name, "status": "not_started", "limitation": "Coordinator deadline reached"})
            continue
        began = last
        try:
            with span("agent.invoke", agent=name, task_id=task_id, planned_agents=len(agents)) as active:
                result = execute(active_contracts()[name])
                active.set(status=result.get("status", "failed"),
                           input_tokens=result.get("input_tokens", 0), output_tokens=result.get("output_tokens", 0))
        except Exception as exc:
            # Do not leak SDK errors, credentials, prompts or customer data. The type alone tells an operator where to look.
            log.warning("specialist %s failed: %s", name, type(exc).__name__)
            result = {"status": "failed", "note": "Specialist unavailable"}
        status = result.get("status", "failed")
        steps = [step for step in result.get("trace", []) if step.get("tool")]
        last = clock()
        routing = {key: result[key] for key in ("model", "tier", "route_reason", "escalated_from") if result.get(key) is not None}
        outputs.append({"agent": name, "status": status, "seconds": round(last - began, 1),
                        "task": assigned_question(question, name)[:400], "tools": [step["tool"] for step in steps],
                        "athena_bytes": sum(q.get("bytes_scanned", 0) for step in steps for q in step.get("athena_queries", [])),
                        "input_tokens": result.get("input_tokens", 0), "output_tokens": result.get("output_tokens", 0),
                        "cache_read_tokens": result.get("cache_read_tokens", 0), "cache_write_tokens": result.get("cache_write_tokens", 0),
                        "turns": result.get("turns", 0), **routing, **({"note": result["note"]} if status != "ok" and result.get("note") else {})})
        trace.append({"agent": name, "task_id": task_id, "status": status, "event": "handoff", **routing,
                      "model_usage": result.get("model_usage", [])})
        trace.extend({**step, "agent": name, "task_id": task_id} for step in result.get("trace", []))
        for key in tokens:
            tokens[key] += result.get(key, 0)
        if status == "ok":
            messages.append((name, result["answer"]))
            for query in result.get("evidence_queries", []):
                if query not in evidence:
                    evidence.append(query)
    successful = len(messages)
    state = "ok" if successful == len(agents) else "partial" if successful else "failed"
    text = "\n\n".join(f"{name.title()}:\n{answer}" for name, answer in messages)
    if state != "ok":
        from .investigator import BLOCKED
        blocked = any(o.get("note") == BLOCKED for o in outputs)
        why = sorted({o["note"] for o in outputs if o.get("status") != "ok" and o.get("note")})  # say why, e.g. a time limit or rejected numbers
        text += ("\n\n" if text else "") + (BLOCKED if blocked else "Some requested work could not be completed. No result was inferred for unavailable specialists."
                                              + (" " + " ".join(why) if why else ""))
    return {"status": state, "kind": "investigation", "worker": "coordinator", "task_id": task_id,
            "message": text, "trace": trace, "evidence_queries": evidence[:6], "suggestions": [],
            "repaired": False, "agents": outputs, "seconds": round(last - started, 1),
            "coordinator": {"planned": list(agents), "available": list(active_contracts())}, **tokens}
