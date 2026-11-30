"""Priority batch processors (Sprint 4E-3b.2c, Phase 2b-2b).

``process_company_batch`` and ``process_orphan_batch`` recompute the stored
priority-v1 results of one organization's companies / orphan opportunities.
They are called by the priority worker (Phase 2b-2c; NOT wired yet) with ids
from the discovery function, and reuse the existing pieces only: the shared
loader (``service.load_intelligence_facts``), the rules
(``service.evaluate_company_context`` / ``rules.evaluate_opportunity``),
``validity.next_change_at``, the projections and the ``store`` primitives.

COMPANY BATCH (one transaction, T2), following the store's caller contract:
 1. tenant context; optional ``lock_timeout`` / ``statement_timeout`` (the
    worker passes them so that it, not a user's transaction, yields);
 2. ``try_lock_companies``: advisory locks WITHOUT waiting; busy = skipped;
 3. ``capture_company_revisions(mark=False)``: the last COMMITTED revisions,
    explicitly read (no self-mark, never N - 1); no row = skipped (the
    missing-row stage creates rows);
 4. ONE ``now``, then the facts, the rules, ``next_change_at``, projections;
    an evaluation / validity error affects only that company;
 5. write phase: ``lock_and_read_company_revisions`` (rows locked only now);
    a changed revision = superseded; ``lock_group_rows`` (one ascending
    sequence); ``write_company_result`` with its mandatory compare-and-swap;
 6. commit. Then, each in its OWN transaction, ``record_failure`` with the
    revision captured in step 3.
ORPHAN BATCH: the same without advisory locks (orphans have none):
``read_orphan_revisions``, ``now``, facts, rules (the API's orphan
arguments), ``lock_and_read_orphan_revisions``, then ``write_orphan_result``
or - when the opportunity is no longer an open orphan (closed, deleted or
moved into a company) - ``delete_orphan_result``; both compare-and-swap.
Group rows are never touched (``read_orphan_revisions`` excludes them).

A database error aborts the whole batch transaction (nothing of it remains).
A batch of several entities then falls back to one transaction per entity,
each RECAPTURING its revision and RELOADING its facts. Transient errors (lock
timeout 55P03, deadlock 40P01, serialization 40001) mean "busy, next cycle":
never a back-off. Logs carry ids, error codes, exception types and SQLSTATEs
only - never names, summaries, SQL parameters or exception messages.
"""

import logging
import uuid
from collections.abc import Awaitable, Callable, Iterable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from enum import StrEnum
from typing import Literal

from sqlalchemy import select, text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.session import Database
from app.db.tenancy import set_current_organization
from app.modules.intelligence import rules, store
from app.modules.intelligence.models import PriorityFanoutRequest
from app.modules.intelligence.service import evaluate_company_context, load_intelligence_facts
from app.modules.intelligence.validity import next_change_at
from app.modules.opportunities.models import Opportunity, OpportunityStatus

logger = logging.getLogger(__name__)

# SQLSTATE -> error code. Transient contention: busy, retried next cycle, no back-off.
TRANSIENT_SQLSTATES: dict[str, str] = {
    "55P03": "lock_timeout",
    "40P01": "deadlock",
    "40001": "serialization_failure",
}
_STATEMENT_TIMEOUT = "57014"  # query_canceled (statement_timeout): a real failure
_MAX_TIMEOUT_MS = 600_000
_SET_TIMEOUT = text("SELECT set_config(:name, :value, true)")

Clock = Callable[[], datetime]


def _utc_now() -> datetime:
    return datetime.now(UTC)


class Outcome(StrEnum):
    WRITTEN = "written"  # a new result was stored (compare-and-swap succeeded)
    DELETED = "deleted"  # an obsolete orphan row was removed
    SUPERSEDED = "superseded"  # a newer revision was committed meanwhile: left dirty
    BUSY = "busy"  # advisory lock held elsewhere, or transient contention
    MISSING = "missing"  # no (orphan) priority row: left to the missing-row stage
    GONE = "gone"  # the entity or its row was deleted meanwhile
    FAILED = "failed"  # evaluation / validity / database error (back-off attempted)


