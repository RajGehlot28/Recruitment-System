from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.interfaces import PasswordHasher
from app.core.tenancy import Role, UserContext
from app.db.models import User, UserRole
from app.db.repository import TenantScopedRepository
from app.modules.audit.service import AuditService
from app.modules.users.schemas import (
    CreateInternalUserRequest,
    InternalUserResponse,
    UpdateInternalUserRequest,
)


class UserManagementService:
    """Admin-only management of internal organization accounts (admin, recruiter, interviewer)."""

    def __init__(
        self,
        session: AsyncSession,
        actor: UserContext,
        hasher: PasswordHasher,
    ) -> None:
        self._session = session
        self._actor = actor
        self._hasher = hasher
        self._user_repo = TenantScopedRepository(session, actor.tenant_scope, User)
        self._role_repo = TenantScopedRepository(session, actor.tenant_scope, UserRole)
        self._audit = AuditService(session, actor.tenant_scope)

    @staticmethod
    def _to_response(user: User) -> InternalUserResponse:
        return InternalUserResponse(
            id=user.id,
            organization_id=user.organization_id,
            email=user.email,
            full_name=user.full_name,
            is_active=user.is_active,
            roles=sorted({r.role for r in user.roles}),
            created_at=user.created_at,
        )

    async def list_users(self) -> list[InternalUserResponse]:
        stmt = self._user_repo.scoped_select().order_by(User.created_at.desc())
        rows = (await self._session.execute(stmt)).scalars().all()
        return [self._to_response(u) for u in rows]

    async def create_user(self, body: CreateInternalUserRequest) -> InternalUserResponse:
        if any(r == Role.ADMIN.value for r in body.roles):
            raise PermissionError("Only one admin account is allowed per organization")
        if len(set(body.roles)) != 1:
            raise ValueError("Each created account must have exactly one role")

        normalized_email = body.email.strip().lower()
        existing = (
            await self._session.execute(
                self._user_repo.scoped_select().where(User.email == normalized_email)
            )
        ).scalar_one_or_none()
        if existing is not None:
            raise ValueError("A user with this email already exists in the organization")

        user = User(
            email=normalized_email,
            password_hash=self._hasher.hash(body.password),
            full_name=body.full_name.strip(),
            is_active=True,
        )
        self._user_repo.add_scoped(user)
        await self._session.flush()

        for role_name in sorted(set(body.roles)):
            role_row = UserRole(user_id=user.id, role=role_name)
            self._role_repo.add_scoped(role_row)

        await self._session.flush()
        await self._session.refresh(user)

        await self._audit.log(
            actor_type="internal",
            actor_id=self._actor.user_id,
            action="users.create",
            resource_type="user",
            resource_id=str(user.id),
            metadata={"roles": sorted(set(body.roles))},
        )
        return self._to_response(user)

    async def update_user(
        self, user_id: UUID, body: UpdateInternalUserRequest
    ) -> InternalUserResponse:
        user = await self._user_repo.get_by_id(user_id)
        if user is None:
            raise LookupError("User not found")

        if body.full_name is not None:
            user.full_name = body.full_name.strip()
        if body.is_active is not None:
            user.is_active = body.is_active
        if body.roles is not None:
            if any(r == Role.ADMIN.value for r in body.roles):
                raise PermissionError("Only one admin account is allowed per organization")
            if len(set(body.roles)) != 1:
                raise ValueError("Each account must have exactly one role")
            if any(r.role == Role.ADMIN.value for r in user.roles):
                raise PermissionError("Cannot modify roles of the primary admin account")
            # Replace roles strictly within organization scope
            existing_roles = (
                await self._session.execute(
                    select(UserRole).where(
                        UserRole.organization_id == self._actor.organization_id,
                        UserRole.user_id == user.id,
                    )
                )
            ).scalars().all()
            for row in existing_roles:
                await self._session.delete(row)
            await self._session.flush()
            for role_name in sorted(set(body.roles)):
                self._role_repo.add_scoped(UserRole(user_id=user.id, role=role_name))

        await self._session.flush()
        await self._session.refresh(user)

        await self._audit.log(
            actor_type="internal",
            actor_id=self._actor.user_id,
            action="users.update",
            resource_type="user",
            resource_id=str(user.id),
            metadata={"is_active": user.is_active, "roles": [r.role for r in user.roles]},
        )
        return self._to_response(user)
