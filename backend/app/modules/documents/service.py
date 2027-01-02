import asyncio
import hashlib
import logging
from uuid import UUID, uuid4

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.agent_client import AgentClient
from app.core.config import Settings
from app.core.interfaces import StorageProvider
from app.core.prompt_guard import check_document
from app.core.tenancy import TenantScope
from app.db.models import Candidate, Document
from app.db.repository import TenantScopedRepository
from app.modules.audit.service import AuditService
from app.modules.documents.parsers import parse_document_bytes, validate_resume_file
from app.modules.matching.scoring import prepare_resume
from app.modules.security.events import DOCUMENT_FLAGGED

logger = logging.getLogger("hireflow.documents")


class DocumentService:
    """
    Handles secure, org-scoped resume uploads and untrusted PDF/DOCX parsing.
    Maintains ONLY the latest resume record per candidate.
    """

    def __init__(
        self,
        session: AsyncSession,
        scope: TenantScope,
        storage: StorageProvider,
        settings: Settings,
    ) -> None:
        self._session = session
        self._scope = scope
        self._storage = storage
        self._settings = settings
        self._doc_repo = TenantScopedRepository(session, scope, Document)
        self._cand_repo = TenantScopedRepository(session, scope, Candidate)
        self._audit = AuditService(session, scope)

    async def upload_resume(
        self,
        *,
        candidate_id: UUID,
        actor_type: str,
        actor_id: UUID,
        filename: str,
        mime_type: str,
        data: bytes,
    ) -> tuple[Document, list[str]]:
        """Save the file. Returns the record and the storage keys it replaced."""
        candidate = await self._cand_repo.get_by_id(candidate_id)
        if candidate is None:
            raise LookupError("Candidate profile not found")

        safe_name = validate_resume_file(
            filename=filename,
            mime_type=mime_type,
            data=data,
            max_bytes=self._settings.max_resume_bytes,
        )
        sha256 = hashlib.sha256(data).hexdigest()
        relative_path = f"resumes/{candidate.id}/{uuid4()}_{safe_name}"
        storage_key = await self._storage.put_object(
            organization_id=self._scope.organization_id,
            relative_path=relative_path,
            data=data,
            content_type=mime_type or "application/octet-stream",
        )

        # Keep only the single latest resume record per candidate
        existing_docs = (
            await self._session.execute(
                self._doc_repo.scoped_select()
                .where(Document.candidate_id == candidate.id)
                .order_by(Document.updated_at.desc())
            )
        ).scalars().all()

        old_keys: list[str] = []
        # Data read from the previous file must not describe the new one.
        candidate.parsed_profile = {}

        if existing_docs:
            doc = existing_docs[0]
            old_keys = [d.storage_key for d in existing_docs]
            doc.storage_key = storage_key
            doc.filename = safe_name
            doc.mime_type = mime_type or "application/octet-stream"
            doc.file_size_bytes = len(data)
            doc.sha256 = sha256
            doc.parse_status = "pending"
            doc.parse_error = None
            doc.extracted_text = None
            doc.structured_data = {}

            for stale in existing_docs[1:]:
                await self._session.delete(stale)

        else:
            doc = Document(
                candidate_id=candidate.id,
                storage_key=storage_key,
                filename=safe_name,
                mime_type=mime_type or "application/octet-stream",
                file_size_bytes=len(data),
                sha256=sha256,
                parse_status="pending",
                structured_data={},
            )
            self._doc_repo.add_scoped(doc)

        await self._session.flush()

        await self._audit.log(
            actor_type=actor_type,
            actor_id=actor_id,
            action="document.resume_uploaded",
            resource_type="document",
            resource_id=str(doc.id),
            metadata={"candidate_id": str(candidate.id), "sha256": sha256},
        )
        return doc, old_keys


async def finish_resume_upload(
    session_factory: async_sessionmaker[AsyncSession],
    scope: TenantScope,
    storage: StorageProvider,
    agent: AgentClient,
    document_id: UUID,
    replaced_keys: list[str],
) -> None:
    """Runs after the upload is committed: drop old files, then read the new one."""
    for key in replaced_keys:
        try:
            await storage.delete_object(organization_id=scope.organization_id, storage_key=key)
        except Exception:
            logger.warning("Could not delete replaced resume for document %s", document_id)
    await parse_resume(session_factory, scope, storage, agent, document_id)


async def parse_resume(
    session_factory: async_sessionmaker[AsyncSession],
    scope: TenantScope,
    storage: StorageProvider,
    agent: AgentClient,
    document_id: UUID,
) -> None:
    """Extract structured data without holding a database connection during the AI call."""
    async with session_factory() as session:
        doc = await TenantScopedRepository(session, scope, Document).get_by_id(document_id)
        if doc is None:
            return
        storage_key, filename, mime_type = doc.storage_key, doc.filename, doc.mime_type
        owner = await TenantScopedRepository(session, scope, Candidate).get_by_id(doc.candidate_id)
        owner_name = owner.full_name if owner else ""

    extracted_text: str | None = None
    structured: dict = {}
    error: str | None = None
    try:
        raw = await storage.get_object(
            organization_id=scope.organization_id, storage_key=storage_key
        )
        extracted_text = await asyncio.to_thread(parse_document_bytes, mime_type, filename, raw)
        if not extracted_text:
            error = "No readable text was found in this file."
        else:
            result = await agent.extract_resume(
                organization_id=scope.organization_id,
                document_id=document_id,
                extracted_text=prepare_resume(extracted_text, owner_name)[0],
            )
            structured = result.model_dump()
    except Exception:
        logger.exception("Resume parsing failed for document %s", document_id)
        error = "Details could not be read automatically. The file is still attached."

    async with session_factory() as session:
        doc = await TenantScopedRepository(session, scope, Document).get_by_id(document_id)
        if doc is None or doc.storage_key != storage_key:
            return  # A newer upload replaced this file while it was being read.
        doc.extracted_text = extracted_text
        doc.structured_data = structured
        doc.parse_status = "failed" if error else "completed"
        doc.parse_error = error
        attack = check_document(extracted_text or "")
        if attack:
            # Kept and processed as usual; the recruiter is told not to trust it blindly.
            await AuditService(session, scope).log(
                actor_type="system",
                actor_id=None,
                action=DOCUMENT_FLAGGED,
                resource_type="document",
                resource_id=str(document_id),
                metadata={"kind": attack},
            )
        if not error:
            candidate = await TenantScopedRepository(session, scope, Candidate).get_by_id(
                doc.candidate_id
            )
            if candidate is not None:
                candidate.parsed_profile = structured
        await session.commit()
