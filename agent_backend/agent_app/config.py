from functools import lru_cache
from typing import Literal

from pydantic_settings import BaseSettings, SettingsConfigDict


class AgentSettings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    app_name: str = "HireFlow-Agent-Backend"
    app_env: Literal["development", "test", "staging", "production"] = "development"
    port: int = 8001

    agent_service_token: str = "hireflow-dev-agent-token-change-in-production"

    llm_provider: Literal["gemini", "mock"] = "gemini"
    gemini_api_key: str = ""
    gemini_chat_model: str = "gemini-3.5-flash-lite"
    eval_judge_model: str = ""  # empty: the chat model grades itself
    # Model-call traces; off while either key is empty.
    langfuse_public_key: str = ""
    langfuse_secret_key: str = ""
    langfuse_base_url: str = "https://cloud.langfuse.com"


@lru_cache
def get_agent_settings() -> AgentSettings:
    return AgentSettings()
