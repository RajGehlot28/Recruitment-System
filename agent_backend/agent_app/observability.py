"""Model-call spans for Langfuse.

Prompts are never attached: they hold resumes. Answers are attached, with personal details
masked, only when the caller sends the names to mask.
"""

import base64
import json
import re
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar

from opentelemetry import baggage, context, propagate, trace
from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import BatchSpanProcessor

from agent_app.config import AgentSettings

_provider: dict[str, TracerProvider | None] = {"current": None}

NAMES_HEADER = "x-trace-names"
_names: ContextVar[tuple[str, ...] | None] = ContextVar("trace_names", default=None)

# The backend masks what it traces the same way. The two services are deployed separately.
_LINK = re.compile(r"https?://\S+")
_EMAIL = re.compile(r"[\w.+-]+@[\w-]+\.[\w.-]+")
_PHONE = re.compile(r"(?<![\w.])\+?\d[\d\s().-]{8,}\d")
MAX_TRACE_CHARS = 2000


def mask(text: str, names: tuple[str, ...]) -> str:
    text = _PHONE.sub("[phone]", _LINK.sub("[link]", _EMAIL.sub("[email]", text)))
    people = sorted({n.strip() for n in names if n and n.strip()}, key=str.lower)
    numbered = list(enumerate(people, start=1))
    whole = sorted(((name, n) for n, name in numbered), key=lambda item: -len(item[0]))
    parts = [(part, n) for n, name in numbered for part in name.split() if len(part) > 2]
    for found, number in [*whole, *parts]:
        text = re.sub(
            rf"(?<!\w){re.escape(found)}(?!\w)", f"[person {number}]", text, flags=re.I
        )
    return text[:MAX_TRACE_CHARS]


def configure(settings: AgentSettings) -> None:
    if not (settings.langfuse_public_key and settings.langfuse_secret_key):
        return
    keys = f"{settings.langfuse_public_key}:{settings.langfuse_secret_key}".encode()
    provider = TracerProvider(
        resource=Resource.create(
            {"service.name": "hireflow-agent", "deployment.environment": settings.app_env}
        )
    )
    exporter = OTLPSpanExporter(
        endpoint=f"{settings.langfuse_base_url.rstrip('/')}/api/public/otel/v1/traces",
        headers={"Authorization": f"Basic {base64.b64encode(keys).decode()}"},
        timeout=10,
    )
    provider.add_span_processor(BatchSpanProcessor(exporter))
    _provider["current"] = provider


def use_provider(provider: TracerProvider | None) -> None:
    _provider["current"] = provider


def shutdown() -> None:
    if provider := _provider["current"]:
        provider.shutdown()


@contextmanager
def continued_from(headers: dict[str, str]) -> Iterator[None]:
    """Make the caller's span the parent of spans opened here."""
    token = context.attach(propagate.extract(headers))
    names = _names.set(_read_names(headers.get(NAMES_HEADER)))
    try:
        yield
    finally:
        _names.reset(names)
        context.detach(token)


def _read_names(header: str | None) -> tuple[str, ...] | None:
    """None means the caller did not allow content; anything unreadable counts as that."""
    if header is None:
        return None
    try:
        return tuple(str(name) for name in json.loads(base64.b64decode(header, validate=True)))
    except (ValueError, TypeError):
        return None


def record_text(span: trace.Span, field: str, text: str) -> None:
    """Attach a model's input or output, masked, if the caller allowed it."""
    names = _names.get()
    if names is not None:
        span.set_attribute(f"langfuse.observation.{field}", mask(text, names))


def record_prompt_size(span: trace.Span, characters: int) -> None:
    span.set_attribute(
        "langfuse.observation.input",
        f"Prompt of {characters} characters. Not stored, because it can contain resumes.",
    )


@contextmanager
def generation(name: str) -> Iterator[trace.Span]:
    provider = _provider["current"]
    if provider is None:
        yield trace.INVALID_SPAN
        return
    with provider.get_tracer("hireflow-agent").start_as_current_span(
        name,
        # The caller's trace name, user and chat, which Langfuse reads from every span.
        attributes={
            **{k: str(v) for k, v in baggage.get_all().items() if k.startswith("langfuse.")},
            "langfuse.observation.type": "generation",
        },
        record_exception=False,
        set_status_on_exception=False,
    ) as span:
        try:
            yield span
        except Exception as exc:
            span.set_status(trace.Status(trace.StatusCode.ERROR, type(exc).__name__))
            raise


def record_model(span: trace.Span, model: str, prompt_tokens: int, completion_tokens: int) -> None:
    span.set_attribute("gen_ai.request.model", model)
    span.set_attribute("gen_ai.usage.input_tokens", prompt_tokens)
    span.set_attribute("gen_ai.usage.output_tokens", completion_tokens)
