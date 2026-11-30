"""Buying signals: manual creation, lifecycle, history (Sprint 4D-2).

* Facts are immutable. Lifecycle actions write only the lifecycle columns
  (the database refuses anything else: column-level GRANTs, migration 0011).
* "Expired" is computed at read time from ``expires_at`` with ONE ``now``
  per request, used both for filtering and for ``effective_status``.
* Lifecycle actions are serialized per signal: the company row is locked
  FOR SHARE (so its account owner cannot change mid-check), then the signal
  row FOR UPDATE; the status is re-read under the lock, so of two concurrent
  actions exactly one wins and the other gets 409. Lock order is always
  company -> signal, the same order as a company deletion's cascade.
* Every change writes one ``buying_signal_events`` row (business history)
  and, for user actions, one audit event with labels only (never the reason
  text or the evidence URL), all committed together.
"""

import uuid
from datetime import UTC, datetime
from typing import Any

from fastapi import status as http_status
from sqlalchemy import ColumnElement, Select, and_, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import AppError, NotFoundError
from app.modules.audit.service import AuditEventType, record_event
from app.modules.companies.models import Company
from app.modules.intelligence.invalidation import PriorityInvalidation
from app.modules.opportunities.models import Opportunity
from app.modules.organizations.dependencies import OrganizationContext
from app.modules.organizations.permissions import Permission
from app.modules.signals.models import (
    PATTERN_TYPES,
    BuyingSignal,
    BuyingSignalEvent,
    SignalEventType,
    SignalSource,
    SignalStatus,
)
from app.modules.signals.rules import reactivation_expiry
from app.modules.signals.schemas import (
    DEFAULT_EXPIRY,
    SignalAction,
    SignalCreate,
    SignalEventRead,
    SignalReactivate,
    SignalRead,
    StatusFilter,
)
from app.schemas.common import PageParams

RESOURCE = "buying_signal"

# action -> (effective states it may start from, new stored status, event, audit event)
_TRANSITIONS: dict[str, tuple[frozenset[str], SignalStatus, SignalEventType, AuditEventType]] = {
    "dismiss": (
        frozenset({"active", "expired"}),
        SignalStatus.DISMISSED,
        SignalEventType.DISMISSED,
        AuditEventType.SIGNAL_DISMISSED,
    ),
    "resolve": (
        frozenset({"active", "expired"}),
        SignalStatus.RESOLVED,
        SignalEventType.RESOLVED,
        AuditEventType.SIGNAL_RESOLVED,
    ),
    "reactivate": (
        frozenset({"dismissed", "resolved", "expired"}),
        SignalStatus.ACTIVE,
        SignalEventType.REACTIVATED,
        AuditEventType.SIGNAL_REACTIVATED,
    ),
}


def effective_status(status: str, expires_at: datetime | None, now: datetime) -> str:
    """Stored status, except an active signal past its expiry reads as "expired"."""
    if status == SignalStatus.ACTIVE.value and expires_at is not None and expires_at <= now:
        return "expired"
    return status


def allowed_from(action: str) -> frozenset[str]:
    return _TRANSITIONS[action][0]


def _invalid(message: str, code: str = "invalid_signal") -> AppError:
    return AppError(message, code=code).with_status(http_status.HTTP_422_UNPROCESSABLE_CONTENT)


def _status_filter(status: StatusFilter, now: datetime) -> ColumnElement[bool] | None:
    active = BuyingSignal.status == SignalStatus.ACTIVE.value
    if status == "active":
        return and_(active, or_(BuyingSignal.expires_at.is_(None), BuyingSignal.expires_at > now))
    if status == "expired":
        return and_(active, BuyingSignal.expires_at.is_not(None), BuyingSignal.expires_at <= now)
    if status == "all":
        return None
    return BuyingSignal.status == status


