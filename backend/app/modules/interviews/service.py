"""Interview rounds: scheduling, self-scheduling, changes and feedback."""

from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from urllib.parse import urlsplit
from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.clock import aware, from_db, show
from app.core.config import Settings
from app.core.tenancy import Role, TenantScope, UserContext
from app.db.models import (
    Application,
    Candidate,
    Interview,
    Job,
    User,
    UserRole,
)
from app.db.repository import TenantScopedRepository
from app.modules.applications.service import RecruiterApplicationService
from app.modules.applications.status import label
from app.modules.audit.service import AuditService
from app.modules.integrations.calendar import (
    CalendarEvent,
    CalendarGateway,
    add_to_calendar_link,
    build_calendar,
)
from app.modules.integrations.email import build_email_sender
from app.modules.integrations.google_auth import IntegrationError
from app.modules.integrations.meetings import MeetingProvider, build_meetings
from app.modules.messaging.service import MessageService, delivery_note

OPEN = ("proposed", "scheduled")
ALLOWED_APPLICATION_STATUSES = ("shortlisted", "interview_scheduled", "under_evaluation")
RECOMMENDATIONS = ("hire", "another_round", "no_hire")
MAX_SLOTS = 8


@dataclass
class InterviewResult:
    interview: Interview
    notes: list[str] = field(default_factory=list)


def safe_link(url: str | None) -> str | None:
    """Only https links are stored and shown."""
    if not url:
        return None
    url = url.strip()
    parts = urlsplit(url)
    if parts.scheme != "https" or not parts.hostname or len(url) > 500:
        raise ValueError("The meeting link must be an https address.")
    return url


def future(moment: datetime) -> datetime:
    moment = aware(moment).astimezone(UTC)
    if moment <= datetime.now(UTC):
        raise ValueError("The interview time must be in the future.")
    if moment > datetime.now(UTC) + timedelta(days=365):
        raise ValueError("The interview time is more than a year away.")
    return moment


