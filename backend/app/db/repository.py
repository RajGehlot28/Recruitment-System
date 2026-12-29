from typing import Generic, TypeVar
from uuid import UUID

from sqlalchemy import Select, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.tenancy import TenantScope
from app.db.base import Base

TModel = TypeVar("TModel", bound=Base)


class TenantScopedRepository(Generic[TModel]):
    """
    Central data-access guard enforcing organization_id scoping on every query and insert.
    Never accepts organization_id from client parameters; always derives it from TenantScope.
    """

    def __init__(self, session: AsyncSession, scope: TenantScope, model: type[TModel]) -> None:
        self._session = session
        self._scope = scope
        self._model = model

    @property
    def organization_id(self) -> UUID:
        return self._scope.organization_id

    @property
    def session(self) -> AsyncSession:
        return self._session

    def scoped_select(self) -> Select[tuple[TModel]]:
        return select(self._model).where(
            self._model.organization_id == self._scope.organization_id  # type: ignore[attr-defined]
        )

    async def get_by_id(self, entity_id: UUID) -> TModel | None:
        stmt = self.scoped_select().where(
            self._model.id == entity_id  # type: ignore[attr-defined]
        )
        res = await self._session.execute(stmt)
        return res.scalar_one_or_none()

    async def list_all(self, *, limit: int = 100, offset: int = 0) -> list[TModel]:
        stmt = self.scoped_select().limit(limit).offset(offset)
        res = await self._session.execute(stmt)
        return list(res.scalars().all())

    def add_scoped(self, entity: TModel) -> TModel:
        entity.organization_id = self._scope.organization_id  # type: ignore[attr-defined]
        self._session.add(entity)
        return entity
