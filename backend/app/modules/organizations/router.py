from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import get_cache_provider, get_public_tenant_scope, require_roles
from app.core.interfaces import CacheProvider
from app.core.tenancy import Role, TenantScope, UserContext
from app.db.session import get_db_session
from app.modules.audit.service import AuditService
from app.modules.organizations.schemas import (
    AdminOverviewResponse,
    OrganizationSettingsResponse,
    OrganizationSettingsUpdateRequest,
    PublicBrandingResponse,
)
from app.modules.organizations.service import OrganizationService

router = APIRouter(tags=["organizations"])


@router.get("/api/v1/public/branding", response_model=PublicBrandingResponse)
async def get_public_branding(
    session: Annotated[AsyncSession, Depends(get_db_session, scope="function")],
    scope: Annotated[TenantScope, Depends(get_public_tenant_scope)],
    cache: Annotated[CacheProvider, Depends(get_cache_provider)],
) -> PublicBrandingResponse:
    return await OrganizationService(session, scope, cache).get_public_branding()


@router.get("/api/v1/admin/settings", response_model=OrganizationSettingsResponse)
async def get_admin_settings(
    session: Annotated[AsyncSession, Depends(get_db_session, scope="function")],
    user: Annotated[UserContext, Depends(require_roles(Role.ADMIN))],
    cache: Annotated[CacheProvider, Depends(get_cache_provider)],
) -> OrganizationSettingsResponse:
    return await OrganizationService(session, user.tenant_scope, cache).get_settings()


@router.patch("/api/v1/admin/settings", response_model=OrganizationSettingsResponse)
async def update_admin_settings(
    body: OrganizationSettingsUpdateRequest,
    session: Annotated[AsyncSession, Depends(get_db_session, scope="function")],
    user: Annotated[UserContext, Depends(require_roles(Role.ADMIN))],
    cache: Annotated[CacheProvider, Depends(get_cache_provider)],
) -> OrganizationSettingsResponse:
    try:
        updated = await OrganizationService(session, user.tenant_scope, cache).update_settings(body)
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    await AuditService(session, user.tenant_scope).log(
        actor_type="internal",
        actor_id=user.user_id,
        action="settings.updated",
        resource_type="organization",
        resource_id=str(user.organization_id),
        metadata={"changed": sorted(body.model_dump(exclude_none=True))},
    )
    return updated


@router.get("/api/v1/admin/overview", response_model=AdminOverviewResponse)
async def get_admin_overview(
    session: Annotated[AsyncSession, Depends(get_db_session, scope="function")],
    user: Annotated[UserContext, Depends(require_roles(Role.ADMIN))],
) -> AdminOverviewResponse:
    return await OrganizationService(session, user.tenant_scope).get_admin_overview()
