"""Keeping buying signals when their opportunity is deleted (Sprint 4D-2).

Imported by the opportunities service right before it deletes an
opportunity, INSIDE the same transaction: the signals keep everything except
the opportunity link, and each gets an ``opportunity_unlinked`` event. If
anything fails, the whole deletion rolls back (nothing is committed here).
Depends only on the signal models, so the opportunities service does not
import the signals service.
"""

import uuid
from datetime import UTC, datetime

from sqlalchemy import update
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.signals.models import BuyingSignal, BuyingSignalEvent, SignalEventType


async def unlink_signals(
    session: AsyncSession,
    organization_id: uuid.UUID,
    opportunity_id: uuid.UUID,
    *,
    actor_user_id: uuid.UUID | None,
) -> int:
    """Clear ``opportunity_id`` on the opportunity's signals (row locks are
    taken by the UPDATE itself) and record one event per signal. Returns how
    many were unlinked (reported in the deletion's audit event)."""
    result = await session.execute(
        update(BuyingSignal)
        .where(
            BuyingSignal.organization_id == organization_id,
            BuyingSignal.opportunity_id == opportunity_id,
        )
        .values(opportunity_id=None)
        .returning(BuyingSignal.id)
    )
    signal_ids = list(result.scalars())
    now = datetime.now(UTC)
    for signal_id in signal_ids:
        session.add(
            BuyingSignalEvent(
                organization_id=organization_id,
                signal_id=signal_id,
                event_type=SignalEventType.OPPORTUNITY_UNLINKED.value,
                actor_user_id=actor_user_id,
                details={"opportunity_id": str(opportunity_id)},
                created_at=now,
            )
        )
    await session.flush()
    return len(signal_ids)
