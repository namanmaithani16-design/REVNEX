"""Intelligence service (Sprint 4E-2, shared loader Sprint 4E-3a).

A read-side composition layer. It fetches already-stored facts (companies,
open opportunities, effective buying signals, the latest engagement-v1
snapshot, activity dates, per-currency amount thresholds) with a FIXED number
of set-based queries, groups them per company in Python, converts them into
the pure input dataclasses of ``rules.py`` and calls the rules. It never
writes and never recomputes engagement for prioritization (the latest
snapshot is the input; the company detail also returns a fresh engagement-v1
computation, labelled, for comparison only).

Every query filters on the caller's organization explicitly AND runs in the
caller's tenant session (Row-Level Security). One ``now`` per request is
passed through the whole evaluation.

Shared loader ``load_intelligence_facts`` (organization-wide, narrowed to one
company with ``company_id``, or to the SETS ``company_ids`` / ``orphan_ids``
of a worker batch, Sprint 4E-3b.2). Always exactly SEVEN queries, whatever the
number of companies, opportunities, signals or activities (no N+1):
  L1 companies                         (id, name, owner, lifecycle)
  L2 open opportunities                (the columns the rules use)
  L3 last completed AND next future activity per open opportunity (GROUP BY)
  L4 latest engagement-v1 snapshot per company     (DISTINCT ON)
  L5 effective signals                 (active and not expired at ``now``)
  L6 activity facts (+ next future activity) per company (GROUP BY + FILTER)
  L7 amount thresholds per currency    (percentile_disc over ALL open
                                        opportunities of the organization)
The detail endpoints use the same loader with ``company_id``, so a company is
always evaluated from identical facts whichever endpoint asks. The future
activities are returned separately (``OrganizationFacts.upcoming``) for
``validity.next_change_at``; they never enter the rules' inputs.
"""

import uuid
from collections import defaultdict
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from decimal import Decimal
from typing import Any

from fastapi import status as http_status
from sqlalchemy import ColumnElement, and_, case, func, or_, select
from sqlalchemy.dialects.postgresql import distinct_on
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import AppError, NotFoundError
from app.modules.activities.models import Activity
from app.modules.companies.models import Company
from app.modules.engagement.models import EngagementSnapshot
from app.modules.engagement.scoring import MODEL_VERSION as ENGAGEMENT_MODEL
from app.modules.engagement.service import compute as compute_engagement
from app.modules.intelligence import rules
from app.modules.intelligence.schemas import (
    CompanyPriorityRead,
    FreshEngagementRead,
    OpportunityPriorityRead,
    company_read,
    opportunity_read,
)
from app.modules.opportunities.models import Opportunity, OpportunityStatus
from app.modules.opportunities.service import get_opportunity
from app.modules.organizations.dependencies import OrganizationContext
from app.modules.signals.models import BuyingSignal, SignalStatus

_COUNTED = ("call", "meeting", "email")  # notes never count (plan section E)
_WINDOW = timedelta(days=rules.PARAMETERS["engagement_window_days"])
_OPEN = OpportunityStatus.OPEN.value


@dataclass(frozen=True, slots=True)
class CompanyContext:
    """Everything the rules need for one company."""

    company: rules.CompanyFacts
    snapshot: rules.SnapshotFacts | None
    signals: tuple[rules.SignalFacts, ...]  # this company's effective signals only
    opportunities: tuple[rules.OpportunityFacts, ...]  # its OPEN opportunities
    activity: rules.ActivityFacts
    thresholds: dict[str, rules.CurrencyThresholds]  # the currencies of its opportunities


@dataclass(frozen=True, slots=True)
class UpcomingFacts:
    """When a loader "done" filter (``occurred_at <= now``) will START counting
    a future activity (Sprint 4E-3b.2, input of ``validity.next_change_at``):
    the earliest counted activity (call / meeting / email) with
    ``occurred_at > now`` per loaded company (by ``activities.company_id``) and
    per loaded open opportunity (by ``activities.opportunity_id``). Kept OUT of
    ``CompanyContext`` so the rules' inputs are unchanged."""

    next_company_activity_at: dict[uuid.UUID, datetime] = field(default_factory=dict)
    next_opportunity_activity_at: dict[uuid.UUID, datetime] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class OrganizationFacts:
    """Result of the shared loader."""

    contexts: dict[uuid.UUID, CompanyContext]  # one per company in scope, keyed by id
    # Open opportunities without a company (organization-wide loads, or the
    # requested ``orphan_ids``), and the effective signals linked to each.
    orphan_opportunities: tuple[rules.OpportunityFacts, ...] = ()
    orphan_signals: dict[uuid.UUID, tuple[rules.SignalFacts, ...]] = field(default_factory=dict)
    thresholds: dict[str, rules.CurrencyThresholds] = field(default_factory=dict)
    upcoming: UpcomingFacts = field(default_factory=UpcomingFacts)