@dataclass
class BatchResult:
    """Per-entity outcome of one call. ``errors`` holds the error code of
    FAILED entities (and of BUSY ones caused by transient errors);
    ``backed_off`` the entities whose back-off was recorded."""

    entity: Literal["company", "orphan"]
    outcomes: dict[uuid.UUID, Outcome] = field(default_factory=dict)
    errors: dict[uuid.UUID, str] = field(default_factory=dict)
    backed_off: set[uuid.UUID] = field(default_factory=set)
    fallback: bool = False  # the batch transaction failed; entities were retried one by one

    def ids(self, outcome: Outcome) -> list[uuid.UUID]:
        return sorted((i for i, o in self.outcomes.items() if o is outcome), key=str)

    def counts(self) -> dict[str, int]:
        return {o.value: len(self.ids(o)) for o in Outcome if self.ids(o)}


@dataclass
class _Attempt:
    """What one transaction learned. ``observed`` is filled BEFORE the facts are
    loaded and survives a rollback: it is the pre-attempt committed revision
    ``record_failure`` needs."""

    observed: dict[uuid.UUID, int] = field(default_factory=dict)
    outcomes: dict[uuid.UUID, Outcome] = field(default_factory=dict)
    errors: dict[uuid.UUID, str] = field(default_factory=dict)


# --- helpers ------------------------------------------------------------------------------------


def normalize_ids(ids: Iterable[uuid.UUID]) -> list[uuid.UUID]:
    """Unique, ascending (str order = PostgreSQL uuid order); UUIDs only."""
    values = list(ids)
    if any(not isinstance(value, uuid.UUID) for value in values):
        raise TypeError("ids must be uuid.UUID values")
    return sorted(set(values), key=str)


def sqlstate_of(exc: BaseException) -> str | None:
    """The PostgreSQL SQLSTATE of a SQLAlchemy / driver error, if any."""
    orig = getattr(exc, "orig", None)
    for candidate in (orig, exc):
        value = getattr(candidate, "sqlstate", None) or getattr(candidate, "pgcode", None)
        if isinstance(value, str):
            return value
    return None


def classify_database_error(exc: BaseException) -> tuple[str, bool]:
    """(error code, transient). Transient = busy; never backed off."""
    state = sqlstate_of(exc)
    if state in TRANSIENT_SQLSTATES:
        return TRANSIENT_SQLSTATES[state], True
    if state == _STATEMENT_TIMEOUT:
        return "statement_timeout", False
    return "database_error", False


def classify_evaluation_error(exc: BaseException) -> str:
    # store.check_validity / project_* raise ValueError for an invalid window.
    return "validity_error" if isinstance(exc, ValueError) else "evaluation_error"


def _check_timeout(name: str, value: int | None) -> None:
    if value is not None and not (
        isinstance(value, int) and not isinstance(value, bool) and 0 < value <= _MAX_TIMEOUT_MS
    ):
        raise ValueError(
            f"{name} must be an integer number of milliseconds in 1..{_MAX_TIMEOUT_MS}"
        )


def _aware_now(clock: Clock) -> datetime:
    now = clock()
    if now.tzinfo is None or now.utcoffset() is None:
        raise ValueError("the clock must return timezone-aware datetimes")
    return now.astimezone(UTC)


async def _begin(
    session: AsyncSession,
    organization_id: uuid.UUID,
    lock_timeout_ms: int | None,
    statement_timeout_ms: int | None,
) -> None:
    """Tenant context and transaction-local timeouts (``set_config(..., true)``
    = SET LOCAL; they end with the transaction)."""
    await set_current_organization(session, organization_id)
    for name, value in (
        ("lock_timeout", lock_timeout_ms),
        ("statement_timeout", statement_timeout_ms),
    ):
        if value is not None:
            await session.execute(_SET_TIMEOUT, {"name": name, "value": f"{value}ms"})


