"""Contact business rules (organization-scoped through ``ContactRepository``)."""

import uuid
from collections.abc import Sequence

from sqlalchemy import func, or_, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import ConflictError, InvalidReferenceError, NotFoundError
from app.db.repository import OrganizationRepository, apply_sort, violated_constraint
from app.modules.activities.links import unlink_activities
from app.modules.audit.service import AuditEventType, record_event
from app.modules.companies.service import require_company_in_org
from app.modules.contacts.models import Contact, ContactLifecycleStage
from app.modules.contacts.schemas import ContactCreate, ContactSort, ContactUpdate
from app.modules.leads.models import Lead
from app.modules.opportunities.models import Opportunity
from app.modules.organizations.dependencies import OrganizationContext
from app.modules.organizations.permissions import Permission
from app.modules.organizations.service import check_record_owner
from app.schemas.common import PageParams, like_pattern

RESOURCE = "contact"
_EMAIL_UNIQUE = "uq_contacts_organization_id_email"


class ContactRepository(OrganizationRepository[Contact]):
    model = Contact

    async def find_by_email(self, email: str) -> Contact | None:
        found: Contact | None = await self.session.scalar(
            self.scoped().where(Contact.email == email)
        )
        return found


def duplicate_contact(existing_id: uuid.UUID | None) -> ConflictError:
    return ConflictError(
        "A contact with this email already exists in your organization.",
        code="duplicate_contact_email",
        details={"existing_contact_id": str(existing_id)} if existing_id else None,
    )


async def _flush(session: AsyncSession) -> None:
    try:
        await session.flush()
    except IntegrityError as exc:
        if violated_constraint(exc) == _EMAIL_UNIQUE:
            raise duplicate_contact(None) from exc
        raise


async def require_contact_in_org(
    session: AsyncSession, organization_id: uuid.UUID, contact_id: uuid.UUID
) -> Contact:
    contact = await ContactRepository(session, organization_id).get(contact_id)
    if contact is None:
        raise InvalidReferenceError(
            "Contact not found in this organization.", details={"field": "contact_id"}
        )
    return contact


async def get_contact(
    session: AsyncSession, ctx: OrganizationContext, contact_id: uuid.UUID
) -> Contact:
    contact = await ContactRepository(session, ctx.organization_id).get(contact_id)
    if contact is None:
        raise NotFoundError("Contact not found.")
    return contact


async def add_contact(
    session: AsyncSession, ctx: OrganizationContext, data: ContactCreate
) -> Contact:
    """Validate and add (not committed). Used by create_contact and lead conversion."""
    ctx.require(Permission.CONTACTS_CREATE)
    repo = ContactRepository(session, ctx.organization_id)
    if data.company_id is not None:
        await require_company_in_org(session, ctx.organization_id, data.company_id)
    owner = data.owner_user_id if "owner_user_id" in data.model_fields_set else ctx.user_id
    await check_record_owner(session, ctx, owner)
    if data.email is not None:
        existing = await repo.find_by_email(data.email)
        if existing is not None:
            raise duplicate_contact(existing.id)
    values = data.model_dump(exclude={"owner_user_id"})
    contact = repo.add(Contact(**values, owner_user_id=owner, created_by_user_id=ctx.user_id))
    await _flush(session)
    record_event(
        session,
        AuditEventType.CONTACT_CREATED,
        actor_user_id=ctx.user_id,
        organization_id=ctx.organization_id,
        resource_type=RESOURCE,
        resource_id=contact.id,
    )
    return contact


async def create_contact(
    session: AsyncSession, ctx: OrganizationContext, data: ContactCreate
) -> Contact:
    contact = await add_contact(session, ctx, data)
    await session.commit()
    return contact


