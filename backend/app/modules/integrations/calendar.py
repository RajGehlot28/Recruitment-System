"""Calendar events. The link in the email works without any provider."""

from abc import ABC, abstractmethod
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from urllib.parse import quote, urlencode

import httpx

from app.core.config import Settings
from app.modules.integrations.google_auth import IntegrationError, google_token


@dataclass(frozen=True)
class CalendarEvent:
    title: str
    start: datetime
    minutes: int
    location: str = ""


def add_to_calendar_link(event: CalendarEvent, details: str = "") -> str:
    """Opens a pre-filled Google Calendar event for the reader to save."""

    def stamp(moment: datetime) -> str:
        return moment.astimezone(UTC).strftime("%Y%m%dT%H%M%SZ")

    query = {
        "action": "TEMPLATE",
        "text": event.title,
        "dates": f"{stamp(event.start)}/{stamp(event.start + timedelta(minutes=event.minutes))}",
        "details": details,
        "location": event.location,
    }
    return f"https://calendar.google.com/calendar/render?{urlencode(query)}"


class CalendarGateway(ABC):
    @abstractmethod
    async def save(self, event: CalendarEvent, event_id: str | None) -> str | None:
        """Create or update the event and return its id."""

    @abstractmethod
    async def remove(self, event_id: str) -> None: ...


class NoCalendar(CalendarGateway):
    async def save(self, event: CalendarEvent, event_id: str | None) -> str | None:
        return None

    async def remove(self, event_id: str) -> None:
        return None


class GoogleCalendar(CalendarGateway):
    """A calendar shared with the service account."""

    SCOPE = "https://www.googleapis.com/auth/calendar.events"

    def __init__(self, calendar_id: str, key_file: str) -> None:
        self._url = (
            f"https://www.googleapis.com/calendar/v3/calendars/{quote(calendar_id)}/events"
        )
        self._key_file = key_file

    async def _call(self, method: str, url: str, body: dict | None = None) -> dict:
        token = await google_token(self._key_file, self.SCOPE)
        try:
            async with httpx.AsyncClient(timeout=15) as client:
                response = await client.request(
                    method, url, json=body, headers={"Authorization": f"Bearer {token}"}
                )
                response.raise_for_status()
                return response.json() if response.content else {}
        except (httpx.HTTPError, ValueError) as exc:
            raise IntegrationError(f"Google Calendar failed: {type(exc).__name__}") from exc

    async def save(self, event: CalendarEvent, event_id: str | None) -> str | None:
        end = event.start + timedelta(minutes=event.minutes)
        body = {
            "summary": event.title,
            "location": event.location,
            "start": {"dateTime": event.start.isoformat()},
            "end": {"dateTime": end.isoformat()},
        }
        method, url = ("PUT", f"{self._url}/{event_id}") if event_id else ("POST", self._url)
        return (await self._call(method, url, body)).get("id")

    async def remove(self, event_id: str) -> None:
        await self._call("DELETE", f"{self._url}/{event_id}")


def build_calendar(settings: Settings) -> CalendarGateway:
    if settings.google_calendar_id and settings.google_service_account_file:
        return GoogleCalendar(settings.google_calendar_id, settings.google_service_account_file)
    return NoCalendar()
