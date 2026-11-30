"""Stored priorities: projection, freshness and persistence (Sprint 4E-3b.1).

Projection (pure): a ``rules.CompanyPriority`` / ``rules.OpportunityPriority``
becomes a row. The ranking columns are taken FROM ``rules.company_sort_key``
/ ``rules.opportunity_sort_key`` (never re-derived), so ordering the stored
rows by them gives exactly the rules' order.

Freshness (never stored): pending (never computed) > outdated_model >
dirty (an input changed since) > expired (``valid_until`` passed) > current.
Only ``current`` may ever be presented as current. ``*_freshness`` (Python)
and ``*_freshness_sql`` (SQL) give the same answer.

Persistence: plain SQL statements (no ORM objects), so rolling back a
savepoint never disturbs the caller's session. Compare-and-swap:
* ``mark_*_dirty`` increments ``dirty_revision`` (creating a pending row when
  missing) and returns the new revision;
* ``write_*_result(..., seen_revision=R)`` stores a result only while
  ``dirty_revision`` is still R, and records ``computed_revision = R``; a mark
  that happened meanwhile makes it return False (the row stays dirty).

CALLER CONTRACT (the store cannot check all of it; callers are responsible):
1. Capture the revision FIRST - ``capture_company_revisions`` (advisory locks,
   then ``mark=True`` for a write path / ``mark=False`` for the worker), or
   ``mark_dirty`` / ``read_orphan_revisions`` for orphans.
2. THEN load the facts and compute the result.
3. THEN write with ``write_*_result(seen_revision=<the captured revision>)``.
4. Every change to a priority INPUT must mark the affected priority row
   dirty IN THE SAME TRANSACTION as the change (Sprint 4E-3b.3 wires the
   write paths this way).
Why this rejects stale results: under READ COMMITTED a change that commits
AFTER step 1 also commits its dirty mark (rule 4), which raises
``dirty_revision``; the write in step 3 then matches no row and returns False,
so the row stays dirty. A change committed BEFORE step 1 is visible to step 2.
Reading the revision AFTER loading the facts is unsafe: a change committed in
between is missed by the facts but its new revision is captured, and the
stale result would be accepted as current. Never read facts before capturing.

TWO WRITER CLASSES (both must follow rule 4):
* Lock-taking writers (a user's write path, the worker) take the advisory
  lock BEFORE capturing the revision: ``capture_company_revisions`` /
  ``mark_dirty``. They serialize with each other: a lock-taking writer that
  changed an input waits until the current holder commits, then marks and
  recomputes, so the holder's write (made before that change committed) is
  correct and the later mark supersedes it.
* Mark-only writers (e.g. a CRM sync page, a bulk owner change, the fan-out
  expansion) call ``mark_companies_dirty`` / ``mark_orphans_dirty`` WITHOUT
  the advisory lock. They do not wait for a holder; they are made safe by
  compare-and-swap: their committed mark raises ``dirty_revision``, so a
  holder's later write with the older revision matches no row (and a write
  that waited on their uncommitted mark's row lock re-checks the revision
  after they commit and also matches no row).
Compare-and-swap is therefore MANDATORY even when the advisory lock is used:
the lock serializes only lock-taking writers; mark-only writers and orphan
opportunities (which have no advisory lock at all) rely on it entirely.

GLOBAL LOCK ORDER (never take an earlier category after a later one):
1. advisory locks ``revnex:priority:{org}:{company}``, ascending company id;
2. ``company_priorities`` rows, ascending company id;
3. ``opportunity_priorities`` rows, ascending opportunity id.
Every function here follows it; a transaction that marks both companies and
orphan opportunities must use ``mark_dirty`` (companies first) rather than
calling ``mark_orphans_dirty`` before company operations. Within category 3,
``write_company_result`` locks EVERY opportunity row it may touch (the new
group AND the rows currently attached to the company, which the replacement
may delete) in ONE ascending sequence (``lock_group_rows``, Sprint 4E-3b.2c).

WORKER PRIMITIVES (Sprint 4E-3b.2c, Phase 2b-2a; used by the priority worker
from Phase 2b-2b). They add no new lock category and change no contract above:
* ``try_lock_companies``: the category-1 advisory locks WITHOUT waiting
  (``pg_try_advisory_xact_lock``, ascending); busy companies are skipped.
* ``lock_and_read_company_revisions`` / ``lock_and_read_orphan_revisions``:
  ``FOR UPDATE`` in ascending order (categories 2 / 3), returning the last
  COMMITTED ``dirty_revision`` (the read waits for any uncommitted writer).
* ``lock_group_rows``: category 3 for a whole multi-company batch, ascending.
* ``ensure_pending_companies`` / ``ensure_pending_orphans``: create MISSING
  pending rows only (no revision change, existing rows untouched). The caller
  commits them in their own short transaction, before risky batch work.
* ``record_failure``: back-off for an entity whose attempt failed, guarded by
  the pre-attempt committed revision AND the discovery function's four-part
  due condition (migration 0014). It NEVER writes ``dirty_revision``,
  ``computed_revision`` or results, so a newer revision always wins.
* ``delete_orphan_result``: compare-and-swap delete of an obsolete orphan row.
* ``record_fanout_failure``: back-off for a fan-out generation, never for a
  newer one.

The intended use inside a user's write transaction (wired in Sprint 4E-3b.3):
flush the data changes, ``capture_company_revisions(mark=True)`` (or
``mark_dirty``) OUTSIDE a savepoint, then compute and ``write_*_result``
INSIDE ``begin_nested()``. If the computation fails, only the savepoint is
rolled back: the data change, the advisory locks and the dirty mark stay
(until the transaction ends), so the row is reported ``dirty``, never current.
"""

import re
import uuid
from collections.abc import Iterable, Sequence
from dataclasses import asdict, dataclass, fields
from datetime import date, datetime, timedelta
from decimal import Decimal
from enum import StrEnum
from typing import Any, Literal

from sqlalchemy import (
    ColumnElement,
    DateTime,
    Integer,
    String,
    Table,
    and_,
    case,
    delete,
    func,
    literal,
    literal_column,
    or_,
    select,
    text,
    update,
)
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.sql.expression import FromClause

