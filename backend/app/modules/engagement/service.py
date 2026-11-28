"""Engagement: compute (always fresh), snapshot (only on change), read history.

All queries run in the caller's organization (explicit filters + RLS).
Only that organization's activities with that ``company_id`` feed a score.
"""

import uuid
from collections.abc import Iterable, Sequence
from datetime import UTC, datetime

from sqlalchemy import func, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.activities.models import Activity
from app.modules.companies.models import Company
from app.modules.engagement.models import EngagementSnapshot, SnapshotTrigger
from app.modules.engagement.schemas import EngagementChange, EngagementRead, FactorRead
from app.modules.engagement.scoring import (
    MODEL_VERSION,
    PARAMETERS,
    WINDOW,
    ActivityFact,
    EngagementResult,
    score_company,
)
from app.schemas.common import PageParams

_COUNTED = tuple(kind for kind, weight in PARAMETERS["weights"].items() if weight > 0)


async def compute(
    session: AsyncSession, organization_id: uuid.UUID, company_id: uuid.UUID, as_of: datetime
) -> EngagementResult:
    window_start = as_of - WINDOW
    rows = await session.execute(
        select(Activity.occurred_at, Activity.activity_type, Activity.direction, Activity.source)
        .where(
            Activity.organization_id == organization_id,
            Activity.company_id == company_id,
            Activity.occurred_at >= window_start,  # includes future ones (reported, not counted)
        )
        .order_by(Activity.occurred_at, Activity.id)
    )
    facts = [ActivityFact(r[0], r[1], r[2], r[3]) for r in rows]
    last_counted_at = await session.scalar(
        select(func.max(Activity.occurred_at)).where(
            Activity.organization_id == organization_id,
            Activity.company_id == company_id,
            Activity.activity_type.in_(_COUNTED),
            Activity.occurred_at <= as_of,
        )
    )
    return score_company(facts, as_of=as_of, last_counted_at=last_counted_at)


async def _latest(
    session: AsyncSession, organization_id: uuid.UUID, company_id: uuid.UUID, limit: int
) -> list[EngagementSnapshot]:
    rows = await session.scalars(
        select(EngagementSnapshot)
        .where(
            EngagementSnapshot.organization_id == organization_id,
            EngagementSnapshot.company_id == company_id,
            EngagementSnapshot.model_version == MODEL_VERSION,
        )
        .order_by(EngagementSnapshot.computed_at.desc(), EngagementSnapshot.id.desc())
        .limit(limit)
    )
    return list(rows)


def _same(snapshot: EngagementSnapshot, result: EngagementResult) -> bool:
    return (snapshot.status, snapshot.score, snapshot.category) == (
        result.status,
        result.score,
        result.category,
    )


async def record_if_changed(
    session: AsyncSession,
    organization_id: uuid.UUID,
    company_id: uuid.UUID,
    *,
    trigger: SnapshotTrigger,
    as_of: datetime | None = None,
) -> EngagementSnapshot | None:
    """Append a snapshot if the company's result differs from its latest one
    (or it has none yet). Never updates an existing snapshot.

    A transaction-level advisory lock per company serializes concurrent
    writers (an activity change and the daily refresh), so the same result
    can never be appended twice."""
    exists = await session.scalar(
        select(Company.id).where(
            Company.organization_id == organization_id, Company.id == company_id
        )
    )
    if exists is None:
        return None  # deleted company: its snapshots went with it
    await session.execute(
        text("SELECT pg_advisory_xact_lock(hashtextextended(:key, 0))"),
        {"key": f"revnex:engagement:{organization_id}:{company_id}"},
    )
    now = as_of or datetime.now(UTC)
    result = await compute(session, organization_id, company_id, now)
    latest = await _latest(session, organization_id, company_id, 1)
    if latest and _same(latest[0], result):
        return None
    snapshot = EngagementSnapshot(
        organization_id=organization_id,
        company_id=company_id,
        model_version=result.model_version,
        status=result.status,
        score=result.score,
        category=result.category,
        factors=[factor.as_dict() for factor in result.factors],
        coverage=result.coverage,
        reason=result.reason,
        window_start=result.window_start,
        as_of=result.as_of,
        last_activity_at=result.last_activity_at,
        trigger=trigger.value,
        computed_at=datetime.now(UTC),
    )
    session.add(snapshot)
    await session.flush()
    return snapshot


async def refresh_companies(
    session: AsyncSession,
    organization_id: uuid.UUID,
    company_ids: Iterable[uuid.UUID | None],
    *,
    trigger: SnapshotTrigger = SnapshotTrigger.ACTIVITY_CHANGE,
) -> None:
    """After activities changed: re-snapshot every affected company (e.g. both
    the old and the new company of a moved activity). Runs inside the
    caller's transaction, so it commits (or rolls back) with the change."""
    for company_id in sorted({c for c in company_ids if c is not None}, key=str):
        await record_if_changed(session, organization_id, company_id, trigger=trigger)


def _change(
    result: EngagementResult, history: Sequence[EngagementSnapshot]
) -> EngagementChange | None:
    """Compare with the previous DIFFERENT result: the latest snapshot if it
    differs from now, otherwise the one before it."""
    previous = next((snap for snap in history if not _same(snap, result)), None)
    if previous is None:
        return None
    before = {f["key"]: float(f["points"]) for f in previous.factors}
    deltas: dict[str, float] = {}
    for factor in result.factors:
        delta = round(factor.points - before.get(factor.key, 0.0), 1)
        if delta:
            deltas[factor.key] = delta
    for key, points in before.items():
        if key not in {f.key for f in result.factors} and points:
            deltas[key] = round(-points, 1)
    return EngagementChange(
        previous_status=previous.status,
        previous_score=previous.score,
        previous_category=previous.category,
        previous_computed_at=previous.computed_at,
        factor_deltas=deltas,
    )


async def engagement_view(
    session: AsyncSession, organization_id: uuid.UUID, company_id: uuid.UUID
) -> EngagementRead:
    result = await compute(session, organization_id, company_id, datetime.now(UTC))
    history = await _latest(session, organization_id, company_id, 2)
    return EngagementRead(
        company_id=company_id,
        model_version=result.model_version,
        status=result.status,
        score=result.score,
        category=result.category,
        as_of=result.as_of,
        window_start=result.window_start,
        last_activity_at=result.last_activity_at,
        factors=[FactorRead(**factor.as_dict()) for factor in result.factors],
        coverage=result.coverage,
        reason=result.reason,
        parameters=result.parameters,
        change=_change(result, history),
    )


async def list_history(
    session: AsyncSession, organization_id: uuid.UUID, company_id: uuid.UUID, paging: PageParams
) -> tuple[list[EngagementSnapshot], int]:
    scoped = select(EngagementSnapshot).where(
        EngagementSnapshot.organization_id == organization_id,
        EngagementSnapshot.company_id == company_id,
    )
    total = await session.scalar(select(func.count()).select_from(scoped.subquery()))
    rows = await session.scalars(
        scoped.order_by(EngagementSnapshot.computed_at.desc(), EngagementSnapshot.id.desc())
        .limit(paging.page_size)
        .offset(paging.offset)
    )
    return list(rows), int(total or 0)
