import os
from pathlib import Path

import pytest
from alembic.config import Config
from sqlalchemy import create_engine, inspect

from alembic import command
from app.core.providers import GeminiLLMProvider, MockLLMProvider
from app.modules.documents.parsers import ResumeValidationError, validate_resume_file


def test_alembic_migration_upgrade_creates_all_v1_tables(tmp_path: Path, monkeypatch) -> None:
    db_file = tmp_path / "alembic_check.db"
    sync_url = f"sqlite:///{db_file}"
    async_url = f"sqlite+aiosqlite:///{db_file}"

    monkeypatch.setenv("DATABASE_URL", async_url)
    from app.core.config import get_settings

    get_settings.cache_clear()
    try:
        alembic_cfg = Config(os.path.join(os.getcwd(), "alembic.ini"))
        command.upgrade(alembic_cfg, "head")

        engine = create_engine(sync_url)
        inspector = inspect(engine)
        tables = set(inspector.get_table_names())
        expected = {
            "organizations",
            "organization_settings",
            "users",
            "user_roles",
            "candidate_accounts",
            "jobs",
            "job_descriptions",
            "assistant_conversations",
            "assistant_messages",
            "candidates",
            "documents",
            "applications",
            "consent_records",
            "audit_logs",
        }
        assert expected.issubset(tables)
        assert "campaigns" not in tables
        assert "campaign_requirement_versions" not in tables
        engine.dispose()
    finally:
        get_settings.cache_clear()


def test_gemini_provider_requires_api_key() -> None:
    with pytest.raises(ValueError, match="GEMINI_API_KEY"):
        GeminiLLMProvider(
            api_key="",
            chat_model="gemini-2.5-flash",
            embedding_model="text-embedding-004",
        )


@pytest.mark.asyncio
async def test_mock_llm_provider_embedding_and_text() -> None:
    llm = MockLLMProvider()
    vec = await llm.embed_text("Python FastAPI")
    assert len(vec) == 16
    text = await llm.generate_text(
        system_prompt="test",
        messages=[{"role": "user", "content": "Need backend engineer"}],
    )
    assert "backend engineer" in text


def test_resume_validation_rejects_oversize_and_empty() -> None:
    with pytest.raises(ResumeValidationError):
        validate_resume_file(
            filename="empty.pdf",
            mime_type="application/pdf",
            data=b"",
            max_bytes=1024,
        )
    with pytest.raises(ResumeValidationError):
        validate_resume_file(
            filename="big.pdf",
            mime_type="application/pdf",
            data=b"%PDF-" + b"x" * 2048,
            max_bytes=1024,
        )


def test_async_database_url_normalizes_plain_postgres_and_render_ssl() -> None:
    from app.core.config import Settings

    s = Settings(
        database_url="postgresql://user:pass@dpg-abc.oregon-postgres.render.com/mydb",
        jwt_secret_key="test-secret-key-at-least-32-characters-long",
    )
    assert (
        s.async_database_url
        == "postgresql+asyncpg://user:pass@dpg-abc.oregon-postgres.render.com/mydb?ssl=require"
    )

