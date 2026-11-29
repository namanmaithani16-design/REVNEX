"""Deterministic buying-signal rules, model ``signals-v1`` (Sprint 4D-3).

Pure functions: no database, no clock, no randomness. The caller passes the
facts and ONE ``now`` (UTC); the same inputs always give the same result.
Changing any value in ``PARAMETERS`` means a new model version.

Pattern rules (at most one active signal per company and rule; refreshed
while the pattern holds): ``inbound_interest``, ``meeting_momentum``,
``engagement_rising``.
Event rules (one signal per distinct event, keyed by ``dedup_key``):
``new_opportunity``, ``opportunity_probability_increased``,
``opportunity_value_increased``.

Engagement is not intent: notes, outbound activity, single interactions and
scheduled (future) activities never create a signal here. Evidence holds only
identifiers, timestamps, counts, decimal strings and currency codes - never
titles, descriptions, names or CRM payloads.

Dedup keys (decision D1) are built only from values that stay identical
when the same change is replayed: the CRM record version (HubSpot
``hs_lastmodifieddate`` / Salesforce ``SystemModstamp``) or the opportunity's
``change_revision`` for manual edits. NEVER the current time: without a
stable identifier the transition is skipped (``SkipReason``).
"""

import hashlib
import json
import uuid
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from enum import StrEnum
from typing import Any

from app.modules.engagement.scoring import PARAMETERS as ENGAGEMENT_PARAMETERS

MODEL_VERSION = "signals-v1"


class Rule(StrEnum):
    INBOUND_INTEREST = "inbound_interest"
    MEETING_MOMENTUM = "meeting_momentum"
    ENGAGEMENT_RISING = "engagement_rising"
    NEW_OPPORTUNITY = "new_opportunity"
    OPPORTUNITY_PROBABILITY_INCREASED = "opportunity_probability_increased"
    OPPORTUNITY_VALUE_INCREASED = "opportunity_value_increased"


PATTERN_RULES = (Rule.INBOUND_INTEREST, Rule.MEETING_MOMENTUM, Rule.ENGAGEMENT_RISING)
OPPORTUNITY_RULES = (
    Rule.NEW_OPPORTUNITY,
    Rule.OPPORTUNITY_PROBABILITY_INCREASED,
    Rule.OPPORTUNITY_VALUE_INCREASED,
)

PARAMETERS: dict[str, Any] = {
    "activity_window_days": 14,
    "min_distinct_days": 2,
    "activity_expiry_days": 14,
    "evidence_max_activity_ids": 20,
    "engagement_lookback_days": 30,
    "engagement_expiry_days": 30,
    # The engagement-v1 category order (low < medium < high), not a new scale.
    "engagement_category_order": list(ENGAGEMENT_PARAMETERS["categories"]),
    "new_opportunity_window_days": 14,
    "opportunity_expiry_days": 30,
    "probability_min_increase_points": "10",
    "probability_high_at": "70",
    "value_min_increase_ratio": "1.2",
}

_ACTIVITY_WINDOW = timedelta(days=PARAMETERS["activity_window_days"])
ACTIVITY_WINDOW = _ACTIVITY_WINDOW  # public: the detection query uses the same window
_ACTIVITY_EXPIRY = timedelta(days=PARAMETERS["activity_expiry_days"])
_ENGAGEMENT_LOOKBACK = timedelta(days=PARAMETERS["engagement_lookback_days"])
_ENGAGEMENT_EXPIRY = timedelta(days=PARAMETERS["engagement_expiry_days"])
_NEW_OPPORTUNITY_WINDOW = timedelta(days=PARAMETERS["new_opportunity_window_days"])
_OPPORTUNITY_EXPIRY = timedelta(days=PARAMETERS["opportunity_expiry_days"])
_PROBABILITY_STEP = Decimal(PARAMETERS["probability_min_increase_points"])
_PROBABILITY_HIGH = Decimal(PARAMETERS["probability_high_at"])
_VALUE_RATIO = Decimal(PARAMETERS["value_min_increase_ratio"])
_CATEGORY_RANK = {name: rank for rank, name in enumerate(PARAMETERS["engagement_category_order"])}

