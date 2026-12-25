"""Executing one sync job (called by the worker, never inside an HTTP request).

Tenant safety: the worker receives (organization_id, job_id) from Redis. It
opens a database session for THAT organization (Row-Level Security context)
and loads the job and its connection there. A forged or mis-routed message
naming the wrong organization finds nothing and is rejected, because RLS
hides other organizations' jobs. The worker has no way to "see across".

Reliability:
* claim: ``UPDATE ... WHERE status='pending'`` -> only one worker wins;
* per-connection Redis lock -> one sync per connection at a time (also keeps
  token refresh and provider rate limits sane);
* a background heartbeat (every lease/3 seconds, independent of how long a
  provider call takes) keeps ``heartbeat_at`` fresh and extends the lock; a
  crashed worker's job is detected by its stale heartbeat and retried;
* retryable errors (rate limits, provider outages, timeouts) -> exponential
  back-off up to ``max_attempts``; non-retryable (revoked access, missing
  permissions, bad configuration) -> failed immediately;
* the incremental cursor only advances when the whole job succeeded, and
  never past "job start minus ``CURSOR_OVERLAP``": a record edited in the CRM
  while this job was running is read again by the next incremental sync.
"""

import asyncio
import contextlib
import logging
import uuid
from datetime import UTC, datetime, timedelta
from enum import StrEnum

from redis.exceptions import RedisError
from sqlalchemy import select, update
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.session import Database
from app.db.tenancy import set_current_organization
from app.modules.integrations.credentials import get_access, get_connection
from app.modules.integrations.crypto import DecryptionError, EncryptionNotConfiguredError
from app.modules.integrations.ingestion import (
    MAX_SAMPLE_IDS,
    IngestionEngine,
    IngestionStats,
    MissingLink,
)
from app.modules.integrations.jobs import (
    IntegrationRuntime,
    backoff_seconds,
    record_integration_event,
)
from app.modules.integrations.models import (
    ConnectionStatus,
    ExternalObject,
    ExternalRecordMapping,
    IntegrationConnection,
    SyncCursor,
    SyncJob,
    SyncObjectType,
    SyncStatus,
    SyncType,
)
from app.modules.integrations.providers.base import (
    ConnectionAccess,
    IntegrationProvider,
    ProviderError,
    ProviderErrorCode,
    RecordPage,
    parse_timestamp,
)

logger = logging.getLogger(__name__)

LOCK_RETRY_SECONDS = 15
# provider_metadata key: legacy staged deals were rebuilt as opportunities.
STAGED_DEALS_REBUILT = "staged_deals_rebuilt_at"
# Records changed in the provider during a run may be missed by that run
# (offset paging over data that moves); the next run re-reads this window.
CURSOR_OVERLAP = timedelta(minutes=5)


class JobResult(StrEnum):
    COMPLETED = "completed"
    COMPLETED_WITH_ERRORS = "completed_with_errors"
    FAILED = "failed"
    RETRY_SCHEDULED = "retry_scheduled"
    CANCELLED = "cancelled"
    NOT_FOUND = "not_found"  # wrong organization, or deleted: nothing done
    NOT_PENDING = "not_pending"  # already taken / finished / cancelled
    BUSY = "busy"  # connection locked by another job; re-queued


class _CancelledError(Exception):
    pass


class _JobFailureError(Exception):
    def __init__(
        self, code: str, message: str, *, retryable: bool, retry_after: float | None = None
    ):
        super().__init__(message)
        self.code = code
        self.message = message[:500]
        self.retryable = retryable
        self.retry_after = retry_after


async def _tenant_session(database: Database, organization_id: uuid.UUID) -> AsyncSession:
    session = database.session_factory()
    await set_current_organization(session, organization_id)
    return session


async def _load_job(
    session: AsyncSession, organization_id: uuid.UUID, job_id: uuid.UUID
) -> SyncJob | None:
    job: SyncJob | None = await session.scalar(
        select(SyncJob).where(SyncJob.organization_id == organization_id, SyncJob.id == job_id)
    )
    return job


