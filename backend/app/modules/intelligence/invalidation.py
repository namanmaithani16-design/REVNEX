"""Stored-priority invalidation for application write paths (Sprint 4E-3b.3).

Every write that changes a priority-v1 input marks the affected stored rows
DIRTY in the SAME transaction, so the priority worker recomputes them and a
stale row is never reported ``current``. Write paths never compute
priorities; they only mark.

Usage (one ``PriorityInvalidation`` per transaction)::

    invalidation = PriorityInvalidation(organization_id)
    await invalidation.watch_currencies(session, old_currency, new_currency)  # BEFORE the change
    ... the business change, engagement refresh, signal detection ...
    invalidation.companies(old_company_id, new_company_id)
    invalidation.opportunities(opportunity_id)
    await invalidation.apply(session)  # LAST step before commit()

LOCKING. ``apply`` uses the store's MARK-ONLY writers (no advisory lock: the
write path never computes, compare-and-swap protects the results), so an API
write never waits for a worker batch that is computing. It must be the LAST
lock-taking step of the transaction: every business-table lock (rows,
engagement and detection advisory locks) is taken before it, and it takes
``company_priorities`` rows, then ``opportunity_priorities`` rows (each
ascending), then fan-out request rows. Two transactions can then only meet in
the priority phase, where every lock is taken in one global order.
Exception: a transaction that DELETES a company or an opportunity calls
``mark`` BEFORE the deletion (the cascade then removes rows already locked)
and ``request_fanouts`` after it.

OPPORTUNITIES are resolved at ``apply`` time to their CURRENT placement: a
company's opportunity marks the company (its group is recomputed with it); an
opportunity without a company marks its orphan row (created pending when open;
an existing row of a closed one is marked so the worker removes it). A
former orphan row of an opportunity that joined a company is marked too, so
it is never reported current. Deleted opportunities need nothing (their rows
are removed by the foreign-key cascade). Callers add the PREVIOUS company of
a moved opportunity or activity themselves.

THRESHOLDS. An opportunity's amount tier uses the p50 / p75 of all OPEN
opportunities of its currency in the organization, so creating, deleting,
closing / re-opening an open opportunity or changing its amount or currency
can change the priority of every opportunity in that currency. The caller
snapshots the effective thresholds of the touched currencies BEFORE the
change (``watch_currencies``); ``apply`` compares them with the values after
it and requests a fan-out (``store.request_fanout``) only for currencies
whose effective thresholds changed. Known limit: two CONCURRENT transactions
that each leave the thresholds unchanged but change them together request no
fan-out; the affected rows are then corrected by their next recompute, at the
latest when they expire (validity is capped at 24 hours).
"""

import uuid
from collections.abc import Iterable
from dataclasses import dataclass, field
from decimal import Decimal

from sqlalchemy import and_, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.companies.models import Company
from app.modules.intelligence import rules, store
from app.modules.intelligence.models import OpportunityPriorityRecord
from app.modules.opportunities.models import Opportunity, OpportunityStatus

_OPEN = OpportunityStatus.OPEN.value
_MIN_AMOUNTS: int = rules.PARAMETERS["amount_min_known_per_currency"]

# The columns the priority loader reads (intelligence/service.py). A change to
# any other column cannot change a stored priority, so it marks nothing.
COMPANY_INPUT_FIELDS = frozenset({"name", "owner_user_id", "lifecycle_stage"})
OPPORTUNITY_INPUT_FIELDS = frozenset(
    {
        "name",
        "company_id",
        "status",
        "probability",
        "amount",
        "currency",
        "expected_close_date",
        "owner_user_id",
    }
)
# Inputs of the amount thresholds (status: only OPEN opportunities count).
THRESHOLD_INPUT_FIELDS = frozenset({"status", "amount", "currency"})
ACTIVITY_INPUT_FIELDS = frozenset(
    {"company_id", "opportunity_id", "occurred_at", "activity_type", "direction"}
)

# Effective thresholds of one currency: (p50, p75), or None when the rules
# ignore them (fewer known amounts than the minimum, or no open amounts).
Effective = tuple[Decimal, Decimal] | None


def touches(changed: Iterable[str], inputs: frozenset[str]) -> bool:
    return not inputs.isdisjoint(changed)


