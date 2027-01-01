"""Outbound messages: written, approved by a person, sent at most once."""

from datetime import UTC, datetime, timedelta
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.tenancy import TenantScope, UserContext
from app.db.models import Application, Candidate, CommunicationDraft, Organization
from app.db.repository import TenantScopedRepository
from app.modules.audit.service import AuditService
from app.modules.integrations.email import (
    BouncedError,
    DeliveryError,
    EmailSender,
    OutgoingEmail,
)
from app.modules.messaging.unsubscribe import UnsubscribeLinks

MAX_ATTEMPTS = 3
# Candidates can turn these off. Interview and offer messages are still sent.
OPTIONAL_KINDS = frozenset({"update", "follow_up"})
SENDABLE = frozenset({"approved", "failed"})


class MessageService:
    def __init__(
        self,
        session: AsyncSession,
        scope: TenantScope,
        sender: EmailSender,
        actor: UserContext | None = None,
        unsubscribe: UnsubscribeLinks | None = None,
    ) -> None:
        self._session = session
        self._scope = scope
        self._sender = sender
        self._unsubscribe = unsubscribe
        self._actor = actor
        # Only staff can be recorded as author or approver of a message.
        self._staff_id = actor.user_id if actor and actor.account_type != "candidate" else None
        self._repo = TenantScopedRepository(session, scope, CommunicationDraft)
        self._audit = AuditService(session, scope)

    async def _log(self, action: str, message: CommunicationDraft) -> None:
        actor_type = "system"
        if self._actor:
            actor_type = "internal" if self._staff_id else "candidate"
        await self._audit.log(
            actor_type=actor_type,
            actor_id=self._actor.user_id if self._actor else None,
            action=f"communication.{action}",
            resource_type="communication_draft",
            resource_id=str(message.id),
            metadata={"kind": message.kind},
        )

    async def compose(
        self,
        *,
        application_id: UUID,
        kind: str,
        subject: str,
        body: str,
        recipient: str | None = None,
        calendar_link: str | None = None,
        approved: bool = False,
        model: str = "template",
    ) -> CommunicationDraft:
        message = CommunicationDraft(
            application_id=application_id,
            kind=kind,
            subject=" ".join(subject.split())[:200],
            body=body.strip()[:8000],
            recipient=recipient,
            calendar_invite=calendar_link,  # the column holds the "add to calendar" link
            status="approved" if approved else "draft",
            model=model,
            prompt_version="v3",
            created_by=self._staff_id,
        )
        if approved:
            message.approved_by, message.approved_at = self._staff_id, datetime.now(UTC)
        self._repo.add_scoped(message)
        await self._session.flush()
        await self._log("drafted", message)
        return message

    async def get(self, message_id: UUID, *, lock: bool = False) -> CommunicationDraft:
        query = self._repo.scoped_select().where(CommunicationDraft.id == message_id)
        message = (
            await self._session.execute(query.with_for_update() if lock else query)
        ).scalar_one_or_none()
        if message is None:
            raise LookupError("Message not found")
        return message

    async def approve(self, message_id: UUID) -> CommunicationDraft:
        message = await self.get(message_id, lock=True)
        if message.status != "draft":
            raise ValueError("Only a draft can be approved.")
        message.status = "approved"
        message.approved_by = self._staff_id
        message.approved_at = datetime.now(UTC)
        await self._session.flush()
        await self._log("approved", message)
        return message

    async def _recipient(self, message: CommunicationDraft) -> Candidate:
        candidate = (
            await self._session.execute(
                select(Candidate)
                .join(Application, Application.candidate_id == Candidate.id)
                .where(
                    Application.id == message.application_id,
                    Candidate.organization_id == self._scope.organization_id,
                )
            )
        ).scalar_one()
        return candidate

    async def address_of(self, message: CommunicationDraft) -> str:
        """Where this message will go. Previews must use this, so they match the sending."""
        return message.recipient or (await self._recipient(message)).email

    def _outgoing(self, message: CommunicationDraft, candidate: Candidate) -> OutgoingEmail:
        body, link = message.body, None
        optional = message.kind in OPTIONAL_KINDS and not message.recipient
        if optional and self._unsubscribe:
            link = self._unsubscribe(self._scope.organization_id, candidate.id)
            body = f"{body}\n\nStop optional updates: {link}"
        return OutgoingEmail(
            message.recipient or candidate.email,
            message.subject,
            body,
            message.calendar_invite,
            link,
        )

    async def send(self, message_id: UUID) -> CommunicationDraft:
        """Sends an approved message. A message already sent is never sent again."""
        message = await self.get(message_id, lock=True)
        if message.status not in SENDABLE or message.approved_at is None:
            raise ValueError(f"A message that is {message.status} cannot be sent.")
        candidate = await self._recipient(message)
        opted_out = candidate.email_opt_out and not message.recipient
        if opted_out and message.kind in OPTIONAL_KINDS:
            raise ValueError("This candidate has turned optional emails off.")
        # Interview notices follow a confirmed change, so the same words can be right again,
        # for example when a cancelled time is booked a second time.
        duplicate = None if message.kind == "interview_invite" else (
            await self._session.execute(
                self._repo.scoped_select()
                .where(
                    CommunicationDraft.id != message.id,
                    CommunicationDraft.application_id == message.application_id,
                    CommunicationDraft.subject == message.subject,
                    CommunicationDraft.body == message.body,
                    CommunicationDraft.status.in_(("sending", "sent", "recorded")),
                    CommunicationDraft.created_at > datetime.now(UTC) - timedelta(days=1),
                )
                .limit(1)
            )
        ).scalar_one_or_none()
        if duplicate is not None and duplicate.recipient == message.recipient:
            raise ValueError("The same message was already sent in the last day.")

        outgoing = self._outgoing(message, candidate)
        # Committed before sending, so a second request cannot send it too.
        message.status, message.attempts = "sending", message.attempts + 1
        await self._session.commit()
        try:
            await self._sender.send(outgoing)
        except BouncedError as exc:
            message.status, message.last_error = "bounced", str(exc)[:300]
        except DeliveryError as exc:
            message.status, message.last_error = "failed", str(exc)[:300]
        else:
            # "recorded": no mail account is connected, so nothing was delivered.
            message.status = "sent" if self._sender.delivers else "recorded"
            message.sent_at, message.last_error = datetime.now(UTC), None
        await self._log(message.status, message)
        await self._session.commit()
        return message


def delivery_note(message: CommunicationDraft) -> str:
    if message.status == "sent":
        return "sent"
    if message.status == "recorded":
        return "recorded but NOT delivered (no mail account is connected)"
    return f"not sent: {message.last_error or message.status}"


async def retry_failed(
    factory: async_sessionmaker[AsyncSession],
    sender: EmailSender,
    unsubscribe: UnsubscribeLinks | None = None,
) -> int:
    """Try failed messages again, up to the attempt limit."""
    async with factory() as session:
        pending = (
            await session.execute(
                select(CommunicationDraft.id, Organization.id, Organization.slug)
                .join(Organization, Organization.id == CommunicationDraft.organization_id)
                .where(
                    CommunicationDraft.status == "failed",
                    CommunicationDraft.attempts < MAX_ATTEMPTS,
                )
            )
        ).all()
    delivered = 0
    for message_id, org_id, slug in pending:
        async with factory() as session:
            scope = TenantScope(org_id, slug)
            service = MessageService(session, scope, sender, unsubscribe=unsubscribe)
            try:
                delivered += (await service.send(message_id)).status == "sent"
            except (LookupError, ValueError):
                await session.rollback()
    return delivered
