"""Candidate and shortlist reports, built on demand from the database and not stored.

A report never calls the AI: it shows the assessment already saved, if it is current.
"""

import asyncio
import re
from dataclasses import dataclass
from datetime import UTC, datetime
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.tenancy import UserContext
from app.db.models import Application, Organization
from app.db.repository import TenantScopedRepository
from app.modules.applications.schemas import RecruiterApplicationResponse
from app.modules.applications.service import RecruiterApplicationService
from app.modules.applications.status import label
from app.modules.audit.service import AuditService
from app.modules.matching.schemas import CandidateMatch
from app.modules.matching.service import MatchingService
from app.modules.reports.pdf import CandidateSection, candidate_report, shortlist_report

SHORTLIST_STATUSES = (
    "shortlisted",
    "interview_scheduled",
    "under_evaluation",
    "selected",
    "offered",
    "hired",
)


@dataclass(frozen=True)
class Report:
    filename: str
    content: bytes


def _filename(*parts: str) -> str:
    slug = "-".join(re.sub(r"[^A-Za-z0-9]+", "-", p).strip("-") for p in parts)
    return f"{slug.strip('-')[:80] or 'report'}.pdf".lower()


def _section(
    applicant: RecruiterApplicationResponse, match: CandidateMatch | None
) -> CandidateSection:
    snapshot = applicant.applicant_snapshot or {}
    profile = applicant.parsed_profile or {}
    details = [
        ("Email", str(applicant.candidate_email)),
        ("Phone", snapshot.get("phone")),
        ("Location", snapshot.get("location")),
        ("LinkedIn", snapshot.get("linkedin_url")),
        ("Applied", applicant.applied_at.strftime("%d %b %Y")),
        ("Experience", profile.get("years_of_experience")),
        ("Education", "; ".join(str(e) for e in profile.get("education") or [])),
    ]
    section = CandidateSection(
        name=applicant.candidate_name,
        status=label(applicant.status).capitalize(),
        details=[(k, str(v)) for k, v in details if v not in (None, "")],
        skills=[str(s) for s in (profile.get("skills") or [])[:30]],
        cover_note=applicant.cover_note,
        flagged=bool(match and match.flags),
    )
    if match and match.state == "assessed":
        section.score = match.score
        section.must_met = match.must_met
        section.must_total = match.must_total
        section.requirements = [r.model_dump() for r in match.results]
    elif match and match.state == "outdated":
        section.assessment_note = "Outdated: requirements or resume changed since the last ranking"
    elif match and match.state == "no_resume":
        section.assessment_note = "No readable resume"
    else:
        section.assessment_note = "Not assessed. Use 'Rank by requirements' first"
    return section


class ReportService:
    def __init__(self, session: AsyncSession, actor: UserContext) -> None:
        self._session = session
        self._actor = actor
        self._scope = actor.tenant_scope

    async def _job_data(
        self, job_id: UUID
    ) -> tuple[str, str, list[RecruiterApplicationResponse], dict[UUID, CandidateMatch]]:
        ranking = await MatchingService(self._session, self._actor).get_ranking(
            job_id, include_closed=True
        )
        applicants = await RecruiterApplicationService(
            self._session, self._actor
        ).list_job_applications(job_id)
        organization = (
            await self._session.execute(
                select(Organization.name).where(Organization.id == self._scope.organization_id)
            )
        ).scalar_one()
        matches = {m.application_id: m for m in ranking.candidates}
        return organization, ranking.job_title, applicants, matches

    def _generated(self) -> str:
        now = datetime.now(UTC).strftime("%d %b %Y %H:%M UTC")
        return f"Generated {now} by {self._actor.full_name}"

    async def _record(self, kind: str, resource_type: str, resource_id: UUID) -> None:
        await AuditService(self._session, self._scope).log(
            actor_type="internal",
            actor_id=self._actor.user_id,
            action=f"report.{kind}_generated",
            resource_type=resource_type,
            resource_id=str(resource_id),
        )
        await self._session.flush()

    async def candidate(self, application_id: UUID) -> Report:
        application = await TenantScopedRepository(
            self._session, self._scope, Application
        ).get_by_id(application_id)
        if application is None:
            raise LookupError("Application not found")
        organization, job, applicants, matches = await self._job_data(application.job_id)
        applicant = next(a for a in applicants if a.id == application_id)
        content = await asyncio.to_thread(
            candidate_report,
            organization,
            job,
            self._generated(),
            _section(applicant, matches.get(application_id)),
        )
        await self._record("candidate", "application", application_id)
        return Report(_filename("candidate", applicant.candidate_name, job), content)

    async def shortlist(self, job_id: UUID) -> Report:
        organization, job, applicants, matches = await self._job_data(job_id)
        chosen = [a for a in applicants if a.status in SHORTLIST_STATUSES]
        if not chosen:
            raise ValueError("No one is shortlisted for this job yet.")

        def order(applicant: RecruiterApplicationResponse) -> tuple:
            match = matches.get(applicant.id)
            if match is None or match.rank is None:
                return (1, 0)
            return (0, match.rank)

        chosen.sort(key=order)
        content = await asyncio.to_thread(
            shortlist_report,
            organization,
            job,
            self._generated(),
            [_section(a, matches.get(a.id)) for a in chosen],
        )
        await self._record("shortlist", "job", job_id)
        return Report(_filename("shortlist", job), content)
