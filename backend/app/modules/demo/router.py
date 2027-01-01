"""The one-click portal sign-ins of the public demo. Absent unless DEMO_MODE is on."""

from typing import Annotated, Literal
from uuid import uuid4

from fastapi import APIRouter, Depends, HTTPException, Response, status
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import get_password_hasher, get_public_tenant_scope
from app.core.config import Settings, get_settings
from app.core.interfaces import PasswordHasher
from app.core.security import set_auth_cookies
from app.core.tenancy import Role, TenantScope, UserContext
from app.db.models import CandidateAccount, User, UserRole
from app.db.session import get_db_session
from app.modules.auth.service import AuthService
from app.modules.demo.seed import ADMIN_EMAIL, CANDIDATE_EMAIL, INTERVIEWER_EMAIL

router = APIRouter(prefix="/api/v1", tags=["demo"])


@router.get("/demo")
async def demo_status(settings: Annotated[Settings, Depends(get_settings)]) -> dict[str, bool]:
    """`enabled`: offer the "Try as" buttons. `active`: this request is in the demo."""
    return {"enabled": settings.demo_mode or settings.demo_offered, "active": settings.demo_mode}


class DemoSignIn(BaseModel):
    portal: Literal["admin", "recruiter", "interviewer", "candidate"] = "recruiter"


_SHARED_STAFF = {
    "admin": (ADMIN_EMAIL, Role.ADMIN),
    "interviewer": (INTERVIEWER_EMAIL, Role.INTERVIEWER),
}


def _context(
    scope: TenantScope, person: User | CandidateAccount, role: Role
) -> UserContext:
    return UserContext(
        user_id=person.id,
        organization_id=scope.organization_id,
        organization_slug=scope.organization_slug,
        email=person.email,
        full_name=person.full_name,
        roles=frozenset({role}),
        account_type="candidate" if role is Role.CANDIDATE else "internal",
    )


async def _new_recruiter(session: AsyncSession, scope: TenantScope) -> User:
    """Each visitor gets their own, so nobody sees another visitor's chat."""
    user = User(
        organization_id=scope.organization_id,
        email=f"visitor-{uuid4().hex[:12]}@example.com",
        password_hash="!",  # unusable: this account can only be entered here
        full_name="Demo Recruiter",
    )
    session.add(user)
    await session.flush()
    session.add(
        UserRole(
            organization_id=scope.organization_id, user_id=user.id, role=Role.RECRUITER.value
        )
    )
    return user


async def _account(
    session: AsyncSession, scope: TenantScope, portal: str
) -> tuple[User | CandidateAccount, Role]:
    if portal == "recruiter":
        return await _new_recruiter(session, scope), Role.RECRUITER
    if portal == "candidate":
        model, email, role = CandidateAccount, CANDIDATE_EMAIL, Role.CANDIDATE
    else:
        model, (email, role) = User, _SHARED_STAFF[portal]
    query = select(model).where(
        model.organization_id == scope.organization_id, model.email == email
    )
    person = (await session.execute(query)).scalar_one_or_none()
    if person is None:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="The demo is being reset. Please try again in a minute.",
        )
    return person, role


@router.post("/auth/demo")
async def start_demo(
    body: DemoSignIn,
    response: Response,
    session: Annotated[AsyncSession, Depends(get_db_session, scope="function")],
    scope: Annotated[TenantScope, Depends(get_public_tenant_scope)],
    hasher: Annotated[PasswordHasher, Depends(get_password_hasher)],
    settings: Annotated[Settings, Depends(get_settings)],
) -> dict[str, str]:
    if not settings.demo_mode:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Not found")
    person, role = await _account(session, scope, body.portal)
    access, refresh = await AuthService(session, scope, hasher, settings).start_session(
        _context(scope, person, role)
    )
    set_auth_cookies(response, access_token=access, refresh_token=refresh, settings=settings)
    return {"status": "ok"}
