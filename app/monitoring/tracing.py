"""OpenTelemetry tracing.

* FastAPI is auto-instrumented (one server span per request).
* The LLM gateway, retriever, graph and ingestion create child spans with
  low-cardinality attributes (provider, model, task, tokens).
* Spans export over OTLP/HTTP to a collector (→ Tempo / Jaeger / X-Ray) when
  ``TELEMETRY__OTLP_ENDPOINT`` is set; otherwise tracing is in-process only
  (trace ids still appear in logs for correlation).
* ``add_trace_ids`` puts trace_id/span_id on every log line, so a log search
  jumps straight to the trace.
"""

from __future__ import annotations

from typing import Any

from fastapi import FastAPI
from opentelemetry import trace
from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
from opentelemetry.instrumentation.fastapi import FastAPIInstrumentor
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import BatchSpanProcessor
from structlog.types import EventDict, WrappedLogger

from app.config.settings import Settings

_configured = False


def configure_tracing(app: FastAPI, settings: Settings, version: str) -> None:
    global _configured
    if not _configured:
        provider = TracerProvider(
            resource=Resource.create(
                {
                    "service.name": settings.app_name,
                    "service.version": version,
                    "deployment.environment": settings.environment.value,
                }
            )
        )
        if settings.telemetry.otlp_endpoint:
            exporter = OTLPSpanExporter(
                endpoint=settings.telemetry.otlp_endpoint.rstrip("/") + "/v1/traces"
            )
            provider.add_span_processor(BatchSpanProcessor(exporter))
        trace.set_tracer_provider(provider)
        _configured = True
    FastAPIInstrumentor.instrument_app(app, excluded_urls="health,ready,metrics")


def add_trace_ids(_: WrappedLogger, __: str, event_dict: EventDict) -> EventDict:
    ctx = trace.get_current_span().get_span_context()
    if ctx.is_valid:
        event_dict["trace_id"] = format(ctx.trace_id, "032x")
        event_dict["span_id"] = format(ctx.span_id, "016x")
    return event_dict


def span_attributes(**attrs: Any) -> dict[str, Any]:
    return {k: v for k, v in attrs.items() if v is not None}
