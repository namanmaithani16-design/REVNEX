"""engagement-v1 scoring: pure unit tests (no database, fixed clock)."""

from datetime import UTC, datetime, timedelta, timezone

import pytest

from app.modules.engagement.scoring import (
    MODEL_VERSION,
    PARAMETERS,
    ActivityFact,
    category_for,
    score_company,
)

AS_OF = datetime(2026, 11, 29, 12, 0, tzinfo=UTC)


def fact(
    days_ago: float, kind: str, direction: str | None = None, source: str = "manual"
) -> ActivityFact:
    return ActivityFact(AS_OF - timedelta(days=days_ago), kind, direction, source)


def points(result: object) -> dict[str, float]:
    return {f.key: f.points for f in result.factors}  # type: ignore[attr-defined]


# --- worked examples from the approved plan (exact numbers) --------------------------------


def test_example_a_strong_multichannel_engagement() -> None:
    facts = [
        fact(3, "call", "inbound"),  # week 0
        fact(10, "meeting"),  # week 1
        fact(17, "email", "outbound"),  # week 2
        fact(18, "email", "outbound"),  # week 2
        fact(24, "email", "outbound"),  # week 3
        fact(25, "email", "outbound"),  # week 3
        fact(31, "meeting"),  # week 4
    ]
    result = score_company(facts, as_of=AS_OF)
    # weighted = 2 meetings x3 + 4 emails x1 + 1 inbound call x2x1.5 = 13 -> volume capped at 40
    assert points(result) == {"volume": 40.0, "recency": 30.0, "consistency": 16.7, "breadth": 10.0}
    assert result.score == 97 and result.category == "high"
    assert result.status == "scored" and result.model_version == MODEL_VERSION


def test_example_b_a_short_burst_of_emails_weeks_ago() -> None:
    facts = [fact(36, "email"), fact(37, "email"), fact(38, "email")]  # one 7-day bucket
    result = score_company(facts, as_of=AS_OF)
    # volume 40*3/12 = 10; recency 30*(1-(36-7)/83) = 19.52; consistency 20*1/6 = 3.33; breadth 3.33
    assert points(result) == {"volume": 10.0, "recency": 19.5, "consistency": 3.3, "breadth": 3.3}
    assert result.score == 36 and result.category == "low"


def test_example_c_repeated_logging_on_one_day_is_one_touch() -> None:
    facts = [fact(2, "email") for _ in range(10)]
    result = score_company(facts, as_of=AS_OF)
    assert result.status == "insufficient_data" and result.score is None
    assert result.coverage["counted_touches"] == 1
    assert result.coverage["activities_in_window"] == 10


def test_example_d_notes_and_scheduled_activities_never_count() -> None:
    facts = [fact(1, "note"), fact(2, "note"), fact(3, "note"), fact(-2, "meeting")]  # -2 = future
    result = score_company(facts, as_of=AS_OF)
    assert result.status == "insufficient_data" and result.score is None and result.category is None
    assert result.factors == []
    assert result.coverage["excluded_notes"] == 3
    assert result.coverage["excluded_scheduled"] == 1
    assert result.reason is not None
    assert "3 notes and 1 scheduled activity not counted" in result.reason


# --- rules -------------------------------------------------------------------------------


def test_no_data_is_insufficient_never_zero() -> None:
    result = score_company([], as_of=AS_OF)
    assert result.status == "insufficient_data" and result.score is None
    assert result.reason == "0 counted interactions in the last 90 days (at least 2 needed)."


def test_insufficient_reason_names_the_last_interaction_even_outside_the_window() -> None:
    last = AS_OF - timedelta(days=150)
    result = score_company([fact(1, "email")], as_of=AS_OF, last_counted_at=last)
    assert result.status == "insufficient_data"
    assert (
        result.last_activity_at is not None
        and result.last_activity_at.date() == (AS_OF - timedelta(days=1)).date()
    )
    old = score_company([], as_of=AS_OF, last_counted_at=last)
    assert old.reason is not None and f"last interaction {last.date().isoformat()}" in old.reason


def test_two_touches_is_the_minimum() -> None:
    assert score_company([fact(1, "email")], as_of=AS_OF).status == "insufficient_data"
    two = score_company([fact(1, "email"), fact(1, "call")], as_of=AS_OF)  # same day, two types
    assert two.status == "scored" and two.coverage["counted_touches"] == 2


def test_same_day_same_type_dedupes_but_different_types_or_days_do_not() -> None:
    base = [fact(1, "email"), fact(1.1, "email"), fact(1, "call"), fact(2, "email")]
    result = score_company(base, as_of=AS_OF)
    assert result.coverage["counted_touches"] == 3  # email d1, call d1, email d2
    volume = next(f for f in result.factors if f.key == "volume")
    assert volume.inputs["touches"] == {"meeting": 0, "call": 1, "email": 2}


