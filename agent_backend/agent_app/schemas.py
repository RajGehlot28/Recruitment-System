from typing import Any, Literal
from uuid import UUID

from pydantic import BaseModel, Field


class AgentActorContext(BaseModel):
    organization_id: UUID
    user_id: UUID
    full_name: str
    roles: list[str]


class AssistantTurnInput(BaseModel):
    actor: AgentActorContext
    conversation_id: UUID
    langgraph_thread_id: str
    user_message: str
    history: list[dict[str, str]] = Field(default_factory=list)
    job_context: dict[str, Any] | None = None
    retrieved_jobs: list[dict[str, Any]] = Field(default_factory=list)


class ProposedJob(BaseModel):
    title: str
    department: str = "Engineering"
    location: str = "Jaipur"
    employment_type: str = "Full-time"


class ProposedRequirements(BaseModel):
    change_note: str = "Updated via HR Assistant"
    summary: str = ""
    must_have_skills: list[str] = Field(default_factory=list)
    nice_to_have_skills: list[str] = Field(default_factory=list)
    experience_years: int | None = None
    location: str = "Jaipur"
    compensation_range: str | None = None
    responsibilities: list[str] = Field(default_factory=list)


class AssistantTurnResult(BaseModel):
    assistant_reply: str
    suggested_thread_title: str | None = None
    should_create_job: bool = False
    proposed_job: ProposedJob | None = None
    should_update_requirements: bool = False
    proposed_requirements: ProposedRequirements | None = None
    should_generate_jd: bool = False
    proposed_jd_title: str | None = None
    proposed_jd_markdown: str | None = None
    should_publish_job: bool = False
    desired_job_status: Literal["closed", "draft"] | None = None


class JDGenerateInput(BaseModel):
    actor: AgentActorContext
    job_title: str
    department: str
    location: str
    employment_type: str
    latest_requirements: dict[str, Any] = Field(default_factory=dict)
    extra_instructions: str | None = None


class JDGenerateResult(BaseModel):
    title: str
    content_markdown: str


class ResumeExtractInput(BaseModel):
    organization_id: UUID
    document_id: UUID
    extracted_text: str


class ResumeExtractResult(BaseModel):
    summary: str = ""
    skills: list[str] = Field(default_factory=list)
    years_of_experience: float | None = None
    education: list[str] = Field(default_factory=list)
    recent_roles: list[str] = Field(default_factory=list)


class MatchRequirement(BaseModel):
    id: str
    kind: Literal["must", "nice", "experience"]
    text: str


class MatchInput(BaseModel):
    organization_id: UUID
    requirements: list[MatchRequirement] = Field(min_length=1, max_length=40)
    resume_text: str


class RequirementAssessment(BaseModel):
    requirement_id: str
    verdict: Literal["met", "partial", "not_found"]
    quote: str = ""


class MatchJudgement(BaseModel):
    """What the model is asked to return."""

    assessments: list[RequirementAssessment] = Field(default_factory=list)


class MatchResult(MatchJudgement):
    model: str
    prompt_version: str
