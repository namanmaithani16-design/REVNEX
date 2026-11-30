"""Background worker entry point:  python -m app.worker

Runs integration syncs and webhook processing outside the API process, so a
slow CRM never blocks web requests. Stop it with Ctrl+C or SIGTERM: current
jobs get a grace period, then are handed back to the queue.

It connects ONLY as ``revnex_worker`` from WORKER_DATABASE_URL (Sprint
4E-3b.2b; see app/db/worker_identity.py) and refuses to start (exit code 2)
when that login is missing or not the expected identity.
"""

import asyncio
import contextlib
import logging
import signal
import sys

from redis.asyncio import Redis
from sqlalchemy.exc import SQLAlchemyError

from app.cache.redis import RedisClient
from app.core.config import get_settings
from app.core.logging import configure_logging
from app.db.session import Database, UnsafeDatabaseRoleError
from app.db.worker_identity import (
    WORKER_ROLE,
    WorkerIdentityError,
    validate_worker_settings,
    verify_worker_connection,
)
from app.modules.integrations.runtime import build_runtime
from app.modules.integrations.worker import IntegrationWorker
from app.modules.intelligence.loop import PriorityLoop, PrioritySafetyError, describe

logger = logging.getLogger("revnex.worker")


async def _main() -> int:
    settings = get_settings()
    configure_logging(settings)
    if settings.redis_url is None:
        logger.error("REDIS_URL is not set; the worker needs Redis.")
        return 2
    # The worker BLOCKS on the stream for up to WORKER_POLL_SECONDS, so its
    # socket timeout must be longer than that (the API's short timeout would
    # turn every idle poll into an error).
    redis = RedisClient(
        Redis.from_url(
            settings.redis_url.get_secret_value(),
            socket_connect_timeout=settings.redis_connect_timeout_seconds,
            socket_timeout=settings.worker_poll_seconds + 15,
            decode_responses=True,
        )
    )
    # The worker's OWN login (Sprint 4E-3b.2b): revnex_worker from
    # WORKER_DATABASE_URL, never the API's DATABASE_URL. Restricted role, RLS
    # applies, and the privilege guard checks every connection.
    try:
        validate_worker_settings(settings)
    except WorkerIdentityError as exc:
        logger.error("Worker database configuration refused: %s", exc)
        await redis.close()
        return 2
    database = Database.from_settings(settings, worker=True)
    try:
        await verify_worker_connection(database)
    except (WorkerIdentityError, SQLAlchemyError, UnsafeDatabaseRoleError, OSError) as exc:
        message = str(exc) if isinstance(exc, WorkerIdentityError) else type(exc).__name__
        logger.error("Worker database login refused: %s", message)
        await database.dispose()
        await redis.close()
        return 2
    logger.info("Worker database identity verified", extra={"role": WORKER_ROLE})
    # Sprint 4E-3b.2c: the priority loop, OFF unless PRIORITY_WORKER_ENABLED.
    # When enabled, the lock-timeout guarantee must verify, or the worker
    # refuses to start (exit code 2) instead of running without it.
    priority: PriorityLoop | None = None
    if settings.priority_worker_enabled:
        priority = PriorityLoop(database, settings)
        try:
            safety = await priority.verify()
        except PrioritySafetyError as exc:
            logger.error("Priority worker refused to start: %s", exc)
            await database.dispose()
            await redis.close()
            return 2
        logger.info("Priority worker enabled", extra=describe(safety))
    else:
        logger.info("Priority worker disabled (PRIORITY_WORKER_ENABLED=false)")
    runtime, http = build_runtime(settings, redis.client)
    worker = IntegrationWorker(
        database, runtime, concurrency=settings.worker_concurrency, priority=priority
    )

    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        with contextlib.suppress(NotImplementedError, ValueError):  # Windows
            loop.add_signal_handler(sig, stop.set)
    try:
        await worker.run(stop, shutdown_grace_seconds=settings.worker_shutdown_grace_seconds)
    except asyncio.CancelledError:
        stop.set()
    finally:
        await http.aclose()
        await redis.close()
        await database.dispose()
    return 0


def main() -> int:
    try:
        return asyncio.run(_main())
    except KeyboardInterrupt:  # Ctrl+C on Windows (no signal handlers there)
        return 0


if __name__ == "__main__":
    sys.exit(main())
