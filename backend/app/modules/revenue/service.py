"""Revenue intelligence (Sprint 4D-1): deterministic aggregates over opportunities.

Rules (see docs/revenue.md):
* Source: the ``opportunities`` table only, each row counted once (never the
  legacy ``external_objects`` staging table, never ``companies.annual_revenue``).
* Grouped by currency. Different currencies are never added together and no
  exchange rate is ever applied. A NULL currency is "unknown": counted, never
  summed, never assumed.
* Exact arithmetic: PostgreSQL NUMERIC sums, Python ``Decimal``; no floats.
* ``status`` decides open / won / lost (never the stage label). Won and lost
  are filtered by ``actual_close_date``; rows without one appear only in
  all-time figures and are counted.
* Weighted pipeline: open amount x probability / 100, only where BOTH are
  known; the sum is rounded once (half up) to cents.

All queries filter on the caller's organization (and RLS applies).
"""

import uuid
from datetime import date
from decimal import ROUND_HALF_UP, Decimal
from typing import Any

from fastapi import status as http_status
from sqlalchemy import ColumnElement, and_, func, or_, select, true
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import AppError
from app.modules.companies.models import Company
from app.modules.opportunities.models import Opportunity, OpportunityStatus
from app.modules.revenue.schemas import (
    ClosedTotals,
    CompanyRevenueRow,
    CurrencyRevenue,
    Period,
    PipelineByStage,
    RevenueByCompany,
    RevenueSummary,
    StageRow,
    StatusTotals,
    UnknownCurrency,
    UnknownCurrencyClosed,
    UnknownCurrencyStatus,
    WeightedPipeline,
    WithoutCompany,
)
from app.schemas.common import PageParams

CENT = Decimal("0.01")
ZERO = Decimal("0.00")
MAX_STAGE_ROWS = 500

_OPEN = OpportunityStatus.OPEN.value
_WON = OpportunityStatus.WON.value
_LOST = OpportunityStatus.LOST.value


def _money(value: Decimal | None) -> Decimal:
    return (value if value is not None else ZERO).quantize(CENT, rounding=ROUND_HALF_UP)


def _closed_in_period(period: Period) -> ColumnElement[bool]:
    """True for rows whose actual close date lies in the period (NULL dates never match)."""
    conditions: list[ColumnElement[bool]] = []
    if period.closed_from is not None:
        conditions.append(Opportunity.actual_close_date >= period.closed_from)
    if period.closed_to is not None:
        conditions.append(Opportunity.actual_close_date <= period.closed_to)
    return and_(true(), *conditions)


def _period_applies(period: Period) -> bool:
    return period.closed_from is not None or period.closed_to is not None


def _in_scope(period: Period) -> ColumnElement[bool]:
    """Open rows always count; won/lost rows only inside the period (if any)."""
    if not _period_applies(period):
        return true()
    return or_(Opportunity.status == _OPEN, _closed_in_period(period))


def _scoped(organization_id: uuid.UUID, company_id: uuid.UUID | None) -> list[Any]:
    filters: list[Any] = [Opportunity.organization_id == organization_id]
    if company_id is not None:
        filters.append(Opportunity.company_id == company_id)
    return filters


async def revenue_summary(
    session: AsyncSession,
    organization_id: uuid.UUID,
    *,
    period: Period,
    company_id: uuid.UUID | None = None,
) -> RevenueSummary:
    in_scope = _in_scope(period)
    has_amount = Opportunity.amount.is_not(None)
    weighted = and_(has_amount, Opportunity.probability.is_not(None))
    rows = await session.execute(
        select(
            Opportunity.status,
            Opportunity.currency,
            func.count().filter(in_scope),
            func.count().filter(in_scope, has_amount),
            func.sum(Opportunity.amount).filter(in_scope),
            func.count().filter(Opportunity.actual_close_date.is_(None)),
            # Exact: NUMERIC(18,2) x NUMERIC(5,2) has scale 4; divided by 100 in Python.
            func.sum(Opportunity.amount * Opportunity.probability).filter(weighted),
            func.count().filter(weighted),
            func.count().filter(has_amount, Opportunity.probability.is_(None)),
        )
        .where(*_scoped(organization_id, company_id))
        .group_by(Opportunity.status, Opportunity.currency)
    )

    by_currency: dict[str, dict[str, Any]] = {}
    unknown = {
        status: {"count": 0, "with_amount": 0, "without_close_date": 0}
        for status in (_OPEN, _WON, _LOST)
    }
    for status, currency, count, with_amount, amount, no_close, w_sum, w_count, w_noprob in rows:
        if currency is None:
            bucket = unknown[status]
            bucket["count"] += count
            bucket["with_amount"] += with_amount
            bucket["without_close_date"] += no_close if status != _OPEN else 0
            continue
        entry = by_currency.setdefault(currency, {})
        entry[status] = {
            "count": count,
            "amount": _money(amount),
            "without_amount": count - with_amount,
            "without_close_date": no_close if status != _OPEN else 0,
        }
        if status == _OPEN:
            entry["weighted"] = WeightedPipeline(
                amount=_money((w_sum / 100) if w_sum is not None else None),
                included_count=w_count,
                excluded_missing_probability=w_noprob,
                excluded_missing_amount=count - with_amount,
            )

    def closed(entry: dict[str, Any], status: str) -> ClosedTotals:
        values = entry.get(status)
        if values is None:
            return ClosedTotals(count=0, amount=ZERO, without_amount=0, without_close_date=0)
        return ClosedTotals(**values)

    currencies = []
    for currency in sorted(by_currency):
        entry = by_currency[currency]
        open_values = entry.get(_OPEN)
        currencies.append(
            CurrencyRevenue(
                currency=currency,
                open=StatusTotals(
                    count=open_values["count"] if open_values else 0,
                    amount=open_values["amount"] if open_values else ZERO,
                    without_amount=open_values["without_amount"] if open_values else 0,
                ),
                weighted_open=entry.get("weighted")
                or WeightedPipeline(
                    amount=ZERO,
                    included_count=0,
                    excluded_missing_probability=0,
                    excluded_missing_amount=0,
                ),
                won=closed(entry, _WON),
                lost=closed(entry, _LOST),
            )
        )
    return RevenueSummary(
        currencies=currencies,
        unknown_currency=UnknownCurrency(
            open=UnknownCurrencyStatus(
                count=unknown[_OPEN]["count"], with_amount=unknown[_OPEN]["with_amount"]
            ),
            won=UnknownCurrencyClosed(**unknown[_WON]),
            lost=UnknownCurrencyClosed(**unknown[_LOST]),
        ),
        period=period,
        company_id=company_id,
    )


