"""Attaching scores to a trace in Langfuse."""

import logging
from abc import ABC, abstractmethod

import httpx

from app.core.config import Settings

logger = logging.getLogger("hireflow.scores")


class ScoreSink(ABC):
    @abstractmethod
    async def record(self, trace_id: str, name: str, value: float, comment: str) -> None: ...


class LangfuseScores(ScoreSink):
    def __init__(self, base_url: str, public_key: str, secret_key: str) -> None:
        self._url = f"{base_url.rstrip('/')}/api/public/scores"
        self._auth = (public_key, secret_key)

    async def record(self, trace_id: str, name: str, value: float, comment: str) -> None:
        body = {"traceId": trace_id, "name": name, "value": value, "comment": comment}
        try:
            async with httpx.AsyncClient(timeout=10) as client:
                (await client.post(self._url, json=body, auth=self._auth)).raise_for_status()
        except httpx.HTTPError as exc:
            logger.warning("Score %s not recorded: %s", name, type(exc).__name__)


def build_score_sink(settings: Settings) -> ScoreSink:
    return LangfuseScores(
        settings.langfuse_base_url, settings.langfuse_public_key, settings.langfuse_secret_key
    )
