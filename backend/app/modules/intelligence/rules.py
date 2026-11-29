"""Deterministic prioritization rules, model ``priority-v1`` (Sprint 4E-1).

Pure functions: no database, ORM, network, filesystem or clock. The caller
passes already-fetched facts and ONE timezone-aware ``now``; the same inputs
always give the same output. Every threshold lives in ``PARAMETERS``;
changing one means a new model version. Specification:
docs/sprint-4e-plan.md (revision 3), sections D-J and the rule list in M.

Four separate dimensions, never summed:
* urgency     - how soon action is needed        (now > soon > later > none)
* importance  - how much is at stake             (high > medium > low; unknown; none)
* engagement  - how actively the company engages (engagement-v1 level + rising)
* confidence  - how complete/reliable the deciding evidence is (high/medium/low)

``tier = max(matrix(urgency, importance), engagement_floor)``; confidence
never changes the tier. Within a dimension the strongest valid evidence wins
(max, never a sum), so one fact cannot inflate the result twice.

Recommended actions are suggestions only: nothing here performs any action.
"""

from __future__ import annotations

import uuid
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from typing import Any

MODEL_VERSION = "priority-v1"

PARAMETERS: dict[str, Any] = {
    # Urgency from expected close dates (days from today, UTC).
    "close_soon_days": 14,
    "close_quarter_days": 45,
    "recent_activity_days": 30,
    "stalled_activity_days": 21,
    "low_probability_below": "20",
    # Importance.
    "probability_high_at": "70",
    "probability_medium_at": "40",
    "amount_high_percentile": "p75",
    "amount_medium_percentile": "p50",
    "amount_min_known_per_currency": 5,
    # Engagement staleness.
    "stale_after_hours": 48,
    "engagement_window_days": 90,
    # Actions.
    "set_close_date_probability_at": "40",
    "signal_expiry_warning_days": 3,
    "max_actions": 3,
}

_CLOSE_SOON = PARAMETERS["close_soon_days"]
_CLOSE_QUARTER = PARAMETERS["close_quarter_days"]
_RECENT = timedelta(days=PARAMETERS["recent_activity_days"])
_STALLED = timedelta(days=PARAMETERS["stalled_activity_days"])
_LOW_PROBABILITY = Decimal(PARAMETERS["low_probability_below"])
_PROBABILITY_HIGH = Decimal(PARAMETERS["probability_high_at"])
_PROBABILITY_MEDIUM = Decimal(PARAMETERS["probability_medium_at"])
_MIN_AMOUNTS = PARAMETERS["amount_min_known_per_currency"]
_STALE_AFTER = timedelta(hours=PARAMETERS["stale_after_hours"])
_SET_CLOSE_DATE_AT = Decimal(PARAMETERS["set_close_date_probability_at"])
_EXPIRY_WARNING = timedelta(days=PARAMETERS["signal_expiry_warning_days"])
_MAX_ACTIONS = PARAMETERS["max_actions"]

# --- vocabularies (strings, so this module needs no ORM imports) --------------------------

TIERS = ("P1", "P2", "P3", "none")
URGENCY_LEVELS = ("now", "soon", "later", "none")
IMPORTANCE_LEVELS = ("high", "medium", "low", "unknown", "none")
ENGAGEMENT_LEVELS = ("high", "medium", "low", "insufficient", "unknown")
CONFIDENCE_LEVELS = ("high", "medium", "low")

_TIER_RANK = {name: i for i, name in enumerate(TIERS)}
_URGENCY_RANK = {name: i for i, name in enumerate(URGENCY_LEVELS)}
_IMPORTANCE_RANK = {name: i for i, name in enumerate(IMPORTANCE_LEVELS)}
_ENGAGEMENT_RANK = {name: i for i, name in enumerate(ENGAGEMENT_LEVELS)}
_CONFIDENCE_RANK = {name: i for i, name in enumerate(CONFIDENCE_LEVELS)}
_VALUE_RANK = {"low": 0, "medium": 1, "high": 2}  # known commercial levels only

# Tier matrix (plan section D): rows urgency, columns importance.
TIER_MATRIX: dict[str, dict[str, str]] = {
    "now": {"high": "P1", "medium": "P1", "low": "P2", "unknown": "P2", "none": "P2"},
    "soon": {"high": "P1", "medium": "P2", "low": "P3", "unknown": "P3", "none": "P3"},
    "later": {"high": "P2", "medium": "P3", "low": "P3", "unknown": "P3", "none": "none"},
    "none": {"high": "P3", "medium": "P3", "low": "none", "unknown": "none", "none": "none"},
}

