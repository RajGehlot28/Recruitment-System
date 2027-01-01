"""Offer endpoints for recruiters and candidates."""

from datetime import date
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field
from sqlalchemy import select

from app.api.deps import require_candidate
from app.api.errors import Recruiter, Session, domain_errors
from app.core.config import Settings, get_settings
from app.core.tenancy import UserContext
from app.db.models import Application, Candidate, Job, Offer
from app.modules.offers.service import OfferService, current_status

router = APIRouter(tags=["offers"])
Config = Annotated[Settings, Depends(get_settings)]
CandidateUser = Annotated[UserContext, Depends(require_candidate)]


class OfferRequest(BaseModel):
    salary: str = Field(min_length=1, max_length=120)
    start_date: date
    expires_on: date | None = None


class AnswerRequest(BaseModel):
    accept: bool


class OfferView(BaseModel):
    id: UUID
    application_id: UUID
    job_title: str
    candidate_name: str
    status: str
    salary: str
    start_date: date
    expires_on: date
    letter: str


async def _views(session, organization_id: UUID, *where) -> list[OfferView]:
    rows = await session.execute(
        select(Offer, Application, Candidate, Job)
        .join(Application, Application.id == Offer.application_id)
        .join(Candidate, Candidate.id == Application.candidate_id)
        .join(Job, Job.id == Application.job_id)
        .where(Offer.organization_id == organization_id, *where)
        .order_by(Offer.created_at.desc())
    )
    return [
        OfferView(
            id=o.id,
            application_id=a.id,
            job_title=job.title,
            candidate_name=c.full_name,
            status=current_status(o, a.status),
            salary=o.salary,
            start_date=o.start_date,
            expires_on=o.expires_on,
            letter=o.letter,
        )
        for o, a, c, job in rows
    ]


@router.get("/api/v1/offers", response_model=list[OfferView])
async def list_offers(session: Session, user: Recruiter) -> list[OfferView]:
    return await _views(session, user.organization_id)


@router.post("/api/v1/applications/{application_id}/offer", status_code=201)
async def prepare_offer(
    application_id: UUID,
    body: OfferRequest,
    session: Session,
    user: Recruiter,
    settings: Config,
) -> dict:
    with domain_errors():
        offer = await OfferService(session, user.tenant_scope, settings, user).prepare(
            application_id=application_id,
            salary=body.salary,
            start_date=body.start_date,
            expires_on=body.expires_on,
        )
    return {"id": str(offer.id), "status": offer.status, "letter": offer.letter}


@router.post("/api/v1/offers/{offer_id}/send")
async def send_offer(
    offer_id: UUID, session: Session, user: Recruiter, settings: Config
) -> dict:
    with domain_errors():
        service = OfferService(session, user.tenant_scope, settings, user)
        offer, delivery = await service.approve_and_send(offer_id)
    return {"id": str(offer.id), "status": offer.status, "email": delivery}


@router.get("/api/v1/candidate/offers", response_model=list[OfferView])
async def my_offers(session: Session, user: CandidateUser) -> list[OfferView]:
    # A draft is not yet an offer: the candidate never sees it.
    return await _views(
        session, user.organization_id, Candidate.account_id == user.user_id,
        Offer.status != "draft",
    )


@router.post("/api/v1/candidate/offers/{offer_id}/respond")
async def respond(
    offer_id: UUID, body: AnswerRequest, session: Session, user: CandidateUser, settings: Config
) -> dict:
    with domain_errors():
        service = OfferService(session, user.tenant_scope, settings, user)
        offer = await service.respond(offer_id, body.accept)
    return {"id": str(offer.id), "status": offer.status}
