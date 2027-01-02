from datetime import date
from typing import Annotated

from fastapi import APIRouter, Depends, Query, Response
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import require_roles
from app.core.tenancy import Role, UserContext
from app.db.session import get_db_session
from app.modules.audit.query import AuditFilter, AuditQueryService
from app.modules.audit.service import AuditService

router = APIRouter(prefix="/api/v1/admin/audit", tags=["audit"])

Session = Annotated[AsyncSession, Depends(get_db_session, scope="function")]
Admin = Annotated[UserContext, Depends(require_roles(Role.ADMIN))]


def audit_filter(
    area: Annotated[str, Query(pattern=r"^[a-z_]{0,40}$")] = "",
    actor_type: Annotated[str, Query(pattern=r"^[a-z_]{0,32}$")] = "",
    date_from: date | None = None,
    date_to: date | None = None,
) -> AuditFilter:
    return AuditFilter(area, actor_type, date_from, date_to)


Wanted = Annotated[AuditFilter, Depends(audit_filter)]


@router.get("")
async def list_entries(
    session: Session,
    admin: Admin,
    wanted: Wanted,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
    offset: Annotated[int, Query(ge=0, le=100_000)] = 0,
) -> dict:
    return await AuditQueryService(session, admin.tenant_scope).page(wanted, limit, offset)


@router.get("/export.csv")
async def export_entries(session: Session, admin: Admin, wanted: Wanted) -> Response:
    text = await AuditQueryService(session, admin.tenant_scope).csv(wanted)
    # Taking a copy of the log is itself worth recording.
    await AuditService(session, admin.tenant_scope).log(
        actor_type="internal",
        actor_id=admin.user_id,
        action="audit.exported",
        resource_type="audit_log",
        resource_id=str(admin.organization_id),
    )
    return Response(
        text,
        media_type="text/csv",
        headers={"Content-Disposition": 'attachment; filename="audit-log.csv"'},
    )