# Every signal type feeds exactly ONE dimension (rule R1, plan section G).
SIGNAL_DIMENSION: dict[str, str] = {
    # derived (signals-v1)
    "inbound_interest": "urgency",
    "meeting_momentum": "urgency",
    "engagement_rising": "engagement",
    "new_opportunity": "importance",
    "opportunity_probability_increased": "importance",
    "opportunity_value_increased": "importance",
    # manual
    "budget_confirmed": "importance",
    "expansion_interest": "importance",
    "funding": "importance",
    "hiring": "importance",
    "competitor_evaluation": "urgency",
    "other": "urgency",
    "champion_identified": "engagement",
    "executive_engagement": "engagement",
}
_DEAL_SIGNALS = frozenset(
    {"new_opportunity", "opportunity_probability_increased", "opportunity_value_increased"}
)
_MANUAL_COMMERCIAL = frozenset({"budget_confirmed", "expansion_interest", "funding", "hiring"})
_MANUAL_URGENCY = frozenset({"competitor_evaluation", "other"})
_MANUAL_ENGAGEMENT = frozenset({"champion_identified", "executive_engagement"})
_SEVERITY_URGENCY = {"high": "now", "medium": "soon", "low": "later"}

# Action catalog in priority order (plan section I).
ACTION_CATALOG = (
    "reply_to_customer",
    "update_close_date",
    "reengage_account",
    "confirm_probability",
    "schedule_meeting",
    "set_close_date",
    "review_signal",
    "assign_owner",
    "link_company",
)
_ACTION_ORDER = {code: i for i, code in enumerate(ACTION_CATALOG)}


# --- inputs (already fetched by the service) ------------------------------------------------


@dataclass(frozen=True, slots=True)
class CompanyFacts:
    id: uuid.UUID
    name: str
    owner_user_id: uuid.UUID | None
    lifecycle_stage: str | None = None


@dataclass(frozen=True, slots=True)
class SnapshotFacts:
    """The latest engagement-v1 snapshot of a company."""

    id: uuid.UUID
    status: str  # "scored" | "insufficient_data"
    score: int | None
    category: str | None  # "low" | "medium" | "high" | None
    confidence: str | None  # engagement coverage confidence: "low" | "normal"
    computed_at: datetime
    as_of: datetime


@dataclass(frozen=True, slots=True)
class SignalFacts:
    id: uuid.UUID
    company_id: uuid.UUID
    opportunity_id: uuid.UUID | None
    source: str  # "manual" | "derived"
    signal_type: str
    severity: str  # "low" | "medium" | "high"
    confidence: str  # "low" | "medium" | "high"
    status: str  # "active" | "dismissed" | "resolved"
    observed_at: datetime
    expires_at: datetime | None
    last_observed_at: datetime | None = None
    # inbound_interest only: the latest qualifying inbound activity (evidence.latest_at).
    latest_inbound_at: datetime | None = None


@dataclass(frozen=True, slots=True)
class OpportunityFacts:
    id: uuid.UUID
    name: str
    company_id: uuid.UUID | None
    status: str  # "open" | "won" | "lost"
    probability: Decimal | None  # 0-100, None = unknown
    amount: Decimal | None
    currency: str | None
    expected_close_date: date | None
    owner_user_id: uuid.UUID | None = None
    # Latest COMPLETED call / meeting / email linked to this opportunity.
    last_activity_at: datetime | None = None


@dataclass(frozen=True, slots=True)
class ActivityFacts:
    """Per-company activity facts (calls, meetings, emails; notes excluded)."""

    last_completed_at: datetime | None = None  # completed call / meeting / email
    last_outbound_at: datetime | None = None  # completed outbound call / email
    last_meeting_at: datetime | None = None  # completed meeting
    next_meeting_at: datetime | None = None  # scheduled (future) meeting
    has_counted_activity_in_window: bool = False  # completed call/meeting/email in 90 days


@dataclass(frozen=True, slots=True)
class CurrencyThresholds:
    """Percentiles of the amounts of OPEN opportunities in ONE currency."""

    currency: str
    known_amounts: int
    p50: Decimal
    p75: Decimal


# --- outputs ---------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Evidence:
    type: str  # "opportunity" | "signal" | "snapshot" | "company"
    id: uuid.UUID
    field: str | None = None
    value: str | None = None


@dataclass(frozen=True, slots=True)
class Reason:
    code: str
    dimension: str  # "urgency" | "importance" | "engagement"
    level: str  # the level this piece of evidence supports
    text: str
    evidence: tuple[Evidence, ...]
    observed_at: datetime | None = None
    source: str | None = None  # "manual" | "derived" for signal reasons
    signal_type: str | None = None
    confidence_penalty: int = 0  # steps this evidence costs when it decides the level
    contributes: bool = True  # False = shown as context only (no level)
    incomplete: tuple[str, ...] = ()  # e.g. ("amount_unknown",)


@dataclass(frozen=True, slots=True)
class DimensionResult:
    level: str
    reasons: tuple[Reason, ...]
    penalty: int = 0  # confidence steps when this dimension decides the tier
    notes: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class EngagementResult:
    level: str
    score: int | None
    rising: bool
    possibly_stale: bool
    floor: bool  # lifts the tier to at least P3
    reasons: tuple[Reason, ...]
    penalty: int = 0
    notes: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class Confidence:
    level: str
    notes: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class Action:
    code: str
    entity_type: str  # "company" | "opportunity"
    entity_id: uuid.UUID
    company_id: uuid.UUID | None
    text: str
    reason: str
    evidence: tuple[Evidence, ...]
    suggestion_only: bool = True


