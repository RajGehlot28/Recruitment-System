from typing import Any
from uuid import UUID

from pydantic import BaseModel, Field


class PublicBrandingResponse(BaseModel):
    organization_name: str
    company_name: str
    tagline: str
    primary_color: str
    accent_color: str
    logo_text: str
    consent_future_recruitment_text: str


class OrganizationSettingsResponse(BaseModel):
    organization_id: UUID
    branding: dict[str, Any]
    templates: dict[str, Any]
    retention_policy: dict[str, Any]
    llm_config: dict[str, Any]


class OrganizationSettingsUpdateRequest(BaseModel):
    branding: dict[str, Any] | None = None
    templates: dict[str, Any] | None = None
    retention_policy: dict[str, Any] | None = None
    llm_config: dict[str, Any] | None = None


class AdminOverviewResponse(BaseModel):
    total_jobs: int
    published_jobs: int
    draft_jobs: int
    total_applications: int
    shortlisted_count: int = Field(default=0, description="Populated from V2 shortlisting")
    interviews_count: int = Field(default=0, description="Populated from V3 scheduling")
    selected_count: int = Field(default=0, description="Populated from V3 hiring/offers")
    active_recruiters: int
    active_interviewers: int
    recent_jobs: list[dict[str, Any]]
    recent_applications: list[dict[str, Any]]
