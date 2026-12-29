import asyncio
import json
import time
from functools import lru_cache
from pathlib import Path
from typing import Any
from uuid import UUID

import boto3
from botocore.exceptions import ClientError
from google import genai
from google.genai import types as genai_types
from redis import asyncio as aioredis

from app.core.config import Settings
from app.core.interfaces import CacheProvider, LLMProvider, StorageProvider, TModel


class GeminiLLMProvider(LLMProvider):
    """Google Gemini implementation behind LLMProvider."""

    def __init__(self, api_key: str, chat_model: str, embedding_model: str) -> None:
        if not api_key:
            raise ValueError(
                "GEMINI_API_KEY is required when LLM_PROVIDER=gemini. "
                "Set GEMINI_API_KEY in .env or switch LLM_PROVIDER=mock for offline tests."
            )
        self._client = genai.Client(api_key=api_key)
        self._chat_model = chat_model
        self._embedding_model = embedding_model

    async def generate_text(
        self,
        *,
        system_prompt: str,
        messages: list[dict[str, str]],
        temperature: float = 0.2,
    ) -> str:
        contents: list[genai_types.Content] = []
        for msg in messages:
            role = "model" if msg.get("role") == "assistant" else "user"
            contents.append(
                genai_types.Content(
                    role=role,
                    parts=[genai_types.Part.from_text(text=msg.get("content", ""))],
                )
            )

        def _call() -> str:
            resp = self._client.models.generate_content(
                model=self._chat_model,
                contents=contents,
                config=genai_types.GenerateContentConfig(
                    system_instruction=system_prompt,
                    temperature=temperature,
                ),
            )
            return resp.text or ""

        return await asyncio.to_thread(_call)

    async def generate_structured(
        self,
        *,
        system_prompt: str,
        user_prompt: str,
        response_schema: type[TModel],
        temperature: float = 0.1,
    ) -> TModel:
        def _call() -> str:
            resp = self._client.models.generate_content(
                model=self._chat_model,
                contents=user_prompt,
                config=genai_types.GenerateContentConfig(
                    system_instruction=system_prompt,
                    temperature=temperature,
                    response_mime_type="application/json",
                    response_schema=response_schema,
                ),
            )
            return resp.text or "{}"

        raw = await asyncio.to_thread(_call)
        return response_schema.model_validate_json(raw)

    async def embed_text(self, text: str) -> list[float]:
        def _call() -> list[float]:
            resp = self._client.models.embed_content(
                model=self._embedding_model,
                contents=text,
            )
            if resp.embeddings:
                return list(resp.embeddings[0].values or [])
            return []

        return await asyncio.to_thread(_call)


class MockLLMProvider(LLMProvider):
    """Deterministic LLM double for CI and offline automated tests (never used as fake prod)."""

    async def generate_text(
        self,
        *,
        system_prompt: str,
        messages: list[dict[str, str]],
        temperature: float = 0.2,
    ) -> str:
        last_user = next(
            (m["content"] for m in reversed(messages) if m.get("role") == "user"),
            "",
        )
        return (
            "I have noted your hiring requirements. "
            f"Summary based on your message: {last_user[:180]}. "
            "You can ask me to update requirements or generate the latest Job Description."
        )

    async def generate_structured(
        self,
        *,
        system_prompt: str,
        user_prompt: str,
        response_schema: type[TModel],
        temperature: float = 0.1,
    ) -> TModel:
        fields = response_schema.model_fields
        data: dict[str, Any] = {}
        lowered = user_prompt.lower()
        for name, field in fields.items():
            if name == "assistant_reply":
                data[name] = (
                    "Captured your role details and updated the campaign context. "
                    "Review the structured requirements or ask me to draft the Job Description."
                )
            elif name == "should_update_requirements":
                data[name] = any(
                    kw in lowered for kw in ("skill", "year", "python", "remote", "salary", "need")
                )
            elif name == "must_have_skills":
                skills = [
                    s
                    for s in ("Python", "FastAPI", "PostgreSQL", "Next.js", "TypeScript", "AWS")
                    if s.lower() in lowered
                ]
                data[name] = skills or ["Communication", "Problem Solving"]
            elif name == "nice_to_have_skills":
                data[name] = ["Docker"] if "docker" in lowered else []
            elif name == "experience_years":
                data[name] = 3
            elif name == "responsibilities":
                data[name] = [
                    "Design, build, and maintain core product features",
                    "Collaborate with cross-functional teams",
                ]
            elif name == "title":
                data[name] = "Software Engineer"
            elif name == "content_markdown":
                data[name] = (
                    "# Role Overview\n\n"
                    "We are looking for a motivated engineer to join our team.\n\n"
                    "## Responsibilities\n"
                    "- Build and ship reliable software\n"
                    "- Collaborate across product and engineering\n"
                )
            elif name == "skills":
                skills = [
                    s
                    for s in ("Python", "FastAPI", "PostgreSQL", "React", "TypeScript", "SQL")
                    if s.lower() in lowered
                ]
                data[name] = skills or ["Python"]
            elif name == "summary":
                data[name] = "Candidate profile extracted from uploaded resume."
            elif name == "years_of_experience":
                data[name] = 3.0
            elif name == "education":
                data[name] = ["B.S. in Computer Science"]
            elif name == "recent_roles":
                data[name] = ["Software Developer"]
            elif field.default is not None:
                data[name] = field.default
            elif field.annotation is str:
                data[name] = ""
            elif field.annotation is list[str]:
                data[name] = []
            elif field.annotation is bool:
                data[name] = False
        return response_schema.model_validate(data)

    async def embed_text(self, text: str) -> list[float]:
        # Deterministic 16-dim normalized hash vector for test retrieval
        vec = [0.0] * 16
        for idx, ch in enumerate(text.encode("utf-8")):
            vec[idx % 16] += (ch % 31) / 31.0
        norm = sum(v * v for v in vec) ** 0.5 or 1.0
        return [v / norm for v in vec]


