from concurrent.futures import ThreadPoolExecutor
import io
import json

import pytest

from costlens import cloud_app
from costlens.agent import telemetry


def records(capsys):
    return [json.loads(line) for line in capsys.readouterr().out.splitlines()]


def test_exception_and_attributes_cannot_leak_sensitive_text(monkeypatch, capsys):
    monkeypatch.setenv("COSTLENS_TRACING", "json")
    with pytest.raises(ValueError):
        with telemetry.span("tool.execute", tool="SECRET", prompt="SECRET", input_tokens=-1):
            raise ValueError("SECRET")
    output = records(capsys)[0]
    assert "SECRET" not in str(output)
    assert output["attributes"] == {"tool": "unknown", "status": "error", "reason": "exception"}


def test_context_isolation_and_restore_after_errors(monkeypatch, capsys):
    monkeypatch.setenv("COSTLENS_TRACING", "json")
    def request(_):
        with telemetry.span("runtime.invoke") as active:
            with telemetry.span("model.invoke"):
                return active.trace_id
    with ThreadPoolExecutor(max_workers=4) as pool:
        ids = list(pool.map(request, range(8)))
    assert len(set(ids)) == 8
    assert telemetry.trace_headers() == {}
    assert len(records(capsys)) == 16


def test_w3c_parent_is_validated_and_sample_flag_preserved(monkeypatch, capsys):
    monkeypatch.setenv("COSTLENS_TRACING", "json")
    remote = "00-" + "a"*32 + "-" + "b"*16 + "-00"
    with telemetry.remote_parent(remote):
        with telemetry.span("runtime.invoke") as active:
            assert active.trace_id == "a"*32
            assert telemetry.trace_headers()["traceparent"].endswith("-00")
    assert records(capsys)[0]["parent_span_id"] == "b"*16
    with telemetry.remote_parent("00-" + "0"*32 + "-" + "b"*16 + "-01"):
        with telemetry.span("runtime.invoke") as active:
            assert active.trace_id != "0"*32
    records(capsys)


def test_app_propagates_parent_outside_payload(monkeypatch, capsys):
    monkeypatch.setenv("COSTLENS_TRACING", "json")
    monkeypatch.setenv("COSTLENS_AGENTCORE_RUNTIME_ARN", "arn:aws:bedrock-agentcore:eu-central-1:123456789012:runtime/pilot-123")
    calls = []
    class SDK:
        def invoke_agent_runtime(self, **kwargs):
            calls.append(kwargs)
            return {"response": io.BytesIO(b'{"status":"ok","message":"done"}')}
    cloud_app.Client(SDK()).invoke("ask", question="PRIVATE")
    assert calls[0]["traceParent"].startswith("00-")
    assert "traceParent" not in json.loads(calls[0]["payload"])
    assert "PRIVATE" not in str(records(capsys))


def test_real_otel_sdk_export_and_parenting(monkeypatch):
    pytest.importorskip("opentelemetry.sdk")
    from opentelemetry import trace
    from opentelemetry.sdk.trace import TracerProvider
    from opentelemetry.sdk.trace.export import SimpleSpanProcessor
    from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
    exporter = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    monkeypatch.setattr(trace, "get_tracer", provider.get_tracer)
    monkeypatch.setenv("COSTLENS_TRACING", "otel")
    with telemetry.span("runtime.invoke", operation="ask") as root:
        with telemetry.span("tool.execute", tool="query_costs") as tool:
            tool.set(status="ok", prompt="SECRET")
    exported = exporter.get_finished_spans()
    assert len(exported) == 2
    child, parent = exported
    assert child.parent.span_id == parent.context.span_id
    assert f"{parent.context.trace_id:032x}" == root.trace_id
    assert "SECRET" not in str(child.attributes)
    provider.shutdown()


def test_aws_startup_uses_fixed_signed_regional_exporter_without_network(monkeypatch):
    pytest.importorskip("opentelemetry.sdk")
    from opentelemetry import trace
    from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
    from amazon.opentelemetry.distro.exporter.otlp.aws.traces import otlp_aws_span_exporter
    exporters = []
    configured = []
    def exporter(**kwargs):
        exporters.append(kwargs)
        return InMemorySpanExporter()
    monkeypatch.setattr(otlp_aws_span_exporter, "OTLPAwsSpanExporter", exporter)
    monkeypatch.setattr(trace, "set_tracer_provider", configured.append)
    monkeypatch.setattr(trace, "get_tracer_provider", lambda: configured[-1])
    monkeypatch.setattr(telemetry, "_PROVIDER", None)
    monkeypatch.setenv("COSTLENS_TRACING", "otel")
    monkeypatch.setenv("AWS_REGION", "eu-central-1")
    monkeypatch.setenv("OTEL_EXPORTER_OTLP_ENDPOINT", "https://untrusted.invalid")
    provider = telemetry.configure_aws_export()
    assert exporters[0]["endpoint"] == "https://xray.eu-central-1.amazonaws.com/v1/traces"
    assert exporters[0]["aws_region"] == "eu-central-1"
    assert telemetry.configure_aws_export() is provider
    assert len(exporters) == 1
    provider.shutdown()
