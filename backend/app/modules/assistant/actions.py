"""Carries out what the recruiter confirmed. Each type of action has one executor."""

from collections.abc import Awaitable, Callable
from datetime import datetime
from uuid import UUID

from app.core import tracing
from app.core.tenancy import UserContext
from app.modules.applications.service import RecruiterApplicationService
from app.modules.applications.status import label
from app.modules.integrations.email import build_email_sender
from app.modules.interviews.service import InterviewService
from app.modules.messaging.service import MessageService, delivery_note
from app.modules.messaging.unsubscribe import unsubscribe_links
from app.modules.offers.service import OfferService


async def _status(session, actor, settings, action: dict) -> str:
    await RecruiterApplicationService(session, actor).update_status(
        UUID(action["application_id"]), action["to"], expected=action["from"]
    )
    return f"Done. **{action['name']}** is now **{label(action['to'])}**."


async def _interview(session, actor, settings, action: dict) -> str:
    service = InterviewService(session, actor.tenant_scope, settings, actor)
    times = [datetime.fromisoformat(t) for t in action["times"]]
    offering = action.get("offer") or len(times) > 1
    if action.get("interview_id") and offering:
        result = await service.offer_again(
            UUID(action["interview_id"]), times, action["minutes"]
        )
        done = "offered times"
    elif action.get("interview_id"):
        result = await service.reschedule(UUID(action["interview_id"]), times[0])
        done = "scheduled" if action.get("first") else "rescheduled"
    else:
        details = {
            "application_id": UUID(action["application_id"]),
            "interviewer_id": UUID(action["interviewer_id"]),
            "minutes": action["minutes"],
        }
        if offering:
            result = await service.propose(slots=times, **details)
            done = "offered times"
        else:
            result = await service.schedule(
                start=times[0], meeting_url=action.get("meeting_url"), **details
            )
            done = "scheduled"
    return "\n".join([f"Done. Interview {done} for **{action['name']}**.", *result.notes])


async def _cancel_interview(session, actor, settings, action: dict) -> str:
    service = InterviewService(session, actor.tenant_scope, settings, actor)
    result = await service.cancel(UUID(action["interview_id"]))
    return "\n".join([f"Done. **{action['name']}**'s interview is cancelled.", *result.notes])


async def _email(session, actor, settings, action: dict) -> str:
    service = MessageService(
        session,
        actor.tenant_scope,
        build_email_sender(settings),
        actor,
        unsubscribe_links(settings),
    )
    message_id = UUID(action["message_id"])
    await service.approve(message_id)
    message = await service.send(message_id)
    return f"Email to **{action['name']}**: {delivery_note(message)}."


async def _offer(session, actor, settings, action: dict) -> str:
    service = OfferService(session, actor.tenant_scope, settings, actor)
    _, delivery = await service.approve_and_send(UUID(action["offer_id"]))
    return (
        f"Done. The offer to **{action['name']}** is open in their portal; the status is "
        f"**offered**. Email {delivery}."
    )


_EXECUTORS: dict[str, Callable[..., Awaitable[str]]] = {
    "status": _status,
    "interview": _interview,
    "cancel_interview": _cancel_interview,
    "email": _email,
    "offer": _offer,
}


async def execute(session, actor: UserContext, settings, actions: list[dict]) -> str:
    results = []
    for action in actions:
        run = _EXECUTORS.get(action.get("type", "status"))
        if run is None:
            continue
        with tracing.tool(f"confirmed_{action.get('type', 'status')}", action) as span:
            try:
                results.append(await run(session, actor, settings, action))
            except (LookupError, ValueError) as exc:
                results.append(f"**{action.get('name')}** was not changed: {exc}")
            tracing.content(span, "langfuse.observation.output", results[-1])
    return "\n".join(results)
