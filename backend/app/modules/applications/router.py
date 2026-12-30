from typing import Annotated
from uuid import UUID

from fastapi import (
    APIRouter,
    BackgroundTasks,
    Depends,
    File,
    HTTPException,
    Response,
    UploadFile,
    status,
)
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.api.deps import (
    get_agent_client,
    get_background_session_factory,
    get_storage_provider,
    require_candidate,
    require_roles,
)
from app.core.agent_client import AgentClient
from app.core.config import Settings, get_settings
from app.core.interfaces import StorageProvider
from app.core.tenancy import Role, UserContext
from app.db.session import get_db_session
from app.modules.applications.schemas import (
    ApplicationCreateRequest,
    ApplicationStatusUpdateRequest,
    CandidateApplicationResponse,
    CandidateProfileResponse,
    CandidateProfileUpdateRequest,
    ConsentRecordResponse,
    DocumentResponse,
    FutureConsentUpdateRequest,
    RecruiterApplicationResponse,
)
from app.modules.applications.service import CandidatePortalService, RecruiterApplicationService
from app.modules.documents.parsers import ResumeValidationError
from app.modules.documents.service import DocumentService, finish_resume_upload

router = APIRouter(tags=["applications"])


@router.get("/api/v1/candidate/profile", response_model=CandidateProfileResponse)
async def get_candidate_profile(
    session: Annotated[AsyncSession, Depends(get_db_session, scope="function")],
    candidate: Annotated[UserContext, Depends(require_candidate)],
) -> CandidateProfileResponse:
    return await CandidatePortalService(session, candidate).get_profile()


@router.patch("/api/v1/candidate/profile", response_model=CandidateProfileResponse)
async def update_candidate_profile(
    body: CandidateProfileUpdateRequest,
    session: Annotated[AsyncSession, Depends(get_db_session, scope="function")],
    candidate: Annotated[UserContext, Depends(require_candidate)],
) -> CandidateProfileResponse:
    return await CandidatePortalService(session, candidate).update_profile(body)


@router.get("/api/v1/candidate/resumes", response_model=list[DocumentResponse])
async def list_candidate_resumes(
    session: Annotated[AsyncSession, Depends(get_db_session, scope="function")],
    candidate: Annotated[UserContext, Depends(require_candidate)],
) -> list[DocumentResponse]:
    return await CandidatePortalService(session, candidate).list_resumes()


@router.post(
    "/api/v1/candidate/resumes",
    response_model=DocumentResponse,
    status_code=status.HTTP_201_CREATED,
)
async def upload_candidate_resume(
    file: Annotated[UploadFile, File(...)],
    background: BackgroundTasks,
    session: Annotated[AsyncSession, Depends(get_db_session, scope="function")],
    candidate: Annotated[UserContext, Depends(require_candidate)],
    storage: Annotated[StorageProvider, Depends(get_storage_provider)],
    agent: Annotated[AgentClient, Depends(get_agent_client)],
    settings: Annotated[Settings, Depends(get_settings)],
    session_factory: Annotated[
        async_sessionmaker[AsyncSession], Depends(get_background_session_factory)
    ],
) -> DocumentResponse:
    profile = await CandidatePortalService(session, candidate).get_profile()
    data = await file.read(settings.max_resume_bytes + 1)

    doc_svc = DocumentService(session, candidate.tenant_scope, storage, settings)
    try:
        doc, replaced_keys = await doc_svc.upload_resume(
            candidate_id=profile.candidate_id,
            actor_type="candidate",
            actor_id=candidate.user_id,
            filename=file.filename or "resume.pdf",
            mime_type=file.content_type or "",
            data=data,
        )
    except ResumeValidationError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc

    background.add_task(
        finish_resume_upload,
        session_factory,
        candidate.tenant_scope,
        storage,
        agent,
        doc.id,
        replaced_keys,
    )
    return DocumentResponse(
        id=doc.id,
        candidate_id=doc.candidate_id,
        filename=doc.filename,
        mime_type=doc.mime_type,
        file_size_bytes=doc.file_size_bytes,
        parse_status=doc.parse_status,
        parse_error=doc.parse_error,
        structured_data=doc.structured_data,
        created_at=doc.created_at,
    )


