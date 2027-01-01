"""Video meetings."""

from abc import ABC, abstractmethod
from dataclasses import dataclass
from datetime import UTC, datetime

import httpx

from app.core.config import Settings
from app.modules.integrations.google_auth import IntegrationError


@dataclass(frozen=True)
class Meeting:
    meeting_id: str
    join_url: str


class MeetingProvider(ABC):
    @abstractmethod
    async def create(self, topic: str, start: datetime, minutes: int) -> Meeting | None:
        """None when no provider is connected: the recruiter supplies a link instead."""

    @abstractmethod
    async def delete(self, meeting_id: str) -> None: ...


class NoMeetings(MeetingProvider):
    async def create(self, topic: str, start: datetime, minutes: int) -> Meeting | None:
        return None

    async def delete(self, meeting_id: str) -> None:
        return None


def _reason(response: httpx.Response) -> str:
    """Zoom's explanation, such as a disabled app or a missing scope."""
    try:
        data = response.json()
        return str(data.get("reason") or data.get("message") or response.status_code)[:200]
    except ValueError:
        return f"HTTP {response.status_code}"


class ZoomMeetings(MeetingProvider):
    """Zoom server-to-server OAuth app."""

    API = "https://api.zoom.us/v2"

    def __init__(self, account_id: str, client_id: str, client_secret: str) -> None:
        self._account_id = account_id
        self._auth = (client_id, client_secret)

    async def _call(self, method: str, path: str, body: dict | None = None) -> dict:
        try:
            async with httpx.AsyncClient(timeout=15) as client:
                token = await client.post(
                    "https://zoom.us/oauth/token",
                    params={"grant_type": "account_credentials", "account_id": self._account_id},
                    auth=self._auth,
                )
                token.raise_for_status()
                response = await client.request(
                    method,
                    f"{self.API}{path}",
                    json=body,
                    headers={"Authorization": f"Bearer {token.json()['access_token']}"},
                )
                response.raise_for_status()
                return response.json() if response.content else {}
        except httpx.HTTPStatusError as exc:
            raise IntegrationError(f"Zoom failed: {_reason(exc.response)}") from exc
        except (httpx.HTTPError, ValueError, KeyError) as exc:
            raise IntegrationError(f"Zoom failed: {type(exc).__name__}") from exc

    async def create(self, topic: str, start: datetime, minutes: int) -> Meeting | None:
        data = await self._call(
            "POST",
            "/users/me/meetings",
            {
                "topic": topic[:200],
                "type": 2,
                "start_time": start.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
                "duration": minutes,
                "settings": {"waiting_room": True, "join_before_host": False},
            },
        )
        return Meeting(str(data["id"]), data["join_url"])

    async def delete(self, meeting_id: str) -> None:
        await self._call("DELETE", f"/meetings/{meeting_id}")


def build_meetings(settings: Settings) -> MeetingProvider:
    if settings.zoom_account_id and settings.zoom_client_id and settings.zoom_client_secret:
        return ZoomMeetings(
            settings.zoom_account_id, settings.zoom_client_id, settings.zoom_client_secret
        )
    return NoMeetings()
