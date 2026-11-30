"""Activity business rules. Every query goes through ``ActivityRepository``,
which is bound to the caller's organization."""

import uuid
from collections.abc import Sequence
from datetime import datetime
from typing import Any

from fastapi import status as http_status
from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import AppError, InvalidReferenceError, NotFoundError
from app.db.repository import OrganizationRepository, apply_sort
from app.modules.activities.links import LINKABLE as LINK_FIELDS
from app.modules.activities.models import Activity, ActivitySource, ActivityType
from app.modules.activities.schemas import (
    ActivityCreate,
    ActivitySort,
    ActivityUpdate,
    check_type_details,
)
from app.modules.audit.service import AuditEventType, record_event
from app.modules.companies.service import require_company_in_org
from app.modules.contacts.service import require_contact_in_org
from app.modules.engagement.service import refresh_companies
from app.modules.intelligence.invalidation import (
    ACTIVITY_INPUT_FIELDS,
    PriorityInvalidation,
    touches,
)
from app.modules.leads.models import Lead
from app.modules.opportunities.models import Opportunity
from app.modules.organizations.dependencies import OrganizationContext
from app.modules.organizations.permissions import Permission
from app.modules.organizations.service import check_record_owner
from app.modules.signals.detection import detect_company_signals
from app.schemas.common import PageParams, like_pattern

RESOURCE = "activity"


class ActivityRepository(OrganizationRepository[Activity]):
    model = Activity


def _invalid(message: str, code: str = "invalid_activity") -> AppError:
    return AppError(message, code=code).with_status(http_status.HTTP_422_UNPROCESSABLE_CONTENT)


async def _require_lead(
    session: AsyncSession, organization_id: uuid.UUID, lead_id: uuid.UUID
) -> Lead:
    lead: Lead | None = await session.scalar(
        select(Lead).where(Lead.organization_id == organization_id, Lead.id == lead_id)
    )
    if lead is None:
        raise InvalidReferenceError(
            "Lead not found in this organization.", details={"field": "lead_id"}
        )
    return lead


async def _require_opportunity(
    session: AsyncSession, organization_id: uuid.UUID, opportunity_id: uuid.UUID
) -> Opportunity:
    opportunity: Opportunity | None = await session.scalar(
        select(Opportunity).where(
            Opportunity.organization_id == organization_id, Opportunity.id == opportunity_id
        )
    )
    if opportunity is None:
        raise InvalidReferenceError(
            "Opportunity not found in this organization.", details={"field": "opportunity_id"}
        )
    return opportunity


async def resolve_links(
    session: AsyncSession,
    organization_id: uuid.UUID,
    links: dict[str, uuid.UUID | None],
    *,
    company_explicit: bool,
) -> dict[str, uuid.UUID | None]:
    """Validate the links and settle the company.

    * every linked record must exist in THIS organization (422 otherwise, with
      the same message as for ids that do not exist at all: nothing to probe);
    * the companies of the linked contact / lead / opportunity must agree with
      each other (never guessed from ambiguous links);
    * an explicit company must be that company; without one, it is inferred.
    """
    implied: dict[str, uuid.UUID] = {}
    if (company_id := links.get("company_id")) is not None:
        await require_company_in_org(session, organization_id, company_id)
    if (contact_id := links.get("contact_id")) is not None:
        contact = await require_contact_in_org(session, organization_id, contact_id)
        if contact.company_id is not None:
            implied["contact_id"] = contact.company_id
    if (lead_id := links.get("lead_id")) is not None:
        lead = await _require_lead(session, organization_id, lead_id)
        if lead.company_id is not None:
            implied["lead_id"] = lead.company_id
    if (opportunity_id := links.get("opportunity_id")) is not None:
        opportunity = await _require_opportunity(session, organization_id, opportunity_id)
        if opportunity.company_id is not None:
            implied["opportunity_id"] = opportunity.company_id

    companies = set(implied.values())
    if len(companies) > 1:
        raise _invalid(
            "The linked records belong to different companies; link them separately.",
            code="inconsistent_associations",
        )
    resolved = dict(links)
    if company_explicit and resolved.get("company_id") is not None:
        if companies and resolved["company_id"] not in companies:
            raise _invalid(
                "company_id does not match the company of the linked "
                + ", ".join(sorted(field.removesuffix("_id") for field in implied))
                + ".",
                code="inconsistent_associations",
            )
    elif not company_explicit and resolved.get("company_id") is None and companies:
        resolved["company_id"] = next(iter(companies))  # inferred, unambiguous
    return resolved


