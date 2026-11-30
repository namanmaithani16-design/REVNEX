"""Organization and membership business rules.

Ownership rules (enforced here, tested in tests/integration):

* Nobody can change their *own* role or status (no self-escalation).
* Only Owners can grant the Owner role or change/remove another Owner.
* Admins can manage Admin, Manager and Member memberships.
* An organization always keeps at least one active Owner.
* Invitations can only be accepted by the invited user.
"""

import re
import secrets
import uuid
from collections.abc import Sequence
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import func, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import (
    ConflictError,
    InvalidReferenceError,
    NotFoundError,
    PermissionDeniedError,
)
from app.db.repository import violated_constraint
from app.db.tenancy import set_current_organization, set_current_user
from app.modules.activities.models import Activity
from app.modules.audit.service import AuditEventType, record_event
from app.modules.companies.models import Company
from app.modules.contacts.models import Contact
from app.modules.identity.dependencies import CurrentAuth
from app.modules.identity.models import User
from app.modules.intelligence.invalidation import PriorityInvalidation
from app.modules.leads.models import Lead
from app.modules.opportunities.models import Opportunity
from app.modules.organizations.dependencies import OrganizationContext
from app.modules.organizations.models import (
    MembershipStatus,
    Organization,
    OrganizationMembership,
    OrganizationRole,
)
from app.modules.organizations.permissions import Permission, permissions_for
from app.modules.organizations.schemas import (
    MemberInvite,
    MemberRead,
    MembershipUpdate,
    OrganizationCreate,
    OrganizationMembershipView,
    OrganizationRead,
    OrganizationUpdate,
)

RESOURCE = "organization"
MEMBERSHIP_RESOURCE = "membership"


# --- Views -------------------------------------------------------------------


def membership_view(
    organization: Organization, membership: OrganizationMembership
) -> OrganizationMembershipView:
    return OrganizationMembershipView(
        organization=OrganizationRead.model_validate(organization),
        membership_id=membership.id,
        role=OrganizationRole(membership.role),
        status=MembershipStatus(membership.status),
        permissions=sorted(p.value for p in permissions_for(membership.role)),
    )


def member_view(membership: OrganizationMembership, user: User) -> MemberRead:
    return MemberRead(
        membership_id=membership.id,
        user_id=user.id,
        email=user.email,
        first_name=user.first_name,
        last_name=user.last_name,
        role=OrganizationRole(membership.role),
        status=MembershipStatus(membership.status),
        joined_at=membership.joined_at,
        created_at=membership.created_at,
    )


# --- Organizations -----------------------------------------------------------