async def run_sync_job(
    database: Database,
    runtime: IntegrationRuntime,
    organization_id: uuid.UUID,
    job_id: uuid.UUID,
    *,
    worker_id: str,
) -> JobResult:
    settings = runtime.settings
    # 1. Verify: the job must exist IN THIS ORGANIZATION (RLS + explicit filter).
    async with await _tenant_session(database, organization_id) as session:
        job = await _load_job(session, organization_id, job_id)
        if job is None:
            logger.warning(
                "Rejected sync work: job not found in the stated organization",
                extra={"job_id": str(job_id), "organization_id": str(organization_id)},
            )
            return JobResult.NOT_FOUND
        if job.status != SyncStatus.PENDING.value or job.run_after > datetime.now(UTC):
            return JobResult.NOT_PENDING
        connection_id = job.integration_connection_id

    # 2. One sync per connection at a time. The owner token is unique per job
    #    run, so one consumer can never release a lock another consumer of the
    #    same worker process now holds.
    lock_ttl_ms = settings.sync_lease_seconds * 1000
    lock_owner = f"{worker_id}:{job_id}"
    queue = runtime.queue
    if queue is not None and not await queue.acquire_connection_lock(
        connection_id, lock_owner, lock_ttl_ms
    ):
        async with await _tenant_session(database, organization_id) as session:
            await session.execute(
                update(SyncJob)
                .where(SyncJob.id == job_id, SyncJob.status == SyncStatus.PENDING.value)
                .values(
                    run_after=datetime.now(UTC) + timedelta(seconds=LOCK_RETRY_SECONDS),
                    enqueued_at=None,
                )
            )
            await session.commit()
        return JobResult.BUSY

    try:
        # 3. Claim: only one worker can move it from pending to running.
        async with await _tenant_session(database, organization_id) as session:
            claimed = await session.execute(
                update(SyncJob)
                .where(
                    SyncJob.organization_id == organization_id,
                    SyncJob.id == job_id,
                    SyncJob.status == SyncStatus.PENDING.value,
                )
                .values(
                    status=SyncStatus.RUNNING.value,
                    worker_id=worker_id,
                    attempts=SyncJob.attempts + 1,
                    started_at=datetime.now(UTC),
                    heartbeat_at=datetime.now(UTC),
                    completed_at=None,
                )
            )
            await session.commit()
            if getattr(claimed, "rowcount", 0) != 1:
                return JobResult.NOT_PENDING

        heartbeat = asyncio.create_task(
            _heartbeat(
                database, runtime, organization_id, job_id, connection_id, worker_id, lock_owner
            ),
            name=f"heartbeat-{job_id}",
        )
        try:
            async with asyncio.timeout(settings.sync_job_timeout_seconds):
                stats = await _execute(database, runtime, organization_id, job_id, lock_owner)
        except _CancelledError:
            return await _finish_cancelled(database, organization_id, job_id)
        except _JobFailureError as failure:
            return await _finish_failed(database, runtime, organization_id, job_id, failure)
        except TimeoutError:
            return await _finish_failed(
                database,
                runtime,
                organization_id,
                job_id,
                _JobFailureError(
                    "job_timeout", "The sync took longer than allowed", retryable=True
                ),
            )
        except asyncio.CancelledError:
            # Worker shutting down: hand the job back so it is picked up again.
            with contextlib.suppress(Exception):
                await asyncio.shield(_requeue(database, organization_id, job_id))
            raise
        except Exception as exc:  # unexpected bug or database problem: retry, bounded
            logger.exception("Sync job crashed", extra={"job_id": str(job_id)})
            return await _finish_failed(
                database,
                runtime,
                organization_id,
                job_id,
                _JobFailureError(
                    "internal_error", f"Unexpected error ({type(exc).__name__})", retryable=True
                ),
            )
        finally:
            heartbeat.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await heartbeat
        return await _finish_success(database, organization_id, job_id, stats)
    finally:
        if queue is not None:
            await queue.release_connection_lock(connection_id, lock_owner)