class S3StorageProvider(StorageProvider):
    """S3-compatible storage (MinIO locally, AWS S3 in production) with strict org isolation."""

    def __init__(self, settings: Settings) -> None:
        self._bucket = settings.s3_bucket_name
        self._client = boto3.client(
            "s3",
            endpoint_url=settings.s3_endpoint_url or None,
            aws_access_key_id=settings.s3_access_key,
            aws_secret_access_key=settings.s3_secret_key,
            region_name=settings.s3_region,
        )
        self._bucket_checked = False

    def _ensure_bucket(self) -> None:
        if self._bucket_checked:
            return
        try:
            self._client.head_bucket(Bucket=self._bucket)
        except ClientError:
            self._client.create_bucket(Bucket=self._bucket)
        self._bucket_checked = True

    def _assert_org_ownership(self, organization_id: UUID, storage_key: str) -> None:
        prefix = f"orgs/{organization_id}/"
        if not storage_key.startswith(prefix):
            raise PermissionError("Storage key does not belong to the active organization")

    async def put_object(
        self,
        *,
        organization_id: UUID,
        relative_path: str,
        data: bytes,
        content_type: str,
    ) -> str:
        key = self.scoped_key(organization_id, relative_path)

        def _upload() -> None:
            self._ensure_bucket()
            self._client.put_object(
                Bucket=self._bucket,
                Key=key,
                Body=data,
                ContentType=content_type,
            )

        await asyncio.to_thread(_upload)
        return key

    async def get_object(self, *, organization_id: UUID, storage_key: str) -> bytes:
        self._assert_org_ownership(organization_id, storage_key)

        def _download() -> bytes:
            obj = self._client.get_object(Bucket=self._bucket, Key=storage_key)
            return obj["Body"].read()

        return await asyncio.to_thread(_download)

    async def delete_object(self, *, organization_id: UUID, storage_key: str) -> None:
        self._assert_org_ownership(organization_id, storage_key)
        await asyncio.to_thread(
            self._client.delete_object,
            Bucket=self._bucket,
            Key=storage_key,
        )