def _log_failure(
    entity: str,
    organization_id: uuid.UUID,
    entity_id: uuid.UUID | None,
    code: str,
    exc: BaseException,
) -> None:
    # Redacted: ids, code, exception TYPE and SQLSTATE only (no message, no SQL).
    logger.warning(
        "Priority %s processing failed",
        entity,
        extra={
            "organization_id": str(organization_id),
            "entity_id": str(entity_id) if entity_id else None,
            "error_code": code,
            "error_type": type(exc).__name__,
            "sqlstate": sqlstate_of(exc),
        },
    )


# --- company batch ------------------------------------------------------------------------------


async def _company_attempt(
    database: Database,
    organization_id: uuid.UUID,
    ids: list[uuid.UUID],
    attempt: _Attempt,
    *,
    clock: Clock,
    lock_timeout_ms: int | None,
    statement_timeout_ms: int | None,
) -> None:
    async with database.session_factory() as session:
        await _begin(session, organization_id, lock_timeout_ms, statement_timeout_ms)
        locked = await store.try_lock_companies(session, organization_id, ids)
        for company_id in ids:
            if company_id not in locked:
                attempt.outcomes[company_id] = Outcome.BUSY
        # Step 1 of the caller contract: the committed revisions, under the
        # advisory locks, BEFORE any fact is read.
        attempt.observed = await store.capture_company_revisions(
            session, organization_id, locked, mark=False
        )
        for company_id in locked:
            if company_id not in attempt.observed:
                attempt.outcomes[company_id] = Outcome.MISSING
        captured = normalize_ids(attempt.observed)
        if not captured:  # nothing to compute: release the locks
            await session.commit()
            return
        now = _aware_now(clock)  # one instant for facts, rules, validity, evaluated_at
        facts = await load_intelligence_facts(session, organization_id, now, company_ids=captured)

        computed: dict[uuid.UUID, tuple[store.CompanyRow, list[store.OpportunityRow]]] = {}
        for company_id in captured:
            context = facts.contexts.get(company_id)
            if context is None:  # deleted after the capture
                attempt.outcomes[company_id] = Outcome.GONE
                continue
            try:
                company, opportunities = evaluate_company_context(context, now)
                valid_until = next_change_at(
                    now,
                    opportunities=context.opportunities,
                    signals=context.signals,
                    activity=context.activity,
                    snapshot=context.snapshot,
                    next_company_activity_at=facts.upcoming.next_company_activity_at.get(
                        company_id
                    ),
                    next_opportunity_activity_at=facts.upcoming.next_opportunity_activity_at,
                )
                row = store.project_company(
                    company, owner_user_id=context.company.owner_user_id, valid_until=valid_until
                )
                group = [
                    store.project_opportunity(o, valid_until=valid_until) for o in opportunities
                ]
            # Deliberately broad: ANY evaluation error is isolated to this company
            # (nothing is written for it) and logged redacted, never with its message.
            except Exception as exc:  # noqa: BLE001
                code = classify_evaluation_error(exc)
                _log_failure("company", organization_id, company_id, code, exc)
                attempt.outcomes[company_id] = Outcome.FAILED
                attempt.errors[company_id] = code
                continue
            computed[company_id] = (row, group)

        if computed:
            # Write phase: only now are rows locked (category 2, then 3, ascending).
            current = await store.lock_and_read_company_revisions(
                session, organization_id, computed
            )
            kept: list[uuid.UUID] = []
            for company_id in normalize_ids(computed):
                if company_id not in current:
                    attempt.outcomes[company_id] = Outcome.GONE
                elif current[company_id] != attempt.observed[company_id]:
                    attempt.outcomes[company_id] = Outcome.SUPERSEDED
                else:
                    kept.append(company_id)
            await store.lock_group_rows(
                session,
                organization_id,
                opportunity_ids=[o.opportunity_id for c in kept for o in computed[c][1]],
                company_ids=kept,
            )
            for company_id in kept:
                row, group = computed[company_id]
                written = await store.write_company_result(
                    session,
                    organization_id,
                    row,
                    seen_revision=attempt.observed[company_id],
                    opportunities=group,
                )
                attempt.outcomes[company_id] = Outcome.WRITTEN if written else Outcome.SUPERSEDED
        await session.commit()


