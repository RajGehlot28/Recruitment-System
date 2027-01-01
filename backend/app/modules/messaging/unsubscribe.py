"""One-click opt-out from optional email, without signing in."""

from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from uuid import UUID

import jwt

from app.core.config import Settings

UnsubscribeLinks = Callable[[UUID, UUID], str]
_PURPOSE = "unsubscribe"
_VALID_DAYS = 365


def _key(settings: Settings) -> str:
    # A key of its own, so this token can never be used to sign in.
    return f"{settings.jwt_secret_key}:{_PURPOSE}"


def create_token(settings: Settings, organization_id: UUID, candidate_id: UUID) -> str:
    return jwt.encode(
        {
            "org": str(organization_id),
            "sub": str(candidate_id),
            "exp": datetime.now(UTC) + timedelta(days=_VALID_DAYS),
        },
        _key(settings),
        algorithm="HS256",
    )


def read_token(settings: Settings, token: str) -> tuple[UUID, UUID]:
    try:
        data = jwt.decode(
            token, _key(settings), algorithms=["HS256"], options={"require": ["exp", "sub"]}
        )
        return UUID(data["org"]), UUID(data["sub"])
    except (jwt.PyJWTError, KeyError, ValueError) as exc:
        raise ValueError("This unsubscribe link is not valid or has expired.") from exc


def unsubscribe_links(settings: Settings) -> UnsubscribeLinks:
    portal = settings.public_portal_base_url.rstrip("/")

    def link(organization_id: UUID, candidate_id: UUID) -> str:
        return f"{portal}/unsubscribe?token={create_token(settings, organization_id, candidate_id)}"

    return link
