import asyncio
import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.responses import JSONResponse
from sqlalchemy.exc import IntegrityError, InterfaceError, OperationalError

from app.core import tracing
from app.core.agent_client import AgentError
from app.core.config import get_settings
from app.core.memo import clear_all_caches, clear_data_caches
from app.core.providers import build_storage_provider
from app.core.rate_limit import add_rate_limits
from app.core.security import Argon2PasswordHasher
from app.db.seed import seed_default_organization_and_admin
from app.db.session import get_session_factory, init_engine, keep_pool_warm, warm_pool
from app.modules.applications.router import router as applications_router
from app.modules.assistant.router import router as assistant_router
from app.modules.audit.router import router as audit_router
from app.modules.auth.router import router as auth_router
from app.modules.communications.router import router as communications_router
from app.modules.demo.guard import add_demo_guard
from app.modules.demo.router import router as demo_router
from app.modules.evaluation.router import router as evaluation_router
from app.modules.hiring.router import router as hiring_router
from app.modules.integrations.email import build_email_sender
from app.modules.interviews.router import router as interviews_router
from app.modules.jobs.router import router as jobs_router
from app.modules.matching.router import router as matching_router
from app.modules.messaging.service import retry_failed
from app.modules.messaging.unsubscribe import unsubscribe_links
from app.modules.offers.router import router as offers_router
from app.modules.offers.service import expire_offers
from app.modules.organizations.router import router as organizations_router
from app.modules.reports.router import router as reports_router
from app.modules.talent.router import router as talent_router
from app.modules.talent.service import erase_inactive_candidates
from app.modules.users.router import router as users_router

logger = logging.getLogger("hireflow.api")


async def maintenance(settings) -> None:
    """Every 15 minutes: retry failed emails and close offers that ran out."""
    while True:
        try:
            factory = get_session_factory()
            await retry_failed(
                factory, build_email_sender(settings), unsubscribe_links(settings)
            )
            if await expire_offers(factory):
                clear_data_caches()
        except Exception:
            logger.exception("Scheduled maintenance failed")
        await asyncio.sleep(15 * 60)


async def erase_inactive_daily(settings) -> None:
    """Erase candidates inactive for a year, at startup and then once a day."""
    while True:
        try:
            erased = await erase_inactive_candidates(
                get_session_factory(), build_storage_provider(settings)
            )
            if erased:
                clear_data_caches()
                logger.info("Erased %d inactive candidate(s)", erased)
        except Exception:
            logger.exception("Inactive candidate cleanup failed")
        await asyncio.sleep(24 * 60 * 60)


@asynccontextmanager
async def lifespan(app: FastAPI):
    settings = get_settings()
    init_engine(settings)
    tracing.configure(settings)
    background: list[asyncio.Task] = []
    # The demo has its own sample data and does no background work.
    if settings.app_env != "test" and not settings.demo_mode:
        factory = get_session_factory()
        try:
            async with factory() as session:
                await seed_default_organization_and_admin(
                    session,
                    settings=settings,
                    hasher=Argon2PasswordHasher(),
                )
                await session.commit()
        except Exception:
            # Allow app startup even if DB isn't migrated yet during build/health probes
            logger.exception("Startup seeding skipped")
        await warm_pool()
        background = [
            asyncio.create_task(keep_pool_warm()),
            asyncio.create_task(erase_inactive_daily(settings)),
            asyncio.create_task(maintenance(settings)),
        ]
    yield
    for task in background:
        task.cancel()
    tracing.shutdown()  # sends spans still waiting


def create_app() -> FastAPI:
    settings = get_settings()
    app = FastAPI(
        title="HireFlow API",
        version="0.1.0",
        description="HireFlow Recruitment Platform (Version 1)",
        lifespan=lifespan,
    )
    clear_all_caches()

    @app.middleware("http")
    async def invalidate_cache_on_write(request: Request, call_next):
        response = await call_next(request)
        if request.method not in ("GET", "HEAD", "OPTIONS") and response.status_code < 400:
            clear_data_caches()
        return response

    @app.exception_handler(AgentError)
    async def agent_unavailable(_request: Request, exc: AgentError) -> JSONResponse:
        logger.error("Agent backend call failed: %s", exc)
        return JSONResponse(
            status_code=502,
            content={"detail": "The AI assistant is unavailable right now. Please try again."},
        )

    @app.exception_handler(IntegrityError)
    async def duplicate_record(_request: Request, _exc: IntegrityError) -> JSONResponse:
        return JSONResponse(
            status_code=409, content={"detail": "This record already exists. Please refresh."}
        )

    async def database_unavailable(_request: Request, exc: Exception) -> JSONResponse:
        logger.error("Database unavailable: %s", type(exc).__name__)
        return JSONResponse(
            status_code=503,
            content={"detail": "The database is not reachable right now. Please try again."},
        )

    for error in (OperationalError, InterfaceError, ConnectionError, TimeoutError, OSError):
        app.add_exception_handler(error, database_unavailable)

    # Added before CORS, so a refused request still carries the headers the browser needs.
    add_demo_guard(app, lambda: app.dependency_overrides.get(get_settings, get_settings)())
    add_rate_limits(
        app, lambda: app.dependency_overrides.get(get_settings, get_settings)()
    )
    app.add_middleware(GZipMiddleware, minimum_size=800)
    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.cors_origin_list,
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    @app.get("/health")
    async def health() -> dict[str, str]:
        return {"status": "ok", "service": "hireflow-api"}

    app.include_router(auth_router)
    app.include_router(demo_router)
    app.include_router(organizations_router)
    app.include_router(users_router)
    app.include_router(jobs_router)
    app.include_router(assistant_router)
    app.include_router(applications_router)
    app.include_router(matching_router)
    app.include_router(reports_router)
    app.include_router(talent_router)
    app.include_router(communications_router)
    app.include_router(evaluation_router)
    app.include_router(interviews_router)
    app.include_router(offers_router)
    app.include_router(hiring_router)
    app.include_router(audit_router)
    return app


app = create_app()