from app.modules.companies.models import Company
from app.modules.intelligence import rules
from app.modules.intelligence.models import (
    MAX_VALIDITY_HOURS,
    CompanyPriorityRecord,
    OpportunityPriorityRecord,
    PriorityFanoutRequest,
)
from app.modules.opportunities.models import Opportunity, OpportunityStatus

MODEL_VERSION = rules.MODEL_VERSION
SUMMARY_VERSION = 1
SUMMARY_REASONS = 3  # reasons kept per dimension (the rules' order); the total is recorded
MAX_VALIDITY = timedelta(hours=MAX_VALIDITY_HOURS)

_C: Table = CompanyPriorityRecord.__table__  # type: ignore[assignment]
_O: Table = OpportunityPriorityRecord.__table__  # type: ignore[assignment]
_F: Table = PriorityFanoutRequest.__table__  # type: ignore[assignment]
_CURRENCY = re.compile(r"[A-Z]{3}")
_LOCK = text("SELECT pg_advisory_xact_lock(hashtextextended(:key, 0))")
_TRY_LOCK = text("SELECT pg_try_advisory_xact_lock(hashtextextended(:key, 0))")

# Failure back-off (Sprint 4E-3b.2c): min(60 s * 2**attempts_before, 1 hour).
BACKOFF_BASE_SECONDS = 60
BACKOFF_MAX_SECONDS = 3600
# 60 * 2**6 = 3840 > 3600: a larger exponent changes nothing, and capping it
# keeps power() far from any floating-point overflow however many attempts.
_BACKOFF_MAX_EXPONENT = 6
# The SQL twin of ``failure_backoff`` (constants only, no user input). In an
# UPDATE, ``failed_attempts`` is the row's value BEFORE the update.
_BACKOFF_INTERVAL: ColumnElement[Any] = literal_column(
    f"LEAST({BACKOFF_BASE_SECONDS} * power(2.0, LEAST(failed_attempts, {_BACKOFF_MAX_EXPONENT})), "
    f"{BACKOFF_MAX_SECONDS}) * interval '1 second'"
)
# Stored in ``last_error_code`` (String(60)): a short machine code, never a message.
_ERROR_CODE = re.compile(r"[a-z_]{1,60}")


# The stored ranking, column by column: exactly ``rules.company_sort_key`` /
# ``rules.opportunity_sort_key`` (pinned by test_stored_order_equals_the_rules_order).
COMPANY_RANK_ORDER = (
    "tier_rank",
    "urgency_rank",
    "importance_rank",
    "confidence_rank",
    "engagement_rank",
    "score_missing",
    "neg_score",
    "latest_fact_missing",
    "latest_fact_key",
    "name_casefold",
    "company_id",
)
OPPORTUNITY_RANK_ORDER = (
    "tier_rank",
    "urgency_rank",
    "neg_days_overdue",
    "close_missing",
    "close_key",
    "prob_missing",
    "neg_probability",
    "importance_rank",
    "name_casefold",
    "opportunity_id",
)


class Freshness(StrEnum):
    PENDING = "pending"
    OUTDATED_MODEL = "outdated_model"
    DIRTY = "dirty"
    EXPIRED = "expired"
    CURRENT = "current"


_PRECEDENCE = tuple(Freshness)  # declaration order = precedence


# --- rows (projection) -------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class CompanyRow:
    company_id: uuid.UUID
    model_version: str
    owner_user_id: uuid.UUID | None
    tier: str
    urgency: str
    importance: str
    confidence: str
    engagement_level: str
    engagement_score: int | None
    tier_rank: int
    urgency_rank: int
    importance_rank: int
    confidence_rank: int
    engagement_rank: int
    score_missing: bool
    neg_score: int
    latest_fact_missing: bool
    latest_fact_key: float
    latest_fact_at: datetime | None
    name_casefold: str
    summary: dict[str, Any]
    evaluated_at: datetime
    valid_until: datetime

    def sort_key(self) -> tuple[Any, ...]:
        """The stored columns re-assembled into ``rules.company_sort_key``'s shape."""
        return (
            self.tier_rank,
            self.urgency_rank,
            self.importance_rank,
            self.confidence_rank,
            self.engagement_rank,
            (self.score_missing, self.neg_score),
            (self.latest_fact_missing, self.latest_fact_key),
            self.name_casefold,
            str(self.company_id),
        )

    def result_values(self) -> dict[str, Any]:
        values = asdict(self)
        del values["company_id"]
        return values


@dataclass(frozen=True, slots=True)
class OpportunityRow:
    opportunity_id: uuid.UUID
    company_id: uuid.UUID | None
    model_version: str
    tier: str
    urgency: str
    importance: str
    confidence: str
    tier_rank: int
    urgency_rank: int
    neg_days_overdue: int
    close_missing: bool
    close_key: date
    prob_missing: bool
    neg_probability: Decimal
    importance_rank: int
    name_casefold: str
    expected_close_date: date | None
    probability: Decimal | None
    latest_fact_at: datetime | None
    summary: dict[str, Any]
    evaluated_at: datetime
    valid_until: datetime

    def sort_key(self) -> tuple[Any, ...]:
        """The stored columns re-assembled into ``rules.opportunity_sort_key``'s shape."""
        return (
            self.tier_rank,
            self.urgency_rank,
            self.neg_days_overdue,
            (self.close_missing, self.close_key),
            (self.prob_missing, self.neg_probability),
            self.importance_rank,
            self.name_casefold,
            str(self.opportunity_id),
        )

    def result_values(self) -> dict[str, Any]:
        values = asdict(self)
        del values["opportunity_id"]
        del values["company_id"]
        return values


# The columns a group upsert copies from the computed row.
OPPORTUNITY_RESULT_COLUMNS = tuple(
    f.name for f in fields(OpportunityRow) if f.name not in ("opportunity_id", "company_id")
)