@dataclass(frozen=True, slots=True)
class _Scope:
    """What one load covers: the whole organization (nothing set), ONE company
    (``company_id``, the detail endpoints) or explicit SETS (``company_ids``
    and / or ``orphan_ids``, the worker's batches; missing ids are absent)."""

    company_id: uuid.UUID | None = None
    company_ids: tuple[uuid.UUID, ...] | None = None
    orphan_ids: tuple[uuid.UUID, ...] | None = None

    @property
    def is_set(self) -> bool:
        return self.company_ids is not None or self.orphan_ids is not None


# --- row conversion --------------------------------------------------------------------------


def _inbound_time(raw: str | None) -> datetime | None:
    """Parse ``evidence.latest_at`` of an inbound_interest signal. ``raw`` is
    only ever the JSON STRING value (see ``_INBOUND_LATEST_AT``); anything else
    (missing key, number, other signal type) arrives as None."""
    if raw is None:
        return None
    try:
        parsed = datetime.fromisoformat(raw)
    except ValueError:
        return None
    return parsed if parsed.tzinfo is not None else None


def _signal_facts(row: Any) -> rules.SignalFacts:
    return rules.SignalFacts(
        id=row.id,
        company_id=row.company_id,
        opportunity_id=row.opportunity_id,
        source=row.source,
        signal_type=row.signal_type,
        severity=row.severity,
        confidence=row.confidence,
        status=row.status,
        observed_at=row.observed_at,
        expires_at=row.expires_at,
        last_observed_at=row.last_observed_at,
        latest_inbound_at=_inbound_time(row.inbound_latest_at),
    )


def _opportunity_columns() -> tuple[Any, ...]:
    return (
        Opportunity.id,
        Opportunity.name,
        Opportunity.company_id,
        Opportunity.status,
        Opportunity.probability,
        Opportunity.amount,
        Opportunity.currency,
        Opportunity.expected_close_date,
        Opportunity.owner_user_id,
    )


def _opportunity_facts(
    row: Any, last_activity: dict[uuid.UUID, datetime]
) -> rules.OpportunityFacts:
    return rules.OpportunityFacts(
        id=row.id,
        name=row.name,
        company_id=row.company_id,
        status=row.status,
        probability=row.probability,
        amount=row.amount,
        currency=row.currency,
        expected_close_date=row.expected_close_date,
        owner_user_id=row.owner_user_id,
        last_activity_at=last_activity.get(row.id),
    )


# --- set-based queries -----------------------------------------------------------------------


# The rules read ONE evidence value: ``latest_at`` of inbound_interest signals.
# Only that value is transferred (not the whole evidence document), and only
# when it is a JSON string; ``->>`` would also turn a number into text, which
# the previous Python parsing ignored, hence the jsonb_typeof guard. The
# ``evidence_is_object`` CHECK guarantees ``evidence`` is an object, so a
# missing key gives NULL exactly as ``dict.get`` gave None.
_LATEST_AT = BuyingSignal.evidence["latest_at"]
_INBOUND_LATEST_AT = case(
    (
        and_(
            BuyingSignal.signal_type == "inbound_interest",
            func.jsonb_typeof(_LATEST_AT) == "string",
        ),
        _LATEST_AT.astext,
    ),
    else_=None,
).label("inbound_latest_at")

_SIGNAL_COLUMNS = (
    BuyingSignal.id,
    BuyingSignal.company_id,
    BuyingSignal.opportunity_id,
    BuyingSignal.source,
    BuyingSignal.signal_type,
    BuyingSignal.severity,
    BuyingSignal.confidence,
    BuyingSignal.status,
    BuyingSignal.observed_at,
    BuyingSignal.expires_at,
    BuyingSignal.last_observed_at,
    _INBOUND_LATEST_AT,
)


