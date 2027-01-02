"""Tokens used while serving one request, reported back to the caller in headers."""

from contextvars import ContextVar

_usage: ContextVar[dict[str, int] | None] = ContextVar("llm_usage", default=None)


def start() -> dict[str, int]:
    bucket = {"prompt": 0, "completion": 0, "calls": 0}
    _usage.set(bucket)
    return bucket


def current() -> dict[str, int] | None:
    return _usage.get()


def record(prompt_tokens: int | None, completion_tokens: int | None) -> None:
    bucket = _usage.get()
    if bucket is not None:
        bucket["prompt"] += prompt_tokens or 0
        bucket["completion"] += completion_tokens or 0
        bucket["calls"] += 1
