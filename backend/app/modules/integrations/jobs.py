"""Creating sync jobs (manual, scheduled or webhook-triggered) and handing
them to the worker.

Duplicate-job protection is enforced by PostgreSQL: a partial unique index
allows at most ONE pending/running job per connection and object type. A
second request for the same work is reported as "already queued" instead of
starting a parallel sync.
"""

import logging
import random
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime

from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings
from app.db.repository import violated_constraint
from app.modules.integrations.crypto import Cipher
from app.modules.integrations.models import (
    ACTIVE_SYNC_STATUSES,
    IntegrationConnection,
    IntegrationEvent,
    SyncJob,
    SyncObjectType,
    SyncStatus,
    SyncTrigger,
    SyncType,
)
from app.modules.integrations.providers.registry import ProviderRegistry
from app.modules.integrations.queue import WorkKind, WorkQueue

logger = logging.getLogger(__name__)

_ONE_ACTIVE = "uq_sync_jobs_one_active_per_object"

# Order matters: companies first, so contacts/deals can link to them.
SYNC_ORDER = (
    SyncObjectType.COMPANY,
    SyncObjectType.CONTACT,
    SyncObjectType.LEAD,
    SyncObjectType.DEAL,
)


@dataclass
class IntegrationRuntime:
    """Everything integration code needs, built once per process."""

    settings: Settings
    registry: ProviderRegistry
    cipher: Cipher
    queue: WorkQueue | None


@dataclass
class SyncRequestResult:
    created: list[SyncJob]
    already_active: list[SyncObjectType]


def record_integration_event(
    session: AsyncSession,
    connection: IntegrationConnection,
    event_type: str,
    message: str,
    *,
    level: str = "info",
    metadata: dict[str, object] | None = None,
) -> None:
    session.add(
        IntegrationEvent(
            organization_id=connection.organization_id,
            integration_connection_id=connection.id,
            event_type=event_type,
            level=level,
            message=message[:500],
            event_metadata=dict(metadata or {}),
        )
    )


async def create_sync_jobs(
    session: AsyncSession,
    connection: IntegrationConnection,
    object_types: list[SyncObjectType],
    *,
    sync_type: SyncType,
    trigger: SyncTrigger,
    requested_by_user_id: uuid.UUID | None,
    max_attempts: int,
) -> SyncRequestResult:
    """Insert one pending job per object type (not committed)."""
    result = SyncRequestResult(created=[], already_active=[])
    ordered = [t for t in SYNC_ORDER if t in object_types]
    for object_type in ordered:
        job = SyncJob(
            organization_id=connection.organization_id,
            integration_connection_id=connection.id,
            object_type=object_type.value,
            sync_type=sync_type.value,
            trigger=trigger.value,
            status=SyncStatus.PENDING.value,
            requested_by_user_id=requested_by_user_id,
            max_attempts=max_attempts,
            # Published in SYNC_ORDER; the per-connection lock then runs them
            # one at a time, so companies normally sync before contacts.
            run_after=datetime.now(UTC),
        )
        try:
            async with session.begin_nested():
                session.add(job)
                await session.flush()
        except IntegrityError as exc:
            if violated_constraint(exc) != _ONE_ACTIVE:
                raise
            result.already_active.append(object_type)
            continue
        result.created.append(job)
    return result


async def publish_jobs(session: AsyncSession, queue: WorkQueue | None, jobs: list[SyncJob]) -> None:
    """After COMMIT: tell the worker. If Redis is down, the sweeper re-publishes."""
    if queue is None:
        return
    published: list[uuid.UUID] = []
    for job in jobs:
        if await queue.publish(WorkKind.SYNC_JOB, job.organization_id, job.id):
            published.append(job.id)
    if published:
        await session.execute(
            update(SyncJob)
            .where(SyncJob.id.in_(published), SyncJob.status == SyncStatus.PENDING.value)
            .values(enqueued_at=datetime.now(UTC))
        )
        await session.commit()


async def active_jobs(session: AsyncSession, connection: IntegrationConnection) -> list[SyncJob]:
    rows = await session.scalars(
        select(SyncJob).where(
            SyncJob.organization_id == connection.organization_id,
            SyncJob.integration_connection_id == connection.id,
            SyncJob.status.in_([s.value for s in ACTIVE_SYNC_STATUSES]),
        )
    )
    return list(rows)


def backoff_seconds(settings: Settings, attempt: int, retry_after: float | None) -> float:
    """Exponential back-off with jitter: base * 2^(attempt-1), capped, plus up
    to one base interval of randomness so many failing jobs do not retry in
    lock-step. A provider's Retry-After is always respected."""
    base = settings.sync_retry_base_seconds
    delay = min(settings.sync_retry_max_seconds, base * 2 ** max(attempt - 1, 0))
    delay += random.uniform(0, base)  # noqa: S311 - jitter, not security
    if retry_after is not None:
        delay = max(delay, retry_after)
    return float(delay)
