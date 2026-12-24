"""Opportunity business rules. Every query goes through ``OpportunityRepository``,
which is bound to the caller's organization."""

import uuid
from collections.abc import Sequence
from datetime import UTC, datetime

from fastapi import status as http_status
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import AppError, NotFoundError
from app.db.repository import OrganizationRepository, apply_sort
from app.modules.activities.links import unlink_activities
from app.modules.audit.service import AuditEventType, record_event
from app.modules.companies.service import require_company_in_org
from app.modules.contacts.service import require_contact_in_org
from app.modules.intelligence import listing
from app.modules.intelligence.invalidation import (
    OPPORTUNITY_INPUT_FIELDS,
    THRESHOLD_INPUT_FIELDS,
    PriorityInvalidation,
    touches,
)
from app.modules.opportunities.models import Opportunity, OpportunitySource, OpportunityStatus
from app.modules.opportunities.schemas import (
    OpportunityCreate,
    OpportunitySort,
    OpportunityUpdate,
    check_consistency,
)
from app.modules.organizations.dependencies import OrganizationContext
from app.modules.organizations.permissions import Permission
from app.modules.organizations.service import check_record_owner
from app.modules.signals.detection import detect_opportunity_signals, opportunity_state
from app.modules.signals.links import unlink_signals
from app.modules.signals.rules import ChangeRef
from app.schemas.common import PageParams, like_pattern

RESOURCE = "opportunity"


class OpportunityRepository(OrganizationRepository[Opportunity]):
    model = Opportunity


def _invalid(message: str) -> AppError:
    return AppError(message, code="invalid_opportunity").with_status(
        http_status.HTTP_422_UNPROCESSABLE_CONTENT
    )


async def _check_links(
    session: AsyncSession,
    organization_id: uuid.UUID,
    company_id: uuid.UUID | None,
    contact_id: uuid.UUID | None,
) -> None:
    """Linked records must belong to the caller's organization (same message
    as for ids that do not exist at all, so nothing can be probed)."""
    if company_id is not None:
        await require_company_in_org(session, organization_id, company_id)
    if contact_id is not None:
        await require_contact_in_org(session, organization_id, contact_id)


def _require_edit(ctx: OrganizationContext, opportunity: Opportunity) -> None:
    ctx.require_record_access(
        any_permission=Permission.OPPORTUNITIES_UPDATE_ANY,
        own_permission=Permission.OPPORTUNITIES_UPDATE_OWN,
        owner_user_id=opportunity.owner_user_id,
        created_by_user_id=opportunity.created_by_user_id,
    )


def _today() -> datetime:
    return datetime.now(UTC)


async def create_opportunity(
    session: AsyncSession, ctx: OrganizationContext, data: OpportunityCreate
) -> Opportunity:
    await _check_links(session, ctx.organization_id, data.company_id, data.contact_id)
    owner = data.owner_user_id if "owner_user_id" in data.model_fields_set else ctx.user_id
    await check_record_owner(session, ctx, owner)
    values = data.model_dump(exclude={"owner_user_id"})
    if values["status"] != OpportunityStatus.OPEN and values["actual_close_date"] is None:
        values["actual_close_date"] = _today().date()  # closed now
    # Stored priorities (Sprint 4E-3b.3): thresholds BEFORE the new opportunity.
    invalidation = PriorityInvalidation(ctx.organization_id)
    await invalidation.watch_currencies(session, values.get("currency"))
    opportunity = OpportunityRepository(session, ctx.organization_id).add(
        Opportunity(
            **values,
            owner_user_id=owner,
            source=OpportunitySource.MANUAL.value,
            created_by_user_id=ctx.user_id,
        )
    )
    await session.flush()
    record_event(
        session,
        AuditEventType.OPPORTUNITY_CREATED,
        actor_user_id=ctx.user_id,
        organization_id=ctx.organization_id,
        resource_type=RESOURCE,
        resource_id=opportunity.id,
        metadata={"status": opportunity.status, "source": opportunity.source},
    )
    # Buying signals (Sprint 4D-3): same transaction.
    await detect_opportunity_signals(
        session, opportunity, before=None, change=None, actor_user_id=ctx.user_id
    )
    await invalidation.opportunities(opportunity.id).apply(session)  # last step
    await session.commit()
    return opportunity