def _require_change(ctx: OrganizationContext, activity: Activity, *, delete: bool) -> None:
    ctx.require_record_access(
        any_permission=Permission.ACTIVITIES_DELETE_ANY
        if delete
        else Permission.ACTIVITIES_UPDATE_ANY,
        own_permission=Permission.ACTIVITIES_DELETE_OWN
        if delete
        else Permission.ACTIVITIES_UPDATE_OWN,
        owner_user_id=activity.owner_user_id,
        created_by_user_id=activity.created_by_user_id,
    )


async def create_activity(
    session: AsyncSession, ctx: OrganizationContext, data: ActivityCreate
) -> Activity:
    links = await resolve_links(
        session,
        ctx.organization_id,
        {name: getattr(data, name) for name in LINK_FIELDS},
        company_explicit="company_id" in data.model_fields_set,
    )
    owner = data.owner_user_id if "owner_user_id" in data.model_fields_set else ctx.user_id
    await check_record_owner(session, ctx, owner)
    values = data.model_dump(exclude={"owner_user_id", *LINK_FIELDS})
    activity = ActivityRepository(session, ctx.organization_id).add(
        Activity(
            **values,
            **links,
            owner_user_id=owner,
            source=ActivitySource.MANUAL.value,
            created_by_user_id=ctx.user_id,
            updated_by_user_id=ctx.user_id,
        )
    )
    await session.flush()
    record_event(
        session,
        AuditEventType.ACTIVITY_CREATED,
        actor_user_id=ctx.user_id,
        organization_id=ctx.organization_id,
        resource_type=RESOURCE,
        resource_id=activity.id,
        # Type and source only: titles and descriptions are customer content.
        metadata={"activity_type": activity.activity_type, "source": activity.source},
    )
    # Engagement history: re-snapshot the company (only if its result changed).
    await refresh_companies(session, ctx.organization_id, [activity.company_id])
    await detect_company_signals(
        session, ctx.organization_id, [activity.company_id], actor_user_id=ctx.user_id
    )
    # Stored priorities (Sprint 4E-3b.3), the last step before the commit.
    await (
        PriorityInvalidation(ctx.organization_id)
        .companies(activity.company_id)
        .opportunities(activity.opportunity_id)
        .apply(session)
    )
    await session.commit()
    return activity


async def get_activity(
    session: AsyncSession, ctx: OrganizationContext, activity_id: uuid.UUID
) -> Activity:
    activity = await ActivityRepository(session, ctx.organization_id).get(activity_id)
    if activity is None:
        raise NotFoundError("Activity not found.")
    return activity


async def list_activities(
    session: AsyncSession,
    ctx: OrganizationContext,
    paging: PageParams,
    *,
    q: str | None,
    activity_types: Sequence[ActivityType],
    source: ActivitySource | None,
    owner_user_id: uuid.UUID | None,
    company_id: uuid.UUID | None,
    contact_id: uuid.UUID | None,
    lead_id: uuid.UUID | None,
    opportunity_id: uuid.UUID | None,
    occurred_from: datetime | None,
    occurred_to: datetime | None,
    sort: ActivitySort,
) -> tuple[Sequence[Activity], int]:
    repo = ActivityRepository(session, ctx.organization_id)
    query = repo.scoped()
    if q:
        pattern = like_pattern(q.strip())
        query = query.where(
            or_(
                Activity.title.ilike(pattern, escape="\\"),
                Activity.description.ilike(pattern, escape="\\"),
            )
        )
    if activity_types:
        query = query.where(Activity.activity_type.in_([t.value for t in activity_types]))
    if source is not None:
        query = query.where(Activity.source == source.value)
    filters: dict[str, Any] = {
        "owner_user_id": owner_user_id,
        "company_id": company_id,
        "contact_id": contact_id,
        "lead_id": lead_id,
        "opportunity_id": opportunity_id,
    }
    for name, value in filters.items():
        if value is not None:
            query = query.where(getattr(Activity, name) == value)
    if occurred_from is not None:
        query = query.where(Activity.occurred_at >= occurred_from)
    if occurred_to is not None:
        query = query.where(Activity.occurred_at <= occurred_to)
    query = apply_sort(
        query,
        sort,
        {"occurred_at": Activity.occurred_at, "created_at": Activity.created_at},
        Activity.id,
    )
    return await repo.paginate(query, paging)


