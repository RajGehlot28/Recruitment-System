from dataclasses import dataclass
from enum import StrEnum
from typing import Literal
from uuid import UUID


class Role(StrEnum):
    """Strictly the four roles approved for HireFlow."""

    ADMIN = "admin"
    RECRUITER = "recruiter"
    INTERVIEWER = "interviewer"
    CANDIDATE = "candidate"


INTERNAL_ROLES: frozenset[Role] = frozenset({Role.ADMIN, Role.RECRUITER, Role.INTERVIEWER})


@dataclass(frozen=True, slots=True)
class TenantScope:
    """Server-derived organization scope passed into every repository, cache, and worker."""

    organization_id: UUID
    organization_slug: str


@dataclass(frozen=True, slots=True)
class UserContext:
    """Authenticated user identity and effective permissions resolved from the database."""

    user_id: UUID
    organization_id: UUID
    organization_slug: str
    account_type: Literal["internal", "candidate"]
    email: str
    full_name: str
    roles: frozenset[Role]

    @property
    def tenant_scope(self) -> TenantScope:
        return TenantScope(
            organization_id=self.organization_id,
            organization_slug=self.organization_slug,
        )

    def has_role(self, *allowed: Role) -> bool:
        return bool(self.roles.intersection(allowed))
