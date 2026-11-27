"""Tenant context: *which organization* a request acts on, verified server-side.

Organization-selection strategy (documented in docs/api-documentation.md):

* Organization-management endpoints carry the id in the path:
  ``/api/v1/organizations/{organization_id}/...``
* Business endpoints (companies, contacts, leads, dashboard) carry it in the
  ``X-Organization-ID`` request header. The frontend sends the organization
  the user selected in the switcher.

The id from the client is only a *request*. For every call we:

1. authenticate the user (``CurrentAuthDep``),
2. load the membership of THAT user in THAT organization,
3. require the membership to be ``active`` and the organization active,
4. check the permission the endpoint needs (``require_permission``),
5. hand the endpoint an ``OrganizationContext`` whose ``organization_id`` is
   then used to scope every database query.

Non-members get 404 (not 403), so they cannot even learn that an
organization id exists.
"""

import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Annotated

from fastapi import Header
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import AppError, NotFoundError, PermissionDeniedError
from app.db.session import DbSession
from app.db.tenancy import set_current_organization
from app.modules.identity.dependencies import CurrentAuth, CurrentAuthDep
from app.modules.identity.models import User
from app.modules.organizations.models import (
    MembershipStatus,
    Organization,
    OrganizationMembership,
    OrganizationRole,
)
from app.modules.organizations.permissions import Permission, has_permission

ORGANIZATION_HEADER = "X-Organization-ID"


@dataclass(frozen=True, slots=True)
class OrganizationContext:
    user: User
    session_id: uuid.UUID
    organization: Organization
    membership: OrganizationMembership

    @property
    def organization_id(self) -> uuid.UUID:
        return self.organization.id

    @property
    def user_id(self) -> uuid.UUID:
        return self.user.id

    @property
    def role(self) -> OrganizationRole:
        return OrganizationRole(self.membership.role)

    def can(self, permission: Permission) -> bool:
        return has_permission(self.role, permission)

    def require(self, permission: Permission) -> None:
        if not self.can(permission):
            raise PermissionDeniedError(
                "You do not have permission to perform this action.",
                details={"required_permission": permission.value},
            )

    def require_record_access(
        self,
        *,
        any_permission: Permission,
        own_permission: Permission,
        owner_user_id: uuid.UUID | None,
        created_by_user_id: uuid.UUID | None,
    ) -> None:
        """Resource-level check: "any" lets you edit every record, "own" only
        the records you own or created."""
        if self.can(any_permission):
            return
        is_own = self.user_id in (owner_user_id, created_by_user_id)
        if self.can(own_permission) and is_own:
            return
        raise PermissionDeniedError(
            "You can only change records that you own or created.",
            code="not_record_owner",
            details={"required_permission": any_permission.value},
        )


async def load_organization_context(
    session: AsyncSession, auth: CurrentAuth, organization_id: uuid.UUID
) -> OrganizationContext:
    row = (
        await session.execute(
            select(Organization, OrganizationMembership)
            .join(
                OrganizationMembership,
                OrganizationMembership.organization_id == Organization.id,
            )
            .where(
                Organization.id == organization_id,
                OrganizationMembership.user_id == auth.user.id,
            )
        )
    ).first()
    if row is None or not row[0].is_active:
        raise NotFoundError("Organization not found.")
    organization, membership = row
    if membership.status != MembershipStatus.ACTIVE:
        raise PermissionDeniedError(
            "Your membership in this organization is not active.",
            code="membership_inactive",
            details={"status": membership.status},
        )
    # Membership verified: tell PostgreSQL which tenant this request acts on,
    # so Row-Level Security only shows that organization's rows.
    await set_current_organization(session, organization.id)
    return OrganizationContext(
        user=auth.user,
        session_id=auth.session_id,
        organization=organization,
        membership=membership,
    )


def _parse_organization_header(value: str | None) -> uuid.UUID:
    if not value:
        raise AppError(
            f"The {ORGANIZATION_HEADER} header is required.", code="organization_required"
        )
    try:
        return uuid.UUID(value)
    except ValueError as exc:
        raise AppError(
            f"The {ORGANIZATION_HEADER} header must be an organization id (UUID).",
            code="organization_required",
        ) from exc


def require_permission(
    permission: Permission,
) -> Callable[..., Awaitable[OrganizationContext]]:
    """Dependency for business endpoints: organization from ``X-Organization-ID``."""

    async def dependency(
        session: DbSession,
        auth: CurrentAuthDep,
        x_organization_id: Annotated[
            str | None,
            Header(
                alias=ORGANIZATION_HEADER,
                description="The organization this request acts on (UUID).",
            ),
        ] = None,
    ) -> OrganizationContext:
        context = await load_organization_context(
            session, auth, _parse_organization_header(x_organization_id)
        )
        context.require(permission)
        return context

    return dependency


def require_organization_permission(
    permission: Permission,
) -> Callable[..., Awaitable[OrganizationContext]]:
    """Dependency for ``/organizations/{organization_id}/...`` endpoints."""

    async def dependency(
        organization_id: uuid.UUID, session: DbSession, auth: CurrentAuthDep
    ) -> OrganizationContext:
        context = await load_organization_context(session, auth, organization_id)
        context.require(permission)
        return context

    return dependency
