"""Interview endpoints for recruiters, interviewers and candidates."""

from datetime import UTC, datetime
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Response
from pydantic import BaseModel, Field
from sqlalchemy import select

from app.api.deps import get_agent_client, get_storage_provider, require_candidate
from app.api.errors import Interviewer, Recruiter, Session, domain_errors
from app.core.agent_client import AgentClient, AgentError
from app.core.clock import from_db
from app.core.config import Settings, get_settings
from app.core.interfaces import StorageProvider
from app.core.tenancy import UserContext
from app.db.models import Application, Candidate, Document, Interview, Job, User
from app.modules.audit.service import AuditService
from app.modules.interviews.service import MAX_SLOTS, InterviewService

router = APIRouter(tags=["interviews"])
Config = Annotated[Settings, Depends(get_settings)]
CandidateUser = Annotated[UserContext, Depends(require_candidate)]


class ScheduleRequest(BaseModel):
    interviewer_id: UUID
    start: datetime | None = None
    slots: list[datetime] = Field(default_factory=list, max_length=MAX_SLOTS)
    duration_minutes: int = Field(default=45, ge=15, le=240)
    meeting_url: str | None = Field(default=None, max_length=500)


class TimeRequest(BaseModel):
    start: datetime


class FeedbackRequest(BaseModel):
    rating: int = Field(ge=1, le=5)
    recommendation: Literal["hire", "another_round", "no_hire"]
    notes: str = Field(min_length=3, max_length=4000)


class InterviewView(BaseModel):
    id: UUID
    application_id: UUID
    job_title: str
    candidate_name: str
    candidate_email: str
    interviewer_name: str
    round_number: int
    status: str
    scheduled_at: datetime | None
    duration_minutes: int
    offered_slots: list[str]
    meeting_url: str | None
    has_resume: bool
    feedback_rating: int | None
    feedback_recommendation: str | None
    feedback_notes: str | None
    feedback_summary: str | None


async def interview_views(session, organization_id: UUID, *where) -> list[InterviewView]:
    rows = await session.execute(
        select(Interview, Application, Candidate, Job, User)
        .join(Application, Application.id == Interview.application_id)
        .join(Candidate, Candidate.id == Application.candidate_id)
        .join(Job, Job.id == Application.job_id)
        .join(User, User.id == Interview.interviewer_id)
        .where(Interview.organization_id == organization_id, *where)
        .order_by(Interview.scheduled_at, Interview.created_at)
    )
    return [
        InterviewView(
            id=i.id,
            application_id=a.id,
            job_title=job.title,
            candidate_name=c.full_name,
            candidate_email=c.email,
            interviewer_name=user.full_name,
            round_number=i.round_number,
            status=i.status,
            scheduled_at=from_db(i.scheduled_at) if i.scheduled_at else None,
            duration_minutes=i.duration_minutes,
            offered_slots=i.offered_slots or [],
            meeting_url=i.meeting_url,
            has_resume=a.resume_document_id is not None,
            feedback_rating=i.feedback_rating,
            feedback_recommendation=i.feedback_recommendation,
            feedback_notes=i.feedback_notes,
            feedback_summary=i.feedback_summary,
        )
        for i, a, c, job, user in rows
    ]


class Outcome(BaseModel):
    id: UUID
    status: str
    notes: list[str]


def _outcome(result) -> Outcome:
    return Outcome(id=result.interview.id, status=result.interview.status, notes=result.notes)


@router.get("/api/v1/interviewers")
async def list_interviewers(session: Session, user: Recruiter, settings: Config) -> list[dict]:
    people = await InterviewService(session, user.tenant_scope, settings, user).interviewers()
    return [{"id": str(p.id), "full_name": p.full_name} for p in people]


@router.get(
    "/api/v1/applications/{application_id}/interviews", response_model=list[InterviewView]
)
async def application_interviews(
    application_id: UUID, session: Session, user: Recruiter
) -> list[InterviewView]:
    return await interview_views(
        session, user.organization_id, Interview.application_id == application_id
    )


@router.post(
    "/api/v1/applications/{application_id}/interviews", response_model=Outcome, status_code=201
)
async def create_interview(
    application_id: UUID,
    body: ScheduleRequest,
    session: Session,
    user: Recruiter,
    settings: Config,
) -> Outcome:
    service = InterviewService(session, user.tenant_scope, settings, user)
    with domain_errors():
        if body.start is not None:
            result = await service.schedule(
                application_id=application_id,
                interviewer_id=body.interviewer_id,
                start=body.start,
                minutes=body.duration_minutes,
                meeting_url=body.meeting_url,
            )
        else:
            result = await service.propose(
                application_id=application_id,
                interviewer_id=body.interviewer_id,
                slots=body.slots,
                minutes=body.duration_minutes,
            )
    return _outcome(result)


