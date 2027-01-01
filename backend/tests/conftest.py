import os
from collections.abc import AsyncIterator
from pathlib import Path
from uuid import uuid4

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import event
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

# Set test environment BEFORE importing app settings
os.environ.setdefault("APP_ENV", "test")
os.environ.setdefault("LLM_PROVIDER", "mock")
os.environ.setdefault("STORAGE_BACKEND", "local")
os.environ.setdefault("JWT_SECRET_KEY", "test-secret-key-at-least-32-characters-long")

# Tests must never reach a developer's real database or outside services. These are set
# outright (not as defaults) because they take priority over anything in .env.
os.environ["DATABASE_URL"] = os.environ.get("TEST_DATABASE_URL", "sqlite+aiosqlite:///:memory:")
for _name in (
    "SMTP_HOST",
    "SMTP_USER",
    "SMTP_PASSWORD",
    "IMAP_HOST",
    "LANGFUSE_PUBLIC_KEY",
    "LANGFUSE_SECRET_KEY",
    "EMAIL_FROM",
    "GOOGLE_SERVICE_ACCOUNT_FILE",
    "GOOGLE_CALENDAR_ID",
    "GOOGLE_SHEET_ID",
    "ZOOM_ACCOUNT_ID",
    "ZOOM_CLIENT_ID",
    "ZOOM_CLIENT_SECRET",
    "GEMINI_API_KEY",
):
    os.environ[_name] = ""

from app.api.deps import (  # noqa: E402
    get_agent_client,
    get_background_session_factory,
    get_cache_provider,
    get_password_hasher,
    get_storage_provider,
)
from app.core.agent_client import EmbeddedAgentClient  # noqa: E402
from app.core.config import Settings, get_settings  # noqa: E402
from app.core.providers import (  # noqa: E402
    InMemoryCacheProvider,
    LocalStorageProvider,
)
from app.core.security import Argon2PasswordHasher, create_jwt_token  # noqa: E402
from app.core.tenancy import Role  # noqa: E402
from app.db.base import Base  # noqa: E402
from app.db.models import (  # noqa: E402
    Candidate,
    CandidateAccount,
    Job,
    JobDescription,
    Organization,
    OrganizationSettings,
    User,
    UserRole,
)
from app.db.seed import seed_default_organization_and_admin  # noqa: E402
from app.db.session import get_db_session  # noqa: E402
from app.main import create_app  # noqa: E402


@pytest.fixture
def test_settings(tmp_path: Path) -> Settings:
    return Settings(
        app_env="test",
        database_url=os.environ.get(
            "TEST_DATABASE_URL",
            f"sqlite+aiosqlite:///{tmp_path / 'test_hireflow.db'}",
        ),
        agent_backend_mode="embedded",
        llm_provider="mock",
        storage_backend="local",
        local_storage_path=str(tmp_path / "storage"),
        jwt_secret_key="test-secret-key-at-least-32-characters-long",
        cookie_secure=False,
    )


@pytest.fixture
async def db_session_factory(test_settings: Settings):
    engine = create_async_engine(test_settings.database_url, echo=False)
    if test_settings.database_url.startswith("sqlite"):
        @event.listens_for(engine.sync_engine, "connect")
        def _set_sqlite_pragma(dbapi_connection, _connection_record):
            cursor = dbapi_connection.cursor()
            cursor.execute("PRAGMA foreign_keys=ON")
            cursor.close()

    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.drop_all)
        await conn.run_sync(Base.metadata.create_all)

    factory = async_sessionmaker(bind=engine, class_=AsyncSession, expire_on_commit=False)
    yield factory
    await engine.dispose()