async def process_company_batch(
    database: Database,
    organization_id: uuid.UUID,
    company_ids: Iterable[uuid.UUID],
    *,
    clock: Clock = _utc_now,
    lock_timeout_ms: int | None = None,
    statement_timeout_ms: int | None = None,
) -> BatchResult:
    """Recompute the stored priorities of ``company_ids`` (one organization).
    See the module docstring for the exact sequence and guarantees."""
    _check_timeout("lock_timeout_ms", lock_timeout_ms)
    _check_timeout("statement_timeout_ms", statement_timeout_ms)
    ids = normalize_ids(company_ids)
    result = BatchResult(entity="company")
    if not ids:
        return result

    async def attempt_for(batch: list[uuid.UUID], attempt: _Attempt) -> None:
        await _company_attempt(
            database,
            organization_id,
            batch,
            attempt,
            clock=clock,
            lock_timeout_ms=lock_timeout_ms,
            statement_timeout_ms=statement_timeout_ms,
        )

    await _run(
        database,
        organization_id,
        ids,
        result,
        attempt_for,
        clock=clock,
        timeouts=(lock_timeout_ms, statement_timeout_ms),
    )
    return result


# --- orphan batch -------------------------------------------------------------------------------


async def _orphan_attempt(
    database: Database,
    organization_id: uuid.UUID,
    ids: list[uuid.UUID],
    attempt: _Attempt,
    *,
    clock: Clock,
    lock_timeout_ms: int | None,
    statement_timeout_ms: int | None,
) -> None:
    async with database.session_factory() as session:
        await _begin(session, organization_id, lock_timeout_ms, statement_timeout_ms)
        # Committed revisions of ORPHAN rows only; group rows are never returned.
        attempt.observed = await store.read_orphan_revisions(session, organization_id, ids)
        for opportunity_id in ids:
            if opportunity_id not in attempt.observed:
                attempt.outcomes[opportunity_id] = Outcome.MISSING
        captured = normalize_ids(attempt.observed)
        if not captured:
            await session.commit()
            return
        now = _aware_now(clock)
        facts = await load_intelligence_facts(session, organization_id, now, orphan_ids=captured)
        loaded = {o.id: o for o in facts.orphan_opportunities}

        computed: dict[uuid.UUID, store.OpportunityRow] = {}
        obsolete: list[uuid.UUID] = []
        for opportunity_id in captured:
            facts_row = loaded.get(opportunity_id)
            if facts_row is None:  # closed, deleted or moved into a company
                obsolete.append(opportunity_id)
                continue
            signals = facts.orphan_signals.get(opportunity_id, ())
            try:
                # Exactly the API's orphan evaluation (service.opportunity_priority):
                # no company activity, no engagement; the rules read only the
                # thresholds of the opportunity's own currency.
                result = rules.evaluate_opportunity(
                    facts_row,
                    signals=signals,
                    company_activity=None,
                    engagement=None,
                    thresholds=facts.thresholds,
                    now=now,
                )
                if result is None:  # pragma: no cover - the loader returns open ones only
                    obsolete.append(opportunity_id)
                    continue
                valid_until = next_change_at(
                    now,
                    opportunities=[facts_row],
                    signals=signals,
                    next_opportunity_activity_at=facts.upcoming.next_opportunity_activity_at,
                )
                computed[opportunity_id] = store.project_opportunity(
                    result, valid_until=valid_until
                )
            except Exception as exc:  # noqa: BLE001 - isolated per orphan, logged redacted
                code = classify_evaluation_error(exc)
                _log_failure("orphan", organization_id, opportunity_id, code, exc)
                attempt.outcomes[opportunity_id] = Outcome.FAILED
                attempt.errors[opportunity_id] = code

        targets = normalize_ids([*computed, *obsolete])
        if targets:
            current = await store.lock_and_read_orphan_revisions(session, organization_id, targets)
            for opportunity_id in targets:
                seen = attempt.observed[opportunity_id]
                if opportunity_id not in current:  # deleted, or joined a group meanwhile
                    attempt.outcomes[opportunity_id] = Outcome.GONE
                elif current[opportunity_id] != seen:
                    attempt.outcomes[opportunity_id] = Outcome.SUPERSEDED
                elif opportunity_id in computed:
                    written = await store.write_orphan_result(
                        session, organization_id, computed[opportunity_id], seen_revision=seen
                    )
                    attempt.outcomes[opportunity_id] = (
                        Outcome.WRITTEN if written else Outcome.SUPERSEDED
                    )
                else:
                    deleted = await store.delete_orphan_result(
                        session, organization_id, opportunity_id, seen_revision=seen
                    )
                    attempt.outcomes[opportunity_id] = (
                        Outcome.DELETED if deleted else Outcome.SUPERSEDED
                    )
        await session.commit()


