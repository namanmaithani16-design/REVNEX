"""/api/v1/companies/{company_id}/engagement (Sprint 4C, engagement-v1).

Read-only: the score is computed fresh from the company's activities on every
request; snapshots (history) are written by activity changes and the
worker's daily refresh, never by these endpoints.
"""

import uuid
from typing import Annotated

from fastapi import APIRouter, Depends

from app.db.session import DbSession
from app.modules.companies.service import get_company
from app.modules.engagement import service
from app.modules.engagement.schemas import EngagementRead, EngagementSnapshotRead
from app.modules.organizations.dependencies import OrganizationContext, require_permission
from app.modules.organizations.permissions import Permission
from app.schemas.common import ORG_SCOPED_ERRORS, Page, PageParams, page_params

router = APIRouter(prefix="/companies", tags=["engagement"])

ReadCtx = Annotated[OrganizationContext, Depends(require_permission(Permission.COMPANIES_READ))]


@router.get(
    "/{company_id}/engagement",
    response_model=EngagementRead,
    summary="Company engagement (engagement-v1): score or insufficient_data, with factors",
    responses=ORG_SCOPED_ERRORS,
)
async def get_engagement(company_id: uuid.UUID, ctx: ReadCtx, session: DbSession) -> EngagementRead:
    await get_company(ctx, session, company_id)  # 404 outside this organization
    return await service.engagement_view(session, ctx.organization_id, company_id)


@router.get(
    "/{company_id}/engagement/history",
    response_model=Page[EngagementSnapshotRead],
    summary="Append-only history of engagement results (newest first)",
    responses=ORG_SCOPED_ERRORS,
)
async def get_engagement_history(
    company_id: uuid.UUID,
    ctx: ReadCtx,
    session: DbSession,
    paging: Annotated[PageParams, Depends(page_params)],
) -> Page[EngagementSnapshotRead]:
    await get_company(ctx, session, company_id)
    rows, total = await service.list_history(session, ctx.organization_id, company_id, paging)
    return Page(
        items=[EngagementSnapshotRead.model_validate(row) for row in rows],
        total=total,
        page=paging.page,
        page_size=paging.page_size,
    )
