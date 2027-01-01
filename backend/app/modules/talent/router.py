from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import get_storage_provider, require_roles
from app.core.interfaces import StorageProvider
from app.core.tenancy import Role, UserContext
from app.db.session import get_db_session
from app.modules.talent.schemas import CandidateListResponse
from app.modules.talent.service import TalentService

router = APIRouter(tags=["talent"])

Session = Annotated[AsyncSession, Depends(get_db_session, scope="function")]
Staff = Annotated[UserContext, Depends(require_roles(Role.ADMIN, Role.RECRUITER))]
Admin = Annotated[UserContext, Depends(require_roles(Role.ADMIN))]
Storage = Annotated[StorageProvider, Depends(get_storage_provider)]


def _not_found(exc: LookupError) -> HTTPException:
    return HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc))


def _refused(exc: ValueError) -> HTTPException:
    return HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc))


@router.get("/api/v1/talent/candidates", response_model=CandidateListResponse)
async def list_candidates(
    session: Session, user: Staff, q: Annotated[str, Query(max_length=100)] = ""
) -> CandidateListResponse:
    return await TalentService(session, user).list_candidates(q)


@router.post("/api/v1/talent/candidates/{candidate_id}/erase")
async def erase_candidate(
    candidate_id: UUID, session: Session, user: Admin, storage: Storage
) -> dict[str, str]:
    try:
        await TalentService(session, user).erase(candidate_id, storage, reason="request")
    except LookupError as exc:
        raise _not_found(exc) from exc
    except ValueError as exc:
        raise _refused(exc) from exc
    return {"status": "erased"}