async def get_opportunity(
    session: AsyncSession, ctx: OrganizationContext, opportunity_id: uuid.UUID
) -> Opportunity:
    opportunity = await OpportunityRepository(session, ctx.organization_id).get(opportunity_id)
    if opportunity is None:
        raise NotFoundError("Opportunity not found.")
    return opportunity


async def list_opportunities(
    session: AsyncSession,
    ctx: OrganizationContext,
    paging: PageParams,
    *,
    q: str | None,
    status: OpportunityStatus | None,
    source: OpportunitySource | None,
    company_id: uuid.UUID | None,
    contact_id: uuid.UUID | None,
    owner_user_id: uuid.UUID | None,
    integration_connection_id: uuid.UUID | None = None,
    sort: OpportunitySort,
) -> tuple[Sequence[Opportunity], int]:
    repo = OpportunityRepository(session, ctx.organization_id)
    query = repo.scoped()
    if q:
        query = query.where(Opportunity.name.ilike(like_pattern(q.strip()), escape="\\"))
    if status is not None:
        query = query.where(Opportunity.status == status.value)
    if source is not None:
        query = query.where(Opportunity.source == source.value)
    if company_id is not None:
        query = query.where(Opportunity.company_id == company_id)
    if contact_id is not None:
        query = query.where(Opportunity.contact_id == contact_id)
    if owner_user_id is not None:
        query = query.where(Opportunity.owner_user_id == owner_user_id)
    if integration_connection_id is not None:
        query = query.where(Opportunity.integration_connection_id == integration_connection_id)
    if sort in listing.PRIORITY_SORTS:
        listing.require_priority_sort(ctx)  # 403 without companies + opportunities + signals
        query = listing.order_opportunities(query, sort, datetime.now(UTC))
        return await repo.paginate(query, paging)
    query = apply_sort(
        query,
        sort,
        {
            "name": Opportunity.name,
            "created_at": Opportunity.created_at,
            "updated_at": Opportunity.updated_at,
            "expected_close_date": Opportunity.expected_close_date,
            "amount": Opportunity.amount,
        },
        Opportunity.id,
    )
    return await repo.paginate(query, paging)


