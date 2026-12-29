from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, EmailStr, Field

# Strictly only one Admin exists; Admin creates Recruiter and Interviewer accounts only.
CreatableRoleLiteral = Literal["recruiter", "interviewer"]


class CreateInternalUserRequest(BaseModel):
    email: EmailStr
    password: str = Field(min_length=8, max_length=128)
    full_name: str = Field(min_length=2, max_length=160)
    roles: list[CreatableRoleLiteral] = Field(min_length=1, max_length=1)


class UpdateInternalUserRequest(BaseModel):
    full_name: str | None = Field(default=None, min_length=2, max_length=160)
    roles: list[CreatableRoleLiteral] | None = Field(default=None, min_length=1, max_length=1)
    is_active: bool | None = None


class InternalUserResponse(BaseModel):
    id: UUID
    organization_id: UUID
    email: EmailStr
    full_name: str
    is_active: bool
    roles: list[str]
    created_at: datetime


class InterviewerInterviewItem(BaseModel):
    id: UUID
    campaign_title: str
    scheduled_at: datetime
    candidate_name: str
    candidate_email: EmailStr
    resume_filename: str | None = None
    resume_download_url: str | None = None
    zoom_link: str | None = None
    status: str


class InterviewerWorkspaceResponse(BaseModel):
    upcoming_count: int
    past_count: int
    upcoming_interviews: list[InterviewerInterviewItem]
    past_interviews: list[InterviewerInterviewItem]
    note: str
