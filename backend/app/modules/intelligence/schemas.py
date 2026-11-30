"""Intelligence API contracts (Sprint 4E-2): priority-v1 detail responses.

Read-only views of ``rules.py`` results. Every reason carries its evidence
(record ids, never free text from CRMs) and suggested actions are
informational only (``suggestion_only`` is always true).
"""

import uuid
from datetime import date, datetime
from decimal import Decimal
from typing import Literal

from pydantic import BaseModel, Field

from app.modules.intelligence import rules


class EvidenceRead(BaseModel):
    type: str = Field(description="opportunity | signal | snapshot | company")
    id: uuid.UUID
    field: str | None = None
    value: str | None = None


class ReasonRead(BaseModel):
    code: str
    dimension: str
    level: str
    text: str
    evidence: list[EvidenceRead]
    observed_at: datetime | None
    source: str | None = Field(description="manual | derived for signal reasons")
    signal_type: str | None
    contributes: bool = Field(description="false = context only, does not set the level")
    incomplete: list[str] = Field(
        description="Missing commercial inputs, e.g. amount_unknown, probability_unknown"
    )


class DimensionRead(BaseModel):
    level: str
    reasons: list[ReasonRead]
    notes: list[str]


class FreshEngagementRead(BaseModel):
    """engagement-v1 computed now (detail endpoints only; lists use snapshots)."""

    status: str
    score: int | None
    category: str | None
    computed_at: datetime


class EngagementRead(BaseModel):
    level: str = Field(description="high | medium | low | insufficient | unknown")
    score: int | None
    rising: bool
    possibly_stale: bool
    floor: bool = Field(description="true = lifts the tier to at least P3")
    reasons: list[ReasonRead]
    notes: list[str]
    fresh: FreshEngagementRead | None = None


class ConfidenceRead(BaseModel):
    level: str
    notes: list[str]


class ActionRead(BaseModel):
    code: str
    entity_type: str
    entity_id: uuid.UUID
    company_id: uuid.UUID | None
    text: str
    reason: str
    evidence: list[EvidenceRead]
    suggestion_only: bool = True


class OpportunitySummaryRead(BaseModel):
    opportunity_id: uuid.UUID
    name: str
    tier: str
    urgency: str
    importance: str
    confidence: str


class OpportunityPriorityRead(BaseModel):
    opportunity_id: uuid.UUID
    company_id: uuid.UUID | None
    name: str
    model_version: str
    evaluated_at: datetime
    tier: str = Field(description="P1 | P2 | P3 | none")
    urgency: DimensionRead
    importance: DimensionRead
    engagement: EngagementRead = Field(description="The company's engagement (inherited)")
    confidence: ConfidenceRead
    actions: list[ActionRead]
    days_overdue: int
    expected_close_date: date | None
    probability: Decimal | None
    latest_fact_at: datetime | None


class CompanyPriorityRead(BaseModel):
    company_id: uuid.UUID
    name: str
    model_version: str
    evaluated_at: datetime
    tier: str = Field(description="P1 | P2 | P3 | none")
    urgency: DimensionRead
    importance: DimensionRead
    engagement: EngagementRead
    confidence: ConfidenceRead
    actions: list[ActionRead]
    latest_fact_at: datetime | None
    opportunities: list[OpportunitySummaryRead] = Field(
        description="Its open opportunities, in priority order"
    )


# --- conversion from the pure rules' dataclasses ----------------------------------------------


def _evidence(items: tuple[rules.Evidence, ...]) -> list[EvidenceRead]:
    return [EvidenceRead(type=e.type, id=e.id, field=e.field, value=e.value) for e in items]


def _reason(reason: rules.Reason) -> ReasonRead:
    return ReasonRead(
        code=reason.code,
        dimension=reason.dimension,
        level=reason.level,
        text=reason.text,
        evidence=_evidence(reason.evidence),
        observed_at=reason.observed_at,
        source=reason.source,
        signal_type=reason.signal_type,
        contributes=reason.contributes,
        incomplete=list(reason.incomplete),
    )


