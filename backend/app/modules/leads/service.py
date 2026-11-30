"""Lead business rules, including transactional conversion."""

import uuid
from collections.abc import Sequence
from datetime import UTC, datetime

from sqlalchemy import func, or_, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import ConflictError, NotFoundError
from app.db.repository import OrganizationRepository, apply_sort
from app.modules.activities.links import unlink_activities
from app.modules.activities.models import Activity
from app.modules.audit.service import AuditEventType, record_event
from app.modules.companies.models import Company
from app.modules.companies.schemas import CompanyCreate
from app.modules.companies.service import add_company, require_company_in_org
from app.modules.contacts.models import Contact, ContactLifecycleStage
from app.modules.contacts.schemas import ContactCreate
from app.modules.contacts.service import (
    ContactRepository,
    add_contact,
    duplicate_contact,
    require_contact_in_org,
)
from app.modules.engagement.service import refresh_companies
from app.modules.intelligence.invalidation import PriorityInvalidation
from app.modules.leads.models import Lead, LeadRating, LeadSource, LeadStatus
from app.modules.leads.schemas import LeadConvertRequest, LeadCreate, LeadSort, LeadUpdate
from app.modules.organizations.dependencies import OrganizationContext
from app.modules.organizations.permissions import Permission
from app.modules.organizations.service import check_record_owner, is_active_member
from app.modules.signals.detection import detect_company_signals
from app.schemas.common import PageParams, like_pattern

RESOURCE = "lead"


class LeadRepository(OrganizationRepository[Lead]):
    model = Lead


async def _check_links(
    session: AsyncSession,
    organization_id: uuid.UUID,
    company_id: uuid.UUID | None,
    contact_id: uuid.UUID | None,
) -> None:
    if company_id is not None:
        await require_company_in_org(session, organization_id, company_id)
    if contact_id is not None:
        await require_contact_in_org(session, organization_id, contact_id)


def _require_edit(ctx: OrganizationContext, lead: Lead) -> None:
    ctx.require_record_access(
        any_permission=Permission.LEADS_UPDATE_ANY,
        own_permission=Permission.LEADS_UPDATE_OWN,
        owner_user_id=lead.owner_user_id,
        created_by_user_id=lead.created_by_user_id,
    )


async def create_lead(session: AsyncSession, ctx: OrganizationContext, data: LeadCreate) -> Lead:
    await _check_links(session, ctx.organization_id, data.company_id, data.contact_id)
    owner = data.owner_user_id if "owner_user_id" in data.model_fields_set else ctx.user_id
    await check_record_owner(session, ctx, owner)
    values = data.model_dump(exclude={"owner_user_id"})
    lead = LeadRepository(session, ctx.organization_id).add(
        Lead(**values, owner_user_id=owner, created_by_user_id=ctx.user_id)
    )
    await session.flush()
    record_event(
        session,
        AuditEventType.LEAD_CREATED,
        actor_user_id=ctx.user_id,
        organization_id=ctx.organization_id,
        resource_type=RESOURCE,
        resource_id=lead.id,
        metadata={"source": lead.source},
    )
    await session.commit()
    return lead


async def get_lead(session: AsyncSession, ctx: OrganizationContext, lead_id: uuid.UUID) -> Lead:
    lead = await LeadRepository(session, ctx.organization_id).get(lead_id)
    if lead is None:
        raise NotFoundError("Lead not found.")
    return lead


async def list_leads(
    session: AsyncSession,
    ctx: OrganizationContext,
    paging: PageParams,
    *,
    q: str | None,
    status: LeadStatus | None,
    source: LeadSource | None,
    rating: LeadRating | None,
    owner_user_id: uuid.UUID | None,
    company_id: uuid.UUID | None,
    sort: LeadSort,
) -> tuple[Sequence[Lead], int]:
    repo = LeadRepository(session, ctx.organization_id)
    query = repo.scoped()
    if q:
        pattern = like_pattern(q.strip())
        full_name = func.concat(Lead.first_name, " ", Lead.last_name)
        query = query.where(
            or_(
                full_name.ilike(pattern, escape="\\"),
                Lead.email.ilike(pattern, escape="\\"),
                Lead.company_name.ilike(pattern, escape="\\"),
            )
        )
    if status is not None:
        query = query.where(Lead.status == status.value)
    if source is not None:
        query = query.where(Lead.source == source.value)
    if rating is not None:
        query = query.where(Lead.rating == rating.value)
    if owner_user_id is not None:
        query = query.where(Lead.owner_user_id == owner_user_id)
    if company_id is not None:
        query = query.where(Lead.company_id == company_id)
    query = apply_sort(
        query,
        sort,
        {"created_at": Lead.created_at, "updated_at": Lead.updated_at, "last_name": Lead.last_name},
        Lead.id,
    )
    return await repo.paginate(query, paging)