@dataclass(frozen=True, slots=True)
class OpportunityPriority:
    opportunity_id: uuid.UUID
    company_id: uuid.UUID | None
    name: str
    model_version: str
    evaluated_at: datetime
    tier: str
    urgency: DimensionResult
    importance: DimensionResult
    engagement: EngagementResult
    confidence: Confidence
    actions: tuple[Action, ...]
    days_overdue: int
    expected_close_date: date | None
    probability: Decimal | None
    # Inputs for the company roll-up (dates only; deal value only).
    date_urgency: DimensionResult = field(repr=False)
    deal_value: Reason | None = field(repr=False)
    latest_fact_at: datetime | None = None


@dataclass(frozen=True, slots=True)
class CompanyPriority:
    company_id: uuid.UUID
    name: str
    model_version: str
    evaluated_at: datetime
    tier: str
    urgency: DimensionResult
    importance: DimensionResult
    engagement: EngagementResult
    confidence: Confidence
    actions: tuple[Action, ...]
    latest_fact_at: datetime | None = None


# --- helpers ---------------------------------------------------------------------------------


def _aware(value: datetime) -> datetime:
    # Fast path (Sprint 4E-3a): a value already in UTC is returned as is, which is
    # exactly what ``astimezone(UTC)`` returns for it (same object), so the result
    # is identical. Naive values and other zones take the original path.
    if value.tzinfo is UTC:
        return value
    if value.tzinfo is None:
        raise ValueError("naive datetimes are not allowed; pass timezone-aware UTC values")
    return value.astimezone(UTC)


def _pct(value: Decimal) -> str:
    text = format(value.normalize(), "f")
    return f"{text}%"


def _days_word(days: int) -> str:
    return f"{days} day" if days == 1 else f"{days} days"


def is_effective(signal: SignalFacts, now: datetime) -> bool:
    """S1: active and not expired at ``now`` (dismissed/resolved/expired never count)."""
    if signal.status != "active":
        return False
    return signal.expires_at is None or _aware(signal.expires_at) > _aware(now)


def effective_signals(signals: Iterable[SignalFacts], now: datetime) -> list[SignalFacts]:
    return sorted((s for s in signals if is_effective(s, now)), key=lambda s: str(s.id))


def _signal_reason(signal: SignalFacts, level: str, text: str, contributes: bool = True) -> Reason:
    return Reason(
        code=f"signal_{signal.signal_type}",
        dimension=SIGNAL_DIMENSION[signal.signal_type],
        level=level,
        text=text,
        evidence=(Evidence("signal", signal.id),),
        observed_at=_aware(signal.last_observed_at or signal.observed_at),
        source=signal.source,
        signal_type=signal.signal_type,
        confidence_penalty=1 if signal.source == "manual" and signal.confidence == "low" else 0,
        contributes=contributes,
    )


def _label(signal_type: str) -> str:
    return signal_type.replace("_", " ").capitalize()


# Built once (it was rebuilt on every call). Later dictionaries win on shared
# names, exactly as in the original ``{**urgency, **importance, **engagement}``.
_REASON_LEVEL_RANK: dict[str, int] = {**_URGENCY_RANK, **_IMPORTANCE_RANK, **_ENGAGEMENT_RANK}


def _reason_key(reason: Reason) -> tuple[Any, ...]:
    return (
        not reason.contributes,
        _REASON_LEVEL_RANK.get(reason.level, 99),
        reason.code,
        tuple(str(e.id) for e in reason.evidence),
    )


def _decide(
    reasons: Sequence[Reason], level: str, rank: dict[str, int]
) -> tuple[int, tuple[Reason, ...]]:
    """Penalty of the strongest valid evidence at the final ``level``: the
    smallest penalty among the contributing reasons with that level."""
    deciding = [r for r in reasons if r.contributes and r.level == level]
    return (min((r.confidence_penalty for r in deciding), default=0), tuple(deciding))


# --- importance (plan section F) -------------------------------------------------------------


def probability_level(probability: Decimal | None) -> str | None:
    """I1: >= 70 high, >= 40 medium, < 40 low, None unknown (never 0)."""
    if probability is None:
        return None
    if probability >= _PROBABILITY_HIGH:
        return "high"
    if probability >= _PROBABILITY_MEDIUM:
        return "medium"
    return "low"


def amount_level(
    amount: Decimal | None,
    currency: str | None,
    thresholds: dict[str, CurrencyThresholds],
) -> tuple[str | None, str | None]:
    """I2: (level, why-unknown). Compared only within the amount's own currency."""
    if amount is None:
        return None, "amount_unknown"
    if currency is None:
        return None, "currency_unknown"
    limits = thresholds.get(currency)
    if limits is None or limits.known_amounts < _MIN_AMOUNTS:
        return None, "currency_threshold_unavailable"
    if amount >= limits.p75:
        return "high", None
    if amount >= limits.p50:
        return "medium", None
    return "low", None


