from functools import lru_cache
from typing import Literal
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    app_name: str = "HireFlow"
    app_env: Literal["development", "test", "staging", "production"] = "development"
    default_org_slug: str = "hireflow"
    default_org_name: str = "HireFlow"

    # Auth & Cookies
    jwt_secret_key: str = Field(
        default="dev-only-insecure-secret-change-in-production-32bytes",
        min_length=32,
    )
    jwt_algorithm: str = "HS256"
    access_token_expire_minutes: int = 10080  # 7 days
    refresh_token_expire_days: int = 7
    cookie_secure: bool = False
    cookie_samesite: Literal["lax", "strict", "none"] = "lax"
    access_cookie_name: str = "hf_access_token"
    refresh_cookie_name: str = "hf_refresh_token"

    # Initial seeded Admin (local/dev default)
    seed_admin_email: str = "admin@mail.com"
    seed_admin_password: str = "admin@123"
    seed_admin_name: str = "HireFlow Admin"

    # Limits on sign-in attempts and chat messages.
    login_max_failures: int = 5
    login_max_failures_per_ip: int = 30
    login_window_minutes: int = 15
    chat_messages_per_minute: int = 30
    # Public demo: made-up data, a "Try as Recruiter" button, nothing can be changed.
    # Only for an instance with its own database and no integration credentials.
    demo_mode: bool = False
    # For the real instance when the proxy serves a demo instance on the same address:
    # the sign-in pages then offer "Try as" next to the password form.
    demo_offered: bool = False
    demo_messages_per_hour: int = 20  # from one address
    demo_messages_per_day: int = 60  # all visitors together; protects the model quota
    rate_limit_per_minute: int = 300  # all requests from one address
    rate_limit_auth_per_minute: int = 20  # sign-in and registration from one address

    # Database
    database_url: str = "postgresql+asyncpg://hireflow:hireflow@localhost:5432/hireflow"

    # Cache
    redis_url: str = "redis://localhost:6379/0"
    use_in_memory_cache_fallback: bool = True

    # Storage (S3/MinIO or local fallback)
    storage_backend: Literal["s3", "local"] = "s3"
    local_storage_path: str = "./local_storage"
    s3_endpoint_url: str | None = "http://localhost:9000"
    s3_access_key: str = "minioadmin"
    s3_secret_key: str = "minioadmin"
    s3_bucket_name: str = "hireflow-documents"
    s3_region: str = "us-east-1"

    # Uploads
    max_resume_bytes: int = 5 * 1024 * 1024  # 5 MB

    # Agent Backend (http -> separate agent_backend service; embedded -> local import)
    agent_backend_mode: Literal["http", "embedded"] = "http"
    agent_backend_url: str = "http://localhost:8001"
    agent_service_token: str = "hireflow-dev-agent-token-change-in-production"

    # LLM Provider (used in embedded mode or unit tests)
    llm_provider: Literal["gemini", "mock"] = "gemini"
    gemini_api_key: str = ""
    gemini_chat_model: str = "gemini-3.5-flash-lite"
    eval_judge_model: str = ""  # used when the agent runs inside this process

    # Integrations. Each is off until configured; secrets come from the environment only.
    org_timezone: str = "Asia/Kolkata"
    research_daily_limit: int = 25
    smtp_host: str = ""  # e.g. smtp.gmail.com
    smtp_port: int = 587
    # Replies are read from the same account. Empty: derived from smtp_host.
    imap_host: str = ""
    imap_port: int = 993
    # Tracing and live judging; off while either Langfuse key is empty.
    langfuse_public_key: str = ""
    langfuse_secret_key: str = ""
    langfuse_base_url: str = "https://cloud.langfuse.com"
    # Questions and answers, with personal details masked. False sends timings only.
    trace_content: bool = True
    # Share of chat answers the judge scores, 0 to 1. Each costs one model call.
    live_judge_sample_rate: float = Field(default=1.0, ge=0, le=1)
    smtp_user: str = ""
    smtp_password: str = ""  # for Gmail, an app password
    email_from: str = ""
    google_calendar_id: str = ""
    google_sheet_id: str = ""
    google_service_account_file: str = ""
    zoom_account_id: str = ""
    zoom_client_id: str = ""
    zoom_client_secret: str = ""

    # CORS & Public Career Portal Base URL (switch to live domain in V4 deployment)
    cors_origins: str = "http://localhost:3000"
    public_portal_base_url: str = "http://localhost:3000"

    @property
    def cors_origin_list(self) -> list[str]:
        return [origin.strip() for origin in self.cors_origins.split(",") if origin.strip()]

    @property
    def async_database_url(self) -> str:
        """
        Normalize plain postgres:// or postgresql:// URLs (e.g. Render, Railway, Heroku)
        into postgresql+asyncpg:// so SQLAlchemy async works cleanly on Windows & Linux.
        """
        url = self.database_url.strip()
        if url.startswith("postgres://"):
            url = "postgresql+asyncpg://" + url[len("postgres://") :]
        elif url.startswith("postgresql://"):
            url = "postgresql+asyncpg://" + url[len("postgresql://") :]

        if url.startswith("postgresql+asyncpg://"):
            parts = urlsplit(url)
            query_items = dict(parse_qsl(parts.query, keep_blank_values=True))
            if "sslmode" in query_items:
                sslmode = query_items.pop("sslmode")
                if sslmode in {"require", "verify-ca", "verify-full"}:
                    query_items.setdefault("ssl", "require")
            if (
                parts.hostname
                and parts.hostname.endswith(".render.com")
                and "ssl" not in query_items
            ):
                query_items["ssl"] = "require"
            new_query = urlencode(query_items)
            url = urlunsplit(
                (parts.scheme, parts.netloc, parts.path, new_query, parts.fragment)
            )
        return url


@lru_cache
def get_settings() -> Settings:
    return Settings()
