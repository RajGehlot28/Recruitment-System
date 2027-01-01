from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Response, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import require_roles
from app.core.tenancy import Role, UserContext
from app.db.session import get_db_session
from app.modules.reports.service import Report, ReportService

router = APIRouter(tags=["reports"])


def _download(report: Report) -> Response:
    return Response(
        content=report.content,
        media_type="application/pdf",
        headers={
            "Content-Disposition": f'attachment; filename="{report.filename}"',
            "X-Content-Type-Options": "nosniff",
            "Cache-Control": "no-store",
        },
    )


@router.get("/api/v1/applications/{application_id}/report")
async def candidate_report(
    application_id: UUID,
    session: Annotated[AsyncSession, Depends(get_db_session, scope="function")],
    user: Annotated[UserContext, Depends(require_roles(Role.ADMIN, Role.RECRUITER))],
) -> Response:
    try:
        return _download(await ReportService(session, user).candidate(application_id))
    except LookupError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc


@router.get("/api/v1/applications/{application_id}/final-report")
async def final_report(
    application_id: UUID,
    session: Annotated[AsyncSession, Depends(get_db_session, scope="function")],
    user: Annotated[UserContext, Depends(require_roles(Role.ADMIN, Role.RECRUITER))],
) -> Response:
    try:
        return _download(await ReportService(session, user).final(application_id))
    except LookupError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc


@router.get("/api/v1/jobs/{job_id}/shortlist-report")
async def shortlist_report(
    job_id: UUID,
    session: Annotated[AsyncSession, Depends(get_db_session, scope="function")],
    user: Annotated[UserContext, Depends(require_roles(Role.ADMIN, Role.RECRUITER))],
) -> Response:
    try:
        return _download(await ReportService(session, user).shortlist(job_id))
    except LookupError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