_STEP_DOWN = {"high": "medium", "medium": "low", "low": "low"}


def deal_value(probability: str | None, amount: str | None) -> tuple[str | None, bool]:
    """I3: (level or None = unknown, stepped_down).

    Both known: sum of ranks (>= 3 high, 2 medium, <= 1 low). One known: that
    level one step down. Both unknown: unknown."""
    if probability is not None and amount is not None:
        total = _VALUE_RANK[probability] + _VALUE_RANK[amount]
        return ("high" if total >= 3 else "medium" if total == 2 else "low"), False
    known = probability if probability is not None else amount
    if known is None:
        return None, False
    return _STEP_DOWN[known], True


def _deal_value_reason(
    opportunity: OpportunityFacts, thresholds: dict[str, CurrencyThresholds]
) -> Reason:
    prob = probability_level(opportunity.probability)
    amount, why_amount = amount_level(opportunity.amount, opportunity.currency, thresholds)
    level, stepped = deal_value(prob, amount)
    incomplete = tuple(
        flag
        for flag in (
            "probability_unknown" if prob is None else None,
            why_amount,
        )
        if flag
    )
    evidence = [
        Evidence("opportunity", opportunity.id, "probability", _text(opportunity.probability))
    ]
    evidence.append(Evidence("opportunity", opportunity.id, "amount", _text(opportunity.amount)))
    if level is None:
        text = f"{opportunity.name}: deal value unknown (probability and amount not usable)"
    else:
        prob_text = (
            f"probability {_pct(opportunity.probability)}"
            if opportunity.probability is not None
            else "probability unknown"
        )
        amount_text = (
            f"amount in the {amount} band for {opportunity.currency}"
            if amount
            else f"amount not comparable ({(why_amount or '').replace('_', ' ')})"
        )
        parts = [prob_text, amount_text]
        text = f"{opportunity.name}: {level} deal value ({', '.join(parts)})"
    return Reason(
        code="deal_value",
        dimension="importance",
        level=level or "unknown",
        text=text,
        evidence=tuple(evidence),
        confidence_penalty=1 if stepped else 0,
        contributes=level is not None,
        incomplete=incomplete,
    )


def _text(value: Decimal | date | None) -> str | None:
    if value is None:
        return None
    return str(value)


def _combine_importance(contributions: Sequence[Reason], has_context: bool) -> DimensionResult:
    """I6 / I7 / F4: max over known contributions; unknown sibling and the
    deciding evidence's own penalty lower confidence."""
    known = [r for r in contributions if r.contributes]
    if not known:
        level = "unknown" if has_context else "none"
        return DimensionResult(level, tuple(sorted(contributions, key=_reason_key)))
    level = max(known, key=lambda r: _VALUE_RANK[r.level]).level
    penalty, deciding = _decide(contributions, level, _IMPORTANCE_RANK)
    notes: list[str] = []
    if any(r.incomplete for r in deciding):
        notes.append("incomplete_commercial_evidence")
    has_unknown = any(r.code == "deal_value" and not r.contributes for r in contributions)
    if has_unknown and level != "high":
        penalty += 1
        notes.append("unknown_commercial_evidence_could_be_higher")
    return DimensionResult(
        level, tuple(sorted(contributions, key=_reason_key)), penalty, tuple(notes)
    )


# --- urgency (plan section E) ----------------------------------------------------------------


def _recent(last: datetime | None, now: datetime, window: timedelta) -> bool:
    return last is not None and _aware(last) >= _aware(now) - window and _aware(last) <= _aware(now)


def _latest(*values: datetime | None) -> datetime | None:
    present = [_aware(v) for v in values if v is not None]
    return max(present) if present else None