def _with_names(organization_id: uuid.UUID) -> Select[BuyingSignal, str, str]:
    # The opportunity name is NULL when there is no opportunity (outer join).
    return (
        select(BuyingSignal, Company.name, Opportunity.name)
        .join(
            Company,
            and_(
                Company.organization_id == BuyingSignal.organization_id,
                Company.id == BuyingSignal.company_id,
            ),
        )
        .outerjoin(
            Opportunity,
            and_(
                Opportunity.organization_id == BuyingSignal.organization_id,
                Opportunity.id == BuyingSignal.opportunity_id,
            ),
        )
        .where(BuyingSignal.organization_id == organization_id)
    )


def _read(
    signal: BuyingSignal, company_name: str, opportunity_name: str | None, now: datetime
) -> SignalRead:
    state = effective_status(signal.status, signal.expires_at, now)
    return SignalRead.model_validate(
        {
            **{column: getattr(signal, column) for column in _READ_COLUMNS},
            "company_name": company_name,
            "opportunity_name": opportunity_name,
            "effective_status": state,
            "is_expired": state == "expired",
        }
    )


_READ_COLUMNS = (
    "id",
    "organization_id",
    "company_id",
    "opportunity_id",
    "source",
    "signal_type",
    "model_version",
    "severity",
    "confidence",
    "status",
    "reason",
    "evidence",
    "evidence_url",
    "observed_at",
    "expires_at",
    "last_observed_at",
    "status_changed_at",
    "status_changed_by_user_id",
    "status_reason",
    "created_by_user_id",
    "created_at",
    "updated_at",
)


async def list_signals(
    session: AsyncSession,
    organization_id: uuid.UUID,
    *,
    status: StatusFilter,
    paging: PageParams,
    company_id: uuid.UUID | None = None,
    opportunity_id: uuid.UUID | None = None,
    signal_type: str | None = None,
    severity: str | None = None,
    source: str | None = None,
) -> tuple[list[SignalRead], int]:
    now = datetime.now(UTC)
    query = _with_names(organization_id)
    condition = _status_filter(status, now)
    if condition is not None:
        query = query.where(condition)
    for column, value in (
        (BuyingSignal.company_id, company_id),
        (BuyingSignal.opportunity_id, opportunity_id),
        (BuyingSignal.signal_type, signal_type),
        (BuyingSignal.severity, severity),
        (BuyingSignal.source, source),
    ):
        if value is not None:
            query = query.where(column == value)
    total = await session.scalar(select(func.count()).select_from(query.subquery()))
    rows = await session.execute(
        query.order_by(
            BuyingSignal.observed_at.desc(), BuyingSignal.created_at.desc(), BuyingSignal.id.desc()
        )
        .limit(paging.page_size)
        .offset(paging.offset)
    )
    return [_read(signal, name, opp, now) for signal, name, opp in rows], int(total or 0)


async def get_signal(
    session: AsyncSession, organization_id: uuid.UUID, signal_id: uuid.UUID
) -> SignalRead:
    row = (
        await session.execute(_with_names(organization_id).where(BuyingSignal.id == signal_id))
    ).one_or_none()
    if row is None:
        raise NotFoundError("Buying signal not found.")
    return _read(row[0], row[1], row[2], datetime.now(UTC))


def _audit(
    session: AsyncSession,
    ctx: OrganizationContext,
    event: AuditEventType,
    signal: BuyingSignal,
    **extra: Any,
) -> None:
    # Labels only: never the reason text or the evidence URL.
    record_event(
        session,
        event,
        actor_user_id=ctx.user_id,
        organization_id=ctx.organization_id,
        resource_type=RESOURCE,
        resource_id=signal.id,
        metadata={
            "signal_type": signal.signal_type,
            "source": signal.source,
            "severity": signal.severity,
            "confidence": signal.confidence,
            **extra,
        },
    )