async def _effective_signals(
    session: AsyncSession,
    organization_id: uuid.UUID,
    now: datetime,
    *,
    company_id: uuid.UUID | None = None,
    opportunity_id: uuid.UUID | None = None,
    company_ids: Sequence[uuid.UUID] | None = None,
    orphan_ids: Sequence[uuid.UUID] | None = None,
) -> tuple[rules.SignalFacts, ...]:
    """Active and not expired at ``now``; optionally one company or one
    opportunity, or the SETS of a batch: the companies' signals plus the
    signals linked to the orphan opportunities."""
    query = select(*_SIGNAL_COLUMNS).where(
        BuyingSignal.organization_id == organization_id,
        BuyingSignal.status == SignalStatus.ACTIVE.value,
        or_(BuyingSignal.expires_at.is_(None), BuyingSignal.expires_at > now),
    )
    if company_id is not None:
        query = query.where(BuyingSignal.company_id == company_id)
    if opportunity_id is not None:
        query = query.where(BuyingSignal.opportunity_id == opportunity_id)
    if company_ids is not None or orphan_ids is not None:
        query = query.where(
            or_(
                BuyingSignal.company_id.in_(company_ids or ()),
                BuyingSignal.opportunity_id.in_(orphan_ids or ()),
            )
        )
    rows = await session.execute(query.order_by(BuyingSignal.id))
    return tuple(_signal_facts(r) for r in rows)


def _open_opportunity_scope(
    organization_id: uuid.UUID, company_id: uuid.UUID | None, scope: _Scope | None = None
) -> list[ColumnElement[bool]]:
    conditions: list[ColumnElement[bool]] = [
        Opportunity.organization_id == organization_id,
        Opportunity.status == _OPEN,
    ]
    if company_id is not None:
        conditions.append(Opportunity.company_id == company_id)
    if scope is not None and scope.is_set:
        # The batch: the companies' open opportunities and the requested
        # orphans (open, without company). Empty sets match nothing.
        conditions.append(
            or_(
                Opportunity.company_id.in_(scope.company_ids or ()),
                and_(
                    Opportunity.company_id.is_(None),
                    Opportunity.id.in_(scope.orphan_ids or ()),
                ),
            )
        )
    return conditions


async def _activity_by_opportunity(
    session: AsyncSession,
    organization_id: uuid.UUID,
    now: datetime,
    *,
    company_id: uuid.UUID | None = None,
    opportunity_ids: Sequence[uuid.UUID] | None = None,
    scope: _Scope | None = None,
) -> tuple[dict[uuid.UUID, datetime], dict[uuid.UUID, datetime]]:
    """ONE query per open opportunity: the latest COMPLETED call / meeting /
    email (``occurred_at <= now``) and the earliest FUTURE one
    (``occurred_at > now``). The opportunities are selected in SQL, not
    passed as a long id list. Returns (last, next); absent = none."""
    if opportunity_ids is not None:
        target: Any = Activity.opportunity_id.in_(opportunity_ids)
    else:
        target = Activity.opportunity_id.in_(
            select(Opportunity.id).where(
                *_open_opportunity_scope(organization_id, company_id, scope)
            )
        )
    rows = await session.execute(
        select(
            Activity.opportunity_id,
            func.max(Activity.occurred_at).filter(Activity.occurred_at <= now),
            func.min(Activity.occurred_at).filter(Activity.occurred_at > now),
        )
        .where(
            Activity.organization_id == organization_id,
            target,
            Activity.activity_type.in_(_COUNTED),
        )
        .group_by(Activity.opportunity_id)
    )
    last: dict[uuid.UUID, datetime] = {}
    upcoming: dict[uuid.UUID, datetime] = {}
    for opportunity_id, done, future in rows:
        if opportunity_id is None:
            continue
        if done is not None:
            last[opportunity_id] = done
        if future is not None:
            upcoming[opportunity_id] = future
    return last, upcoming


async def _last_activity_by_opportunity(
    session: AsyncSession,
    organization_id: uuid.UUID,
    now: datetime,
    *,
    company_id: uuid.UUID | None = None,
    opportunity_ids: Sequence[uuid.UUID] | None = None,
) -> dict[uuid.UUID, datetime]:
    """Latest COMPLETED call / meeting / email per open opportunity (the
    orphan detail path; same query as the loader's L3)."""
    last, _ = await _activity_by_opportunity(
        session, organization_id, now, company_id=company_id, opportunity_ids=opportunity_ids
    )
    return last