async def effective_thresholds(
    session: AsyncSession, organization_id: uuid.UUID, currencies: Iterable[str]
) -> dict[str, Effective]:
    """One query. The SAME aggregate as ``service.currency_thresholds`` (a
    test compares them), reduced to what the rules actually use."""
    wanted = sorted({c for c in currencies if c})
    if not wanted:
        return {}
    rows = await session.execute(
        select(
            Opportunity.currency,
            func.count(),
            func.percentile_disc(0.5).within_group(Opportunity.amount),
            func.percentile_disc(0.75).within_group(Opportunity.amount),
        )
        .where(
            Opportunity.organization_id == organization_id,
            Opportunity.status == _OPEN,
            Opportunity.amount.is_not(None),
            Opportunity.currency.in_(wanted),
        )
        .group_by(Opportunity.currency)
    )
    found: dict[str, Effective] = {
        currency: (Decimal(p50), Decimal(p75)) if count >= _MIN_AMOUNTS else None
        for currency, count, p50, p75 in rows
    }
    return {currency: found.get(currency) for currency in wanted}


@dataclass
class InvalidationResult:
    companies: dict[uuid.UUID, int] = field(default_factory=dict)
    orphans: dict[uuid.UUID, int] = field(default_factory=dict)
    fanouts: list[str] = field(default_factory=list)


class PriorityInvalidation:
    """Collects what one transaction changed; ``apply`` marks it."""

    def __init__(self, organization_id: uuid.UUID) -> None:
        self.organization_id = organization_id
        self._companies: set[uuid.UUID] = set()
        self._opportunities: set[uuid.UUID] = set()
        self._before: dict[str, Effective] = {}
        self.result = InvalidationResult()

    def companies(self, *company_ids: uuid.UUID | None) -> "PriorityInvalidation":
        self._companies.update(c for c in company_ids if c is not None)
        return self

    def opportunities(self, *opportunity_ids: uuid.UUID | None) -> "PriorityInvalidation":
        self._opportunities.update(o for o in opportunity_ids if o is not None)
        return self

    async def watch_currencies(self, session: AsyncSession, *currencies: str | None) -> None:
        """Snapshot the effective thresholds BEFORE the change (only currencies
        not watched yet in this transaction: the first snapshot is the
        transaction's "before")."""
        new = sorted({c for c in currencies if c and c not in self._before})
        if new:
            self._before.update(await effective_thresholds(session, self.organization_id, new))

    @property
    def pending(self) -> bool:
        return bool(self._companies or self._opportunities or self._before)

    async def apply(self, session: AsyncSession) -> InvalidationResult:
        await self.mark(session)
        await self.request_fanouts(session)
        return self.result

    async def mark(self, session: AsyncSession) -> None:
        """Mark the collected companies and opportunities (the lock order of
        the module docstring). Clears what it marked: safe to call again."""
        org = self.organization_id
        companies = set(self._companies)
        orphans: set[uuid.UUID] = set()
        if self._opportunities:
            priority = OpportunityPriorityRecord
            rows = await session.execute(
                select(
                    Opportunity.id,
                    Opportunity.company_id,
                    Opportunity.status,
                    priority.id.is_not(None),
                    priority.company_id,
                )
                .outerjoin(
                    priority,
                    and_(
                        priority.organization_id == Opportunity.organization_id,
                        priority.opportunity_id == Opportunity.id,
                    ),
                )
                .where(
                    Opportunity.organization_id == org,
                    Opportunity.id.in_(sorted(self._opportunities, key=str)),
                )
            )
            for opportunity_id, company_id, status, has_row, row_company in rows:
                if company_id is not None:
                    companies.add(company_id)
                    if has_row and row_company is None:
                        orphans.add(opportunity_id)  # a stale orphan row of a former orphan
                elif status == _OPEN or has_row:
                    orphans.add(opportunity_id)
        if companies:
            # Only companies that still exist in this organization (a row
            # cannot be created for a deleted one; Row-Level Security applies).
            existing = await session.scalars(
                select(Company.id).where(
                    Company.organization_id == org, Company.id.in_(sorted(companies, key=str))
                )
            )
            marked = await store.mark_companies_dirty(session, org, list(existing))
            self.result.companies.update(marked)
        if orphans:
            self.result.orphans.update(await store.mark_orphans_dirty(session, org, orphans))
        self._companies.clear()
        self._opportunities.clear()

    async def request_fanouts(self, session: AsyncSession) -> None:
        """Request a fan-out for every watched currency whose EFFECTIVE
        thresholds changed. Clears the watch."""
        if not self._before:
            return
        after = await effective_thresholds(session, self.organization_id, self._before)
        for currency in sorted(self._before):
            if after.get(currency) != self._before[currency]:
                await store.request_fanout(session, self.organization_id, currency)
                self.result.fanouts.append(currency)
        self._before.clear()