REASONS: dict[Rule, str] = {
    Rule.INBOUND_INTEREST: "Inbound calls or emails on 2 or more different days within 14 days",
    Rule.MEETING_MOMENTUM: "Completed meetings on 2 or more different days within 14 days",
    Rule.ENGAGEMENT_RISING: "Engagement category rose compared with 30 days ago",
    Rule.NEW_OPPORTUNITY: "A new opportunity was created in the last 14 days",
    Rule.OPPORTUNITY_PROBABILITY_INCREASED: "Opportunity probability rose by 10 points or more",
    Rule.OPPORTUNITY_VALUE_INCREASED: "Opportunity amount rose by 20% or more",
}


class SkipReason(StrEnum):
    NO_PROVIDER_VERSION = "no_provider_version"


@dataclass(frozen=True, slots=True)
class Detection:
    rule: Rule
    severity: str
    confidence: str
    evidence: dict[str, Any]
    observed_at: datetime
    expires_at: datetime
    last_observed_at: datetime | None = None
    dedup_key: str | None = None
    opportunity_id: uuid.UUID | None = None
    # Activity patterns: a refresh moves the expiry with the latest activity.
    # engagement_rising: expiry stays "detection + 30 days" (review F1).
    refresh_extends_expiry: bool = True

    @property
    def reason(self) -> str:
        return REASONS[self.rule]


def _aware(value: datetime) -> datetime:
    if value.tzinfo is None:
        raise ValueError("naive datetimes are not allowed; pass timezone-aware UTC values")
    return value.astimezone(UTC)


def _iso(value: datetime) -> str:
    return _aware(value).isoformat()


def _decimal(value: Decimal) -> str:
    return str(value.quantize(Decimal("0.01")))


# --- activity patterns ---------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class ActivityFact:
    id: uuid.UUID
    occurred_at: datetime
    activity_type: str
    direction: str | None


def _activity_pattern(rule: Rule, facts: Iterable[ActivityFact], now: datetime) -> Detection | None:
    now = _aware(now)
    start = now - _ACTIVITY_WINDOW
    qualifying = sorted(
        (
            f
            for f in facts
            if start < _aware(f.occurred_at) <= now  # completed, inside (now-14d, now]
            and (
                (f.activity_type in ("call", "email") and f.direction == "inbound")
                if rule is Rule.INBOUND_INTEREST
                else f.activity_type == "meeting"
            )
        ),
        key=lambda f: (_aware(f.occurred_at), str(f.id)),
    )
    days = sorted({_aware(f.occurred_at).date().isoformat() for f in qualifying})
    if len(days) < PARAMETERS["min_distinct_days"]:
        return None
    first, latest = _aware(qualifying[0].occurred_at), _aware(qualifying[-1].occurred_at)
    counts: dict[str, int] = {}
    for fact in qualifying:
        counts[fact.activity_type] = counts.get(fact.activity_type, 0) + 1
    limit = PARAMETERS["evidence_max_activity_ids"]
    return Detection(
        rule=rule,
        severity="medium",
        confidence="medium",
        evidence={
            "window_days": PARAMETERS["activity_window_days"],
            "days": days,
            "counts": dict(sorted(counts.items())),
            "activity_ids": [str(f.id) for f in qualifying[-limit:]],
            "first_at": _iso(first),
            "latest_at": _iso(latest),
        },
        observed_at=first,
        last_observed_at=latest,
        expires_at=latest + _ACTIVITY_EXPIRY,
    )


def detect_inbound_interest(facts: Iterable[ActivityFact], now: datetime) -> Detection | None:
    """Inbound calls/emails on >= 2 distinct UTC days in (now-14d, now]."""
    return _activity_pattern(Rule.INBOUND_INTEREST, facts, now)


def detect_meeting_momentum(facts: Iterable[ActivityFact], now: datetime) -> Detection | None:
    """Completed meetings on >= 2 distinct UTC days in (now-14d, now]."""
    return _activity_pattern(Rule.MEETING_MOMENTUM, facts, now)


# --- engagement --------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class SnapshotFact:
    id: uuid.UUID
    status: str
    score: int | None
    category: str | None
    confidence: str | None  # coverage.confidence of engagement-v1 ("low" / "normal")
    computed_at: datetime


def engagement_cutoff(now: datetime) -> datetime:
    return _aware(now) - _ENGAGEMENT_LOOKBACK


def _snapshot_evidence(snapshot: SnapshotFact) -> dict[str, Any]:
    return {
        "snapshot_id": str(snapshot.id),
        "category": snapshot.category,
        "score": snapshot.score,
        "computed_at": _iso(snapshot.computed_at),
    }