async def _heartbeat(
    database: Database,
    runtime: IntegrationRuntime,
    organization_id: uuid.UUID,
    job_id: uuid.UUID,
    connection_id: uuid.UUID,
    worker_id: str,
    lock_owner: str,
) -> None:
    """While the job runs: prove it is alive, even during a slow provider call.

    Without this, one page that takes longer than the lease (timeouts, rate-
    limit waits, a token refresh) would look like a dead worker, and the
    sweeper would start the same job a second time in parallel.
    """
    settings = runtime.settings
    interval = max(settings.sync_lease_seconds / 3, 1.0)
    while True:
        await asyncio.sleep(interval)
        try:
            async with await _tenant_session(database, organization_id) as session:
                await session.execute(
                    update(SyncJob)
                    .where(
                        SyncJob.organization_id == organization_id,
                        SyncJob.id == job_id,
                        SyncJob.status == SyncStatus.RUNNING.value,
                        SyncJob.worker_id == worker_id,
                    )
                    .values(heartbeat_at=datetime.now(UTC))
                )
                await session.commit()
            if runtime.queue is not None:
                await runtime.queue.extend_connection_lock(
                    connection_id, lock_owner, settings.sync_lease_seconds * 1000
                )
        except (SQLAlchemyError, RedisError, OSError):  # a missed beat is not fatal
            logger.warning("Sync heartbeat failed", extra={"job_id": str(job_id)})


async def _with_access(
    database: Database,
    runtime: IntegrationRuntime,
    provider: IntegrationProvider,
    organization_id: uuid.UUID,
    connection_id: uuid.UUID,
    *,
    force_refresh: bool = False,
    rejected: str | None = None,
) -> ConnectionAccess:
    """Get a valid token in its own short transaction (releases the refresh lock fast)."""
    async with await _tenant_session(database, organization_id) as session:
        connection = await get_connection(session, organization_id, connection_id, lock=False)
        if connection is None:
            raise _JobFailureError(
                "connection_not_found", "Connection no longer exists", retryable=False
            )
        try:
            access = await get_access(
                session,
                runtime.cipher,
                provider,
                connection,
                force_refresh=force_refresh,
                rejected_access_token=rejected,
            )
        except ProviderError:
            await session.commit()  # persist reauth_required status, if set
            raise
        await session.commit()
        return access


