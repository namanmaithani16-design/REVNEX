"""Keeping activities when the records they link to go away (Sprint 4B).

Imported by the companies / contacts / leads / opportunities services right
before they delete a record. Depends only on the Activity model, so those
services can use it without importing the activities service.
"""

import uuid

from sqlalchemy import update
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.activities.models import Activity

LINKABLE = ("company_id", "contact_id", "lead_id", "opportunity_id")


async def unlink_activities(
    session: AsyncSession, organization_id: uuid.UUID, field: str, record_id: uuid.UUID
) -> int:
    """Keep the activities, clear only that link. Returns how many were
    unlinked (reported in the deletion's audit event). Never deletes."""
    if field not in LINKABLE:
        raise ValueError(f"Not an activity link: {field}")
    result = await session.execute(
        update(Activity)
        .where(Activity.organization_id == organization_id, getattr(Activity, field) == record_id)
        .values({field: None})
    )
    return int(result.rowcount)  # type: ignore[attr-defined]