def detect_engagement_rising(
    current: SnapshotFact | None, past: SnapshotFact | None, now: datetime
) -> Detection | None:
    """``current`` = latest engagement-v1 snapshot; ``past`` = latest snapshot
    at or before now-30d. Both must be scored; the category must be higher."""
    now = _aware(now)
    if current is None or past is None:
        return None
    if _aware(past.computed_at) > engagement_cutoff(now):
        raise ValueError("past snapshot must be at or before the 30-day cutoff")
    if current.status != "scored" or past.status != "scored":
        return None  # insufficient data on either side: no comparison
    if current.category not in _CATEGORY_RANK or past.category not in _CATEGORY_RANK:
        return None
    if _CATEGORY_RANK[current.category] <= _CATEGORY_RANK[past.category]:
        return None
    return Detection(
        rule=Rule.ENGAGEMENT_RISING,
        severity="high" if current.category == "high" else "medium",
        confidence="low" if current.confidence == "low" else "medium",
        # Only the two compared snapshots: the rolling cutoff (now - 30 days)
        # is NOT evidence, so time passing alone never changes it (review F1).
        evidence={
            "current": _snapshot_evidence(current),
            "previous": _snapshot_evidence(past),
        },
        observed_at=_aware(current.computed_at),
        last_observed_at=_aware(current.computed_at),
        expires_at=now + _ENGAGEMENT_EXPIRY,
        refresh_extends_expiry=False,
    )


# --- opportunities -----------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class OpportunityState:
    status: str
    probability: Decimal | None
    amount: Decimal | None
    currency: str | None


@dataclass(frozen=True, slots=True)
class ChangeRef:
    """A stable identity for ONE applied change (never the current time).

    ``via`` is "manual", "hubspot" or "salesforce". Manual: ``revision`` (the
    opportunity's ``change_revision`` after the change). CRM: the connection,
    the CRM record id and the provider ``version`` (record modification time).
    """

    via: str
    at: datetime | None
    revision: int | None = None
    connection_id: uuid.UUID | None = None
    external_id: str | None = None
    version: datetime | None = None
    identity: dict[str, Any] = field(init=False, default_factory=dict)

    def __post_init__(self) -> None:
        if self.via == "manual":
            stable: dict[str, Any] = (
                {"revision": self.revision}
                if self.revision is not None and self.revision > 0
                else {}
            )
        elif self.version is not None and self.external_id and self.connection_id:
            stable = {
                "connection_id": str(self.connection_id),
                "external_id": self.external_id,
                "version": _iso(self.version),
            }
        else:
            stable = {}
        object.__setattr__(self, "identity", stable)

    @property
    def is_stable(self) -> bool:
        return bool(self.identity)


def transition_key(rule: Rule, opportunity_id: uuid.UUID, change: ChangeRef, **facts: Any) -> str:
    """``{rule}:{opportunity}:{sha256}`` of the canonical change facts."""
    canonical = json.dumps(
        {"rule": rule.value, "via": change.via, **change.identity, **facts},
        sort_keys=True,
        separators=(",", ":"),
    )
    digest = hashlib.sha256(canonical.encode()).hexdigest()
    return f"{rule.value}:{opportunity_id}:{digest}"


def detect_new_opportunity(
    opportunity_id: uuid.UUID,
    *,
    status: str,
    source: str,
    created_at: datetime | None,
    external_created_at: datetime | None,
    now: datetime,
) -> Detection | None:
    """Open, and genuinely created in [now-14d, now]. CRM opportunities use
    ONLY the CRM creation time (never REVNEX's import time)."""
    now = _aware(now)
    if status != "open":
        return None
    basis_kind = "revnex" if source == "manual" else "crm"
    basis = created_at if source == "manual" else external_created_at
    if basis is None:
        return None
    basis = _aware(basis)
    if not now - _NEW_OPPORTUNITY_WINDOW <= basis <= now:
        return None
    return Detection(
        rule=Rule.NEW_OPPORTUNITY,
        severity="medium",
        confidence="high",
        evidence={
            "opportunity_id": str(opportunity_id),
            "created_at": _iso(basis),
            "created_at_basis": basis_kind,
            "source": source,
        },
        observed_at=basis,
        expires_at=basis + _OPPORTUNITY_EXPIRY,
        dedup_key=f"{Rule.NEW_OPPORTUNITY.value}:{opportunity_id}",
        opportunity_id=opportunity_id,
    )


