"""Company business rules. Every query goes through ``CompanyRepository``,
which is bound to the caller's organization."""

import uuid
from collections.abc import Sequence
from datetime import UTC, datetime

from sqlalchemy import func, or_, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import ConflictError, InvalidReferenceError, NotFoundError
from app.db.repository import OrganizationRepository, apply_sort, violated_constraint
from app.modules.activities.links import unlink_activities
from app.modules.audit.service import AuditEventType, record_event
from app.modules.companies.models import Company, CompanyLifecycleStage
from app.modules.companies.schemas import CompanyCreate, CompanySort, CompanyUpdate
from app.modules.contacts.models import Contact
from app.modules.intelligence import listing
from app.modules.intelligence.invalidation import (
    COMPANY_INPUT_FIELDS,
    PriorityInvalidation,
    touches,
)
from app.modules.leads.models import Lead
from app.modules.opportunities.models import Opportunity
from app.modules.organizations.dependencies import OrganizationContext
from app.modules.organizations.service import check_record_owner
from app.schemas.common import PageParams, like_pattern, normalize_domain

RESOURCE = "company"
_DOMAIN_UNIQUE = "uq_companies_organization_id_domain"


class CompanyRepository(OrganizationRepository[Company]):
    model = Company

    async def find_by_domain(self, domain: str) -> Company | None:
        found: Company | None = await self.session.scalar(
            self.scoped().where(Company.domain == domain)
        )
        return found


def _duplicate_domain(existing_id: uuid.UUID | None) -> ConflictError:
    details = {"existing_company_id": str(existing_id)} if existing_id else None
    return ConflictError(
        "A company with this domain already exists in your organization.",
        code="duplicate_company_domain",
        details=details,
    )


async def _flush(session: AsyncSession) -> None:
    try:
        await session.flush()
    except IntegrityError as exc:  # lost a race against a concurrent insert
        if violated_constraint(exc) == _DOMAIN_UNIQUE:
            raise _duplicate_domain(None) from exc
        raise


async def get_company(
    ctx: OrganizationContext, session: AsyncSession, company_id: uuid.UUID
) -> Company:
    company = await CompanyRepository(session, ctx.organization_id).get(company_id)
    if company is None:
        raise NotFoundError("Company not found.")
    return company


async def require_company_in_org(
    session: AsyncSession, organization_id: uuid.UUID, company_id: uuid.UUID
) -> Company:
    """For other modules: a company id sent in a request body must be ours."""
    company = await CompanyRepository(session, organization_id).get(company_id)
    if company is None:
        raise InvalidReferenceError(
            "Company not found in this organization.", details={"field": "company_id"}
        )
    return company


async def add_company(
    session: AsyncSession, ctx: OrganizationContext, data: CompanyCreate
) -> Company:
    """Create without committing (used by create_company and lead conversion)."""
    repo = CompanyRepository(session, ctx.organization_id)
    # No default owner: companies created before Sprint 4 had none, and an
    # account owner is a deliberate choice (assigning others needs permission).
    await check_record_owner(session, ctx, data.owner_user_id)
    values = data.model_dump()
    if values["domain"] is None and values["website"]:
        values["domain"] = normalize_domain(values["website"])  # derive acme.com from the website
    if values["domain"] is not None:
        existing = await repo.find_by_domain(values["domain"])
        if existing is not None:
            raise _duplicate_domain(existing.id)
    company = repo.add(Company(**values, created_by_user_id=ctx.user_id))
    await _flush(session)
    record_event(
        session,
        AuditEventType.COMPANY_CREATED,
        actor_user_id=ctx.user_id,
        organization_id=ctx.organization_id,
        resource_type=RESOURCE,
        resource_id=company.id,
    )
    return company


async def create_company(
    session: AsyncSession, ctx: OrganizationContext, data: CompanyCreate
) -> Company:
    company = await add_company(session, ctx, data)
    # Stored priority (Sprint 4E-3b.3): a pending row, computed by the worker.
    await PriorityInvalidation(ctx.organization_id).companies(company.id).apply(session)
    await session.commit()
    return company


