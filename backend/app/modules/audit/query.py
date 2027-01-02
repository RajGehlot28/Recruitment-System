"""Reading the audit log: filtered pages for the screen and a CSV file for keeping."""

import csv
import io
import json
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta

from sqlalchemy import Select, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.tenancy import TenantScope
from app.db.models import AuditLog, CandidateAccount, User

MAX_EXPORT_ROWS = 5000
_FORMULA_STARTS = ("=", "+", "-", "@", "\t", "\r")


@dataclass(frozen=True)
class AuditFilter:
    area: str = ""  # the part of the action before the dot, such as "application"
    actor_type: str = ""
    date_from: date | None = None
    date_to: date | None = None


def spreadsheet_safe(value: str) -> str:
    """Stops a stored value from running as a formula when the file is opened."""
    return f"'{value}" if value.startswith(_FORMULA_STARTS) else value


class AuditQueryService:
    def __init__(self, session: AsyncSession, scope: TenantScope) -> None:
        self._session = session
        self._scope = scope

    def _filtered(self, wanted: AuditFilter) -> Select:
        query = select(AuditLog).where(AuditLog.organization_id == self._scope.organization_id)
        if wanted.area:
            query = query.where(AuditLog.action.startswith(f"{wanted.area}.", autoescape=True))
        if wanted.actor_type:
            query = query.where(AuditLog.actor_type == wanted.actor_type)
        if wanted.date_from:
            start = datetime.combine(wanted.date_from, time.min, UTC)
            query = query.where(AuditLog.created_at >= start)
        if wanted.date_to:
            end = datetime.combine(wanted.date_to + timedelta(days=1), time.min, UTC)
            query = query.where(AuditLog.created_at < end)
        return query

    async def _names(self, entries: list[AuditLog]) -> dict:
        ids = {e.actor_id for e in entries if e.actor_id}
        if not ids:
            return {}
        names: dict = {}
        for model in (User, CandidateAccount):
            rows = await self._session.execute(
                select(model.id, model.full_name).where(
                    model.organization_id == self._scope.organization_id, model.id.in_(ids)
                )
            )
            names.update(dict(rows.all()))
        return names

    async def _rows(self, wanted: AuditFilter, limit: int, offset: int) -> list[dict]:
        query = (
            self._filtered(wanted)
            .order_by(AuditLog.created_at.desc(), AuditLog.id)
            .limit(limit)
            .offset(offset)
        )
        entries = list((await self._session.execute(query)).scalars())
        names = await self._names(entries)
        return [
            {
                "at": e.created_at.replace(tzinfo=UTC).isoformat(),
                "actor": names.get(e.actor_id) or e.actor_type,
                "actor_type": e.actor_type,
                "action": e.action,
                "resource_type": e.resource_type,
                "resource_id": e.resource_id,
                "details": e.metadata_json,
            }
            for e in entries
        ]

    async def page(self, wanted: AuditFilter, limit: int, offset: int) -> dict:
        total = await self._session.scalar(
            select(func.count()).select_from(self._filtered(wanted).subquery())
        )
        actions = await self._session.execute(
            select(AuditLog.action)
            .where(AuditLog.organization_id == self._scope.organization_id)
            .distinct()
        )
        return {
            "total": total,
            "areas": sorted({a.split(".")[0] for a in actions.scalars()}),
            "entries": await self._rows(wanted, limit, offset),
        }

    async def csv(self, wanted: AuditFilter) -> str:
        out = io.StringIO()
        writer = csv.writer(out)
        columns = ("at", "actor", "actor_type", "action", "resource_type", "resource_id", "details")
        writer.writerow(columns)
        for row in await self._rows(wanted, MAX_EXPORT_ROWS, 0):
            row["details"] = json.dumps(row["details"], default=str)
            writer.writerow([spreadsheet_safe(str(row[c])) for c in columns])
        return out.getvalue()
