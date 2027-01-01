"""Tracing and the live judge, with spans and scores captured in memory."""

import sys
from pathlib import Path

import pytest
from httpx import AsyncClient
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

from app.core import tracing
from app.core.masking import mask
from app.modules.observability.scores import ScoreSink
from tests.integration.test_v3_operations import ASHA, _setup


@pytest.fixture
def spans():
    exporter = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    tracing.use_provider(provider)
    yield exporter
    tracing.use_provider(None)


def test_masking_removes_contact_details_and_names() -> None:
    text = mask(
        "Asha Rao (asha@example.com, +91 9000000000): ask Asha. https://x.example.com/a?t=1",
        ["Asha Rao"],
    )
    assert "Asha" not in text and "9000000000" not in text and "example.com" not in text
    assert text.startswith("[person 1] ([email], [phone]): ask [person 1].")


@pytest.mark.asyncio
async def test_a_chat_turn_is_traced_masked_and_judged(
    client: AsyncClient, spans: InMemorySpanExporter, monkeypatch
) -> None:
    scores: list[tuple] = []

    class Captured(ScoreSink):
        async def record(self, trace_id, name, value, comment) -> None:
            scores.append((trace_id, name, value))

    monkeypatch.setattr(
        "app.modules.assistant.router.build_score_sink", lambda settings: Captured()
    )
    job_id, _, _ = await _setup(client)
    conv = (
        await client.post("/api/v1/assistant/conversations", json={"job_id": job_id})
    ).json()["id"]
    url = f"/api/v1/assistant/conversations/{conv}/messages"
    response = await client.post(url, json={"message": "is Asha Rao a good fit?"})
    assert response.status_code == 200, response.text

    turn = next(s for s in spans.get_finished_spans() if s.name == "chat.turn")
    everything = " ".join(
        str(value) for s in spans.get_finished_spans() for value in s.attributes.values()
    )
    assert "Asha" not in everything and ASHA["email"] not in everything
    assert "[person 1]" in turn.attributes["langfuse.trace.input"]
    assert {name for _, name, _ in scores} == {
        "relevance",
        "groundedness",
        "context_sufficiency",
    }
    assert scores[0][0] == f"{turn.context.trace_id:032x}"


@pytest.mark.asyncio
async def test_a_failing_judge_never_affects_the_chat(
    client: AsyncClient, spans: InMemorySpanExporter, monkeypatch
) -> None:
    from app.core.agent_client import AgentError

    async def broken(self, payload):
        raise AgentError("down")

    monkeypatch.setattr("app.core.agent_client._BaseAgentClient.judge_live", broken)
    job_id, _, _ = await _setup(client)
    conv = (
        await client.post("/api/v1/assistant/conversations", json={"job_id": job_id})
    ).json()["id"]
    response = await client.post(
        f"/api/v1/assistant/conversations/{conv}/messages", json={"message": "who applied?"}
    )
    assert response.status_code == 200


@pytest.mark.asyncio
async def test_functions_and_confirmed_actions_are_traced_as_tools(
    client: AsyncClient, spans: InMemorySpanExporter
) -> None:
    job_id, _, _ = await _setup(client)
    conv = (
        await client.post("/api/v1/assistant/conversations", json={"job_id": job_id})
    ).json()["id"]
    url = f"/api/v1/assistant/conversations/{conv}/messages"
    await client.post(url, json={"message": "reject Asha Rao"})
    await client.post(url, json={"message": "Confirm"})
    tools = {
        s.name: s.attributes
        for s in spans.get_finished_spans()
        if s.attributes.get("langfuse.observation.type") == "tool"
    }
    assert {"tool.change_application_status", "tool.confirmed_status"} <= set(tools)
    sent = " ".join(str(v) for attributes in tools.values() for v in attributes.values())
    assert "[person 1]" in sent and "Asha" not in sent


@pytest.mark.asyncio
async def test_every_span_of_a_turn_carries_the_trace_name_and_chat(
    client: AsyncClient, spans: InMemorySpanExporter
) -> None:
    job_id, _, _ = await _setup(client)
    conv = (
        await client.post("/api/v1/assistant/conversations", json={"job_id": job_id})
    ).json()["id"]
    await client.post(
        f"/api/v1/assistant/conversations/{conv}/messages", json={"message": "reject Asha Rao"}
    )
    for span in spans.get_finished_spans():
        assert span.attributes["langfuse.trace.name"] == "chat.turn", span.name
        assert span.attributes["langfuse.session.id"] == conv
    turn = next(s for s in spans.get_finished_spans() if s.name == "chat.turn")
    assert "[person 1]" in turn.attributes["langfuse.observation.input"]


def test_a_shared_first_name_never_leaves_a_surname_visible() -> None:
    text = mask("RAJ JI and Raj Gehlot", ["Raj Gehlot", "RAJ JI"])
    assert "JI" not in text and "Gehlot" not in text and "Raj" not in text.title()


def test_the_agent_adds_the_trace_name_to_its_model_calls() -> None:
    import sys
    from pathlib import Path

    sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "agent_backend"))
    from agent_app import observability

    exporter = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    observability.use_provider(provider)
    tracing.use_provider(provider)
    try:
        with tracing.trace_fields(trace_name="chat.turn"), tracing.span("chat.turn"):
            headers = tracing.outgoing_headers()
        with observability.continued_from(headers), observability.generation("llm.Test"):
            pass
    finally:
        observability.use_provider(None)
        tracing.use_provider(None)
    turn, call = exporter.get_finished_spans()
    assert call.attributes["langfuse.trace.name"] == "chat.turn"
    assert call.context.trace_id == turn.context.trace_id


def test_model_answers_are_traced_masked_only_when_the_backend_allows_it() -> None:
    sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "agent_backend"))
    from agent_app import observability

    exporter = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    observability.use_provider(provider)
    try:
        with tracing.content_allowed(lambda text: text, ("Asha Rao",)):
            allowed = tracing.outgoing_headers()
        for headers in (allowed, tracing.outgoing_headers()):
            with observability.continued_from(headers), observability.generation("llm.X") as span:
                observability.record_text(span, "output", "Asha Rao, asha@example.com")
    finally:
        observability.use_provider(None)

    shown, hidden = exporter.get_finished_spans()
    assert shown.attributes["langfuse.observation.output"] == "[person 1], [email]"
    assert "langfuse.observation.output" not in hidden.attributes
