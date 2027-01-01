"""Candidate message drafts: written with AI, edited and approved by a person.

A draft is edited and approved here, and can then be sent.
"""

from datetime import UTC, datetime
from typing import Annotated, Literal
from uuid import UUID

import httpx
from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import get_agent_client, require_roles
from app.core.agent_client import AgentClient, AgentError
from app.core.config import Settings, get_settings
from app.core.tenancy import Role, UserContext
from app.db.models import (
    Application,
    Candidate,
    CommunicationDraft,
    Job,
    MatchAssessment,
    Organization,
)
from app.db.repository import TenantScopedRepository
from app.db.session import get_db_session
from app.modules.applications.status import label
from app.modules.audit.service import AuditService
from app.modules.integrations.email import build_email_sender
from app.modules.messaging.service import MessageService
from app.modules.messaging.unsubscribe import unsubscribe_links

router = APIRouter(tags=["communications"])

Session = Annotated[AsyncSession, Depends(get_db_session, scope="function")]
Staff = Annotated[UserContext, Depends(require_roles(Role.ADMIN, Role.RECRUITER))]

Kind = Literal["update", "interview_invite", "offer", "rejection"]
# A message must fit where the application actually is.
ALLOWED_STATUSES: dict[str, tuple[str, ...]] = {
    "interview_invite": ("shortlisted", "interview_scheduled"),
    "offer": ("selected", "offered"),
    "rejection": ("rejected",),
}


class DraftCreate(BaseModel):
    kind: Kind


class DraftEdit(BaseModel):
    subject: str = Field(min_length=3, max_length=200)
    body: str = Field(min_length=10, max_length=5000)


class DraftResponse(BaseModel):
    id: UUID
    kind: str
    subject: str
    body: str
    status: str
    recipient: str
    approved_at: datetime | None


def _response(draft: CommunicationDraft, recipient: str) -> DraftResponse:
    return DraftResponse(
        id=draft.id,
        kind=draft.kind,
        subject=draft.subject,
        body=draft.body,
        status=draft.status,
        recipient=recipient,
        approved_at=draft.approved_at,
    )


async def _context(session: AsyncSession, user: UserContext, application_id: UUID):
    row = (
        await session.execute(
            select(Application, Candidate, Job)
            .join(Candidate, Candidate.id == Application.candidate_id)
            .join(Job, Job.id == Application.job_id)
            .where(
                Application.id == application_id,
                Application.organization_id == user.organization_id,
            )
        )
    ).one_or_none()
    if row is None:
        raise HTTPException(status_code=404, detail="Application not found")
    return row


async def _audit(session: AsyncSession, user: UserContext, action: str, draft_id: UUID) -> None:
    await AuditService(session, user.tenant_scope).log(
        actor_type="internal",
        actor_id=user.user_id,
        action=action,
        resource_type="communication_draft",
        resource_id=str(draft_id),
    )


@router.post("/api/v1/drafts/{draft_id}/send", response_model=DraftResponse)
async def send_draft(
    draft_id: UUID,
    session: Session,
    user: Staff,
    settings: Annotated[Settings, Depends(get_settings)],
) -> DraftResponse:
    service = MessageService(
        session,
        user.tenant_scope,
        build_email_sender(settings),
        user,
        unsubscribe_links(settings),
    )
    try:
        sent = await service.send(draft_id)
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    _, candidate, _ = await _context(session, user, sent.application_id)
    return _response(sent, candidate.email)


@router.get("/api/v1/applications/{application_id}/drafts", response_model=list[DraftResponse])
async def list_drafts(application_id: UUID, session: Session, user: Staff) -> list[DraftResponse]:
    _, candidate, _ = await _context(session, user, application_id)
    repo = TenantScopedRepository(session, user.tenant_scope, CommunicationDraft)
    drafts = (
        await session.execute(
            repo.scoped_select()
            .where(CommunicationDraft.application_id == application_id)
            .order_by(CommunicationDraft.created_at.desc())
        )
    ).scalars()
    return [_response(d, candidate.email) for d in drafts]