async def update_lead(
    session: AsyncSession, ctx: OrganizationContext, lead_id: uuid.UUID, data: LeadUpdate
) -> Lead:
    lead = await LeadRepository(session, ctx.organization_id).get(lead_id, lock=True)
    if lead is None:
        raise NotFoundError("Lead not found.")
    _require_edit(ctx, lead)
    changes = data.model_dump(exclude_unset=True)
    if lead.status == LeadStatus.CONVERTED and "status" in changes:
        raise ConflictError(
            "A converted lead's status cannot be changed.", code="lead_already_converted"
        )
    await _check_links(
        session,
        ctx.organization_id,
        changes.get("company_id") if changes.get("company_id") != lead.company_id else None,
        changes.get("contact_id") if changes.get("contact_id") != lead.contact_id else None,
    )
    if "owner_user_id" in changes and changes["owner_user_id"] != lead.owner_user_id:
        await check_record_owner(session, ctx, changes["owner_user_id"])
    changed = [key for key, value in changes.items() if getattr(lead, key) != value]
    for key in changed:
        setattr(lead, key, changes[key])
    if changed:
        await session.flush()
        record_event(
            session,
            AuditEventType.LEAD_UPDATED,
            actor_user_id=ctx.user_id,
            organization_id=ctx.organization_id,
            resource_type=RESOURCE,
            resource_id=lead.id,
            metadata={"changed_fields": sorted(changed)},
        )
    await session.commit()
    return lead


async def delete_lead(session: AsyncSession, ctx: OrganizationContext, lead_id: uuid.UUID) -> None:
    lead = await LeadRepository(session, ctx.organization_id).get(lead_id, lock=True)
    if lead is None:
        raise NotFoundError("Lead not found.")
    # Activities stay (history); they just lose the lead link.
    activities = await unlink_activities(session, ctx.organization_id, "lead_id", lead.id)
    record_event(
        session,
        AuditEventType.LEAD_DELETED,
        actor_user_id=ctx.user_id,
        organization_id=ctx.organization_id,
        resource_type=RESOURCE,
        resource_id=lead.id,
        metadata={"status": lead.status, "activities_unlinked": activities},
    )
    await session.delete(lead)
    await session.commit()


