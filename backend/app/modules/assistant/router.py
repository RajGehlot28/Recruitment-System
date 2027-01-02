from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import get_agent_client, get_security_recorder, require_roles
from app.core.agent_client import AgentClient
from app.core.config import Settings, get_settings
from app.core.tenancy import Role, UserContext
from app.db.session import get_db_session
from app.modules.assistant.schemas import (
    AssistantChatRequest,
    AssistantTurnResponse,
    ConversationCreateRequest,
    ConversationResponse,
)
from app.modules.assistant.service import AssistantService
from app.modules.observability.chat import judge_turn, traced_turn
from app.modules.observability.scores import build_score_sink
from app.modules.security.events import PROMPT_BLOCKED, RATE_LIMITED, SecurityRecorder
from app.modules.security.limits import messages_last_minute

router = APIRouter(prefix="/api/v1/assistant", tags=["assistant"])


@router.get("/conversations", response_model=list[ConversationResponse])
async def list_conversations(
    session: Annotated[AsyncSession, Depends(get_db_session, scope="function")],
    user: Annotated[UserContext, Depends(require_roles(Role.ADMIN, Role.RECRUITER))],
    agent: Annotated[AgentClient, Depends(get_agent_client)],
) -> list[ConversationResponse]:
    return await AssistantService(session, user, agent).list_conversations()


@router.post(
    "/conversations",
    response_model=ConversationResponse,
    status_code=status.HTTP_201_CREATED,
)
async def create_conversation(
    body: ConversationCreateRequest,
    session: Annotated[AsyncSession, Depends(get_db_session, scope="function")],
    user: Annotated[UserContext, Depends(require_roles(Role.ADMIN, Role.RECRUITER))],
    agent: Annotated[AgentClient, Depends(get_agent_client)],
) -> ConversationResponse:
    try:
        return await AssistantService(session, user, agent).create_conversation(body)
    except LookupError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc


@router.get("/conversations/{conversation_id}", response_model=ConversationResponse)
async def get_conversation(
    conversation_id: UUID,
    session: Annotated[AsyncSession, Depends(get_db_session, scope="function")],
    user: Annotated[UserContext, Depends(require_roles(Role.ADMIN, Role.RECRUITER))],
    agent: Annotated[AgentClient, Depends(get_agent_client)],
) -> ConversationResponse:
    try:
        return await AssistantService(session, user, agent).get_conversation(conversation_id)
    except LookupError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc


@router.post("/conversations/{conversation_id}/messages", response_model=AssistantTurnResponse)
async def send_message(
    conversation_id: UUID,
    body: AssistantChatRequest,
    session: Annotated[AsyncSession, Depends(get_db_session, scope="function")],
    user: Annotated[UserContext, Depends(require_roles(Role.ADMIN, Role.RECRUITER))],
    agent: Annotated[AgentClient, Depends(get_agent_client)],
    settings: Annotated[Settings, Depends(get_settings)],
    background: BackgroundTasks,
    recorder: Annotated[SecurityRecorder, Depends(get_security_recorder)],
) -> AssistantTurnResponse:
    async def record(action: str, details: dict) -> None:
        await recorder.record(
            user.organization_id,
            action,
            actor_type="internal",
            actor_id=user.user_id,
            resource_type="conversation",
            resource_id=str(conversation_id),
            metadata=details,
        )

    async def blocked(kind: str, excerpt: str) -> None:
        await record(PROMPT_BLOCKED, {"kind": kind, "excerpt": excerpt})

    sent = await messages_last_minute(session, user.organization_id, user.user_id)
    if sent >= settings.chat_messages_per_minute:
        await record(RATE_LIMITED, {"messages_last_minute": sent})
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail="You are sending messages very quickly. Please wait a minute.",
        )
    service = AssistantService(session, user, agent, settings, on_blocked=blocked)
    try:
        response, task = await traced_turn(
            service,
            session,
            user.organization_id,
            settings,
            lambda: service.send_message(
                conversation_id=conversation_id, message_text=body.message
            ),
            body.message,
            str(user.user_id),
            str(conversation_id),
        )
        if task:
            background.add_task(judge_turn, task, agent, build_score_sink(settings))
        return response
    except LookupError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
