"""Fixed-window rate limiter.

Uses Redis when NEXUS_REDIS_URL is configured (shared across API replicas), otherwise an
in-process store suitable for single-instance development.
"""

from __future__ import annotations

import logging
import threading
import time

from nexus.core.config import get_settings
from nexus.core.errors import RateLimited

log = logging.getLogger("nexus.ratelimit")


class RateLimiter:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._buckets: dict[str, tuple[int, float]] = {}
        self._redis = None
        url = get_settings().redis_url
        if url:
            import redis

            self._redis = redis.Redis.from_url(url, socket_timeout=0.5)

    def hit(self, key: str, *, limit: int, window_seconds: int) -> None:
        if self._redis is not None:
            try:
                rkey = f"nexus:rl:{key}:{int(time.time() // window_seconds)}"
                pipe = self._redis.pipeline()
                pipe.incr(rkey)
                pipe.expire(rkey, window_seconds)
                count = int(pipe.execute()[0])
                if count > limit:
                    raise RateLimited("Too many requests; try again later")
                return
            except RateLimited:
                raise
            except Exception:  # Redis outage: fall back to local limiting rather than failing open entirely.
                log.warning("rate_limiter_redis_unavailable_fallback_local")
        now = time.monotonic()
        with self._lock:
            count, start = self._buckets.get(key, (0, now))
            if now - start >= window_seconds:
                count, start = 0, now
            count += 1
            self._buckets[key] = (count, start)
        if count > limit:
            raise RateLimited("Too many requests; try again later")

    def reset(self) -> None:
        with self._lock:
            self._buckets.clear()


_limiter: RateLimiter | None = None


def get_rate_limiter() -> RateLimiter:
    global _limiter
    if _limiter is None:
        _limiter = RateLimiter()
    return _limiter
