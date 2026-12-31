"""The read-only picture of jobs and applicants the chatbot answers questions from.

Only the recruiter's own organization is read. Email addresses and phone numbers are left
out, and resume text is passed as untrusted data.
"""

import re
from typing import Any
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.tenancy import TenantScope
from app.db.models import Application, Candidate, Document, Job
from app.modules.applications.status import label
from app.modules.talent.service import TalentService, is_removed

MAX_APPLICATIONS = 200
MAX_RESUMES = 40
RESUME_CHARS = 700
_CONTACT = re.compile(r"\S+@\S+\.\w+|(?<![\w.])\+?\d[\d\s().-]{8,}\d")


async def load_workspace(
    session: AsyncSession, scope: TenantScope, focus_job_id: UUID | None
) -> dict[str, Any]:
    org = scope.organization_id
    jobs = (
        await session.execute(
            select(Job).where(Job.organization_id == org).order_by(Job.created_at)
        )
    ).scalars().all()
    rows = (
        await session.execute(
            select(Application, Candidate, Document)
            .join(Candidate, Candidate.id == Application.candidate_id)
            .outerjoin(Document, Document.id == Application.resume_document_id)
            .where(Application.organization_id == org)
            .order_by(Application.applied_at.desc())
        )
    ).all()
    rows = [row for row in rows if not is_removed(row[1])]
    titles = {job.id: job.title for job in jobs}
    people = {candidate.id: candidate for _, candidate, _ in rows}
    documents = {candidate.id: doc for _, candidate, doc in rows if doc is not None}
    duplicates = TalentService.duplicates(list(people.values()), documents)

    # The job being discussed comes first, so it is never the part that is cut off.
    rows.sort(key=lambda row: row[0].job_id != focus_job_id)
    applicants = []
    for index, (application, candidate, document) in enumerate(rows[:MAX_APPLICATIONS]):
        profile = candidate.parsed_profile or {}
        person: dict[str, Any] = {
            "name": candidate.full_name,
            "job": titles.get(application.job_id),
            "status": label(application.status),
            "years_of_experience": profile.get("years_of_experience"),
            "skills": [str(s)[:40] for s in (profile.get("skills") or [])[:20]],
            "location": candidate.location,
            "application_submitted_on": application.applied_at.date().isoformat(),
        }
        if duplicates.get(candidate.id):
            person["possible_duplicate_of"] = sorted(
                {f"{d.name} ({d.reason.lower()})" for d in duplicates[candidate.id]}
            )
        if index < MAX_RESUMES and document is not None and document.extracted_text:
            text = _CONTACT.sub("[contact removed]", document.extracted_text)
            person["resume_text"] = text[:RESUME_CHARS]
        applicants.append(person)

    return {
        "jobs": [
            {
                "title": job.title,
                "status": label(job.status),
                "department": job.department,
                "location": job.location,
                "requirements": job.requirements or {},
                "applications": sum(row[0].job_id == job.id for row in rows),
            }
            for job in jobs
        ],
        "applicants": applicants,
        "applicants_not_listed": max(0, len(rows) - MAX_APPLICATIONS),
    }