def opportunity_date_urgency(
    opportunity: OpportunityFacts, company_activity: ActivityFacts | None, now: datetime
) -> DimensionResult:
    """U1-U7 (first match) plus U8 (combined by max) for ONE open opportunity."""
    now = _aware(now)
    today = now.date()
    last_activity = _latest(
        opportunity.last_activity_at,
        company_activity.last_completed_at if company_activity else None,
    )
    close = opportunity.expected_close_date
    prob = opportunity.probability
    close_ev = (Evidence("opportunity", opportunity.id, "expected_close_date", _text(close)),)
    reasons: list[Reason] = []

    def add(
        code: str, level: str, text: str, penalty: int = 0, extra: tuple[Evidence, ...] = ()
    ) -> None:
        reasons.append(
            Reason(
                code=code,
                dimension="urgency",
                level=level,
                text=text,
                evidence=close_ev + extra,
                observed_at=None,
                confidence_penalty=penalty,
            )
        )

    name = opportunity.name
    if close is None:  # U1
        add("close_date_missing", "none", f"{name} has no expected close date", 1)
    else:
        days = (close - today).days
        if days < 0:  # U2
            add(
                "close_date_overdue", "now", f"{name}: close date passed {_days_word(-days)} ago", 1
            )
        elif days <= _CLOSE_SOON and prob is not None and prob < _LOW_PROBABILITY:  # U3
            add(
                "closing_soon_low_probability",
                "soon",
                f"{name} closes in {_days_word(days)} but its probability is {_pct(prob)}",
                1,
            )
        elif days <= _CLOSE_SOON and not _recent(last_activity, now, _RECENT):  # U4
            add(
                "closing_soon_no_activity",
                "now",
                f"{name} closes in {_days_word(days)} with no call, meeting or email "
                f"in the last {PARAMETERS['recent_activity_days']} days",
                2,
            )
        elif days <= _CLOSE_SOON:  # U5
            add("closing_soon", "now", f"{name} closes in {_days_word(days)}")
        elif days <= _CLOSE_QUARTER:  # U6
            add("closing_this_quarter", "soon", f"{name} closes in {_days_word(days)}")
        else:  # U7
            add("closing_later", "later", f"{name} closes in {_days_word(days)}")
    # U8: high probability but stalled.
    if prob is not None and prob >= _PROBABILITY_HIGH and not _recent(last_activity, now, _STALLED):
        reasons.append(
            Reason(
                code="stalled_high_probability",
                dimension="urgency",
                level="soon",
                text=f"{name} is at {_pct(prob)} but had no call, meeting or email in "
                f"{PARAMETERS['stalled_activity_days']} days",
                # The urgency fact is the missing activity; probability is importance
                # evidence (rule R8: one field, one dimension).
                evidence=(
                    Evidence(
                        "opportunity",
                        opportunity.id,
                        "last_activity_at",
                        last_activity.isoformat() if last_activity else None,
                    ),
                ),
            )
        )
    return _combine_urgency(reasons)


def _combine_urgency(reasons: Sequence[Reason]) -> DimensionResult:
    contributing = [r for r in reasons if r.contributes]
    level = (
        min((r.level for r in contributing), key=lambda lv: _URGENCY_RANK[lv])
        if contributing
        else "none"
    )
    penalty, _ = _decide(reasons, level, _URGENCY_RANK)
    return DimensionResult(level, tuple(sorted(reasons, key=_reason_key)), penalty)


def is_unanswered(signal: SignalFacts, activity: ActivityFacts | None) -> bool:
    """R4: no outbound call/email and no completed meeting after the signal's
    latest inbound activity. Without that time it cannot be proven: False."""
    if signal.latest_inbound_at is None:
        return False
    inbound = _aware(signal.latest_inbound_at)
    answered = [
        _aware(t)
        for t in (
            activity.last_outbound_at if activity else None,
            activity.last_meeting_at if activity else None,
        )
        if t is not None
    ]
    return not any(t > inbound for t in answered)


def _urgency_signal_reason(signal: SignalFacts, activity: ActivityFacts | None) -> Reason:
    """U9 / U10."""
    if signal.signal_type == "inbound_interest":
        unanswered = is_unanswered(signal, activity)
        text = "Customer reached out (inbound calls or emails on 2+ days)" + (
            " and has not been answered" if unanswered else ""
        )
        return _signal_reason(signal, "now" if unanswered else "soon", text)
    if signal.signal_type == "meeting_momentum":
        return _signal_reason(signal, "soon", "Meetings on 2+ days in the last 14 days")
    level = _SEVERITY_URGENCY[signal.severity]
    return _signal_reason(
        signal, level, f"{_label(signal.signal_type)} ({signal.severity} severity, manual)"
    )


# --- engagement (plan section H) -------------------------------------------------------------


def evaluate_engagement(
    snapshot: SnapshotFacts | None,
    signals: Sequence[SignalFacts],
    activity: ActivityFacts | None,
    now: datetime,
) -> EngagementResult:
    """E1-E4. ``signals`` must already be the company's EFFECTIVE signals."""
    now = _aware(now)
    reasons: list[Reason] = []
    score: int | None = None
    stale = False
    if snapshot is None:
        level = "unknown"
    elif snapshot.status != "scored" or snapshot.category is None:
        level = "insufficient"
    else:
        level = snapshot.category
        score = snapshot.score
    if snapshot is not None:
        stale = (
            _aware(snapshot.as_of) < now - _STALE_AFTER
            and activity is not None
            and activity.has_counted_activity_in_window
        )
        reasons.append(
            Reason(
                code="engagement_level",
                dimension="engagement",
                level=level,
                text=f"Engagement {level}" + (f" ({score})" if score is not None else ""),
                evidence=(Evidence("snapshot", snapshot.id, "category", snapshot.category),),
                observed_at=_aware(snapshot.computed_at),
                confidence_penalty=1 if stale else 0,
                contributes=level == "high",
            )
        )
    rising = False
    for signal in signals:
        if signal.signal_type == "engagement_rising":
            rising = True
            reasons.append(
                _signal_reason(signal, "high", "Engagement category rose compared with 30 days ago")
            )
        elif signal.signal_type in _MANUAL_ENGAGEMENT:
            reasons.append(
                _signal_reason(
                    signal,
                    "high" if signal.severity == "high" else signal.severity,
                    f"{_label(signal.signal_type)} ({signal.severity} severity, manual)",
                    contributes=signal.severity == "high",
                )
            )
    floor_reasons = [r for r in reasons if r.contributes]
    penalty = min((r.confidence_penalty for r in floor_reasons), default=0)
    notes = ("engagement_possibly_stale",) if stale else ()
    return EngagementResult(
        level=level,
        score=score,
        rising=rising,
        possibly_stale=stale,
        floor=bool(floor_reasons),
        reasons=tuple(sorted(reasons, key=_reason_key)),
        penalty=penalty,
        notes=notes,
    )


