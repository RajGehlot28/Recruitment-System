from datetime import datetime
from typing import Any
from uuid import UUID

from pydantic import BaseModel, Field


class RequirementsPayload(BaseModel):
    summary: str = ""
    must_have_skills: list[str] = Field(default_factory=list)
    nice_to_have_skills: list[str] = Field(default_factory=list)
    experience_years: int | None = Field(default=None, ge=0, le=50)
    location: str = "Jaipur"
    compensation_range: str | None = None
    responsibilities: list[str] = Field(default_factory=list)


class JobCreateRequest(BaseModel):
    title: str = Field(min_length=2, max_length=200)
    department: str = Field(default="Engineering", min_length=2, max_length=120)
    location: str = Field(default="Jaipur", min_length=2, max_length=160)
    employment_type: str = Field(default="Full-time", min_length=2, max_length=64)
    initial_requirements: RequirementsPayload | None = None


class JobUpdateRequest(BaseModel):
    title: str | None = Field(default=None, min_length=2, max_length=200)
    department: str | None = Field(default=None, min_length=2, max_length=120)
    location: str | None = Field(default=None, min_length=2, max_length=160)
    employment_type: str | None = Field(default=None, min_length=2, max_length=64)
    status: str | None = Field(default=None)
    requirements: RequirementsPayload | None = None


class JobDescriptionUpsertRequest(BaseModel):
    title: str = Field(min_length=2, max_length=200)
    content_markdown: str = Field(min_length=10)


class JobDescriptionGenerateRequest(BaseModel):
    extra_instructions: str | None = Field(default=None, max_length=1000)


class JobDescriptionResponse(BaseModel):
    id: UUID
    job_id: UUID
    title: str
    content_markdown: str
    approval_status: str
    approved_by: UUID | None
    approved_at: datetime | None
    updated_at: datetime


class ApprovePublishRequest(BaseModel):
    publish_now: bool = True


class JobSummaryResponse(BaseModel):
    id: UUID
    organization_id: UUID
    title: str
    department: str
    location: str
    employment_type: str
    status: str
    published_at: datetime | None
    created_at: datetime
    latest_jd_status: str | None = None
    applications_count: int = 0


class JobDetailResponse(BaseModel):
    id: UUID
    organization_id: UUID
    title: str
    department: str
    location: str
    employment_type: str
    status: str
    published_at: datetime | None
    created_at: datetime
    requirements: dict[str, Any] = Field(default_factory=dict)
    job_description: JobDescriptionResponse | None
    applications_count: int = 0


class PublicJobResponse(BaseModel):
    id: UUID
    title: str
    department: str
    location: str
    employment_type: str
    published_at: datetime | None
    jd_title: str
    content_markdown: str
