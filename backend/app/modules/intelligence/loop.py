"""The priority worker loop (Sprint 4E-3b.2c, Phase 2b-2c; docs/priority-worker.md).

Runs inside the background worker (``IntegrationWorker.run``) as its own task,
only when ``PRIORITY_WORKER_ENABLED`` is true (default false). Every
``PRIORITY_POLL_SECONDS`` one CYCLE, within a time budget (3 x the poll
interval), in this order:

1. ``fanout``: currency threshold requests -> ``refresh.process_fanout``
   (marks the affected companies / orphans dirty, generation-safe completion);
2. ``company_missing`` / ``orphan_missing`` (every 300 s): the missing rows
   are created pending (``store.ensure_pending_*``, short committed
   transactions per organization), so step 3 / 4 computes them;
3. ``company_due`` -> ``refresh.process_company_batch``, per organization;
4. ``orphan_due`` -> ``refresh.process_orphan_batch``, per organization.

Discovery is the narrow SECURITY DEFINER function ``revnex_priority_due_work``
(migration 0014; identifiers only, keyset-paged). Every READ or WRITE then
happens in a session for ONE organization, under Row-Level Security. Kinds 3
and 4 keep a ROTATING in-memory cursor: a cycle resumes after the last key the
previous cycle processed and wraps around once, so a backlog never starves the
organizations with the highest ids. Nothing is persisted: PostgreSQL holds all
state (due rows stay due until a compare-and-swap write succeeds), so a crash
or restart loses nothing.

DEADLOCK SAFETY ("the worker yields"): every priority transaction sets
``lock_timeout = PRIORITY_LOCK_TIMEOUT_MS``, which must be STRICTLY below the
smallest ``deadlock_timeout`` that applies to the worker's and the API's
transactions. The PRIMARY defence is the shared lock order (the worker never
waits on advisory locks and takes rows in ascending order); the timeout is the
second one. In a cycle that an application transaction CLOSES, the worker
(waiting longer) always times out first. In a cycle the WORKER closes, the
application backend's own deadlock check (deadlock_timeout after IT began
waiting) can still run first when the worker joined less than
``deadlock_timeout`` but more than ``deadlock_timeout - lock_timeout`` after
it; the application transaction is then the victim. A smaller lock timeout
narrows that window; it cannot remove it.
``verify_deadlock_safety`` reads the session value AND every
database / role override (``pg_db_role_setting``) for this database and the
roles ``revnex_app`` / ``revnex_worker``; if anything cannot be read or parsed
it FAILS CLOSED. It runs at worker startup (the worker refuses to start) and at
the start of every cycle (the cycle is skipped).
"""

import asyncio
import contextlib
import logging
import re
import time
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError

from app.core.config import Settings
from app.db.session import Database
from app.modules.intelligence import refresh, store
from app.modules.intelligence.refresh import Clock, Outcome
from app.modules.intelligence.rules import MODEL_VERSION

logger = logging.getLogger(__name__)

MISSING_SCAN_SECONDS = 300.0
CYCLE_BUDGET_FACTOR = 3  # cycle budget = 3 x PRIORITY_POLL_SECONDS
ORPHAN_BATCH_FACTOR = 4  # orphans per transaction = 4 x PRIORITY_BATCH_SIZE
# The roles whose transactions can wait on (or be waited on by) the worker's.
RUNTIME_ROLES = ("revnex_app", "revnex_worker")

Key = tuple[uuid.UUID, uuid.UUID]  # (organization_id, entity_id), the discovery order

