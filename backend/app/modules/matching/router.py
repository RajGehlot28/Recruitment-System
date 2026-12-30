from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import get_agent_client, require_roles
from app.core.agent_client import AgentClient
from app.core.tenancy import Role, UserContext
from app.db.session import get_db_session
from app.modules.matching.schemas import RankingResponse
from app.modules.matching.service import MatchingService

router = APIRouter(tags=["matching"])


@router.get("/api/v1/jobs/{job_id}/ranking", response_model=RankingResponse)
async def get_ranking(
    job_id: UUID,
    session: Annotated[AsyncSession, Depends(get_db_session, scope="function")],
    user: Annotated[UserContext, Depends(require_roles(Role.ADMIN, Role.RECRUITER))],
) -> RankingResponse:
    try:
        return await MatchingService(session, user).get_ranking(job_id)
    except LookupError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc


@router.post("/api/v1/jobs/{job_id}/ranking", response_model=RankingResponse)
async def rank_applicants(
    job_id: UUID,
    session: Annotated[AsyncSession, Depends(get_db_session, scope="function")],
    user: Annotated[UserContext, Depends(require_roles(Role.ADMIN, Role.RECRUITER))],
    agent: Annotated[AgentClient, Depends(get_agent_client)],
) -> RankingResponse:
    try:
        return await MatchingService(session, user).rank(job_id, agent)
    except LookupError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
