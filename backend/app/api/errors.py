"""One place that turns domain errors into HTTP responses."""

from collections.abc import Iterator
from contextlib import contextmanager
from typing import Annotated

from fastapi import Depends, HTTPException, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import require_roles
from app.core.tenancy import Role, UserContext
from app.db.session import get_db_session

Session = Annotated[AsyncSession, Depends(get_db_session, scope="function")]
Recruiter = Annotated[UserContext, Depends(require_roles(Role.ADMIN, Role.RECRUITER))]
Interviewer = Annotated[UserContext, Depends(require_roles(Role.INTERVIEWER))]


@contextmanager
def domain_errors() -> Iterator[None]:
    try:
        yield
    except LookupError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
