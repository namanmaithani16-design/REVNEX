"""The integration worker process: consumes the Redis stream and sweeps.

Start it with ``python -m app.worker`` (Docker: the ``worker`` service).

Two loops:

* **Consumers** (``WORKER_CONCURRENCY``): read work messages and run them
  (sync jobs, webhook events). A message is acknowledged only after it was
  handled; if this process dies, another worker reclaims it.
* **Sweeper** (every ``WORKER_POLL_SECONDS``): asks PostgreSQL what is due —
  retries whose back-off has elapsed, jobs whose worker died (stale
  heartbeat), scheduled syncs, webhook events that were never queued — and
  (re)publishes them. This is what makes Redis a *wake-up* channel and
  PostgreSQL the source of truth: nothing is lost if Redis restarts.

Finding "what is due" spans all organizations, which Row-Level Security
normally forbids. The sweeper therefore calls one narrow SECURITY DEFINER
function (``revnex_integration_due_work``, migration 0004) that returns only
``(kind, record id, organization id)`` triples. Every actual read or write
then happens in a session for that one organization, under RLS.
"""

import asyncio
import contextlib
import logging
import socket
import uuid
from datetime import UTC, datetime, timedelta

from sqlalchemy import select, text, update

from app.db.session import Database
from app.db.tenancy import set_current_organization
from app.modules.engagement.refresh import refresh_all
from app.modules.integrations.jobs import IntegrationRuntime, create_sync_jobs, publish_jobs
from app.modules.integrations.models import (
    ConnectionStatus,
    IntegrationConnection,
    SyncJob,
    SyncStatus,
    SyncTrigger,
    SyncType,
)
from app.modules.integrations.queue import WorkKind, WorkMessage, WorkQueue
from app.modules.integrations.sync import recover_stale_job, run_sync_job
from app.modules.integrations.webhooks import process_webhook_event
from app.modules.intelligence.loop import PriorityLoop

logger = logging.getLogger(__name__)

# Under the integrations lock prefix, so test fixtures clean it like the others.
ENGAGEMENT_DAILY_KEY = "revnex:integrations:lock:engagement-daily"
ENGAGEMENT_DAILY_MS = 24 * 60 * 60 * 1000


def default_worker_id() -> str:
    return f"{socket.gethostname()}-{uuid.uuid4().hex[:8]}"