def check_validity(evaluated_at: datetime, valid_until: datetime) -> None:
    """Aware datetimes, ``evaluated_at < valid_until <= evaluated_at + 24 hours``
    (the same rule as the ``validity_window`` CHECK)."""
    for value in (evaluated_at, valid_until):
        if value.tzinfo is None or value.utcoffset() is None:
            raise ValueError("naive datetimes are not allowed; pass timezone-aware values")
    if valid_until <= evaluated_at:
        raise ValueError("valid_until must be after evaluated_at")
    if valid_until - evaluated_at > MAX_VALIDITY:
        raise ValueError(f"valid_until may be at most {MAX_VALIDITY_HOURS} hours after evaluation")


def project_company(
    result: rules.CompanyPriority, *, owner_user_id: uuid.UUID | None, valid_until: datetime
) -> CompanyRow:
    check_validity(result.evaluated_at, valid_until)
    (
        tier_rank,
        urgency_rank,
        importance_rank,
        confidence_rank,
        engagement_rank,
        (score_missing, neg_score),
        (latest_fact_missing, latest_fact_key),
        name_casefold,
        id_text,
    ) = rules.company_sort_key(result)
    if id_text != str(result.company_id):  # pragma: no cover - guards the key's shape
        raise ValueError("company_sort_key changed shape")
    return CompanyRow(
        company_id=result.company_id,
        model_version=result.model_version,
        owner_user_id=owner_user_id,
        tier=result.tier,
        urgency=result.urgency.level,
        importance=result.importance.level,
        confidence=result.confidence.level,
        engagement_level=result.engagement.level,
        engagement_score=result.engagement.score,
        tier_rank=tier_rank,
        urgency_rank=urgency_rank,
        importance_rank=importance_rank,
        confidence_rank=confidence_rank,
        engagement_rank=engagement_rank,
        score_missing=score_missing,
        neg_score=neg_score,
        latest_fact_missing=latest_fact_missing,
        latest_fact_key=latest_fact_key,
        latest_fact_at=result.latest_fact_at,
        name_casefold=name_casefold,
        summary=summarize_company(result),
        evaluated_at=result.evaluated_at,
        valid_until=valid_until,
    )


def project_opportunity(
    result: rules.OpportunityPriority, *, valid_until: datetime
) -> OpportunityRow:
    check_validity(result.evaluated_at, valid_until)
    (
        tier_rank,
        urgency_rank,
        neg_days_overdue,
        (close_missing, close_key),
        (prob_missing, neg_probability),
        importance_rank,
        name_casefold,
        id_text,
    ) = rules.opportunity_sort_key(result)
    if id_text != str(result.opportunity_id):  # pragma: no cover - guards the key's shape
        raise ValueError("opportunity_sort_key changed shape")
    return OpportunityRow(
        opportunity_id=result.opportunity_id,
        company_id=result.company_id,
        model_version=result.model_version,
        tier=result.tier,
        urgency=result.urgency.level,
        importance=result.importance.level,
        confidence=result.confidence.level,
        tier_rank=tier_rank,
        urgency_rank=urgency_rank,
        neg_days_overdue=neg_days_overdue,
        close_missing=close_missing,
        close_key=close_key,
        prob_missing=prob_missing,
        neg_probability=neg_probability,
        importance_rank=importance_rank,
        name_casefold=name_casefold,
        expected_close_date=result.expected_close_date,
        probability=result.probability,
        latest_fact_at=result.latest_fact_at,
        summary=summarize_opportunity(result),
        evaluated_at=result.evaluated_at,
        valid_until=valid_until,
    )


# --- summaries (JSON-safe, deterministic, bounded) ---------------------------------------------


def _iso(value: datetime | date | None) -> str | None:
    return value.isoformat() if value is not None else None


def _evidence(items: tuple[rules.Evidence, ...]) -> list[dict[str, Any]]:
    return [{"type": e.type, "id": str(e.id), "field": e.field, "value": e.value} for e in items]


def _reason(reason: rules.Reason) -> dict[str, Any]:
    return {
        "code": reason.code,
        "dimension": reason.dimension,
        "level": reason.level,
        "text": reason.text,
        "contributes": reason.contributes,
        "incomplete": list(reason.incomplete),
        "source": reason.source,
        "signal_type": reason.signal_type,
        "observed_at": _iso(reason.observed_at),
        "evidence": _evidence(reason.evidence),
    }


def _reasons(reasons: tuple[rules.Reason, ...]) -> dict[str, Any]:
    return {
        "reasons": [_reason(r) for r in reasons[:SUMMARY_REASONS]],
        "reasons_total": len(reasons),
    }


def _dimension(result: rules.DimensionResult) -> dict[str, Any]:
    return {"level": result.level, **_reasons(result.reasons), "notes": list(result.notes)}


def _engagement(result: rules.EngagementResult) -> dict[str, Any]:
    return {
        "level": result.level,
        "score": result.score,
        "rising": result.rising,
        "possibly_stale": result.possibly_stale,
        "floor": result.floor,
        **_reasons(result.reasons),
        "notes": list(result.notes),
    }


def _actions(actions: tuple[rules.Action, ...]) -> list[dict[str, Any]]:
    return [
        {
            "code": a.code,
            "entity_type": a.entity_type,
            "entity_id": str(a.entity_id),
            "company_id": str(a.company_id) if a.company_id else None,
            "text": a.text,
            "reason": a.reason,
            "evidence": _evidence(a.evidence),
        }
        for a in actions
    ]


def _common(
    result: rules.CompanyPriority | rules.OpportunityPriority,
) -> dict[str, Any]:
    return {
        "v": SUMMARY_VERSION,
        "model_version": result.model_version,
        "tier": result.tier,
        "urgency": _dimension(result.urgency),
        "importance": _dimension(result.importance),
        "engagement": _engagement(result.engagement),
        "confidence": {"level": result.confidence.level, "notes": list(result.confidence.notes)},
        "actions": _actions(result.actions),
        "latest_fact_at": _iso(result.latest_fact_at),
    }


def summarize_company(result: rules.CompanyPriority) -> dict[str, Any]:
    return _common(result)


def summarize_opportunity(result: rules.OpportunityPriority) -> dict[str, Any]:
    return {
        **_common(result),
        "company_id": str(result.company_id) if result.company_id else None,
        "expected_close_date": _iso(result.expected_close_date),
        "probability": str(result.probability) if result.probability is not None else None,
        "days_overdue": result.days_overdue,
    }


