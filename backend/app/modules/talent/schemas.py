from uuid import UUID

from pydantic import BaseModel, Field


class CandidateApplicationSummary(BaseModel):
    application_id: UUID
    job_id: UUID
    job_title: str
    status: str


class DuplicateHint(BaseModel):
    candidate_id: UUID
    name: str
    reason: str


class CandidateRecord(BaseModel):
    id: UUID
    name: str
    email: str
    phone: str | None
    location: str | None
    skills: list[str]
    years_of_experience: float | None
    applications: list[CandidateApplicationSummary]
    duplicates: list[DuplicateHint] = Field(default_factory=list)


class CandidateListResponse(BaseModel):
    total: int
    candidates: list[CandidateRecord]