async def _execute(
    database: Database,
    runtime: IntegrationRuntime,
    organization_id: uuid.UUID,
    job_id: uuid.UUID,
    lock_owner: str,
) -> IngestionStats:
    settings = runtime.settings
    async with await _tenant_session(database, organization_id) as session:
        job = await _load_job(session, organization_id, job_id)
        if job is None:
            raise _JobFailureError("job_not_found", "Job disappeared", retryable=False)
        connection = await get_connection(session, organization_id, job.integration_connection_id)
        if connection is None:
            raise _JobFailureError(
                "connection_not_found", "Connection no longer exists", retryable=False
            )
        if connection.status in (
            ConnectionStatus.DISCONNECTED.value,
            ConnectionStatus.REAUTH_REQUIRED.value,
        ):
            raise _JobFailureError(
                f"connection_{connection.status}",
                "The integration must be reconnected before it can sync",
                retryable=False,
            )
        provider = runtime.registry.get(connection.provider)
        object_type = SyncObjectType(job.object_type)
        if object_type not in provider.supported_objects:
            raise _JobFailureError(
                "unsupported_object",
                f"{provider.display_name} cannot sync {object_type}",
                retryable=False,
            )
        cursor = await session.scalar(
            select(SyncCursor).where(
                SyncCursor.organization_id == organization_id,
                SyncCursor.integration_connection_id == connection.id,
                SyncCursor.object_type == object_type.value,
            )
        )
        since = (
            parse_timestamp(cursor.cursor_value)
            if job.sync_type == SyncType.INCREMENTAL.value and cursor and cursor.cursor_value
            else None
        )
        actor = job.requested_by_user_id or connection.connected_by_user_id
        connection_id = connection.id
        started_at = job.started_at or datetime.now(UTC)
        # Sprint 4A-2: deals staged by Sprint 3 (external_objects) are rebuilt
        # as opportunities from FRESH CRM data by one full read. Staged rows are
        # kept; a marker on the connection makes this happen only once.
        rebuild_staged = (
            object_type is SyncObjectType.DEAL
            and STAGED_DEALS_REBUILT not in connection.provider_metadata
            and await _has_unmapped_staged_deals(session, organization_id, connection.id)
        )
        if rebuild_staged:
            since = None

    stats = IngestionStats()
    initial_since = since
    newest_seen = since
    page_token: str | None = None
    previous_versions: set[tuple[str, datetime]] = set()
    try:
        access = await _with_access(database, runtime, provider, organization_id, connection_id)
        while True:
            page = await _fetch(
                database,
                runtime,
                provider,
                organization_id,
                connection_id,
                access,
                object_type,
                since,
                page_token,
            )
            access = page[1]
            # Pages may overlap at their boundary: a record already read on the
            # page before, in the same version, is not counted twice.
            versions = {(r.external_id, r.updated_at) for r in page[0].records if r.updated_at}
            records = [
                r for r in page[0].records if (r.external_id, r.updated_at) not in previous_versions
            ]
            previous_versions = versions
            async with await _tenant_session(database, organization_id) as session:
                job = await _load_job(session, organization_id, job_id)
                connection_row = await get_connection(session, organization_id, connection_id)
                if job is None or connection_row is None:
                    raise _JobFailureError(
                        "job_not_found", "Job or connection disappeared", retryable=False
                    )
                if job.cancel_requested:
                    raise _CancelledError()
                engine = IngestionEngine(session, connection_row, stats, actor_user_id=actor)
                for record in records:
                    await engine.ingest(record)
                    if record.updated_at and (
                        newest_seen is None or record.updated_at > newest_seen
                    ):
                        newest_seen = record.updated_at
                await engine.settle_taken_values()
                _warn_missing_links(session, connection_row, job, engine.missing_links)
                # Stored priorities (Sprint 4E-3b.3): once per page, last.
                await engine.invalidate_priorities()
                _copy_stats(job, stats)
                job.heartbeat_at = datetime.now(UTC)
                await session.commit()
            if runtime.queue is not None:
                await runtime.queue.extend_connection_lock(
                    connection_id, lock_owner, settings.sync_lease_seconds * 1000
                )

            if page[0].next_page_token:
                page_token = page[0].next_page_token
                continue
            if page[0].needs_full_read and since is not None:
                logger.info(
                    "Incremental sync continues as a full read", extra={"job_id": str(job_id)}
                )
                since, page_token = None, None
                continue
            break
    except ProviderError as exc:
        raise _JobFailureError(
            exc.code.value, exc.message, retryable=exc.retryable, retry_after=exc.retry_after
        ) from None
    except (DecryptionError, EncryptionNotConfiguredError) as exc:
        raise _JobFailureError("credentials_unreadable", str(exc), retryable=False) from None

    if object_type in (SyncObjectType.COMPANY, SyncObjectType.CONTACT):
        await _restore_links(database, organization_id, connection_id, object_type, stats, actor)

    # Success: advance the cursor (only now, after every page was stored).
    async with await _tenant_session(database, organization_id) as session:
        cursor = await session.scalar(
            select(SyncCursor).where(
                SyncCursor.organization_id == organization_id,
                SyncCursor.integration_connection_id == connection_id,
                SyncCursor.object_type == object_type.value,
            )
        )
        if cursor is None:
            cursor = SyncCursor(
                organization_id=organization_id,
                integration_connection_id=connection_id,
                object_type=object_type.value,
            )
            session.add(cursor)
        if stats.retry_without_timestamp:
            # A record failed for a retryable reason and has no timestamp: do not
            # move the cursor at all, so the next sync reads it again.
            pass
        elif newest_seen is not None:
            # Never past (job start - overlap): edits made in the CRM while we
            # were paging are picked up again next time (re-reading is
            # idempotent; missing an edit is not). Never move backwards.
            value = min(newest_seen, started_at - CURSOR_OVERLAP)
            if initial_since is not None:
                value = max(value, initial_since)
            if stats.retry_from is not None:
                # Never past the earliest record that failed for a retryable
                # reason (incremental reads use ">=", so it is read again).
                value = min(value, stats.retry_from)
            cursor.cursor_value = value.isoformat()
        cursor.last_successful_sync_at = datetime.now(UTC)
        if rebuild_staged and not (stats.retry_from or stats.retry_without_timestamp):
            connection_row = await get_connection(session, organization_id, connection_id)
            if connection_row is not None:
                connection_row.provider_metadata = {
                    **connection_row.provider_metadata,
                    STAGED_DEALS_REBUILT: datetime.now(UTC).isoformat(),
                }
                record_integration_event(
                    session,
                    connection_row,
                    "sync.staged_deals_rebuilt",
                    "Deals staged before Sprint 4 were re-read and imported as opportunities "
                    "(the staged copies are kept)",
                )
        await session.commit()
    return stats