# --- freshness ---------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class RowState:
    """The columns freshness depends on (as read from a priority row)."""

    evaluated_at: datetime | None
    model_version: str
    dirty_revision: int
    computed_revision: int
    valid_until: datetime | None
    company_id: uuid.UUID | None = None  # opportunity rows: NULL = orphan
    company_revision: int | None = None  # opportunity group rows


def _first(values: Iterable[Freshness]) -> Freshness:
    return min(values, key=_PRECEDENCE.index)


def _own(state: RowState, now: datetime, model: str) -> Freshness:
    if state.evaluated_at is None or state.valid_until is None:
        return Freshness.PENDING
    if state.model_version != model:
        return Freshness.OUTDATED_MODEL
    if state.computed_revision < state.dirty_revision:
        return Freshness.DIRTY
    if state.valid_until <= now:
        return Freshness.EXPIRED
    return Freshness.CURRENT


def _require_aware(now: datetime) -> None:
    if now.tzinfo is None or now.utcoffset() is None:
        raise ValueError("naive datetimes are not allowed; pass timezone-aware values")


def company_freshness(state: RowState, now: datetime, *, model: str = MODEL_VERSION) -> Freshness:
    _require_aware(now)
    return _own(state, now, model)


def opportunity_freshness(
    state: RowState,
    company: RowState | None,
    now: datetime,
    *,
    model: str = MODEL_VERSION,
) -> Freshness:
    """An orphan has its own freshness; a group row is only as fresh as its
    company row, and is dirty if it was written for another company revision."""
    _require_aware(now)
    own = _own(state, now, model)
    if state.company_id is None:
        return own
    if company is None:
        return Freshness.PENDING
    written_for = (
        Freshness.DIRTY
        if state.company_revision != company.computed_revision
        else Freshness.CURRENT
    )
    return _first((own, _own(company, now, model), written_for))


def company_freshness_sql(
    now: datetime, *, table: FromClause = _C, model: str = MODEL_VERSION
) -> ColumnElement[str]:
    c = table.c
    return case(
        (c.evaluated_at.is_(None), Freshness.PENDING.value),
        (c.model_version != model, Freshness.OUTDATED_MODEL.value),
        (c.dirty, Freshness.DIRTY.value),
        (c.valid_until <= now, Freshness.EXPIRED.value),
        else_=Freshness.CURRENT.value,
    )


def opportunity_freshness_sql(
    now: datetime,
    *,
    company: FromClause,
    table: FromClause = _O,
    model: str = MODEL_VERSION,
) -> ColumnElement[str]:
    """``company`` must be ``company_priorities`` (or an alias) LEFT JOINed on
    ``(organization_id, company_id)``."""
    o, c = table.c, company.c
    grouped = o.company_id.is_not(None)
    return case(
        (o.evaluated_at.is_(None), Freshness.PENDING.value),
        (and_(grouped, or_(c.id.is_(None), c.evaluated_at.is_(None))), Freshness.PENDING.value),
        (
            or_(o.model_version != model, and_(grouped, c.model_version != model)),
            Freshness.OUTDATED_MODEL.value,
        ),
        (
            or_(
                o.dirty,
                and_(
                    grouped,
                    or_(c.dirty, o.company_revision.is_distinct_from(c.computed_revision)),
                ),
            ),
            Freshness.DIRTY.value,
        ),
        (
            or_(o.valid_until <= now, and_(grouped, c.valid_until <= now)),
            Freshness.EXPIRED.value,
        ),
        else_=Freshness.CURRENT.value,
    )


# --- persistence (compare-and-swap) ------------------------------------------------------------


def _sorted(ids: Iterable[uuid.UUID]) -> list[uuid.UUID]:
    # str order == PostgreSQL uuid order (fixed-width lowercase hex), so the
    # Python and SQL lock orders are the same.
    return sorted(set(ids), key=str)


async def lock_companies(
    session: AsyncSession, organization_id: uuid.UUID, company_ids: Iterable[uuid.UUID]
) -> None:
    """Transaction-level advisory locks ``revnex:priority:{org}:{company}``, in
    ascending order (lock-order category 1: before any priority row lock).
    They are held until the transaction commits or rolls back. Take them
    OUTSIDE any savepoint: a lock acquired inside a savepoint is released when
    that savepoint is rolled back."""
    for company_id in _sorted(company_ids):
        await session.execute(_LOCK, {"key": f"revnex:priority:{organization_id}:{company_id}"})


async def capture_company_revisions(
    session: AsyncSession,
    organization_id: uuid.UUID,
    company_ids: Iterable[uuid.UUID],
    *,
    mark: bool,
    model_version: str = MODEL_VERSION,
) -> dict[uuid.UUID, int]:
    """Step 1 of the caller contract: take the companies' advisory locks
    (held until the transaction ends), THEN capture their revisions -
    ``mark=True`` increments them (a write path; missing rows are created
    pending), ``mark=False`` reads them (the worker; companies without a row
    are absent from the result). Load the facts only AFTER this call; this
    helper cannot check that, the caller is responsible (module docstring)."""
    ids = _sorted(company_ids)
    await lock_companies(session, organization_id, ids)
    if mark:
        return await mark_companies_dirty(
            session, organization_id, ids, model_version=model_version
        )
    return await read_company_revisions(session, organization_id, ids)


async def mark_companies_dirty(
    session: AsyncSession,
    organization_id: uuid.UUID,
    company_ids: Iterable[uuid.UUID],
    *,
    model_version: str = MODEL_VERSION,
) -> dict[uuid.UUID, int]:
    """Increment ``dirty_revision`` (a missing row is created pending).
    Returns the new revision per company; the row locks last until commit.

    Takes NO advisory lock: called directly it is a mark-only writer, made
    safe by compare-and-swap. Lock-taking writers call it through
    ``capture_company_revisions(mark=True)`` / ``mark_dirty`` instead. Mark in
    the same transaction as the input change (rule 4)."""
    ids = _sorted(company_ids)
    if not ids:
        return {}
    await session.execute(
        select(_C.c.id)
        .where(_C.c.organization_id == organization_id, _C.c.company_id.in_(ids))
        .order_by(_C.c.company_id)
        .with_for_update()
    )
    statement = pg_insert(_C).values(
        [
            {"organization_id": organization_id, "company_id": c, "model_version": model_version}
            for c in ids
        ]
    )
    upsert = statement.on_conflict_do_update(
        index_elements=[_C.c.organization_id, _C.c.company_id],
        set_={"dirty_revision": _C.c.dirty_revision + 1, "updated_at": func.now()},
    ).returning(_C.c.company_id, _C.c.dirty_revision)
    return {row[0]: row[1] for row in await session.execute(upsert)}


