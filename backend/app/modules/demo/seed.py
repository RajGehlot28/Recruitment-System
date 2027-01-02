"""Fills an empty demo database with the made-up company and its resume files.

Run with DEMO_MODE=true after the migrations: python -m app.modules.demo.seed
"""

import asyncio
import hashlib
import io
from datetime import UTC, datetime, timedelta
from uuid import UUID

from reportlab.lib.pagesizes import A4
from reportlab.pdfgen import canvas
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings, get_settings
from app.core.interfaces import StorageProvider
from app.core.providers import build_storage_provider
from app.core.tenancy import Role
from app.db.models import (
    Application,
    Candidate,
    CandidateAccount,
    Interview,
    Organization,
    User,
    UserRole,
)
from app.db.session import get_session_factory, init_engine
from app.modules.evaluation.sandbox import add_sample_company, load_fixtures

# The accounts behind the demo's buttons. None has a usable password.
ADMIN_EMAIL = "demo.admin@example.com"
INTERVIEWER_EMAIL = "demo.interviewer@example.com"
CANDIDATE_EMAIL = "meera@example.com"  # one of the sample candidates


async def _staff(
    session: AsyncSession, org_id: UUID, email: str, name: str, role: Role
) -> User:
    user = User(organization_id=org_id, email=email, password_hash="!", full_name=name)
    session.add(user)
    await session.flush()
    session.add(UserRole(organization_id=org_id, user_id=user.id, role=role.value))
    return user


async def _add_portal_examples(session: AsyncSession, org_id: UUID) -> None:
    """Something to see in the admin, interviewer and candidate portals."""
    await _staff(session, org_id, ADMIN_EMAIL, "Demo Admin", Role.ADMIN)
    interviewer = await _staff(
        session, org_id, INTERVIEWER_EMAIL, "Dev Malhotra", Role.INTERVIEWER
    )
    people = {
        person.email: person
        for person in (
            await session.execute(select(Candidate).where(Candidate.organization_id == org_id))
        ).scalars()
    }
    meera = people[CANDIDATE_EMAIL]
    account = CandidateAccount(
        organization_id=org_id,
        email=meera.email,
        password_hash="!",
        full_name=meera.full_name,
        phone=meera.phone,
        location=meera.location,
    )
    session.add(account)
    await session.flush()
    meera.account_id = account.id

    now = datetime.now(UTC).replace(minute=0, second=0, microsecond=0)
    upcoming = (now + timedelta(days=3)).replace(hour=5)  # late morning in India
    finished = (now - timedelta(days=2)).replace(hour=9)
    for email, when, status, feedback in (
        (CANDIDATE_EMAIL, upcoming, "scheduled", {}),
        (
            "aarav@example.com",
            finished,
            "completed",
            {
                "feedback_rating": 4,
                "feedback_recommendation": "another_round",
                "feedback_notes": "Clear on retrieval design. Probe deployment in the next round.",
                "feedback_at": finished + timedelta(hours=1),
            },
        ),
    ):
        application = (
            await session.execute(
                select(Application).where(
                    Application.organization_id == org_id,
                    Application.candidate_id == people[email].id,
                )
            )
        ).scalar_one()
        application.status = (
            "interview_scheduled" if status == "scheduled" else "under_evaluation"
        )
        session.add(
            Interview(
                organization_id=org_id,
                application_id=application.id,
                interviewer_id=interviewer.id,
                status=status,
                scheduled_at=when,
                **feedback,
            )
        )


def _resume_pdf(name: str, text: str) -> bytes:
    buffer = io.BytesIO()
    page = canvas.Canvas(buffer, pagesize=A4)
    page.setFont("Helvetica-Bold", 16)
    page.drawString(56, 780, name)
    page.setFont("Helvetica", 11)
    for number, line in enumerate(text.splitlines()):
        page.drawString(56, 748 - number * 18, line)
    page.save()
    return buffer.getvalue()


async def seed_demo(session: AsyncSession, storage: StorageProvider, settings: Settings) -> bool:
    """Returns False when the sample company is already there."""
    if not settings.demo_mode:
        raise RuntimeError("Sample data is only loaded into a demo (DEMO_MODE=true).")
    existing = await session.execute(
        select(Organization.id).where(Organization.slug == settings.default_org_slug)
    )
    if existing.first():
        return False
    data = load_fixtures()
    org, _, _, documents = await add_sample_company(session, data, settings.default_org_slug)
    for document, person in zip(documents, data["candidates"], strict=True):
        content = _resume_pdf(person["name"], person["resume"])
        document.storage_key = await storage.put_object(
            organization_id=org.id,
            relative_path=f"resumes/{document.candidate_id}.pdf",
            data=content,
            content_type="application/pdf",
        )
        document.file_size_bytes = len(content)
        document.sha256 = hashlib.sha256(content).hexdigest()
    await _add_portal_examples(session, org.id)
    await session.commit()
    return True


async def main() -> None:
    settings = get_settings()
    init_engine(settings)
    async with get_session_factory()() as session:
        added = await seed_demo(session, build_storage_provider(settings), settings)
    print("Sample company added." if added else "Sample company already present.")


if __name__ == "__main__":
    asyncio.run(main())
