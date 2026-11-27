"""Liveness and readiness probes.

* ``/health``       — "Is the process alive?" Never touches dependencies, so a
                      slow database cannot make the orchestrator restart us.
* ``/health/ready`` — "Can we serve traffic?" Verifies PostgreSQL (always) and
                      Redis (when REDIS_URL is configured) are reachable.
"""

import asyncio
import logging
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from typing import Annotated

from fastapi import APIRouter, Depends, Response, status
from redis.exceptions import RedisError
from sqlalchemy.exc import SQLAlchemyError

from app.cache.redis import RedisClient, get_redis
from app.core.config import Settings, get_settings
from app.db.session import Database, UnsafeDatabaseRoleError, get_database
from app.schemas.system import CheckStatus, HealthResponse, ReadinessResponse

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/health", tags=["health"])

# Failures we expect from an unreachable (or unsafely configured) dependency.
# Anything else is a bug and is left to the central error handler.
_DEPENDENCY_ERRORS = (
    SQLAlchemyError,
    RedisError,
    OSError,
    TimeoutError,
    UnsafeDatabaseRoleError,  # DATABASE_URL uses a role that could bypass RLS
)


@router.get("", response_model=HealthResponse, summary="Liveness probe")
async def health(settings: Annotated[Settings, Depends(get_settings)]) -> HealthResponse:
    return HealthResponse(
        status="ok",
        service=settings.app_name,
        version=settings.app_version,
        timestamp=datetime.now(UTC),
    )


async def _check(
    name: str, ping: Callable[[], Awaitable[None]], limit_seconds: float
) -> CheckStatus:
    try:
        async with asyncio.timeout(limit_seconds):
            await ping()
    except _DEPENDENCY_ERRORS as exc:
        # Log the exception type only: driver messages can contain host names.
        logger.warning(
            "Readiness check failed",
            extra={"dependency": name, "error_type": type(exc).__name__},
        )
        return "unavailable"
    return "ok"


@router.get(
    "/ready",
    response_model=ReadinessResponse,
    summary="Readiness probe (checks PostgreSQL and Redis)",
    responses={
        status.HTTP_503_SERVICE_UNAVAILABLE: {
            "model": ReadinessResponse,
            "description": "A required dependency is unavailable.",
        }
    },
)
async def readiness(
    response: Response,
    settings: Annotated[Settings, Depends(get_settings)],
    database: Annotated[Database, Depends(get_database)],
    redis: Annotated[RedisClient | None, Depends(get_redis)],
) -> ReadinessResponse:
    limit_seconds = settings.readiness_timeout_seconds
    probes: dict[str, Callable[[], Awaitable[None]]] = {"database": database.ping}
    if redis is not None:
        probes["redis"] = redis.ping

    # Run all checks concurrently so total latency is the slowest check, not the sum.
    results = await asyncio.gather(
        *(_check(name, ping, limit_seconds) for name, ping in probes.items())
    )
    checks = dict(zip(probes, results, strict=True))

    ready = all(result == "ok" for result in results)
    if not ready:
        response.status_code = status.HTTP_503_SERVICE_UNAVAILABLE
    return ReadinessResponse(
        status="ready" if ready else "not_ready",
        checks=checks,
        timestamp=datetime.now(UTC),
    )