class LocalStorageProvider(StorageProvider):
    """Filesystem storage fallback for CI/local runs without MinIO."""

    def __init__(self, base_path: str) -> None:
        self._root = Path(base_path).resolve()
        self._root.mkdir(parents=True, exist_ok=True)

    def _resolve_checked(self, organization_id: UUID, storage_key: str) -> Path:
        prefix = f"orgs/{organization_id}/"
        if not storage_key.startswith(prefix):
            raise PermissionError("Storage key does not belong to the active organization")
        target = (self._root / storage_key).resolve()
        if not str(target).startswith(str(self._root)):
            raise PermissionError("Invalid storage traversal path")
        return target

    async def put_object(
        self,
        *,
        organization_id: UUID,
        relative_path: str,
        data: bytes,
        content_type: str,
    ) -> str:
        key = self.scoped_key(organization_id, relative_path)
        target = self._resolve_checked(organization_id, key)
        target.parent.mkdir(parents=True, exist_ok=True)
        await asyncio.to_thread(target.write_bytes, data)
        return key

    async def get_object(self, *, organization_id: UUID, storage_key: str) -> bytes:
        target = self._resolve_checked(organization_id, storage_key)
        return await asyncio.to_thread(target.read_bytes)

    async def delete_object(self, *, organization_id: UUID, storage_key: str) -> None:
        target = self._resolve_checked(organization_id, storage_key)
        if target.exists():
            await asyncio.to_thread(target.unlink)


class InMemoryCacheProvider(CacheProvider):
    """Fallback cache when Redis is unavailable locally or in unit tests."""

    def __init__(self) -> None:
        self._store: dict[str, tuple[float, str]] = {}

    async def get(self, *, organization_id: UUID, key: str) -> str | None:
        item = self._store.get(self.scoped_key(organization_id, key))
        if item is None or item[0] < time.monotonic():
            return None
        return item[1]

    async def set(
        self,
        *,
        organization_id: UUID,
        key: str,
        value: str,
        ttl_seconds: int = 300,
    ) -> None:
        scoped = self.scoped_key(organization_id, key)
        self._store[scoped] = (time.monotonic() + ttl_seconds, value)

    async def delete(self, *, organization_id: UUID, key: str) -> None:
        self._store.pop(self.scoped_key(organization_id, key), None)


class RedisCacheProvider(CacheProvider):
    """Redis cache provider with automatic fallback if configured for dev/tests."""

    RETRY_AFTER_SECONDS = 60

    def __init__(self, redis_url: str, fallback: CacheProvider | None = None) -> None:
        self._client = aioredis.from_url(
            redis_url, decode_responses=True, socket_connect_timeout=0.3, socket_timeout=1.0
        )
        self._fallback = fallback
        self._down_until = 0.0

    async def _call(self, operation: str, **kwargs):
        scoped = self.scoped_key(kwargs["organization_id"], kwargs["key"])
        if self._fallback is None or time.monotonic() >= self._down_until:
            try:
                if operation == "get":
                    return await self._client.get(scoped)
                if operation == "set":
                    await self._client.set(scoped, kwargs["value"], ex=kwargs["ttl_seconds"])
                    return None
                await self._client.delete(scoped)
                return None
            except Exception:
                if self._fallback is None:
                    raise
                self._down_until = time.monotonic() + self.RETRY_AFTER_SECONDS
        return await getattr(self._fallback, operation)(**kwargs)

    async def get(self, *, organization_id: UUID, key: str) -> str | None:
        return await self._call("get", organization_id=organization_id, key=key)

    async def set(
        self,
        *,
        organization_id: UUID,
        key: str,
        value: str,
        ttl_seconds: int = 300,
    ) -> None:
        await self._call(
            "set",
            organization_id=organization_id,
            key=key,
            value=value,
            ttl_seconds=ttl_seconds,
        )

    async def delete(self, *, organization_id: UUID, key: str) -> None:
        await self._call("delete", organization_id=organization_id, key=key)


def build_llm_provider(settings: Settings) -> LLMProvider:
    if settings.llm_provider == "mock":
        return MockLLMProvider()
    return GeminiLLMProvider(
        api_key=settings.gemini_api_key,
        chat_model=settings.gemini_chat_model,
        embedding_model=settings.gemini_embedding_model,
    )


def build_storage_provider(settings: Settings) -> StorageProvider:
    if settings.storage_backend == "local":
        return LocalStorageProvider(settings.local_storage_path)
    return S3StorageProvider(settings)


@lru_cache(maxsize=4)
def _shared_cache_provider(redis_url: str, use_fallback: bool) -> CacheProvider:
    fallback = InMemoryCacheProvider() if use_fallback else None
    return RedisCacheProvider(redis_url, fallback=fallback)


def build_cache_provider(settings: Settings) -> CacheProvider:
    return _shared_cache_provider(settings.redis_url, settings.use_in_memory_cache_fallback)


def json_dumps(data: Any) -> str:
    return json.dumps(data, default=str)
