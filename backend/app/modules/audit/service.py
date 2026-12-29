from typing import Any
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.tenancy import TenantScope
from app.db.models import AuditLog
from app.db.repository import TenantScopedRepository


class AuditService:
    """Records immutable organization-scoped security and approval audit entries."""

    def __init__(self, session: AsyncSession, scope: TenantScope) -> None:
        self._repo = TenantScopedRepository(session, scope, AuditLog)

    async def log(
        self,
        *,
        actor_type: str,
        actor_id: UUID | None,
        action: str,
        resource_type: str,
        resource_id: str,
        metadata: dict[str, Any] | None = None,
    ) -> AuditLog:
        entry = AuditLog(
            actor_type=actor_type,
            actor_id=actor_id,
            action=action,
            resource_type=resource_type,
            resource_id=resource_id,
            metadata_json=metadata or {},
        )
        self._repo.add_scoped(entry)
        return entry
