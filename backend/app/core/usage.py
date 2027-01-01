"""Adds up the AI tokens used by everything done inside one `measure()` block."""

from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar

import httpx

_meter: ContextVar[dict[str, int] | None] = ContextVar("llm_meter", default=None)


@contextmanager
def measure() -> Iterator[dict[str, int]]:
    total = {"prompt": 0, "completion": 0, "calls": 0}
    token = _meter.set(total)
    try:
        yield total
    finally:
        _meter.reset(token)


def add_from(response: httpx.Response) -> None:
    total = _meter.get()
    if total is None:
        return
    for key, header in (
        ("prompt", "x-llm-prompt-tokens"),
        ("completion", "x-llm-completion-tokens"),
        ("calls", "x-llm-calls"),
    ):
        total[key] += int(response.headers.get(header) or 0)