_LINK_NOUNS = {
    SyncObjectType.COMPANY: ("company", "companies"),
    SyncObjectType.CONTACT: ("contact", "contacts"),
}


def _warn_missing_links(
    session: AsyncSession,
    connection: IntegrationConnection,
    job: SyncJob,
    missing: list[MissingLink],
) -> None:
    """Warn about records stored without their CRM company or contact.

    Written in the SAME transaction as those records: both are saved or
    neither is. A job that fails later cannot lose the warning, and its retry
    does not repeat it (the records are then already waiting)."""
    groups: dict[tuple[SyncObjectType, bool], list[str]] = {}
    for link in missing:
        groups.setdefault((link.kind, link.deleted_in_revnex), []).append(link.external_id)
    for (kind, deleted), ids in sorted(groups.items()):
        noun, plural = _LINK_NOUNS[kind]
        if deleted:
            problem = f"a {noun} that was deleted in REVNEX"
            advice = f"It is not imported again: choose another {noun} in REVNEX or in the CRM."
        else:
            problem = f"a {noun} that is not in REVNEX"
            advice = (
                f"Sync {plural}: the link is restored once that {noun} is imported. If the "
                f"{noun} sync skips it (no name) or reports duplicate_in_source, correct it in "
                f"the CRM or choose a {noun} in REVNEX."
            )
        record_integration_event(
            session,
            connection,
            f"sync.{noun}_links_missing",
            f"{len(ids)} {job.object_type} record(s) belong to {problem}, so they have no "
            f"{noun}. {advice} CRM record ids: {', '.join(ids[:5])}",
            level="warning",
            metadata={
                "job_id": str(job.id),
                "object_type": job.object_type,
                "reason": "deleted_in_revnex" if deleted else "not_imported",
                "count": len(ids),
                "external_ids": ids[:MAX_SAMPLE_IDS],
            },
        )


async def _restore_links(
    database: Database,
    organization_id: uuid.UUID,
    connection_id: uuid.UUID,
    kind: SyncObjectType,
    stats: IngestionStats,
    actor_user_id: uuid.UUID | None,
) -> None:
    """Companies (or contacts) were synced: link the records that waited for one
    of them (Sprints N7-02.1 / N7-02.2). Their own cursors have already moved
    past them, so no later sync of their own would. One transaction per batch.

    Never fails the job: the records synced are stored, and whatever was not
    restored still waits and is tried again after the next sync."""
    after: uuid.UUID | None = None
    while True:
        restored_before = stats.links_restored[kind.value]
        try:
            async with await _tenant_session(database, organization_id) as session:
                connection = await get_connection(session, organization_id, connection_id)
                if connection is None:
                    return
                engine = IngestionEngine(session, connection, stats, actor_user_id=actor_user_id)
                after = await engine.restore_links(kind, after)
                await engine.invalidate_priorities()  # last step before the commit
                await session.commit()
        except Exception as exc:  # noqa: BLE001 - reported below, never fatal
            stats.links_restored[kind.value] = restored_before  # rolled back
            stats.note(f"link_restore_failed:{kind.value}", "whole batch")
            logger.warning(
                "Restoring CRM links failed",
                extra={"link": kind.value, "error_type": type(exc).__name__},
            )
            return
        if after is None:
            return


