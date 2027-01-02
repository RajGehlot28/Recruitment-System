"""Limits counted from the database, so they hold across restarts and several API processes."""

from datetime import UTC, datetime, timedelta
from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings
from app.db.models import AssistantConversation, AssistantMessage, AuditLog
from app.modules.security.events import LOGIN_FAILED, fingerprint

_MAX_ROWS = 1000


async def login_blocked(
    session: AsyncSession, settings: Settings, organization_id: UUID, email: str, ip: str
) -> bool:
    """Too many recent wrong passwords for this account from this address, or from it at all.

    Counting per address keeps a stranger from locking the real owner out.
    """
    since = datetime.now(UTC) - timedelta(minutes=settings.login_window_minutes)
    rows = (
        await session.execute(
            select(AuditLog.resource_id, AuditLog.metadata_json)
            .where(
                AuditLog.organization_id == organization_id,
                AuditLog.action == LOGIN_FAILED,
                AuditLog.created_at > since,
            )
            .order_by(AuditLog.created_at.desc())
            .limit(_MAX_ROWS)
        )
    ).all()
    from_address = [key for key, details in rows if details.get("ip") == ip]
    return (
        from_address.count(fingerprint(email)) >= settings.login_max_failures
        or len(from_address) >= settings.login_max_failures_per_ip
    )


async def messages_last_minute(
    session: AsyncSession, organization_id: UUID, user_id: UUID
) -> int:
    since = datetime.now(UTC) - timedelta(minutes=1)
    return await session.scalar(
        select(func.count(AssistantMessage.id))
        .join(
            AssistantConversation,
            AssistantConversation.id == AssistantMessage.conversation_id,
        )
        .where(
            AssistantMessage.organization_id == organization_id,
            AssistantConversation.user_id == user_id,
            AssistantMessage.role == "user",
            AssistantMessage.created_at > since,
        )
    ) or 0
