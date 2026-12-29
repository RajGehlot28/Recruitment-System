import re
from datetime import UTC, datetime
from uuid import UUID

from pydantic import BaseModel
from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.agent_client import AgentClient
from app.core.tenancy import TenantScope, UserContext
from app.db.models import Application, Job, JobDescription
from app.db.repository import TenantScopedRepository
from app.modules.audit.service import AuditService
from app.modules.jobs.schemas import (
    JobCreateRequest,
    JobDescriptionResponse,
    JobDetailResponse,
    JobSummaryResponse,
    JobUpdateRequest,
    PublicJobResponse,
    RequirementsPayload,
)


def _contains(value: str) -> str:
    """LIKE pattern that treats user input as literal text."""
    literal = value.strip().replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    return f"%{literal}%"


class GeneratedJDOutput(BaseModel):
    title: str
    content_markdown: str


class JobService:
    """Manages jobs, requirements, and single latest JD + human approval."""

    def __init__(self, session: AsyncSession, scope: TenantScope) -> None:
        self._session = session
        self._scope = scope
        self._job_repo = TenantScopedRepository(session, scope, Job)
        self._jd_repo = TenantScopedRepository(session, scope, JobDescription)
        self._audit = AuditService(session, scope)

    async def create_job(
        self, actor: UserContext, body: JobCreateRequest
    ) -> JobDetailResponse:
        job = Job(
            title=body.title.strip(),
            department=body.department.strip(),
            location=body.location.strip(),
            employment_type=body.employment_type.strip(),
            status="draft",
            created_by=actor.user_id,
            requirements=(
                body.initial_requirements.model_dump() if body.initial_requirements else {}
            ),
        )
        self._job_repo.add_scoped(job)
        await self._session.flush()

        await self._audit.log(
            actor_type="internal",
            actor_id=actor.user_id,
            action="job.create",
            resource_type="job",
            resource_id=str(job.id),
            metadata={"title": job.title},
        )
        return await self.get_job_detail(job.id)

    async def list_jobs(
        self, *, status_filter: str | None = None
    ) -> list[JobSummaryResponse]:
        app_counts_sq = (
            select(
                Application.job_id.label("job_id"),
                func.count(Application.id).label("app_count"),
            )
            .where(Application.organization_id == self._scope.organization_id)
            .group_by(Application.job_id)
            .subquery()
        )
        stmt = (
            select(
                Job,
                JobDescription.approval_status,
                func.coalesce(app_counts_sq.c.app_count, 0),
            )
            .outerjoin(
                JobDescription,
                (JobDescription.job_id == Job.id)
                & (JobDescription.organization_id == self._scope.organization_id),
            )
            .outerjoin(app_counts_sq, app_counts_sq.c.job_id == Job.id)
            .where(Job.organization_id == self._scope.organization_id)
            .order_by(Job.created_at.desc())
        )
        if status_filter:
            stmt = stmt.where(Job.status == status_filter)

        rows = (await self._session.execute(stmt)).all()
        return [
            JobSummaryResponse(
                id=job.id,
                organization_id=job.organization_id,
                title=job.title,
                department=job.department,
                location=job.location,
                employment_type=job.employment_type,
                status=job.status,
                published_at=job.published_at,
                created_at=job.created_at,
                latest_jd_status=jd_status,
                applications_count=int(app_count or 0),
            )
            for job, jd_status, app_count in rows
        ]

    async def get_job_detail(self, job_id: UUID) -> JobDetailResponse:
        app_count_sq = (
            select(func.count(Application.id))
            .where(
                Application.organization_id == self._scope.organization_id,
                Application.job_id == Job.id,
            )
            .correlate(Job)
            .scalar_subquery()
        )
        row = (
            await self._session.execute(
                select(Job, JobDescription, app_count_sq)
                .outerjoin(
                    JobDescription,
                    (JobDescription.job_id == Job.id)
                    & (JobDescription.organization_id == self._scope.organization_id),
                )
                .where(
                    Job.organization_id == self._scope.organization_id,
                    Job.id == job_id,
                )
            )
        ).one_or_none()
        if row is None:
            raise LookupError("Job not found")
        job, jd, app_count = row

        return JobDetailResponse(
            id=job.id,
            organization_id=job.organization_id,
            title=job.title,
            department=job.department,
            location=job.location,
            employment_type=job.employment_type,
            status=job.status,
            published_at=job.published_at,
            created_at=job.created_at,
            requirements=job.requirements or {},
            job_description=(
                JobDescriptionResponse(
                    id=jd.id,
                    job_id=jd.job_id,
                    title=jd.title,
                    content_markdown=jd.content_markdown,
                    approval_status=jd.approval_status,
                    approved_by=jd.approved_by,
                    approved_at=jd.approved_at,
                    updated_at=jd.updated_at,
                )
                if jd
                else None
            ),
            applications_count=int(app_count or 0),
        )

    async def update_job(
        self, actor: UserContext, job_id: UUID, body: JobUpdateRequest
    ) -> JobDetailResponse:
        job = await self._job_repo.get_by_id(job_id)
        if job is None:
            raise LookupError("Job not found")

        if body.title is not None:
            job.title = body.title.strip()
        if body.department is not None:
            job.department = body.department.strip()
        if body.location is not None:
            job.location = body.location.strip()
        if body.employment_type is not None:
            job.employment_type = body.employment_type.strip()
        if body.requirements is not None:
            job.requirements = body.requirements.model_dump()
        if body.status is not None:
            if body.status == "published":
                raise ValueError("Publishing requires explicit JD approval via approve-publish")
            if body.status not in {"draft", "pending_approval", "paused", "closed"}:
                raise ValueError("Invalid job status")
            job.status = body.status

        await self._session.flush()
        await self._audit.log(
            actor_type="internal",
            actor_id=actor.user_id,
            action="job.update",
            resource_type="job",
            resource_id=str(job.id),
        )
        return await self.get_job_detail(job.id)

    async def update_requirements(
        self,
        *,
        actor: UserContext,
        job_id: UUID,
        requirements: RequirementsPayload,
    ) -> None:
        job = await self._job_repo.get_by_id(job_id)
        if job is None:
            raise LookupError("Job not found")
        job.requirements = requirements.model_dump()
        await self._session.flush()
        await self._audit.log(
            actor_type="internal",
            actor_id=actor.user_id,
            action="job.requirements_updated",
            resource_type="job",
            resource_id=str(job.id),
        )

    async def upsert_latest_jd(
        self,
        *,
        actor: UserContext,
        job_id: UUID,
        title: str,
        content_markdown: str,
    ) -> JobDescriptionResponse:
        """
        Stores ONLY the latest Job Description per job.
        Replaces content in place and resets approval_status to draft so human approval
        is always enforced before publishing.
        """
        job = await self._job_repo.get_by_id(job_id)
        if job is None:
            raise LookupError("Job not found")

        jd = (
            await self._session.execute(
                self._jd_repo.scoped_select().where(JobDescription.job_id == job.id)
            )
        ).scalar_one_or_none()

        if jd is None:
            jd = JobDescription(
                job_id=job.id,
                title=title.strip(),
                content_markdown=content_markdown.strip(),
                approval_status="draft",
            )
            self._jd_repo.add_scoped(jd)
        else:
            jd.title = title.strip()
            jd.content_markdown = content_markdown.strip()
            jd.approval_status = "draft"
            jd.approved_by = None
            jd.approved_at = None

        # Changed text needs a fresh human approval, so a live job is taken offline
        # until it is approved again. This keeps the HR status truthful.
        if job.status in ("draft", "published"):
            job.status = "pending_approval"

        await self._session.flush()
        await self._audit.log(
            actor_type="internal",
            actor_id=actor.user_id,
            action="job.jd_upserted",
            resource_type="job_description",
            resource_id=str(jd.id),
            metadata={"job_id": str(job.id)},
        )
        return JobDescriptionResponse(
            id=jd.id,
            job_id=jd.job_id,
            title=jd.title,
            content_markdown=jd.content_markdown,
            approval_status=jd.approval_status,
            approved_by=jd.approved_by,
            approved_at=jd.approved_at,
            updated_at=jd.updated_at,
        )

    async def generate_jd_with_llm(
        self,
        *,
        actor: UserContext,
        job_id: UUID,
        agent: AgentClient,
        extra_instructions: str | None = None,
    ) -> JobDescriptionResponse:
        detail = await self.get_job_detail(job_id)
        generated = await agent.generate_jd(
            actor=actor,
            job_title=detail.title,
            department=detail.department,
            location=detail.location,
            employment_type=detail.employment_type,
            latest_requirements=detail.requirements or {},
            extra_instructions=extra_instructions,
        )
        jd_title = generated.title.strip() or detail.title
        return await self.upsert_latest_jd(
            actor=actor,
            job_id=job_id,
            title=jd_title,
            content_markdown=generated.content_markdown,
        )

    async def approve_jd_and_publish(
        self,
        *,
        actor: UserContext,
        job_id: UUID,
        publish_now: bool = True,
    ) -> JobDetailResponse:
        """Mandatory human approval gate before a job can be published to the career portal."""
        job = await self._job_repo.get_by_id(job_id)
        if job is None:
            raise LookupError("Job not found")

        jd = (
            await self._session.execute(
                self._jd_repo.scoped_select().where(JobDescription.job_id == job.id)
            )
        ).scalar_one_or_none()
        if jd is None:
            raise ValueError("Cannot approve or publish without a Job Description")

        now = datetime.now(UTC)
        jd.approval_status = "approved"
        jd.approved_by = actor.user_id
        jd.approved_at = now

        if publish_now:
            job.status = "published"
            job.published_by = actor.user_id
            job.published_at = now

        await self._session.flush()
        await self._audit.log(
            actor_type="internal",
            actor_id=actor.user_id,
            action="job.jd_approved_and_published" if publish_now else "job.jd_approved",
            resource_type="job",
            resource_id=str(job.id),
            metadata={"jd_id": str(jd.id), "publish_now": publish_now},
        )
        return await self.get_job_detail(job.id)

    async def retrieve_previous_jobs(
        self, *, query: str, exclude_job_id: UUID | None = None, limit: int = 3
    ) -> list[dict]:
        """Organization-scoped retrieval of prior jobs and their requirements."""
        stop_words = {
            "the", "and", "for", "with", "need", "want", "please", "also",
            "draft", "job", "description", "skills", "years", "experience",
        }
        tokens = [
            tok
            for tok in re.findall(r"[A-Za-z0-9]{3,}", query.lower())
            if tok not in stop_words
        ][:8]
        stmt = self._job_repo.scoped_select().order_by(Job.created_at.desc())
        if exclude_job_id is not None:
            stmt = stmt.where(Job.id != exclude_job_id)
        if tokens:
            conditions = [
                or_(
                    Job.title.ilike(f"%{tok}%"),
                    Job.department.ilike(f"%{tok}%"),
                    Job.location.ilike(f"%{tok}%"),
                )
                for tok in tokens
            ]
            stmt = stmt.where(or_(*conditions))
        stmt = stmt.limit(limit)
        jobs = (await self._session.execute(stmt)).scalars().all()

        return [
            {
                "job_id": str(job.id),
                "title": job.title,
                "department": job.department,
                "location": job.location,
                "status": job.status,
                "requirements": job.requirements or {},
            }
            for job in jobs
        ]

    async def list_public_jobs(
        self,
        *,
        search: str | None = None,
        department: str | None = None,
        location: str | None = None,
        employment_type: str | None = None,
    ) -> list[PublicJobResponse]:
        stmt = (
            select(Job, JobDescription)
            .join(JobDescription, JobDescription.job_id == Job.id)
            .where(
                Job.organization_id == self._scope.organization_id,
                JobDescription.organization_id == self._scope.organization_id,
                Job.status == "published",
                JobDescription.approval_status == "approved",
            )
            .order_by(Job.published_at.desc())
        )
        if search:
            term = _contains(search)
            stmt = stmt.where(
                or_(
                    Job.title.ilike(term, escape="\\"),
                    JobDescription.title.ilike(term, escape="\\"),
                    JobDescription.content_markdown.ilike(term, escape="\\"),
                )
            )
        if department:
            stmt = stmt.where(Job.department.ilike(_contains(department), escape="\\"))
        if location:
            stmt = stmt.where(Job.location.ilike(_contains(location), escape="\\"))
        if employment_type:
            stmt = stmt.where(Job.employment_type.ilike(_contains(employment_type), escape="\\"))

        rows = (await self._session.execute(stmt)).all()
        return [
            PublicJobResponse(
                id=job.id,
                title=job.title,
                department=job.department,
                location=job.location,
                employment_type=job.employment_type,
                published_at=job.published_at,
                jd_title=jd.title,
                content_markdown=jd.content_markdown,
            )
            for job, jd in rows
        ]

    async def get_public_job(self, job_id: UUID) -> PublicJobResponse:
        stmt = (
            select(Job, JobDescription)
            .join(JobDescription, JobDescription.job_id == Job.id)
            .where(
                Job.organization_id == self._scope.organization_id,
                JobDescription.organization_id == self._scope.organization_id,
                Job.id == job_id,
                Job.status == "published",
                JobDescription.approval_status == "approved",
            )
        )
        row = (await self._session.execute(stmt)).one_or_none()
        if row is None:
            raise LookupError("Published job not found")
        job, jd = row
        return PublicJobResponse(
            id=job.id,
            title=job.title,
            department=job.department,
            location=job.location,
            employment_type=job.employment_type,
            published_at=job.published_at,
            jd_title=jd.title,
            content_markdown=jd.content_markdown,
        )
