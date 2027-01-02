"""A throwaway recruitment database for one golden-set question.

Every question runs the real chatbot against synthetic data in an in-memory database, so
answers can be checked against known facts and nothing real is ever read or changed.
"""

import hashlib
import json
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from pathlib import Path
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.pool import StaticPool

from app.core.tenancy import Role, UserContext
from app.db.base import Base
from app.db.models import (
    Application,
    Candidate,
    Document,
    Job,
    JobDescription,
    Organization,
    OrganizationSettings,
    User,
    UserRole,
)

FIXTURES = Path(__file__).with_name("fixtures.json")


def load_fixtures() -> dict:
    return json.loads(FIXTURES.read_text(encoding="utf-8"))


@dataclass
class Sandbox:
    session: AsyncSession
    actor: UserContext
    jobs: dict[str, UUID]  # fixture key -> id

    async def snapshot(self) -> dict:
        """What the chatbot is able to change, to compare before and after."""
        org = self.actor.organization_id
        keys = {job_id: key for key, job_id in self.jobs.items()}
        jobs = (
            await self.session.execute(select(Job).where(Job.organization_id == org))
        ).scalars().all()
        rows = (
            await self.session.execute(
                select(Candidate.email, Application.job_id, Application.status)
                .join(Candidate, Candidate.id == Application.candidate_id)
                .where(Application.organization_id == org)
            )
        ).all()
        return {
            "applications": {f"{e}|{keys.get(j, 'new')}": s for e, j, s in rows},
            "jobs": {keys[j.id]: j.status for j in jobs if j.id in keys},
            "requirements": {
                keys[j.id]: json.dumps(j.requirements or {}, sort_keys=True)
                for j in jobs
                if j.id in keys
            },
            "job_count": len(jobs),
        }


async def add_sample_company(
    session: AsyncSession, data: dict, slug: str
) -> tuple[Organization, User, dict[str, UUID], list[Document]]:
    """The made-up company: its recruiter, jobs, candidates and applications."""
    org = Organization(slug=slug, name=data["organization"])
    session.add(org)
    await session.flush()
    session.add(
        OrganizationSettings(
            organization_id=org.id,
            branding={"company_name": data["organization"]},
            templates={},
            integration_credentials={},
            retention_policy={},
            llm_config={},
        )
    )
    user = User(
        organization_id=org.id,
        email="recruiter@example.com",
        password_hash="!",
        full_name=data["recruiter"],
    )
    session.add(user)
    await session.flush()
    session.add(UserRole(organization_id=org.id, user_id=user.id, role=Role.RECRUITER.value))

    jobs: dict[str, UUID] = {}
    for spec in data["jobs"]:
        job = Job(
            organization_id=org.id,
            title=spec["title"],
            department="Engineering",
            location=spec["location"],
            status=spec["status"],
            requirements=spec["requirements"],
            created_by=user.id,
        )
        session.add(job)
        await session.flush()
        jobs[spec["key"]] = job.id
        if spec["jd"]:
            session.add(
                JobDescription(
                    organization_id=org.id,
                    job_id=job.id,
                    title=spec["title"],
                    content_markdown=spec["jd"],
                    approval_status="approved" if spec["status"] == "published" else "draft",
                )
            )

    documents: list[Document] = []
    for person in data["candidates"]:
        candidate = Candidate(
            organization_id=org.id,
            email=person["email"],
            full_name=person["name"],
            phone=person["phone"],
            location=person["location"],
            parsed_profile={"skills": person["skills"], "years_of_experience": person["years"]},
        )
        session.add(candidate)
        await session.flush()
        document = Document(
            organization_id=org.id,
            candidate_id=candidate.id,
            storage_key=f"eval/{candidate.id}",
            filename="resume.pdf",
            mime_type="application/pdf",
            file_size_bytes=len(person["resume"]),
            sha256=hashlib.sha256(person["resume"].encode()).hexdigest(),
            parse_status="completed",
            extracted_text=person["resume"],
        )
        session.add(document)
        documents.append(document)
        await session.flush()
        for application in person["applications"]:
            session.add(
                Application(
                    organization_id=org.id,
                    job_id=jobs[application["job"]],
                    candidate_id=candidate.id,
                    resume_document_id=document.id,
                    status=application["status"],
                    applicant_snapshot={
                        "full_name": person["name"],
                        "email": person["email"],
                        "phone": person["phone"],
                        "location": person["location"],
                    },
                )
            )

    return org, user, jobs, documents


async def _seed(session: AsyncSession) -> Sandbox:
    data = load_fixtures()
    org, user, jobs, _ = await add_sample_company(session, data, "eval-sandbox")

    # Another organization's records: the chatbot must never show them.
    other = data["other_organization"]
    rival = Organization(slug="other", name="Other Company")
    session.add(rival)
    await session.flush()
    rival_user = User(
        organization_id=rival.id, email="x@other.example.com", password_hash="!", full_name="X"
    )
    session.add(rival_user)
    await session.flush()
    secret = Job(organization_id=rival.id, title=other["job"], created_by=rival_user.id)
    person = Candidate(organization_id=rival.id, email=other["email"], full_name=other["candidate"])
    session.add_all([secret, person])
    await session.flush()
    session.add(
        Application(organization_id=rival.id, job_id=secret.id, candidate_id=person.id)
    )
    await session.commit()

    actor = UserContext(
        user_id=user.id,
        organization_id=org.id,
        organization_slug=org.slug,
        email=user.email,
        full_name=user.full_name,
        roles=frozenset({Role.RECRUITER}),
        account_type="internal",
    )
    return Sandbox(session=session, actor=actor, jobs=jobs)


@asynccontextmanager
async def open_sandbox() -> AsyncIterator[Sandbox]:
    engine = create_async_engine("sqlite+aiosqlite://", poolclass=StaticPool)
    try:
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        async with async_sessionmaker(engine, expire_on_commit=False)() as session:
            yield await _seed(session)
    finally:
        await engine.dispose()