async def process_orphan_batch(
    database: Database,
    organization_id: uuid.UUID,
    opportunity_ids: Iterable[uuid.UUID],
    *,
    clock: Clock = _utc_now,
    lock_timeout_ms: int | None = None,
    statement_timeout_ms: int | None = None,
) -> BatchResult:
    """Recompute (or remove, when obsolete) the stored priorities of the
    orphan opportunities ``opportunity_ids`` (one organization)."""
    _check_timeout("lock_timeout_ms", lock_timeout_ms)
    _check_timeout("statement_timeout_ms", statement_timeout_ms)
    ids = normalize_ids(opportunity_ids)
    result = BatchResult(entity="orphan")
    if not ids:
        return result

    async def attempt_for(batch: list[uuid.UUID], attempt: _Attempt) -> None:
        await _orphan_attempt(
            database,
            organization_id,
            batch,
            attempt,
            clock=clock,
            lock_timeout_ms=lock_timeout_ms,
            statement_timeout_ms=statement_timeout_ms,
        )

    await _run(
        database,
        organization_id,
        ids,
        result,
        attempt_for,
        clock=clock,
        timeouts=(lock_timeout_ms, statement_timeout_ms),
    )
    return result


# --- shared driver: batch, fallback, failure recording ----------------------------------------


async def _run(
    database: Database,
    organization_id: uuid.UUID,
    ids: list[uuid.UUID],
    result: BatchResult,
    attempt_for: Callable[[list[uuid.UUID], _Attempt], Awaitable[None]],
    *,
    clock: Clock,
    timeouts: tuple[int | None, int | None] = (None, None),
) -> None:
    """The batch transaction; on a database error a per-entity fallback (each
    a NEW attempt: fresh revisions, fresh facts); then failure recording
    (with the same lock / statement timeouts: the worker yields there too)."""
    # Cancellation (asyncio.CancelledError is not an Exception) propagates
    # untouched: the open transaction is rolled back with its session.
    observed: dict[uuid.UUID, int] = {}
    batch = _Attempt()
    try:
        await attempt_for(ids, batch)
    except SQLAlchemyError as exc:
        code, _transient = classify_database_error(exc)
        _log_failure(result.entity, organization_id, None, code, exc)
        if len(ids) == 1:
            _database_failure(result, ids[0], exc, batch, observed)
        else:
            result.fallback = True
            for entity_id in ids:
                single = _Attempt()
                try:
                    await attempt_for([entity_id], single)
                except SQLAlchemyError as single_exc:
                    single_code, _ = classify_database_error(single_exc)
                    _log_failure(result.entity, organization_id, entity_id, single_code, single_exc)
                    _database_failure(result, entity_id, single_exc, single, observed)
                    continue
                _merge(result, single, observed)
    else:
        _merge(result, batch, observed)
    await _record_failures(
        database, organization_id, result, observed, clock=clock, timeouts=timeouts
    )


