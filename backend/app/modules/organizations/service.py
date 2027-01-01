
from sqlalchemy import case, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.interfaces import CacheProvider
from app.core.tenancy import Role, TenantScope
from app.db.models import (
    Application,
    Interview,
    Job,
    Organization,
    OrganizationSettings,
    User,
    UserRole,
)
from app.modules.applications.status import SHORTLIST_STATUSES
from app.modules.organizations.schemas import (
    AdminOverviewResponse,
    OrganizationSettingsResponse,
    OrganizationSettingsUpdateRequest,
    PublicBrandingResponse,
)


class OrganizationService:
    def __init__(
        self,
        session: AsyncSession,
        scope: TenantScope,
        cache: CacheProvider | None = None,
    ) -> None:
        self._session = session
        self._scope = scope
        self._cache = cache

    async def get_public_branding(self) -> PublicBrandingResponse:
        if self._cache is not None:
            cached = await self._cache.get(
                organization_id=self._scope.organization_id,
                key="public_branding",
            )
            if cached:
                return PublicBrandingResponse.model_validate_json(cached)

        org = (
            await self._session.execute(
                select(Organization).where(Organization.id == self._scope.organization_id)
            )
        ).scalar_one()
        settings_row = (
            await self._session.execute(
                select(OrganizationSettings).where(
                    OrganizationSettings.organization_id == self._scope.organization_id
                )
            )
        ).scalar_one_or_none()

        branding = (settings_row.branding if settings_row else {}) or {}

        result = PublicBrandingResponse(
            organization_name=org.name,
            company_name=branding.get("company_name", org.name),
            tagline=branding.get(
                "tagline", "Explore open opportunities and apply with transparent status tracking."
            ),
            primary_color=branding.get("primary_color", "#0F766E"),
            accent_color=branding.get("accent_color", "#0284C7"),
            logo_text=branding.get("logo_text", org.name[:2].upper()),
        )
        if self._cache is not None:
            await self._cache.set(
                organization_id=self._scope.organization_id,
                key="public_branding",
                value=result.model_dump_json(),
                ttl_seconds=300,
            )
        return result

    async def get_settings(self) -> OrganizationSettingsResponse:
        row = (
            await self._session.execute(
                select(OrganizationSettings).where(
                    OrganizationSettings.organization_id == self._scope.organization_id
                )
            )
        ).scalar_one()
        return OrganizationSettingsResponse(
            organization_id=row.organization_id,
            branding=row.branding,
            templates=row.templates,
            retention_policy=row.retention_policy,
            llm_config=row.llm_config,
        )

    async def update_settings(
        self, payload: OrganizationSettingsUpdateRequest
    ) -> OrganizationSettingsResponse:
        row = (
            await self._session.execute(
                select(OrganizationSettings).where(
                    OrganizationSettings.organization_id == self._scope.organization_id
                )
            )
        ).scalar_one()

        if payload.branding is not None:
            raise ValueError("Company name and brand colors are fixed and cannot be modified")
        if payload.templates is not None:
            row.templates = {**row.templates, **payload.templates}
        if payload.retention_policy is not None:
            row.retention_policy = {**row.retention_policy, **payload.retention_policy}
        if payload.llm_config is not None:
            row.llm_config = {**row.llm_config, **payload.llm_config}

        await self._session.flush()
        if self._cache is not None:
            await self._cache.delete(
                organization_id=self._scope.organization_id,
                key="public_branding",
            )
        return await self.get_settings()

    async def get_admin_overview(self) -> AdminOverviewResponse:
        org_id = self._scope.organization_id

        job_counts = (
            await self._session.execute(
                select(
                    func.count(Job.id),
                    func.count(case((Job.status == "published", 1))),
                    func.count(case((Job.status.in_(["draft", "pending_approval"]), 1))),
                ).where(Job.organization_id == org_id)
            )
        ).one()
        total_jobs, published_jobs, draft_jobs = (int(x or 0) for x in job_counts)

        app_counts = (
            await self._session.execute(
                select(
                    func.count(Application.id),
                    func.count(case((Application.status.in_(SHORTLIST_STATUSES), 1))),
                    func.count(case((Application.status == "hired", 1))),
                ).where(Application.organization_id == org_id)
            )
        ).one()
        total_apps, shortlisted_count, selected_count = (int(x or 0) for x in app_counts)

        interviews_count = (
            await self._session.execute(
                select(func.count(Interview.id)).where(
                    Interview.organization_id == org_id,
                    Interview.status.in_(("scheduled", "completed")),
                )
            )
        ).scalar_one()

        role_counts = (
            await self._session.execute(
                select(
                    func.count(
                        func.distinct(
                            case((UserRole.role == Role.RECRUITER.value, UserRole.user_id))
                        )
                    ),
                    func.count(
                        func.distinct(
                            case((UserRole.role == Role.INTERVIEWER.value, UserRole.user_id))
                        )
                    ),
                )
                .join(User, User.id == UserRole.user_id)
                .where(UserRole.organization_id == org_id, User.is_active.is_(True))
            )
        ).one()
        active_recruiters, active_interviewers = (int(x or 0) for x in role_counts)

        recent_jobs_rows = (
            await self._session.execute(
                select(Job)
                .where(Job.organization_id == org_id)
                .order_by(Job.created_at.desc())
                .limit(5)
            )
        ).scalars().all()

        return AdminOverviewResponse(
            total_jobs=total_jobs,
            published_jobs=published_jobs,
            draft_jobs=draft_jobs,
            total_applications=total_apps,
            shortlisted_count=shortlisted_count,
            interviews_count=int(interviews_count or 0),
            selected_count=selected_count,
            active_recruiters=active_recruiters,
            active_interviewers=active_interviewers,
            recent_jobs=[
                {
                    "id": str(c.id),
                    "title": c.title,
                    "department": c.department,
                    "location": c.location,
                    "status": c.status,
                }
                for c in recent_jobs_rows
            ],
        )