async def _latest_snapshots(
    session: AsyncSession,
    organization_id: uuid.UUID,
    company_id: uuid.UUID | None,
    scope: _Scope | None = None,
) -> dict[uuid.UUID, rules.SnapshotFacts]:
    """Latest engagement-v1 snapshot per company (DISTINCT ON)."""
    query = select(
        EngagementSnapshot.company_id,
        EngagementSnapshot.id,
        EngagementSnapshot.status,
        EngagementSnapshot.score,
        EngagementSnapshot.category,
        EngagementSnapshot.coverage,
        EngagementSnapshot.computed_at,
        EngagementSnapshot.as_of,
    ).where(
        EngagementSnapshot.organization_id == organization_id,
        EngagementSnapshot.model_version == ENGAGEMENT_MODEL,
    )
    if company_id is not None:
        query = query.where(EngagementSnapshot.company_id == company_id)
    if scope is not None and scope.is_set:
        query = query.where(EngagementSnapshot.company_id.in_(scope.company_ids or ()))
    rows = await session.execute(
        query.ext(distinct_on(EngagementSnapshot.company_id)).order_by(
            EngagementSnapshot.company_id,
            EngagementSnapshot.computed_at.desc(),
            EngagementSnapshot.id.desc(),
        )
    )
    result: dict[uuid.UUID, rules.SnapshotFacts] = {}
    for row in rows:
        confidence = (row.coverage or {}).get("confidence")
        result[row.company_id] = rules.SnapshotFacts(
            id=row.id,
            status=row.status,
            score=row.score,
            category=row.category,
            confidence=confidence if isinstance(confidence, str) else None,
            computed_at=row.computed_at,
            as_of=row.as_of,
        )
    return result


async def _activity_facts_by_company(
    session: AsyncSession,
    organization_id: uuid.UUID,
    now: datetime,
    company_id: uuid.UUID | None,
    scope: _Scope | None = None,
) -> tuple[dict[uuid.UUID, rules.ActivityFacts], dict[uuid.UUID, datetime]]:
    """One GROUP BY company_id with FILTER aggregates (calls, meetings, emails;
    notes never count). Companies without activities get empty facts. Also
    returns the earliest FUTURE counted activity per company (upcoming)."""
    counted = Activity.activity_type.in_(_COUNTED)
    done = Activity.occurred_at <= now
    meeting = Activity.activity_type == "meeting"
    query = (
        select(
            Activity.company_id,
            func.max(Activity.occurred_at).filter(counted, done),
            func.max(Activity.occurred_at).filter(
                Activity.activity_type.in_(("call", "email")),
                Activity.direction == "outbound",
                done,
            ),
            func.max(Activity.occurred_at).filter(meeting, done),
            func.min(Activity.occurred_at).filter(meeting, Activity.occurred_at > now),
            func.count().filter(counted, done, Activity.occurred_at > now - _WINDOW),
            func.min(Activity.occurred_at).filter(counted, Activity.occurred_at > now),
        )
        .where(Activity.organization_id == organization_id, Activity.company_id.is_not(None))
        .group_by(Activity.company_id)
    )
    if company_id is not None:
        query = query.where(Activity.company_id == company_id)
    if scope is not None and scope.is_set:
        query = query.where(Activity.company_id.in_(scope.company_ids or ()))
    facts: dict[uuid.UUID, rules.ActivityFacts] = {}
    upcoming: dict[uuid.UUID, datetime] = {}
    for row in await session.execute(query):
        if row[0] is None:  # excluded by the WHERE clause; keeps the type exact
            continue
        facts[row[0]] = rules.ActivityFacts(
            last_completed_at=row[1],
            last_outbound_at=row[2],
            last_meeting_at=row[3],
            next_meeting_at=row[4],
            has_counted_activity_in_window=bool(row[5]),
        )
        if row[6] is not None:
            upcoming[row[0]] = row[6]
    return facts, upcoming


async def currency_thresholds(
    session: AsyncSession, organization_id: uuid.UUID, currencies: Iterable[str] | None = None
) -> dict[str, rules.CurrencyThresholds]:
    """p50 / p75 of the amounts of ALL open opportunities of the organization,
    per currency (``currencies`` narrows WHICH currencies, never which
    opportunities count). Always one query. The rules apply the minimum-count
    requirement; percentile_disc returns an existing amount (exact)."""
    query = select(
        Opportunity.currency,
        func.count(),
        func.percentile_disc(0.5).within_group(Opportunity.amount),
        func.percentile_disc(0.75).within_group(Opportunity.amount),
    ).where(
        Opportunity.organization_id == organization_id,
        Opportunity.status == _OPEN,
        Opportunity.amount.is_not(None),
        Opportunity.currency.is_not(None),
    )
    if currencies is not None:
        query = query.where(Opportunity.currency.in_(sorted({c for c in currencies if c})))
    rows = await session.execute(query.group_by(Opportunity.currency))
    return {
        currency: rules.CurrencyThresholds(currency, count, Decimal(p50), Decimal(p75))
        for currency, count, p50, p75 in rows
    }