async def pipeline_by_stage(
    session: AsyncSession,
    organization_id: uuid.UUID,
    *,
    currency: str | None = None,
    company_id: uuid.UUID | None = None,
) -> PipelineByStage:
    filters = [*_scoped(organization_id, company_id), Opportunity.status == _OPEN]
    if currency is not None:
        filters.append(Opportunity.currency == currency)
    rows = (
        await session.execute(
            select(
                Opportunity.pipeline,
                Opportunity.stage,
                Opportunity.currency,
                func.count(),
                func.count(Opportunity.amount),
                func.sum(Opportunity.amount),
            )
            .where(*filters)
            .group_by(Opportunity.pipeline, Opportunity.stage, Opportunity.currency)
            .order_by(
                Opportunity.pipeline.asc().nulls_last(),
                Opportunity.stage.asc().nulls_last(),
                Opportunity.currency.asc().nulls_last(),
            )
            .limit(MAX_STAGE_ROWS + 1)
        )
    ).all()
    items = [
        StageRow(
            pipeline=pipeline,
            stage=stage,
            currency=row_currency,
            count=count,
            with_amount=with_amount,
            # Unknown currency: never summed.
            amount=_money(amount) if row_currency is not None else None,
        )
        for pipeline, stage, row_currency, count, with_amount, amount in rows[:MAX_STAGE_ROWS]
    ]
    return PipelineByStage(items=items, truncated=len(rows) > MAX_STAGE_ROWS)


async def revenue_by_company(
    session: AsyncSession,
    organization_id: uuid.UUID,
    *,
    currency: str,
    status: OpportunityStatus,
    period: Period,
    paging: PageParams,
) -> RevenueByCompany:
    filters: list[Any] = [
        Opportunity.organization_id == organization_id,
        Opportunity.currency == currency,
        Opportunity.status == status.value,
    ]
    if status is not OpportunityStatus.OPEN and _period_applies(period):
        filters.append(_closed_in_period(period))

    amount = func.coalesce(func.sum(Opportunity.amount), 0)
    grouped = (
        select(
            Company.id,
            Company.name,
            func.count().label("count"),
            amount.label("amount"),
            func.count(Opportunity.amount).label("with_amount"),
        )
        .join(
            Company,
            and_(
                Company.organization_id == Opportunity.organization_id,
                Company.id == Opportunity.company_id,
            ),
        )
        .where(*filters)
        .group_by(Company.id, Company.name)
    )
    total = await session.scalar(select(func.count()).select_from(grouped.subquery()))
    rows = await session.execute(
        grouped.order_by(amount.desc(), Company.name, Company.id)
        .limit(paging.page_size)
        .offset(paging.offset)
    )
    orphans = (
        await session.execute(
            select(func.count(), func.sum(Opportunity.amount)).where(
                *filters, Opportunity.company_id.is_(None)
            )
        )
    ).one()
    return RevenueByCompany(
        currency=currency,
        status=status.value,
        period=period,
        items=[
            CompanyRevenueRow(
                company_id=company_id,
                company_name=name,
                count=count,
                amount=_money(company_amount),
                without_amount=count - with_amount,
            )
            for company_id, name, count, company_amount, with_amount in rows
        ],
        total=int(total or 0),
        page=paging.page,
        page_size=paging.page_size,
        without_company=WithoutCompany(count=int(orphans[0] or 0), amount=_money(orphans[1])),
    )


def validate_period(closed_from: date | None, closed_to: date | None) -> Period:
    if closed_from is not None and closed_to is not None and closed_from > closed_to:
        raise AppError(
            "closed_from must be on or before closed_to.", code="invalid_period"
        ).with_status(http_status.HTTP_422_UNPROCESSABLE_CONTENT)
    return Period(closed_from=closed_from, closed_to=closed_to)
