"""The hiring spreadsheet: Google Sheets when connected, otherwise a CSV file."""

import asyncio
import csv
from abc import ABC, abstractmethod
from pathlib import Path
from urllib.parse import quote

import httpx

from app.core.config import Settings
from app.modules.integrations.google_auth import IntegrationError, google_token

_FORMULA = ("=", "+", "-", "@", "\t", "\r")


def safe_cell(value: object) -> str:
    """Stops a candidate-supplied value from running as a spreadsheet formula."""
    text = "" if value is None else str(value)
    return f"'{text}" if text.startswith(_FORMULA) else text


class SheetGateway(ABC):
    name: str

    @abstractmethod
    async def read(self) -> list[list[str]]: ...

    @abstractmethod
    async def write(self, rows: list[list[str]]) -> None: ...


class CsvSheet(SheetGateway):
    name = "CSV file"

    def __init__(self, path: Path) -> None:
        self.path = path

    async def read(self) -> list[list[str]]:
        def load() -> list[list[str]]:
            if not self.path.exists():
                return []
            with self.path.open(newline="", encoding="utf-8") as handle:
                return list(csv.reader(handle))

        return await asyncio.to_thread(load)

    async def write(self, rows: list[list[str]]) -> None:
        def save() -> None:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            with self.path.open("w", newline="", encoding="utf-8") as handle:
                csv.writer(handle).writerows(rows)

        await asyncio.to_thread(save)


class GoogleSheet(SheetGateway):
    name = "Google Sheets"
    SCOPE = "https://www.googleapis.com/auth/spreadsheets"
    RANGE = "A1:H5000"

    def __init__(self, sheet_id: str, key_file: str) -> None:
        self._url = f"https://sheets.googleapis.com/v4/spreadsheets/{quote(sheet_id)}/values"
        self._key_file = key_file

    async def _call(self, method: str, suffix: str, **kwargs) -> dict:
        token = await google_token(self._key_file, self.SCOPE)
        try:
            async with httpx.AsyncClient(timeout=20) as client:
                response = await client.request(
                    method,
                    f"{self._url}/{suffix}",
                    headers={"Authorization": f"Bearer {token}"},
                    **kwargs,
                )
                response.raise_for_status()
                return response.json()
        except (httpx.HTTPError, ValueError) as exc:
            raise IntegrationError(f"Google Sheets failed: {type(exc).__name__}") from exc

    async def read(self) -> list[list[str]]:
        return (await self._call("GET", self.RANGE)).get("values", [])

    async def write(self, rows: list[list[str]]) -> None:
        await self._call("POST", f"{self.RANGE}:clear", json={})
        # RAW: cell text is stored as typed, never evaluated.
        await self._call("PUT", "A1", params={"valueInputOption": "RAW"}, json={"values": rows})


def build_sheet(settings: Settings, organization_slug: str) -> SheetGateway:
    if settings.google_sheet_id and settings.google_service_account_file:
        return GoogleSheet(settings.google_sheet_id, settings.google_service_account_file)
    return CsvSheet(Path(settings.local_storage_path) / "sheets" / f"{organization_slug}.csv")