def _merge(result: BatchResult, attempt: _Attempt, observed: dict[uuid.UUID, int]) -> None:
    """A committed attempt: its outcomes, and for its evaluation failures the
    revision captured before that attempt (for ``record_failure``)."""
    result.outcomes.update(attempt.outcomes)
    result.errors.update(attempt.errors)
    for entity_id in attempt.errors:
        if entity_id in attempt.observed:
            observed[entity_id] = attempt.observed[entity_id]


def _database_failure(
    result: BatchResult,
    entity_id: uuid.UUID,
    exc: BaseException,
    attempt: _Attempt,
    observed: dict[uuid.UUID, int],
) -> None:
    code, transient = classify_database_error(exc)
    result.errors[entity_id] = code
    if transient:
        result.outcomes[entity_id] = Outcome.BUSY  # next cycle; never a back-off
        return
    result.outcomes[entity_id] = Outcome.FAILED
    if entity_id in attempt.observed:  # the revision captured before this attempt
        observed[entity_id] = attempt.observed[entity_id]


async def _record_failures(
    database: Database,
    organization_id: uuid.UUID,
    result: BatchResult,
    observed: dict[uuid.UUID, int],
    *,
    clock: Clock,
    timeouts: tuple[int | None, int | None] = (None, None),
) -> None:
    """One short transaction per FAILED entity whose pre-attempt revision is
    known. ``record_failure`` never touches revisions or results, and does
    nothing when a newer revision was committed or the row is no longer due.
    A failure to RECORD is logged and never raised (the row simply stays due)."""
    for entity_id in result.ids(Outcome.FAILED):
        if entity_id not in observed:
            continue  # no captured revision (no row, or failed before capture): retried as is
        now = _aware_now(clock)
        try:
            async with database.session_factory() as session:
                await _begin(session, organization_id, *timeouts)
                if await store.record_failure(
                    session,
                    organization_id,
                    entity=result.entity,
                    entity_id=entity_id,
                    observed_revision=observed[entity_id],
                    error_code=result.errors[entity_id],
                    now=now,
                ):
                    result.backed_off.add(entity_id)
                await session.commit()
        except SQLAlchemyError as exc:
            code, _ = classify_database_error(exc)
            _log_failure(result.entity, organization_id, entity_id, code, exc)


# --- currency fan-out (Sprint 4E-3b.2c, Phase 2b-2c) ------------------------------------------

FANOUT_PAGE_SIZE = 500
_F = PriorityFanoutRequest
_OPEN = OpportunityStatus.OPEN.value


class FanoutStatus(StrEnum):
    COMPLETED = "completed"  # every requested generation is processed
    NEWER_PENDING = "newer_pending"  # a newer request arrived meanwhile: stays pending
    NOTHING = "nothing"  # no such request (another organization) or already processed
    BUSY = "busy"  # transient contention: retried next cycle, no back-off
    FAILED = "failed"  # backed off (unless a newer generation arrived)


@dataclass
class FanoutResult:
    status: FanoutStatus
    generation: int | None = None
    marked_companies: int = 0
    marked_orphans: int = 0
    error: str | None = None
    backed_off: bool = False


