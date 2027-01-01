"""Content-free spans with optional OpenTelemetry export.

JSON is dependency-free and useful locally. It is not an OTLP exporter. In otel
mode the process must be launched with a configured SDK/exporter (for AWS: ADOT).
Prompts, tool arguments/results, notes, credentials and exception text are never
accepted as span attributes by this module.
"""
from __future__ import annotations

from contextlib import contextmanager, nullcontext
from contextvars import ContextVar
from functools import wraps
import json
import os
import re
import secrets
import time

_CURRENT = ContextVar("costlens_span", default=None)
_PARENT = ContextVar("costlens_remote_parent", default=None)
_SESSION = ContextVar("costlens_session", default=None)
_TOOLS = frozenset({"query_costs", "data_coverage", "list_opportunities", "list_recommendations", "storage_metrics",
                    "workflow_findings", "storage_lens_metrics",
                    "billing_coverage", "measure_resource", "measure_commitment", "resource_evidence", "list_actions", "savings_results", "policy_results", "commitment_scenarios", "resource_configuration", "resource_metrics", "native_commitments",
                    "dashboard_query", "dashboard_dimensions", "dashboard_status", "dashboard_kpis", "dashboard_virtual", "dashboard_showback", "dashboard_sections", "dashboard_stopped", "dashboard_whatif", "dashboard_prices", "dashboard_code_prices", "dashboard_checks", "dashboard_audit", "dashboard_aicost", "dashboard_bill", "dashboard_kubernetes", "audit_events", "activity_result", "dashboard_names", "check_resource", "what_if_result", "dashboard_optimization", "dashboard_governance", "dashboard_commitments"})
_LABELS = {
    "agent": {"coordinator", "visualize", "optimize", "operate"},
    "tool": _TOOLS,
    "operation": {"ask", "health", "query", "dimensions", "status", "kpis", "virtual", "sections", "stopped", "whatif", "prices", "code_prices", "checks", "names", "whatif_ask", "audit", "audit_ask", "aicost", "opportunities", "optimization", "governance", "commitments", "workflow", "compile_policy", "initialize", "tools/list", "tools/call"},
    "status": {"ok", "partial", "failed", "unavailable", "error", "rejected", "unsupported", "insufficient_data", "not_started", "unknown"},
    "reason": {"exception", "permission", "deadline", "model_error", "limit", "refused", "rejected", "stopped", "empty", "failed"},
}
_COUNTS = {"input_tokens", "output_tokens", "tokens", "tool_calls", "planned_agents", "attempt", "bytes_scanned"}
_TRACEPARENT = re.compile(r"00-([0-9a-f]{32})-([0-9a-f]{16})-(0[01])\Z")
_PROVIDER = None


def _clean(key, value):
    if key in _LABELS:
        return value if isinstance(value, str) and value in _LABELS[key] else "unknown"
    if key in _COUNTS and type(value) is int and 0 <= value <= 10**12:
        return value
    if key == "task_id" and isinstance(value, str) and re.fullmatch(r"[0-9a-f-]{36}", value):
        return value
    return None


def mode():
    value = os.environ.get("COSTLENS_TRACING", "off")
    if value not in {"off", "json", "otel"}:
        raise ValueError("COSTLENS_TRACING must be off, json or otel")
    return value


class Span:
    def __init__(self, trace_id, span_id, parent_id, name, otel=None):
        self.trace_id, self.span_id, self.parent_id = trace_id, span_id, parent_id
        self.name, self.otel, self.attributes = name, otel, {}
        self.flags = "01"

    def set(self, **attributes):
        for key, value in attributes.items():
            clean = _clean(key, value)
            if clean is not None:
                self.attributes[key] = clean
                if self.otel is not None:
                    self.otel.set_attribute("costlens." + key, clean)
                    semantic = {"agent": "gen_ai.agent.name", "tool": "gen_ai.tool.name",
                                "input_tokens": "gen_ai.usage.input_tokens", "output_tokens": "gen_ai.usage.output_tokens"}.get(key)
                    if semantic:
                        self.otel.set_attribute(semantic, clean)


@contextmanager
def remote_parent(traceparent, session_id=None):
    """Accept correlation only, never identity or authorization, from a W3C header."""
    match = _TRACEPARENT.fullmatch(traceparent or "")
    value = match.groups() if match and int(match[1], 16) and int(match[2], 16) else None
    token = _PARENT.set(value)
    session_token = _SESSION.set(session_id if isinstance(session_id, str) and re.fullmatch(r"[A-Za-z0-9_-]{33,256}", session_id) else None)
    try:
        yield
    finally:
        _PARENT.reset(token)
        _SESSION.reset(session_token)


