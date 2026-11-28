"""engagement-v1: a deterministic, explainable company engagement score.

Pure Python: no database, no clock (``as_of`` is passed in), no randomness.
The same activities and ``as_of`` always give the same result. Approved in
Sprint 4C Phase 1 (decisions E1-E10); changing ANY number below means a new
model version, never an edit of this one.

How it works, in order:

1. Window: completed activities with ``as_of - 90 days <= occurred_at <= as_of``.
   Future (scheduled) activities never count.
2. Touches: one touch per distinct (UTC day, activity type). Ten emails logged
   on one day are ONE email touch, so logging more cannot inflate the score.
   Notes have weight 0 (internal records, not customer interactions).
3. Weights: meeting 3, call 2, email 1; a touch the customer started
   (any of its activities is ``inbound``) counts 1.5 times.
4. Factors (max 100 in total):
   * volume      40 x min(1, weighted touches / 12)
   * recency     30 if the last touch is <= 7 days old, linearly down to 0 at 90
                 (whole UTC days between the last touch and ``as_of``)
   * consistency 20 x min(1, active weeks / 6); weeks are 7-day buckets
                 counted back from ``as_of`` (13 in the window)
   * breadth     10 x (counted types used / 3)
5. Fewer than 2 touches in the window -> ``insufficient_data`` (no score,
   never 0). Otherwise the score is the UNROUNDED factor sum rounded half up,
   and the category is low (0-39), medium (40-69) or high (70-100). Factor
   points are shown rounded to one decimal, so they may add up to the score
   +/- a rounding difference.

There are no penalties: points not earned are explained instead.
"""

from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from decimal import ROUND_HALF_UP, Decimal
from typing import Any

MODEL_VERSION = "engagement-v1"

# Every parameter of engagement-v1, returned with each result (transparency).
PARAMETERS: dict[str, Any] = {
    "window_days": 90,
    "weights": {"meeting": 3, "call": 2, "email": 1, "note": 0},
    "inbound_multiplier": 1.5,
    "min_touches": 2,
    "volume": {"max_points": 40, "full_at_weighted_touches": 12},
    "recency": {"max_points": 30, "full_within_days": 7, "zero_at_days": 90},
    "consistency": {"max_points": 20, "full_at_active_weeks": 6, "week_days": 7},
    "breadth": {"max_points": 10, "types": ["meeting", "call", "email"]},
    "categories": {"low": [0, 39], "medium": [40, 69], "high": [70, 100]},
    "low_confidence_below_touches": 5,
}

WINDOW = timedelta(days=PARAMETERS["window_days"])
_WEIGHTS: dict[str, int] = PARAMETERS["weights"]
_COUNTED_TYPES: tuple[str, ...] = tuple(PARAMETERS["breadth"]["types"])
_NOTE = "Based on activities logged in REVNEX."


@dataclass(frozen=True, slots=True)
class ActivityFact:
    """The only facts about an activity that engagement-v1 uses."""

    occurred_at: datetime  # timezone-aware
    activity_type: str
    direction: str | None
    source: str


@dataclass(frozen=True, slots=True)
class Factor:
    key: str
    points: float  # rounded to 1 decimal for display
    max_points: int
    explanation: str
    inputs: dict[str, Any]

    def as_dict(self) -> dict[str, Any]:
        return {
            "key": self.key,
            "points": self.points,
            "max_points": self.max_points,
            "explanation": self.explanation,
            "inputs": self.inputs,
        }


@dataclass(frozen=True, slots=True)
class EngagementResult:
    model_version: str
    status: str  # "scored" | "insufficient_data"
    score: int | None
    category: str | None
    as_of: datetime
    window_start: datetime
    last_activity_at: datetime | None
    factors: list[Factor]
    coverage: dict[str, Any]
    reason: str | None = None
    parameters: dict[str, Any] = field(default_factory=lambda: PARAMETERS)


