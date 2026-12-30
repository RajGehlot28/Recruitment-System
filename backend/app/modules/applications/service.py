from datetime import UTC, datetime
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.tenancy import UserContext
from app.db.models import (
    Application,
    Candidate,
    CandidateAccount,
    ConsentRecord,
    Document,
    Job,
    JobDescription,
)
from app.db.repository import TenantScopedRepository
from app.modules.applications.consent import is_consent_active
from app.modules.applications.schemas import (
    ApplicationCreateRequest,
    CandidateApplicationResponse,
    CandidateProfileResponse,
    CandidateProfileUpdateRequest,
    ConsentRecordResponse,
    DocumentResponse,
    NextStatus,
    RecruiterApplicationResponse,
)
from app.modules.applications.status import (
    TRANSITIONS,
    WITHDRAWABLE,
    is_final,
    label,
    next_statuses,
    refusal,
)
from app.modules.audit.service import AuditService


class CandidatePortalService:
    """Manages candidate profile, applications, status tracking, and explicit consent."""

    def __init__(self, session: AsyncSession, actor: UserContext) -> None:
        self._session = session
        self._actor = actor
        self._scope = actor.tenant_scope
        self._cand_repo = TenantScopedRepository(session, self._scope, Candidate)
        self._doc_repo = TenantScopedRepository(session, self._scope, Document)
        self._app_repo = TenantScopedRepository(session, self._scope, Application)
        self._consent_repo = TenantScopedRepository(session, self._scope, ConsentRecord)
        self._audit = AuditService(session, self._scope)

    async def _get_account_and_candidate(self) -> tuple[CandidateAccount, Candidate]:
        row = (
            await self._session.execute(
                select(CandidateAccount, Candidate)
                .outerjoin(
                    Candidate,
                    (Candidate.account_id == CandidateAccount.id)
                    & (Candidate.organization_id == self._scope.organization_id),
                )
                .where(
                    CandidateAccount.organization_id == self._scope.organization_id,
                    CandidateAccount.id == self._actor.user_id,
                )
            )
        ).first()
        if row is None:
            raise LookupError("Candidate account not found")
        account, cand = row
        if cand is None:
            cand = Candidate(
                account_id=account.id,
                email=account.email,
                full_name=account.full_name,
                phone=account.phone,
                location=account.location,
                parsed_profile={},
            )
            self._cand_repo.add_scoped(cand)
            await self._session.flush()
        return account, cand

    async def get_profile(self) -> CandidateProfileResponse:
        account, cand = await self._get_account_and_candidate()
        return CandidateProfileResponse(
            account_id=account.id,
            candidate_id=cand.id,
            organization_id=cand.organization_id,
            email=account.email,
            full_name=account.full_name,
            phone=account.phone,
            location=account.location,
            linkedin_url=account.linkedin_url,
            summary=account.summary,
            parsed_profile=cand.parsed_profile,
        )

    async def update_profile(
        self, body: CandidateProfileUpdateRequest
    ) -> CandidateProfileResponse:
        account, cand = await self._get_account_and_candidate()
        if body.full_name is not None:
            account.full_name = body.full_name.strip()
            cand.full_name = account.full_name
        if body.phone is not None:
            account.phone = body.phone.strip() or None
            cand.phone = account.phone
        if body.location is not None:
            account.location = body.location.strip() or None
            cand.location = account.location
        if body.linkedin_url is not None:
            account.linkedin_url = body.linkedin_url.strip() or None
        if body.summary is not None:
            account.summary = body.summary.strip() or None
        await self._session.flush()
        return await self.get_profile()

    async def list_resumes(self) -> list[DocumentResponse]:
        """Returns at most the candidate's single latest resume record."""
        _, cand = await self._get_account_and_candidate()
        docs = (
            await self._session.execute(
                self._doc_repo.scoped_select()
                .where(Document.candidate_id == cand.id)
                .order_by(Document.updated_at.desc())
                .limit(1)
            )
        ).scalars().all()
        return [
            DocumentResponse(
                id=d.id,
                candidate_id=d.candidate_id,
                filename=d.filename,
                mime_type=d.mime_type,
                file_size_bytes=d.file_size_bytes,
                parse_status=d.parse_status,
                parse_error=d.parse_error,
                structured_data=d.structured_data,
                created_at=d.created_at,
            )
            for d in docs
        ]

    async def apply_to_job(self, body: ApplicationCreateRequest) -> CandidateApplicationResponse:
        if not body.consent_application_processing:
            raise ValueError("Explicit consent for application processing is required to apply")

        account, cand = await self._get_account_and_candidate()

        job_row = (
            await self._session.execute(
                select(Job, JobDescription)
                .join(JobDescription, JobDescription.job_id == Job.id)
                .where(
                    Job.organization_id == self._scope.organization_id,
                    JobDescription.organization_id == self._scope.organization_id,
                    Job.id == body.job_id,
                    Job.status == "published",
                    JobDescription.approval_status == "approved",
                )
            )
        ).one_or_none()
        if job_row is None:
            raise LookupError("Published job not found")
        job, _ = job_row

        existing = (
            await self._session.execute(
                self._app_repo.scoped_select().where(
                    Application.job_id == job.id,
                    Application.candidate_id == cand.id,
                )
            )
        ).scalar_one_or_none()
        if existing is not None:
            raise ValueError("You have already applied for this position")

        resume_id = body.resume_document_id
        if resume_id is not None:
            doc = await self._doc_repo.get_by_id(resume_id)
            if doc is None or doc.candidate_id != cand.id:
                raise LookupError("Resume document not found for candidate")
        else:
            latest_doc = (
                await self._session.execute(
                    self._doc_repo.scoped_select()
                    .where(Document.candidate_id == cand.id)
                    .order_by(Document.updated_at.desc())
                    .limit(1)
                )
            ).scalar_one_or_none()
            if latest_doc is not None:
                resume_id = latest_doc.id

        effective_name = (
            body.full_name.strip()
            if body.full_name is not None
            else (account.full_name or "").strip()
        )
        effective_email = str(body.email or account.email or "").strip().lower()
        effective_phone = (
            body.phone.strip()
            if body.phone is not None
            else (account.phone or "").strip()
        )
        if not effective_name:
            raise ValueError("Full name is required")
        if not effective_email:
            raise ValueError("Email is required")
        if not effective_phone:
            raise ValueError("Phone number is required")
        if resume_id is None:
            raise ValueError("Resume upload is required before submitting an application")

        # Update editable candidate profile fields if changed in the apply form
        account.full_name = effective_name
        cand.full_name = account.full_name
        account.phone = effective_phone
        cand.phone = account.phone
        if body.location is not None:
            account.location = body.location.strip() or None
            cand.location = account.location
        if body.linkedin_url is not None:
            account.linkedin_url = body.linkedin_url.strip() or None

        snapshot = {
            "full_name": account.full_name,
            "email": effective_email,
            "phone": account.phone,
            "location": account.location,
            "linkedin_url": account.linkedin_url,
        }

        app = Application(
            job_id=job.id,
            candidate_id=cand.id,
            resume_document_id=resume_id,
            cover_note=body.cover_note,
            applicant_snapshot=snapshot,
            status="submitted",
        )
        self._app_repo.add_scoped(app)
        await self._session.flush()

        # Record mandatory application processing consent + separate explicit future consent
        self._consent_repo.add_scoped(
            ConsentRecord(
                candidate_id=cand.id,
                application_id=app.id,
                purpose="application_processing",
                granted=True,
                policy_version="v1.0",
            )
        )
        self._consent_repo.add_scoped(
            ConsentRecord(
                candidate_id=cand.id,
                application_id=app.id,
                purpose="future_recruitment",
                granted=bool(body.consent_future_recruitment),
                policy_version="v1.0",
            )
        )
        await self._session.flush()

        await self._audit.log(
            actor_type="candidate",
            actor_id=self._actor.user_id,
            action="application.submitted",
            resource_type="application",
            resource_id=str(app.id),
            metadata={
                "job_id": str(job.id),
                "future_recruitment_consent": bool(body.consent_future_recruitment),
            },
        )
        return CandidateApplicationResponse(
            id=app.id,
            job_id=job.id,
            job_title=job.title,
            department=job.department,
            location=job.location,
            status=app.status,
            resume_document_id=app.resume_document_id,
            cover_note=app.cover_note,
            applied_at=app.applied_at,
        )

    async def list_my_applications(self) -> list[CandidateApplicationResponse]:
        _, cand = await self._get_account_and_candidate()
        rows = (
            await self._session.execute(
                select(Application, Job)
                .join(Job, Job.id == Application.job_id)
                .where(
                    Application.organization_id == self._scope.organization_id,
                    Application.candidate_id == cand.id,
                )
                .order_by(Application.applied_at.desc())
            )
        ).all()
        return [
            CandidateApplicationResponse(
                id=app.id,
                job_id=job.id,
                job_title=job.title,
                department=job.department,
                location=job.location,
                status=app.status,
                resume_document_id=app.resume_document_id,
                cover_note=app.cover_note,
                applied_at=app.applied_at,
            )
            for app, job in rows
        ]

    async def withdraw_application(self, application_id: UUID) -> dict[str, str]:
        return await self._candidate_move(
            application_id, "withdrawn", WITHDRAWABLE, "withdrawn"
        )

    async def decline_offer(self, application_id: UUID) -> dict[str, str]:
        return await self._candidate_move(
            application_id, "offer_declined", frozenset({"offered"}), "declined"
        )

    async def _candidate_move(
        self, application_id: UUID, new_status: str, allowed: frozenset[str], verb: str
    ) -> dict[str, str]:
        """A status change only the applicant can make, on their own application."""
        _, cand = await self._get_account_and_candidate()
        app = (
            await self._session.execute(
                self._app_repo.scoped_select()
                .where(Application.id == application_id, Application.candidate_id == cand.id)
                .with_for_update()
            )
        ).scalar_one_or_none()
        if app is None:
            raise LookupError("Application not found")
        old_status = app.status
        if old_status not in allowed:
            raise ValueError(f"An application that is {label(old_status)} cannot be {verb}")
        app.status = new_status
        await self._session.flush()
        await self._audit.log(
            actor_type="candidate",
            actor_id=self._actor.user_id,
            action=f"application.{new_status}",
            resource_type="application",
            resource_id=str(app.id),
            metadata={"from": old_status, "to": new_status},
        )
        return {"id": str(app.id), "status": app.status}

    async def list_consents(self) -> list[ConsentRecordResponse]:
        _, cand = await self._get_account_and_candidate()
        rows = (
            await self._session.execute(
                self._consent_repo.scoped_select()
                .where(ConsentRecord.candidate_id == cand.id)
                .order_by(ConsentRecord.captured_at.desc())
            )
        ).scalars().all()
        return [
            ConsentRecordResponse(
                id=r.id,
                purpose=r.purpose,
                granted=r.granted,
                policy_version=r.policy_version,
                captured_at=r.captured_at,
                withdrawn_at=r.withdrawn_at,
            )
            for r in rows
        ]

    async def set_future_recruitment_consent(self, granted: bool) -> ConsentRecordResponse:
        _, cand = await self._get_account_and_candidate()
        now = datetime.now(UTC)
        rec = ConsentRecord(
            candidate_id=cand.id,
            application_id=None,
            purpose="future_recruitment",
            granted=granted,
            policy_version="v1.0",
            captured_at=now,
            withdrawn_at=None if granted else now,
        )
        self._consent_repo.add_scoped(rec)
        await self._session.flush()
        await self._audit.log(
            actor_type="candidate",
            actor_id=self._actor.user_id,
            action="consent.future_recruitment_updated",
            resource_type="consent_record",
            resource_id=str(rec.id),
            metadata={"granted": granted},
        )
        return ConsentRecordResponse(
            id=rec.id,
            purpose=rec.purpose,
            granted=rec.granted,
            policy_version=rec.policy_version,
            captured_at=rec.captured_at,
            withdrawn_at=rec.withdrawn_at,
        )