# --- tier and confidence (plan sections D, H) ----------------------------------------------


def tier_for(urgency: str, importance: str, floor: bool) -> tuple[str, str]:
    """T1: (tier, decided_by) with decided_by "matrix" | "engagement" | "both"."""
    matrix = TIER_MATRIX[urgency][importance]
    floor_tier = "P3" if floor else "none"
    if _TIER_RANK[matrix] < _TIER_RANK[floor_tier]:
        return matrix, "matrix"
    if _TIER_RANK[floor_tier] < _TIER_RANK[matrix]:
        return floor_tier, "engagement"
    return matrix, "both" if matrix != "none" else "matrix"


def confidence_for(
    decided_by: str,
    urgency: DimensionResult,
    importance: DimensionResult,
    engagement: EngagementResult,
) -> Confidence:
    """C1-C3: start high; apply the penalties of the DECIDING dimensions."""
    penalty = 0
    notes: list[str] = []
    if decided_by in ("matrix", "both"):
        penalty += urgency.penalty + importance.penalty
        notes.extend(urgency.notes)
        notes.extend(importance.notes)
        if urgency.penalty:
            notes.append("urgency_evidence_uncertain")
    if decided_by in ("engagement", "both"):
        penalty += engagement.penalty
        notes.extend(engagement.notes)
    level = CONFIDENCE_LEVELS[min(penalty, len(CONFIDENCE_LEVELS) - 1)]
    return Confidence(level, tuple(dict.fromkeys(notes)))


# --- actions (plan section I) ----------------------------------------------------------------


def _opportunity_actions(
    opportunity: OpportunityFacts,
    urgency: DimensionResult,
    deal_signals: Sequence[SignalFacts],
    now: datetime,
) -> list[Action]:
    codes = {r.code for r in urgency.reasons}
    today = _aware(now).date()
    close = opportunity.expected_close_date
    days = (close - today).days if close is not None else None
    prob = opportunity.probability
    actions: list[Action] = []

    def add(code: str, text: str, reason: str, evidence: tuple[Evidence, ...]) -> None:
        actions.append(
            Action(
                code, "opportunity", opportunity.id, opportunity.company_id, text, reason, evidence
            )
        )

    close_ev = (Evidence("opportunity", opportunity.id, "expected_close_date", _text(close)),)
    prob_ev = (Evidence("opportunity", opportunity.id, "probability", _text(prob)),)
    name = opportunity.name
    if "close_date_overdue" in codes and days is not None:
        add(
            "update_close_date",
            f"Update the expected close date of {name}",
            f"The close date ({close}) passed {_days_word(-days)} ago while the deal is still open",
            close_ev,
        )
    if codes & {"closing_soon_no_activity", "stalled_high_probability"}:
        add(
            "reengage_account",
            f"Re-engage the account behind {name}",
            "No recent call, meeting or email on this deal or its company",
            close_ev + prob_ev,
        )
    if "closing_soon_low_probability" in codes or (
        days is not None and 0 <= days <= _CLOSE_QUARTER and prob is None
    ):
        add(
            "confirm_probability",
            f"Confirm the probability of {name}",
            "It closes soon but its probability is unknown or very low",
            close_ev + prob_ev,
        )
    if "close_date_missing" in codes and (
        (prob is not None and prob >= _SET_CLOSE_DATE_AT) or deal_signals
    ):
        add(
            "set_close_date",
            f"Set an expected close date for {name}",
            "The deal is likely or active but has no close date",
            close_ev
            + prob_ev
            + tuple(
                Evidence("signal", s.id) for s in sorted(deal_signals, key=lambda s: str(s.id))
            ),
        )
    if opportunity.company_id is None:
        add(
            "link_company",
            f"Link {name} to its company",
            "The opportunity is not linked to a company, so it is missing from company priorities",
            (Evidence("opportunity", opportunity.id, "company_id", None),),
        )
    return actions


def _limit_actions(
    actions: Sequence[Action], entity_order: dict[uuid.UUID, int]
) -> tuple[Action, ...]:
    ordered = sorted(
        actions,
        key=lambda a: (_ACTION_ORDER[a.code], entity_order.get(a.entity_id, -1), str(a.entity_id)),
    )
    return tuple(ordered[:_MAX_ACTIONS])


# --- opportunity priority --------------------------------------------------------------------


