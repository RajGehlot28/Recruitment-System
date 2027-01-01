"""Keeps the public demo read-only and its model use bounded."""

import re
from collections.abc import Callable

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from app.core.config import Settings
from app.core.rate_limit import SlidingWindow

_ID = r"[0-9a-fA-F-]{36}"
_CHAT = re.compile(rf"^/api/v1/assistant/conversations/{_ID}/messages$")
_RANKING = re.compile(rf"^/api/v1/jobs/{_ID}/ranking$")  # scores the sample applicants
# Everything else that is not a plain read is refused, so new endpoints are closed by default.
_ALLOWED = (
    re.compile(r"^/api/v1/auth/(demo|logout|refresh)$"),
    re.compile(r"^/api/v1/assistant/conversations$"),
    _RANKING,
    _CHAT,
)
READ_ONLY = "This is a read-only demo, so nothing was changed."
LIMIT_REACHED = "The demo has reached its question limit. Please try again later."


def add_demo_guard(app: FastAPI, settings: Callable[[], Settings]) -> None:
    hourly = SlidingWindow(window=3600)
    daily = SlidingWindow(window=86_400)

    @app.middleware("http")
    async def read_only_demo(request: Request, call_next):
        config = settings()
        if not config.demo_mode or request.method in ("GET", "HEAD", "OPTIONS"):
            return await call_next(request)
        path = request.url.path
        if not any(pattern.match(path) for pattern in _ALLOWED):
            return JSONResponse(status_code=403, content={"detail": READ_ONLY})
        if _CHAT.match(path) or _RANKING.match(path):  # these call the model
            address = request.client.host if request.client else "unknown"
            wait = hourly.retry_after(address, config.demo_messages_per_hour) or (
                daily.retry_after("everyone", config.demo_messages_per_day)
            )
            if wait:
                return JSONResponse(
                    status_code=429,
                    content={"detail": LIMIT_REACHED},
                    headers={"Retry-After": str(wait)},
                )
        return await call_next(request)
