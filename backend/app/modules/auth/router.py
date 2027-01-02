from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from typing import Annotated
from uuid import UUID

import jwt
from fastapi import APIRouter, Depends, HTTPException, Request, Response, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import (
    get_current_user_context,
    get_password_hasher,
    get_public_tenant_scope,
    get_security_recorder,
)
from app.core.config import Settings, get_settings
from app.core.interfaces import PasswordHasher
from app.core.security import (
    clear_auth_cookies,
    create_jwt_token,
    decode_jwt_token,
    set_auth_cookies,
)
from app.core.tenancy import TenantScope, UserContext
from app.db.models import CandidateAccount, User
from app.db.session import get_db_session
from app.modules.auth.schemas import AuthUserResponse, CandidateRegisterRequest, LoginRequest
from app.modules.auth.service import AuthService
from app.modules.security.events import (
    LOGIN_BLOCKED,
    LOGIN_FAILED,
    SecurityRecorder,
    fingerprint,
    hide_email,
)
from app.modules.security.limits import login_blocked

router = APIRouter(prefix="/api/v1/auth", tags=["auth"])


def _to_response(ctx: UserContext) -> AuthUserResponse:
    return AuthUserResponse(
        user_id=ctx.user_id,
        organization_id=ctx.organization_id,
        organization_slug=ctx.organization_slug,
        account_type=ctx.account_type,
        email=ctx.email,
        full_name=ctx.full_name,
        roles=sorted(ctx.roles, key=lambda r: r.value),
    )


async def _sign_in(
    attempt: Callable[..., Awaitable],
    body: LoginRequest,
    request: Request,
    session: AsyncSession,
    scope: TenantScope,
    settings: Settings,
    recorder: SecurityRecorder,
):
    """The same guard for staff and candidates: count failures, then check the password."""
    ip = request.client.host if request.client else "unknown"
    event = {
        "resource_type": "login",
        "resource_id": fingerprint(body.email),
        "metadata": {"email": hide_email(body.email), "ip": ip},
    }
    if await login_blocked(session, settings, scope.organization_id, body.email, ip):
        await recorder.record(scope.organization_id, LOGIN_BLOCKED, **event)
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail="Too many failed attempts. Please wait a few minutes and try again.",
        )
    result = await attempt(email=body.email, password=body.password)
    if result is None:
        await recorder.record(scope.organization_id, LOGIN_FAILED, **event)
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid email or password",
        )
    return result


@router.post("/login", response_model=AuthUserResponse)
async def internal_login(
    body: LoginRequest,
    request: Request,
    recorder: Annotated[SecurityRecorder, Depends(get_security_recorder)],
    response: Response,
    session: Annotated[AsyncSession, Depends(get_db_session, scope="function")],
    scope: Annotated[TenantScope, Depends(get_public_tenant_scope)],
    hasher: Annotated[PasswordHasher, Depends(get_password_hasher)],
    settings: Annotated[Settings, Depends(get_settings)],
) -> AuthUserResponse:
    svc = AuthService(session, scope, hasher, settings)
    ctx, access, refresh = await _sign_in(
        svc.authenticate_internal, body, request, session, scope, settings, recorder
    )
    set_auth_cookies(response, access_token=access, refresh_token=refresh, settings=settings)
    return _to_response(ctx)


@router.post(
    "/candidate/register",
    response_model=AuthUserResponse,
    status_code=status.HTTP_201_CREATED,
)
async def candidate_register(
    body: CandidateRegisterRequest,
    response: Response,
    session: Annotated[AsyncSession, Depends(get_db_session, scope="function")],
    scope: Annotated[TenantScope, Depends(get_public_tenant_scope)],
    hasher: Annotated[PasswordHasher, Depends(get_password_hasher)],
    settings: Annotated[Settings, Depends(get_settings)],
) -> AuthUserResponse:
    svc = AuthService(session, scope, hasher, settings)
    try:
        ctx, access, refresh = await svc.register_candidate(
            email=body.email,
            password=body.password,
            full_name=body.full_name,
            phone=body.phone,
            location=body.location,
        )
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc
    set_auth_cookies(response, access_token=access, refresh_token=refresh, settings=settings)
    return _to_response(ctx)