@router.post(
    "/api/v1/applications/{application_id}/drafts",
    response_model=DraftResponse,
    status_code=status.HTTP_201_CREATED,
)
async def create_draft(
    application_id: UUID,
    body: DraftCreate,
    session: Session,
    user: Staff,
    agent: Annotated[AgentClient, Depends(get_agent_client)],
) -> DraftResponse:
    app, candidate, job = await _context(session, user, application_id)
    allowed = ALLOWED_STATUSES.get(body.kind)
    if allowed and app.status not in allowed:
        needs = " or ".join(label(s) for s in allowed)
        raise HTTPException(
            status_code=400,
            detail=f"This message is for applications that are {needs}, not {label(app.status)}.",
        )
    organization = (
        await session.execute(
            select(Organization.name).where(Organization.id == user.organization_id)
        )
    ).scalar_one()
    assessment = (
        await session.execute(
            select(MatchAssessment).where(
                MatchAssessment.organization_id == user.organization_id,
                MatchAssessment.application_id == app.id,
            )
        )
    ).scalar_one_or_none()
    # Only requirement names go to the model: no candidate details at all.
    strengths = [
        r["text"] for r in (assessment.results if assessment else []) if r["verdict"] == "met"
    ]
    try:
        written = await agent.draft_message(
            kind=body.kind,
            job_title=job.title,
            organization_name=organization,
            strengths=[] if body.kind == "rejection" else strengths[:4],
        )
    except (AgentError, httpx.HTTPError, ValueError) as exc:
        raise HTTPException(status_code=502, detail="The draft could not be written.") from exc
    first_name = ((app.applicant_snapshot or {}).get("full_name") or candidate.full_name).split()
    name = first_name[0] if first_name else "there"
    draft = CommunicationDraft(
        application_id=app.id,
        kind=body.kind,
        subject=written.subject.replace("{name}", name)[:200],
        body=written.body.replace("{name}", name)[:5000],
        status="draft",
        model=written.model,
        prompt_version=written.prompt_version,
        created_by=user.user_id,
    )
    TenantScopedRepository(session, user.tenant_scope, CommunicationDraft).add_scoped(draft)
    await session.flush()
    await _audit(session, user, "communication.drafted", draft.id)
    return _response(draft, candidate.email)


async def _draft(session: AsyncSession, user: UserContext, draft_id: UUID) -> CommunicationDraft:
    draft = await TenantScopedRepository(
        session, user.tenant_scope, CommunicationDraft
    ).get_by_id(draft_id)
    if draft is None:
        raise HTTPException(status_code=404, detail="Draft not found")
    return draft


@router.patch("/api/v1/drafts/{draft_id}", response_model=DraftResponse)
async def edit_draft(
    draft_id: UUID, body: DraftEdit, session: Session, user: Staff
) -> DraftResponse:
    draft = await _draft(session, user, draft_id)
    if draft.status not in ("draft", "approved"):
        raise HTTPException(status_code=400, detail="A sent message cannot be edited.")
    draft.subject, draft.body = body.subject.strip(), body.body.strip()
    draft.status, draft.approved_by, draft.approved_at = "draft", None, None  # approve again
    await session.flush()
    _, candidate, _ = await _context(session, user, draft.application_id)
    return _response(draft, candidate.email)


@router.post("/api/v1/drafts/{draft_id}/approve", response_model=DraftResponse)
async def approve_draft(draft_id: UUID, session: Session, user: Staff) -> DraftResponse:
    draft = await _draft(session, user, draft_id)
    app, candidate, _ = await _context(session, user, draft.application_id)
    allowed = ALLOWED_STATUSES.get(draft.kind)
    if allowed and app.status not in allowed:
        raise HTTPException(
            status_code=400, detail="The application status has changed. Write a new draft."
        )
    draft.status = "approved"
    draft.approved_by = user.user_id
    draft.approved_at = datetime.now(UTC)
    await session.flush()
    await _audit(session, user, "communication.approved", draft.id)
    return _response(draft, candidate.email)