@dataclass(frozen=True, slots=True)
class _Touch:
    day: date  # UTC calendar day
    activity_type: str
    inbound: bool
    latest: datetime  # the latest activity of this touch


def _round_half_up(value: float, places: int = 0) -> Decimal:
    quantum = Decimal(1).scaleb(-places)
    return Decimal(repr(value)).quantize(quantum, rounding=ROUND_HALF_UP)


def _one_decimal(value: float) -> float:
    return float(_round_half_up(value, 1))


def category_for(score: int) -> str:
    for name, (low, high) in PARAMETERS["categories"].items():
        if low <= score <= high:
            return str(name)
    raise ValueError(f"score out of range: {score}")


def _utc(value: datetime) -> datetime:
    if value.tzinfo is None:
        raise ValueError("engagement-v1 needs timezone-aware datetimes")
    return value.astimezone(UTC)


def _touches(facts: Iterable[ActivityFact]) -> list[_Touch]:
    """One touch per (UTC day, counted type); inbound if any of its activities is."""
    grouped: dict[tuple[date, str], list[ActivityFact]] = {}
    for fact in facts:
        if _WEIGHTS.get(fact.activity_type, 0) <= 0:
            continue  # notes (and any non-interaction type) do not count
        grouped.setdefault((_utc(fact.occurred_at).date(), fact.activity_type), []).append(fact)
    return [
        _Touch(
            day=day,
            activity_type=kind,
            inbound=any(f.direction == "inbound" for f in group),
            latest=max(_utc(f.occurred_at) for f in group),
        )
        for (day, kind), group in sorted(grouped.items())
    ]


def _plural(count: int, singular: str, plural: str | None = None) -> str:
    return f"{count} {singular}" if count == 1 else f"{count} {plural or singular + 's'}"