def _dimension(result: rules.DimensionResult) -> DimensionRead:
    return DimensionRead(
        level=result.level,
        reasons=[_reason(r) for r in result.reasons],
        notes=list(result.notes),
    )


def engagement_read(
    result: rules.EngagementResult, fresh: FreshEngagementRead | None = None
) -> EngagementRead:
    return EngagementRead(
        level=result.level,
        score=result.score,
        rising=result.rising,
        possibly_stale=result.possibly_stale,
        floor=result.floor,
        reasons=[_reason(r) for r in result.reasons],
        notes=list(result.notes),
        fresh=fresh,
    )


def _actions(actions: tuple[rules.Action, ...]) -> list[ActionRead]:
    return [
        ActionRead(
            code=a.code,
            entity_type=a.entity_type,
            entity_id=a.entity_id,
            company_id=a.company_id,
            text=a.text,
            reason=a.reason,
            evidence=_evidence(a.evidence),
            suggestion_only=a.suggestion_only,
        )
        for a in actions
    ]


def opportunity_read(
    result: rules.OpportunityPriority, fresh: FreshEngagementRead | None = None
) -> OpportunityPriorityRead:
    return OpportunityPriorityRead(
        opportunity_id=result.opportunity_id,
        company_id=result.company_id,
        name=result.name,
        model_version=result.model_version,
        evaluated_at=result.evaluated_at,
        tier=result.tier,
        urgency=_dimension(result.urgency),
        importance=_dimension(result.importance),
        engagement=engagement_read(result.engagement, fresh),
        confidence=ConfidenceRead(
            level=result.confidence.level, notes=list(result.confidence.notes)
        ),
        actions=_actions(result.actions),
        days_overdue=result.days_overdue,
        expected_close_date=result.expected_close_date,
        probability=result.probability,
        latest_fact_at=result.latest_fact_at,
    )


def company_read(
    result: rules.CompanyPriority,
    opportunities: list[rules.OpportunityPriority],
    fresh: FreshEngagementRead | None = None,
) -> CompanyPriorityRead:
    return CompanyPriorityRead(
        company_id=result.company_id,
        name=result.name,
        model_version=result.model_version,
        evaluated_at=result.evaluated_at,
        tier=result.tier,
        urgency=_dimension(result.urgency),
        importance=_dimension(result.importance),
        engagement=engagement_read(result.engagement, fresh),
        confidence=ConfidenceRead(
            level=result.confidence.level, notes=list(result.confidence.notes)
        ),
        actions=_actions(result.actions),
        latest_fact_at=result.latest_fact_at,
        opportunities=[
            OpportunitySummaryRead(
                opportunity_id=o.opportunity_id,
                name=o.name,
                tier=o.tier,
                urgency=o.urgency.level,
                importance=o.importance.level,
                confidence=o.confidence.level,
            )
            for o in rules.rank_opportunities(opportunities, include_none=True)
        ],
    )


# --- stored priorities in list endpoints (Sprint 4E-3b.3, Phase B) -----------------------------

PriorityFreshness = Literal["current", "dirty", "expired", "pending", "outdated_model", "missing"]


class StoredPriorityRead(BaseModel):
    """The STORED priority-v1 result of a list item (computed by the worker).

    Only ``freshness == "current"`` is up to date. ``dirty`` / ``expired``
    carry the LAST stored metrics (an input changed / the result's validity
    ended; a recompute is pending). ``pending`` (never computed), ``missing``
    (no stored row yet) and ``outdated_model`` (computed by another model
    version) carry NO metrics."""

    freshness: PriorityFreshness
    refresh_failing: bool = Field(
        description="The last recompute attempts failed; retries continue with back-off."
    )
    evaluated_at: datetime | None = None
    valid_until: datetime | None = None
    tier: str | None = None
    urgency: str | None = None
    importance: str | None = None
    confidence: str | None = None


class StoredCompanyPriorityRead(StoredPriorityRead):
    engagement_level: str | None = None
    engagement_score: int | None = None


class StoredOpportunityPriorityRead(StoredPriorityRead):
    pass
