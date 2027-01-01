"""Offers: prepared, approved by a person, sent, and answered by the candidate."""

from datetime import UTC, date, datetime, timedelta
from string import Template
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.clock import local_today
from app.core.config import Settings
from app.core.tenancy import TenantScope, UserContext
from app.db.models import (
    Application,
    Candidate,
    Job,
    Offer,
    Organization,
    OrganizationSettings,
)
from app.db.repository import TenantScopedRepository
from app.modules.applications.service import CandidatePortalService, RecruiterApplicationService
from app.modules.applications.status import label
from app.modules.audit.service import AuditService
from app.modules.integrations.email import build_email_sender
from app.modules.messaging.service import MessageService, delivery_note

DEFAULT_LETTER = """Hello $name,

$organization is pleased to offer you the position of $job_title.

Compensation: $salary
Start date: $start_date
Location: $location

This offer is open until $expires_on. Accept or decline it here: $portal

Regards,
$organization hiring team"""


class OfferService:
    def __init__(
        self,
        session: AsyncSession,
        scope: TenantScope,
        settings: Settings,
        actor: UserContext,
    ) -> None:
        self._session = session
        self._scope = scope
        self._actor = actor
        self._repo = TenantScopedRepository(session, scope, Offer)
        self._messages = MessageService(session, scope, build_email_sender(settings), actor)
        self._portal = settings.public_portal_base_url.rstrip("/") + "/portal/dashboard"

    async def _log(self, action: str, offer: Offer) -> None:
        candidate = self._actor.account_type == "candidate"
        await AuditService(self._session, self._scope).log(
            actor_type="candidate" if candidate else "internal",
            actor_id=self._actor.user_id,
            action=f"offer.{action}",
            resource_type="offer",
            resource_id=str(offer.id),
        )

    async def _people(self, application_id: UUID) -> tuple[Application, Candidate, Job]:
        row = (
            await self._session.execute(
                select(Application, Candidate, Job)
                .join(Candidate, Candidate.id == Application.candidate_id)
                .join(Job, Job.id == Application.job_id)
                .where(
                    Application.id == application_id,
                    Application.organization_id == self._scope.organization_id,
                )
                .with_for_update(of=Application)
            )
        ).one_or_none()
        if row is None:
            raise LookupError("Application not found")
        return row

    async def get(self, offer_id: UUID) -> Offer:
        offer = await self._repo.get_by_id(offer_id)
        if offer is None:
            raise LookupError("Offer not found")
        return offer

    async def prepare(
        self,
        *,
        application_id: UUID,
        salary: str,
        start_date: date,
        expires_on: date | None = None,
    ) -> Offer:
        application, candidate, job = await self._people(application_id)
        if application.status != "selected":
            raise ValueError(
                f"An offer is for a selected applicant; this one is {label(application.status)}."
            )
        expires_on = expires_on or local_today() + timedelta(days=7)
        salary = " ".join(salary.split())[:120]
        if not salary:
            raise ValueError("State the salary for the offer.")
        if expires_on <= local_today() or start_date <= local_today():
            raise ValueError("The start date and the offer expiry must be in the future.")

        organization, templates = (
            await self._session.execute(
                select(Organization.name, OrganizationSettings.templates)
                .outerjoin(
                    OrganizationSettings, OrganizationSettings.organization_id == Organization.id
                )
                .where(Organization.id == self._scope.organization_id)
            )
        ).one()
        # safe_substitute: a template cannot reach anything but these values.
        letter = Template((templates or {}).get("offer_letter") or DEFAULT_LETTER)
        offer = (
            await self._session.execute(
                self._repo.scoped_select().where(Offer.application_id == application.id)
            )
        ).scalar_one_or_none()
        if offer is None:
            offer = Offer(application_id=application.id)
            self._repo.add_scoped(offer)
        elif offer.status != "draft":
            raise ValueError(f"This application already has an offer that is {offer.status}.")
        offer.status, offer.salary = "draft", salary
        offer.start_date, offer.expires_on = start_date, expires_on
        offer.letter = letter.safe_substitute(
            name=candidate.full_name,
            organization=organization,
            job_title=job.title,
            salary=salary,
            start_date=f"{start_date:%d %b %Y}",
            expires_on=f"{expires_on:%d %b %Y}",
            location=job.location,
            portal=self._portal,
        )
        await self._session.flush()
        await self._log("prepared", offer)
        return offer

    async def approve_and_send(self, offer_id: UUID) -> tuple[Offer, str]:
        offer = await self.get(offer_id)
        application, _, job = await self._people(offer.application_id)
        if offer.status != "draft" or application.status != "selected":
            raise ValueError("This offer can no longer be sent.")
        if offer.expires_on <= local_today():
            raise ValueError("The offer has expired. Prepare it again.")
        await RecruiterApplicationService(self._session, self._actor).update_status(
            application.id, "offered"
        )
        offer.status, offer.approved_by = "sent", self._actor.user_id
        offer.sent_at = datetime.now(UTC)
        await self._session.flush()
        await self._log("sent", offer)
        message = await self._messages.compose(
            application_id=application.id,
            kind="offer",
            subject=f"Your offer: {job.title}",
            body=offer.letter,
            approved=True,
        )
        sent = await self._messages.send(message.id)
        return offer, delivery_note(sent)

    async def respond(self, offer_id: UUID, accept: bool) -> Offer:
        """The candidate's own answer."""
        offer = await self.get(offer_id)
        portal = CandidatePortalService(self._session, self._actor)
        mine = {a.id: a for a in await portal.list_my_applications()}
        application = mine.get(offer.application_id)
        if application is None or offer.status == "draft":
            raise LookupError("Offer not found")
        if offer.status != "sent" or application.status != "offered":
            raise ValueError("This offer is no longer open.")
        if offer.expires_on < local_today():
            raise ValueError("This offer has expired.")
        if not accept:
            await portal.decline_offer(offer.application_id)
        offer.status = "accepted" if accept else "declined"
        offer.responded_at = datetime.now(UTC)
        await self._session.flush()
        await self._log(offer.status, offer)
        return offer


def current_status(offer: Offer, application_status: str) -> str:
    """What the offer is now, including changes made on the application itself."""
    if application_status in ("revoked", "offer_declined", "withdrawn"):
        return {"offer_declined": "declined"}.get(application_status, application_status)
    if offer.status == "sent" and offer.expires_on < local_today():
        return "expired"
    return offer.status


async def expire_offers(factory: async_sessionmaker[AsyncSession]) -> int:
    async with factory() as session:
        overdue = (
            await session.execute(
                select(Offer).where(Offer.status == "sent", Offer.expires_on < local_today())
            )
        ).scalars().all()
        for offer in overdue:
            offer.status = "expired"
        await session.commit()
        return len(overdue)