def score_company(
    facts: Sequence[ActivityFact],
    *,
    as_of: datetime,
    last_counted_at: datetime | None = None,
    scheduled_count: int = 0,
) -> EngagementResult:
    """Score one company.

    ``facts``: the company's activities (any period; filtered here).
    ``last_counted_at``: its latest completed meeting/call/email of ALL time
    (to explain an insufficient-data result); defaults to the window's.
    ``scheduled_count``: its future activities (reported, never counted).
    """
    as_of = _utc(as_of)
    window_start = as_of - WINDOW
    in_window = [f for f in facts if window_start <= _utc(f.occurred_at) <= as_of]
    future = scheduled_count + sum(1 for f in facts if _utc(f.occurred_at) > as_of)
    notes = sum(1 for f in in_window if f.activity_type == "note")
    touches = _touches(in_window)
    counted_facts = [f for f in in_window if _WEIGHTS.get(f.activity_type, 0) > 0]
    last_in_window = max((t.latest for t in touches), default=None)
    last_activity_at = last_counted_at if last_counted_at is not None else last_in_window
    if last_in_window is not None and (
        last_activity_at is None or last_in_window > last_activity_at
    ):
        last_activity_at = last_in_window
    coverage: dict[str, Any] = {
        "counted_touches": len(touches),
        "activities_in_window": len(in_window),
        "excluded_scheduled": future,
        "excluded_notes": notes,
        "sources": sorted({f.source for f in counted_facts}),
        "confidence": "low"
        if len(touches) < PARAMETERS["low_confidence_below_touches"]
        else "normal",
        "note": _NOTE,
    }

    if len(touches) < PARAMETERS["min_touches"]:
        parts = [
            f"{_plural(len(touches), 'counted interaction')} in the last "
            f"{PARAMETERS['window_days']} days (at least {PARAMETERS['min_touches']} needed)"
        ]
        if last_activity_at is not None:
            parts.append(f"last interaction {last_activity_at.date().isoformat()}")
        excluded = []
        if notes:
            excluded.append(_plural(notes, "note"))
        if future:
            excluded.append(_plural(future, "scheduled activity", "scheduled activities"))
        if excluded:
            parts.append(" and ".join(excluded) + " not counted")
        return EngagementResult(
            model_version=MODEL_VERSION,
            status="insufficient_data",
            score=None,
            category=None,
            as_of=as_of,
            window_start=window_start,
            last_activity_at=last_activity_at,
            factors=[],
            coverage=coverage,
            reason="; ".join(parts) + ".",
        )

    # Volume ----------------------------------------------------------------------------
    multiplier = PARAMETERS["inbound_multiplier"]
    weighted = sum(_WEIGHTS[t.activity_type] * (multiplier if t.inbound else 1) for t in touches)
    full_at = PARAMETERS["volume"]["full_at_weighted_touches"]
    volume = PARAMETERS["volume"]["max_points"] * min(1.0, weighted / full_at)
    per_type = {kind: sum(1 for t in touches if t.activity_type == kind) for kind in _COUNTED_TYPES}
    inbound_touches = sum(1 for t in touches if t.inbound)

    # Recency (whole UTC days) --------------------------------------------------------------
    if last_in_window is None:  # unreachable with >= 2 touches; keeps types honest
        raise RuntimeError("no touches in a scored window")
    days_since = (as_of.date() - last_in_window.date()).days
    full_days = PARAMETERS["recency"]["full_within_days"]
    zero_days = PARAMETERS["recency"]["zero_at_days"]
    recency_max = PARAMETERS["recency"]["max_points"]
    if days_since <= full_days:
        recency = float(recency_max)
    elif days_since >= zero_days:
        recency = 0.0
    else:
        recency = recency_max * (1 - (days_since - full_days) / (zero_days - full_days))

    # Consistency (7-day buckets back from as_of) ---------------------------------------
    week_days = PARAMETERS["consistency"]["week_days"]
    weeks = {(as_of - t.latest).days // week_days for t in touches}
    full_weeks = PARAMETERS["consistency"]["full_at_active_weeks"]
    consistency = PARAMETERS["consistency"]["max_points"] * min(1.0, len(weeks) / full_weeks)

    # Breadth -----------------------------------------------------------------------------
    used = sorted({t.activity_type for t in touches}, key=_COUNTED_TYPES.index)
    breadth = PARAMETERS["breadth"]["max_points"] * len(used) / len(_COUNTED_TYPES)

    total = volume + recency + consistency + breadth
    score = int(_round_half_up(total))
    counts = ", ".join(f"{_plural(n, kind)}" for kind, n in per_type.items() if n)
    factors = [
        Factor(
            "volume",
            _one_decimal(volume),
            PARAMETERS["volume"]["max_points"],
            f"{_one_decimal(weighted):g} weighted touches in {PARAMETERS['window_days']} days "
            f"({counts}; {inbound_touches} customer-initiated) - full points at {full_at}",
            {
                "weighted_touches": _one_decimal(weighted),
                "touches": per_type,
                "inbound_touches": inbound_touches,
            },
        ),
        Factor(
            "recency",
            _one_decimal(recency),
            recency_max,
            f"Last interaction {_plural(days_since, 'day')} ago "
            f"(full points within {full_days} days, none after {zero_days})",
            {"days_since_last": days_since, "last_interaction": last_in_window.isoformat()},
        ),
        Factor(
            "consistency",
            _one_decimal(consistency),
            PARAMETERS["consistency"]["max_points"],
            f"Active in {len(weeks)} of the last 13 weeks (full points at {full_weeks})",
            {"active_weeks": len(weeks)},
        ),
        Factor(
            "breadth",
            _one_decimal(breadth),
            PARAMETERS["breadth"]["max_points"],
            f"{len(used)} of {len(_COUNTED_TYPES)} interaction types used ({', '.join(used)})",
            {"types": used},
        ),
    ]
    return EngagementResult(
        model_version=MODEL_VERSION,
        status="scored",
        score=score,
        category=category_for(score),
        as_of=as_of,
        window_start=window_start,
        last_activity_at=last_activity_at,
        factors=factors,
        coverage=coverage,
    )
