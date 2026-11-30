"""/api/v1/opportunities endpoints (organization from the X-Organization-ID header)."""

import uuid
from datetime import UTC, datetime
from typing import Annotated

from fastapi import APIRouter, Depends, Query, Response, status

from app.db.session import DbSession
from app.modules.intelligence import listing
from app.modules.opportunities import service
from app.modules.opportunities.models import OpportunitySource, OpportunityStatus
from app.modules.opportunities.schemas import (
    OpportunityCreate,
    OpportunityListItem,
    OpportunityRead,
    OpportunitySort,
    OpportunityUpdate,
)
from app.modules.organizations.dependencies import OrganizationContext, require_permission
from app.modules.organizations.permissions import Permission
from app.schemas.common import ORG_SCOPED_ERRORS, Page, PageParams, page_params

router = APIRouter(prefix="/opportunities", tags=["opportunities"])

ReadCtx = Annotated[OrganizationContext, Depends(require_permission(Permission.OPPORTUNITIES_READ))]
CreateCtx = Annotated[
    OrganizationContext, Depends(require_permission(Permission.OPPORTUNITIES_CREATE))
]
UpdateCtx = Annotated[
    OrganizationContext, Depends(require_permission(Permission.OPPORTUNITIES_UPDATE_OWN))
]
DeleteCtx = Annotated[
    OrganizationContext, Depends(require_permission(Permission.OPPORTUNITIES_DELETE))
]

_WRITE_ERRORS: dict[int | str, dict[str, str]] = {
    **ORG_SCOPED_ERRORS,
    422: {"description": "Validation error, inconsistent values, or a linked record not found"},
}


@router.post(
    "",
    response_model=OpportunityRead,
    status_code=status.HTTP_201_CREATED,
    summary="Create a manual opportunity (CRM deals arrive through the sync)",
    responses=_WRITE_ERRORS,
)
async def create_opportunity(
    data: OpportunityCreate, ctx: CreateCtx, session: DbSession
) -> OpportunityRead:
    return OpportunityRead.model_validate(await service.create_opportunity(session, ctx, data))


@router.get("", response_model=Page[OpportunityListItem], responses=ORG_SCOPED_ERRORS)
async def list_opportunities(
    ctx: ReadCtx,
    session: DbSession,
    paging: Annotated[PageParams, Depends(page_params)],
    q: Annotated[str | None, Query(max_length=200, description="Search by name")] = None,
    status: OpportunityStatus | None = None,
    source: OpportunitySource | None = None,
    company_id: uuid.UUID | None = None,
    contact_id: uuid.UUID | None = None,
    owner_user_id: uuid.UUID | None = None,
    integration_connection_id: Annotated[
        uuid.UUID | None, Query(description="Opportunities imported by this CRM connection")
    ] = None,
    sort: Annotated[
        OpportunitySort,
        Query(
            description="priority / -priority: the STORED priority ranking (needs read access "
            "to companies, opportunities and signals); unranked opportunities come last."
        ),
    ] = "-created_at",
) -> Page[OpportunityListItem]:
    items, total = await service.list_opportunities(
        session,
        ctx,
        paging,
        q=q,
        status=status,
        source=source,
        company_id=company_id,
        contact_id=contact_id,
        owner_user_id=owner_user_id,
        integration_connection_id=integration_connection_id,
        sort=sort,
    )
    page_items = [OpportunityListItem.model_validate(item) for item in items]
    if listing.can_read_priority(ctx):  # otherwise priority stays null
        stored = await listing.opportunity_priorities(
            session, ctx.organization_id, items, datetime.now(UTC)
        )
        for page_item in page_items:
            page_item.priority = stored[page_item.id]
    return Page(
        items=page_items,
        total=total,
        page=paging.page,
        page_size=paging.page_size,
    )


@router.get("/{opportunity_id}", response_model=OpportunityRead, responses=ORG_SCOPED_ERRORS)
async def get_opportunity(
    opportunity_id: uuid.UUID, ctx: ReadCtx, session: DbSession
) -> OpportunityRead:
    return OpportunityRead.model_validate(
        await service.get_opportunity(session, ctx, opportunity_id)
    )


@router.patch("/{opportunity_id}", response_model=OpportunityRead, responses=_WRITE_ERRORS)
async def update_opportunity(
    opportunity_id: uuid.UUID, data: OpportunityUpdate, ctx: UpdateCtx, session: DbSession
) -> OpportunityRead:
    return OpportunityRead.model_validate(
        await service.update_opportunity(session, ctx, opportunity_id, data)
    )


@router.delete(
    "/{opportunity_id}", status_code=status.HTTP_204_NO_CONTENT, responses=ORG_SCOPED_ERRORS
)
async def delete_opportunity(
    opportunity_id: uuid.UUID, ctx: DeleteCtx, session: DbSession
) -> Response:
    await service.delete_opportunity(session, ctx, opportunity_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)
