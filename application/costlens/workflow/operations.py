"""Request-wide resource budgets, scoped evidence cache and agent cost reporting."""
import json
from contextvars import ContextVar
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from decimal import Decimal

from . import storage
from .access import ROLES

CURRENT_BUDGET = ContextVar("costlens_request_budget", default=None)
DEFAULT_LIMITS = {"model_calls": 8, "tool_calls": 24, "tokens": 60000}


class BudgetExceeded(ValueError):
    pass


@dataclass
class RunBudget:
    limits: dict = field(default_factory=lambda: dict(DEFAULT_LIMITS))
    used: dict = field(default_factory=lambda: {key: 0 for key in DEFAULT_LIMITS})
    uncertain: bool = False
    ceiling: dict = field(default_factory=lambda: dict(DEFAULT_LIMITS))  # the most a run may be given; Root cause may be given more

    def __post_init__(self):
        if set(self.limits) != set(DEFAULT_LIMITS) or any(type(v) is not int or not 0 <= v <= self.ceiling[k] for k, v in self.limits.items()):
            raise ValueError("Invalid bounded request budget.")

    def consume(self, **values):
        if self.uncertain:
            raise BudgetExceeded("A specialist failed without complete usage accounting; the remaining request budget is unavailable.")
        if any(k not in self.used or type(v) is not int or v < 0 for k, v in values.items()):
            raise ValueError("Invalid resource accounting.")
        for k, v in values.items():
            if self.used[k]+v > self.limits[k]:
                raise BudgetExceeded(f"Request-wide {k.replace('_', ' ')} limit reached.")
        for k, v in values.items():
            self.used[k] += v

    def remaining(self):
        if self.uncertain:
            return {key: 0 for key in self.limits}
        return {key: max(0, value-self.used[key]) for key, value in self.limits.items()}

    def record(self, **values):
        """Meter already incurred work, including the call that exhausts a budget."""
        if any(k not in self.used or type(v) is not int or v < 0 for k, v in values.items()):
            raise ValueError("Invalid resource accounting.")
        for key, value in values.items():
            self.used[key] += value
        if any(self.used[k] > self.limits[k] for k in self.used):
            raise BudgetExceeded("Request-wide budget exhausted.")


def record(**values):
    budget = CURRENT_BUDGET.get()
    if budget:
        budget.record(**values)


def output_allowance(system, messages, tools, default):
    budget = CURRENT_BUDGET.get()
    if budget is None:
        return default
    # A conservative UTF-8 byte bound reserves input and protocol overhead before sending.
    # Actual provider token counts, including failed final calls, remain authoritative.
    reserved_input = len(json.dumps([system, messages, tools], ensure_ascii=False).encode())+1024
    available = budget.remaining()["tokens"]-reserved_input
    if available < 256:
        raise BudgetExceeded("Insufficient request-wide token budget for another model call.")
    return min(default, available)


def consume(**values):
    budget = CURRENT_BUDGET.get()
    if budget:
        budget.consume(**values)


def cached(conn, context, query, generation, loader, ttl_seconds=300):
    context.require("read")
    if not generation:
        return loader()
    key = storage.digest([context.to_dict(), query, generation])
    now = datetime.now(timezone.utc)
    old = conn.execute("SELECT * FROM wf_cache WHERE cache_key=?", (key,)).fetchone()
    if old and datetime.fromisoformat(old["expires_at"]) > now:
        return json.loads(old["payload"])
    result = loader()
    conn.execute("INSERT INTO wf_cache VALUES (?,?,?) ON CONFLICT(cache_key) DO UPDATE SET payload=excluded.payload,expires_at=excluded.expires_at",
                 (key, storage.encode(result), (now+timedelta(seconds=min(3600, max(1, ttl_seconds)))).isoformat()))
    conn.execute("DELETE FROM wf_cache WHERE expires_at<?", (now.isoformat(),))
    return result


def efficiency(conn, context):
    context.require("read")
    where, args = ("", ()) if "admin" in ROLES[context.role] else ("WHERE user_id=?", (context.user_id,))
    rows = [dict(r) for r in conn.execute(f"SELECT id,started_at,user_id,model,status,duration_ms,input_tokens,output_tokens,tool_calls,rating,evidence_json,trace_json FROM agent_runs {where} ORDER BY id DESC LIMIT 200", args)]
    pricing = storage.get(conn, "model_pricing", "current")
    for row in rows:
        scans = {}
        def visit(value):
            if isinstance(value, dict):
                if value.get("query_execution_id") and type(value.get("bytes_scanned")) is int:
                    scans[value["query_execution_id"]] = value["bytes_scanned"]
                for v in value.values(): visit(v)
            elif isinstance(value, list):
                for v in value: visit(v)
        evidence = json.loads(row.pop("evidence_json"))
        row["usage_complete"] = not any(e.get("accounting_unknown") for e in evidence)
        visit(evidence)
        visit(json.loads(row.pop("trace_json")))
        row["athena_bytes_scanned"] = sum(scans.values()) if scans else None
        rate = (pricing or {}).get("models", {}).get(row["model"])
        row["estimated_model_usd"] = None
        if row["usage_complete"] and rate and pricing.get("as_of") and pricing.get("source"):
            row["estimated_model_usd"] = str((Decimal(row["input_tokens"])*Decimal(rate["input_per_million_usd"])
                                               + Decimal(row["output_tokens"])*Decimal(rate["output_per_million_usd"]))/1_000_000)
    known = [Decimal(r["estimated_model_usd"]) for r in rows if r["estimated_model_usd"] is not None]
    return dict(runs=rows, requests=len(rows), technical_successes=sum(r["status"] == "ok" for r in rows),
                positive_feedback=sum(r["rating"] == 1 for r in rows),
                input_tokens=sum(r["input_tokens"] for r in rows), output_tokens=sum(r["output_tokens"] for r in rows),
                tool_calls=sum(r["tool_calls"] for r in rows),
                latency_ms=sum(r["duration_ms"] for r in rows), failures=sum(r["status"] != "ok" for r in rows),
                known_athena_bytes_scanned=sum(r["athena_bytes_scanned"] or 0 for r in rows),
                runs_with_unknown_athena_usage=sum(r["athena_bytes_scanned"] is None for r in rows),
                runs_with_incomplete_usage=sum(not r["usage_complete"] for r in rows),
                estimated_model_usd=str(sum(known)) if len(known) == len(rows) and rows else None,
                pricing_version=(pricing or {}).get("version"), request_limits=DEFAULT_LIMITS,
                note="Technical completion and user feedback do not establish answer correctness. Missing pricing remains unknown; shared infrastructure costs are excluded.")
