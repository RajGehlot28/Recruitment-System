from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import get_agent_client, get_public_tenant_scope, require_roles
from app.core.agent_client import AgentClient
from app.core.memo import public_jobs_cache
from app.core.tenancy import Role, TenantScope, UserContext
from app.db.session import get_db_session
from app.modules.jobs.schemas import (
    ApprovePublishRequest,
    JobCreateRequest,
    JobDescriptionGenerateRequest,
    JobDescriptionResponse,
    JobDescriptionUpsertRequest,
    JobDetailResponse,
    JobSummaryResponse,
    JobUpdateRequest,
    PublicJobResponse,
)
from app.modules.jobs.service import JobService

router = APIRouter(tags=["jobs"])


@router.get("/api/v1/public/jobs", response_model=list[PublicJobResponse])
async def list_public_jobs(
    session: Annotated[AsyncSession, Depends(get_db_session, scope="function")],
    scope: Annotated[TenantScope, Depends(get_public_tenant_scope)],
    search: str | None = Query(default=None),
    department: str | None = Query(default=None),
    location: str | None = Query(default=None),
    employment_type: str | None = Query(default=None),
) -> list[PublicJobResponse]:
    filtered = any((search, department, location, employment_type))
    if not filtered:
        cached = public_jobs_cache.get(scope.organization_id)
        if cached is not None:
            return cached
    generation = public_jobs_cache.generation
    jobs = await JobService(session, scope).list_public_jobs(
        search=search,
        department=department,
        location=location,
        employment_type=employment_type,
    )
    if not filtered:
        public_jobs_cache.set(scope.organization_id, jobs, generation)
    return jobs


@router.get("/api/v1/public/jobs/{job_id}", response_model=PublicJobResponse)
async def get_public_job(
    job_id: UUID,
    session: Annotated[AsyncSession, Depends(get_db_session, scope="function")],
    scope: Annotated[TenantScope, Depends(get_public_tenant_scope)],
) -> PublicJobResponse:
    key = (scope.organization_id, job_id)
    cached = public_jobs_cache.get(key)
    if cached is not None:
        return cached
    generation = public_jobs_cache.generation
    try:
        job = await JobService(session, scope).get_public_job(job_id)
        public_jobs_cache.set(key, job, generation)
        return job
    except LookupError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc


@router.get("/api/v1/jobs", response_model=list[JobSummaryResponse])
async def list_jobs(
    session: Annotated[AsyncSession, Depends(get_db_session, scope="function")],
    user: Annotated[UserContext, Depends(require_roles(Role.ADMIN, Role.RECRUITER))],
    status_filter: str | None = Query(default=None),
) -> list[JobSummaryResponse]:
    return await JobService(session, user.tenant_scope).list_jobs(status_filter=status_filter)


@router.post(
    "/api/v1/jobs",
    response_model=JobDetailResponse,
    status_code=status.HTTP_201_CREATED,
)
async def create_job(
    body: JobCreateRequest,
    session: Annotated[AsyncSession, Depends(get_db_session, scope="function")],
    user: Annotated[UserContext, Depends(require_roles(Role.ADMIN, Role.RECRUITER))],
) -> JobDetailResponse:
    return await JobService(session, user.tenant_scope).create_job(user, body)


@router.get("/api/v1/jobs/{job_id}", response_model=JobDetailResponse)
async def get_job_detail(
    job_id: UUID,
    session: Annotated[AsyncSession, Depends(get_db_session, scope="function")],
    user: Annotated[UserContext, Depends(require_roles(Role.ADMIN, Role.RECRUITER))],
) -> JobDetailResponse:
    try:
        return await JobService(session, user.tenant_scope).get_job_detail(job_id)
    except LookupError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc


@router.patch("/api/v1/jobs/{job_id}", response_model=JobDetailResponse)
async def update_job(
    job_id: UUID,
    body: JobUpdateRequest,
    session: Annotated[AsyncSession, Depends(get_db_session, scope="function")],
    user: Annotated[UserContext, Depends(require_roles(Role.ADMIN, Role.RECRUITER))],
) -> JobDetailResponse:
    try:
        return await JobService(session, user.tenant_scope).update_job(user, job_id, body)
    except LookupError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc


@router.put("/api/v1/jobs/{job_id}/jd", response_model=JobDescriptionResponse)
async def upsert_latest_jd(
    job_id: UUID,
    body: JobDescriptionUpsertRequest,
    session: Annotated[AsyncSession, Depends(get_db_session, scope="function")],
    user: Annotated[UserContext, Depends(require_roles(Role.ADMIN, Role.RECRUITER))],
) -> JobDescriptionResponse:
    try:
        return await JobService(session, user.tenant_scope).upsert_latest_jd(
            actor=user,
            job_id=job_id,
            title=body.title,
            content_markdown=body.content_markdown,
        )
    except LookupError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc


@router.post("/api/v1/jobs/{job_id}/jd/generate", response_model=JobDescriptionResponse)
async def generate_latest_jd(
    job_id: UUID,
    body: JobDescriptionGenerateRequest,
    session: Annotated[AsyncSession, Depends(get_db_session, scope="function")],
    user: Annotated[UserContext, Depends(require_roles(Role.ADMIN, Role.RECRUITER))],
    agent: Annotated[AgentClient, Depends(get_agent_client)],
) -> JobDescriptionResponse:
    try:
        return await JobService(session, user.tenant_scope).generate_jd_with_llm(
            actor=user,
            job_id=job_id,
            agent=agent,
            extra_instructions=body.extra_instructions,
        )
    except LookupError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc


@router.post("/api/v1/jobs/{job_id}/approve-publish", response_model=JobDetailResponse)
async def approve_and_publish_job(
    job_id: UUID,
    body: ApprovePublishRequest,
    session: Annotated[AsyncSession, Depends(get_db_session, scope="function")],
    user: Annotated[UserContext, Depends(require_roles(Role.ADMIN, Role.RECRUITER))],
) -> JobDetailResponse:
    try:
        return await JobService(session, user.tenant_scope).approve_jd_and_publish(
            actor=user,
            job_id=job_id,
            publish_now=body.publish_now,
        )
    except LookupError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
