"""Interview kits, notes to remember, web research and reusable hiring content."""

import hashlib
import json
import re
from datetime import UTC, datetime, timedelta
from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.agent_client import AgentClient
from app.core.clock import local_today
from app.core.interfaces import CacheProvider
from app.core.tenancy import UserContext
from app.db.models import (
    AuditLog,
    Candidate,
    InterviewKit,
    Job,
    OrganizationSettings,
    RecruiterNote,
)
from app.db.repository import TenantScopedRepository
from app.modules.audit.service import AuditService

_CONTACT = re.compile(r"\S+@\S+\.\w+|(?<![\w.])\+?\d[\d\s().-]{8,}\d")
MAX_NOTES = 50
RESEARCH_CACHE_SECONDS = 24 * 60 * 60


class HiringService:
    def __init__(
        self,
        session: AsyncSession,
        actor: UserContext,
        agent: AgentClient,
        cache: CacheProvider | None = None,
        research_limit: int = 25,
    ) -> None:
        self._cache = cache
        self._research_limit = research_limit
        self._session = session
        self._actor = actor
        self._scope = actor.tenant_scope
        self._agent = agent

    async def _log(self, action: str, resource_type: str, resource_id: str) -> None:
        await AuditService(self._session, self._scope).log(
            actor_type="internal",
            actor_id=self._actor.user_id,
            action=action,
            resource_type=resource_type,
            resource_id=resource_id,
        )

    async def interview_kit(self, job_id: UUID, *, rebuild: bool = False) -> InterviewKit:
        repo = TenantScopedRepository(self._session, self._scope, InterviewKit)
        job = await TenantScopedRepository(self._session, self._scope, Job).get_by_id(job_id)
        if job is None:
            raise LookupError("Job not found")
        kit = (
            await self._session.execute(repo.scoped_select().where(InterviewKit.job_id == job_id))
        ).scalar_one_or_none()
        if kit is not None and not rebuild:
            return kit
        content = await self._agent.interview_kit(
            job_title=job.title, requirements=job.requirements or {}
        )
        if kit is None:
            kit = InterviewKit(job_id=job_id, model="configured")
            repo.add_scoped(kit)
        kit.content = content
        await self._session.flush()
        await self._log("interview_kit.generated", "job", str(job_id))
        return kit

    async def remember(self, text: str) -> RecruiterNote:
        text = " ".join(text.split())[:500]
        if len(text) < 3:
            raise ValueError("Say what to remember.")
        note = RecruiterNote(text=text, created_by=self._actor.user_id)
        TenantScopedRepository(self._session, self._scope, RecruiterNote).add_scoped(note)
        await self._session.flush()
        await self._log("note.saved", "recruiter_note", str(note.id))
        return note

    async def notes(self) -> list[str]:
        repo = TenantScopedRepository(self._session, self._scope, RecruiterNote)
        rows = await self._session.execute(
            repo.scoped_select().order_by(RecruiterNote.created_at.desc()).limit(MAX_NOTES)
        )
        return [note.text for note in rows.scalars()]

    async def research(self, query: str) -> dict:
        """Web research. No candidate name or contact detail leaves in the query."""
        query = _CONTACT.sub("", " ".join(query.split()))[:300]
        names = (
            await self._session.execute(
                select(Candidate.full_name).where(
                    Candidate.organization_id == self._scope.organization_id
                )
            )
        ).scalars()
        lowered = query.lower()
        if any(name and name.lower() in lowered for name in names):
            raise ValueError("I do not search the web for candidates. Ask about a role or skill.")
        if len(query) < 3:
            raise ValueError("Say what to research.")
        key = f"research:{hashlib.sha256(query.lower().encode()).hexdigest()}"
        organization_id = self._scope.organization_id
        if self._cache:
            saved = await self._cache.get(organization_id=organization_id, key=key)
            if saved:
                return json.loads(saved)
        if await self._searches_today() >= self._research_limit:
            raise ValueError("Today's web research limit is used up. Try again tomorrow.")
        result = await self._agent.research(query=query)
        result["checked_on"] = local_today().isoformat()
        await self._log("research.web", "organization", str(organization_id))
        if self._cache and result.get("sources"):
            await self._cache.set(
                organization_id=organization_id,
                key=key,
                value=json.dumps(result),
                ttl_seconds=RESEARCH_CACHE_SECONDS,
            )
        return result

    async def _searches_today(self) -> int:
        since = datetime.now(UTC) - timedelta(days=1)
        return (
            await self._session.execute(
                select(func.count(AuditLog.id)).where(
                    AuditLog.organization_id == self._scope.organization_id,
                    AuditLog.action == "research.web",
                    AuditLog.created_at > since,
                )
            )
        ).scalar_one()


async def organization_templates(session: AsyncSession, organization_id: UUID) -> dict:
    row = (
        await session.execute(
            select(OrganizationSettings.templates).where(
                OrganizationSettings.organization_id == organization_id
            )
        )
    ).scalar_one_or_none()
    return dict(row or {})


async def save_organization_templates(
    session: AsyncSession, actor: UserContext, changes: dict
) -> dict:
    """Reusable offer letter, evaluation criteria and approved candidate answers."""
    settings = await session.get(OrganizationSettings, actor.organization_id)
    if settings is None:
        raise LookupError("Organization settings not found")
    settings.templates = {**(settings.templates or {}), **changes}
    await session.flush()
    await AuditService(session, actor.tenant_scope).log(
        actor_type="internal",
        actor_id=actor.user_id,
        action="templates.updated",
        resource_type="organization",
        resource_id=str(actor.organization_id),
    )
    return dict(settings.templates)