async def update_opportunity(
    session: AsyncSession,
    ctx: OrganizationContext,
    opportunity_id: uuid.UUID,
    data: OpportunityUpdate,
) -> Opportunity:
    opportunity = await OpportunityRepository(session, ctx.organization_id).get(
        opportunity_id, lock=True
    )
    if opportunity is None:
        raise NotFoundError("Opportunity not found.")
    _require_edit(ctx, opportunity)
    changes = data.model_dump(exclude_unset=True)
    await _check_links(
        session,
        ctx.organization_id,
        changes.get("company_id") if changes.get("company_id") != opportunity.company_id else None,
        changes.get("contact_id") if changes.get("contact_id") != opportunity.contact_id else None,
    )
    if "owner_user_id" in changes and changes["owner_user_id"] != opportunity.owner_user_id:
        await check_record_owner(session, ctx, changes["owner_user_id"])

    # Status transitions: closing records today's date unless one is given;
    # re-opening clears the actual close date (an open deal has none).
    new_status = changes.get("status", opportunity.status)
    if "status" in changes and new_status != opportunity.status:
        if new_status == OpportunityStatus.OPEN:
            # Clear it, unless the caller explicitly sent one (then the
            # consistency check below rejects the contradiction).
            changes.setdefault("actual_close_date", None)
        elif changes.get("actual_close_date") is None and opportunity.actual_close_date is None:
            changes["actual_close_date"] = _today().date()
    # A CRM deal may have an amount without a currency (the CRM did not say).
    # Only a change to the amount or the currency has to settle that; editing
    # the stage or the owner of such a deal must stay possible.
    money_changed = any(
        name in changes and changes[name] != getattr(opportunity, name)
        for name in ("amount", "currency")
    )
    try:
        check_consistency(
            status=new_status,
            amount=changes.get("amount", opportunity.amount) if money_changed else None,
            currency=changes.get("currency", opportunity.currency),
            actual_close_date=changes.get("actual_close_date", opportunity.actual_close_date),
        )
    except ValueError as exc:
        raise _invalid(str(exc)) from None

    changed = [key for key, value in changes.items() if getattr(opportunity, key) != value]
    before = opportunity_state(opportunity)
    # Stored priorities (Sprint 4E-3b.3): the previous company too (a move
    # changes both groups) and, BEFORE the change, the thresholds of the old
    # and the new currency.
    invalidation = PriorityInvalidation(ctx.organization_id)
    if touches(changed, OPPORTUNITY_INPUT_FIELDS):
        invalidation.companies(opportunity.company_id).opportunities(opportunity.id)
    if touches(changed, THRESHOLD_INPUT_FIELDS):
        await invalidation.watch_currencies(
            session, opportunity.currency, changes.get("currency", opportunity.currency)
        )
    for key in changed:
        setattr(opportunity, key, changes[key])
    if changed:
        # Under the row lock taken above: a stable identity for this change
        # (buying-signal de-duplication, Sprint 4D-3; never the current time).
        opportunity.change_revision += 1
        await session.flush()
        record_event(
            session,
            AuditEventType.OPPORTUNITY_UPDATED,
            actor_user_id=ctx.user_id,
            organization_id=ctx.organization_id,
            resource_type=RESOURCE,
            resource_id=opportunity.id,
            metadata={"changed_fields": sorted(changed), "status": opportunity.status},
        )
        # Buying signals (Sprint 4D-3): the change is identified by the new
        # change_revision (stable under retries), never by the current time.
        await detect_opportunity_signals(
            session,
            opportunity,
            before=before,
            change=ChangeRef(via="manual", at=_today(), revision=opportunity.change_revision),
            actor_user_id=ctx.user_id,
        )
        if invalidation.pending:
            await invalidation.apply(session)  # last step before the commit
    await session.commit()
    return opportunity


async def delete_opportunity(
    session: AsyncSession, ctx: OrganizationContext, opportunity_id: uuid.UUID
) -> None:
    opportunity = await OpportunityRepository(session, ctx.organization_id).get(
        opportunity_id, lock=True
    )
    if opportunity is None:
        raise NotFoundError("Opportunity not found.")
    activities = await unlink_activities(
        session, ctx.organization_id, "opportunity_id", opportunity.id
    )
    # Same transaction: signals keep everything but the link, each gets an
    # ``opportunity_unlinked`` event; any failure rolls back the whole deletion.
    signals = await unlink_signals(
        session, ctx.organization_id, opportunity.id, actor_user_id=ctx.user_id
    )
    record_event(
        session,
        AuditEventType.OPPORTUNITY_DELETED,
        actor_user_id=ctx.user_id,
        organization_id=ctx.organization_id,
        resource_type=RESOURCE,
        resource_id=opportunity.id,
        metadata={
            "status": opportunity.status,
            "source": opportunity.source,
            "activities_unlinked": activities,
            "signals_unlinked": signals,
        },
    )
    # Stored priorities (Sprint 4E-3b.3): mark BEFORE the deletion (its own
    # priority row is then removed by the cascade, already locked in order),
    # thresholds compared after it.
    invalidation = PriorityInvalidation(ctx.organization_id).companies(opportunity.company_id)
    await invalidation.watch_currencies(session, opportunity.currency)
    await invalidation.mark(session)
    await session.delete(opportunity)
    await session.flush()
    await invalidation.request_fanouts(session)
    await session.commit()