async def mark_orphans_dirty(
    session: AsyncSession,
    organization_id: uuid.UUID,
    opportunity_ids: Iterable[uuid.UUID],
    *,
    model_version: str = MODEL_VERSION,
) -> dict[uuid.UUID, int]:
    """Mark opportunities WITHOUT a company dirty. A former group row becomes
    an orphan: it keeps its last result, reported dirty until recomputed.

    Locks ``opportunity_priorities`` rows (lock-order category 3): a
    transaction that also marks or writes companies must do that FIRST - use
    ``mark_dirty``. Takes NO advisory lock (orphans have none): safety comes
    from compare-and-swap. Mark in the same transaction as the input change."""
    ids = _sorted(opportunity_ids)
    if not ids:
        return {}
    await session.execute(
        select(_O.c.id)
        .where(_O.c.organization_id == organization_id, _O.c.opportunity_id.in_(ids))
        .order_by(_O.c.opportunity_id)
        .with_for_update()
    )
    statement = pg_insert(_O).values(
        [
            {
                "organization_id": organization_id,
                "opportunity_id": o,
                "company_id": None,
                "model_version": model_version,
            }
            for o in ids
        ]
    )
    upsert = statement.on_conflict_do_update(
        index_elements=[_O.c.organization_id, _O.c.opportunity_id],
        set_={
            "company_id": None,
            "company_revision": None,
            "dirty_revision": func.greatest(_O.c.dirty_revision, _O.c.computed_revision) + 1,
            "updated_at": func.now(),
        },
    ).returning(_O.c.opportunity_id, _O.c.dirty_revision)
    return {row[0]: row[1] for row in await session.execute(upsert)}


async def mark_dirty(
    session: AsyncSession,
    organization_id: uuid.UUID,
    *,
    company_ids: Iterable[uuid.UUID] = (),
    orphan_ids: Iterable[uuid.UUID] = (),
    model_version: str = MODEL_VERSION,
) -> tuple[dict[uuid.UUID, int], dict[uuid.UUID, int]]:
    """Mark companies AND orphan opportunities in the global lock order:
    advisory locks, then ``company_priorities`` rows, then
    ``opportunity_priorities`` rows (all ascending). Returns
    ``(company revisions, orphan revisions)``."""
    companies = await capture_company_revisions(
        session, organization_id, company_ids, mark=True, model_version=model_version
    )
    orphans = await mark_orphans_dirty(
        session, organization_id, orphan_ids, model_version=model_version
    )
    return companies, orphans


async def read_company_revisions(
    session: AsyncSession, organization_id: uuid.UUID, company_ids: Iterable[uuid.UUID]
) -> dict[uuid.UUID, int]:
    ids = _sorted(company_ids)
    if not ids:
        return {}
    rows = await session.execute(
        select(_C.c.company_id, _C.c.dirty_revision).where(
            _C.c.organization_id == organization_id, _C.c.company_id.in_(ids)
        )
    )
    return {row[0]: row[1] for row in rows}


async def read_orphan_revisions(
    session: AsyncSession, organization_id: uuid.UUID, opportunity_ids: Iterable[uuid.UUID]
) -> dict[uuid.UUID, int]:
    ids = _sorted(opportunity_ids)
    if not ids:
        return {}
    rows = await session.execute(
        select(_O.c.opportunity_id, _O.c.dirty_revision).where(
            _O.c.organization_id == organization_id,
            _O.c.opportunity_id.in_(ids),
            _O.c.company_id.is_(None),
        )
    )
    return {row[0]: row[1] for row in rows}


# --- worker primitives: locks and captures (Sprint 4E-3b.2c, Phase 2b-2a) ------------------------


def _priority_lock_key(organization_id: uuid.UUID, company_id: uuid.UUID) -> str:
    # The SAME key as ``lock_companies``; a test proves the two exclude each other.
    return f"revnex:priority:{organization_id}:{company_id}"


async def try_lock_companies(
    session: AsyncSession, organization_id: uuid.UUID, company_ids: Iterable[uuid.UUID]
) -> list[uuid.UUID]:
    """The category-1 advisory locks of ``lock_companies``, WITHOUT waiting:
    ``pg_try_advisory_xact_lock`` per company in ascending order. Returns the
    companies now locked by this transaction (ascending); a company another
    transaction holds is skipped, never waited for, so this step cannot be
    part of a deadlock. A lock this transaction already holds is granted
    again. Locks last until the transaction ends; take them OUTSIDE any
    savepoint (a savepoint rollback releases locks taken inside it)."""
    locked: list[uuid.UUID] = []
    for company_id in _sorted(company_ids):
        key = _priority_lock_key(organization_id, company_id)
        if await session.scalar(_TRY_LOCK, {"key": key}):
            locked.append(company_id)
    return locked


async def lock_and_read_company_revisions(
    session: AsyncSession, organization_id: uuid.UUID, company_ids: Iterable[uuid.UUID]
) -> dict[uuid.UUID, int]:
    """Lock the companies' ``company_priorities`` rows (category 2, ascending,
    ``FOR UPDATE``) and return their ``dirty_revision``. The lock waits for any
    uncommitted writer, so the value is the last COMMITTED one, and no mark can
    commit on these rows until this transaction ends. Companies without a row
    are absent. Company processing takes the advisory locks (category 1) FIRST."""
    ids = _sorted(company_ids)
    if not ids:
        return {}
    rows = await session.execute(
        select(_C.c.company_id, _C.c.dirty_revision)
        .where(_C.c.organization_id == organization_id, _C.c.company_id.in_(ids))
        .order_by(_C.c.company_id)
        .with_for_update()
    )
    return {row[0]: row[1] for row in rows}


