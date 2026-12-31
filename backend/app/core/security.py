from datetime import UTC, datetime, timedelta
from typing import Any, Literal
from uuid import UUID

import jwt
from argon2 import PasswordHasher as Argon2Hasher
from argon2.exceptions import VerifyMismatchError
from fastapi import Response

from app.core.config import Settings
from app.core.interfaces import PasswordHasher


class Argon2PasswordHasher(PasswordHasher):
    def __init__(self) -> None:
        self._hasher = Argon2Hasher()

    def hash(self, plain_password: str) -> str:
        return self._hasher.hash(plain_password)

    def verify(self, plain_password: str, hashed_password: str) -> bool:
        try:
            return self._hasher.verify(hashed_password, plain_password)
        except VerifyMismatchError:
            return False
        except Exception:
            return False


AccountType = Literal["internal", "candidate"]
TokenKind = Literal["access", "refresh"]


def create_jwt_token(
    *,
    subject: UUID,
    organization_id: UUID,
    account_type: AccountType,
    token_kind: TokenKind,
    settings: Settings,
    auth_time: int | None = None,
) -> str:
    now = datetime.now(UTC)
    now_ts = int(now.timestamp())
    session_start = auth_time if auth_time is not None else now_ts
    max_session_exp = session_start + (settings.refresh_token_expire_days * 24 * 60 * 60)

    if token_kind == "access":
        expires_delta = timedelta(minutes=settings.access_token_expire_minutes)
    else:
        expires_delta = timedelta(days=settings.refresh_token_expire_days)

    exp_ts = min(int((now + expires_delta).timestamp()), max_session_exp)
    payload: dict[str, Any] = {
        "sub": str(subject),
        "org_id": str(organization_id),
        "acct": account_type,
        "kind": token_kind,
        "auth_time": session_start,
        "iat": now_ts,
        "exp": exp_ts,
    }
    return jwt.encode(payload, settings.jwt_secret_key, algorithm=settings.jwt_algorithm)


def decode_jwt_token(token: str, settings: Settings) -> dict[str, Any]:
    return jwt.decode(
        token,
        settings.jwt_secret_key,
        algorithms=[settings.jwt_algorithm],
    )


def set_auth_cookies(
    response: Response,
    *,
    access_token: str,
    refresh_token: str,
    settings: Settings,
    max_age_seconds: int | None = None,
) -> None:
    access_max_age = (
        max_age_seconds
        if max_age_seconds is not None
        else settings.access_token_expire_minutes * 60
    )
    refresh_max_age = (
        max_age_seconds
        if max_age_seconds is not None
        else settings.refresh_token_expire_days * 24 * 60 * 60
    )
    response.set_cookie(
        key=settings.access_cookie_name,
        value=access_token,
        httponly=True,
        secure=settings.cookie_secure,
        samesite=settings.cookie_samesite,
        max_age=access_max_age,
        path="/",
    )
    response.set_cookie(
        key=settings.refresh_cookie_name,
        value=refresh_token,
        httponly=True,
        secure=settings.cookie_secure,
        samesite=settings.cookie_samesite,
        max_age=refresh_max_age,
        path="/",
    )


def clear_auth_cookies(response: Response, settings: Settings) -> None:
    response.delete_cookie(key=settings.access_cookie_name, path="/")
    response.delete_cookie(key=settings.refresh_cookie_name, path="/")
