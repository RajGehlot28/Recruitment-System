"""Interview kits, analytics, spreadsheet sync, templates and unsubscribing."""

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field
from sqlalchemy import select

from app.api.deps import get_agent_client
from app.api.errors import Recruiter, Session, domain_errors
from app.core.agent_client import AgentClient
from app.core.config import Settings, get_settings
from app.db.models import Candidate
from app.modules.analytics.service import hiring_analytics
from app.modules.hiring.service import (
    HiringService,
    organization_templates,
    save_organization_templates,
)
from app.modules.integrations.email import build_email_sender
from app.modules.integrations.google_auth import IntegrationError
from app.modules.integrations.sheets import build_sheet
from app.modules.messaging.unsubscribe import read_token
from app.modules.sheets.service import SheetService

router = APIRouter(tags=["hiring"])
Config = Annotated[Settings, Depends(get_settings)]
Agent = Annotated[AgentClient, Depends(get_agent_client)]


class TemplatesRequest(BaseModel):
    offer_letter: str | None = Field(default=None, max_length=5000)
    evaluation_criteria: list[str] | None = Field(default=None, max_length=30)


class UnsubscribeRequest(BaseModel):
    token: str = Field(min_length=10, max_length=600)


@router.get("/api/v1/jobs/{job_id}/interview-kit")
async def interview_kit(
    job_id: UUID, session: Session, user: Recruiter, agent: Agent, rebuild: bool = False
) -> dict:
    with domain_errors():
        return (
            await HiringService(session, user, agent).interview_kit(job_id, rebuild=rebuild)
        ).content


@router.get("/api/v1/analytics")
async def analytics(session: Session, user: Recruiter, settings: Config) -> dict:
    figures = await hiring_analytics(session, user.tenant_scope)
    figures["connected"] = {
        "email": build_email_sender(settings).delivers,
        "google_calendar": bool(
            settings.google_calendar_id and settings.google_service_account_file
        ),
        "google_sheets": bool(settings.google_sheet_id and settings.google_service_account_file),
        "zoom": bool(settings.zoom_client_secret),
    }
    return figures


@router.post("/api/v1/sheets/sync")
async def sync_sheet(session: Session, user: Recruiter, settings: Config) -> dict:
    gateway = build_sheet(settings, user.organization_slug)
    with domain_errors():
        try:
            return await SheetService(session, user, gateway).sync()
        except IntegrationError as exc:
            raise ValueError(str(exc)) from exc


@router.get("/api/v1/sheets/search")
async def search_sheet(
    q: str, session: Session, user: Recruiter, settings: Config
) -> list[list[str]]:
    gateway = build_sheet(settings, user.organization_slug)
    return await SheetService(session, user, gateway).query(q[:200])


@router.get("/api/v1/templates")
async def get_templates(session: Session, user: Recruiter) -> dict:
    return await organization_templates(session, user.organization_id)


@router.put("/api/v1/templates")
async def put_templates(body: TemplatesRequest, session: Session, user: Recruiter) -> dict:
    with domain_errors():
        return await save_organization_templates(
            session, user, body.model_dump(exclude_none=True)
        )


@router.post("/api/v1/public/unsubscribe")
async def unsubscribe(body: UnsubscribeRequest, session: Session, settings: Config) -> dict:
    """The signed token is the permission: it names one candidate and can only opt out."""
    with domain_errors():
        organization_id, candidate_id = read_token(settings, body.token)
    candidate = (
        await session.execute(
            select(Candidate).where(
                Candidate.id == candidate_id, Candidate.organization_id == organization_id
            )
        )
    ).scalar_one_or_none()
    if candidate is not None:
        candidate.email_opt_out = True
    return {"unsubscribed": True}
