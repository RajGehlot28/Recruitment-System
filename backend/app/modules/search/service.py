"""Hybrid search over applicants' resumes, with every result backed by a quote."""

from dataclasses import dataclass
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.agent_client import AgentClient
from app.core.tenancy import UserContext
from app.db.models import Application, Candidate, Document, Job
from app.modules.matching.scoring import prepare_resume
from app.modules.search.ranking import bm25_order

MAX_DOCUMENTS = 40
MAX_CHARACTERS = 4000


@dataclass(frozen=True)
class ResumeHit:
    application_id: UUID
    name: str
    job_title: str
    status: str
    quote: str


class ResumeSearchService:
    def __init__(self, session: AsyncSession, actor: UserContext, agent: AgentClient) -> None:
        self._session = session
        self._scope = actor.tenant_scope
        self._agent = agent

    async def search(self, query: str, job_id: UUID | None = None) -> list[ResumeHit]:
        query = " ".join(query.split())[:300]
        if len(query) < 3:
            raise ValueError("Say what to look for in the resumes.")
        rows = await self._resumes(job_id)
        if not rows:
            return []
        # Names and contact details are removed before anything reaches the model.
        texts = [
            prepare_resume(document.extracted_text or "", candidate.full_name)[0][:MAX_CHARACTERS]
            for _, candidate, _, document in rows
        ]
        order = bm25_order(query, texts)[:MAX_DOCUMENTS]
        matches = await self._agent.search_resumes(
            query=query,
            documents=[{"id": str(index), "text": texts[index]} for index in order],
        )
        hits: list[ResumeHit] = []
        for match in matches:
            found = str(match.get("id", ""))
            quote = " ".join(str(match.get("quote", "")).split())[:300]
            if not found.isdigit() or int(found) not in order:
                continue
            index = int(found)
            # A quote that is not in the resume is not evidence.
            if len(quote) < 2 or quote.lower() not in " ".join(texts[index].lower().split()):
                continue
            application, candidate, job, _ = rows[index]
            hits.append(
                ResumeHit(application.id, candidate.full_name, job.title, application.status, quote)
            )
        return hits

    async def _resumes(self, job_id: UUID | None):
        query = (
            select(Application, Candidate, Job, Document)
            .join(Candidate, Candidate.id == Application.candidate_id)
            .join(Job, Job.id == Application.job_id)
            .join(Document, Document.id == Application.resume_document_id)
            .where(Application.organization_id == self._scope.organization_id)
            .order_by(Application.applied_at.desc())
        )
        if job_id is not None:
            query = query.where(Application.job_id == job_id)
        return (await self._session.execute(query)).all()