_DISCOVER = text(
    "SELECT organization_id, entity_id FROM public.revnex_priority_due_work("
    ":kind, :model, :now, CAST(:after_org AS uuid), CAST(:after_id AS uuid), :limit)"
)
_SET_STATEMENT_TIMEOUT = text("SELECT set_config('statement_timeout', :value, true)")
# Every deadlock_timeout that can apply: this session's value (server, database
# and worker-role settings), plus each override stored for this database (or
# all databases) and for all roles or one of the runtime roles.
_DEADLOCK_SETTINGS = text(
    """
    SELECT 'session' AS source, setting || coalesce(unit, '') AS value
    FROM pg_catalog.pg_settings WHERE name = 'deadlock_timeout'
    UNION ALL
    SELECT CASE WHEN s.setdatabase = 0 THEN 'all databases' ELSE 'this database' END
           || CASE WHEN s.setrole = 0 THEN '' ELSE ', role ' || r.rolname END,
           substr(c.entry, length('deadlock_timeout=') + 1)
    FROM pg_catalog.pg_db_role_setting s
    LEFT JOIN pg_catalog.pg_roles r ON r.oid = s.setrole
    CROSS JOIN LATERAL unnest(s.setconfig) AS c(entry)
    WHERE c.entry LIKE 'deadlock_timeout=%'
      AND (s.setdatabase = 0
           OR s.setdatabase = (SELECT oid FROM pg_catalog.pg_database
                               WHERE datname = current_database()))
      AND (s.setrole = 0 OR r.rolname = ANY(:roles))
    """
)
_DURATION = re.compile(r"\s*(\d+(?:\.\d+)?)\s*(us|ms|s|min|h|d)?\s*")
_UNIT_MS = {
    "us": 0.001,
    "ms": 1.0,
    "s": 1000.0,
    "min": 60_000.0,
    "h": 3_600_000.0,
    "d": 86_400_000.0,
}


class PrioritySafetyError(RuntimeError):
    """The lock-timeout guarantee could not be verified (or does not hold)."""


def parse_duration_ms(value: str) -> float:
    """A PostgreSQL time setting (no unit = milliseconds) in milliseconds."""
    match = _DURATION.fullmatch(value)
    if match is None:
        raise PrioritySafetyError("an unreadable deadlock_timeout setting was found")
    return float(match.group(1)) * _UNIT_MS[match.group(2) or "ms"]


@dataclass(frozen=True)
class DeadlockSafety:
    lock_timeout_ms: int
    deadlock_timeout_ms: float  # the SMALLEST effective value found
    sources: tuple[str, ...]  # where the values came from


def check_lock_timeout(lock_timeout_ms: int, settings: list[tuple[str, str]]) -> DeadlockSafety:
    """``settings``: (source, value) pairs. The session value must be present;
    every value must parse; ``lock_timeout_ms`` must be strictly lower than
    the smallest. Raises PrioritySafetyError otherwise (fail closed)."""
    if not any(source == "session" for source, _ in settings):
        raise PrioritySafetyError("the effective deadlock_timeout could not be read")
    values = {source: parse_duration_ms(value) for source, value in settings}
    smallest = min(values.values())
    if smallest <= 0:
        raise PrioritySafetyError("deadlock_timeout is not positive")
    if not lock_timeout_ms < smallest:
        raise PrioritySafetyError(
            f"PRIORITY_LOCK_TIMEOUT_MS ({lock_timeout_ms} ms) must be strictly below the "
            f"effective deadlock_timeout ({smallest:g} ms)"
        )
    return DeadlockSafety(lock_timeout_ms, smallest, tuple(sorted(values)))


async def verify_deadlock_safety(database: Database, lock_timeout_ms: int) -> DeadlockSafety:
    try:
        async with database.engine.connect() as connection:
            rows = await connection.execute(_DEADLOCK_SETTINGS, {"roles": list(RUNTIME_ROLES)})
            settings = [(str(row[0]), str(row[1])) for row in rows]
    except SQLAlchemyError as exc:
        raise PrioritySafetyError(
            f"deadlock_timeout could not be verified ({type(exc).__name__})"
        ) from None
    return check_lock_timeout(lock_timeout_ms, settings)


def _order(key: Key) -> tuple[str, str]:
    # str order == PostgreSQL uuid order, so this is the discovery order.
    return str(key[0]), str(key[1])


def organization_chunks(keys: list[Key], size: int) -> list[tuple[uuid.UUID, list[Key]]]:
    """Consecutive keys of ONE organization, at most ``size`` per chunk, in
    discovery order (a batch never mixes organizations)."""
    chunks: list[tuple[uuid.UUID, list[Key]]] = []
    for key in keys:
        if chunks and chunks[-1][0] == key[0] and len(chunks[-1][1]) < size:
            chunks[-1][1].append(key)
        else:
            chunks.append((key[0], [key]))
    return chunks


@dataclass
class CycleReport:
    counts: dict[str, int] = field(default_factory=dict)
    budget_exhausted: bool = False
    skipped: str | None = None  # why the whole cycle was skipped

    def add(self, name: str, amount: int = 1) -> None:
        if amount:
            self.counts[name] = self.counts.get(name, 0) + amount


ChunkHandler = Callable[[uuid.UUID, list[Key]], Awaitable[None]]