# --- the shared loader -------------------------------------------------------------------------


async def load_intelligence_facts(
    session: AsyncSession,
    organization_id: uuid.UUID,
    now: datetime,
    *,
    company_id: uuid.UUID | None = None,
    company_ids: Sequence[uuid.UUID] | None = None,
    orphan_ids: Sequence[uuid.UUID] | None = None,
) -> OrganizationFacts:
    """L1-L7 for the whole organization, for ONE company (``company_id``; 404
    when it is not in the organization), or for SETS (``company_ids`` and / or
    ``orphan_ids``: a worker batch; ids not found are simply absent, and only
    the requested open orphans are loaded). Always seven queries. Grouping
    happens in Python so every company receives only its own signals,
    opportunities and activity. ``upcoming`` holds the future-activity facts
    ``validity.next_change_at`` needs."""
    scope = _Scope(
        company_id=company_id,
        company_ids=None if company_ids is None else tuple(company_ids),
        orphan_ids=None if orphan_ids is None else tuple(orphan_ids),
    )
    if company_id is not None and scope.is_set:
        raise ValueError("company_id cannot be combined with company_ids / orphan_ids")
    company_query = select(
        Company.id, Company.name, Company.owner_user_id, Company.lifecycle_stage
    ).where(Company.organization_id == organization_id)
    if company_id is not None:
        company_query = company_query.where(Company.id == company_id)
    if scope.is_set:
        company_query = company_query.where(Company.id.in_(scope.company_ids or ()))
    companies = (await session.execute(company_query.order_by(Company.id))).all()  # L1
    if company_id is not None and not companies:
        raise NotFoundError("Company not found.")

    opportunity_rows = (  # L2
        await session.execute(
            select(*_opportunity_columns())
            .where(*_open_opportunity_scope(organization_id, company_id, scope))
            .order_by(Opportunity.id)
        )
    ).all()
    last_activity, next_opportunity_activity = await _activity_by_opportunity(  # L3
        session, organization_id, now, company_id=company_id, scope=scope
    )
    snapshots = await _latest_snapshots(session, organization_id, company_id, scope)  # L4
    signals = await _effective_signals(  # L5
        session,
        organization_id,
        now,
        company_id=company_id,
        company_ids=scope.company_ids if scope.is_set else None,
        orphan_ids=scope.orphan_ids if scope.is_set else None,
    )
    activity, next_company_activity = await _activity_facts_by_company(  # L6
        session, organization_id, now, company_id, scope
    )
    opportunities = [_opportunity_facts(r, last_activity) for r in opportunity_rows]
    thresholds = await currency_thresholds(  # L7: always over ALL open opportunities
        session,
        organization_id,
        None
        if company_id is None and not scope.is_set
        else [o.currency for o in opportunities if o.currency],
    )

    opportunities_by_company: dict[uuid.UUID | None, list[rules.OpportunityFacts]] = defaultdict(
        list
    )
    for opportunity in opportunities:
        opportunities_by_company[opportunity.company_id].append(opportunity)
    signals_by_company: dict[uuid.UUID, list[rules.SignalFacts]] = defaultdict(list)
    for signal in signals:
        signals_by_company[signal.company_id].append(signal)

    contexts: dict[uuid.UUID, CompanyContext] = {}
    for row in companies:
        own = tuple(opportunities_by_company.get(row.id, ()))
        currencies = {o.currency for o in own if o.currency}
        contexts[row.id] = CompanyContext(
            company=rules.CompanyFacts(row.id, row.name, row.owner_user_id, row.lifecycle_stage),
            snapshot=snapshots.get(row.id),
            signals=tuple(signals_by_company.get(row.id, ())),
            opportunities=own,
            activity=activity.get(row.id, rules.ActivityFacts()),
            thresholds={c: t for c, t in thresholds.items() if c in currencies},
        )

    orphans = tuple(opportunities_by_company.get(None, ()))
    loaded_orphans = {o.id for o in orphans}
    orphan_signals: dict[uuid.UUID, list[rules.SignalFacts]] = defaultdict(list)
    for signal in signals:
        if signal.opportunity_id in loaded_orphans:
            orphan_signals[signal.opportunity_id].append(signal)
    return OrganizationFacts(
        contexts=contexts,
        orphan_opportunities=orphans,
        orphan_signals={k: tuple(v) for k, v in orphan_signals.items()},
        thresholds=thresholds,
        upcoming=UpcomingFacts(
            next_company_activity_at=next_company_activity,
            next_opportunity_activity_at=next_opportunity_activity,
        ),
    )


