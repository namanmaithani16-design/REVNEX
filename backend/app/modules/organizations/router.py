"""/api/v1/organizations endpoints."""

import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, Response, status

from app.db.session import DbSession
from app.modules.audit import service as audit
from app.modules.identity.dependencies import CurrentAuthDep
from app.modules.organizations import service
from app.modules.organizations.dependencies import (
    OrganizationContext,
    require_organization_permission,
)
from app.modules.organizations.permissions import Permission
from app.modules.organizations.schemas import (
    AuditEventRead,
    MemberInvite,
    MemberRead,
    MembershipUpdate,
    OrganizationCreate,
    OrganizationMembershipView,
    OrganizationRead,
    OrganizationUpdate,
)
from app.schemas.common import Page, PageParams, page_params

router = APIRouter(prefix="/organizations", tags=["organizations"])

_ERRORS: dict[int | str, dict[str, str]] = {
    401: {"description": "Not authenticated"},
    403: {"description": "Missing permission or inactive membership"},
    404: {"description": "Not found (or not a member)"},
}


# Each alias = "an OrganizationContext for the path's organization, and the
# caller must hold this permission there".
ReadCtx = Annotated[
    OrganizationContext, Depends(require_organization_permission(Permission.ORGANIZATION_READ))
]
UpdateCtx = Annotated[
    OrganizationContext, Depends(require_organization_permission(Permission.ORGANIZATION_UPDATE))
]
MembersReadCtx = Annotated[
    OrganizationContext, Depends(require_organization_permission(Permission.MEMBERS_READ))
]
MembersManageCtx = Annotated[
    OrganizationContext, Depends(require_organization_permission(Permission.MEMBERS_MANAGE))
]
AuditCtx = Annotated[
    OrganizationContext, Depends(require_organization_permission(Permission.AUDIT_READ))
]


@router.post(
    "",
    response_model=OrganizationMembershipView,
    status_code=status.HTTP_201_CREATED,
    summary="Create an organization (you become its owner)",
)
async def create_organization(
    data: OrganizationCreate, auth: CurrentAuthDep, session: DbSession
) -> OrganizationMembershipView:
    organization, membership = await service.create_organization(session, auth.user, data)
    await session.commit()
    return service.membership_view(organization, membership)


@router.get(
    "",
    response_model=list[OrganizationMembershipView],
    summary="Organizations you belong to (including pending invitations)",
)
async def list_organizations(
    auth: CurrentAuthDep, session: DbSession
) -> list[OrganizationMembershipView]:
    rows = await service.list_user_organizations(session, auth.user.id)
    return [service.membership_view(org, membership) for org, membership in rows]


@router.get("/{organization_id}", response_model=OrganizationRead, responses=_ERRORS)
async def get_organization(ctx: ReadCtx) -> OrganizationRead:
    return OrganizationRead.model_validate(ctx.organization)


@router.patch("/{organization_id}", response_model=OrganizationRead, responses=_ERRORS)
async def update_organization(
    data: OrganizationUpdate, ctx: UpdateCtx, session: DbSession
) -> OrganizationRead:
    return OrganizationRead.model_validate(await service.update_organization(session, ctx, data))


@router.get("/{organization_id}/members", response_model=list[MemberRead], responses=_ERRORS)
async def list_members(ctx: MembersReadCtx, session: DbSession) -> list[MemberRead]:
    return await service.list_members(session, ctx.organization_id)


@router.post(
    "/{organization_id}/members",
    response_model=MemberRead,
    status_code=status.HTTP_201_CREATED,
    summary="Invite an existing REVNEX user (they must accept)",
    responses=_ERRORS,
)
async def invite_member(
    data: MemberInvite, ctx: MembersManageCtx, session: DbSession
) -> MemberRead:
    return await service.invite_member(session, ctx, data)


@router.patch(
    "/{organization_id}/members/{membership_id}",
    response_model=MemberRead,
    summary="Change a member's role or suspend/reactivate them",
    responses={**_ERRORS, 409: {"description": "Would leave no active owner"}},
)
async def update_member(
    membership_id: uuid.UUID, data: MembershipUpdate, ctx: MembersManageCtx, session: DbSession
) -> MemberRead:
    return await service.update_membership(session, ctx, membership_id, data)


@router.delete(
    "/{organization_id}/members/{membership_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Remove a member (or leave, if it is your own membership)",
    responses={**_ERRORS, 409: {"description": "Would leave no active owner"}},
)
async def remove_member(membership_id: uuid.UUID, ctx: ReadCtx, session: DbSession) -> Response:
    await service.remove_membership(session, ctx, membership_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post(
    "/{organization_id}/invitation/accept",
    response_model=OrganizationMembershipView,
    summary="Accept your pending invitation to this organization",
    responses=_ERRORS,
)
async def accept_invitation(
    organization_id: uuid.UUID, auth: CurrentAuthDep, session: DbSession
) -> OrganizationMembershipView:
    return await service.accept_invitation(session, auth, organization_id)


@router.get(
    "/{organization_id}/audit-events",
    response_model=Page[AuditEventRead],
    summary="Audit trail of this organization (newest first)",
    responses=_ERRORS,
)
async def list_audit_events(
    ctx: AuditCtx, session: DbSession, paging: Annotated[PageParams, Depends(page_params)]
) -> Page[AuditEventRead]:
    events, total = await audit.list_events(
        session, ctx.organization_id, limit=paging.page_size, offset=paging.offset
    )
    return Page(
        items=[AuditEventRead.model_validate(e) for e in events],
        total=total,
        page=paging.page,
        page_size=paging.page_size,
    )
