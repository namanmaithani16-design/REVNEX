"""/api/v1/companies endpoints (organization from the X-Organization-ID header)."""

import uuid
from datetime import UTC, datetime
from typing import Annotated

from fastapi import APIRouter, Depends, Query, Response, status

from app.db.session import DbSession
from app.modules.companies import service
from app.modules.companies.models import CompanyLifecycleStage
from app.modules.companies.schemas import (
    CompanyCreate,
    CompanyListItem,
    CompanyRead,
    CompanySort,
    CompanyUpdate,
)
from app.modules.intelligence import listing
from app.modules.organizations.dependencies import OrganizationContext, require_permission
from app.modules.organizations.permissions import Permission
from app.schemas.common import ORG_SCOPED_ERRORS, Page, PageParams, page_params

router = APIRouter(prefix="/companies", tags=["companies"])

ERRORS = ORG_SCOPED_ERRORS

ReadCtx = Annotated[OrganizationContext, Depends(require_permission(Permission.COMPANIES_READ))]
CreateCtx = Annotated[OrganizationContext, Depends(require_permission(Permission.COMPANIES_CREATE))]
UpdateCtx = Annotated[OrganizationContext, Depends(require_permission(Permission.COMPANIES_UPDATE))]
DeleteCtx = Annotated[OrganizationContext, Depends(require_permission(Permission.COMPANIES_DELETE))]


@router.post(
    "",
    response_model=CompanyRead,
    status_code=status.HTTP_201_CREATED,
    responses={**ERRORS, 409: {"description": "Duplicate domain in this organization"}},
)
async def create_company(data: CompanyCreate, ctx: CreateCtx, session: DbSession) -> CompanyRead:
    return CompanyRead.model_validate(await service.create_company(session, ctx, data))


@router.get("", response_model=Page[CompanyListItem], responses=ERRORS)
async def list_companies(
    ctx: ReadCtx,
    session: DbSession,
    paging: Annotated[PageParams, Depends(page_params)],
    q: Annotated[str | None, Query(max_length=200, description="Search name or domain")] = None,
    industry: Annotated[str | None, Query(max_length=100)] = None,
    country: Annotated[str | None, Query(min_length=2, max_length=2)] = None,
    lifecycle_stage: CompanyLifecycleStage | None = None,
    owner_user_id: uuid.UUID | None = None,
    sort: Annotated[
        CompanySort,
        Query(
            description="priority / -priority: the STORED priority ranking (needs read access "
            "to companies, opportunities and signals); unranked companies come last."
        ),
    ] = "name",
) -> Page[CompanyListItem]:
    items, total = await service.list_companies(
        session,
        ctx,
        paging,
        q=q,
        industry=industry,
        country=country,
        lifecycle_stage=lifecycle_stage,
        owner_user_id=owner_user_id,
        sort=sort,
    )
    page_items = [CompanyListItem.model_validate(c) for c in items]
    if listing.can_read_priority(ctx):  # otherwise priority stays null
        stored = await listing.company_priorities(
            session, ctx.organization_id, [c.id for c in page_items], datetime.now(UTC)
        )
        for item in page_items:
            item.priority = stored[item.id]
    return Page(
        items=page_items,
        total=total,
        page=paging.page,
        page_size=paging.page_size,
    )


@router.get("/{company_id}", response_model=CompanyRead, responses=ERRORS)
async def get_company(company_id: uuid.UUID, ctx: ReadCtx, session: DbSession) -> CompanyRead:
    return CompanyRead.model_validate(await service.get_company(ctx, session, company_id))


@router.patch(
    "/{company_id}",
    response_model=CompanyRead,
    responses={**ERRORS, 409: {"description": "Duplicate domain in this organization"}},
)
async def update_company(
    company_id: uuid.UUID, data: CompanyUpdate, ctx: UpdateCtx, session: DbSession
) -> CompanyRead:
    return CompanyRead.model_validate(await service.update_company(session, ctx, company_id, data))


@router.delete(
    "/{company_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Delete a company (its contacts and leads are kept, unlinked)",
    responses=ERRORS,
)
async def delete_company(company_id: uuid.UUID, ctx: DeleteCtx, session: DbSession) -> Response:
    await service.delete_company(session, ctx, company_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)