def slugify(name: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")[:50].strip("-")
    return slug or "org"


_SLUG_CONSTRAINT = "uq_organizations_slug"


async def _insert_with_unique_slug(
    session: AsyncSession, organization_id: uuid.UUID, data: OrganizationCreate
) -> Organization:
    """Insert the organization, retrying generated slugs that are taken.

    Slugs are unique across ALL organizations, but Row-Level Security hides
    other organizations, so "is it taken?" cannot be answered with a SELECT.
    The unique constraint answers it instead: each attempt runs in a
    SAVEPOINT, so a collision only undoes that attempt.
    """
    values = data.model_dump(exclude={"slug"})
    base = slugify(data.name)
    candidate = data.slug or base
    for _ in range(10):
        organization = Organization(id=organization_id, slug=candidate, **values)
        try:
            async with session.begin_nested():
                session.add(organization)
                await session.flush()
        except IntegrityError as exc:
            if violated_constraint(exc) != _SLUG_CONSTRAINT:
                raise
            if data.slug is not None:
                raise ConflictError(
                    "This organization URL slug is already taken.", code="slug_taken"
                ) from None
            candidate = f"{base}-{secrets.token_hex(3)}"
            continue
        return organization
    raise ConflictError("Could not generate a unique slug; please choose one.", code="slug_taken")


async def create_organization(
    session: AsyncSession, creator: User, data: OrganizationCreate
) -> tuple[Organization, OrganizationMembership]:
    """Create an organization with ``creator`` as its first Owner (not committed)."""
    # The creator becomes its owner in this transaction, so the new
    # organization is the tenant context for the rest of it (Row-Level
    # Security only accepts rows of the current organization).
    organization_id = uuid.uuid4()
    await set_current_user(session, creator.id)
    await set_current_organization(session, organization_id)
    organization = await _insert_with_unique_slug(session, organization_id, data)
    membership = OrganizationMembership(
        organization_id=organization.id,
        user_id=creator.id,
        role=OrganizationRole.OWNER.value,
        status=MembershipStatus.ACTIVE.value,
        joined_at=datetime.now(UTC),
    )
    session.add(membership)
    await session.flush()
    record_event(
        session,
        AuditEventType.ORGANIZATION_CREATED,
        actor_user_id=creator.id,
        organization_id=organization.id,
        resource_type=RESOURCE,
        resource_id=organization.id,
        metadata={"slug": organization.slug},
    )
    return organization, membership


async def list_user_organizations(
    session: AsyncSession, user_id: uuid.UUID
) -> Sequence[tuple[Organization, OrganizationMembership]]:
    rows = await session.execute(
        select(Organization, OrganizationMembership)
        .join(OrganizationMembership, OrganizationMembership.organization_id == Organization.id)
        .where(OrganizationMembership.user_id == user_id, Organization.is_active.is_(True))
        .order_by(Organization.name, Organization.id)
    )
    return [(org, membership) for org, membership in rows]


async def update_organization(
    session: AsyncSession, ctx: OrganizationContext, data: OrganizationUpdate
) -> Organization:
    changes = data.model_dump(exclude_unset=True)
    organization = ctx.organization
    changed = [key for key, value in changes.items() if getattr(organization, key) != value]
    for key in changed:
        setattr(organization, key, changes[key])
    if changed:
        record_event(
            session,
            AuditEventType.ORGANIZATION_UPDATED,
            actor_user_id=ctx.user_id,
            organization_id=organization.id,
            resource_type=RESOURCE,
            resource_id=organization.id,
            metadata={"changed_fields": sorted(changed)},
        )
    await session.commit()
    return organization


# --- Members -----------------------------------------------------------------


async def list_members(session: AsyncSession, organization_id: uuid.UUID) -> list[MemberRead]:
    rows = await session.execute(
        select(OrganizationMembership, User)
        .join(User, User.id == OrganizationMembership.user_id)
        .where(OrganizationMembership.organization_id == organization_id)
        .order_by(User.first_name, User.last_name, User.id)
    )
    return [member_view(membership, user) for membership, user in rows]


async def _get_member(
    session: AsyncSession, organization_id: uuid.UUID, membership_id: uuid.UUID, *, lock: bool
) -> tuple[OrganizationMembership, User]:
    query = (
        select(OrganizationMembership, User)
        .join(User, User.id == OrganizationMembership.user_id)
        .where(
            OrganizationMembership.id == membership_id,
            # Tenant scoping: a membership id from another organization is "not found".
            OrganizationMembership.organization_id == organization_id,
        )
    )
    if lock:
        query = query.with_for_update(of=OrganizationMembership)
    row = (await session.execute(query)).first()
    if row is None:
        raise NotFoundError("Member not found.")
    return row[0], row[1]


async def _active_owner_count(session: AsyncSession, organization_id: uuid.UUID) -> int:
    # FOR UPDATE locks the owner rows, so two concurrent demotions cannot both
    # see "2 owners" and leave the organization with none.
    owner_ids = await session.scalars(
        select(OrganizationMembership.id)
        .where(
            OrganizationMembership.organization_id == organization_id,
            OrganizationMembership.role == OrganizationRole.OWNER.value,
            OrganizationMembership.status == MembershipStatus.ACTIVE.value,
        )
        .with_for_update()
    )
    return len(list(owner_ids))


async def _ensure_not_last_owner(session: AsyncSession, membership: OrganizationMembership) -> None:
    if (
        membership.role == OrganizationRole.OWNER.value
        and membership.status == MembershipStatus.ACTIVE.value
        and await _active_owner_count(session, membership.organization_id) <= 1
    ):
        raise ConflictError(
            "An organization must keep at least one active owner. "
            "Make another member an owner first.",
            code="last_owner",
        )


def _require_can_manage(
    ctx: OrganizationContext,
    target: OrganizationMembership,
    new_role: OrganizationRole | None = None,
) -> None:
    ctx.require(Permission.MEMBERS_MANAGE)
    touches_owner = (
        target.role == OrganizationRole.OWNER.value or new_role is OrganizationRole.OWNER
    )
    if touches_owner and not ctx.can(Permission.MEMBERS_MANAGE_OWNERS):
        raise PermissionDeniedError(
            "Only an owner can grant, change or remove the owner role.",
            details={"required_permission": Permission.MEMBERS_MANAGE_OWNERS.value},
        )


async def invite_member(
    session: AsyncSession, ctx: OrganizationContext, data: MemberInvite
) -> MemberRead:
    ctx.require(Permission.MEMBERS_MANAGE)
    if data.role is OrganizationRole.OWNER and not ctx.can(Permission.MEMBERS_MANAGE_OWNERS):
        raise PermissionDeniedError("Only an owner can invite another owner.")
    user = await session.scalar(select(User).where(User.email == data.email))
    if user is None:
        # Email invitations for people without an account need an email
        # provider, which is not connected yet.
        raise NotFoundError(
            "No REVNEX account uses this email. Ask the person to register first, "
            "then invite them again.",
            code="user_not_registered",
        )
    existing = await session.scalar(
        select(OrganizationMembership).where(
            OrganizationMembership.organization_id == ctx.organization_id,
            OrganizationMembership.user_id == user.id,
        )
    )
    if existing is not None:
        raise ConflictError(
            "This person already has a membership in this organization.",
            code="already_member",
            details={"membership_id": str(existing.id), "status": existing.status},
        )
    membership = OrganizationMembership(
        organization_id=ctx.organization_id,
        user_id=user.id,
        role=data.role.value,
        status=MembershipStatus.INVITED.value,
        invited_by_user_id=ctx.user_id,
    )
    session.add(membership)
    await session.flush()
    record_event(
        session,
        AuditEventType.MEMBER_INVITED,
        actor_user_id=ctx.user_id,
        organization_id=ctx.organization_id,
        resource_type=MEMBERSHIP_RESOURCE,
        resource_id=membership.id,
        metadata={"invited_user_id": str(user.id), "role": data.role.value},
    )
    await session.commit()
    return member_view(membership, user)


async def accept_invitation(
    session: AsyncSession, auth: CurrentAuth, organization_id: uuid.UUID
) -> OrganizationMembershipView:
    query = (
        select(Organization, OrganizationMembership)
        .join(OrganizationMembership, OrganizationMembership.organization_id == Organization.id)
        .where(
            Organization.id == organization_id,
            Organization.is_active.is_(True),
            OrganizationMembership.user_id == auth.user.id,
            OrganizationMembership.status == MembershipStatus.INVITED.value,
        )
    )
    # Row-Level Security lets the user see their own invitation without an
    # organization context. Only once it is confirmed to exist does the
    # organization become this transaction's tenant (needed to update it).
    if (await session.execute(query)).first() is None:
        raise NotFoundError("Invitation not found.")
    await set_current_organization(session, organization_id)
    row = (await session.execute(query.with_for_update(of=OrganizationMembership))).first()
    if row is None:
        raise NotFoundError("Invitation not found.")
    organization, membership = row
    membership.status = MembershipStatus.ACTIVE.value
    membership.joined_at = datetime.now(UTC)
    record_event(
        session,
        AuditEventType.MEMBER_JOINED,
        actor_user_id=auth.user.id,
        organization_id=organization.id,
        resource_type=MEMBERSHIP_RESOURCE,
        resource_id=membership.id,
        metadata={"role": membership.role},
    )
    await session.commit()
    return membership_view(organization, membership)


async def update_membership(
    session: AsyncSession,
    ctx: OrganizationContext,
    membership_id: uuid.UUID,
    data: MembershipUpdate,
) -> MemberRead:
    membership, user = await _get_member(session, ctx.organization_id, membership_id, lock=True)
    if membership.user_id == ctx.user_id:
        raise PermissionDeniedError(
            "You cannot change your own role or status.", code="self_modification"
        )
    _require_can_manage(ctx, membership, data.role)
    if data.status is MembershipStatus.ACTIVE and membership.status == MembershipStatus.INVITED:
        raise ConflictError(
            "Only the invited person can accept an invitation.", code="invitation_pending"
        )

    losing_owner = membership.role == OrganizationRole.OWNER.value and (
        (data.role is not None and data.role is not OrganizationRole.OWNER)
        or data.status is MembershipStatus.SUSPENDED
    )
    if losing_owner:
        await _ensure_not_last_owner(session, membership)

    changes: dict[str, Any] = {}
    if data.role is not None and data.role.value != membership.role:
        changes["role"] = {"from": membership.role, "to": data.role.value}
        membership.role = data.role.value
    if data.status is not None and data.status.value != membership.status:
        changes["status"] = {"from": membership.status, "to": data.status.value}
        membership.status = data.status.value

    if changes:
        event = (
            AuditEventType.MEMBER_ROLE_CHANGED
            if "role" in changes
            else AuditEventType.MEMBERSHIP_UPDATED
        )
        record_event(
            session,
            event,
            actor_user_id=ctx.user_id,
            organization_id=ctx.organization_id,
            resource_type=MEMBERSHIP_RESOURCE,
            resource_id=membership.id,
            metadata={"user_id": str(membership.user_id), **changes},
        )
    await session.commit()
    return member_view(membership, user)


async def remove_membership(
    session: AsyncSession, ctx: OrganizationContext, membership_id: uuid.UUID
) -> None:
    membership, _ = await _get_member(session, ctx.organization_id, membership_id, lock=True)
    leaving = membership.user_id == ctx.user_id
    if not leaving:
        _require_can_manage(ctx, membership)
    await _ensure_not_last_owner(session, membership)

    # Records owned by the departing member become unassigned. (The composite
    # foreign key requires owners to be members, so this must happen first.)
    owned_models: tuple[
        type[Company] | type[Contact] | type[Lead] | type[Opportunity] | type[Activity], ...
    ] = (
        Company,
        Contact,
        Lead,
        Opportunity,
        Activity,
    )
    # Stored priorities (Sprint 4E-3b.3): the owner is a company / opportunity
    # priority input, so the unassigned ones are marked (after every update).
    invalidation = PriorityInvalidation(ctx.organization_id)
    for model in owned_models:
        ids = list(
            await session.scalars(
                update(model)
                .where(
                    model.organization_id == ctx.organization_id,
                    model.owner_user_id == membership.user_id,
                )
                .values(owner_user_id=None)
                .returning(model.id)
            )
        )
        if model is Company:
            invalidation.companies(*ids)
        elif model is Opportunity:
            invalidation.opportunities(*ids)
    if invalidation.pending:
        await invalidation.apply(session)
    record_event(
        session,
        AuditEventType.MEMBER_REMOVED,
        actor_user_id=ctx.user_id,
        organization_id=ctx.organization_id,
        resource_type=MEMBERSHIP_RESOURCE,
        resource_id=membership.id,
        metadata={"user_id": str(membership.user_id), "role": membership.role, "left": leaving},
    )
    await session.delete(membership)
    await session.commit()


async def check_record_owner(
    session: AsyncSession, ctx: OrganizationContext, owner_user_id: uuid.UUID | None
) -> None:
    """A record's owner must be an active member; assigning to others needs permission."""
    if owner_user_id is None:
        return
    if owner_user_id != ctx.user_id:
        ctx.require(Permission.RECORDS_ASSIGN)
    if not await is_active_member(session, ctx.organization_id, owner_user_id):
        raise InvalidReferenceError(
            "The owner must be an active member of this organization.",
            details={"field": "owner_user_id"},
        )


async def is_active_member(
    session: AsyncSession, organization_id: uuid.UUID, user_id: uuid.UUID
) -> bool:
    count = await session.scalar(
        select(func.count())
        .select_from(OrganizationMembership)
        .where(
            OrganizationMembership.organization_id == organization_id,
            OrganizationMembership.user_id == user_id,
            OrganizationMembership.status == MembershipStatus.ACTIVE.value,
        )
    )
    return bool(count)
