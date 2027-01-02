"""Request limits for the whole API, counted in this process.

Several API processes each keep their own count, so the deployed limit must also be set at the
load balancer or firewall. Sign-in and chat have further limits counted in the database.
"""

import math
from collections import deque
from collections.abc import Callable
from time import monotonic

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from app.core.config import Settings

_WINDOW = 60.0
_MAX_KEYS = 10_000
_UNLIMITED = frozenset({"/health"})
# Anonymous requests that create accounts or try passwords.
_SENSITIVE = (
    "/api/v1/auth/login",
    "/api/v1/auth/candidate/login",
    "/api/v1/auth/candidate/register",
)


class SlidingWindow:
    def __init__(
        self, clock: Callable[[], float] = monotonic, window: float = _WINDOW
    ) -> None:
        self._clock = clock
        self._window = window
        self._hits: dict[str, deque[float]] = {}

    def retry_after(self, key: str, limit: int) -> int:
        """Counts this request. Returns 0 if allowed, else the seconds to wait."""
        now = self._clock()
        if len(self._hits) >= _MAX_KEYS:
            self._hits = {k: v for k, v in self._hits.items() if v and v[-1] > now - self._window}
            if len(self._hits) >= _MAX_KEYS:
                self._hits.clear()
        hits = self._hits.setdefault(key, deque())
        while hits and hits[0] <= now - self._window:
            hits.popleft()
        if len(hits) >= limit:
            return max(1, math.ceil(hits[0] + self._window - now))
        hits.append(now)
        return 0


def add_rate_limits(app: FastAPI, settings: Callable[[], Settings]) -> None:
    window = SlidingWindow()

    @app.middleware("http")
    async def limit_requests(request: Request, call_next):
        path = request.url.path
        if request.method == "OPTIONS" or path in _UNLIMITED:
            return await call_next(request)
        # The address the connection came from. Behind a proxy, start the server with
        # --proxy-headers and --forwarded-allow-ips so this is the visitor's address.
        address = request.client.host if request.client else "unknown"
        config = settings()
        wait = window.retry_after(f"all:{address}", config.rate_limit_per_minute)
        if not wait and path in _SENSITIVE:
            wait = window.retry_after(f"auth:{address}", config.rate_limit_auth_per_minute)
        if wait:
            return JSONResponse(
                status_code=429,
                content={"detail": "Too many requests. Please wait a moment and try again."},
                headers={"Retry-After": str(wait)},
            )
        return await call_next(request)