async def lock_and_read_orphan_revisions(
    session: AsyncSession, organization_id: uuid.UUID, opportunity_ids: Iterable[uuid.UUID]
) -> dict[uuid.UUID, int]:
    """As ``lock_and_read_company_revisions`` for ORPHAN rows (``company_id IS
    NULL``; category 3, ascending). A row that joined a group meanwhile is
    re-checked after the wait and is absent from the result."""
    ids = _sorted(opportunity_ids)
    if not ids:
        return {}
    rows = await session.execute(
        select(_O.c.opportunity_id, _O.c.dirty_revision)
        .where(
            _O.c.organization_id == organization_id,
            _O.c.opportunity_id.in_(ids),
            _O.c.company_id.is_(None),
        )
        .order_by(_O.c.opportunity_id)
        .with_for_update()
    )
    return {row[0]: row[1] for row in rows}


async def lock_group_rows(
    session: AsyncSession,
    organization_id: uuid.UUID,
    *,
    opportunity_ids: Iterable[uuid.UUID] = (),
    company_ids: Iterable[uuid.UUID] = (),
) -> list[uuid.UUID]:
    """Category 3 for one or several companies in ONE ascending sequence:
    ``FOR UPDATE`` on every existing ``opportunity_priorities`` row whose
    opportunity is in ``opportunity_ids`` (the new groups) OR whose
    ``company_id`` is in ``company_ids`` (the rows a group replacement may
    delete). Returns the locked opportunity ids (ascending).

    Call it AFTER locking those companies' ``company_priorities`` rows
    (category 2): only a writer holding a company's row can attach new rows to
    it, so no row can join the set between this lock and the write."""
    opportunities, companies = _sorted(opportunity_ids), _sorted(company_ids)
    if not opportunities and not companies:
        return []
    matches: list[ColumnElement[bool]] = []
    if opportunities:
        matches.append(_O.c.opportunity_id.in_(opportunities))
    if companies:
        matches.append(_O.c.company_id.in_(companies))
    rows = await session.scalars(
        select(_O.c.opportunity_id)
        .where(_O.c.organization_id == organization_id, or_(*matches))
        .order_by(_O.c.opportunity_id)
        .with_for_update()
    )
    return list(rows)


async def ensure_pending_companies(
    session: AsyncSession,
    organization_id: uuid.UUID,
    company_ids: Iterable[uuid.UUID],
    *,
    model_version: str = MODEL_VERSION,
) -> list[uuid.UUID]:
    """Create a PENDING row for each listed company of the organization that
    has none (``INSERT ... SELECT`` from ``companies``, so a deleted or foreign
    company is skipped; Row-Level Security applies). Existing rows are never
    touched (no revision change). Returns the companies whose row was created
    (ascending). Commit it in its OWN short transaction, before batch work."""
    ids = _sorted(company_ids)
    if not ids:
        return []
    source = (
        select(
            func.gen_random_uuid(),
            Company.organization_id,
            Company.id,
            literal(model_version, String),
        )
        .where(Company.organization_id == organization_id, Company.id.in_(ids))
        .order_by(Company.id)
    )
    statement = (
        pg_insert(_C)
        # ``id`` is selected explicitly: otherwise SQLAlchemy renders the model's
        # Python default as ONE bound value shared by every inserted row.
        .from_select(["id", "organization_id", "company_id", "model_version"], source)
        .on_conflict_do_nothing(index_elements=[_C.c.organization_id, _C.c.company_id])
        .returning(_C.c.company_id)
    )
    return _sorted(row[0] for row in await session.execute(statement))


async def ensure_pending_orphans(
    session: AsyncSession,
    organization_id: uuid.UUID,
    opportunity_ids: Iterable[uuid.UUID],
    *,
    model_version: str = MODEL_VERSION,
) -> list[uuid.UUID]:
    """As ``ensure_pending_companies`` for OPEN opportunities WITHOUT a company
    (anything else is skipped: a group row is written with its company)."""
    ids = _sorted(opportunity_ids)
    if not ids:
        return []
    source = (
        select(
            func.gen_random_uuid(),
            Opportunity.organization_id,
            Opportunity.id,
            literal(model_version, String),
        )
        .where(
            Opportunity.organization_id == organization_id,
            Opportunity.id.in_(ids),
            Opportunity.company_id.is_(None),
            Opportunity.status == OpportunityStatus.OPEN.value,
        )
        .order_by(Opportunity.id)
    )
    statement = (
        pg_insert(_O)
        .from_select(["id", "organization_id", "opportunity_id", "model_version"], source)
        .on_conflict_do_nothing(index_elements=[_O.c.organization_id, _O.c.opportunity_id])
        .returning(_O.c.opportunity_id)
    )
    return _sorted(row[0] for row in await session.execute(statement))


def _success_columns(seen_revision: int) -> dict[str, Any]:
    return {
        "computed_revision": seen_revision,
        "failed_attempts": 0,
        "retry_after": None,
        "last_error_code": None,
        "updated_at": func.now(),
    }