class PriorityLoop:
    def __init__(
        self,
        database: Database,
        settings: Settings,
        *,
        clock: Clock = refresh._utc_now,
        missing_scan_seconds: float = MISSING_SCAN_SECONDS,
    ) -> None:
        self.database = database
        self.clock = clock
        self.poll_seconds = settings.priority_poll_seconds
        self.batch_size = settings.priority_batch_size
        self.orphan_batch_size = settings.priority_batch_size * ORPHAN_BATCH_FACTOR
        self.page_size = settings.priority_discovery_page_size
        self.lock_timeout_ms = settings.priority_lock_timeout_ms
        self.statement_timeout_ms = settings.priority_statement_timeout_seconds * 1000
        self.budget_seconds = settings.priority_poll_seconds * CYCLE_BUDGET_FACTOR
        self.missing_scan_seconds = missing_scan_seconds
        self.cursors: dict[str, Key | None] = {}
        self._last_missing_scan: float | None = None

    async def verify(self) -> DeadlockSafety:
        return await verify_deadlock_safety(self.database, self.lock_timeout_ms)

    # --- the loop -------------------------------------------------------------------------

    async def run(self, stop: asyncio.Event) -> None:
        logger.info(
            "Priority worker started",
            extra={"lock_timeout_ms": self.lock_timeout_ms, "poll_seconds": self.poll_seconds},
        )
        while not stop.is_set():
            try:
                report = await self.run_cycle(stop)
                if report.counts or report.skipped:
                    logger.info(
                        "Priority cycle",
                        extra={
                            **report.counts,
                            "budget_exhausted": report.budget_exhausted,
                            "skipped": report.skipped,
                        },
                    )
            except Exception as exc:  # noqa: BLE001 - logged redacted; the loop must survive
                logger.error("Priority cycle failed", extra={"error_type": type(exc).__name__})
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(stop.wait(), timeout=self.poll_seconds)
        logger.info("Priority worker stopped")

    async def run_cycle(
        self,
        stop: asyncio.Event | None = None,
        *,
        budget_seconds: float | None = None,
        max_batches: int | None = None,
    ) -> CycleReport:
        """One cycle (see the module docstring). Stops between batches when
        ``stop`` is set or the budget (time, or ``max_batches`` handler calls:
        tests use that to observe the rotating cursors) is used up; the cursors
        keep the position for the next cycle."""
        report = CycleReport()
        batches = 0
        try:
            await self.verify()
        except PrioritySafetyError as exc:
            logger.error("Priority cycle skipped: %s", exc)
            report.skipped = "deadlock_safety"
            return report
        now = refresh._aware_now(self.clock)  # the discovery clock of this cycle
        deadline = time.monotonic() + (
            self.budget_seconds if budget_seconds is None else budget_seconds
        )

        def stopping() -> bool:
            if stop is not None and stop.is_set():
                return True
            if time.monotonic() >= deadline or (max_batches is not None and batches >= max_batches):
                report.budget_exhausted = True
                return True
            return False

        def counted(handler: ChunkHandler) -> ChunkHandler:
            async def call(org: uuid.UUID, keys: list[Key]) -> None:
                nonlocal batches
                batches += 1
                await handler(org, keys)

            return call

        async def fanout(org: uuid.UUID, keys: list[Key]) -> None:
            for _, request_id in keys:
                result = await refresh.process_fanout(
                    self.database,
                    org,
                    request_id,
                    clock=self.clock,
                    lock_timeout_ms=self.lock_timeout_ms,
                    statement_timeout_ms=self.statement_timeout_ms,
                )
                report.add(f"fanout_{result.status.value}")

        async def ensure(org: uuid.UUID, keys: list[Key], *, companies: bool) -> None:
            ids = [entity_id for _, entity_id in keys]
            try:
                async with self.database.session_factory() as session:
                    # Multi-row INSERT ... ON CONFLICT can wait on another
                    # transaction's uncommitted row: lock_timeout too (yield).
                    await refresh._begin(
                        session, org, self.lock_timeout_ms, self.statement_timeout_ms
                    )
                    if companies:
                        created = await store.ensure_pending_companies(session, org, ids)
                    else:
                        created = await store.ensure_pending_orphans(session, org, ids)
                    await session.commit()
                report.add("pending_created", len(created))
            except SQLAlchemyError as exc:
                code, _ = refresh.classify_database_error(exc)
                refresh._log_failure("pending", org, None, code, exc)
                report.add("pending_failed", len(ids))

        async def companies(org: uuid.UUID, keys: list[Key]) -> None:
            result = await refresh.process_company_batch(
                self.database,
                org,
                [entity_id for _, entity_id in keys],
                clock=self.clock,
                lock_timeout_ms=self.lock_timeout_ms,
                statement_timeout_ms=self.statement_timeout_ms,
            )
            self._count(report, "company", result.outcomes, result.fallback)

        async def orphans(org: uuid.UUID, keys: list[Key]) -> None:
            result = await refresh.process_orphan_batch(
                self.database,
                org,
                [entity_id for _, entity_id in keys],
                clock=self.clock,
                lock_timeout_ms=self.lock_timeout_ms,
                statement_timeout_ms=self.statement_timeout_ms,
            )
            self._count(report, "orphan", result.outcomes, result.fallback)

        scan_missing = self._last_missing_scan is None or (
            time.monotonic() - self._last_missing_scan >= self.missing_scan_seconds
        )
        steps: list[tuple[str, ChunkHandler, int, bool]] = [("fanout", fanout, 1, False)]
        if scan_missing:
            steps += [
                (
                    "company_missing",
                    lambda o, k: ensure(o, k, companies=True),
                    self.page_size,
                    False,
                ),
                (
                    "orphan_missing",
                    lambda o, k: ensure(o, k, companies=False),
                    self.page_size,
                    False,
                ),
            ]
        steps += [
            ("company_due", companies, self.batch_size, True),
            ("orphan_due", orphans, self.orphan_batch_size, True),
        ]
        for kind, handler, size, rotate in steps:
            if stopping():
                break
            await self._walk(
                kind, counted(handler), size, now=now, rotate=rotate, stopping=stopping
            )
            if kind == "orphan_missing":
                self._last_missing_scan = time.monotonic()
        return report

    @staticmethod
    def _count(
        report: CycleReport, entity: str, outcomes: dict[uuid.UUID, Outcome], fallback: bool
    ) -> None:
        for outcome in outcomes.values():
            report.add(f"{entity}_{outcome.value}")
        if fallback:
            report.add(f"{entity}_fallback")

    # --- discovery ------------------------------------------------------------------------

    async def discover(self, kind: str, *, now: datetime, after: Key | None) -> list[Key]:
        async with self.database.engine.begin() as connection:
            await connection.execute(
                _SET_STATEMENT_TIMEOUT, {"value": f"{self.statement_timeout_ms}ms"}
            )
            rows = await connection.execute(
                _DISCOVER,
                {
                    "kind": kind,
                    "model": MODEL_VERSION,
                    "now": now,
                    "after_org": after[0] if after else None,
                    "after_id": after[1] if after else None,
                    "limit": self.page_size,
                },
            )
            return [(row[0], row[1]) for row in rows]

    async def _walk(
        self,
        kind: str,
        handler: ChunkHandler,
        size: int,
        *,
        now: datetime,
        rotate: bool,
        stopping: Callable[[], bool],
    ) -> None:
        """At most ONE pass over ``kind``. With ``rotate``, the pass starts
        after the stored cursor, runs to the end, then wraps around up to the
        start; the cursor always holds the last key handed to ``handler``."""
        start = self.cursors.get(kind) if rotate else None
        cursor = start
        second_lap = False
        while True:
            page = await self.discover(kind, now=now, after=cursor)
            more = len(page) == self.page_size
            if second_lap and start is not None:
                before_start = [k for k in page if _order(k) <= _order(start)]
                more = more and len(before_start) == len(page)
                page = before_start
            for org, chunk in organization_chunks(page, size):
                await handler(org, chunk)
                cursor = chunk[-1]
                if rotate:
                    self.cursors[kind] = cursor
                if stopping():
                    return
            if more:
                continue
            if start is not None and not second_lap:
                second_lap, cursor = True, None  # wrap around once
                continue
            if rotate:
                self.cursors[kind] = None  # a full pass: next cycle starts at the beginning
            return


def describe(safety: DeadlockSafety) -> dict[str, Any]:
    return {
        "lock_timeout_ms": safety.lock_timeout_ms,
        "deadlock_timeout_ms": safety.deadlock_timeout_ms,
        "deadlock_timeout_sources": list(safety.sources),
    }