async def convert_lead(
    session: AsyncSession, ctx: OrganizationContext, lead_id: uuid.UUID, data: LeadConvertRequest
) -> tuple[Lead, Contact, Company | None, bool, bool]:
    """Convert a lead into a contact (+ optional company) in ONE transaction.

    Nothing is committed until every step succeeded; any error rolls back the
    company/contact created so far. The lead itself is kept (status
    ``converted``) so the history of where the customer came from survives.
    """
    lead = await LeadRepository(session, ctx.organization_id).get(lead_id, lock=True)
    if lead is None:
        raise NotFoundError("Lead not found.")
    _require_edit(ctx, lead)
    if lead.status == LeadStatus.CONVERTED:
        raise ConflictError("This lead has already been converted.", code="lead_already_converted")
    if lead.status == LeadStatus.DISQUALIFIED:
        raise ConflictError(
            "A disqualified lead cannot be converted. Change its status first.",
            code="lead_disqualified",
        )

    # 1. Company: explicit existing one, a new one, or the lead's current one.
    company: Company | None = None
    created_company = False
    if data.company_id is not None:
        company = await require_company_in_org(session, ctx.organization_id, data.company_id)
    elif data.create_company is not None:
        ctx.require(Permission.COMPANIES_CREATE)
        company = await add_company(
            session,
            ctx,
            CompanyCreate(
                name=data.create_company.name,
                domain=data.create_company.domain,
                website=data.create_company.website,
            ),
        )
        created_company = True
    elif lead.company_id is not None:
        company = await require_company_in_org(session, ctx.organization_id, lead.company_id)

    # 2. Contact: explicit existing one, or a new one built from the lead.
    created_contact = False
    if data.contact_id is not None:
        contact = await require_contact_in_org(session, ctx.organization_id, data.contact_id)
    else:
        if lead.email:
            existing = await ContactRepository(session, ctx.organization_id).find_by_email(
                lead.email
            )
            if existing is not None:
                # Never merge silently: tell the caller which contact matched.
                raise duplicate_contact(existing.id)
        contact_data = ContactCreate(
            first_name=lead.first_name,
            last_name=lead.last_name,
            email=lead.email,
            phone=lead.phone,
            job_title=lead.job_title,
            company_id=company.id if company else None,
            lifecycle_stage=ContactLifecycleStage.PROSPECT,
        )
        if lead.owner_user_id is not None and await _is_active_owner(session, ctx, lead):
            contact_data.owner_user_id = lead.owner_user_id
        contact = await add_contact(session, ctx, contact_data)
        created_contact = True

    # 3. Mark the lead converted and link it.
    lead.status = LeadStatus.CONVERTED.value
    lead.converted_at = datetime.now(UTC)
    lead.converted_by_user_id = ctx.user_id
    lead.contact_id = contact.id
    lead.company_id = company.id if company else lead.company_id
    await session.flush()
    # 4. The lead's activities follow the person: fill the new contact (and
    #    company) where those links are EMPTY; never overwrite an existing one.
    #    Same transaction: a failed conversion leaves no partial update.
    carried = await _carry_activities(session, ctx.organization_id, lead)
    if carried and lead.company_id is not None:
        # Those activities now count for the company's engagement.
        await refresh_companies(session, ctx.organization_id, [lead.company_id])
        await detect_company_signals(
            session, ctx.organization_id, [lead.company_id], actor_user_id=ctx.user_id
        )
    record_event(
        session,
        AuditEventType.LEAD_CONVERTED,
        actor_user_id=ctx.user_id,
        organization_id=ctx.organization_id,
        resource_type=RESOURCE,
        resource_id=lead.id,
        metadata={
            "contact_id": str(contact.id),
            "company_id": str(company.id) if company else None,
            "created_contact": created_contact,
            "created_company": created_company,
            "activities_linked": carried,
        },
    )
    if lead.company_id is not None and (created_company or carried):
        # Stored priorities (Sprint 4E-3b.3): a new company (pending row) or
        # one that gained activities; the last step before the commit.
        await PriorityInvalidation(ctx.organization_id).companies(lead.company_id).apply(session)
    await session.commit()
    return lead, contact, company, created_contact, created_company


async def _carry_activities(session: AsyncSession, organization_id: uuid.UUID, lead: Lead) -> int:
    """Fill the converted contact / company on the lead's activities where
    those links are EMPTY (COALESCE keeps any existing link). One statement,
    so the returned count is exactly the number of activities changed."""
    targets = [
        getattr(Activity, column).is_(None)
        for column, value in (("contact_id", lead.contact_id), ("company_id", lead.company_id))
        if value is not None
    ]
    if not targets:
        return 0
    result = await session.execute(
        update(Activity)
        .where(
            Activity.organization_id == organization_id,
            Activity.lead_id == lead.id,
            or_(*targets),
        )
        .values(
            contact_id=func.coalesce(Activity.contact_id, lead.contact_id),
            company_id=func.coalesce(Activity.company_id, lead.company_id),
        )
    )
    return int(result.rowcount)  # type: ignore[attr-defined]


async def _is_active_owner(session: AsyncSession, ctx: OrganizationContext, lead: Lead) -> bool:
    """Carry the lead's owner over to the contact only if that is allowed."""
    if lead.owner_user_id is None:
        return False
    if lead.owner_user_id != ctx.user_id and not ctx.can(Permission.RECORDS_ASSIGN):
        return False
    return await is_active_member(session, ctx.organization_id, lead.owner_user_id)