def _change_evidence(change: ChangeRef) -> dict[str, Any]:
    return {"changed_via": change.via, **change.identity}


def _observed(change: ChangeRef, now: datetime) -> datetime:
    return _aware(change.at) if change.at is not None else _aware(now)


def detect_opportunity_changes(
    opportunity_id: uuid.UUID,
    before: OpportunityState,
    after: OpportunityState,
    change: ChangeRef,
    now: datetime,
) -> tuple[list[Detection], list[SkipReason]]:
    """Probability (+10 points) and value (+20 %, same currency) increases on
    an OPEN opportunity. Without a stable change identity nothing is created
    and a skip reason is returned instead."""
    now = _aware(now)
    candidates: list[tuple[Rule, dict[str, Any], str]] = []
    if after.status == "open":
        if (
            before.probability is not None
            and after.probability is not None
            and after.probability - before.probability >= _PROBABILITY_STEP
        ):
            candidates.append(
                (
                    Rule.OPPORTUNITY_PROBABILITY_INCREASED,
                    {"from": _decimal(before.probability), "to": _decimal(after.probability)},
                    "high" if after.probability >= _PROBABILITY_HIGH else "medium",
                )
            )
        if (
            before.amount is not None
            and before.amount > 0
            and after.amount is not None
            and before.currency is not None
            and before.currency == after.currency
            and after.amount >= before.amount * _VALUE_RATIO
        ):
            candidates.append(
                (
                    Rule.OPPORTUNITY_VALUE_INCREASED,
                    {
                        "from": _decimal(before.amount),
                        "to": _decimal(after.amount),
                        "currency": after.currency,
                    },
                    "medium",
                )
            )
    if not candidates:
        return [], []
    if not change.is_stable:
        return [], [SkipReason.NO_PROVIDER_VERSION]
    observed = _observed(change, now)
    detections = [
        Detection(
            rule=rule,
            severity=severity,
            confidence="high",
            evidence={"opportunity_id": str(opportunity_id), **facts, **_change_evidence(change)},
            observed_at=observed,
            expires_at=max(now, observed) + _OPPORTUNITY_EXPIRY,
            dedup_key=transition_key(rule, opportunity_id, change, **facts),
            opportunity_id=opportunity_id,
        )
        for rule, facts, severity in candidates
    ]
    return detections, []


# How long an automatic signal stays active, by rule (also used when a user
# REACTIVATES an automatic signal: it follows its rule, not the 90-day manual
# default; review F3).
RULE_EXPIRY: dict[Rule, timedelta] = {
    Rule.INBOUND_INTEREST: _ACTIVITY_EXPIRY,
    Rule.MEETING_MOMENTUM: _ACTIVITY_EXPIRY,
    Rule.ENGAGEMENT_RISING: _ENGAGEMENT_EXPIRY,
    Rule.NEW_OPPORTUNITY: _OPPORTUNITY_EXPIRY,
    Rule.OPPORTUNITY_PROBABILITY_INCREASED: _OPPORTUNITY_EXPIRY,
    Rule.OPPORTUNITY_VALUE_INCREASED: _OPPORTUNITY_EXPIRY,
}


def reactivation_expiry(signal_type: str, now: datetime) -> datetime:
    """Expiry of a reactivated automatic signal: now + its rule's period."""
    return _aware(now) + RULE_EXPIRY[Rule(signal_type)]


def evidence_keys(rule: Rule) -> Sequence[str]:
    """Top-level evidence keys each rule may write (tests pin this list)."""
    if rule in (Rule.INBOUND_INTEREST, Rule.MEETING_MOMENTUM):
        return ("window_days", "days", "counts", "activity_ids", "first_at", "latest_at")
    if rule is Rule.ENGAGEMENT_RISING:
        return ("current", "previous")
    if rule is Rule.NEW_OPPORTUNITY:
        return ("opportunity_id", "created_at", "created_at_basis", "source")
    base = ("opportunity_id", "from", "to", "changed_via", "revision")
    crm = ("connection_id", "external_id", "version")
    extra = ("currency",) if rule is Rule.OPPORTUNITY_VALUE_INCREASED else ()
    return (*base, *crm, *extra)
