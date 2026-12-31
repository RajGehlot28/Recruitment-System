"""Small in-process TTL cache for hot read paths.

The API is the only writer of this data, so every successful write request clears the
cache. The generation counter stops a read that began before a write from storing
stale data after the clear. The TTL bounds staleness if several API processes run.
"""

import time
from collections.abc import Hashable
from typing import Any


class TTLCache:
    def __init__(self, ttl_seconds: float, max_entries: int = 1024) -> None:
        self._ttl = ttl_seconds
        self._max_entries = max_entries
        self._items: dict[Hashable, tuple[float, Any]] = {}
        self.generation = 0

    def get(self, key: Hashable) -> Any | None:
        item = self._items.get(key)
        if item is None:
            return None
        expires_at, value = item
        if expires_at < time.monotonic():
            self._items.pop(key, None)
            return None
        return value

    def set(self, key: Hashable, value: Any, generation: int) -> None:
        if generation != self.generation:
            return
        if len(self._items) >= self._max_entries:
            self._items.clear()
        self._items[key] = (time.monotonic() + self._ttl, value)

    def clear(self) -> None:
        self.generation += 1
        self._items.clear()


org_scope_cache = TTLCache(ttl_seconds=300)
user_context_cache = TTLCache(ttl_seconds=30)
public_jobs_cache = TTLCache(ttl_seconds=60)


def clear_data_caches() -> None:
    user_context_cache.clear()
    public_jobs_cache.clear()


def clear_all_caches() -> None:
    org_scope_cache.clear()
    clear_data_caches()