async def update_activity(
    session: AsyncSession,
    ctx: OrganizationContext,
    activity_id: uuid.UUID,
    data: ActivityUpdate,
) -> Activity:
    activity = await ActivityRepository(session, ctx.organization_id).get(activity_id, lock=True)
    if activity is None:
        raise NotFoundError("Activity not found.")
    _require_change(ctx, activity, delete=False)
    changes = data.model_dump(exclude_unset=True)
    try:
        check_type_details(
            changes.get("activity_type", activity.activity_type),
            changes.get("direction", activity.direction),
            changes.get("duration_minutes", activity.duration_minutes),
        )
    except ValueError as exc:
        raise _invalid(str(exc)) from None
    if any(name in changes for name in LINK_FIELDS):
        # Links changed: validate the combined result (and re-infer the
        # company only when it is not set explicitly and currently empty).
        links = {name: changes.get(name, getattr(activity, name)) for name in LINK_FIELDS}
        company_explicit = "company_id" in changes or activity.company_id is not None
        resolved = await resolve_links(
            session, ctx.organization_id, links, company_explicit=company_explicit
        )
        for name in LINK_FIELDS:
            if resolved[name] != getattr(activity, name):
                changes[name] = resolved[name]
    if "owner_user_id" in changes and changes["owner_user_id"] != activity.owner_user_id:
        await check_record_owner(session, ctx, changes["owner_user_id"])
    changed = [key for key, value in changes.items() if getattr(activity, key) != value]
    company_before = activity.company_id
    opportunity_before = activity.opportunity_id
    for key in changed:
        setattr(activity, key, changes[key])
    if changed:
        activity.updated_by_user_id = ctx.user_id
        await session.flush()
        record_event(
            session,
            AuditEventType.ACTIVITY_UPDATED,
            actor_user_id=ctx.user_id,
            organization_id=ctx.organization_id,
            resource_type=RESOURCE,
            resource_id=activity.id,
            metadata={"changed_fields": sorted(changed), "activity_type": activity.activity_type},
        )
        # Both companies when the activity moved (before/after history stays exact).
        await refresh_companies(session, ctx.organization_id, [company_before, activity.company_id])
        await detect_company_signals(
            session,
            ctx.organization_id,
            [company_before, activity.company_id],
            actor_user_id=ctx.user_id,
        )
        if touches(changed, ACTIVITY_INPUT_FIELDS):
            await (
                PriorityInvalidation(ctx.organization_id)
                .companies(company_before, activity.company_id)
                .opportunities(opportunity_before, activity.opportunity_id)
                .apply(session)
            )
    await session.commit()
    return activity


async def delete_activity(
    session: AsyncSession, ctx: OrganizationContext, activity_id: uuid.UUID
) -> None:
    activity = await ActivityRepository(session, ctx.organization_id).get(activity_id, lock=True)
    if activity is None:
        raise NotFoundError("Activity not found.")
    _require_change(ctx, activity, delete=True)
    record_event(
        session,
        AuditEventType.ACTIVITY_DELETED,
        actor_user_id=ctx.user_id,
        organization_id=ctx.organization_id,
        resource_type=RESOURCE,
        resource_id=activity.id,
        metadata={"activity_type": activity.activity_type, "source": activity.source},
    )
    company_id = activity.company_id
    opportunity_id = activity.opportunity_id
    await session.delete(activity)
    await session.flush()
    await refresh_companies(session, ctx.organization_id, [company_id])
    await detect_company_signals(
        session, ctx.organization_id, [company_id], actor_user_id=ctx.user_id
    )
    await (
        PriorityInvalidation(ctx.organization_id)
        .companies(company_id)
        .opportunities(opportunity_id)
        .apply(session)
    )
    await session.commit()
