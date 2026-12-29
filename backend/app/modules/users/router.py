from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import get_password_hasher, require_roles
from app.core.interfaces import PasswordHasher
from app.core.tenancy import Role, UserContext
from app.db.session import get_db_session
from app.modules.users.schemas import (
    CreateInternalUserRequest,
    InternalUserResponse,
    InterviewerWorkspaceResponse,
    UpdateInternalUserRequest,
)
from app.modules.users.service import UserManagementService

router = APIRouter(tags=["users"])


@router.get("/api/v1/admin/users", response_model=list[InternalUserResponse])
async def list_internal_users(
    session: Annotated[AsyncSession, Depends(get_db_session, scope="function")],
    admin: Annotated[UserContext, Depends(require_roles(Role.ADMIN))],
    hasher: Annotated[PasswordHasher, Depends(get_password_hasher)],
) -> list[InternalUserResponse]:
    return await UserManagementService(session, admin, hasher).list_users()


@router.post(
    "/api/v1/admin/users",
    response_model=InternalUserResponse,
    status_code=status.HTTP_201_CREATED,
)
async def create_internal_user(
    body: CreateInternalUserRequest,
    session: Annotated[AsyncSession, Depends(get_db_session, scope="function")],
    admin: Annotated[UserContext, Depends(require_roles(Role.ADMIN))],
    hasher: Annotated[PasswordHasher, Depends(get_password_hasher)],
) -> InternalUserResponse:
    svc = UserManagementService(session, admin, hasher)
    try:
        return await svc.create_user(body)
    except PermissionError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc


@router.patch("/api/v1/admin/users/{user_id}", response_model=InternalUserResponse)
async def update_internal_user(
    user_id: UUID,
    body: UpdateInternalUserRequest,
    session: Annotated[AsyncSession, Depends(get_db_session, scope="function")],
    admin: Annotated[UserContext, Depends(require_roles(Role.ADMIN))],
    hasher: Annotated[PasswordHasher, Depends(get_password_hasher)],
) -> InternalUserResponse:
    svc = UserManagementService(session, admin, hasher)
    try:
        return await svc.update_user(user_id, body)
    except PermissionError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    except LookupError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc


@router.get("/api/v1/interviewer/interviews", response_model=InterviewerWorkspaceResponse)
async def get_interviewer_upcoming_interviews(
    interviewer: Annotated[UserContext, Depends(require_roles(Role.INTERVIEWER))],
) -> InterviewerWorkspaceResponse:
    return InterviewerWorkspaceResponse(
        upcoming_count=0,
        past_count=0,
        upcoming_interviews=[],
        past_interviews=[],
        note="Interview scheduling, candidate resume links, and Zoom links arrive in Version 3.",
    )