async def _invalidate(
    session: AsyncSession, ctx: OrganizationContext, signal: BuyingSignal
) -> None:
    """Stored priorities (Sprint 4E-3b.3): the signal's company (its group
    includes the linked opportunity) and, when that opportunity is an orphan,
    its orphan row. The last step before the commit."""
    await (
        PriorityInvalidation(ctx.organization_id)
        .companies(signal.company_id)
        .opportunities(signal.opportunity_id)
        .apply(session)
    )


async def create_signal(
    session: AsyncSession, ctx: OrganizationContext, company_id: uuid.UUID, data: SignalCreate
) -> SignalRead:
    """A MANUAL signal (the only kind the API creates)."""
    company = await session.scalar(
        select(Company).where(
            Company.organization_id == ctx.organization_id, Company.id == company_id
        )
    )
    if company is None:
        raise NotFoundError("Company not found.")
    if data.opportunity_id is not None:
        opportunity = await session.scalar(
            select(Opportunity).where(
                Opportunity.organization_id == ctx.organization_id,
                Opportunity.id == data.opportunity_id,
            )
        )
        if opportunity is None or opportunity.company_id != company_id:
            raise _invalid(
                "The opportunity must belong to this company.", code="inconsistent_associations"
            )
    now = datetime.now(UTC)
    observed_at = data.observed_at or now
    expires_at = data.expires_at or now + DEFAULT_EXPIRY
    if expires_at <= observed_at:
        raise _invalid("expires_at must be after observed_at.")
    signal = BuyingSignal(
        organization_id=ctx.organization_id,
        company_id=company_id,
        opportunity_id=data.opportunity_id,
        source=SignalSource.MANUAL.value,
        signal_type=data.signal_type.value,
        severity=data.severity.value,
        confidence=data.confidence.value,
        status=SignalStatus.ACTIVE.value,
        reason=data.reason,
        evidence={},
        evidence_url=data.evidence_url,
        observed_at=observed_at,
        expires_at=expires_at,
        created_by_user_id=ctx.user_id,
    )
    session.add(signal)
    await session.flush()
    session.add(
        BuyingSignalEvent(
            organization_id=ctx.organization_id,
            signal_id=signal.id,
            event_type=SignalEventType.CREATED.value,
            to_status=SignalStatus.ACTIVE.value,
            actor_user_id=ctx.user_id,
            details={"expires_at": expires_at.isoformat()},
            created_at=now,
        )
    )
    _audit(
        session,
        ctx,
        AuditEventType.SIGNAL_CREATED,
        signal,
        has_evidence_url=signal.evidence_url is not None,
        has_opportunity=signal.opportunity_id is not None,
    )
    await session.flush()
    await _invalidate(session, ctx, signal)
    await session.commit()
    return await get_signal(session, ctx.organization_id, signal.id)