@contextmanager
def span(name, **attributes):
    selected = mode()
    if selected == "off":
        yield Span(None, None, None, name)
        return
    parent = _CURRENT.get()
    remote = _PARENT.get() if parent is None else None
    trace_id = parent.trace_id if parent else remote[0] if remote else secrets.token_hex(16)
    parent_id = parent.span_id if parent else remote[1] if remote else None
    manager = nullcontext(None)
    if selected == "otel":
        from opentelemetry import trace
        from opentelemetry.trace import NonRecordingSpan, SpanContext, TraceFlags
        context = None
        if remote:
            context = trace.set_span_in_context(NonRecordingSpan(SpanContext(
                int(remote[0], 16), int(remote[1], 16), True, TraceFlags(int(remote[2], 16)))))
        elif parent is None:
            current = trace.get_current_span().get_span_context()
            if current.is_valid:
                parent_id = f"{current.span_id:016x}"
        manager = trace.get_tracer("opentelemetry.instrumentation.costlens", "1").start_as_current_span(
            name, context=context, record_exception=False, set_status_on_exception=False)
    started = time.monotonic()
    with manager as otel:
        if otel is not None:
            if _SESSION.get():
                otel.set_attribute("session.id", _SESSION.get())
            ctx = otel.get_span_context()
            if not ctx.is_valid:
                raise RuntimeError("OTel tracing requires an initialized SDK/exporter")
            trace_id, span_id = f"{ctx.trace_id:032x}", f"{ctx.span_id:016x}"
        else:
            span_id = secrets.token_hex(8)
        active = Span(trace_id, span_id, parent_id, name, otel)
        if otel is not None:
            operation = {"agent.invoke": "invoke_agent", "coordinator.run": "invoke_agent",
                         "model.invoke": "chat", "tool.execute": "execute_tool"}.get(name)
            if operation:
                otel.set_attribute("gen_ai.operation.name", operation)
        active.flags = f"{int(ctx.trace_flags):02x}" if otel is not None else parent.flags if parent else remote[2] if remote else "01"
        active.set(**attributes)
        token = _CURRENT.set(active)
        try:
            yield active
        except BaseException:
            active.set(status="error", reason=active.attributes.get("reason", "exception"))
            if otel is not None:
                from opentelemetry.trace import Status, StatusCode
                otel.set_status(Status(StatusCode.ERROR))
            raise
        finally:
            _CURRENT.reset(token)
            if selected == "json":
                print(json.dumps({"event": "costlens.span", "name": name, "trace_id": trace_id,
                    "span_id": span_id, "parent_span_id": parent_id, "timestamp_ns": time.time_ns(),
                    "duration_ms": round((time.monotonic()-started)*1000, 3), "attributes": active.attributes}), flush=True)


def trace_headers():
    active = _CURRENT.get()
    if active is None or not active.trace_id:
        return {}
    return {"traceparent": f"00-{active.trace_id}-{active.span_id}-{active.flags}"}


def session_id():
    return _SESSION.get()


def traced(name):
    def decorate(function):
        @wraps(function)
        def wrapped(*args, **kwargs):
            with span(name) as active:
                result = function(*args, **kwargs)
                if isinstance(result, dict):
                    active.set(status=result.get("status", "ok"))
                return result
        return wrapped
    return decorate


def configure_aws_export():
    """Opt-in signed regional export; no credentials resolved until export.

    Deliberately avoids auto-instrumentation/content extraction. Configure once at
    startup before accepting requests. CloudWatch Transaction Search and the
    runtime's xray:PutSpans permission must be provisioned separately.
    """
    global _PROVIDER
    if mode() != "otel" or _PROVIDER is not None:
        return _PROVIDER
    region = os.environ.get("AWS_REGION", "")
    service = os.environ.get("OTEL_SERVICE_NAME", "costlens-finops")
    if not re.fullmatch(r"[a-z]{2}-[a-z]+-\d", region) or not re.fullmatch(r"[a-zA-Z0-9_-]{1,80}", service):
        raise ValueError("Invalid operator tracing configuration")
    from botocore.session import Session
    from amazon.opentelemetry.distro.exporter.otlp.aws.traces.otlp_aws_span_exporter import OTLPAwsSpanExporter
    from opentelemetry import trace
    from opentelemetry.sdk.resources import Resource
    from opentelemetry.sdk.trace import TracerProvider
    from opentelemetry.sdk.trace.export import BatchSpanProcessor
    exporter = OTLPAwsSpanExporter(aws_region=region, session=Session(),
                                  endpoint=f"https://xray.{region}.amazonaws.com/v1/traces", timeout=5)
    provider = TracerProvider(resource=Resource({"service.name": service, "cloud.provider": "aws", "cloud.region": region,
                                                "aws.service.type": "gen_ai_agent"}))
    provider.add_span_processor(BatchSpanProcessor(exporter, max_queue_size=512, max_export_batch_size=64, schedule_delay_millis=1000))
    trace.set_tracer_provider(provider)
    if trace.get_tracer_provider() is not provider:
        provider.shutdown()
        raise RuntimeError("Tracing provider was already configured; use one startup configuration")
    _PROVIDER = provider
    return provider
