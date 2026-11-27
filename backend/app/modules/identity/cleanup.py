"""Delete expired login sessions, refresh tokens and password-reset tokens.

    python -m app.modules.identity.cleanup

Schedule it (e.g. hourly) with cron, Windows Task Scheduler or a Kubernetes
CronJob; Sprint 5 background workers can call ``cleanup_expired_auth_data``
directly. See docs/architecture.md ("Session cleanup").

Safety properties:

* **Active sessions are never touched.** A session is deleted only when it
  ended (expired or revoked) more than ``retention`` ago. Its refresh tokens
  are deleted with it, never before: used tokens of a live session are what
  makes refresh-token *reuse detection* work.
* **Bounded batches, short locks.** Each batch deletes at most ``batch_size``
  rows in its own short transaction, using ``FOR UPDATE SKIP LOCKED`` so it
  never waits for (or blocks) a sign-in that is using a row.
* **Idempotent and concurrency-safe.** Running it twice, or from two machines
  at once, is harmless: the second run simply finds nothing to delete.
* Runs as the restricted runtime role (it needs only DELETE on these tables).
"""

import asyncio
import logging
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from sqlalchemy import ColumnElement, Delete, delete, exists, or_, select

from app.core.config import Settings, get_settings
from app.core.logging import configure_logging
from app.db.session import Database
from app.modules.identity.models import AuthSession, PasswordResetToken, RefreshToken

logger = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class CleanupResult:
    refresh_tokens: int = 0
    sessions: int = 0
    password_reset_tokens: int = 0


def _ended_before(cutoff: datetime) -> ColumnElement[bool]:
    """The session expired, or was revoked, before cutoff (never an active one)."""
    return or_(AuthSession.expires_at < cutoff, AuthSession.revoked_at < cutoff)


def _refresh_token_batch(cutoff: datetime, batch_size: int) -> Delete:
    batch = (
        select(RefreshToken.id)
        .join(AuthSession, AuthSession.id == RefreshToken.session_id)
        .where(_ended_before(cutoff))
        .limit(batch_size)
        .with_for_update(of=RefreshToken, skip_locked=True)
    )
    return delete(RefreshToken).where(RefreshToken.id.in_(batch.scalar_subquery()))


def _session_batch(cutoff: datetime, batch_size: int) -> Delete:
    # Only sessions whose tokens are already gone, so a delete never cascades
    # into an unbounded number of token rows.
    batch = (
        select(AuthSession.id)
        .where(
            _ended_before(cutoff),
            ~exists().where(RefreshToken.session_id == AuthSession.id),
        )
        .limit(batch_size)
        .with_for_update(skip_locked=True)
    )
    return delete(AuthSession).where(AuthSession.id.in_(batch.scalar_subquery()))


def _reset_token_batch(cutoff: datetime, batch_size: int) -> Delete:
    batch = (
        select(PasswordResetToken.id)
        .where(or_(PasswordResetToken.expires_at < cutoff, PasswordResetToken.used_at < cutoff))
        .limit(batch_size)
        .with_for_update(skip_locked=True)
    )
    return delete(PasswordResetToken).where(PasswordResetToken.id.in_(batch.scalar_subquery()))


async def _drain(database: Database, statement: Delete, batch_size: int, max_batches: int) -> int:
    total = 0
    for _ in range(max_batches):
        async with database.engine.begin() as connection:  # one short transaction per batch
            deleted = (await connection.execute(statement)).rowcount
        total += deleted
        if deleted < batch_size:
            break
        await asyncio.sleep(0)  # let other work run between batches
    return total


async def cleanup_expired_auth_data(
    database: Database,
    *,
    retention: timedelta,
    batch_size: int = 1000,
    max_batches: int = 1000,
    now: datetime | None = None,
) -> CleanupResult:
    if batch_size < 1 or max_batches < 1:
        raise ValueError("batch_size and max_batches must be positive")
    cutoff = (now or datetime.now(UTC)) - retention
    result = CleanupResult(
        refresh_tokens=await _drain(
            database, _refresh_token_batch(cutoff, batch_size), batch_size, max_batches
        ),
        sessions=await _drain(
            database, _session_batch(cutoff, batch_size), batch_size, max_batches
        ),
        password_reset_tokens=await _drain(
            database, _reset_token_batch(cutoff, batch_size), batch_size, max_batches
        ),
    )
    logger.info(
        "Expired authentication data cleaned up",
        extra={
            "refresh_tokens": result.refresh_tokens,
            "sessions": result.sessions,
            "password_reset_tokens": result.password_reset_tokens,
            "cutoff": cutoff.isoformat(),
        },
    )
    return result


async def run(settings: Settings) -> CleanupResult:
    database = Database.from_settings(settings)
    try:
        return await cleanup_expired_auth_data(
            database,
            retention=timedelta(days=settings.auth_cleanup_retention_days),
            batch_size=settings.auth_cleanup_batch_size,
        )
    finally:
        await database.dispose()


def main() -> int:
    settings = get_settings()
    configure_logging(settings)
    result = asyncio.run(run(settings))
    print(
        f"Deleted {result.sessions} sessions, {result.refresh_tokens} refresh tokens, "
        f"{result.password_reset_tokens} password-reset tokens."
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
