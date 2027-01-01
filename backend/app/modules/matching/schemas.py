from datetime import datetime
from uuid import UUID

from pydantic import BaseModel, Field


class RequirementResult(BaseModel):
    id: str
    kind: str
    text: str
    verdict: str
    quote: str
    unverified: bool = False


class CandidateMatch(BaseModel):
    application_id: UUID
    candidate_name: str
    status: str
    state: str  # assessed | outdated | not_assessed | no_resume
    rank: int | None = None
    score: int | None = None
    must_met: int | None = None
    must_total: int | None = None
    results: list[RequirementResult] = Field(default_factory=list)
    flags: list[str] = Field(default_factory=list)
    model: str | None = None
    assessed_at: datetime | None = None


class RankingResponse(BaseModel):
    job_id: UUID
    job_title: str
    requirement_count: int
    candidates: list[CandidateMatch]
    failed: int = 0
    remaining: int = 0
