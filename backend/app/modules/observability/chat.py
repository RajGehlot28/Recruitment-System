"""Tracing one chat turn and judging its answer. The chat itself does not depend on this."""

import logging
import random
from collections.abc import Awaitable, Callable
from dataclasses import dataclass

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core import tracing
from app.core.agent_client import AgentClient, AgentError
from app.core.config import Settings
from app.core.masking import mask
from app.db.models import Candidate
from app.modules.assistant.schemas import AssistantTurnResponse
from app.modules.assistant.service import AssistantService
from app.modules.observability.scores import ScoreSink

logger = logging.getLogger("hireflow.observability")

MEASURES = ("relevance", "groundedness", "context_sufficiency")
MAX_EVIDENCE = 30_000


@dataclass(frozen=True)
class JudgeTask:
    """What is needed to grade an answer after the recruiter already has it."""

    trace_id: str
    question: str
    answer: str
    evidence: str
    names: tuple[str, ...]
    parent: dict[str, str]  # headers that put the judge inside the turn's trace
    measures: tuple[str, ...] = MEASURES
    show_content: bool = False  # whether the judge's own answer may be traced


async def traced_turn(
    service: AssistantService,
    session: AsyncSession,
    organization_id,
    settings: Settings,
    run: Callable[[], Awaitable[AssistantTurnResponse]],
    question: str,
    user_id: str,
    conversation_id: str,
) -> tuple[AssistantTurnResponse, JudgeTask | None]:
    if not tracing.enabled():
        return await run(), None
    names = tuple(
        (
            await session.execute(
                select(Candidate.full_name).where(Candidate.organization_id == organization_id)
            )
        ).scalars()
    )
    cleaner = (lambda text: mask(text, names)) if settings.trace_content else None
    with (
        tracing.content_allowed(cleaner, names),
        tracing.trace_fields(
            trace_name="chat.turn", user_id=user_id, session_id=conversation_id
        ),
        tracing.span("chat.turn") as current,
    ):
        response = await run()
        answer = response.assistant_message.content
        for field in ("trace", "observation"):
            tracing.content(current, f"langfuse.{field}.input", question)
            tracing.content(current, f"langfuse.{field}.output", answer)
        identifier = tracing.trace_id(current)
        parent = tracing.outgoing_headers()
    # Only answers drawn from the records can be judged; fixed replies have no evidence.
    if not service.evidence or random.random() >= settings.live_judge_sample_rate:
        return response, None
    # A reply built by code comes from the database, and the judge sees only part of each
    # resume, so only whether it answers the question is scored, and no evidence is sent.
    measures = ("relevance",) if service.answered_by_functions else MEASURES
    evidence = "" if service.answered_by_functions else service.evidence[:MAX_EVIDENCE]
    return response, JudgeTask(
        identifier, question, answer, evidence, names, parent, measures,
        settings.trace_content,
    )


async def judge_turn(task: JudgeTask, agent: AgentClient, sink: ScoreSink) -> None:
    """Runs after the reply is sent. A failure here never reaches the recruiter."""
    try:
        cleaner = (lambda text: mask(text, task.names)) if task.show_content else None
        with tracing.continued_from(task.parent), tracing.content_allowed(cleaner, task.names):
            graded = await agent.judge_live(
                {
                    "question": task.question[:2000],
                    "answer": task.answer[:6000],
                    "evidence": task.evidence,
                }
            )
    except AgentError as exc:
        logger.warning("Live judge unavailable: %s", exc)
        return
    reason = mask(graded.reason, task.names)
    for measure in task.measures:
        await sink.record(task.trace_id, measure, getattr(graded, measure), reason)
