"""Background worker entry point:  python -m app.worker

Runs integration syncs and webhook processing outside the API process, so a
slow CRM never blocks web requests. Stop it with Ctrl+C or SIGTERM: current
jobs get a grace period, then are handed back to the queue.
"""

import asyncio
import contextlib
import logging
import signal
import sys

from redis.asyncio import Redis

from app.cache.redis import RedisClient
from app.core.config import get_settings
from app.core.logging import configure_logging
from app.db.session import Database
from app.modules.integrations.runtime import build_runtime
from app.modules.integrations.worker import IntegrationWorker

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
    database = Database.from_settings(settings)  # restricted role, RLS applies
    runtime, http = build_runtime(settings, redis.client)
    worker = IntegrationWorker(database, runtime, concurrency=settings.worker_concurrency)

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