async def write_company_result(
    session: AsyncSession,
    organization_id: uuid.UUID,
    row: CompanyRow,
    *,
    seen_revision: int,
    opportunities: Sequence[OpportunityRow],
) -> bool:
    """Store a company's result and REPLACE its opportunity group, only while
    ``dirty_revision == seen_revision`` (False = a newer mark won; nothing
    written). Group rows of opportunities that left the company are deleted;
    a row already re-attached to another company is never touched.

    ``seen_revision`` must have been captured BEFORE the facts were loaded
    (caller contract, module docstring). ALL input is validated before the
    first statement, so invalid input raises ValueError without writing
    anything. Lock order: the company row (category 2), then EVERY opportunity
    row this write may touch - the new group AND the rows currently attached
    to the company (which the replacement may delete) - in ONE ascending
    sequence (category 3, ``lock_group_rows``)."""
    if seen_revision < 1:
        raise ValueError("seen_revision must come from mark_companies_dirty / read_*")
    if any(o.company_id != row.company_id for o in opportunities):
        raise ValueError("every group opportunity must belong to the company")
    if len({o.opportunity_id for o in opportunities}) != len(opportunities):
        raise ValueError("duplicate opportunity in the group")
    check_validity(row.evaluated_at, row.valid_until)
    for opportunity in opportunities:
        check_validity(opportunity.evaluated_at, opportunity.valid_until)
    stored = await session.execute(
        update(_C)
        .where(
            _C.c.organization_id == organization_id,
            _C.c.company_id == row.company_id,
            _C.c.dirty_revision == seen_revision,
        )
        .values(**row.result_values(), **_success_columns(seen_revision))
        .returning(_C.c.id)
    )
    if stored.first() is None:
        return False
    group = sorted(opportunities, key=lambda o: str(o.opportunity_id))
    ids = [o.opportunity_id for o in group]
    # Sprint 4E-3b.2c (Q5): before, only the new group was locked here and the
    # rows the DELETE below removes were locked afterwards - not one ascending
    # sequence, so a concurrent ascending locker (mark_orphans_dirty) could
    # deadlock with it. Now every row either statement touches is locked first.
    await lock_group_rows(
        session, organization_id, opportunity_ids=ids, company_ids=[row.company_id]
    )
    if group:
        statement = pg_insert(_O).values(
            [
                {
                    "organization_id": organization_id,
                    "opportunity_id": o.opportunity_id,
                    "company_id": row.company_id,
                    "company_revision": seen_revision,
                    "dirty_revision": 1,
                    "computed_revision": 1,
                    **o.result_values(),
                }
                for o in group
            ]
        )
        excluded = statement.excluded
        # A group row is never dirty on its own: both revisions take the same
        # (monotonic) value.
        settled = func.greatest(_O.c.dirty_revision, _O.c.computed_revision)
        await session.execute(
            statement.on_conflict_do_update(
                index_elements=[_O.c.organization_id, _O.c.opportunity_id],
                set_={
                    **{name: excluded[name] for name in OPPORTUNITY_RESULT_COLUMNS},
                    "company_id": excluded.company_id,
                    "company_revision": excluded.company_revision,
                    "dirty_revision": settled,
                    "computed_revision": settled,
                    "failed_attempts": 0,
                    "retry_after": None,
                    "last_error_code": None,
                    "updated_at": func.now(),
                },
            )
        )
    await session.execute(
        delete(_O).where(
            _O.c.organization_id == organization_id,
            _O.c.company_id == row.company_id,
            _O.c.opportunity_id.not_in(ids),
        )
    )
    return True


async def write_orphan_result(
    session: AsyncSession, organization_id: uuid.UUID, row: OpportunityRow, *, seen_revision: int
) -> bool:
    """Store the result of an opportunity WITHOUT company (compare-and-swap).
    ``seen_revision`` must have been captured BEFORE the facts were loaded
    (caller contract, module docstring); input is validated before writing."""
    if seen_revision < 1:
        raise ValueError("seen_revision must come from mark_orphans_dirty / read_*")
    if row.company_id is not None:
        raise ValueError("an orphan opportunity has no company")
    check_validity(row.evaluated_at, row.valid_until)
    stored = await session.execute(
        update(_O)
        .where(
            _O.c.organization_id == organization_id,
            _O.c.opportunity_id == row.opportunity_id,
            _O.c.company_id.is_(None),
            _O.c.dirty_revision == seen_revision,
        )
        .values(**row.result_values(), **_success_columns(seen_revision))
        .returning(_O.c.id)
    )
    return stored.first() is not None


# --- worker primitives: failures and obsolete rows (Sprint 4E-3b.2c, Phase 2b-2a) ----------------


def failure_backoff(attempts_before: int) -> timedelta:
    """The wait after a failure: min(60 s * 2**attempts_before, 1 hour), where
    ``attempts_before`` is ``failed_attempts`` BEFORE this failure (so the
    first failure waits 60 s). The SQL in ``record_failure`` /
    ``record_fanout_failure`` computes the same value (a test compares them)."""
    if attempts_before < 0:
        raise ValueError("attempts_before cannot be negative")
    exponent = min(attempts_before, _BACKOFF_MAX_EXPONENT)
    return timedelta(seconds=min(BACKOFF_BASE_SECONDS * 2**exponent, BACKOFF_MAX_SECONDS))


def _check_error_code(error_code: str) -> None:
    if not _ERROR_CODE.fullmatch(error_code):
        raise ValueError("error_code must be 1-60 characters of a-z and _")


def _due(table: Table, now: datetime, model_version: str) -> ColumnElement[bool]:
    """The four-part due condition of ``revnex_priority_due_work`` (migration
    0014), term for term: dirty, pending, expired, or another model version.
    ``retry_after`` is NOT part of it (discovery filters it separately). A test
    compares the two for every state; change both or neither."""
    c = table.c
    return or_(
        c.dirty,
        c.valid_until.is_(None),
        c.valid_until <= now,
        c.model_version != model_version,
    )