def evaluate_opportunity(
    opportunity: OpportunityFacts,
    *,
    signals: Sequence[SignalFacts],
    company_activity: ActivityFacts | None,
    engagement: EngagementResult | None,
    thresholds: dict[str, CurrencyThresholds],
    now: datetime,
) -> OpportunityPriority | None:
    """Priority of ONE open opportunity (None for won/lost). ``signals`` may be
    any signals; only effective ones linked to this opportunity are used.
    ``engagement`` is its company's engagement (None without company)."""
    now = _aware(now)
    if opportunity.status != "open":
        return None
    linked = [s for s in effective_signals(signals, now) if s.opportunity_id == opportunity.id]

    date_urgency = opportunity_date_urgency(opportunity, company_activity, now)
    urgency_reasons = list(date_urgency.reasons)
    urgency_reasons += [
        _urgency_signal_reason(s, company_activity)
        for s in linked
        if SIGNAL_DIMENSION.get(s.signal_type) == "urgency"
    ]
    urgency = _combine_urgency(urgency_reasons)

    value = _deal_value_reason(opportunity, thresholds)
    importance_reasons: list[Reason] = [value]
    deal_signals = [s for s in linked if s.signal_type in _DEAL_SIGNALS]
    for signal in deal_signals:  # I4: reasons only
        importance_reasons.append(
            _signal_reason(
                signal, "none", f"{_label(signal.signal_type)} (automatic)", contributes=False
            )
        )
    for signal in linked:  # I5 / I6
        if signal.signal_type in _MANUAL_COMMERCIAL:
            importance_reasons.append(
                _signal_reason(
                    signal,
                    signal.severity,
                    f"{_label(signal.signal_type)} ({signal.severity} severity, manual)",
                )
            )
    importance = _combine_importance(importance_reasons, has_context=True)

    company_engagement = engagement or EngagementResult("unknown", None, False, False, False, ())
    tier, decided_by = tier_for(urgency.level, importance.level, company_engagement.floor)
    confidence = confidence_for(decided_by, urgency, importance, company_engagement)
    close = opportunity.expected_close_date
    days_overdue = max(0, (now.date() - close).days) if close is not None else 0
    actions = _limit_actions(
        _opportunity_actions(opportunity, date_urgency, deal_signals, now),
        {opportunity.id: 0},
    )
    return OpportunityPriority(
        opportunity_id=opportunity.id,
        company_id=opportunity.company_id,
        name=opportunity.name,
        model_version=MODEL_VERSION,
        evaluated_at=now,
        tier=tier,
        urgency=urgency,
        importance=importance,
        engagement=company_engagement,
        confidence=confidence,
        actions=actions,
        days_overdue=days_overdue,
        expected_close_date=close,
        probability=opportunity.probability,
        date_urgency=date_urgency,
        deal_value=value,
        latest_fact_at=_latest_fact(urgency, importance, company_engagement),
    )


def _latest_fact(*dimensions: DimensionResult | EngagementResult) -> datetime | None:
    return _latest(*(r.observed_at for d in dimensions for r in d.reasons))


# --- company priority ------------------------------------------------------------------------


