from datetime import datetime
from typing import Any
from uuid import UUID

from pydantic import BaseModel, EmailStr, Field, computed_field

from app.modules.applications.consent import is_consent_active
from app.modules.applications.status import WITHDRAWABLE


class CandidateProfileResponse(BaseModel):
    account_id: UUID
    candidate_id: UUID
    organization_id: UUID
    email: EmailStr
    full_name: str
    phone: str | None
    location: str | None
    linkedin_url: str | None
    summary: str | None
    parsed_profile: dict[str, Any]


class CandidateProfileUpdateRequest(BaseModel):
    full_name: str | None = Field(default=None, min_length=2, max_length=160)
    phone: str | None = Field(default=None, max_length=40)
    location: str | None = Field(default=None, max_length=160)
    linkedin_url: str | None = Field(default=None, max_length=300)
    summary: str | None = Field(default=None, max_length=2000)


class DocumentResponse(BaseModel):
    id: UUID
    candidate_id: UUID
    filename: str
    mime_type: str
    file_size_bytes: int
    parse_status: str
    parse_error: str | None
    structured_data: dict[str, Any]
    created_at: datetime


class ApplicationCreateRequest(BaseModel):
    job_id: UUID
    resume_document_id: UUID | None = None
    full_name: str | None = Field(default=None, min_length=2, max_length=160)
    email: EmailStr | None = None
    phone: str | None = Field(default=None, max_length=40)
    location: str | None = Field(default=None, max_length=160)
    linkedin_url: str | None = Field(default=None, max_length=300)
    cover_note: str | None = Field(default=None, max_length=3000)
    consent_application_processing: bool = True
    consent_future_recruitment: bool = False


class ApplicationStatusUpdateRequest(BaseModel):
    status: str


class CandidateApplicationResponse(BaseModel):
    id: UUID
    job_id: UUID
    job_title: str
    department: str
    location: str
    status: str
    resume_document_id: UUID | None
    cover_note: str | None
    applied_at: datetime

    @computed_field
    @property
    def can_withdraw(self) -> bool:
        return self.status in WITHDRAWABLE

    @computed_field
    @property
    def can_decline_offer(self) -> bool:
        return self.status == "offered"


class NextStatus(BaseModel):
    value: str
    final: bool


class RecruiterApplicationResponse(BaseModel):
    id: UUID
    job_id: UUID
    candidate_id: UUID
    candidate_name: str
    candidate_email: EmailStr
    status: str
    next_statuses: list[NextStatus] = Field(default_factory=list)
    resume_document_id: UUID | None
    resume_filename: str | None
    resume_parse_status: str | None
    parsed_profile: dict[str, Any]
    applicant_snapshot: dict[str, Any] = Field(default_factory=dict)
    future_recruitment_consent: bool
    cover_note: str | None = None
    applied_at: datetime


class FutureConsentUpdateRequest(BaseModel):
    granted: bool


class ConsentRecordResponse(BaseModel):
    id: UUID
    purpose: str
    granted: bool
    policy_version: str
    captured_at: datetime
    withdrawn_at: datetime | None

    @computed_field
    @property
    def active(self) -> bool:
        return is_consent_active(self.granted, self.captured_at, self.withdrawn_at)