async def change_status(
    session: AsyncSession,
    ctx: OrganizationContext,
    signal_id: uuid.UUID,
    action: str,
    data: SignalAction,
) -> SignalRead:
    """dismiss / resolve / reactivate. Writes ONLY lifecycle columns."""
    allowed, new_status, event_type, audit_type = _TRANSITIONS[action]
    company_id = await session.scalar(
        select(BuyingSignal.company_id).where(
            BuyingSignal.organization_id == ctx.organization_id, BuyingSignal.id == signal_id
        )
    )
    if company_id is None:
        raise NotFoundError("Buying signal not found.")
    # Lock order company -> signal (see module docstring).
    company = await session.scalar(
        select(Company)
        .where(Company.organization_id == ctx.organization_id, Company.id == company_id)
        .with_for_update(read=True)
    )
    signal = await session.scalar(
        select(BuyingSignal)
        .where(BuyingSignal.organization_id == ctx.organization_id, BuyingSignal.id == signal_id)
        .with_for_update()
    )
    if company is None or signal is None:
        raise NotFoundError("Buying signal not found.")  # deleted meanwhile
    # "Own" = created the signal, or CURRENTLY owns the company's account.
    ctx.require_record_access(
        any_permission=Permission.SIGNALS_UPDATE_ANY,
        own_permission=Permission.SIGNALS_UPDATE_OWN,
        owner_user_id=company.owner_user_id,
        created_by_user_id=signal.created_by_user_id,
    )
    now = datetime.now(UTC)
    current = effective_status(signal.status, signal.expires_at, now)
    if current not in allowed:
        raise AppError(
            f"Cannot {action} a signal that is {current}.",
            code="invalid_signal_transition",
            details={"current_status": current, "action": action},
        ).with_status(http_status.HTTP_409_CONFLICT)

    if (
        action == "reactivate"
        and signal.source == SignalSource.DERIVED.value
        and signal.signal_type in PATTERN_TYPES
    ):
        # At most one active pattern signal per company and rule (Sprint 4D-3).
        other = await session.scalar(
            select(BuyingSignal.id).where(
                BuyingSignal.organization_id == ctx.organization_id,
                BuyingSignal.company_id == signal.company_id,
                BuyingSignal.source == SignalSource.DERIVED.value,
                BuyingSignal.signal_type == signal.signal_type,
                BuyingSignal.status == SignalStatus.ACTIVE.value,
                BuyingSignal.id != signal.id,
            )
        )
        if other is not None:
            raise AppError(
                "A newer automatic signal of this kind is already active for this company.",
                code="active_signal_exists",
                details={"active_signal_id": str(other)},
            ).with_status(http_status.HTTP_409_CONFLICT)

    details: dict[str, Any] = {}
    if current == "expired":
        details["was_expired"] = True
    if isinstance(data, SignalReactivate):
        if signal.source == SignalSource.DERIVED.value:
            # Automatic signals follow their rule's expiry (review F3).
            if data.expires_at is not None:
                raise _invalid(
                    "Automatic signals follow their rule's expiry; expires_at cannot be set."
                )
            new_expiry = reactivation_expiry(signal.signal_type, now)
        else:
            new_expiry = data.expires_at or now + DEFAULT_EXPIRY
        if new_expiry <= signal.observed_at:
            raise _invalid("expires_at must be after observed_at.")
        details["expires_at"] = {
            "from": signal.expires_at.isoformat() if signal.expires_at else None,
            "to": new_expiry.isoformat(),
        }
        signal.expires_at = new_expiry
    from_status = signal.status
    signal.status = new_status.value
    signal.status_changed_at = now
    signal.status_changed_by_user_id = ctx.user_id
    signal.status_reason = data.reason
    session.add(
        BuyingSignalEvent(
            organization_id=ctx.organization_id,
            signal_id=signal.id,
            event_type=event_type.value,
            from_status=from_status,
            to_status=new_status.value,
            actor_user_id=ctx.user_id,
            reason=data.reason,
            details=details,
            created_at=now,
        )
    )
    _audit(
        session,
        ctx,
        audit_type,
        signal,
        from_status=current,
        to_status=new_status.value,
    )
    await session.flush()  # the lifecycle change first (business locks)
    await _invalidate(session, ctx, signal)
    await session.commit()
    return await get_signal(session, ctx.organization_id, signal_id)


async def list_events(
    session: AsyncSession, organization_id: uuid.UUID, signal_id: uuid.UUID, paging: PageParams
) -> tuple[list[SignalEventRead], int]:
    exists = await session.scalar(
        select(BuyingSignal.id).where(
            BuyingSignal.organization_id == organization_id, BuyingSignal.id == signal_id
        )
    )
    if exists is None:
        raise NotFoundError("Buying signal not found.")
    scoped = select(BuyingSignalEvent).where(
        BuyingSignalEvent.organization_id == organization_id,
        BuyingSignalEvent.signal_id == signal_id,
    )
    total = await session.scalar(select(func.count()).select_from(scoped.subquery()))
    rows = await session.scalars(
        scoped.order_by(BuyingSignalEvent.created_at, BuyingSignalEvent.id)
        .limit(paging.page_size)
        .offset(paging.offset)
    )
    return [SignalEventRead.model_validate(row) for row in rows], int(total or 0)