@router.post("/candidate/login", response_model=AuthUserResponse)
async def candidate_login(
    body: LoginRequest,
    request: Request,
    recorder: Annotated[SecurityRecorder, Depends(get_security_recorder)],
    response: Response,
    session: Annotated[AsyncSession, Depends(get_db_session, scope="function")],
    scope: Annotated[TenantScope, Depends(get_public_tenant_scope)],
    hasher: Annotated[PasswordHasher, Depends(get_password_hasher)],
    settings: Annotated[Settings, Depends(get_settings)],
) -> AuthUserResponse:
    svc = AuthService(session, scope, hasher, settings)
    ctx, access, refresh = await _sign_in(
        svc.authenticate_candidate, body, request, session, scope, settings, recorder
    )
    set_auth_cookies(response, access_token=access, refresh_token=refresh, settings=settings)
    return _to_response(ctx)


@router.post("/refresh")
async def refresh_session(
    request: Request,
    response: Response,
    session: Annotated[AsyncSession, Depends(get_db_session, scope="function")],
    settings: Annotated[Settings, Depends(get_settings)],
) -> dict[str, str]:
    token = request.cookies.get(settings.refresh_cookie_name)
    if not token:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Missing refresh token",
        )
    try:
        payload = decode_jwt_token(token, settings)
    except jwt.PyJWTError as exc:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid refresh token"
        ) from exc

    if payload.get("kind") != "refresh":
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid token kind")

    subject_id = UUID(str(payload["sub"]))
    org_id = UUID(str(payload["org_id"]))
    acct = str(payload["acct"])
    auth_time = int(payload.get("auth_time") or payload["iat"])
    max_session_seconds = settings.refresh_token_expire_days * 24 * 60 * 60
    remaining_seconds = (auth_time + max_session_seconds) - int(datetime.now(UTC).timestamp())
    if remaining_seconds <= 0:
        clear_auth_cookies(response, settings)
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Session expired after 7 days; please log in again",
        )

    if acct == "internal":
        user = (
            await session.execute(
                select(User).where(
                    User.id == subject_id,
                    User.organization_id == org_id,
                    User.is_active.is_(True),
                )
            )
        ).scalar_one_or_none()
        if user is None:
            raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Inactive user")
    elif acct == "candidate":
        cand = (
            await session.execute(
                select(CandidateAccount).where(
                    CandidateAccount.id == subject_id,
                    CandidateAccount.organization_id == org_id,
                    CandidateAccount.is_active.is_(True),
                )
            )
        ).scalar_one_or_none()
        if cand is None:
            raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Inactive account")
    else:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid account type")

    new_access = create_jwt_token(
        subject=subject_id,
        organization_id=org_id,
        account_type=acct,  # type: ignore[arg-type]
        token_kind="access",
        settings=settings,
        auth_time=auth_time,
    )
    new_refresh = create_jwt_token(
        subject=subject_id,
        organization_id=org_id,
        account_type=acct,  # type: ignore[arg-type]
        token_kind="refresh",
        settings=settings,
        auth_time=auth_time,
    )
    set_auth_cookies(
        response,
        access_token=new_access,
        refresh_token=new_refresh,
        settings=settings,
        max_age_seconds=remaining_seconds,
    )
    return {"status": "refreshed"}


@router.post("/logout")
async def logout(
    response: Response,
    settings: Annotated[Settings, Depends(get_settings)],
) -> dict[str, str]:
    clear_auth_cookies(response, settings)
    return {"status": "logged_out"}


@router.get("/me", response_model=AuthUserResponse)
async def get_me(
    user: Annotated[UserContext, Depends(get_current_user_context)],
) -> AuthUserResponse:
    return _to_response(user)
