"""The organization's candidate database: search, duplicates and privacy."""

import logging
import re
import secrets
from collections import defaultdict
from datetime import UTC, datetime, timedelta
from uuid import UUID

from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.interfaces import StorageProvider
from app.core.tenancy import TenantScope, UserContext
from app.db.models import (
    Application,
    AssistantMessage,
    Candidate,
    CandidateAccount,
    CommunicationDraft,
    Document,
    Job,
    MatchAssessment,
    Organization,
)
from app.db.repository import TenantScopedRepository
from app.modules.applications.status import is_final
from app.modules.audit.service import AuditService
from app.modules.talent.schemas import (
    CandidateApplicationSummary,
    CandidateListResponse,
    CandidateRecord,
    DuplicateHint,
)

logger = logging.getLogger("hireflow.talent")

REMOVED_NAME = "Removed candidate"
INACTIVE_DAYS = 365


def _aware(value: datetime) -> datetime:
    return value if value.tzinfo else value.replace(tzinfo=UTC)


def is_removed(candidate: Candidate) -> bool:
    return candidate.full_name == REMOVED_NAME and candidate.email.startswith("removed-")


class TalentService:
    def __init__(
        self, session: AsyncSession, actor: UserContext | None, scope: TenantScope | None = None
    ) -> None:
        """Pass a scope instead of an actor for work the system does on its own."""
        self._session = session
        self._actor = actor
        self._scope = scope or actor.tenant_scope
        self._org = self._scope.organization_id
        self._audit = AuditService(session, self._scope)

    async def _all(self, model, *where):
        stmt = TenantScopedRepository(self._session, self._scope, model).scoped_select()
        return (await self._session.execute(stmt.where(*where))).scalars().all()

    async def _record(self, action: str, resource_type: str, resource_id: str, **metadata):
        await self._audit.log(
            actor_type="internal" if self._actor else "system",
            actor_id=self._actor.user_id if self._actor else None,
            action=action,
            resource_type=resource_type,
            resource_id=resource_id,
            metadata=metadata or None,
        )

    async def _documents(self) -> dict[UUID, Document]:
        return {d.candidate_id: d for d in await self._all(Document)}

    @staticmethod
    def duplicates(
        candidates: list[Candidate], documents: dict[UUID, Document]
    ) -> dict[UUID, list[DuplicateHint]]:
        """Possible duplicates for a person to check. Nothing is merged automatically."""
        groups: dict[tuple[str, str], list[Candidate]] = defaultdict(list)
        for candidate in candidates:
            digits = re.sub(r"\D", "", candidate.phone or "")
            if len(digits) >= 10:
                groups[("Same phone number", digits[-10:])].append(candidate)
            document = documents.get(candidate.id)
            # Compared as text: two exports of one resume differ as files.
            text = " ".join((document.extracted_text or "").lower().split()) if document else ""
            if text:
                groups[("Identical resume text", text)].append(candidate)
        hints: dict[UUID, list[DuplicateHint]] = defaultdict(list)
        for (reason, _), members in groups.items():
            for member in members:
                hints[member.id].extend(
                    DuplicateHint(candidate_id=o.id, name=o.full_name, reason=reason)
                    for o in members
                    if o.id != member.id
                )
        return hints

    async def list_candidates(self, query: str = "") -> CandidateListResponse:
        candidates = [c for c in await self._all(Candidate) if not is_removed(c)]
        documents = await self._documents()
        duplicates = self.duplicates(candidates, documents)
        rows = (
            await self._session.execute(
                select(Application, Job.title)
                .join(Job, Job.id == Application.job_id)
                .where(Application.organization_id == self._org)
                .order_by(Application.applied_at.desc())
            )
        ).all()
        applications: dict[UUID, list[CandidateApplicationSummary]] = defaultdict(list)
        for app, title in rows:
            applications[app.candidate_id].append(
                CandidateApplicationSummary(
                    application_id=app.id, job_id=app.job_id, job_title=title, status=app.status
                )
            )

        words = query.lower().split()
        results = []
        for candidate in sorted(candidates, key=lambda c: c.created_at, reverse=True):
            profile = candidate.parsed_profile or {}
            skills = [str(s) for s in profile.get("skills") or []]
            haystack = " ".join(
                [candidate.full_name, candidate.email, candidate.location or "", *skills]
                + [a.job_title for a in applications[candidate.id]]
            ).lower()
            if not all(word in haystack for word in words):
                continue
            results.append(
                CandidateRecord(
                    id=candidate.id,
                    name=candidate.full_name,
                    email=candidate.email,
                    phone=candidate.phone,
                    location=candidate.location,
                    skills=skills[:15],
                    years_of_experience=profile.get("years_of_experience"),
                    applications=applications[candidate.id],
                    duplicates=duplicates.get(candidate.id, []),
                )
            )
        return CandidateListResponse(total=len(results), candidates=results[:200])

    async def _candidate(self, candidate_id: UUID) -> Candidate:
        candidate = await TenantScopedRepository(
            self._session, self._scope, Candidate
        ).get_by_id(candidate_id)
        if candidate is None or is_removed(candidate):
            raise LookupError("Candidate not found")
        return candidate

    async def erase(self, candidate_id: UUID, storage: StorageProvider, reason: str) -> None:
        """Irreversibly remove a candidate's personal data, keeping anonymous records."""
        candidate = await self._candidate(candidate_id)
        applications = await self._all(Application, Application.candidate_id == candidate.id)
        if any(a.status == "hired" for a in applications):
            raise ValueError("A hired candidate's record must be kept and cannot be erased.")
        documents = await self._all(Document, Document.candidate_id == candidate.id)
        keys = [d.storage_key for d in documents]
        names = {candidate.full_name} | {
            (a.applicant_snapshot or {}).get("full_name") for a in applications
        }
        app_ids = [a.id for a in applications]
        for model in (MatchAssessment, CommunicationDraft):
            await self._session.execute(
                delete(model).where(
                    model.organization_id == self._org, model.application_id.in_(app_ids)
                )
            )
        for application in applications:
            application.applicant_snapshot = {}
            application.cover_note = None
            application.resume_document_id = None
            if not is_final(application.status):
                application.status = "withdrawn"
        await self._session.flush()
        for document in documents:
            await self._session.delete(document)
        for message in await self._all(AssistantMessage):
            if message.metadata_json.get("applicant_data") and any(
                n and n.lower() in message.content.lower() for n in names
            ):
                message.content = "[Removed: contained a candidate's personal data]"
                message.metadata_json = {"applicant_data": True}

        placeholder = f"removed-{candidate.id.hex}@removed.example.com"
        if candidate.account_id:
            account = await TenantScopedRepository(
                self._session, self._scope, CandidateAccount
            ).get_by_id(candidate.account_id)
            if account is not None:
                account.email = placeholder
                account.full_name = REMOVED_NAME
                account.phone = account.location = account.linkedin_url = account.summary = None
                account.password_hash = "!" + secrets.token_hex(16)  # cannot be signed into
                account.is_active = False
        candidate.email = placeholder
        candidate.full_name = REMOVED_NAME
        candidate.phone = candidate.location = None
        candidate.parsed_profile = {}
        await self._session.flush()
        await self._record("privacy.candidate_erased", "candidate", str(candidate.id), why=reason)
        for key in keys:
            try:
                await storage.delete_object(organization_id=self._org, storage_key=key)
            except OSError:
                logger.exception("Could not delete a stored resume during erasure")

    async def inactive_candidate_ids(self) -> list[UUID]:
        """People with nothing in progress, not hired, and no activity for a year."""
        cutoff = datetime.now(UTC) - timedelta(days=INACTIVE_DAYS)
        documents = await self._documents()
        applications: dict[UUID, list[Application]] = defaultdict(list)
        for app in await self._all(Application):
            applications[app.candidate_id].append(app)

        inactive = []
        for candidate in await self._all(Candidate):
            apps = applications[candidate.id]
            if is_removed(candidate):
                continue
            if any(not is_final(a.status) or a.status == "hired" for a in apps):
                continue
            document = documents.get(candidate.id)
            moments = [candidate.created_at, *(a.updated_at for a in apps)]
            if document is not None:
                moments.append(document.updated_at)
            if max(_aware(m) for m in moments) < cutoff:
                inactive.append(candidate.id)
        return inactive


async def erase_inactive_candidates(
    factory: async_sessionmaker[AsyncSession], storage: StorageProvider
) -> int:
    """Erase every inactive candidate. Each one is committed separately."""
    async with factory() as session:
        organizations = (await session.execute(select(Organization))).scalars().all()
        scopes = [TenantScope(o.id, o.slug) for o in organizations]
    erased = 0
    for scope in scopes:
        async with factory() as session:
            ids = await TalentService(session, None, scope).inactive_candidate_ids()
        for candidate_id in ids:
            try:
                async with factory() as session:
                    service = TalentService(session, None, scope)
                    await service.erase(candidate_id, storage, reason="inactive")
                    await session.commit()
                erased += 1
            except Exception:
                logger.exception("Could not erase an inactive candidate")
    return erased