async def process_fanout(
    database: Database,
    organization_id: uuid.UUID,
    request_id: uuid.UUID,
    *,
    clock: Clock = _utc_now,
    page_size: int = FANOUT_PAGE_SIZE,
    lock_timeout_ms: int | None = None,
    statement_timeout_ms: int | None = None,
) -> FanoutResult:
    """Process one currency fan-out request: mark DIRTY every company with an
    open opportunity in that currency and every open orphan in it (their
    amount thresholds changed); the company / orphan processors recompute them.

    1. Read the request's currency and generation G FIRST (its own short
       transaction). A request committed later gets G + 1 and is not lost; one
       committed earlier is in G, and its input change (committed with it) is
       visible to the queries below.
    2. Mark in bounded pages, one short transaction each (a MARK-ONLY writer:
       no advisory lock; keyset by id; companies, then orphans).
    3. ``complete_fanout(G)``: True = nothing pending; False = a newer
       generation is pending and will be processed again (idempotent: marking
       twice only costs a recompute).
    A transient error = busy (next cycle); any other database error =
    ``record_fanout_failure(G)``, which never backs off a newer generation."""
    _check_timeout("lock_timeout_ms", lock_timeout_ms)
    _check_timeout("statement_timeout_ms", statement_timeout_ms)
    if not 1 <= page_size <= 10_000:
        raise ValueError("page_size must be in 1..10000")
    async with database.session_factory() as session:
        await _begin(session, organization_id, lock_timeout_ms, statement_timeout_ms)
        request = (
            await session.execute(
                select(_F.currency, _F.generation, _F.processed_generation).where(
                    _F.organization_id == organization_id, _F.id == request_id
                )
            )
        ).first()
        await session.commit()
    if request is None or request.processed_generation >= request.generation:
        return FanoutResult(status=FanoutStatus.NOTHING)
    currency, generation = request.currency, request.generation
    result = FanoutResult(status=FanoutStatus.COMPLETED, generation=generation)
    try:
        result.marked_companies = await _mark_pages(
            database,
            organization_id,
            currency,
            orphans=False,
            page_size=page_size,
            timeouts=(lock_timeout_ms, statement_timeout_ms),
        )
        result.marked_orphans = await _mark_pages(
            database,
            organization_id,
            currency,
            orphans=True,
            page_size=page_size,
            timeouts=(lock_timeout_ms, statement_timeout_ms),
        )
        async with database.session_factory() as session:
            await _begin(session, organization_id, lock_timeout_ms, statement_timeout_ms)
            done = await store.complete_fanout(session, organization_id, currency, generation)
            await session.commit()
        result.status = FanoutStatus.COMPLETED if done else FanoutStatus.NEWER_PENDING
        return result
    except SQLAlchemyError as exc:
        code, transient = classify_database_error(exc)
        _log_failure("fanout", organization_id, request_id, code, exc)
        result.error = code
        if transient:
            result.status = FanoutStatus.BUSY
            return result
        result.status = FanoutStatus.FAILED
    try:
        async with database.session_factory() as session:
            await _begin(session, organization_id, lock_timeout_ms, statement_timeout_ms)
            result.backed_off = await store.record_fanout_failure(
                session, organization_id, currency, generation, now=_aware_now(clock)
            )
            await session.commit()
    except SQLAlchemyError as exc:  # the request simply stays due
        code, _ = classify_database_error(exc)
        _log_failure("fanout", organization_id, request_id, code, exc)
    return result


async def _mark_pages(
    database: Database,
    organization_id: uuid.UUID,
    currency: str,
    *,
    orphans: bool,
    page_size: int,
    timeouts: tuple[int | None, int | None],
) -> int:
    """Keyset pages of the affected ids; each page marked in its own transaction."""
    column = Opportunity.id if orphans else Opportunity.company_id
    after: uuid.UUID | None = None
    marked = 0
    while True:
        async with database.session_factory() as session:
            await _begin(session, organization_id, *timeouts)
            query = select(column).where(
                Opportunity.organization_id == organization_id,
                Opportunity.status == _OPEN,
                Opportunity.currency == currency,
                Opportunity.company_id.is_(None) if orphans else column.is_not(None),
            )
            if after is not None:
                query = query.where(column > after)
            fetched = await session.scalars(query.distinct().order_by(column).limit(page_size))
            # The WHERE clause excludes NULL; the filter only keeps the type exact.
            page = [value for value in fetched if value is not None]
            if page:
                if orphans:
                    await store.mark_orphans_dirty(session, organization_id, page)
                else:
                    await store.mark_companies_dirty(session, organization_id, page)
            await session.commit()
        marked += len(page)
        if len(page) < page_size:
            return marked
        after = page[-1]