@router.get("/api/v1/candidate/applications", response_model=list[CandidateApplicationResponse])
async def list_my_applications(
    session: Annotated[AsyncSession, Depends(get_db_session, scope="function")],
    candidate: Annotated[UserContext, Depends(require_candidate)],
) -> list[CandidateApplicationResponse]:
    return await CandidatePortalService(session, candidate).list_my_applications()


@router.post(
    "/api/v1/candidate/applications",
    response_model=CandidateApplicationResponse,
    status_code=status.HTTP_201_CREATED,
)
async def submit_application(
    body: ApplicationCreateRequest,
    session: Annotated[AsyncSession, Depends(get_db_session, scope="function")],
    candidate: Annotated[UserContext, Depends(require_candidate)],
) -> CandidateApplicationResponse:
    svc = CandidatePortalService(session, candidate)
    try:
        return await svc.apply_to_job(body)
    except LookupError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc


@router.post("/api/v1/candidate/applications/{application_id}/withdraw")
async def withdraw_application(
    application_id: UUID,
    session: Annotated[AsyncSession, Depends(get_db_session, scope="function")],
    candidate: Annotated[UserContext, Depends(require_candidate)],
) -> dict[str, str]:
    try:
        return await CandidatePortalService(session, candidate).withdraw_application(
            application_id
        )
    except LookupError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc


@router.post("/api/v1/candidate/applications/{application_id}/decline-offer")
async def decline_offer(
    application_id: UUID,
    session: Annotated[AsyncSession, Depends(get_db_session, scope="function")],
    candidate: Annotated[UserContext, Depends(require_candidate)],
) -> dict[str, str]:
    try:
        return await CandidatePortalService(session, candidate).decline_offer(application_id)
    except LookupError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc


@router.get("/api/v1/candidate/consents", response_model=list[ConsentRecordResponse])
async def list_candidate_consents(
    session: Annotated[AsyncSession, Depends(get_db_session, scope="function")],
    candidate: Annotated[UserContext, Depends(require_candidate)],
) -> list[ConsentRecordResponse]:
    return await CandidatePortalService(session, candidate).list_consents()


@router.post(
    "/api/v1/candidate/consents/future-recruitment",
    response_model=ConsentRecordResponse,
)
async def update_future_recruitment_consent(
    body: FutureConsentUpdateRequest,
    session: Annotated[AsyncSession, Depends(get_db_session, scope="function")],
    candidate: Annotated[UserContext, Depends(require_candidate)],
) -> ConsentRecordResponse:
    return await CandidatePortalService(session, candidate).set_future_recruitment_consent(
        body.granted
    )


@router.get(
    "/api/v1/jobs/{job_id}/applications",
    response_model=list[RecruiterApplicationResponse],
)
async def list_job_applications(
    job_id: UUID,
    session: Annotated[AsyncSession, Depends(get_db_session, scope="function")],
    user: Annotated[UserContext, Depends(require_roles(Role.ADMIN, Role.RECRUITER))],
) -> list[RecruiterApplicationResponse]:
    try:
        return await RecruiterApplicationService(session, user).list_job_applications(job_id)
    except LookupError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc


@router.get("/api/v1/applications/{application_id}/resume")
async def download_application_resume(
    application_id: UUID,
    session: Annotated[AsyncSession, Depends(get_db_session, scope="function")],
    user: Annotated[UserContext, Depends(require_roles(Role.ADMIN, Role.RECRUITER))],
    storage: Annotated[StorageProvider, Depends(get_storage_provider)],
) -> Response:
    try:
        doc = await RecruiterApplicationService(session, user).get_resume(application_id)
        data = await storage.get_object(
            organization_id=user.organization_id, storage_key=doc.storage_key
        )
    except (LookupError, FileNotFoundError) as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Resume file is not available"
        ) from exc
    return Response(
        content=data,
        media_type=doc.mime_type,
        headers={
            "Content-Disposition": f'attachment; filename="{doc.filename}"',
            "X-Content-Type-Options": "nosniff",
            "Cache-Control": "no-store",
        },
    )


@router.patch("/api/v1/applications/{application_id}/status")
async def update_application_status(
    application_id: UUID,
    body: ApplicationStatusUpdateRequest,
    session: Annotated[AsyncSession, Depends(get_db_session, scope="function")],
    user: Annotated[UserContext, Depends(require_roles(Role.ADMIN, Role.RECRUITER))],
) -> dict[str, str]:
    try:
        return await RecruiterApplicationService(session, user).update_status(
            application_id, body.status
        )
    except LookupError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