def evaluate_company(
    company: CompanyFacts,
    *,
    snapshot: SnapshotFacts | None,
    signals: Sequence[SignalFacts],
    opportunities: Sequence[OpportunityPriority],
    activity: ActivityFacts | None,
    now: datetime,
) -> CompanyPriority:
    """Priority of ONE company. ``signals`` may be any signals (only the
    company's effective ones are used); ``opportunities`` are the evaluated
    priorities of its OPEN opportunities (dates + deal value roll up, never
    their signals, so nothing is counted twice)."""
    now = _aware(now)
    mine = [s for s in effective_signals(signals, now) if s.company_id == company.id]
    own_opps = sorted(
        (o for o in opportunities if o.company_id == company.id), key=opportunity_sort_key
    )
    engagement = evaluate_engagement(snapshot, mine, activity, now)

    urgency_reasons: list[Reason] = []
    for opp in own_opps:  # U11: dates only
        urgency_reasons.extend(opp.date_urgency.reasons)
    urgency_reasons += [
        _urgency_signal_reason(s, activity)
        for s in mine
        if SIGNAL_DIMENSION.get(s.signal_type) == "urgency"
    ]
    urgency = _combine_urgency(urgency_reasons)

    importance_reasons: list[Reason] = [o.deal_value for o in own_opps if o.deal_value is not None]
    for signal in mine:
        if signal.signal_type in _MANUAL_COMMERCIAL:
            importance_reasons.append(
                _signal_reason(
                    signal,
                    signal.severity,
                    f"{_label(signal.signal_type)} ({signal.severity} severity, manual)",
                )
            )
        elif signal.signal_type in _DEAL_SIGNALS:  # I4: reasons only
            importance_reasons.append(
                _signal_reason(
                    signal, "none", f"{_label(signal.signal_type)} (automatic)", contributes=False
                )
            )
    has_context = bool(own_opps) or any(s.signal_type in _MANUAL_COMMERCIAL for s in mine)
    importance = _combine_importance(importance_reasons, has_context)

    tier, decided_by = tier_for(urgency.level, importance.level, engagement.floor)
    confidence = confidence_for(decided_by, urgency, importance, engagement)

    actions: list[Action] = []
    for signal in mine:
        if signal.signal_type == "inbound_interest" and is_unanswered(signal, activity):
            actions.append(
                Action(
                    "reply_to_customer",
                    "company",
                    company.id,
                    company.id,
                    f"Reply to {company.name}",
                    "The customer reached out (inbound calls or emails) and has not been answered",
                    (Evidence("signal", signal.id),),
                )
            )
    for opp in own_opps:
        actions.extend(opp.actions)
    closing = [
        o
        for o in own_opps
        if o.expected_close_date is not None
        and 0 <= (o.expected_close_date - now.date()).days <= _CLOSE_QUARTER
    ]
    if (closing or engagement.rising) and not (activity and activity.next_meeting_at):
        evidence = tuple(
            Evidence(
                "opportunity", o.opportunity_id, "expected_close_date", _text(o.expected_close_date)
            )
            for o in closing
        ) + tuple(Evidence("signal", s.id) for s in mine if s.signal_type == "engagement_rising")
        actions.append(
            Action(
                "schedule_meeting",
                "company",
                company.id,
                company.id,
                f"Schedule a meeting with {company.name}",
                "A deal closes within 45 days or engagement is rising, and no meeting is scheduled",
                evidence,
            )
        )
    expiring = [
        s
        for s in mine
        if s.expires_at is not None and _aware(s.expires_at) - now <= _EXPIRY_WARNING
    ]
    if expiring:
        first = min(expiring, key=lambda s: (_aware(s.expires_at or now), str(s.id)))
        actions.append(
            Action(
                "review_signal",
                "company",
                company.id,
                company.id,
                f"Review the {_label(first.signal_type).lower()} signal",
                f"It expires within {PARAMETERS['signal_expiry_warning_days']} days",
                (Evidence("signal", first.id),),
            )
        )
    if tier in ("P1", "P2") and company.owner_user_id is None:
        actions.append(
            Action(
                "assign_owner",
                "company",
                company.id,
                company.id,
                f"Assign an account owner to {company.name}",
                f"The company is {tier} and has no account owner",
                (Evidence("company", company.id, "owner_user_id", None),),
            )
        )
    entity_order = {company.id: -1, **{o.opportunity_id: i for i, o in enumerate(own_opps)}}
    return CompanyPriority(
        company_id=company.id,
        name=company.name,
        model_version=MODEL_VERSION,
        evaluated_at=now,
        tier=tier,
        urgency=urgency,
        importance=importance,
        engagement=engagement,
        confidence=confidence,
        actions=_limit_actions(actions, entity_order),
        latest_fact_at=_latest_fact(urgency, importance, engagement),
    )


# --- ordering (plan section J) ---------------------------------------------------------------


def _desc_time(value: datetime | None) -> tuple[bool, float]:
    return (value is None, -value.timestamp() if value is not None else 0.0)


def company_sort_key(result: CompanyPriority) -> tuple[Any, ...]:
    """O1: tier, urgency, importance, confidence, engagement level, engagement
    score desc (NULL last), latest fact desc (NULL last), name, id."""
    score = result.engagement.score
    return (
        _TIER_RANK[result.tier],
        _URGENCY_RANK[result.urgency.level],
        _IMPORTANCE_RANK[result.importance.level],
        _CONFIDENCE_RANK[result.confidence.level],
        _ENGAGEMENT_RANK[result.engagement.level],
        (score is None, -(score or 0)),
        _desc_time(result.latest_fact_at),
        result.name.casefold(),
        str(result.company_id),
    )


def opportunity_sort_key(result: OpportunityPriority) -> tuple[Any, ...]:
    """O2: tier, urgency, days overdue desc, close date asc (NULL last),
    probability desc (NULL last), importance, name, id. Amounts never order
    across currencies (they only shape importance within a currency)."""
    close = result.expected_close_date
    prob = result.probability
    return (
        _TIER_RANK[result.tier],
        _URGENCY_RANK[result.urgency.level],
        -result.days_overdue,
        (close is None, close or date.min),
        (prob is None, -(prob or Decimal(0))),
        _IMPORTANCE_RANK[result.importance.level],
        result.name.casefold(),
        str(result.opportunity_id),
    )


def rank_companies(
    results: Iterable[CompanyPriority], *, include_none: bool = False
) -> list[CompanyPriority]:
    """Deterministic order; tier "none" hidden unless ``include_none``."""
    return sorted((r for r in results if include_none or r.tier != "none"), key=company_sort_key)


def rank_opportunities(
    results: Iterable[OpportunityPriority], *, include_none: bool = False
) -> list[OpportunityPriority]:
    return sorted(
        (r for r in results if include_none or r.tier != "none"), key=opportunity_sort_key
    )
