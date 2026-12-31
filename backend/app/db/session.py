import asyncio
import logging
import time
from collections.abc import AsyncIterator

from fastapi import Request
from sqlalchemy import event, exc, text
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

from app.core.config import Settings, get_settings

logger = logging.getLogger("hireflow.db")

POOL_SIZE = 5
# A connection is only pinged if it sat unused this long; pinging on every checkout
# costs one extra network round trip per request.
IDLE_PING_AFTER_SECONDS = 60
KEEPALIVE_INTERVAL_SECONDS = 45

_engine: AsyncEngine | None = None
_session_factory: async_sessionmaker[AsyncSession] | None = None
_read_session_factory: async_sessionmaker[AsyncSession] | None = None


def _ping_idle_connections(engine: AsyncEngine) -> None:
    pool = engine.sync_engine.pool

    @event.listens_for(pool, "checkin")
    def _mark_checkin(_dbapi_connection, record) -> None:
        record.info["idle_since"] = time.monotonic()

    @event.listens_for(pool, "checkout")
    def _verify_if_idle(dbapi_connection, record, _proxy) -> None:
        # The driver already knows when the server closed the socket, so this costs nothing.
        is_closed = getattr(record.driver_connection, "is_closed", None)
        if is_closed is not None and is_closed():
            raise exc.DisconnectionError()
        idle_since = record.info.get("idle_since")
        if idle_since is None or time.monotonic() - idle_since < IDLE_PING_AFTER_SECONDS:
            return
        try:
            engine.sync_engine.dialect.do_ping(dbapi_connection)
        except Exception as err:
            raise exc.DisconnectionError() from err


def init_engine(settings: Settings | None = None) -> AsyncEngine:
    global _engine, _session_factory, _read_session_factory
    cfg = settings or get_settings()
    if _engine is None:
        url = cfg.async_database_url
        pool_options = {}
        if not url.startswith("sqlite"):
            pool_options = {"pool_size": POOL_SIZE, "max_overflow": 10, "pool_recycle": 900}
        _engine = create_async_engine(url, echo=False, **pool_options)
        _ping_idle_connections(_engine)
        options = {"class_": AsyncSession, "expire_on_commit": False, "autoflush": False}
        _session_factory = async_sessionmaker(bind=_engine, **options)
        # Read-only requests skip BEGIN/COMMIT, saving two round trips each.
        _read_session_factory = async_sessionmaker(
            bind=_engine.execution_options(isolation_level="AUTOCOMMIT"), **options
        )
    return _engine


def get_session_factory() -> async_sessionmaker[AsyncSession]:
    if _session_factory is None:
        init_engine()
    assert _session_factory is not None
    return _session_factory


async def warm_pool() -> None:
    """Open (or refresh) the pooled connections so requests do not pay the connect cost."""
    engine = init_engine()

    async def _touch() -> None:
        async with engine.execution_options(isolation_level="AUTOCOMMIT").connect() as conn:
            await conn.execute(text("SELECT 1"))

    results = await asyncio.gather(*(_touch() for _ in range(POOL_SIZE)), return_exceptions=True)
    failures = [r for r in results if isinstance(r, Exception)]
    if failures:
        logger.warning("Database warm-up failed: %s", type(failures[0]).__name__)


async def keep_pool_warm() -> None:
    while True:
        await asyncio.sleep(KEEPALIVE_INTERVAL_SECONDS)
        await warm_pool()


async def get_db_session(request: Request) -> AsyncIterator[AsyncSession]:
    """Declare with scope="function" so the commit happens before the response is sent."""
    factory = get_session_factory()
    if request.method in ("GET", "HEAD"):
        assert _read_session_factory is not None
        factory = _read_session_factory
    async with factory() as session:
        try:
            yield session
            await session.commit()
        except Exception:
            await session.rollback()
            raise