class InterviewService:
    def __init__(
        self,
        session: AsyncSession,
        scope: TenantScope,
        settings: Settings,
        actor: UserContext,
        calendar: CalendarGateway | None = None,
        meetings: MeetingProvider | None = None,
    ) -> None:
        self._session = session
        self._scope = scope
        self._actor = actor
        self._calendar = calendar or build_calendar(settings)
        self._meetings = meetings or build_meetings(settings)
        self._repo = TenantScopedRepository(session, scope, Interview)
        self._messages = MessageService(session, scope, build_email_sender(settings), actor)
        self._portal = settings.public_portal_base_url.rstrip("/")

    async def _log(self, action: str, interview: Interview) -> None:
        candidate = self._actor.account_type == "candidate"
        await AuditService(self._session, self._scope).log(
            actor_type="candidate" if candidate else "internal",
            actor_id=self._actor.user_id,
            action=f"interview.{action}",
            resource_type="interview",
            resource_id=str(interview.id),
        )

    async def interviewers(self) -> list[User]:
        return list(
            (
                await self._session.execute(
                    select(User)
                    .join(UserRole, UserRole.user_id == User.id)
                    .where(
                        User.organization_id == self._scope.organization_id,
                        User.is_active.is_(True),
                        UserRole.role == Role.INTERVIEWER.value,
                    )
                    .order_by(User.full_name)
                )
            ).scalars().unique()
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

    async def get(self, interview_id: UUID) -> Interview:
        interview = await self._repo.get_by_id(interview_id)
        if interview is None:
            raise LookupError("Interview not found")
        return interview

    async def _ensure_free(
        self, interviewer_id: UUID, start: datetime, minutes: int, ignore: UUID | None = None
    ) -> None:
        booked = (
            await self._session.execute(
                self._repo.scoped_select().where(
                    Interview.interviewer_id == interviewer_id,
                    Interview.status == "scheduled",
                    Interview.scheduled_at > start - timedelta(hours=8),
                    Interview.scheduled_at < start + timedelta(hours=8),
                )
            )
        ).scalars()
        for other in booked:
            begins = from_db(other.scheduled_at)
            ends = begins + timedelta(minutes=other.duration_minutes)
            if other.id != ignore and begins < start + timedelta(minutes=minutes) and start < ends:
                raise ValueError(f"The interviewer already has an interview at {show(begins)}.")

    async def _prepare(self, application_id: UUID, interviewer_id: UUID, minutes: int):
        application, candidate, job = await self._people(application_id)
        if application.status not in ALLOWED_APPLICATION_STATUSES:
            raise ValueError(
                f"An interview needs a shortlisted applicant; this one is "
                f"{label(application.status)}."
            )
        interviewer = next((u for u in await self.interviewers() if u.id == interviewer_id), None)
        if interviewer is None:
            raise ValueError("Choose an active interviewer.")
        if not 15 <= minutes <= 240:
            raise ValueError("An interview lasts between 15 and 240 minutes.")
        open_one = (
            await self._session.execute(
                self._repo.scoped_select().where(
                    Interview.application_id == application.id, Interview.status.in_(OPEN)
                )
            )
        ).scalars().first()
        if open_one is not None:
            raise ValueError("There is already an open interview. Reschedule or cancel it.")
        rounds = (
            await self._session.execute(
                select(func.coalesce(func.max(Interview.round_number), 0)).where(
                    Interview.organization_id == self._scope.organization_id,
                    Interview.application_id == application.id,
                    Interview.status != "cancelled",
                )
            )
        ).scalar_one()
        interview = Interview(
            application_id=application.id,
            interviewer_id=interviewer.id,
            round_number=rounds + 1,
            duration_minutes=minutes,
        )
        return interview, application, candidate, job, interviewer

    async def _mark_scheduled(self, application: Application) -> None:
        if application.status != "interview_scheduled":
            await RecruiterApplicationService(self._session, self._actor).update_status(
                application.id, "interview_scheduled"
            )

    async def schedule(
        self,
        *,
        application_id: UUID,
        interviewer_id: UUID,
        start: datetime,
        minutes: int = 45,
        meeting_url: str | None = None,
    ) -> InterviewResult:
        start = future(start)
        meeting_url = safe_link(meeting_url)
        interview, application, candidate, job, interviewer = await self._prepare(
            application_id, interviewer_id, minutes
        )
        await self._ensure_free(interviewer.id, start, minutes)
        interview.status, interview.scheduled_at = "scheduled", start
        interview.meeting_url = meeting_url
        self._repo.add_scoped(interview)
        await self._session.flush()
        await self._mark_scheduled(application)
        await self._log("scheduled", interview)
        notes = await self._connect(interview, job)
        notes += await self._notify(interview, candidate, job, interviewer, "scheduled")
        return InterviewResult(interview, notes)

    async def propose(
        self,
        *,
        application_id: UUID,
        interviewer_id: UUID,
        slots: list[datetime],
        minutes: int = 45,
    ) -> InterviewResult:
        """Email the times on offer. The candidate replies, and the recruiter books one."""
        times = self._offerable(slots)
        interview, application, candidate, job, interviewer = await self._prepare(
            application_id, interviewer_id, minutes
        )
        for time in times:
            await self._ensure_free(interviewer.id, time, minutes)
        interview.status = "proposed"
        interview.offered_slots = [t.isoformat() for t in times]
        self._repo.add_scoped(interview)
        await self._session.flush()
        await self._mark_scheduled(application)
        await self._log("proposed", interview)
        note = await self._mail_offer(interview, candidate, job, times)
        return InterviewResult(interview, [note])

    async def offer_again(
        self, interview_id: UUID, slots: list[datetime], minutes: int
    ) -> InterviewResult:
        """Replaces the times of an offer that has not been booked yet."""
        times = self._offerable(slots)
        interview = await self.get(interview_id)
        if interview.status != "proposed":
            raise ValueError("New times can be offered only before an interview is booked.")
        if not 15 <= minutes <= 240:
            raise ValueError("An interview lasts between 15 and 240 minutes.")
        _, candidate, job = await self._people(interview.application_id)
        for time in times:
            await self._ensure_free(interview.interviewer_id, time, minutes)
        interview.offered_slots = [t.isoformat() for t in times]
        interview.duration_minutes = minutes
        await self._session.flush()
        await self._log("proposed", interview)
        note = await self._mail_offer(interview, candidate, job, times)
        return InterviewResult(interview, [note])

    @staticmethod
    def _offerable(slots: list[datetime]) -> list[datetime]:
        if not 1 <= len(slots) <= MAX_SLOTS:
            raise ValueError(f"Offer between 1 and {MAX_SLOTS} times.")
        return sorted({future(slot) for slot in slots})

    async def _mail_offer(
        self, interview: Interview, candidate: Candidate, job: Job, times: list[datetime]
    ) -> str:
        listed = "\n".join(f"- {show(t)}" for t in times)
        return await self._mail(
            interview,
            f"Choose your interview time: {job.title}",
            f"Hello {candidate.full_name},\n\nPlease choose a time for your {job.title} "
            f"interview ({interview.duration_minutes} minutes):\n{listed}\n\n"
            "Please reply to this email with the time that suits you.",
        )

    async def _interviewer_of(self, interview: Interview) -> User:
        return (
            await self._session.execute(
                select(User).where(
                    User.id == interview.interviewer_id,
                    User.organization_id == self._scope.organization_id,
                )
            )
        ).scalar_one()

    async def reschedule(self, interview_id: UUID, start: datetime) -> InterviewResult:
        start = future(start)
        interview = await self.get(interview_id)
        if interview.status not in OPEN:
            raise ValueError("Only an open interview can be rescheduled.")
        _, candidate, job = await self._people(interview.application_id)
        await self._ensure_free(
            interview.interviewer_id, start, interview.duration_minutes, ignore=interview.id
        )
        # Booking one of the offered times is a first booking, not a change.
        change = "scheduled" if interview.status == "proposed" else "rescheduled"
        notes = await self._drop_meeting(interview)
        interview.status, interview.scheduled_at, interview.offered_slots = "scheduled", start, []
        await self._session.flush()
        await self._log(change, interview)
        notes += await self._connect(interview, job)
        interviewer = await self._interviewer_of(interview)
        notes += await self._notify(interview, candidate, job, interviewer, change)
        return InterviewResult(interview, notes)

    async def cancel(self, interview_id: UUID) -> InterviewResult:
        interview = await self.get(interview_id)
        if interview.status not in OPEN:
            raise ValueError("Only an open interview can be cancelled.")
        _, candidate, job = await self._people(interview.application_id)
        was_scheduled = interview.status == "scheduled"
        interview.status = "cancelled"
        await self._session.flush()
        await self._log("cancelled", interview)
        notes = await self._drop_meeting(interview)
        if interview.calendar_event_id:
            try:
                await self._calendar.remove(interview.calendar_event_id)
            except IntegrationError as exc:
                notes.append(str(exc))
        if was_scheduled:
            interviewer = await self._interviewer_of(interview)
            notes += await self._notify(interview, candidate, job, interviewer, "cancelled")
        return InterviewResult(interview, notes)

    async def _drop_meeting(self, interview: Interview) -> list[str]:
        """Removes a meeting the provider created; a link typed by a person is kept."""
        if not interview.meeting_id:
            return []
        try:
            await self._meetings.delete(interview.meeting_id)
        except IntegrationError as exc:
            return [str(exc)]
        interview.meeting_id = interview.meeting_url = None
        return []

    def _event(self, interview: Interview, job: Job) -> CalendarEvent:
        return CalendarEvent(
            title=f"{job.title} interview, round {interview.round_number}",
            start=from_db(interview.scheduled_at),
            minutes=interview.duration_minutes,
            location=interview.meeting_url or "",
        )

    async def _connect(self, interview: Interview, job: Job) -> list[str]:
        """Meeting and calendar entry. A provider failure never loses the booking."""
        notes: list[str] = []
        try:
            if not interview.meeting_url:
                meeting = await self._meetings.create(
                    f"{job.title} interview",
                    from_db(interview.scheduled_at),
                    interview.duration_minutes,
                )
                if meeting:
                    interview.meeting_id, interview.meeting_url = meeting.meeting_id, safe_link(
                        meeting.join_url
                    )
        except (IntegrationError, ValueError) as exc:
            notes.append(str(exc))
        try:
            interview.calendar_event_id = await self._calendar.save(
                self._event(interview, job), interview.calendar_event_id
            )
        except IntegrationError as exc:
            notes.append(str(exc))
        if not interview.meeting_url:
            notes.append("No meeting link yet: connect Zoom or give a link.")
        await self._session.flush()
        return notes

    async def _mail(
        self,
        interview: Interview,
        subject: str,
        body: str,
        recipient: str | None = None,
        calendar_link: str | None = None,
    ) -> str:
        message = await self._messages.compose(
            application_id=interview.application_id,
            kind="interview_invite",
            subject=subject,
            body=body,
            recipient=recipient,
            calendar_link=calendar_link,
            approved=True,  # the recruiter confirmed the booking
        )
        who = "Interviewer" if recipient else "Candidate"
        try:
            sent = await self._messages.send(message.id)
        except ValueError as exc:
            return f"{who} email not sent: {exc}"
        return f"{who} email {delivery_note(sent)}."

    async def _notify(
        self,
        interview: Interview,
        candidate: Candidate,
        job: Job,
        interviewer: User,
        change: str,
    ) -> list[str]:
        when = show(interview.scheduled_at)
        cancelled = change == "cancelled"
        calendar = None
        if not cancelled:
            calendar = add_to_calendar_link(
                self._event(interview, job),
                f"Join: {interview.meeting_url}" if interview.meeting_url else "",
            )
        link = "" if cancelled else f"\nJoin: {interview.meeting_url or 'link to follow'}"
        subject = f"Interview {change}: {job.title}, round {interview.round_number}"
        return [
            await self._mail(
                interview,
                subject,
                f"Hello {candidate.full_name},\n\nYour {job.title} interview is {change}: "
                f"{when}.{link}",
                calendar_link=calendar,
            ),
            await self._mail(
                interview,
                subject,
                f"Hello {interviewer.full_name},\n\nThe interview with {candidate.full_name} "
                f"is {change}: {when}.{link}\nDetails: {self._portal}/interviewer",
                recipient=interviewer.email,
                calendar_link=calendar,
            ),
        ]

    async def feedback(
        self,
        interview_id: UUID,
        *,
        rating: int,
        recommendation: str,
        notes: str,
        summary: str | None,
    ) -> Interview:
        """Only the assigned interviewer records feedback."""
        interview = await self.get(interview_id)
        if interview.interviewer_id != self._actor.user_id:
            raise LookupError("Interview not found")
        if interview.status not in ("scheduled", "completed"):
            raise ValueError("Feedback is for a scheduled interview.")
        if not 1 <= rating <= 5 or recommendation not in RECOMMENDATIONS:
            raise ValueError("Give a rating from 1 to 5 and a recommendation.")
        interview.status = "completed"
        interview.feedback_rating = rating
        interview.feedback_recommendation = recommendation
        interview.feedback_notes = notes.strip()[:4000]
        interview.feedback_summary = summary
        interview.feedback_at = datetime.now(UTC)
        application = (await self._people(interview.application_id))[0]
        if application.status == "interview_scheduled":
            old, application.status = application.status, "under_evaluation"
            await AuditService(self._session, self._scope).log(
                actor_type="internal",
                actor_id=self._actor.user_id,
                action="application.status_updated",
                resource_type="application",
                resource_id=str(application.id),
                metadata={"from": old, "to": application.status},
            )
        await self._session.flush()
        await self._log("feedback", interview)
        return interview
