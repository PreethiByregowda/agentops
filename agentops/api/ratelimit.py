"""In-memory sliding-window rate limiter.

Single-process by design (the API runs as one uvicorn worker): counters reset on restart
and are not shared across processes. See docs/API.md for the limitation.
"""
import threading
import time
from collections import deque

from .settings import Limit


class RateLimiter:
    def __init__(self, clock=time.monotonic):
        self._clock = clock
        self._hits: dict[tuple[str, str], deque] = {}
        self._lock = threading.Lock()

    def check(self, bucket: str, key: str, limit: Limit) -> float | None:
        """Record a hit. Returns None if allowed, else seconds until a slot frees up."""
        now = self._clock()
        with self._lock:
            hits = self._hits.setdefault((bucket, key), deque())
            while hits and hits[0] <= now - limit.window_s:
                hits.popleft()
            if len(hits) >= limit.requests:
                return max(0.0, hits[0] + limit.window_s - now)
            hits.append(now)
            return None

    def blocked(self, bucket: str, key: str, limit: Limit) -> float | None:
        """Like check(), but does not record a hit."""
        now = self._clock()
        with self._lock:
            hits = self._hits.get((bucket, key))
            if not hits:
                return None
            while hits and hits[0] <= now - limit.window_s:
                hits.popleft()
            return max(0.0, hits[0] + limit.window_s - now) if len(hits) >= limit.requests else None
