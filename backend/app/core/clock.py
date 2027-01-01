"""Times are stored in UTC and shown in the organization's time zone."""

from datetime import UTC, date, datetime
from zoneinfo import ZoneInfo

from app.core.config import get_settings


def zone() -> ZoneInfo:
    return ZoneInfo(get_settings().org_timezone)


def aware(moment: datetime) -> datetime:
    """A time without a zone is the organization's local time."""
    return moment if moment.tzinfo else moment.replace(tzinfo=zone())


def from_db(moment: datetime) -> datetime:
    """SQLite returns stored UTC times without a zone."""
    return moment if moment.tzinfo else moment.replace(tzinfo=UTC)


def local_today() -> date:
    return datetime.now(zone()).date()


def show(moment: datetime) -> str:
    local = from_db(moment).astimezone(zone())
    return f"{local:%a %d %b %Y, %I:%M %p} ({get_settings().org_timezone})"
