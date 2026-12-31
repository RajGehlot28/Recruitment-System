from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import get_agent_client, require_roles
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
) -> AssistantTurnResponse:
    try:
        return await AssistantService(session, user, agent, settings).send_message(
            conversation_id=conversation_id,
            message_text=body.message,
        )
    except LookupError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