async def list_contacts(
    session: AsyncSession,
    ctx: OrganizationContext,
    paging: PageParams,
    *,
    q: str | None,
    company_id: uuid.UUID | None,
    owner_user_id: uuid.UUID | None,
    lifecycle_stage: ContactLifecycleStage | None,
    sort: ContactSort,
) -> tuple[Sequence[Contact], int]:
    repo = ContactRepository(session, ctx.organization_id)
    query = repo.scoped()
    if q:
        pattern = like_pattern(q.strip())
        full_name = func.concat(Contact.first_name, " ", Contact.last_name)
        query = query.where(
            or_(
                full_name.ilike(pattern, escape="\\"),
                Contact.email.ilike(pattern, escape="\\"),
            )
        )
    if company_id is not None:
        query = query.where(Contact.company_id == company_id)
    if owner_user_id is not None:
        query = query.where(Contact.owner_user_id == owner_user_id)
    if lifecycle_stage is not None:
        query = query.where(Contact.lifecycle_stage == lifecycle_stage.value)
    query = apply_sort(
        query,
        sort,
        {
            "last_name": Contact.last_name,
            "created_at": Contact.created_at,
            "updated_at": Contact.updated_at,
        },
        Contact.id,
    )
    return await repo.paginate(query, paging)


async def update_contact(
    session: AsyncSession, ctx: OrganizationContext, contact_id: uuid.UUID, data: ContactUpdate
) -> Contact:
    repo = ContactRepository(session, ctx.organization_id)
    contact = await repo.get(contact_id, lock=True)
    if contact is None:
        raise NotFoundError("Contact not found.")
    ctx.require_record_access(
        any_permission=Permission.CONTACTS_UPDATE_ANY,
        own_permission=Permission.CONTACTS_UPDATE_OWN,
        owner_user_id=contact.owner_user_id,
        created_by_user_id=contact.created_by_user_id,
    )
    changes = data.model_dump(exclude_unset=True)
    if changes.get("company_id") is not None and changes["company_id"] != contact.company_id:
        await require_company_in_org(session, ctx.organization_id, changes["company_id"])
    if "owner_user_id" in changes and changes["owner_user_id"] != contact.owner_user_id:
        await check_record_owner(session, ctx, changes["owner_user_id"])
    if changes.get("email") is not None and changes["email"] != contact.email:
        existing = await repo.find_by_email(changes["email"])
        if existing is not None and existing.id != contact.id:
            raise duplicate_contact(existing.id)
    changed = [key for key, value in changes.items() if getattr(contact, key) != value]
    for key in changed:
        setattr(contact, key, changes[key])
    if changed:
        await _flush(session)
        record_event(
            session,
            AuditEventType.CONTACT_UPDATED,
            actor_user_id=ctx.user_id,
            organization_id=ctx.organization_id,
            resource_type=RESOURCE,
            resource_id=contact.id,
            metadata={"changed_fields": sorted(changed)},
        )
    await session.commit()
    return contact


async def delete_contact(
    session: AsyncSession, ctx: OrganizationContext, contact_id: uuid.UUID
) -> None:
    repo = ContactRepository(session, ctx.organization_id)
    contact = await repo.get(contact_id, lock=True)
    if contact is None:
        raise NotFoundError("Contact not found.")
    result = await session.execute(
        update(Lead)
        .where(Lead.organization_id == ctx.organization_id, Lead.contact_id == contact.id)
        .values(contact_id=None)
    )
    # Opportunities keep existing; they just lose their contact link.
    opportunities = await session.execute(
        update(Opportunity)
        .where(
            Opportunity.organization_id == ctx.organization_id,
            Opportunity.contact_id == contact.id,
        )
        .values(contact_id=None)
    )
    activities = await unlink_activities(session, ctx.organization_id, "contact_id", contact.id)
    record_event(
        session,
        AuditEventType.CONTACT_DELETED,
        actor_user_id=ctx.user_id,
        organization_id=ctx.organization_id,
        resource_type=RESOURCE,
        resource_id=contact.id,
        metadata={
            "leads_unlinked": result.rowcount,  # type: ignore[attr-defined]
            "opportunities_unlinked": opportunities.rowcount,  # type: ignore[attr-defined]
            "activities_unlinked": activities,
        },
    )
    await session.delete(contact)
    await session.commit()
