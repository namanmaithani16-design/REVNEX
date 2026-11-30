"""Daily engagement refresh (run by the worker's sweeper, Sprint 4C).

Why daily: recency decays with time even when nothing is logged, so a score
can change (or fall back to insufficient data) on its own. The refresh
re-scores every candidate company and appends a snapshot only when its result
changed.

Cross-tenant by nature, so it follows the worker's rule: candidates come from
the narrow SECURITY DEFINER function ``revnex_engagement_candidates``
(identifiers only, keyset-paged), and each company is then scored in a
session for ITS organization, under Row-Level Security.
"""

import logging
import uuid
from datetime import datetime

from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError

from app.db.session import Database
from app.db.tenancy import set_current_organization
from app.modules.engagement.models import SnapshotTrigger
from app.modules.engagement.scoring import MODEL_VERSION, WINDOW
from app.modules.engagement.service import record_if_changed
from app.modules.intelligence.invalidation import PriorityInvalidation
from app.modules.signals.detection import detect_engagement_rising

logger = logging.getLogger(__name__)

PAGE_SIZE = 500
_CANDIDATES = text(
    "SELECT organization_id, company_id "
    "FROM public.revnex_engagement_candidates(:version, :since, :now, :ao, :ac, :lim)"
)


async def refresh_all(database: Database, *, now: datetime, page_size: int = PAGE_SIZE) -> int:
    """Re-score every candidate company as of ``now``. Returns snapshots written."""
    written = 0
    after: tuple[uuid.UUID, uuid.UUID] | None = None
    while True:
        async with database.session_factory() as session:
            rows = [
                (row[0], row[1])
                for row in await session.execute(
                    _CANDIDATES,
                    {
                        "version": MODEL_VERSION,
                        "since": now - WINDOW,
                        "now": now,
                        "ao": after[0] if after else None,
                        "ac": after[1] if after else None,
                        "lim": page_size,
                    },
                )
            ]
        for organization_id, company_id in rows:
            try:
                async with database.session_factory() as session:
                    await set_current_organization(session, organization_id)
                    snapshot = await record_if_changed(
                        session,
                        organization_id,
                        company_id,
                        trigger=SnapshotTrigger.DAILY_REFRESH,
                        as_of=now,
                    )
                    # Sprint 4D-3: the 30-day comparison moves every day.
                    await detect_engagement_rising(session, organization_id, company_id, now=now)
                    # Stored priority (Sprint 4E-3b.3): the snapshot and the
                    # engagement-rising signal are inputs; the last step.
                    await PriorityInvalidation(organization_id).companies(company_id).apply(session)
                    await session.commit()
                    written += snapshot is not None
            except SQLAlchemyError:
                # One company failing must not stop the others; it is retried tomorrow.
                logger.warning(
                    "Engagement refresh failed for a company", extra={"company_id": str(company_id)}
                )
        if len(rows) < page_size:
            return written
        after = rows[-1]