class IntegrationWorker:
    def __init__(
        self,
        database: Database,
        runtime: IntegrationRuntime,
        *,
        worker_id: str | None = None,
        concurrency: int = 2,
        priority: PriorityLoop | None = None,
    ) -> None:
        if runtime.queue is None:
            raise RuntimeError("The integration worker needs Redis (REDIS_URL).")
        self.database = database
        self.runtime = runtime
        self.queue: WorkQueue = runtime.queue
        self.worker_id = worker_id or default_worker_id()
        self.concurrency = concurrency
        self.settings = runtime.settings
        # Sprint 4E-3b.2c: the priority loop, only when PRIORITY_WORKER_ENABLED
        # (built and verified by app/worker.py). Its own task: a slow priority
        # cycle never delays the integration consumers or the sweeper.
        self.priority = priority

    # --- one unit of work --------------------------------------------------------------

    async def handle(self, message: WorkMessage) -> str:
        if message.kind is WorkKind.SYNC_JOB:
            result = await run_sync_job(
                self.database,
                self.runtime,
                message.organization_id,
                message.record_id,
                worker_id=self.worker_id,
            )
            return result.value
        return await process_webhook_event(
            self.database, self.runtime, message.organization_id, message.record_id
        )

    async def handle_and_ack(self, message: WorkMessage) -> str | None:
        try:
            result = await self.handle(message)
        except asyncio.CancelledError:
            raise
        except Exception:
            # Not acknowledged: the message is reclaimed and retried later.
            logger.exception("Work item failed", extra={"kind": message.kind.value})
            return None
        await self.queue.ack(message.message_id)
        logger.info(
            "Work item handled",
            extra={
                "kind": message.kind.value,
                "result": result,
                "record_id": str(message.record_id),
            },
        )
        return result

    # --- sweeper ------------------------------------------------------------------------

    async def sweep_once(self, now: datetime | None = None) -> dict[str, int]:
        now = now or datetime.now(UTC)
        stale_before = now - timedelta(seconds=self.settings.sync_lease_seconds)
        async with self.database.session_factory() as session:
            rows = list(
                await session.execute(
                    text(
                        "SELECT kind, record_id, organization_id "
                        "FROM public.revnex_integration_due_work(:stale_before, :now)"
                    ),
                    {"stale_before": stale_before, "now": now},
                )
            )
        counts = {"published": 0, "recovered": 0, "scheduled": 0}
        for kind, record_id, organization_id in rows:
            try:
                if kind == "stale_job":
                    if await recover_stale_job(
                        self.database, organization_id, record_id, stale_before
                    ):
                        counts["recovered"] += 1
                        await self._publish_job(organization_id, record_id)
                elif kind == "due_job":
                    await self._publish_job(organization_id, record_id)
                    counts["published"] += 1
                elif kind == "scheduled_connection":
                    counts["scheduled"] += await self._schedule(organization_id, record_id, now)
                elif kind == "webhook_event":
                    await self.queue.publish(WorkKind.WEBHOOK_EVENT, organization_id, record_id)
                    counts["published"] += 1
            except Exception:
                logger.exception("Sweeper item failed", extra={"kind": kind})
        # Messages a crashed consumer never acknowledged.
        for message in await self.queue.reclaim(
            f"{self.worker_id}-sweeper", min_idle_ms=self.settings.sync_lease_seconds * 1000
        ):
            await self.handle_and_ack(message)
        counts["engagement_snapshots"] = await self._daily_engagement(now)
        return counts

    async def _daily_engagement(self, now: datetime) -> int:
        """Engagement refresh (Sprint 4C) at most once per day across ALL workers:
        whoever sets the Redis key first runs it; the key expires after a day.
        On failure the key is removed so the next sweep tries again."""
        claimed = await self.queue.redis.set(
            ENGAGEMENT_DAILY_KEY, self.worker_id, nx=True, px=ENGAGEMENT_DAILY_MS
        )
        if not claimed:
            return 0
        try:
            return await refresh_all(self.database, now=now)
        except Exception:
            logger.exception("Daily engagement refresh failed")
            await self.queue.redis.delete(ENGAGEMENT_DAILY_KEY)
            return 0

    async def _publish_job(self, organization_id: uuid.UUID, job_id: uuid.UUID) -> None:
        if await self.queue.publish(WorkKind.SYNC_JOB, organization_id, job_id):
            async with self.database.session_factory() as session:
                await set_current_organization(session, organization_id)
                await session.execute(
                    update(SyncJob)
                    .where(
                        SyncJob.organization_id == organization_id,
                        SyncJob.id == job_id,
                        SyncJob.status == SyncStatus.PENDING.value,
                    )
                    .values(enqueued_at=datetime.now(UTC))
                )
                await session.commit()

    async def _schedule(
        self, organization_id: uuid.UUID, connection_id: uuid.UUID, now: datetime
    ) -> int:
        async with self.database.session_factory() as session:
            await set_current_organization(session, organization_id)
            connection: IntegrationConnection | None = await session.scalar(
                select(IntegrationConnection)
                .where(
                    IntegrationConnection.organization_id == organization_id,
                    IntegrationConnection.id == connection_id,
                )
                .with_for_update(skip_locked=True)
            )
            if (
                connection is None
                or connection.sync_interval_minutes is None
                or connection.status
                not in (ConnectionStatus.CONNECTED.value, ConnectionStatus.ERROR.value)
            ):
                return 0
            provider = self.runtime.registry.get(connection.provider)
            result = await create_sync_jobs(
                session,
                connection,
                provider.supported_objects,
                sync_type=SyncType.INCREMENTAL,
                trigger=SyncTrigger.SCHEDULED,
                requested_by_user_id=None,
                max_attempts=self.settings.sync_max_attempts,
            )
            connection.last_scheduled_sync_at = now
            await session.commit()
            await publish_jobs(session, self.queue, result.created)
            return len(result.created)

    # --- loops ----------------------------------------------------------------------------

    async def _consume(self, index: int, stop: asyncio.Event) -> None:
        consumer = f"{self.worker_id}-{index}"
        block_ms = int(self.settings.worker_poll_seconds * 1000)
        while not stop.is_set():
            try:
                messages = await self.queue.read(consumer, block_ms=block_ms)
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.exception("Could not read from the work stream; retrying")
                await asyncio.sleep(self.settings.worker_poll_seconds)
                continue
            for message in messages:
                await self.handle_and_ack(message)

    async def _sweep(self, stop: asyncio.Event) -> None:
        while not stop.is_set():
            try:
                await self.sweep_once()
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.exception("Sweeper run failed")
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(stop.wait(), timeout=self.settings.worker_poll_seconds)

    async def run(self, stop: asyncio.Event, *, shutdown_grace_seconds: float = 30.0) -> None:
        await self.queue.ensure_group()
        logger.info("Integration worker started", extra={"worker_id": self.worker_id})
        tasks = [
            asyncio.create_task(self._consume(i, stop), name=f"consumer-{i}")
            for i in range(self.concurrency)
        ]
        tasks.append(asyncio.create_task(self._sweep(stop), name="sweeper"))
        if self.priority is not None:
            tasks.append(asyncio.create_task(self.priority.run(stop), name="priority"))
        try:
            await stop.wait()
        except asyncio.CancelledError:
            # Ctrl+C on Windows (no signal handlers) CANCELS this task instead
            # of setting ``stop``: shut down the same way, THEN propagate, so no
            # child task still uses Redis / HTTP / the database when the caller
            # closes them.
            stop.set()
            await self._shutdown(tasks, shutdown_grace_seconds)
            raise
        await self._shutdown(tasks, shutdown_grace_seconds)

    async def _shutdown(self, tasks: list[asyncio.Task[None]], grace_seconds: float) -> None:
        """``stop`` is set: let current work finish within the grace period,
        then cancel what is left. Every child task has finished on return,
        even if this shutdown is itself cancelled (a second Ctrl+C)."""
        logger.info("Integration worker stopping; letting current jobs finish")
        try:
            await asyncio.wait(tasks, timeout=grace_seconds)
        finally:
            for task in tasks:
                if not task.done():
                    task.cancel()  # a cancelled sync hands its job back to the queue
            results = await asyncio.gather(*tasks, return_exceptions=True)
            for task, result in zip(tasks, results, strict=True):
                # Cancellation is expected here; a real failure of a child task
                # must not disappear silently (type only: never the message).
                if isinstance(result, Exception):
                    logger.error(
                        "Worker task failed",
                        extra={"task": task.get_name(), "error_type": type(result).__name__},
                    )
        logger.info("Integration worker stopped", extra={"worker_id": self.worker_id})
