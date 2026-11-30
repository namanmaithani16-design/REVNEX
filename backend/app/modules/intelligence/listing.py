"""Stored priorities in the company / opportunity LIST endpoints (Sprint
4E-3b.3, Phase B). Read-only: the read path never marks or computes.

* ``priority`` on a list item is shown only to callers who may read
  companies, opportunities AND signals (as the live priority endpoints);
  otherwise it is null, and ``sort=priority`` is refused (403).
* ``freshness`` is always present (``current`` / ``dirty`` / ``expired`` /
  ``pending`` / ``outdated_model`` / ``missing``). Metrics are returned only
  for current / dirty / expired (the LAST stored values for the latter two,
  labelled as such); pending, missing and outdated_model carry none, so a
  stale or foreign-model value is never presented as valid.
* Closed opportunities have ``priority: null`` (only open ones are prioritized).
* ``sort=priority``: first every row with a result of the current model
  (current, dirty, expired) in the stored ranking order (exactly the rules'
  order; ``-priority`` reverses it), then the rest by name, then id.
* One batch query per page for the priorities (no N+1); RLS and an explicit
  organization filter on every table.
"""

import uuid
from collections.abc import Sequence
from datetime import datetime
from typing import Any

from sqlalchemy import ColumnElement, Select, and_, case, or_, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased

from app.modules.companies.models import Company
from app.modules.intelligence import store
from app.modules.intelligence.models import CompanyPriorityRecord, OpportunityPriorityRecord
from app.modules.intelligence.schemas import (
    StoredCompanyPriorityRead,
    StoredOpportunityPriorityRead,
)
from app.modules.opportunities.models import Opportunity, OpportunityStatus
from app.modules.organizations.dependencies import OrganizationContext
from app.modules.organizations.permissions import Permission

PRIORITY_PERMISSIONS = (
    Permission.COMPANIES_READ,
    Permission.OPPORTUNITIES_READ,
    Permission.SIGNALS_READ,
)
PRIORITY_SORTS = frozenset({"priority", "-priority"})
MISSING = "missing"
_WITH_METRICS = frozenset(
    {store.Freshness.CURRENT.value, store.Freshness.DIRTY.value, store.Freshness.EXPIRED.value}
)
_C = CompanyPriorityRecord.__table__
_O = OpportunityPriorityRecord.__table__
_OPEN = OpportunityStatus.OPEN.value


def can_read_priority(ctx: OrganizationContext) -> bool:
    return all(ctx.can(permission) for permission in PRIORITY_PERMISSIONS)


def require_priority_sort(ctx: OrganizationContext) -> None:
    for permission in PRIORITY_PERMISSIONS:
        ctx.require(permission)


def _ranked(freshness: ColumnElement[str]) -> ColumnElement[int]:
    return case((freshness.in_(sorted(_WITH_METRICS)), 0), else_=1)


def _order(
    query: Select[Any],
    freshness: ColumnElement[str],
    table: Any,
    columns: Sequence[str],
    *,
    descending: bool,
    name: Any,
    tiebreak: Any,
) -> Select[Any]:
    ranks = [table.c[column] for column in columns]
    return query.order_by(
        _ranked(freshness),
        *(column.desc() if descending else column.asc() for column in ranks),
        name,
        tiebreak,
    )


def order_companies(query: Select[Any], sort: str, now: datetime) -> Select[Any]:
    """LEFT JOIN on the unique ``(organization_id, company_id)``: never
    duplicates a company, so pagination and ``total`` are unchanged."""
    joined = query.outerjoin(
        _C, and_(_C.c.organization_id == Company.organization_id, _C.c.company_id == Company.id)
    )
    return _order(
        joined,
        store.company_freshness_sql(now),
        _C,
        store.COMPANY_RANK_ORDER,
        descending=sort.startswith("-"),
        name=Company.name,
        tiebreak=Company.id,
    )


