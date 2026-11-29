"""Buying signals API (Sprint 4D-2).

There is deliberately NO update endpoint: a signal's facts are immutable.
The only state changes are the lifecycle actions dismiss / resolve /
reactivate (``signals:update_own`` for signals you created or whose company
account you own, ``signals:update_any`` for all).
"""

import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, Query, status

from app.db.session import DbSession
from app.modules.companies.service import get_company
from app.modules.organizations.dependencies import OrganizationContext, require_permission
from app.modules.organizations.permissions import Permission
from app.modules.signals import service
from app.modules.signals.models import DERIVED_TYPES, MANUAL_TYPES, SignalLevel, SignalSource
from app.modules.signals.schemas import (
    SignalAction,
    SignalCreate,
    SignalEventRead,
    SignalReactivate,
    SignalRead,
    StatusFilter,
)
from app.schemas.common import ORG_SCOPED_ERRORS, Page, PageParams, page_params

router = APIRouter(tags=["buying signals"])

ReadCtx = Annotated[OrganizationContext, Depends(require_permission(Permission.SIGNALS_READ))]
Paging = Annotated[PageParams, Depends(page_params)]
# Manual types and automatic rule names (review F2); anything else -> 422.
_SIGNAL_TYPE_PATTERN = f"^({'|'.join((*MANUAL_TYPES, *DERIVED_TYPES))})$"


def _page[T](items: list[T], total: int, paging: PageParams) -> Page[T]:
    return Page(items=items, total=total, page=paging.page, page_size=paging.page_size)


@router.get(
    "/signals",
    response_model=Page[SignalRead],
    summary="Buying signals of the organization, newest observation first",
    responses=ORG_SCOPED_ERRORS,
)
async def list_signals(
    ctx: ReadCtx,
    session: DbSession,
    paging: Paging,
    status_filter: Annotated[
        StatusFilter,
        Query(alias="status", description="active (default), expired, dismissed, resolved, all"),
    ] = "active",
    company_id: uuid.UUID | None = None,
    opportunity_id: uuid.UUID | None = None,
    signal_type: Annotated[
        str | None,
        Query(
            pattern=_SIGNAL_TYPE_PATTERN,
            description="A manual type or an automatic rule name (Sprint 4D-3).",
        ),
    ] = None,
    severity: SignalLevel | None = None,
    source: SignalSource | None = None,
) -> Page[SignalRead]:
    items, total = await service.list_signals(
        session,
        ctx.organization_id,
        status=status_filter,
        paging=paging,
        company_id=company_id,
        opportunity_id=opportunity_id,
        signal_type=signal_type,
        severity=severity.value if severity else None,
        source=source.value if source else None,
    )
    return _page(items, total, paging)


@router.get(
    "/companies/{company_id}/signals",
    response_model=Page[SignalRead],
    summary="Buying signals of one company",
    responses=ORG_SCOPED_ERRORS,
)
async def list_company_signals(
    company_id: uuid.UUID,
    ctx: ReadCtx,
    session: DbSession,
    paging: Paging,
    status_filter: Annotated[StatusFilter, Query(alias="status")] = "active",
) -> Page[SignalRead]:
    await get_company(ctx, session, company_id)  # 404 outside this organization
    items, total = await service.list_signals(
        session, ctx.organization_id, status=status_filter, paging=paging, company_id=company_id
    )
    return _page(items, total, paging)


@router.post(
    "/companies/{company_id}/signals",
    response_model=SignalRead,
    status_code=status.HTTP_201_CREATED,
    summary="Record a manual buying signal",
    responses=ORG_SCOPED_ERRORS,
)
async def create_signal(
    company_id: uuid.UUID,
    data: SignalCreate,
    ctx: Annotated[OrganizationContext, Depends(require_permission(Permission.SIGNALS_CREATE))],
    session: DbSession,
) -> SignalRead:
    return await service.create_signal(session, ctx, company_id, data)


@router.get(
    "/signals/{signal_id}",
    response_model=SignalRead,
    summary="One buying signal",
    responses=ORG_SCOPED_ERRORS,
)
async def get_signal(signal_id: uuid.UUID, ctx: ReadCtx, session: DbSession) -> SignalRead:
    return await service.get_signal(session, ctx.organization_id, signal_id)


@router.post(
    "/signals/{signal_id}/dismiss",
    response_model=SignalRead,
    summary="Dismiss: not relevant or wrong (from active or expired)",
    responses=ORG_SCOPED_ERRORS,
)
async def dismiss_signal(
    signal_id: uuid.UUID, ctx: ReadCtx, session: DbSession, data: SignalAction | None = None
) -> SignalRead:
    return await service.change_status(session, ctx, signal_id, "dismiss", data or SignalAction())


@router.post(
    "/signals/{signal_id}/resolve",
    response_model=SignalRead,
    summary="Resolve: acted on or no longer applies (from active or expired)",
    responses=ORG_SCOPED_ERRORS,
)
async def resolve_signal(
    signal_id: uuid.UUID, ctx: ReadCtx, session: DbSession, data: SignalAction | None = None
) -> SignalRead:
    return await service.change_status(session, ctx, signal_id, "resolve", data or SignalAction())


@router.post(
    "/signals/{signal_id}/reactivate",
    response_model=SignalRead,
    summary="Reactivate a dismissed, resolved or expired signal (renews its expiry)",
    responses=ORG_SCOPED_ERRORS,
)
async def reactivate_signal(
    signal_id: uuid.UUID,
    ctx: ReadCtx,
    session: DbSession,
    data: SignalReactivate | None = None,
) -> SignalRead:
    return await service.change_status(
        session, ctx, signal_id, "reactivate", data or SignalReactivate()
    )


@router.get(
    "/signals/{signal_id}/events",
    response_model=Page[SignalEventRead],
    summary="History of a buying signal (oldest first)",
    responses=ORG_SCOPED_ERRORS,
)
async def list_signal_events(
    signal_id: uuid.UUID, ctx: ReadCtx, session: DbSession, paging: Paging
) -> Page[SignalEventRead]:
    items, total = await service.list_events(session, ctx.organization_id, signal_id, paging)
    return _page(items, total, paging)
