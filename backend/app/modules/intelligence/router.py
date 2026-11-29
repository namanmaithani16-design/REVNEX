"""/api/v1/intelligence (Sprint 4E-2): priority-v1 detail endpoints.

Read-only. Each request evaluates with ONE timezone-aware ``now``. The
organization comes from the authenticated context (``X-Organization-ID`` +
membership), never from a parameter; every query is organization-scoped and
runs under Row-Level Security. Suggested actions are informational only:
nothing here writes, calls a CRM or contacts anyone.
"""

import uuid
from datetime import UTC, datetime
from typing import Annotated

from fastapi import APIRouter, Depends

from app.db.session import DbSession
from app.modules.intelligence import service
from app.modules.intelligence.schemas import CompanyPriorityRead, OpportunityPriorityRead
from app.modules.organizations.dependencies import OrganizationContext, require_permission
from app.modules.organizations.permissions import Permission
from app.schemas.common import ORG_SCOPED_ERRORS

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