async def list_companies(
    session: AsyncSession,
    ctx: OrganizationContext,
    paging: PageParams,
    *,
    q: str | None,
    industry: str | None,
    country: str | None,
    lifecycle_stage: CompanyLifecycleStage | None,
    owner_user_id: uuid.UUID | None = None,
    sort: CompanySort,
) -> tuple[Sequence[Company], int]:
    repo = CompanyRepository(session, ctx.organization_id)
    query = repo.scoped()
    if q:
        pattern = like_pattern(q.strip())
        query = query.where(
            or_(
                Company.name.ilike(pattern, escape="\\"), Company.domain.ilike(pattern, escape="\\")
            )
        )
    if industry:
        query = query.where(func.lower(Company.industry) == industry.strip().lower())
    if country:
        query = query.where(Company.country == country.strip().upper())
    if lifecycle_stage is not None:
        query = query.where(Company.lifecycle_stage == lifecycle_stage.value)
    if owner_user_id is not None:
        query = query.where(Company.owner_user_id == owner_user_id)
    if sort in listing.PRIORITY_SORTS:
        listing.require_priority_sort(ctx)  # 403 without companies + opportunities + signals
        query = listing.order_companies(query, sort, datetime.now(UTC))
    else:
        query = apply_sort(
            query,
            sort,
            {
                "name": Company.name,
                "created_at": Company.created_at,
                "updated_at": Company.updated_at,
            },
            Company.id,
        )
    return await repo.paginate(query, paging)


async def update_company(
    session: AsyncSession, ctx: OrganizationContext, company_id: uuid.UUID, data: CompanyUpdate
) -> Company:
    repo = CompanyRepository(session, ctx.organization_id)
    company = await repo.get(company_id, lock=True)
    if company is None:
        raise NotFoundError("Company not found.")
    changes = data.model_dump(exclude_unset=True)
    new_domain = changes.get("domain")
    if new_domain is not None and new_domain != company.domain:
        existing = await repo.find_by_domain(new_domain)
        if existing is not None and existing.id != company.id:
            raise _duplicate_domain(existing.id)
    if "owner_user_id" in changes and changes["owner_user_id"] != company.owner_user_id:
        await check_record_owner(session, ctx, changes["owner_user_id"])
    changed = [key for key, value in changes.items() if getattr(company, key) != value]
    for key in changed:
        setattr(company, key, changes[key])
    if changed:
        await _flush(session)
        record_event(
            session,
            AuditEventType.COMPANY_UPDATED,
            actor_user_id=ctx.user_id,
            organization_id=ctx.organization_id,
            resource_type=RESOURCE,
            resource_id=company.id,
            metadata={"changed_fields": sorted(changed)},
        )
        if touches(changed, COMPANY_INPUT_FIELDS):
            await PriorityInvalidation(ctx.organization_id).companies(company.id).apply(session)
    await session.commit()
    return company


async def delete_company(
    session: AsyncSession, ctx: OrganizationContext, company_id: uuid.UUID
) -> None:
    repo = CompanyRepository(session, ctx.organization_id)
    company = await repo.get(company_id, lock=True)
    if company is None:
        raise NotFoundError("Company not found.")
    # Contacts, leads and opportunities stay; they are just no longer linked
    # to the company.
    unlinked = {}
    linked_models: tuple[tuple[type[Contact] | type[Lead] | type[Opportunity], str], ...] = (
        (Contact, "contacts_unlinked"),
        (Lead, "leads_unlinked"),
        (Opportunity, "opportunities_unlinked"),
    )
    released: list[uuid.UUID] = []
    for model, label in linked_models:
        ids = list(
            await session.scalars(
                update(model)
                .where(model.organization_id == ctx.organization_id, model.company_id == company.id)
                .values(company_id=None)
                .returning(model.id)
            )
        )
        unlinked[label] = len(ids)
        if model is Opportunity:
            released = ids
    unlinked["activities_unlinked"] = await unlink_activities(
        session, ctx.organization_id, "company_id", company.id
    )
    # Stored priorities (Sprint 4E-3b.3), BEFORE the deletion: the company's row
    # is locked (it is then removed by the cascade) and its former group rows
    # become dirty ORPHAN rows (no longer attached, so the cascade keeps them).
    await (
        PriorityInvalidation(ctx.organization_id)
        .companies(company.id)
        .opportunities(*released)
        .mark(session)
    )
    record_event(
        session,
        AuditEventType.COMPANY_DELETED,
        actor_user_id=ctx.user_id,
        organization_id=ctx.organization_id,
        resource_type=RESOURCE,
        resource_id=company.id,
        metadata={"name": company.name, **unlinked},
    )
    await session.delete(company)
    await session.commit()
