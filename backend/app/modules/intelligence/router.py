"""/api/v1/intelligence (Sprint 4E-2): priority-v1 detail endpoints; next actions (Sprint 5.2b).

Read-only. Each request evaluates with ONE timezone-aware ``now``. The
organization comes from the authenticated context (``X-Organization-ID`` +
membership), never from a parameter; every query is organization-scoped and
runs under Row-Level Security. Suggested actions are informational only:
nothing here writes, calls a CRM or contacts anyone.
"""

import uuid
from datetime import UTC, datetime
from typing import Annotated

from fastapi import APIRouter, Depends, Query

from app.db.session import DbSession
from app.modules.intelligence import next_actions, service
from app.modules.intelligence.actions import ACTION_CATEGORIES
from app.modules.intelligence.schemas import (
    CompanyPriorityRead,
    NextActionsPage,
    OpportunityPriorityRead,
)
from app.modules.organizations.dependencies import OrganizationContext, require_permission
from app.modules.organizations.permissions import Permission
from app.schemas.common import ORG_SCOPED_ERRORS, PageParams, page_params

router = APIRouter(prefix="/intelligence", tags=["intelligence"])

CompanyCtx = Annotated[OrganizationContext, Depends(require_permission(Permission.COMPANIES_READ))]
OpportunityCtx = Annotated[
    OrganizationContext, Depends(require_permission(Permission.OPPORTUNITIES_READ))
]


def _require_all(ctx: OrganizationContext) -> None:
    """A priority shows companies, opportunities and signals together: the
    caller must be allowed to read all three (403 otherwise)."""
    for permission in (
        Permission.COMPANIES_READ,
        Permission.OPPORTUNITIES_READ,
        Permission.SIGNALS_READ,
    ):
        ctx.require(permission)


@router.get(
    "/companies/{company_id}",
    response_model=CompanyPriorityRead,
    summary="Company priority (priority-v1): tier, dimensions, reasons, evidence, actions",
    responses=ORG_SCOPED_ERRORS,
)
async def get_company_priority(
    company_id: uuid.UUID, ctx: CompanyCtx, session: DbSession
) -> CompanyPriorityRead:
    _require_all(ctx)
    return await service.company_priority(session, ctx, company_id, datetime.now(UTC))


@router.get(
    "/opportunities/{opportunity_id}",
    response_model=OpportunityPriorityRead,
    summary="Open opportunity priority (priority-v1); 409 for won/lost opportunities",
    responses=ORG_SCOPED_ERRORS,
)
async def get_opportunity_priority(
    opportunity_id: uuid.UUID, ctx: OpportunityCtx, session: DbSession
) -> OpportunityPriorityRead:
    _require_all(ctx)
    return await service.opportunity_priority(session, ctx, opportunity_id, datetime.now(UTC))


@router.get(
    "/actions",
    response_model=NextActionsPage,
    summary="Suggested next actions (priority-v1), ranked across companies and orphan deals",
    responses={
        **ORG_SCOPED_ERRORS,
        422: {"description": "Invalid parameter, e.g. an unsupported action code"},
    },
)
async def list_next_actions(
    ctx: CompanyCtx,
    session: DbSession,
    paging: Annotated[PageParams, Depends(page_params)],
    owner_user_id: Annotated[
        uuid.UUID | None,
        Query(description="Company owner (company actions) / opportunity owner (orphan deals)"),
    ] = None,
    code: Annotated[
        list[str] | None,
        Query(description=f"Repeatable. One of: {', '.join(ACTION_CATEGORIES)}"),
    ] = None,
) -> NextActionsPage:
    """Read-only suggestions from the STORED priority results: nothing is
    computed here. Dirty / expired results are included and labelled
    (``source.freshness``); entities without a usable result are counted in
    ``not_computed``."""
    _require_all(ctx)
    return await next_actions.list_next_actions(
        session,
        ctx.organization_id,
        datetime.now(UTC),
        page=paging.page,
        page_size=paging.page_size,
        owner_user_id=owner_user_id,
        codes=code,
    )