async def _has_unmapped_staged_deals(
    session: AsyncSession, organization_id: uuid.UUID, connection_id: uuid.UUID
) -> bool:
    """Legacy staged deals of this connection that have no opportunity yet."""
    mapped = (
        select(ExternalRecordMapping.id)
        .where(
            ExternalRecordMapping.organization_id == organization_id,
            ExternalRecordMapping.integration_connection_id == connection_id,
            ExternalRecordMapping.object_type == SyncObjectType.DEAL.value,
            ExternalRecordMapping.external_record_id == ExternalObject.external_record_id,
        )
        .exists()
    )
    found = await session.scalar(
        select(ExternalObject.id)
        .where(
            ExternalObject.organization_id == organization_id,
            ExternalObject.integration_connection_id == connection_id,
            ExternalObject.object_type == SyncObjectType.DEAL.value,
            ~mapped,
        )
        .limit(1)
    )
    return found is not None


async def _fetch(
    database: Database,
    runtime: IntegrationRuntime,
    provider: IntegrationProvider,
    organization_id: uuid.UUID,
    connection_id: uuid.UUID,
    access: ConnectionAccess,
    object_type: SyncObjectType,
    since: datetime | None,
    page_token: str | None,
) -> tuple[RecordPage, ConnectionAccess]:
    """One page; on 401 refresh the token ONCE and retry."""
    try:
        page = await provider.fetch_page(
            access,
            object_type,
            since=since,
            page_token=page_token,
            page_size=runtime.settings.sync_page_size,
        )
        return page, access
    except ProviderError as exc:
        if exc.code is not ProviderErrorCode.UNAUTHORIZED:
            raise
    access = await _with_access(
        database,
        runtime,
        provider,
        organization_id,
        connection_id,
        force_refresh=True,
        rejected=access.access_token,
    )
    try:
        page = await provider.fetch_page(
            access,
            object_type,
            since=since,
            page_token=page_token,
            page_size=runtime.settings.sync_page_size,
        )
    except ProviderError as exc:
        if exc.code is ProviderErrorCode.UNAUTHORIZED:
            # A fresh token is also rejected: access was revoked.
            raise ProviderError(ProviderErrorCode.AUTH_REVOKED, exc.message) from None
        raise
    return page, access


def _copy_stats(job: SyncJob, stats: IngestionStats) -> None:
    job.records_fetched = stats.fetched
    job.records_created = stats.created
    job.records_updated = stats.updated
    job.records_unchanged = stats.unchanged
    job.records_skipped = stats.skipped
    job.records_failed = stats.failed
    job.conflicts = stats.conflicts
    job.error_summary = stats.summary()


async def _finish_success(
    database: Database, organization_id: uuid.UUID, job_id: uuid.UUID, stats: IngestionStats
) -> JobResult:
    status = (
        SyncStatus.COMPLETED_WITH_ERRORS if stats.failed or stats.skipped else SyncStatus.COMPLETED
    )
    async with await _tenant_session(database, organization_id) as session:
        job = await _load_job(session, organization_id, job_id)
        if job is None:
            return JobResult.NOT_FOUND
        connection = await get_connection(session, organization_id, job.integration_connection_id)
        _copy_stats(job, stats)
        job.status = status.value
        job.completed_at = datetime.now(UTC)
        job.error_code = None
        if connection is not None:
            connection.last_synced_at = job.completed_at
            if connection.status == ConnectionStatus.ERROR.value:
                connection.status = ConnectionStatus.CONNECTED.value
            record_integration_event(
                session,
                connection,
                "sync.completed",
                f"{job.object_type} sync {status.value.replace('_', ' ')}: "
                f"{stats.created} created, {stats.updated} updated, "
                f"{stats.unchanged} unchanged, {stats.skipped} skipped, {stats.failed} failed",
                level="warning" if status is SyncStatus.COMPLETED_WITH_ERRORS else "info",
                metadata={"job_id": str(job.id), "object_type": job.object_type},
            )
        await session.commit()
    return JobResult(status.value)


