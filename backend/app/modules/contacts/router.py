"""/api/v1/contacts endpoints (organization from the X-Organization-ID header)."""

import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, Query, Response, status

from app.db.session import DbSession
from app.modules.contacts import service
from app.modules.contacts.models import ContactLifecycleStage
from app.modules.contacts.schemas import ContactCreate, ContactRead, ContactSort, ContactUpdate
from app.modules.organizations.dependencies import OrganizationContext, require_permission
from app.modules.organizations.permissions import Permission
from app.schemas.common import ORG_SCOPED_ERRORS, Page, PageParams, page_params

router = APIRouter(prefix="/contacts", tags=["contacts"])
ERRORS = ORG_SCOPED_ERRORS

ReadCtx = Annotated[OrganizationContext, Depends(require_permission(Permission.CONTACTS_READ))]
CreateCtx = Annotated[OrganizationContext, Depends(require_permission(Permission.CONTACTS_CREATE))]
# Updating needs "own" at least; the service then checks own-vs-any per record.
UpdateCtx = Annotated[
    OrganizationContext, Depends(require_permission(Permission.CONTACTS_UPDATE_OWN))
]
DeleteCtx = Annotated[OrganizationContext, Depends(require_permission(Permission.CONTACTS_DELETE))]

_WRITE_ERRORS: dict[int | str, dict[str, str]] = {
    **ERRORS,
    409: {"description": "Duplicate email in this organization"},
    422: {"description": "Validation error or company/owner not in this organization"},
}


@router.post(
    "", response_model=ContactRead, status_code=status.HTTP_201_CREATED, responses=_WRITE_ERRORS
)
async def create_contact(data: ContactCreate, ctx: CreateCtx, session: DbSession) -> ContactRead:
    return ContactRead.model_validate(await service.create_contact(session, ctx, data))


@router.get("", response_model=Page[ContactRead], responses=ERRORS)
async def list_contacts(
    ctx: ReadCtx,
    session: DbSession,
    paging: Annotated[PageParams, Depends(page_params)],
    q: Annotated[str | None, Query(max_length=200, description="Search name or email")] = None,
    company_id: uuid.UUID | None = None,
    owner_user_id: uuid.UUID | None = None,
    lifecycle_stage: ContactLifecycleStage | None = None,
    sort: ContactSort = "last_name",
) -> Page[ContactRead]:
    items, total = await service.list_contacts(
        session,
        ctx,
        paging,
        q=q,
        company_id=company_id,
        owner_user_id=owner_user_id,
        lifecycle_stage=lifecycle_stage,
        sort=sort,
    )
    return Page(
        items=[ContactRead.model_validate(c) for c in items],
        total=total,
        page=paging.page,
        page_size=paging.page_size,
    )


@router.get("/{contact_id}", response_model=ContactRead, responses=ERRORS)
async def get_contact(contact_id: uuid.UUID, ctx: ReadCtx, session: DbSession) -> ContactRead:
    return ContactRead.model_validate(await service.get_contact(session, ctx, contact_id))


@router.patch("/{contact_id}", response_model=ContactRead, responses=_WRITE_ERRORS)
async def update_contact(
    contact_id: uuid.UUID, data: ContactUpdate, ctx: UpdateCtx, session: DbSession
) -> ContactRead:
    return ContactRead.model_validate(await service.update_contact(session, ctx, contact_id, data))


@router.delete(
    "/{contact_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Delete a contact (linked leads are kept, unlinked)",
    responses=ERRORS,
)
async def delete_contact(contact_id: uuid.UUID, ctx: DeleteCtx, session: DbSession) -> Response:
    await service.delete_contact(session, ctx, contact_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)
