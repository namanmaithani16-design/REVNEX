"""Fixed-window rate limiting for sensitive endpoints (login, password reset...).

Two implementations share one interface:

* ``RedisRateLimiter``    — used when REDIS_URL is set; counters are shared by
                            every API process.
* ``InMemoryRateLimiter`` — fallback for a single process (local dev, tests).

Keys are hashed before storage, so e-mail addresses never appear in Redis.
If Redis is unreachable the limiter *fails open* (allows the request) and logs
a warning: an outage of the cache must not lock every user out of login.
"""

import asyncio
import hashlib
import logging
import time
from typing import Protocol

from fastapi import Request
from redis.exceptions import RedisError

from app.cache.redis import RedisClient
from app.core.exceptions import RateLimitedError

logger = logging.getLogger(__name__)

_PREFIX = "revnex:ratelimit:"


def _key(raw: str) -> str:
    return _PREFIX + hashlib.sha256(raw.encode("utf-8")).hexdigest()


class RateLimiter(Protocol):
    async def hit(self, key: str, *, limit: int, window_seconds: int) -> int | None:
        """Count one attempt. Returns seconds to wait if over the limit, else None."""
        ...


class InMemoryRateLimiter:
    def __init__(self) -> None:
        self._windows: dict[str, tuple[float, int]] = {}
        self._lock = asyncio.Lock()

    async def hit(self, key: str, *, limit: int, window_seconds: int) -> int | None:
        now = time.monotonic()
        hashed = _key(key)
        async with self._lock:
            started, count = self._windows.get(hashed, (now, 0))
            if now - started >= window_seconds:
                started, count = now, 0
            count += 1
            self._windows[hashed] = (started, count)
            if len(self._windows) > 10_000:  # bound memory: drop expired windows
                self._windows = {
                    k: v for k, v in self._windows.items() if now - v[0] < window_seconds
                }
        if count > limit:
            return int(window_seconds - (now - started)) + 1
        return None


class RedisRateLimiter:
    def __init__(self, redis: RedisClient) -> None:
        self._redis = redis

    async def hit(self, key: str, *, limit: int, window_seconds: int) -> int | None:
        hashed = _key(key)
        try:
            async with self._redis.client.pipeline(transaction=True) as pipe:
                pipe.incr(hashed)
                pipe.expire(hashed, window_seconds, nx=True)
                pipe.ttl(hashed)
                count, _, ttl = await pipe.execute()
        except (RedisError, OSError) as exc:
            logger.warning(
                "Rate limiter unavailable; allowing request",
                extra={"error_type": type(exc).__name__},
            )
            return None
        if int(count) > limit:
            return max(int(ttl), 1)
        return None


def get_rate_limiter(request: Request) -> RateLimiter:
    limiter: RateLimiter = request.app.state.rate_limiter
    return limiter


def client_ip(request: Request) -> str:
    """The caller's IP as seen by uvicorn (honours --proxy-headers when configured)."""
    return request.client.host if request.client else "unknown"


async def enforce_rate_limit(
    limiter: RateLimiter, key: str, *, limit: int, window_seconds: int
) -> None:
    retry_after = await limiter.hit(key, limit=limit, window_seconds=window_seconds)
    if retry_after is not None:
        raise RateLimitedError(retry_after)
