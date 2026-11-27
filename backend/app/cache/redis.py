"""Async Redis client wrapper.

``RedisClient`` owns one connection pool for the lifetime of the process.
Like ``Database``, it is created in ``create_app``, stored on ``app.state`` and
handed to endpoints through dependency injection, so tests can replace it.

Sprint 1 only uses it for the readiness check. Caching, queues and rate
limiting build on it in later sprints.
"""

from fastapi import Request
from redis.asyncio import Redis

from app.core.config import Settings


class RedisClient:
    def __init__(self, client: Redis) -> None:
        self.client = client

    @classmethod
    def from_settings(cls, settings: Settings) -> "RedisClient | None":
        """Build a client, or return ``None`` when REDIS_URL is not configured."""
        if settings.redis_url is None:
            return None
        client = Redis.from_url(
            settings.redis_url.get_secret_value(),
            socket_connect_timeout=settings.redis_connect_timeout_seconds,
            socket_timeout=settings.redis_connect_timeout_seconds,
            decode_responses=True,
        )
        return cls(client)

    async def ping(self) -> None:
        """Send PING; raises if Redis is unreachable or does not answer PONG.

        Callers bound the wait with ``asyncio.timeout(...)``.
        """
        if not await self.client.ping():
            raise ConnectionError("Redis did not answer PING")

    async def close(self) -> None:
        await self.client.aclose()


def get_redis(request: Request) -> RedisClient | None:
    """FastAPI dependency: the process-wide ``RedisClient`` (or ``None`` if not configured)."""
    redis: RedisClient | None = request.app.state.redis
    return redis
