from datetime import datetime
from typing import Any
from uuid import UUID

from pydantic import BaseModel, Field


class ConversationCreateRequest(BaseModel):
    job_id: UUID | None = None
    title: str = Field(default="New Chat", min_length=1, max_length=200)


class AssistantChatRequest(BaseModel):
    message: str = Field(min_length=1, max_length=4000)


class AssistantMessageResponse(BaseModel):
    id: UUID
    role: str
    content: str
    metadata_json: dict[str, Any]
    created_at: datetime


class ConversationResponse(BaseModel):
    id: UUID
    organization_id: UUID
    job_id: UUID | None
    title: str
    langgraph_thread_id: str
    context_summary: dict[str, Any]
    created_at: datetime
    messages: list[AssistantMessageResponse] = Field(default_factory=list)


class AssistantTurnResponse(BaseModel):
    conversation_id: UUID
    conversation_title: str
    langgraph_thread_id: str
    job_id: UUID | None
    job_created: bool = False
    user_message: AssistantMessageResponse
    assistant_message: AssistantMessageResponse
    retrieved_previous_jobs: list[dict[str, Any]]
    requirements_updated: bool = False
    jd_drafted: bool = False
    published: bool = False
    job_status: str | None = None
    job_url: str | None = None