async def record_failure(
    session: AsyncSession,
    organization_id: uuid.UUID,
    *,
    entity: Literal["company", "orphan"],
    entity_id: uuid.UUID,
    observed_revision: int | None,
    error_code: str,
    now: datetime,
    model_version: str = MODEL_VERSION,
) -> bool:
    """Back off an entity whose attempt failed: ``failed_attempts + 1``,
    ``retry_after = now + failure_backoff(failed_attempts)``, ``last_error_code``.
    Run it in its OWN short transaction, after the failed attempt rolled back.

    ``observed_revision`` is the last COMMITTED ``dirty_revision`` captured
    BEFORE the failed attempt (``capture_company_revisions(mark=False)`` /
    ``read_*`` / ``lock_and_read_*``), never a value the failed attempt
    produced. The update applies only while the row still has exactly that
    revision AND is still due (``_due``, the discovery function's condition):
    a newer mark, or a row fixed meanwhile, is left alone (returns False), so
    a newer revision can never receive a stale back-off. It NEVER writes
    ``dirty_revision``, ``computed_revision`` or any result column.

    ``observed_revision`` None means no row existed when the attempt started:
    a PENDING row carrying the failure is inserted for a company of the
    organization (or an open opportunity without company), unless a row
    exists by now. Input is validated before the first statement."""
    if entity not in ("company", "orphan"):
        raise ValueError("entity must be 'company' or 'orphan'")
    _require_aware(now)
    _check_error_code(error_code)
    if observed_revision is not None and observed_revision < 1:
        raise ValueError("observed_revision must be a captured dirty_revision (>= 1) or None")
    company = entity == "company"
    table, key = (_C, _C.c.company_id) if company else (_O, _O.c.opportunity_id)

    if observed_revision is not None:
        conditions = [
            table.c.organization_id == organization_id,
            key == entity_id,
            table.c.dirty_revision == observed_revision,
            _due(table, now, model_version),
        ]
        if not company:
            conditions.append(_O.c.company_id.is_(None))
        stored = await session.execute(
            update(table)
            .where(*conditions)
            .values(
                failed_attempts=table.c.failed_attempts + 1,
                retry_after=literal(now, DateTime(timezone=True)) + _BACKOFF_INTERVAL,
                last_error_code=error_code,
                updated_at=func.now(),
            )
            .returning(table.c.id)
        )
        return stored.first() is not None

    carried = (
        literal(model_version, String),
        literal(1, Integer),
        literal(now + failure_backoff(0), DateTime(timezone=True)),
        literal(error_code, String),
    )
    if company:
        source = select(Company.organization_id, Company.id, *carried).where(
            Company.organization_id == organization_id, Company.id == entity_id
        )
    else:
        source = select(Opportunity.organization_id, Opportunity.id, *carried).where(
            Opportunity.organization_id == organization_id,
            Opportunity.id == entity_id,
            Opportunity.company_id.is_(None),
            Opportunity.status == OpportunityStatus.OPEN.value,
        )
    inserted = await session.execute(
        pg_insert(table)
        .from_select(
            [
                "organization_id",
                key.name,
                "model_version",
                "failed_attempts",
                "retry_after",
                "last_error_code",
            ],
            source,
        )
        .on_conflict_do_nothing(index_elements=[table.c.organization_id, key])
        .returning(table.c.id)
    )
    return inserted.first() is not None


async def delete_orphan_result(
    session: AsyncSession,
    organization_id: uuid.UUID,
    opportunity_id: uuid.UUID,
    *,
    seen_revision: int,
) -> bool:
    """Delete an obsolete ORPHAN row (its opportunity was closed, deleted or
    moved to a company) by compare-and-swap: only while it is still an orphan
    with ``dirty_revision == seen_revision`` (captured before the facts were
    loaded). A group row is never deleted here. Returns whether a row went."""
    if seen_revision < 1:
        raise ValueError("seen_revision must come from read_orphan_revisions / lock_and_read_*")
    deleted = await session.execute(
        delete(_O)
        .where(
            _O.c.organization_id == organization_id,
            _O.c.opportunity_id == opportunity_id,
            _O.c.company_id.is_(None),
            _O.c.dirty_revision == seen_revision,
        )
        .returning(_O.c.id)
    )
    return deleted.first() is not None


# --- currency threshold fan-out requests -------------------------------------------------------


def _check_currency(currency: str) -> None:
    if not _CURRENCY.fullmatch(currency):
        raise ValueError("currency must be a three-letter ISO 4217 code")


async def request_fanout(session: AsyncSession, organization_id: uuid.UUID, currency: str) -> int:
    """Request re-evaluation of the companies affected by ``currency``'s
    thresholds. Repeated requests coalesce into one row; each increments
    ``generation``. Returns the new generation."""
    _check_currency(currency)
    statement = pg_insert(_F).values(organization_id=organization_id, currency=currency)
    upsert = statement.on_conflict_do_update(
        index_elements=[_F.c.organization_id, _F.c.currency],
        set_={
            "generation": _F.c.generation + 1,
            "requested_at": func.now(),
            "updated_at": func.now(),
        },
    ).returning(_F.c.generation)
    generation: int = (await session.execute(upsert)).scalar_one()
    return generation


async def complete_fanout(
    session: AsyncSession, organization_id: uuid.UUID, currency: str, generation: int
) -> bool:
    """Record that ``generation`` was processed. Returns True when nothing is
    pending any more, False when a newer request arrived meanwhile (it stays
    pending). ``processed_generation`` never moves backwards."""
    _check_currency(currency)
    if generation < 1:
        raise ValueError("generation must be at least 1")
    row = (
        await session.execute(
            update(_F)
            .where(
                _F.c.organization_id == organization_id,
                _F.c.currency == currency,
                _F.c.generation >= generation,
            )
            .values(
                processed_generation=func.greatest(_F.c.processed_generation, generation),
                processed_at=func.now(),
                failed_attempts=0,
                retry_after=None,
                updated_at=func.now(),
            )
            .returning(_F.c.generation, _F.c.processed_generation)
        )
    ).first()
    if row is None:
        raise LookupError("no fan-out request with that generation")
    return bool(row[1] >= row[0])


async def record_fanout_failure(
    session: AsyncSession,
    organization_id: uuid.UUID,
    currency: str,
    generation: int,
    *,
    now: datetime,
) -> bool:
    """Back off a fan-out request whose processing of ``generation`` failed:
    ``failed_attempts + 1``, ``retry_after = now + failure_backoff(failed_attempts)``.
    Only while ``generation`` is still the newest request AND still pending: a
    newer request (it must be processed soon) or a completed one is left alone
    (returns False). Generations are never changed; ``complete_fanout`` resets
    the back-off. The table has no error-code column: callers log the code."""
    _check_currency(currency)
    if generation < 1:
        raise ValueError("generation must be at least 1")
    _require_aware(now)
    row = (
        await session.execute(
            update(_F)
            .where(
                _F.c.organization_id == organization_id,
                _F.c.currency == currency,
                _F.c.generation == generation,
                _F.c.processed_generation < _F.c.generation,
            )
            .values(
                failed_attempts=_F.c.failed_attempts + 1,
                retry_after=literal(now, DateTime(timezone=True)) + _BACKOFF_INTERVAL,
                updated_at=func.now(),
            )
            .returning(_F.c.id)
        )
    ).first()
    return row is not None