async def _finish_failed(
    database: Database,
    runtime: IntegrationRuntime,
    organization_id: uuid.UUID,
    job_id: uuid.UUID,
    failure: _JobFailureError,
) -> JobResult:
    async with await _tenant_session(database, organization_id) as session:
        job = await _load_job(session, organization_id, job_id)
        if job is None:
            return JobResult.NOT_FOUND
        connection = await get_connection(session, organization_id, job.integration_connection_id)
        now = datetime.now(UTC)
        job.error_code = failure.code
        job.error_summary = failure.message
        if failure.retryable and job.attempts < job.max_attempts:
            delay = backoff_seconds(runtime.settings, job.attempts, failure.retry_after)
            job.status = SyncStatus.PENDING.value
            job.run_after = now + timedelta(seconds=delay)
            job.enqueued_at = None  # the sweeper publishes it when it is due
            job.worker_id = None
            result = JobResult.RETRY_SCHEDULED
            message = f"{job.object_type} sync will retry in {int(delay)} s ({failure.code})"
            level = "warning"
        else:
            job.status = SyncStatus.FAILED.value
            job.completed_at = now
            result = JobResult.FAILED
            message = f"{job.object_type} sync failed ({failure.code})"
            level = "error"
        if connection is not None:
            connection.last_error_at = now
            connection.last_error_code = failure.code
            connection.last_error_message = failure.message
            if failure.code == ProviderErrorCode.AUTH_REVOKED.value:
                connection.status = ConnectionStatus.REAUTH_REQUIRED.value
            elif (
                result is JobResult.FAILED and connection.status == ConnectionStatus.CONNECTED.value
            ):
                connection.status = ConnectionStatus.ERROR.value
            record_integration_event(
                session,
                connection,
                "sync.failed" if result is JobResult.FAILED else "sync.retry_scheduled",
                message,
                level=level,
                metadata={"job_id": str(job.id), "attempt": job.attempts, "code": failure.code},
            )
        await session.commit()
    return result


async def _finish_cancelled(
    database: Database, organization_id: uuid.UUID, job_id: uuid.UUID
) -> JobResult:
    async with await _tenant_session(database, organization_id) as session:
        job = await _load_job(session, organization_id, job_id)
        if job is None:
            return JobResult.NOT_FOUND
        job.status = SyncStatus.CANCELLED.value
        job.completed_at = datetime.now(UTC)
        await session.commit()
    return JobResult.CANCELLED


async def _requeue(database: Database, organization_id: uuid.UUID, job_id: uuid.UUID) -> None:
    async with await _tenant_session(database, organization_id) as session:
        await session.execute(
            update(SyncJob)
            .where(SyncJob.id == job_id, SyncJob.status == SyncStatus.RUNNING.value)
            .values(
                status=SyncStatus.PENDING.value,
                run_after=datetime.now(UTC),
                enqueued_at=None,
                worker_id=None,
            )
        )
        await session.commit()


async def recover_stale_job(
    database: Database, organization_id: uuid.UUID, job_id: uuid.UUID, stale_before: datetime
) -> bool:
    """A worker died mid-job (no heartbeat): put the job back in the queue,
    or fail it if it has used all attempts."""
    async with await _tenant_session(database, organization_id) as session:
        job = await session.scalar(
            select(SyncJob)
            .where(
                SyncJob.organization_id == organization_id,
                SyncJob.id == job_id,
                SyncJob.status == SyncStatus.RUNNING.value,
                SyncJob.heartbeat_at < stale_before,
            )
            .with_for_update(skip_locked=True)
        )
        if job is None:
            return False
        connection = await get_connection(session, organization_id, job.integration_connection_id)
        job.worker_id = None
        job.error_code = "worker_lost"
        job.error_summary = "The worker stopped responding; the job was restarted"
        if job.attempts >= job.max_attempts:
            job.status = SyncStatus.FAILED.value
            job.completed_at = datetime.now(UTC)
        else:
            job.status = SyncStatus.PENDING.value
            job.run_after = datetime.now(UTC)
            job.enqueued_at = None
        if connection is not None:
            record_integration_event(
                session,
                connection,
                "sync.worker_lost",
                f"{job.object_type} sync was interrupted and has been "
                + ("failed" if job.status == SyncStatus.FAILED.value else "re-queued"),
                level="warning",
                metadata={"job_id": str(job.id)},
            )
        await session.commit()
        return True