def test_utc_day_boundaries_decide_the_same_day() -> None:
    late = datetime(2026, 11, 20, 23, 30, tzinfo=UTC)
    early_next = datetime(2026, 11, 21, 0, 30, tzinfo=UTC)
    same_instant_other_zone = late.astimezone(timezone(timedelta(hours=5)))  # Nov 21 locally
    facts = [
        ActivityFact(late, "email", None, "manual"),
        ActivityFact(same_instant_other_zone, "email", None, "manual"),  # same UTC day as `late`
        ActivityFact(early_next, "email", None, "manual"),
    ]
    assert score_company(facts, as_of=AS_OF).coverage["counted_touches"] == 2


def test_inbound_bonus_applies_per_touch() -> None:
    def weighted(facts: list[ActivityFact]) -> float:
        result = score_company(facts, as_of=AS_OF)
        volume = next(f for f in result.factors if f.key == "volume")
        return float(volume.inputs["weighted_touches"])

    assert weighted([fact(1, "call", "outbound"), fact(2, "call")]) == 4.0  # 2 + 2
    assert weighted([fact(1, "call", "inbound"), fact(2, "call")]) == 5.0  # 2 x 1.5 + 2


def test_window_edges_are_inclusive_and_future_is_excluded() -> None:
    at_start = ActivityFact(AS_OF - timedelta(days=90), "email", None, "manual")
    just_before = ActivityFact(AS_OF - timedelta(days=90, seconds=1), "email", None, "manual")
    now = ActivityFact(AS_OF, "meeting", None, "manual")
    later = ActivityFact(AS_OF + timedelta(seconds=1), "meeting", None, "manual")
    result = score_company([at_start, just_before, now, later], as_of=AS_OF)
    assert result.coverage["counted_touches"] == 2  # at_start + now
    assert result.coverage["excluded_scheduled"] == 1


@pytest.mark.parametrize(
    ("days", "expected"),
    [(0, 30.0), (7, 30.0), (8, 29.6), (48, 15.2), (89, 0.4), (90, 0.0)],
)
def test_recency_boundaries(days: int, expected: float) -> None:
    facts = [fact(days, "email"), fact(days, "call")]  # 2 touches on the same day
    recency = next(f for f in score_company(facts, as_of=AS_OF).factors if f.key == "recency")
    assert recency.points == expected and recency.inputs["days_since_last"] == days


def test_volume_and_consistency_cap_at_their_maximum() -> None:
    facts = [fact(d, "meeting") for d in range(0, 84, 7)]  # 12 meetings in 12 different weeks
    result = score_company(facts, as_of=AS_OF)
    assert points(result)["volume"] == 40.0  # 36 weighted, capped
    assert points(result)["consistency"] == 20.0  # 12 weeks, capped at 6
    assert points(result)["breadth"] == pytest.approx(3.3)


@pytest.mark.parametrize(
    ("score", "category"),
    [(0, "low"), (39, "low"), (40, "medium"), (69, "medium"), (70, "high"), (100, "high")],
)
def test_category_boundaries(score: int, category: str) -> None:
    assert category_for(score) == category


def test_score_rounds_the_unrounded_factor_sum() -> None:
    facts = [
        fact(7, "email"),
        fact(8, "email"),
    ]  # volume 40*2/12=6.667, recency 30, cons 3.333, breadth 3.333
    result = score_company(facts, as_of=AS_OF)
    assert result.score == 43  # 43.33 -> 43


def test_same_input_always_gives_the_same_result() -> None:
    facts = [fact(3, "call", "inbound"), fact(10, "meeting"), fact(20, "email")]
    first = score_company(facts, as_of=AS_OF)
    for _ in range(5):
        again = score_company(list(reversed(facts)), as_of=AS_OF)
        assert (again.score, again.category, points(again)) == (
            first.score,
            first.category,
            points(first),
        )


def test_sources_and_confidence_are_reported() -> None:
    few = score_company([fact(1, "email"), fact(2, "email")], as_of=AS_OF)
    assert few.coverage["confidence"] == "low" and few.coverage["sources"] == ["manual"]
    many = score_company([fact(d, "email") for d in range(1, 6)], as_of=AS_OF)
    assert many.coverage["confidence"] == "normal"
    assert many.coverage["note"] == "Based on activities logged in REVNEX."


def test_parameters_are_the_approved_ones() -> None:
    # Guard against silent changes: any edit here must become a new model version.
    assert MODEL_VERSION == "engagement-v1"
    assert PARAMETERS["window_days"] == 90
    assert PARAMETERS["weights"] == {"meeting": 3, "call": 2, "email": 1, "note": 0}
    assert PARAMETERS["inbound_multiplier"] == 1.5 and PARAMETERS["min_touches"] == 2
    assert PARAMETERS["volume"] == {"max_points": 40, "full_at_weighted_touches": 12}
    assert PARAMETERS["recency"] == {"max_points": 30, "full_within_days": 7, "zero_at_days": 90}
    assert PARAMETERS["consistency"]["max_points"] == 20
    assert PARAMETERS["consistency"]["full_at_active_weeks"] == 6
    assert PARAMETERS["breadth"]["max_points"] == 10
    assert PARAMETERS["categories"] == {"low": [0, 39], "medium": [40, 69], "high": [70, 100]}


def test_naive_datetimes_are_refused() -> None:
    with pytest.raises(ValueError):
        score_company([], as_of=datetime(2026, 11, 29, 12, 0))