class RecruiterApplicationService:
    """Recruiter & Admin scoped view and human-driven status management of applications."""

    def __init__(self, session: AsyncSession, actor: UserContext) -> None:
        self._session = session
        self._actor = actor
        self._scope = actor.tenant_scope
        self._app_repo = TenantScopedRepository(session, self._scope, Application)
        self._job_repo = TenantScopedRepository(session, self._scope, Job)
        self._audit = AuditService(session, self._scope)

    async def list_job_applications(self, job_id: UUID) -> list[RecruiterApplicationResponse]:
        job = await self._job_repo.get_by_id(job_id)
        if job is None:
            raise LookupError("Job not found")

        rows = (
            await self._session.execute(
                select(Application, Candidate, Document)
                .join(Candidate, Candidate.id == Application.candidate_id)
                .outerjoin(Document, Document.id == Application.resume_document_id)
                .where(
                    Application.organization_id == self._scope.organization_id,
                    Application.job_id == job.id,
                )
                .order_by(Application.applied_at.desc())
            )
        ).all()

        candidate_ids = list({cand.id for _, cand, _ in rows})
        latest_consent_by_cand: dict[UUID, ConsentRecord] = {}
        if candidate_ids:
            consent_rows = (
                await self._session.execute(
                    select(ConsentRecord)
                    .where(
                        ConsentRecord.organization_id == self._scope.organization_id,
                        ConsentRecord.candidate_id.in_(candidate_ids),
                        ConsentRecord.purpose == "future_recruitment",
                    )
                    .order_by(ConsentRecord.captured_at.desc())
                )
            ).scalars().all()
            for cr in consent_rows:
                latest_consent_by_cand.setdefault(cr.candidate_id, cr)

        results: list[RecruiterApplicationResponse] = []
        for app, cand, doc in rows:
            latest_future = latest_consent_by_cand.get(cand.id)
            snap = app.applicant_snapshot or {}
            results.append(
                RecruiterApplicationResponse(
                    id=app.id,
                    job_id=app.job_id,
                    candidate_id=cand.id,
                    candidate_name=snap.get("full_name") or cand.full_name,
                    candidate_email=snap.get("email") or cand.email,
                    status=app.status,
                    next_statuses=[
                        NextStatus(value=value, final=is_final(value))
                        for value in next_statuses(app.status)
                    ],
                    resume_document_id=app.resume_document_id,
                    resume_filename=doc.filename if doc else None,
                    resume_parse_status=doc.parse_status if doc else None,
                    parsed_profile=cand.parsed_profile,
                    applicant_snapshot=snap,
                    future_recruitment_consent=bool(
                        latest_future
                        and is_consent_active(
                            latest_future.granted,
                            latest_future.captured_at,
                            latest_future.withdrawn_at,
                        )
                    ),
                    cover_note=app.cover_note,
                    applied_at=app.applied_at,
                )
            )
        return results

    async def get_resume(self, application_id: UUID) -> Document:
        """Resume attached to an application, with the access recorded."""
        app = await self._app_repo.get_by_id(application_id)
        if app is None or app.resume_document_id is None:
            raise LookupError("Resume not found")
        doc = await TenantScopedRepository(self._session, self._scope, Document).get_by_id(
            app.resume_document_id
        )
        if doc is None:
            raise LookupError("Resume not found")
        await self._audit.log(
            actor_type="internal",
            actor_id=self._actor.user_id,
            action="document.resume_accessed",
            resource_type="document",
            resource_id=str(doc.id),
            metadata={"application_id": str(app.id)},
        )
        await self._session.flush()
        return doc

    async def update_status(
        self, application_id: UUID, new_status: str, *, expected: str | None = None
    ) -> dict[str, str]:
        if new_status not in TRANSITIONS:
            raise ValueError(f"Unsupported application status: {new_status}")
        # Locked so two people cannot move the same application different ways at once.
        app = (
            await self._session.execute(
                select(Application)
                .where(
                    Application.id == application_id,
                    Application.organization_id == self._scope.organization_id,
                )
                .with_for_update()
            )
        ).scalar_one_or_none()
        if app is None:
            raise LookupError("Application not found")
        old_status = app.status
        if expected is not None and old_status != expected:
            raise ValueError("The status changed in the meantime. Please ask again.")
        if new_status == old_status:
            return {"id": str(app.id), "status": old_status}
        if new_status not in next_statuses(old_status):
            raise ValueError(refusal(old_status, new_status))
        app.status = new_status
        await self._session.flush()
        await self._audit.log(
            actor_type="internal",
            actor_id=self._actor.user_id,
            action="application.status_updated",
            resource_type="application",
            resource_id=str(app.id),
            metadata={"from": old_status, "to": new_status},
        )
        return {"id": str(app.id), "status": app.status}
