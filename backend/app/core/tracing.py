"""OpenTelemetry tracing, exported to Langfuse. Every call is a no-op without Langfuse keys."""

import base64
import json
import logging
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from functools import lru_cache

from opentelemetry import baggage, context, propagate, trace
from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import BatchSpanProcessor

from app.core.config import Settings

logger = logging.getLogger("hireflow.tracing")


def build_provider(settings: Settings) -> TracerProvider | None:
    if not (settings.langfuse_public_key and settings.langfuse_secret_key):
        return None
    keys = f"{settings.langfuse_public_key}:{settings.langfuse_secret_key}".encode()
    exporter = OTLPSpanExporter(
        endpoint=f"{settings.langfuse_base_url.rstrip('/')}/api/public/otel/v1/traces",
        headers={"Authorization": f"Basic {base64.b64encode(keys).decode()}"},
        timeout=10,
    )
    provider = TracerProvider(
        resource=Resource.create(
            {"service.name": "hireflow-api", "deployment.environment": settings.app_env}
        )
    )
    provider.add_span_processor(BatchSpanProcessor(exporter))
    return provider


@lru_cache(maxsize=1)
def _state() -> dict:
    return {"provider": None}


def configure(settings: Settings) -> None:
    _state()["provider"] = build_provider(settings)


def use_provider(provider: TracerProvider | None) -> None:
    _state()["provider"] = provider


def enabled() -> bool:
    return _state()["provider"] is not None


def shutdown() -> None:
    if provider := _state()["provider"]:
        provider.shutdown()


@contextmanager
def span(name: str, attributes: dict | None = None) -> Iterator[trace.Span]:
    """A span under the current one. Errors are marked by type, never by message."""
    provider = _state()["provider"]
    if provider is None:
        yield trace.INVALID_SPAN
        return
    tracer = provider.get_tracer("hireflow")
    with tracer.start_as_current_span(
        name,
        attributes={**_trace_fields(), **(attributes or {})},
        record_exception=False,
        set_status_on_exception=False,
    ) as current:
        try:
            yield current
        except Exception as exc:
            current.set_status(trace.Status(trace.StatusCode.ERROR, type(exc).__name__))
            raise


# Set for a request whose text may be traced: turns raw text into what may leave the system.
_cleaner: ContextVar[Callable[[str], str] | None] = ContextVar("trace_cleaner", default=None)
_names: ContextVar[tuple[str, ...]] = ContextVar("trace_names", default=())

# Tells the agent service it may attach model answers, and whose names to mask in them.
NAMES_HEADER = "x-trace-names"
MAX_NAMES_HEADER = 8_000  # beyond this the agent gets no header, so it attaches nothing


@contextmanager
def content_allowed(
    cleaner: Callable[[str], str] | None, names: tuple[str, ...] = ()
) -> Iterator[None]:
    token = _cleaner.set(cleaner)
    named = _names.set(names)
    try:
        yield
    finally:
        _names.reset(named)
        _cleaner.reset(token)


def content(current: trace.Span, key: str, text: str) -> None:
    """Attach text only through the request's cleaner; without one, nothing is attached."""
    if cleaner := _cleaner.get():
        current.set_attribute(key, cleaner(text))


@contextmanager
def tool(name: str, arguments: dict) -> Iterator[trace.Span]:
    """A call of one chat function, shown by Langfuse as a tool."""
    with span(f"tool.{name[:60]}", {"langfuse.observation.type": "tool"}) as current:
        given = {k: v for k, v in arguments.items() if v not in (None, "", [])}
        content(current, "langfuse.observation.input", json.dumps(given, default=str))
        yield current


def _trace_fields() -> dict[str, str]:
    """Trace name, user and chat. Langfuse reads them from every span, not only the first."""
    found = baggage.get_all()
    return {key: str(value) for key, value in found.items() if key.startswith("langfuse.")}


@contextmanager
def trace_fields(**fields: str) -> Iterator[None]:
    current = context.get_current()
    for key, value in fields.items():
        current = baggage.set_baggage(f"langfuse.{key.replace('_', '.')}", value, current)
    token = context.attach(current)
    try:
        yield
    finally:
        context.detach(token)


@contextmanager
def continued_from(headers: dict[str, str]) -> Iterator[None]:
    """Reopen an earlier trace, for work done after its request has finished."""
    token = context.attach(propagate.extract(headers))
    try:
        yield
    finally:
        context.detach(token)


def trace_id(current: trace.Span) -> str:
    context = current.get_span_context()
    return f"{context.trace_id:032x}" if context.is_valid else ""


def outgoing_headers() -> dict[str, str]:
    """W3C trace context, so the agent service adds its spans to the same trace."""
    headers: dict[str, str] = {}
    propagate.inject(headers)
    if _cleaner.get():
        names = base64.b64encode(json.dumps(_names.get()).encode()).decode()
        if len(names) <= MAX_NAMES_HEADER:
            headers[NAMES_HEADER] = names
    return headers