async def load_company_context(
    session: AsyncSession, ctx: OrganizationContext, company_id: uuid.UUID, now: datetime
) -> CompanyContext:
    """The shared loader narrowed to one company (404 outside the organization)."""
    facts = await load_intelligence_facts(session, ctx.organization_id, now, company_id=company_id)
    return facts.contexts[company_id]


# --- evaluation (pure rules) ---------------------------------------------------------------------


def evaluate_company_context(
    context: CompanyContext, now: datetime
) -> tuple[rules.CompanyPriority, list[rules.OpportunityPriority]]:
    """The company and its open opportunities, all with the same inputs and
    the same ``now``; every opportunity inherits the company's engagement and
    receives only the signals linked to it (no company-wide signal list per
    opportunity)."""
    engagement = rules.evaluate_engagement(
        context.snapshot,
        rules.effective_signals(context.signals, now),
        context.activity,
        now,
    )
    linked: dict[uuid.UUID, list[rules.SignalFacts]] = defaultdict(list)
    for signal in context.signals:
        if signal.opportunity_id is not None:
            linked[signal.opportunity_id].append(signal)
    opportunities = [
        result
        for opportunity in context.opportunities
        if (
            result := rules.evaluate_opportunity(
                opportunity,
                signals=linked.get(opportunity.id, ()),
                company_activity=context.activity,
                engagement=engagement,
                thresholds=context.thresholds,
                now=now,
            )
        )
        is not None
    ]
    company = rules.evaluate_company(
        context.company,
        snapshot=context.snapshot,
        signals=context.signals,
        opportunities=opportunities,
        activity=context.activity,
        now=now,
    )
    return company, opportunities


async def _fresh_engagement(
    session: AsyncSession, organization_id: uuid.UUID, company_id: uuid.UUID, now: datetime
) -> FreshEngagementRead:
    result = await compute_engagement(session, organization_id, company_id, now)
    return FreshEngagementRead(
        status=result.status, score=result.score, category=result.category, computed_at=now
    )


async def company_priority(
    session: AsyncSession, ctx: OrganizationContext, company_id: uuid.UUID, now: datetime
) -> CompanyPriorityRead:
    context = await load_company_context(session, ctx, company_id, now)
    company, opportunities = evaluate_company_context(context, now)
    fresh = await _fresh_engagement(session, ctx.organization_id, company_id, now)
    return company_read(company, opportunities, fresh)


def _not_open() -> AppError:
    return AppError(
        "Only open opportunities are prioritized.", code="opportunity_not_open"
    ).with_status(http_status.HTTP_409_CONFLICT)


async def opportunity_priority(
    session: AsyncSession, ctx: OrganizationContext, opportunity_id: uuid.UUID, now: datetime
) -> OpportunityPriorityRead:
    """With a company: evaluated exactly as inside its company (same facts,
    same engagement), so the two endpoints always agree. Without a company:
    evaluated alone (engagement unknown, no company activity)."""
    opportunity = await get_opportunity(session, ctx, opportunity_id)  # 404 across orgs
    if opportunity.status != _OPEN:
        raise _not_open()
    org = ctx.organization_id
    if opportunity.company_id is not None:
        context = await load_company_context(session, ctx, opportunity.company_id, now)
        _, results = evaluate_company_context(context, now)
        match = next((r for r in results if r.opportunity_id == opportunity_id), None)
        if match is None:  # changed concurrently between the two reads
            raise NotFoundError("Opportunity not found.")
        return opportunity_read(match)
    row = (
        await session.execute(
            select(*_opportunity_columns()).where(
                Opportunity.organization_id == org, Opportunity.id == opportunity_id
            )
        )
    ).one()
    last_activity = await _last_activity_by_opportunity(
        session, org, now, opportunity_ids=[opportunity_id]
    )
    facts = _opportunity_facts(row, last_activity)
    result = rules.evaluate_opportunity(
        facts,
        signals=await _effective_signals(session, org, now, opportunity_id=opportunity_id),
        company_activity=None,
        engagement=None,
        thresholds=await currency_thresholds(session, org, [facts.currency or ""]),
        now=now,
    )
    if result is None:  # pragma: no cover - status checked above
        raise _not_open()
    return opportunity_read(result)