def order_opportunities(query: Select[Any], sort: str, now: datetime) -> Select[Any]:
    company = aliased(_C)
    joined = query.outerjoin(
        _O,
        and_(
            _O.c.organization_id == Opportunity.organization_id,
            _O.c.opportunity_id == Opportunity.id,
        ),
    ).outerjoin(
        company,
        and_(
            company.c.organization_id == _O.c.organization_id,
            company.c.company_id == _O.c.company_id,
        ),
    )
    freshness = case(
        (Opportunity.status != _OPEN, MISSING),  # closed: never ranked
        else_=store.opportunity_freshness_sql(now, company=company),
    )
    return _order(
        joined,
        freshness,
        _O,
        store.OPPORTUNITY_RANK_ORDER,
        descending=sort.startswith("-"),
        name=Opportunity.name,
        tiebreak=Opportunity.id,
    )


def _metrics(row: Any, names: Sequence[str]) -> dict[str, Any]:
    if row.freshness not in _WITH_METRICS:
        return {}
    return {name: getattr(row, name) for name in names}


_COMMON = ("evaluated_at", "valid_until", "tier", "urgency", "importance", "confidence")


async def company_priorities(
    session: AsyncSession,
    organization_id: uuid.UUID,
    company_ids: Sequence[uuid.UUID],
    now: datetime,
) -> dict[uuid.UUID, StoredCompanyPriorityRead]:
    """One query for the page's companies; a company without a row is ``missing``."""
    found: dict[uuid.UUID, StoredCompanyPriorityRead] = {}
    if company_ids:
        rows = await session.execute(
            select(
                _C.c.company_id,
                _C.c.failed_attempts,
                *(_C.c[name] for name in (*_COMMON, "engagement_level", "engagement_score")),
                store.company_freshness_sql(now).label("freshness"),
            ).where(_C.c.organization_id == organization_id, _C.c.company_id.in_(company_ids))
        )
        for row in rows:
            found[row.company_id] = StoredCompanyPriorityRead(
                freshness=row.freshness,
                refresh_failing=row.failed_attempts > 0,
                **_metrics(row, (*_COMMON, "engagement_level", "engagement_score")),
            )
    missing = StoredCompanyPriorityRead(freshness=MISSING, refresh_failing=False)
    return {company_id: found.get(company_id, missing) for company_id in company_ids}


async def opportunity_priorities(
    session: AsyncSession,
    organization_id: uuid.UUID,
    opportunities: Sequence[Opportunity],
    now: datetime,
) -> dict[uuid.UUID, StoredOpportunityPriorityRead | None]:
    """One query for the page's OPEN opportunities (closed ones: None). A
    group row is only as fresh as its company's row (``opportunity_freshness_sql``)."""
    open_ids = [o.id for o in opportunities if o.status == _OPEN]
    found: dict[uuid.UUID, StoredOpportunityPriorityRead] = {}
    if open_ids:
        company = aliased(_C)
        rows = await session.execute(
            select(
                _O.c.opportunity_id,
                or_(
                    _O.c.failed_attempts > 0,
                    and_(_O.c.company_id.is_not(None), company.c.failed_attempts > 0),
                ).label("failing"),
                *(_O.c[name] for name in _COMMON),
                store.opportunity_freshness_sql(now, company=company).label("freshness"),
            )
            .outerjoin(
                company,
                and_(
                    company.c.organization_id == _O.c.organization_id,
                    company.c.company_id == _O.c.company_id,
                ),
            )
            .where(_O.c.organization_id == organization_id, _O.c.opportunity_id.in_(open_ids))
        )
        for row in rows:
            found[row.opportunity_id] = StoredOpportunityPriorityRead(
                freshness=row.freshness,
                refresh_failing=bool(row.failing),
                **_metrics(row, _COMMON),
            )
    missing = StoredOpportunityPriorityRead(freshness=MISSING, refresh_failing=False)
    return {o.id: (found.get(o.id, missing) if o.status == _OPEN else None) for o in opportunities}
