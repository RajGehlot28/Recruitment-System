"""Ranks a job's applicants against its requirements, with evidence per requirement.

Decision support only: nothing here changes an application.
"""

import asyncio
import hashlib
import json
import logging
from dataclasses import dataclass
from uuid import UUID

import httpx
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.agent_client import AgentClient, AgentError
from app.core.tenancy import UserContext
from app.db.models import Application, Candidate, Document, Job, MatchAssessment
from app.db.repository import TenantScopedRepository
from app.modules.audit.service import AuditService
from app.modules.matching.schemas import CandidateMatch, RankingResponse
from app.modules.matching.scoring import (
    build_requirements,
    prepare_resume,
    summarise,
    verify_assessments,
)

logger = logging.getLogger("hireflow.matching")

# Applications that are over are not ranked.
_CLOSED_STATUSES = ("withdrawn", "rejected", "offer_declined", "revoked")
MAX_PER_RUN = 20
_CONCURRENCY = 3


@dataclass
class _Applicant:
    application_id: UUID
    name: str
    status: str
    resume: str
    flags: list[str]
    input_hash: str
    saved: MatchAssessment | None

    @property
    def state(self) -> str:
        if not self.resume.strip():
            return "no_resume"
        if self.saved is None:
            return "not_assessed"
        return "assessed" if self.saved.input_hash == self.input_hash else "outdated"


class MatchingService:
    def __init__(self, session: AsyncSession, actor: UserContext) -> None:
        self._session = session
        self._actor = actor
        self._scope = actor.tenant_scope
        self._jobs = TenantScopedRepository(session, self._scope, Job)
        self._assessments = TenantScopedRepository(session, self._scope, MatchAssessment)
        self._audit = AuditService(session, self._scope)

    async def _load(
        self, job_id: UUID, include_closed: bool = False
    ) -> tuple[Job, list[dict], list[_Applicant]]:
        job = await self._jobs.get_by_id(job_id)
        if job is None:
            raise LookupError("Job not found")
        requirements = build_requirements(job.requirements or {})
        org = self._scope.organization_id
        rows = (
            await self._session.execute(
                select(Application, Candidate, Document, MatchAssessment)
                .join(Candidate, Candidate.id == Application.candidate_id)
                .outerjoin(Document, Document.id == Application.resume_document_id)
                .outerjoin(
                    MatchAssessment,
                    (MatchAssessment.application_id == Application.id)
                    & (MatchAssessment.organization_id == org),
                )
                .where(
                    Application.organization_id == org,
                    Application.job_id == job.id,
                    Application.status.not_in(() if include_closed else _CLOSED_STATUSES),
                )
                .order_by(Application.applied_at)
            )
        ).all()
        applicants = []
        for app, candidate, document, saved in rows:
            name = (app.applicant_snapshot or {}).get("full_name") or candidate.full_name
            resume, flags = prepare_resume((document and document.extracted_text) or "", name)
            fingerprint = json.dumps([requirements, resume], sort_keys=True)
            applicants.append(
                _Applicant(
                    application_id=app.id,
                    name=name,
                    status=app.status,
                    resume=resume,
                    flags=flags,
                    input_hash=hashlib.sha256(fingerprint.encode()).hexdigest(),
                    saved=saved,
                )
            )
        return job, requirements, applicants

    @staticmethod
    def _view(job: Job, requirements: list[dict], applicants: list[_Applicant]) -> RankingResponse:
        entries: list[tuple[tuple, CandidateMatch]] = []
        for applicant in applicants:
            match = CandidateMatch(
                application_id=applicant.application_id,
                candidate_name=applicant.name,
                status=applicant.status,
                state=applicant.state,
                flags=applicant.flags,
            )
            order = (1, 0, 0)
            # Outdated results are not ranked against current ones.
            if match.state == "assessed":
                saved = applicant.saved
                totals = summarise(saved.results)
                order = (0, -totals.pop("must_points"), -totals["score"])
                match = CandidateMatch.model_validate(
                    {
                        **match.model_dump(),
                        **totals,
                        "results": saved.results,
                        "model": saved.model,
                        "assessed_at": saved.updated_at,
                    }
                )
            entries.append((order, match))
        entries.sort(key=lambda entry: entry[0])  # ties keep the order of applying
        candidates = [match for _, match in entries]
        for rank, match in enumerate((m for m in candidates if m.state == "assessed"), start=1):
            match.rank = rank
        return RankingResponse(
            job_id=job.id,
            job_title=job.title,
            requirement_count=len(requirements),
            candidates=candidates,
        )

    async def get_ranking(self, job_id: UUID, *, include_closed: bool = False) -> RankingResponse:
        return self._view(*await self._load(job_id, include_closed))

    async def rank(self, job_id: UUID, agent: AgentClient) -> RankingResponse:
        """Assess applicants that are new or outdated, then return the ranking."""
        job, requirements, applicants = await self._load(job_id)
        if not requirements:
            raise ValueError(
                "This job has no requirements to match against. Add must-have skills "
                "in the Chatbot first."
            )
        pending = [a for a in applicants if a.state in ("not_assessed", "outdated")]
        batch = pending[:MAX_PER_RUN]
        limit = asyncio.Semaphore(_CONCURRENCY)

        async def assess(applicant: _Applicant):
            async with limit:
                try:
                    return await agent.assess_match(
                        organization_id=self._scope.organization_id,
                        requirements=requirements,
                        resume_text=applicant.resume,
                    )
                except (AgentError, httpx.HTTPError, ValueError) as exc:
                    logger.warning("Assessment failed: %s", exc)
                    return None

        answers = await asyncio.gather(*(assess(a) for a in batch))
        for applicant, answer in zip(batch, answers, strict=True):
            if answer is None:
                continue
            saved = applicant.saved
            if saved is None:
                saved = MatchAssessment(application_id=applicant.application_id)
                applicant.saved = saved
                self._assessments.add_scoped(saved)
            saved.input_hash = applicant.input_hash
            saved.results = verify_assessments(
                requirements, [a.model_dump() for a in answer.assessments], applicant.resume
            )
            saved.flags = applicant.flags
            saved.model = answer.model
            saved.prompt_version = answer.prompt_version

        await self._session.flush()
        failed = sum(answer is None for answer in answers)
        await self._audit.log(
            actor_type="internal",
            actor_id=self._actor.user_id,
            action="matching.ranked",
            resource_type="job",
            resource_id=str(job.id),
            metadata={"assessed": len(batch) - failed, "failed": failed},
        )
        view = self._view(job, requirements, applicants)
        view.failed = failed
        view.remaining = len(pending) - len(batch)
        return view
