from datetime import UTC, datetime
from functools import lru_cache
from time import monotonic
from typing import Annotated
from uuid import UUID

import jwt
from fastapi import Depends, HTTPException, Request, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from sqlalchemy.orm import joinedload

from app.core.agent_client import AgentClient, build_agent_client
from app.core.config import Settings, get_settings
from app.core.interfaces import CacheProvider, PasswordHasher, StorageProvider
from app.core.memo import org_scope_cache, user_context_cache
from app.core.providers import build_cache_provider, build_storage_provider
from app.core.security import Argon2PasswordHasher, decode_jwt_token
from app.core.tenancy import INTERNAL_ROLES, Role, TenantScope, UserContext
from app.db.models import CandidateAccount, Organization, User
from app.db.session import get_db_session, get_session_factory
from app.modules.security.events import ACCESS_DENIED, SecurityRecorder


@lru_cache
def _cached_hasher() -> PasswordHasher:
    return Argon2PasswordHasher()


def get_password_hasher() -> PasswordHasher:
    return _cached_hasher()


def get_agent_client(settings: Annotated[Settings, Depends(get_settings)]) -> AgentClient:
    return build_agent_client(settings)


def get_storage_provider(settings: Annotated[Settings, Depends(get_settings)]) -> StorageProvider:
    return build_storage_provider(settings)


def get_cache_provider(settings: Annotated[Settings, Depends(get_settings)]) -> CacheProvider:
    return build_cache_provider(settings)


def get_background_session_factory() -> async_sessionmaker[AsyncSession]:
    return get_session_factory()


def get_security_recorder(
    factory: Annotated[async_sessionmaker[AsyncSession], Depends(get_background_session_factory)],
) -> SecurityRecorder:
    return SecurityRecorder(factory)


# One entry a minute per account and page, so a retrying browser cannot fill the log.
_recent_denials: dict[tuple[UUID, str], float] = {}


async def _record_denial(recorder: SecurityRecorder, user: UserContext, request: Request) -> None:
    key = (user.user_id, request.url.path)
    now = monotonic()
    if now - _recent_denials.get(key, -60.0) < 60:
        return
    if len(_recent_denials) > 1000:
        _recent_denials.clear()
    _recent_denials[key] = now
    await recorder.record(
        user.organization_id,
        ACCESS_DENIED,
        actor_type=user.account_type,
        actor_id=user.user_id,
        resource_type="endpoint",
        resource_id=request.url.path,
        metadata={"method": request.method, "path": request.url.path},
    )


async def get_public_tenant_scope(
    session: Annotated[AsyncSession, Depends(get_db_session, scope="function")],
    settings: Annotated[Settings, Depends(get_settings)],
) -> TenantScope:
    """
    Resolve organization for public career portal endpoints strictly from server config,
    never from client parameters or headers.
    """
    cache_key = (settings.database_url, settings.default_org_slug)
    cached = org_scope_cache.get(cache_key)
    if cached is not None:
        return cached
    generation = org_scope_cache.generation
    res = await session.execute(
        select(Organization).where(
            Organization.slug == settings.default_org_slug,
            Organization.is_active.is_(True),
        )
    )
    org = res.scalar_one_or_none()
    if org is None:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Default organization is not initialized",
        )
    scope = TenantScope(organization_id=org.id, organization_slug=org.slug)
    org_scope_cache.set(cache_key, scope, generation)
    return scope


def _extract_access_token(request: Request, settings: Settings) -> str | None:
    cookie_token = request.cookies.get(settings.access_cookie_name)
    if cookie_token:
        return cookie_token
    auth_header = request.headers.get("Authorization")
    if auth_header and auth_header.lower().startswith("bearer "):
        return auth_header.split(" ", 1)[1].strip()
    return None


async def get_current_user_context(
    request: Request,
    session: Annotated[AsyncSession, Depends(get_db_session, scope="function")],
    settings: Annotated[Settings, Depends(get_settings)],
) -> UserContext:
    token = _extract_access_token(request, settings)
    if not token:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Not authenticated",
        )

    try:
        payload = decode_jwt_token(token, settings)
    except jwt.PyJWTError as exc:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid or expired token",
        ) from exc

    if payload.get("kind") != "access":
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid token kind",
        )

    auth_time_raw = payload.get("auth_time") or payload.get("iat")
    if auth_time_raw is not None:
        max_session_seconds = settings.refresh_token_expire_days * 24 * 60 * 60
        if int(datetime.now(UTC).timestamp()) >= int(auth_time_raw) + max_session_seconds:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Session expired after 7 days; please log in again",
            )

    try:
        subject_id = UUID(str(payload["sub"]))
        token_org_id = UUID(str(payload["org_id"]))
        account_type = str(payload["acct"])
    except (KeyError, ValueError) as exc:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Malformed token claims",
        ) from exc

    cache_key = (account_type, subject_id, token_org_id)
    cached = user_context_cache.get(cache_key)
    if cached is not None:
        return cached
    generation = user_context_cache.generation
    context = await _load_user_context(session, account_type, subject_id, token_org_id)
    user_context_cache.set(cache_key, context, generation)
    return context


async def _load_user_context(
    session: AsyncSession, account_type: str, subject_id: UUID, token_org_id: UUID
) -> UserContext:
    if account_type == "internal":
        row = (
            await session.execute(
                select(User, Organization.slug)
                .join(Organization, Organization.id == User.organization_id)
                .options(joinedload(User.roles))
                .where(
                    User.id == subject_id,
                    User.organization_id == token_org_id,
                    User.is_active.is_(True),
                    Organization.is_active.is_(True),
                )
            )
        ).unique().one_or_none()
        if row is None:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="User account not active",
            )
        user, org_slug = row
        allowed_names = {x.value for x in INTERNAL_ROLES}
        roles = frozenset(Role(r.role) for r in user.roles if r.role in allowed_names)
        return UserContext(
            user_id=user.id,
            organization_id=user.organization_id,
            organization_slug=org_slug,
            account_type="internal",
            email=user.email,
            full_name=user.full_name,
            roles=roles,
        )

    if account_type == "candidate":
        cand_row = (
            await session.execute(
                select(CandidateAccount, Organization.slug)
                .join(Organization, Organization.id == CandidateAccount.organization_id)
                .where(
                    CandidateAccount.id == subject_id,
                    CandidateAccount.organization_id == token_org_id,
                    CandidateAccount.is_active.is_(True),
                    Organization.is_active.is_(True),
                )
            )
        ).one_or_none()
        if cand_row is None:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Candidate account not active",
            )
        cand, org_slug = cand_row
        return UserContext(
            user_id=cand.id,
            organization_id=cand.organization_id,
            organization_slug=org_slug,
            account_type="candidate",
            email=cand.email,
            full_name=cand.full_name,
            roles=frozenset({Role.CANDIDATE}),
        )

    raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid account type")


def require_roles(*allowed_roles: Role):
    allowed = frozenset(allowed_roles)

    async def _dependency(
        request: Request,
        user: Annotated[UserContext, Depends(get_current_user_context)],
        recorder: Annotated[SecurityRecorder, Depends(get_security_recorder)],
    ) -> UserContext:
        if user.account_type != "internal" or not user.roles.intersection(allowed):
            await _record_denial(recorder, user, request)
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Insufficient permissions",
            )
        return user

    return _dependency


async def require_candidate(
    user: Annotated[UserContext, Depends(get_current_user_context)],
) -> UserContext:
    if user.account_type != "candidate" or Role.CANDIDATE not in user.roles:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Candidate account required",
        )
    return user
