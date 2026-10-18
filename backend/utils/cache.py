"""Small dependency-free TTL cache used for query and retrieval results."""

from __future__ import annotations

from collections import OrderedDict
from dataclasses import dataclass
from threading import RLock
import time
from typing import Generic, Optional, TypeVar


T = TypeVar("T")


@dataclass
class _CacheEntry(Generic[T]):
    value: T
    expires_at: float


class TTLCache(Generic[T]):
    """Thread-safe bounded cache with a time-to-live per entry."""

    def __init__(self, max_size: int = 128, ttl_seconds: float = 300.0):
        self.max_size = max(0, max_size)
        self.ttl_seconds = max(0.0, ttl_seconds)
        self._entries: OrderedDict[str, _CacheEntry[T]] = OrderedDict()
        self._lock = RLock()

    def get(self, key: str) -> Optional[T]:
        if self.max_size == 0 or self.ttl_seconds == 0:
            return None

        now = time.monotonic()
        with self._lock:
            entry = self._entries.get(key)
            if entry is None:
                return None
            if entry.expires_at <= now:
                self._entries.pop(key, None)
                return None
            self._entries.move_to_end(key)
            return entry.value

    def set(self, key: str, value: T) -> None:
        if self.max_size == 0 or self.ttl_seconds == 0:
            return

        with self._lock:
            self._entries[key] = _CacheEntry(
                value=value,
                expires_at=time.monotonic() + self.ttl_seconds,
            )
            self._entries.move_to_end(key)
            while len(self._entries) > self.max_size:
                self._entries.popitem(last=False)

    def clear(self) -> None:
        with self._lock:
            self._entries.clear()

    def __len__(self) -> int:
        with self._lock:
            return len(self._entries)
