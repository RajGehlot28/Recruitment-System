"""Keeps a spreadsheet of applications in step, and reports edits made in the sheet.

HireFlow is the record. An edit in the sheet never changes an application by itself: it is
listed as a requested change, which a recruiter applies under the normal status rules.
"""

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.tenancy import UserContext
from app.db.models import Application, Candidate, Job, SheetSync
from app.db.repository import TenantScopedRepository
from app.modules.applications.status import label
from app.modules.audit.service import AuditService
from app.modules.integrations.sheets import SheetGateway, safe_cell

HEADER = ["Application ID", "Job", "Candidate", "Status", "Applied"]
ID, JOB, NAME, STATUS = 0, 1, 2, 3


class SheetService:
    def __init__(
        self, session: AsyncSession, actor: UserContext, gateway: SheetGateway
    ) -> None:
        self._session = session
        self._actor = actor
        self._scope = actor.tenant_scope
        self._gateway = gateway
        self._repo = TenantScopedRepository(session, self._scope, SheetSync)

    async def _current(self) -> list[list[str]]:
        result = await self._session.execute(
            select(Application, Candidate, Job)
            .join(Candidate, Candidate.id == Application.candidate_id)
            .join(Job, Job.id == Application.job_id)
            .where(Application.organization_id == self._scope.organization_id)
            .order_by(Job.title, Application.applied_at)
        )
        return [
            [
                str(a.id),
                safe_cell(job.title),
                safe_cell(candidate.full_name),
                label(a.status),
                a.applied_at.date().isoformat(),
            ]
            for a, candidate, job in result
        ]

    async def latest(self) -> SheetSync | None:
        return (
            await self._session.execute(
                self._repo.scoped_select().order_by(SheetSync.created_at.desc()).limit(1)
            )
        ).scalar_one_or_none()

    async def sync(self) -> dict:
        previous = await self.latest()
        before = {row[ID]: row for row in previous.rows} if previous else {}
        found = {row[ID]: row for row in (await self._gateway.read())[1:] if len(row) > STATUS}
        current = await self._current()
        now = {row[ID]: row for row in current}

        changes: list[dict] = []
        for key, row in found.items():
            base = before.get(key)
            if base is None or key not in now:
                continue
            edited = row[STATUS].strip().lower()
            if edited == base[STATUS]:
                continue  # only HireFlow changed, or nothing did
            if edited == now[key][STATUS]:
                continue  # both already agree
            changes.append(
                {
                    "application_id": key,
                    "name": now[key][NAME],
                    "from": now[key][STATUS].replace(" ", "_"),
                    "to": edited.replace(" ", "_")[:32],
                    # Changed on both sides: HireFlow's value is kept in the sheet.
                    "conflict": now[key][STATUS] != base[STATUS],
                }
            )

        await self._gateway.write([HEADER, *current])
        self._repo.add_scoped(SheetSync(rows=current, changes=changes))
        await self._session.flush()
        await AuditService(self._session, self._scope).log(
            actor_type="internal",
            actor_id=self._actor.user_id,
            action="sheet.synced",
            resource_type="organization",
            resource_id=str(self._scope.organization_id),
            metadata={"rows": len(current), "requested_changes": len(changes)},
        )
        return {"sheet": self._gateway.name, "rows": len(current), "changes": changes}

    async def query(self, text: str) -> list[list[str]]:
        """Rows containing every word of the question, from the last sync."""
        previous = await self.latest()
        words = [w for w in text.lower().split() if len(w) > 2]
        if previous is None or not words:
            return []
        return [
            row for row in previous.rows if all(w in " ".join(row).lower() for w in words)
        ][:100]