@pytest.fixture
async def seeded_orgs(db_session_factory, test_settings: Settings) -> dict:
    """Seeds Org 1 (default hireflow) AND Org 2 (isolated second org for cross-org tests)."""
    hasher = Argon2PasswordHasher()
    async with db_session_factory() as session:
        org1 = await seed_default_organization_and_admin(
            session, settings=test_settings, hasher=hasher
        )
        org1_admin = (
            await session.execute(
                User.__table__.select().where(
                    User.organization_id == org1.id, User.email == "admin@mail.com"
                )
            )
        ).first()

        # Seed second organization with its own admin, campaign, and candidate
        org2 = Organization(slug="other-corp", name="Other Corp", is_active=True)
        session.add(org2)
        await session.flush()

        session.add(
            OrganizationSettings(
                organization_id=org2.id,
                branding={"company_name": "Other Corp"},
                templates={},
                integration_credentials={},
                retention_policy={},
                llm_config={},
            )
        )
        org2_admin = User(
            organization_id=org2.id,
            email="admin@othercorp.com",
            password_hash=hasher.hash("OtherPass123!"),
            full_name="Other Admin",
            is_active=True,
        )
        session.add(org2_admin)
        await session.flush()
        session.add(
            UserRole(
                organization_id=org2.id,
                user_id=org2_admin.id,
                role=Role.ADMIN.value,
            )
        )
        org2_job = Job(
            organization_id=org2.id,
            title="Secret Org2 Staff Engineer",
            department="Platform",
            location="NYC",
            employment_type="Full-time",
            status="published",
            created_by=org2_admin.id,
            published_by=org2_admin.id,
        )
        session.add(org2_job)
        await session.flush()
        session.add(
            JobDescription(
                organization_id=org2.id,
                job_id=org2_job.id,
                title="Secret Org2 Staff Engineer",
                content_markdown="# Secret Org2 Role",
                approval_status="approved",
                approved_by=org2_admin.id,
            )
        )
        org2_cand_acct = CandidateAccount(
            organization_id=org2.id,
            email="cand@othercorp.com",
            password_hash=hasher.hash("CandPass123!"),
            full_name="Org2 Candidate",
            is_active=True,
        )
        session.add(org2_cand_acct)
        await session.flush()
        org2_cand = Candidate(
            organization_id=org2.id,
            account_id=org2_cand_acct.id,
            email="cand@othercorp.com",
            full_name="Org2 Candidate",
            parsed_profile={},
        )
        session.add(org2_cand)
        await session.commit()

        return {
            "org1_id": org1.id,
            "org1_admin_id": org1_admin.id,
            "org2_id": org2.id,
            "org2_admin_id": org2_admin.id,
            "org2_job_id": org2_job.id,
            "org2_cand_acct_id": org2_cand_acct.id,
        }


@pytest.fixture
async def client(
    db_session_factory,
    test_settings: Settings,
    seeded_orgs: dict,
    tmp_path: Path,
) -> AsyncIterator[AsyncClient]:
    app = create_app()
    storage = LocalStorageProvider(str(tmp_path / "storage"))
    cache = InMemoryCacheProvider()
    agent = EmbeddedAgentClient(test_settings)
    hasher = Argon2PasswordHasher()

    async def _override_session() -> AsyncIterator[AsyncSession]:
        async with db_session_factory() as session:
            try:
                yield session
                await session.commit()
            except Exception:
                await session.rollback()
                raise

    app.dependency_overrides[get_settings] = lambda: test_settings
    app.dependency_overrides[get_db_session] = _override_session
    app.dependency_overrides[get_background_session_factory] = lambda: db_session_factory
    app.dependency_overrides[get_storage_provider] = lambda: storage
    app.dependency_overrides[get_cache_provider] = lambda: cache
    app.dependency_overrides[get_agent_client] = lambda: agent
    app.dependency_overrides[get_password_hasher] = lambda: hasher

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://testserver") as ac:
        yield ac


def make_internal_auth_headers(user_id, org_id, settings: Settings) -> dict[str, str]:
    token = create_jwt_token(
        subject=user_id,
        organization_id=org_id,
        account_type="internal",
        token_kind="access",
        settings=settings,
    )
    return {"Authorization": f"Bearer {token}"}


def new_random_uuid():
    return uuid4()
