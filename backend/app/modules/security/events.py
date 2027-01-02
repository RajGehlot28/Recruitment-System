"""Records security events. They are audit entries whose action starts with "security."."""

import hashlib
import logging
from typing import Any
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.db.models import AuditLog

logger = logging.getLogger("hireflow.security")

PREFIX = "security."
LOGIN_FAILED = "security.login_failed"
LOGIN_BLOCKED = "security.login_blocked"
ACCESS_DENIED = "security.access_denied"
PROMPT_BLOCKED = "security.prompt_blocked"
DOCUMENT_FLAGGED = "security.document_flagged"
RATE_LIMITED = "security.rate_limited"


def fingerprint(value: str) -> str:
    """A stable key for an email address that does not store the address."""
    return hashlib.sha256(value.strip().lower().encode()).hexdigest()


def hide_email(email: str) -> str:
    """Enough to recognise an account, not enough to harvest it."""
    name, _, domain = email.strip().lower().partition("@")
    return f"{name[:2]}***@{domain}" if domain else f"{name[:2]}***"


class SecurityRecorder:
    """Writes on its own session, so an event survives when the request is refused."""

    def __init__(self, session_factory: async_sessionmaker[AsyncSession]) -> None:
        self._sessions = session_factory

    async def record(
        self,
        organization_id: UUID,
        action: str,
        *,
        resource_type: str,
        resource_id: str,
        actor_type: str = "anonymous",
        actor_id: UUID | None = None,
        metadata: dict[str, Any] | None = None,
    ) -> None:
        try:
            async with self._sessions() as session:
                session.add(
                    AuditLog(
                        organization_id=organization_id,
                        actor_type=actor_type,
                        actor_id=actor_id,
                        action=action,
                        resource_type=resource_type,
                        resource_id=resource_id[:64],
                        metadata_json=metadata or {},
                    )
                )
                await session.commit()
        except Exception:
            # Recording must never change what the person sees.
            logger.exception("Security event %s could not be recorded", action)
