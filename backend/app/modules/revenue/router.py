"""/api/v1/revenue (Sprint 4D-1): read-only revenue intelligence.

Everything is per currency; see app/modules/revenue/service.py for the rules.
Readable by anyone who may read opportunities (``opportunities:read``).
"""

import uuid
from datetime import date
from typing import Annotated

from fastapi import APIRouter, Depends, Query

from app.db.session import DbSession
from app.modules.companies.service import get_company
from app.modules.opportunities.models import OpportunityStatus
from app.modules.organizations.dependencies import OrganizationContext, require_permission
from app.modules.organizations.permissions import Permission
from app.modules.revenue import service
from app.modules.revenue.schemas import PipelineByStage, RevenueByCompany, RevenueSummary
from app.schemas.common import ORG_SCOPED_ERRORS, PageParams, page_params

router = APIRouter(prefix="/revenue", tags=["revenue"])

ReadCtx = Annotated[OrganizationContext, Depends(require_permission(Permission.OPPORTUNITIES_READ))]
Currency = Annotated[str, Query(pattern="^[A-Z]{3}$", description="ISO 4217 code, e.g. USD.")]
ClosedFrom = Annotated[
    date | None, Query(description="Won/lost: actual close date on or after (inclusive).")
]
ClosedTo = Annotated[
    date | None, Query(description="Won/lost: actual close date on or before (inclusive).")
]


@router.get(
    "/summary",
    response_model=RevenueSummary,
    summary="Open pipeline, weighted pipeline, won and lost, per currency",
    responses=ORG_SCOPED_ERRORS,
)
async def get_summary(
    ctx: ReadCtx,
    session: DbSession,
    closed_from: ClosedFrom = None,
    closed_to: ClosedTo = None,
    company_id: uuid.UUID | None = None,
) -> RevenueSummary:
    period = service.validate_period(closed_from, closed_to)
    if company_id is not None:
        await get_company(ctx, session, company_id)  # 404 outside this organization
    return await service.revenue_summary(
        session, ctx.organization_id, period=period, company_id=company_id
    )


@router.get(
    "/by-stage",
    response_model=PipelineByStage,
    summary="Open pipeline grouped by pipeline, stage label and currency",
    responses=ORG_SCOPED_ERRORS,
)
async def get_by_stage(
    ctx: ReadCtx,
    session: DbSession,
    currency: Annotated[str | None, Query(pattern="^[A-Z]{3}$")] = None,
    company_id: uuid.UUID | None = None,
) -> PipelineByStage:
    if company_id is not None:
        await get_company(ctx, session, company_id)
    return await service.pipeline_by_stage(
        session, ctx.organization_id, currency=currency, company_id=company_id
    )


@router.get(
    "/by-company",
    response_model=RevenueByCompany,
    summary="Companies ranked by amount in ONE currency and status",
    responses=ORG_SCOPED_ERRORS,
)
async def get_by_company(
    ctx: ReadCtx,
    session: DbSession,
    currency: Currency,
    paging: Annotated[PageParams, Depends(page_params)],
    status: OpportunityStatus = OpportunityStatus.OPEN,
    closed_from: ClosedFrom = None,
    closed_to: ClosedTo = None,
) -> RevenueByCompany:
    period = service.validate_period(closed_from, closed_to)
    return await service.revenue_by_company(
        session,
        ctx.organization_id,
        currency=currency,
        status=status,
        period=period,
        paging=paging,
    )