@router.post("/api/v1/interviews/{interview_id}/reschedule", response_model=Outcome)
async def reschedule(
    interview_id: UUID, body: TimeRequest, session: Session, user: Recruiter, settings: Config
) -> Outcome:
    with domain_errors():
        service = InterviewService(session, user.tenant_scope, settings, user)
        return _outcome(await service.reschedule(interview_id, body.start))


@router.post("/api/v1/interviews/{interview_id}/cancel", response_model=Outcome)
async def cancel(
    interview_id: UUID, session: Session, user: Recruiter, settings: Config
) -> Outcome:
    with domain_errors():
        service = InterviewService(session, user.tenant_scope, settings, user)
        return _outcome(await service.cancel(interview_id))


@router.get("/api/v1/interviewer/interviews")
async def my_interviews(session: Session, interviewer: Interviewer) -> dict:
    """Only the signed-in interviewer's own interviews."""
    views = await interview_views(
        session,
        interviewer.organization_id,
        Interview.interviewer_id == interviewer.user_id,
        Interview.status.in_(("scheduled", "completed")),
    )
    now = datetime.now(UTC)
    upcoming = [v for v in views if v.status == "scheduled" and v.scheduled_at >= now]
    past = [v for v in views if v not in upcoming]
    return {
        "upcoming_count": len(upcoming),
        "past_count": len(past),
        "upcoming_interviews": upcoming,
        "past_interviews": list(reversed(past)),
    }


@router.get("/api/v1/interviewer/interviews/{interview_id}/resume")
async def interview_resume(
    interview_id: UUID,
    session: Session,
    interviewer: Interviewer,
    storage: Annotated[StorageProvider, Depends(get_storage_provider)],
) -> Response:
    with domain_errors():
        document = (
            await session.execute(
                select(Document)
                .join(Application, Application.resume_document_id == Document.id)
                .join(Interview, Interview.application_id == Application.id)
                .where(
                    Interview.id == interview_id,
                    Interview.interviewer_id == interviewer.user_id,
                    Interview.organization_id == interviewer.organization_id,
                    Interview.status != "cancelled",
                )
            )
        ).scalar_one_or_none()
        if document is None:
            raise LookupError("Resume not found")
    await AuditService(session, interviewer.tenant_scope).log(
        actor_type="internal",
        actor_id=interviewer.user_id,
        action="document.resume_accessed",
        resource_type="document",
        resource_id=str(document.id),
    )
    name = document.filename.replace('"', "").replace("\r", "").replace("\n", "")
    try:
        content = await storage.get_object(
            organization_id=interviewer.organization_id, storage_key=document.storage_key
        )
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail="Resume file is not available") from exc
    return Response(
        content=content,
        media_type=document.mime_type,
        headers={
            "Content-Disposition": f'attachment; filename="{name}"',
            "X-Content-Type-Options": "nosniff",
            "Cache-Control": "no-store",
        },
    )


@router.post("/api/v1/interviewer/interviews/{interview_id}/feedback", response_model=Outcome)
async def give_feedback(
    interview_id: UUID,
    body: FeedbackRequest,
    session: Session,
    interviewer: Interviewer,
    settings: Config,
    agent: Annotated[AgentClient, Depends(get_agent_client)],
) -> Outcome:
    service = InterviewService(session, interviewer.tenant_scope, settings, interviewer)
    with domain_errors():
        interview = await service.get(interview_id)
        if interview.interviewer_id != interviewer.user_id:
            raise LookupError("Interview not found")
    notes: list[str] = []
    try:
        summary = await agent.summarise_feedback(
            job_title="the role",
            rating=body.rating,
            recommendation=body.recommendation,
            notes=body.notes,
        )
    except AgentError:
        summary, notes = None, ["The AI summary is unavailable; your notes were saved."]
    with domain_errors():
        saved = await service.feedback(
            interview_id,
            rating=body.rating,
            recommendation=body.recommendation,
            notes=body.notes,
            summary=summary,
        )
    return Outcome(id=saved.id, status=saved.status, notes=notes)


@router.get("/api/v1/candidate/interviews")
async def candidate_interviews(session: Session, user: CandidateUser) -> list[dict]:
    """The candidate's own interviews, without feedback or other people's details."""
    views = await interview_views(
        session,
        user.organization_id,
        Candidate.account_id == user.user_id,
        Interview.status.in_(("scheduled", "completed")),
    )
    return [
        v.model_dump(
            include={
                "id",
                "job_title",
                "round_number",
                "status",
                "scheduled_at",
                "duration_minutes",
                "meeting_url",
            }
        )
        for v in views
    ]
