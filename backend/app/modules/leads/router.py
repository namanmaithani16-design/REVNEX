"""/api/v1/leads endpoints (organization from the X-Organization-ID header)."""

import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, Query, Response, status

from app.db.session import DbSession
from app.modules.companies.schemas import CompanyRead
from app.modules.contacts.schemas import ContactRead
from app.modules.leads import service
from app.modules.leads.models import LeadRating, LeadSource, LeadStatus
from app.modules.leads.schemas import (
    LeadConvertRequest,
    LeadConvertResponse,
    LeadCreate,
    LeadRead,
    LeadSort,
    LeadUpdate,
)
from app.modules.organizations.dependencies import OrganizationContext, require_permission
from app.modules.organizations.permissions import Permission
from app.schemas.common import ORG_SCOPED_ERRORS, Page, PageParams, page_params

router = APIRouter(prefix="/leads", tags=["leads"])

ReadCtx = Annotated[OrganizationContext, Depends(require_permission(Permission.LEADS_READ))]
CreateCtx = Annotated[OrganizationContext, Depends(require_permission(Permission.LEADS_CREATE))]
UpdateCtx = Annotated[OrganizationContext, Depends(require_permission(Permission.LEADS_UPDATE_OWN))]
DeleteCtx = Annotated[OrganizationContext, Depends(require_permission(Permission.LEADS_DELETE))]
ConvertCtx = Annotated[OrganizationContext, Depends(require_permission(Permission.LEADS_CONVERT))]

_WRITE_ERRORS: dict[int | str, dict[str, str]] = {
    **ORG_SCOPED_ERRORS,
    422: {"description": "Validation error or linked record not in this organization"},
}


@router.post(
    "", response_model=LeadRead, status_code=status.HTTP_201_CREATED, responses=_WRITE_ERRORS
)
async def create_lead(data: LeadCreate, ctx: CreateCtx, session: DbSession) -> LeadRead:
    return LeadRead.model_validate(await service.create_lead(session, ctx, data))


@router.get("", response_model=Page[LeadRead], responses=ORG_SCOPED_ERRORS)
async def list_leads(
    ctx: ReadCtx,
    session: DbSession,
    paging: Annotated[PageParams, Depends(page_params)],
    q: Annotated[
        str | None, Query(max_length=200, description="Search name, email or company name")
    ] = None,
    status: LeadStatus | None = None,
    source: LeadSource | None = None,
    rating: LeadRating | None = None,
    owner_user_id: uuid.UUID | None = None,
    company_id: uuid.UUID | None = None,
    sort: LeadSort = "-created_at",
) -> Page[LeadRead]:
    items, total = await service.list_leads(
        session,
        ctx,
        paging,
        q=q,
        status=status,
        source=source,
        rating=rating,
        owner_user_id=owner_user_id,
        company_id=company_id,
        sort=sort,
    )
    return Page(
        items=[LeadRead.model_validate(lead) for lead in items],
        total=total,
        page=paging.page,
        page_size=paging.page_size,
    )


@router.get("/{lead_id}", response_model=LeadRead, responses=ORG_SCOPED_ERRORS)
async def get_lead(lead_id: uuid.UUID, ctx: ReadCtx, session: DbSession) -> LeadRead:
    return LeadRead.model_validate(await service.get_lead(session, ctx, lead_id))


@router.patch("/{lead_id}", response_model=LeadRead, responses=_WRITE_ERRORS)
async def update_lead(
    lead_id: uuid.UUID, data: LeadUpdate, ctx: UpdateCtx, session: DbSession
) -> LeadRead:
    return LeadRead.model_validate(await service.update_lead(session, ctx, lead_id, data))


@router.delete("/{lead_id}", status_code=status.HTTP_204_NO_CONTENT, responses=ORG_SCOPED_ERRORS)
async def delete_lead(lead_id: uuid.UUID, ctx: DeleteCtx, session: DbSession) -> Response:
    await service.delete_lead(session, ctx, lead_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post(
    "/{lead_id}/convert",
    response_model=LeadConvertResponse,
    summary="Convert a lead into a contact (and optionally a company), atomically",
    responses={
        **_WRITE_ERRORS,
        409: {"description": "Already converted, disqualified, or a duplicate was found"},
    },
)
async def convert_lead(
    lead_id: uuid.UUID, data: LeadConvertRequest, ctx: ConvertCtx, session: DbSession
) -> LeadConvertResponse:
    lead, contact, company, created_contact, created_company = await service.convert_lead(
        session, ctx, lead_id, data
    )
    return LeadConvertResponse(
        lead=LeadRead.model_validate(lead),
        contact=ContactRead.model_validate(contact),
        company=CompanyRead.model_validate(company) if company else None,
        created_contact=created_contact,
        created_company=created_company,
    )
