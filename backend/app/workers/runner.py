import asyncio
import json
import logging
from typing import Any
from uuid import UUID, uuid4

from redis import asyncio as aioredis
from sqlalchemy import select

from app.core.agent_client import build_agent_client
from app.core.config import get_settings
from app.core.interfaces import TaskDispatcher
from app.core.providers import build_storage_provider
from app.core.tenancy import TenantScope
from app.db.models import Organization
from app.db.session import get_session_factory, init_engine
from app.modules.documents.service import parse_resume

logger = logging.getLogger("hireflow.worker")
QUEUE_KEY = "hireflow:jobs"


class RedisTaskDispatcher(TaskDispatcher):
    """Enqueues background jobs into Redis with explicit organization_id scoping."""

    def __init__(self, redis_url: str) -> None:
        self._client = aioredis.from_url(redis_url, decode_responses=True)

    async def enqueue(
        self,
        *,
        task_name: str,
        organization_id: UUID,
        payload: dict[str, Any],
    ) -> str:
        job_id = str(uuid4())
        envelope = {
            "job_id": job_id,
            "task_name": task_name,
            "organization_id": str(organization_id),
            "payload": payload,
        }
        await self._client.rpush(QUEUE_KEY, json.dumps(envelope))
        return job_id


async def process_job_envelope(envelope: dict[str, Any]) -> None:
    settings = get_settings()
    init_engine(settings)
    factory = get_session_factory()

    org_id = UUID(str(envelope["organization_id"]))
    task_name = envelope["task_name"]
    payload = envelope.get("payload", {})

    async with factory() as session:
        org = (
            await session.execute(select(Organization).where(Organization.id == org_id))
        ).scalar_one_or_none()
        if org is None:
            logger.warning("Skipping job for unknown organization_id=%s", org_id)
            return

        scope = TenantScope(organization_id=org.id, organization_slug=org.slug)
    if task_name == "parse_resume_document":
        await parse_resume(
            factory,
            scope,
            build_storage_provider(settings),
            build_agent_client(settings),
            UUID(str(payload["document_id"])),
        )


async def run_worker_loop() -> None:
    settings = get_settings()
    client = aioredis.from_url(settings.redis_url, decode_responses=True)
    logger.info("HireFlow worker listening on %s", QUEUE_KEY)
    while True:
        item = await client.blpop(QUEUE_KEY, timeout=5)
        if item is None:
            continue
        _, raw = item
        try:
            envelope = json.loads(raw)
            await process_job_envelope(envelope)
        except Exception:
            logger.exception("Failed processing background job")


if __name__ == "__main__":
    asyncio.run(run_worker_loop())
