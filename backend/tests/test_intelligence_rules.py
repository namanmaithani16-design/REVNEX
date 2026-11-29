"""Prioritization rules, priority-v1 (Sprint 4E-1): pure functions.

Each test names the rule of docs/sprint-4e-plan.md (revision 3, section M) or
the conflict case (section F5) it pins.
"""

import uuid
from collections.abc import Sequence
from dataclasses import replace
from datetime import UTC, date, datetime, timedelta, timezone
from decimal import Decimal
from typing import Any

import pytest

from app.modules.intelligence import rules
from app.modules.intelligence.rules import (
    ActivityFacts,
    CompanyFacts,
    CompanyPriority,
    Confidence,
    CurrencyThresholds,
    DimensionResult,
    EngagementResult,
    OpportunityFacts,
    OpportunityPriority,
    SignalFacts,
    SnapshotFacts,
)
from app.modules.signals.models import DERIVED_TYPES, MANUAL_TYPES

NOW = datetime(2026, 11, 29, 12, 0, tzinfo=UTC)
TODAY = NOW.date()
D = timedelta(days=1)
COMPANY = uuid.UUID("00000000-0000-0000-0000-00000000c001")
OWNER = uuid.UUID("00000000-0000-0000-0000-0000000000a1")
USD = {"USD": CurrencyThresholds("USD", 5, Decimal("100.00"), Decimal("200.00"))}
RECENT = ActivityFacts(last_completed_at=NOW - D, has_counted_activity_in_window=True)


def _id(n: int) -> uuid.UUID:
    return uuid.UUID(int=n)


def opp(
    *,
    id: uuid.UUID | None = None,
    name: str = "Renewal",
    company_id: uuid.UUID | None = COMPANY,
    status: str = "open",
    probability: str | None = None,
    amount: str | None = None,
    currency: str | None = "USD",
    close_in: int | None = 60,
    last_activity_at: datetime | None = None,
) -> OpportunityFacts:
    return OpportunityFacts(
        id=id or uuid.uuid4(),
        name=name,
        company_id=company_id,
        status=status,
        probability=Decimal(probability) if probability is not None else None,
        amount=Decimal(amount) if amount is not None else None,
        currency=currency,
        expected_close_date=TODAY + timedelta(days=close_in) if close_in is not None else None,
        last_activity_at=last_activity_at,
    )


def sig(
    signal_type: str,
    *,
    id: uuid.UUID | None = None,
    severity: str = "medium",
    confidence: str = "medium",
    status: str = "active",
    expires_in: timedelta | None = 10 * D,
    opportunity_id: uuid.UUID | None = None,
    company_id: uuid.UUID = COMPANY,
    latest_inbound_at: datetime | None = None,
) -> SignalFacts:
    return SignalFacts(
        id=id or uuid.uuid4(),
        company_id=company_id,
        opportunity_id=opportunity_id,
        source="derived" if signal_type in DERIVED_TYPES else "manual",
        signal_type=signal_type,
        severity=severity,
        confidence=confidence,
        status=status,
        observed_at=NOW - D,
        expires_at=NOW + expires_in if expires_in is not None else None,
        latest_inbound_at=latest_inbound_at,
    )


def snapshot(
    category: str | None, *, score: int | None = None, as_of_ago: timedelta = timedelta(hours=1)
) -> SnapshotFacts:
    return SnapshotFacts(
        id=uuid.uuid4(),
        status="scored" if category else "insufficient_data",
        score=score
        if score is not None
        else {"low": 30, "medium": 55, "high": 80}.get(category or ""),
        category=category,
        confidence="normal",
        computed_at=NOW - as_of_ago,
        as_of=NOW - as_of_ago,
    )


def evaluate(
    opportunities: Sequence[OpportunityFacts] = (),
    signals: Sequence[SignalFacts] = (),
    *,
    snap: SnapshotFacts | None = None,
    activity: ActivityFacts | None = RECENT,
    owner: uuid.UUID | None = OWNER,
    thresholds: dict[str, CurrencyThresholds] = USD,
    now: datetime = NOW,
) -> tuple[CompanyPriority, list[OpportunityPriority]]:
    company = CompanyFacts(COMPANY, "Acme", owner)
    mine = [s for s in rules.effective_signals(signals, now) if s.company_id == COMPANY]
    engagement = rules.evaluate_engagement(snap, mine, activity, now)
    opp_results = [
        r
        for o in opportunities
        if (
            r := rules.evaluate_opportunity(
                o,
                signals=signals,
                company_activity=activity,
                engagement=engagement if o.company_id else None,
                thresholds=thresholds,
                now=now,
            )
        )
        is not None
    ]
    result = rules.evaluate_company(
        company,
        snapshot=snap,
        signals=signals,
        opportunities=opp_results,
        activity=activity,
        now=now,
    )
    return result, opp_results


# --- parameters and vocabularies ----------------------------------------------------------


def test_parameters_are_the_approved_priority_v1() -> None:
    assert rules.MODEL_VERSION == "priority-v1"
    assert rules.PARAMETERS == {
        "close_soon_days": 14,
        "close_quarter_days": 45,
        "recent_activity_days": 30,
        "stalled_activity_days": 21,
        "low_probability_below": "20",
        "probability_high_at": "70",
        "probability_medium_at": "40",
        "amount_high_percentile": "p75",
        "amount_medium_percentile": "p50",
        "amount_min_known_per_currency": 5,
        "stale_after_hours": 48,
        "engagement_window_days": 90,
        "set_close_date_probability_at": "40",
        "signal_expiry_warning_days": 3,
        "max_actions": 3,
    }


def test_r1_every_signal_type_feeds_exactly_one_dimension() -> None:
    assert set(rules.SIGNAL_DIMENSION) == set(MANUAL_TYPES) | set(DERIVED_TYPES)
    assert len(rules.SIGNAL_DIMENSION) == 14
    assert set(rules.SIGNAL_DIMENSION.values()) == {"urgency", "importance", "engagement"}
    assert {k for k, v in rules.SIGNAL_DIMENSION.items() if v == "urgency"} == {
        "inbound_interest",
        "meeting_momentum",
        "competitor_evaluation",
        "other",
    }
    assert {k for k, v in rules.SIGNAL_DIMENSION.items() if v == "engagement"} == {
        "engagement_rising",
        "champion_identified",
        "executive_engagement",
    }


# --- T1 / T2: tier ------------------------------------------------------------------------------

MATRIX = {
    "now": ["P1", "P1", "P2", "P2", "P2"],
    "soon": ["P1", "P2", "P3", "P3", "P3"],
    "later": ["P2", "P3", "P3", "P3", "none"],
    "none": ["P3", "P3", "none", "none", "none"],
}


@pytest.mark.parametrize("urgency", list(MATRIX))
@pytest.mark.parametrize("importance_index", range(5))
def test_t1_tier_matrix(urgency: str, importance_index: int) -> None:
    importance = rules.IMPORTANCE_LEVELS[importance_index]
    expected = MATRIX[urgency][importance_index]
    assert rules.tier_for(urgency, importance, False)[0] == expected
    # The engagement floor lifts "none" to P3 and never above P3.
    with_floor = rules.tier_for(urgency, importance, True)[0]
    assert with_floor == (expected if expected != "none" else "P3")


def test_t1_decided_by() -> None:
    assert rules.tier_for("now", "high", True) == ("P1", "matrix")
    assert rules.tier_for("none", "none", True) == ("P3", "engagement")
    assert rules.tier_for("soon", "low", True) == ("P3", "both")
    assert rules.tier_for("none", "none", False) == ("none", "matrix")


def test_t2_confidence_never_changes_the_tier() -> None:
    weak, _ = evaluate(
        [opp(probability="90", amount=None, close_in=5, last_activity_at=None)],
        activity=ActivityFacts(),
    )
    strong, _ = evaluate([opp(probability="90", amount="150.00", close_in=5)])
    assert weak.confidence.level == "low" and strong.confidence.level == "high"
    assert weak.tier == strong.tier == "P1"


# --- I1-I3: probability, amount, deal value ----------------------------------------------------


@pytest.mark.parametrize(
    ("value", "level"),
    [
        (None, None),
        ("0", "low"),
        ("39.99", "low"),
        ("40", "medium"),
        ("69.99", "medium"),
        ("70", "high"),
        ("100", "high"),
    ],
)
def test_i1_probability_level(value: str | None, level: str | None) -> None:
    assert rules.probability_level(Decimal(value) if value is not None else None) == level


@pytest.mark.parametrize(
    ("amount", "currency", "expected"),
    [
        ("99.99", "USD", ("low", None)),
        ("100.00", "USD", ("medium", None)),  # inclusive p50
        ("199.99", "USD", ("medium", None)),
        ("200.00", "USD", ("high", None)),  # inclusive p75
        (None, "USD", (None, "amount_unknown")),
        ("500.00", None, (None, "currency_unknown")),
        ("500.00", "EUR", (None, "currency_threshold_unavailable")),  # no thresholds
    ],
)
def test_i2_amount_level_within_its_own_currency(
    amount: str | None, currency: str | None, expected: tuple[str | None, str | None]
) -> None:
    assert rules.amount_level(Decimal(amount) if amount else None, currency, USD) == expected


def test_i2_needs_five_known_amounts_in_the_currency() -> None:
    four = {"USD": CurrencyThresholds("USD", 4, Decimal("100"), Decimal("200"))}
    assert rules.amount_level(Decimal("999"), "USD", four) == (
        None,
        "currency_threshold_unavailable",
    )


DEAL_VALUE = {
    ("high", "high"): ("high", False),
    ("high", "medium"): ("high", False),
    ("high", "low"): ("medium", False),
    ("high", None): ("medium", True),
    ("medium", "high"): ("high", False),
    ("medium", "medium"): ("medium", False),
    ("medium", "low"): ("low", False),
    ("medium", None): ("low", True),
    ("low", "high"): ("medium", False),
    ("low", "medium"): ("low", False),
    ("low", "low"): ("low", False),
    ("low", None): ("low", True),
    (None, "high"): ("medium", True),
    (None, "medium"): ("low", True),
    (None, "low"): ("low", True),
    (None, None): (None, False),
}


@pytest.mark.parametrize(("inputs", "expected"), list(DEAL_VALUE.items()))
def test_i3_deal_value_matrix(
    inputs: tuple[str | None, str | None], expected: tuple[str | None, bool]
) -> None:
    assert rules.deal_value(*inputs) == expected


# --- F5 conflict cases C1-C12 --------------------------------------------------------------------


def _importance(o: OpportunityFacts, signals: Sequence[SignalFacts] = ()) -> DimensionResult:
    result = rules.evaluate_opportunity(
        o, signals=signals, company_activity=RECENT, engagement=None, thresholds=USD, now=NOW
    )
    assert result is not None
    return result.importance


def test_c1_high_probability_low_amount() -> None:
    assert _importance(opp(probability="90", amount="50.00")).level == "medium"


def test_c2_low_probability_high_amount() -> None:
    assert _importance(opp(probability="10", amount="250.00")).level == "medium"


def test_c3_high_probability_unknown_amount_keeps_level_but_shows_incomplete_evidence() -> None:
    o = opp(probability="90", amount=None, close_in=60)
    result = rules.evaluate_opportunity(
        o, signals=(), company_activity=RECENT, engagement=None, thresholds=USD, now=NOW
    )
    assert result is not None
    assert result.importance.level == "medium"
    value = result.importance.reasons[0]
    assert value.code == "deal_value" and value.incomplete == ("amount_unknown",)
    assert "incomplete_commercial_evidence" in result.importance.notes
    assert result.confidence.level == "medium"  # one-step-down rule
    assert "incomplete_commercial_evidence" in result.confidence.notes


def test_c4_low_probability_unknown_amount() -> None:
    importance = _importance(opp(probability="10", amount=None))
    assert importance.level == "low" and importance.penalty == 1


def test_c5_currency_with_too_few_amounts_is_unknown() -> None:
    o = opp(probability="90", amount="999.00", currency="EUR")
    importance = _importance(o)
    assert importance.level == "medium"  # one step down from high probability
    assert importance.reasons[0].incomplete == ("currency_threshold_unavailable",)


def test_c6_company_takes_the_strongest_opportunity() -> None:
    result, _ = evaluate(
        [
            opp(probability="10", amount="50.00"),
            opp(probability="90", amount="250.00"),
            opp(probability=None, amount=None),
        ]
    )
    assert result.importance.level == "high" and result.importance.penalty == 0


def test_c7_unknown_sibling_lowers_confidence() -> None:
    result, _ = evaluate(
        [opp(probability="10", amount="50.00"), opp(probability=None, amount=None)]
    )
    assert result.importance.level == "low" and result.importance.penalty == 1
    assert "unknown_commercial_evidence_could_be_higher" in result.importance.notes


def test_c8_multiple_manual_signals_take_the_strongest_severity() -> None:
    result, _ = evaluate(
        [], [sig("budget_confirmed", severity="high"), sig("funding", severity="low")]
    )
    assert result.importance.level == "high"
    assert sorted(r.signal_type or "" for r in result.importance.reasons) == [
        "budget_confirmed",
        "funding",
    ]


def test_c9_automatic_deal_signals_add_reasons_not_importance() -> None:
    o = opp(probability="10", amount="50.00")
    deal = [
        sig(t, opportunity_id=o.id)
        for t in (
            "new_opportunity",
            "opportunity_probability_increased",
            "opportunity_value_increased",
        )
    ]
    importance = _importance(o, deal)
    assert importance.level == "low"
    automatic = [r for r in importance.reasons if r.source == "derived"]
    assert len(automatic) == 3 and not any(r.contributes for r in automatic)


def test_c10_strong_commercial_evidence_with_stale_engagement() -> None:
    result, _ = evaluate(
        [opp(probability="90", amount="250.00", close_in=20)],
        snap=snapshot("medium", as_of_ago=timedelta(hours=72)),
    )
    assert result.tier == "P1" and result.engagement.possibly_stale
    assert result.confidence.level == "high"  # engagement did not decide the tier


def test_c11_everything_unknown() -> None:
    result, opps = evaluate([opp(probability=None, amount=None)])
    assert opps[0].importance.level == "unknown" and result.importance.level == "unknown"


def test_c12_no_commercial_context_is_none() -> None:
    result, _ = evaluate([])
    assert result.importance.level == "none"


# --- U1-U11: urgency


def _urgency(o: OpportunityFacts, activity: ActivityFacts | None = RECENT) -> DimensionResult:
    return rules.opportunity_date_urgency(o, activity, NOW)


@pytest.mark.parametrize(
    ("close_in", "code", "level"),
    [
        (None, "close_date_missing", "none"),  # U1
        (-1, "close_date_overdue", "now"),  # U2
        (0, "closing_soon", "now"),  # U5 (today counts)
        (14, "closing_soon", "now"),
        (15, "closing_this_quarter", "soon"),  # U6
        (45, "closing_this_quarter", "soon"),
        (46, "closing_later", "later"),  # U7
    ],
)
def test_u1_u7_close_date_bands(close_in: int | None, code: str, level: str) -> None:
    result = _urgency(opp(probability="50", close_in=close_in))
    assert [r.code for r in result.reasons] == [code] and result.level == level


def test_u3_low_probability_wins_over_no_activity() -> None:
    result = _urgency(opp(probability="19.99", close_in=5), ActivityFacts())
    assert [r.code for r in result.reasons] == ["closing_soon_low_probability"]
    assert result.level == "soon" and result.penalty == 1
    at_20 = _urgency(opp(probability="20", close_in=5))
    assert [r.code for r in at_20.reasons] == ["closing_soon"]


def test_u4_closing_soon_without_activity_in_30_days() -> None:
    stale = ActivityFacts(last_completed_at=NOW - 31 * D)
    result = _urgency(opp(probability="50", close_in=5), stale)
    assert [r.code for r in result.reasons] == ["closing_soon_no_activity"]
    assert result.level == "now" and result.penalty == 2
    edge = ActivityFacts(last_completed_at=NOW - 30 * D)  # exactly 30 days still counts
    assert [r.code for r in _urgency(opp(probability="50", close_in=5), edge).reasons] == [
        "closing_soon"
    ]
    # Activity on the opportunity itself also counts.
    own = opp(probability="50", close_in=5, last_activity_at=NOW - 2 * D)
    assert [r.code for r in _urgency(own, ActivityFacts()).reasons] == ["closing_soon"]


def test_u8_stalled_high_probability() -> None:
    stalled = _urgency(
        opp(probability="70", close_in=100), ActivityFacts(last_completed_at=NOW - 22 * D)
    )
    assert {r.code for r in stalled.reasons} == {"closing_later", "stalled_high_probability"}
    assert stalled.level == "soon"
    fresh = _urgency(
        opp(probability="70", close_in=100), ActivityFacts(last_completed_at=NOW - 21 * D)
    )
    assert {r.code for r in fresh.reasons} == {"closing_later"}
    low = _urgency(opp(probability="69.99", close_in=100), ActivityFacts())
    assert {r.code for r in low.reasons} == {"closing_later"}


def test_u9_inbound_interest_answered_or_not() -> None:
    inbound_at = NOW - 2 * D
    signal = sig("inbound_interest", latest_inbound_at=inbound_at)
    cases = [
        (ActivityFacts(), "now"),  # nothing after: unanswered
        (ActivityFacts(last_outbound_at=inbound_at - D), "now"),  # answered BEFORE: still open
        (ActivityFacts(last_outbound_at=inbound_at + timedelta(hours=1)), "soon"),
        (ActivityFacts(last_meeting_at=inbound_at + timedelta(hours=1)), "soon"),
    ]
    for activity, level in cases:
        result, _ = evaluate([], [signal], activity=activity)
        assert result.urgency.level == level, activity
        assert len(result.urgency.reasons) == 1  # R4: never a second reason
    unknown_time = sig("inbound_interest", latest_inbound_at=None)
    assert evaluate([], [unknown_time], activity=ActivityFacts())[0].urgency.level == "soon"
    assert evaluate([], [sig("meeting_momentum")])[0].urgency.level == "soon"


@pytest.mark.parametrize("signal_type", ["competitor_evaluation", "other"])
@pytest.mark.parametrize(
    ("severity", "level"), [("high", "now"), ("medium", "soon"), ("low", "later")]
)
def test_u10_manual_urgency_signals_follow_severity(
    signal_type: str, severity: str, level: str
) -> None:
    result, _ = evaluate([], [sig(signal_type, severity=severity)])
    assert result.urgency.level == level
    assert result.urgency.reasons[0].source == "manual"


def test_u11_company_urgency_is_the_max_and_expiry_adds_none() -> None:
    result, _ = evaluate(
        [opp(probability="50", close_in=100), opp(probability="50", close_in=20)],
        [sig("budget_confirmed", expires_in=timedelta(hours=1))],  # expiring, importance-type
    )
    assert result.urgency.level == "soon"
    assert {r.code for r in result.urgency.reasons} == {"closing_later", "closing_this_quarter"}


# --- S1 / R6: effective signals only --------------------------------------------------------------


@pytest.mark.parametrize(
    ("status", "expires_in"),
    [("dismissed", 10 * D), ("resolved", 10 * D), ("active", timedelta(0)), ("active", -D)],
)
def test_s1_r6_dismissed_resolved_and_expired_signals_never_count(
    status: str, expires_in: timedelta
) -> None:
    signals = [
        sig("budget_confirmed", severity="high", status=status, expires_in=expires_in),
        sig("competitor_evaluation", severity="high", status=status, expires_in=expires_in),
        sig("champion_identified", severity="high", status=status, expires_in=expires_in),
    ]
    result, _ = evaluate([], signals)
    assert (result.tier, result.urgency.level, result.importance.level) == ("none", "none", "none")
    assert not result.engagement.floor
    assert rules.effective_signals(signals, NOW) == []


def test_s1_boundaries() -> None:
    assert rules.is_effective(sig("other", expires_in=timedelta(seconds=1)), NOW)
    assert not rules.is_effective(sig("other", expires_in=timedelta(0)), NOW)
    assert rules.is_effective(sig("other", expires_in=None), NOW)


# --- R2 / R3 / R5 / R7 / R8


def test_r2_a_second_signal_of_the_same_level_changes_nothing() -> None:
    one, _ = evaluate([], [sig("budget_confirmed", severity="medium")])
    two, _ = evaluate(
        [],
        [sig("budget_confirmed", severity="medium"), sig("expansion_interest", severity="medium")],
    )
    assert (one.tier, one.importance.level) == (two.tier, two.importance.level)


def test_r3_activity_raises_the_tier_once_engagement_caps_at_p3() -> None:
    inbound = sig("inbound_interest", latest_inbound_at=NOW - D)
    base, _ = evaluate([], [inbound], activity=ActivityFacts())
    engaged, _ = evaluate([], [inbound], snap=snapshot("high"), activity=ActivityFacts())
    assert base.tier == engaged.tier == "P2"
    only_engaged, _ = evaluate([], [], snap=snapshot("high"))
    assert only_engaged.tier == "P3"  # engagement alone never above P3
    rising, _ = evaluate([], [sig("engagement_rising", severity="high")])
    assert rising.tier == "P3" and rising.engagement.rising


def test_r5_one_opportunity_one_importance() -> None:
    o = opp(probability="50", amount="150.00")  # medium deal value
    plain, _ = evaluate([o])
    noisy, _ = evaluate(
        [o],
        [sig(t, opportunity_id=o.id) for t in ("new_opportunity", "opportunity_value_increased")],
    )
    assert plain.importance.level == noisy.importance.level == "medium"


def test_r7_manual_and_automatic_reasons_stay_distinct() -> None:
    o = opp(probability="50", amount="150.00")
    result, _ = evaluate(
        [o],
        [
            sig("budget_confirmed", severity="medium", opportunity_id=o.id),
            sig("new_opportunity", opportunity_id=o.id),
        ],
    )
    sources = {(r.signal_type, r.source) for r in result.importance.reasons if r.signal_type}
    assert sources == {("budget_confirmed", "manual"), ("new_opportunity", "derived")}


def _evidence_by_dimension(
    result: CompanyPriority | OpportunityPriority,
) -> dict[tuple[Any, ...], set[str]]:
    seen: dict[tuple[Any, ...], set[str]] = {}
    for dimension in (result.urgency, result.importance, result.engagement):
        for reason in dimension.reasons:
            for ev in reason.evidence:
                key = (
                    (ev.type, ev.id)
                    if ev.type in ("signal", "activity", "snapshot")
                    else (
                        ev.type,
                        ev.id,
                        ev.field,
                    )
                )
                seen.setdefault(key, set()).add(reason.dimension)
    return seen


def test_r8_evidence_appears_in_one_dimension_only() -> None:
    a = opp(probability="80", amount="250.00", close_in=10)
    b = opp(probability="75", amount=None, close_in=None)
    signals = [
        sig("inbound_interest", latest_inbound_at=NOW - D),
        sig("budget_confirmed", severity="high", opportunity_id=a.id),
        sig("opportunity_probability_increased", opportunity_id=a.id),
        sig("new_opportunity", opportunity_id=b.id),
        sig("engagement_rising"),
        sig("champion_identified", severity="high"),
        sig("competitor_evaluation", severity="low"),
    ]
    result, opps = evaluate(
        [a, b],
        signals,
        snap=snapshot("high"),
        activity=ActivityFacts(last_completed_at=NOW - 25 * D),
    )
    for entity in (result, *opps):
        for key, dimensions in _evidence_by_dimension(entity).items():
            assert len(dimensions) == 1, (key, dimensions)


# --- E1-E4: engagement


@pytest.mark.parametrize(
    ("snap", "level", "floor"),
    [
        (None, "unknown", False),
        (snapshot(None), "insufficient", False),
        (snapshot("low"), "low", False),
        (snapshot("medium"), "medium", False),
        (snapshot("high"), "high", True),
    ],
)
def test_e1_engagement_level(snap: SnapshotFacts | None, level: str, floor: bool) -> None:
    result = rules.evaluate_engagement(snap, [], RECENT, NOW)
    assert (result.level, result.floor) == (level, floor)


def test_e3_manual_engagement_signals_lift_only_when_high() -> None:
    high = rules.evaluate_engagement(
        None, [sig("executive_engagement", severity="high")], None, NOW
    )
    medium = rules.evaluate_engagement(
        None, [sig("executive_engagement", severity="medium")], None, NOW
    )
    assert high.floor and not medium.floor
    assert [r.signal_type for r in medium.reasons] == ["executive_engagement"]  # still shown


def test_e4_possibly_stale() -> None:
    def stale(hours: int, activity: bool) -> bool:
        return rules.evaluate_engagement(
            snapshot("high", as_of_ago=timedelta(hours=hours)),
            [],
            ActivityFacts(has_counted_activity_in_window=activity),
            NOW,
        ).possibly_stale

    assert stale(49, True) and not stale(47, True) and not stale(49, False)


def test_stale_engagement_lowers_confidence_only_when_it_decides() -> None:
    result, _ = evaluate([], [], snap=snapshot("high", as_of_ago=timedelta(hours=72)))
    assert result.tier == "P3" and result.confidence.level == "medium"
    assert "engagement_possibly_stale" in result.confidence.notes


# --- C1-C3: confidence


def test_confidence_penalties() -> None:
    no_activity, _ = evaluate(
        [opp(probability=None, amount=None, close_in=5)], activity=ActivityFacts()
    )
    assert no_activity.confidence.level == "low"  # U4 costs two steps
    overdue, _ = evaluate([opp(probability="80", amount="250.00", close_in=-3)])
    assert overdue.tier == "P1" and overdue.confidence.level == "medium"
    manual_low, _ = evaluate([], [sig("competitor_evaluation", severity="high", confidence="low")])
    assert manual_low.tier == "P2" and manual_low.confidence.level == "medium"


def test_confidence_uses_the_strongest_valid_evidence() -> None:
    result, _ = evaluate(
        [
            opp(probability="80", amount="250.00", close_in=-3),  # now, -1
            opp(probability="80", amount="250.00", close_in=5),  # now, 0
        ]
    )
    assert result.urgency.penalty == 0 and result.confidence.level == "high"


def test_confidence_never_drops_below_low() -> None:
    result, _ = evaluate([opp(probability="90", amount=None, close_in=5)], activity=ActivityFacts())
    assert result.confidence.level == "low"  # 2 (U4) + 1 (one factor unknown) = 3 steps


# --- A1-A9: actions


def _codes(result: CompanyPriority | OpportunityPriority) -> list[str]:
    return [a.code for a in result.actions]


def test_actions_are_suggestions_with_evidence() -> None:
    result, _ = evaluate(
        [opp(probability=None, amount=None, close_in=-2)],
        [sig("inbound_interest", latest_inbound_at=NOW - D)],
        activity=ActivityFacts(),
    )
    # Unanswered inbound (company) + overdue close date (its opportunity); nothing else
    # applies: no close date within 45 days, no expiring signal, an owner exists.
    assert _codes(result) == ["reply_to_customer", "update_close_date"]
    assert [(a.entity_type, a.company_id) for a in result.actions] == [
        ("company", COMPANY),
        ("opportunity", COMPANY),
    ]
    for action in result.actions:
        assert action.suggestion_only is True and action.evidence and action.reason and action.text
        assert action.entity_type in ("company", "opportunity")


def test_a2_a3_a4_opportunity_actions() -> None:
    overdue = rules.evaluate_opportunity(
        opp(probability="50", close_in=-1),
        signals=(),
        company_activity=RECENT,
        engagement=None,
        thresholds=USD,
        now=NOW,
    )
    assert overdue is not None and _codes(overdue) == ["update_close_date"]
    quiet = rules.evaluate_opportunity(
        opp(probability="50", close_in=5),
        signals=(),
        company_activity=ActivityFacts(),
        engagement=None,
        thresholds=USD,
        now=NOW,
    )
    assert quiet is not None and _codes(quiet) == ["reengage_account"]
    unknown_probability = rules.evaluate_opportunity(
        opp(probability=None, close_in=30),
        signals=(),
        company_activity=RECENT,
        engagement=None,
        thresholds=USD,
        now=NOW,
    )
    assert unknown_probability is not None and _codes(unknown_probability) == [
        "confirm_probability"
    ]


def test_a6_set_close_date_needs_probability_40_or_a_deal_signal() -> None:
    def codes(o: OpportunityFacts, signals: Sequence[SignalFacts] = ()) -> list[str]:
        result = rules.evaluate_opportunity(
            o, signals=signals, company_activity=RECENT, engagement=None, thresholds=USD, now=NOW
        )
        assert result is not None
        return _codes(result)

    assert codes(opp(probability="40", close_in=None)) == ["set_close_date"]
    assert codes(opp(probability="39.99", close_in=None)) == []
    nodate = opp(probability=None, close_in=None)
    assert codes(nodate, [sig("new_opportunity", opportunity_id=nodate.id)]) == ["set_close_date"]


def test_a5_schedule_meeting_and_a7_review_signal_and_a8_assign_owner() -> None:
    result, _ = evaluate(
        [opp(probability="50", amount="150.00", close_in=20)],
        [sig("other", severity="high", expires_in=2 * D)],
        owner=None,
    )
    assert result.tier == "P1"
    assert _codes(result) == ["schedule_meeting", "review_signal", "assign_owner"]
    booked, _ = evaluate(
        [opp(probability="50", amount="150.00", close_in=20)],
        activity=ActivityFacts(last_completed_at=NOW - D, next_meeting_at=NOW + 3 * D),
    )
    assert "schedule_meeting" not in _codes(booked)
    later_expiry, _ = evaluate([], [sig("other", severity="low", expires_in=4 * D)])
    assert "review_signal" not in _codes(later_expiry)
    # later urgency x low importance = P3 (no owner needed below P2)
    p3, _ = evaluate(
        [], [sig("other", severity="low"), sig("budget_confirmed", severity="low")], owner=None
    )
    assert p3.tier == "P3" and "assign_owner" not in _codes(p3)


def test_a9_link_company_only_on_opportunities() -> None:
    orphan = rules.evaluate_opportunity(
        opp(company_id=None, probability="50", close_in=60),
        signals=(),
        company_activity=None,
        engagement=None,
        thresholds=USD,
        now=NOW,
    )
    assert orphan is not None and _codes(orphan) == ["link_company"]
    assert orphan.engagement.level == "unknown"


def test_actions_are_capped_at_three_in_catalog_order() -> None:
    result, _ = evaluate(
        [
            opp(name="A", probability=None, close_in=-1),
            opp(name="B", probability=None, close_in=5),
            opp(name="C", probability="80", close_in=None),
        ],
        [sig("inbound_interest", latest_inbound_at=NOW - D), sig("other", expires_in=D)],
        activity=ActivityFacts(),
        owner=None,
    )
    assert len(result.actions) == 3
    order = [rules.ACTION_CATALOG.index(a.code) for a in result.actions]
    assert order == sorted(order) and result.actions[0].code == "reply_to_customer"


# --- O1 / O2: ordering and tie-breaking


def _company(
    name: str,
    *,
    id: int,
    tier: str = "P2",
    urgency: str = "soon",
    importance: str = "medium",
    confidence: str = "high",
    engagement: str = "medium",
    score: int | None = 50,
    latest: datetime | None = None,
) -> CompanyPriority:
    return CompanyPriority(
        company_id=_id(id),
        name=name,
        model_version=rules.MODEL_VERSION,
        evaluated_at=NOW,
        tier=tier,
        urgency=DimensionResult(urgency, ()),
        importance=DimensionResult(importance, ()),
        engagement=EngagementResult(engagement, score, False, False, False, ()),
        confidence=Confidence(confidence, ()),
        actions=(),
        latest_fact_at=latest,
    )


def test_o1_company_order_uses_every_key_in_turn() -> None:
    expected = [
        _company("t1", id=1, tier="P1"),
        _company("u1", id=2, urgency="now"),
        _company("i1", id=3, importance="high"),
        _company("c1", id=4),  # confidence high (all below: medium unless stated)
        _company("e1", id=5, confidence="medium", engagement="high"),
        _company("s1", id=6, confidence="medium", score=60),
        _company("s2", id=7, confidence="medium", score=50, latest=NOW),
        _company("s3", id=8, confidence="medium", score=50, latest=NOW - D),
        _company("Alpha", id=10, confidence="medium", score=50),
        _company("alpha", id=9, confidence="medium", score=50),  # same name case-folded: id decides
        _company("beta", id=11, confidence="medium", score=None),
        _company("z", id=12, tier="P3"),
    ]
    for shuffled in (expected[::-1], [*expected[1::2], *expected[::2]]):
        assert [c.name for c in rules.rank_companies(shuffled)] == [
            "t1",
            "u1",
            "i1",
            "c1",
            "e1",
            "s1",
            "s2",
            "s3",
            "alpha",  # id ...09 before ...0a: the final tie-breaker
            "Alpha",
            "beta",  # NULL engagement score sorts last
            "z",
        ]


def test_ranking_hides_tier_none_by_default() -> None:
    items = [_company("a", id=1, tier="none"), _company("b", id=2)]
    assert [c.name for c in rules.rank_companies(items)] == ["b"]
    assert [c.name for c in rules.rank_companies(items, include_none=True)] == ["b", "a"]


def _opportunity(
    name: str,
    *,
    id: int,
    tier: str = "P2",
    overdue: int = 0,
    close: date | None = None,
    probability: str | None = None,
    importance: str = "medium",
) -> OpportunityPriority:
    empty = DimensionResult("none", ())
    return OpportunityPriority(
        opportunity_id=_id(id),
        company_id=COMPANY,
        name=name,
        model_version=rules.MODEL_VERSION,
        evaluated_at=NOW,
        tier=tier,
        urgency=DimensionResult("now", ()),
        importance=DimensionResult(importance, ()),
        engagement=EngagementResult("unknown", None, False, False, False, ()),
        confidence=Confidence("high", ()),
        actions=(),
        days_overdue=overdue,
        expected_close_date=close,
        probability=Decimal(probability) if probability is not None else None,
        date_urgency=empty,
        deal_value=None,
    )


def test_o2_opportunity_order() -> None:
    expected = [
        _opportunity("p1", id=1, tier="P1"),
        _opportunity("overdue-9", id=2, overdue=9),
        _opportunity("overdue-2", id=3, overdue=2),
        _opportunity("close-soon", id=4, close=TODAY + D),
        _opportunity("close-later-80", id=5, close=TODAY + 5 * D, probability="80"),
        _opportunity("close-later-20", id=6, close=TODAY + 5 * D, probability="20"),
        _opportunity("close-later-null", id=7, close=TODAY + 5 * D),
        _opportunity("no-date-a", id=8),
        _opportunity("no-date-b", id=9, importance="low"),
    ]
    shuffled = expected[::-1]
    assert [o.name for o in rules.rank_opportunities(shuffled)] == [o.name for o in expected]


# --- D1: determinism, empty and invalid input


def test_d1_same_input_and_now_give_identical_results() -> None:
    opportunities = [
        opp(id=_id(1), name="A", probability="80", amount="250.00", close_in=10),
        opp(id=_id(2), name="B", probability=None, amount="50.00", close_in=None),
    ]
    signals = [
        sig("inbound_interest", id=_id(3), latest_inbound_at=NOW - D),
        sig("budget_confirmed", id=_id(4), severity="high", opportunity_id=_id(1)),
        sig("engagement_rising", id=_id(5)),
    ]
    snap = SnapshotFacts(_id(6), "scored", 80, "high", "normal", NOW - D, NOW - D)
    first = evaluate(opportunities, signals, snap=snap)
    second = evaluate(list(reversed(opportunities)), list(reversed(signals)), snap=snap)
    assert first[0] == second[0]
    assert sorted(first[1], key=rules.opportunity_sort_key) == sorted(
        second[1], key=rules.opportunity_sort_key
    )


def test_empty_company() -> None:
    result, _ = evaluate([], [], activity=None)
    assert (result.tier, result.urgency.level, result.importance.level) == ("none", "none", "none")
    assert result.engagement.level == "unknown" and result.confidence.level == "high"
    assert result.actions == () and result.latest_fact_at is None


def test_closed_opportunities_have_no_priority() -> None:
    for status in ("won", "lost"):
        assert (
            rules.evaluate_opportunity(
                opp(status=status),
                signals=(),
                company_activity=None,
                engagement=None,
                thresholds=USD,
                now=NOW,
            )
            is None
        )


def test_signals_of_other_companies_are_ignored() -> None:
    other = uuid.uuid4()
    result, _ = evaluate([], [sig("budget_confirmed", severity="high", company_id=other)])
    assert result.importance.level == "none"


def test_naive_datetimes_are_refused() -> None:
    with pytest.raises(ValueError, match="naive"):
        evaluate([], [], now=NOW.replace(tzinfo=None))


# --- Sprint 4E-3a performance: behaviour-preserving helpers


_ZONES = (
    timezone(timedelta(hours=5, minutes=30)),
    timezone(timedelta(hours=-8)),
    # Zero offset but NOT the datetime.UTC singleton (timezone(timedelta(0)) without a
    # name IS the singleton), so it must take the conversion path, not the fast path.
    timezone(timedelta(0), "GMT"),
)


def test_the_zero_offset_zone_is_not_the_utc_singleton() -> None:
    assert _ZONES[2] is not UTC and _ZONES[2].utcoffset(None) == timedelta(0)


def test_aware_returns_utc_values_unchanged() -> None:
    assert rules._aware(NOW) is NOW  # the fast path: same object, as astimezone(UTC) gives
    assert NOW.astimezone(UTC) is NOW  # ...which is what the original code returned


@pytest.mark.parametrize("zone", _ZONES)
def test_aware_converts_other_zones_to_utc(zone: timezone) -> None:
    value = NOW.astimezone(zone)
    result = rules._aware(value)
    assert result == NOW and result.tzinfo is UTC
    assert repr(result) == repr(value.astimezone(UTC)) and result.isoformat() == NOW.isoformat()


@pytest.mark.parametrize(
    "naive",
    [
        NOW.replace(tzinfo=None),
        datetime(2026, 1, 1),  # deliberately naive
    ],
)
def test_aware_still_refuses_naive_values(naive: datetime) -> None:
    with pytest.raises(ValueError, match="naive"):
        rules._aware(naive)
    # Also when only ONE input deep inside an evaluation is naive (here an expiry).
    naive_expiry = SignalFacts(
        _id(1), COMPANY, None, "manual", "other", "low", "low", "active", NOW - D, naive
    )
    with pytest.raises(ValueError, match="naive"):
        evaluate([], [naive_expiry])


def _rich_inputs(
    zone: timezone | None,
) -> tuple[list[OpportunityFacts], list[SignalFacts], SnapshotFacts, ActivityFacts, datetime]:
    """One fixture touching every datetime input; ``zone`` re-expresses them all."""

    def t(value: datetime) -> datetime:
        return value.astimezone(zone) if zone else value

    opportunities = [
        opp(id=_id(1), name="A", probability="80", amount="250.00", close_in=10),
        opp(id=_id(2), name="B", probability="90", amount="50.00", close_in=None),
        opp(id=_id(3), name="C", probability="10", close_in=-3, last_activity_at=t(NOW - 2 * D)),
        opp(id=_id(4), name="D", probability="75", close_in=20, last_activity_at=t(NOW - 40 * D)),
    ]
    signals = [
        replace(
            sig("inbound_interest", id=_id(10), latest_inbound_at=t(NOW - D)),
            observed_at=t(NOW - 2 * D),
            last_observed_at=t(NOW - D),
            expires_at=t(NOW + 3 * D),
        ),
        replace(sig("budget_confirmed", id=_id(11), severity="high", opportunity_id=_id(1))),
        replace(sig("engagement_rising", id=_id(12)), observed_at=t(NOW - 5 * D)),
        replace(sig("competitor_evaluation", id=_id(13)), expires_at=t(NOW + 2 * D)),
        replace(sig("hiring", id=_id(14)), expires_at=t(NOW - D)),  # expired
    ]
    snap = SnapshotFacts(_id(20), "scored", 80, "high", "normal", t(NOW - 3 * D), t(NOW - 3 * D))
    activity = ActivityFacts(
        last_completed_at=t(NOW - 2 * D),
        last_outbound_at=t(NOW - 3 * D),
        last_meeting_at=t(NOW - 10 * D),
        next_meeting_at=None,
        has_counted_activity_in_window=True,
    )
    return opportunities, signals, snap, activity, t(NOW)


@pytest.mark.parametrize("zone", _ZONES)
def test_non_utc_inputs_give_exactly_the_utc_results(zone: timezone) -> None:
    """The same instants expressed in another zone yield identical results
    (every datetime is normalized to UTC before it is compared or returned)."""
    reference = _rich_inputs(None)
    shifted = _rich_inputs(zone)
    assert shifted[4].tzinfo is not UTC  # the inputs really are in another zone
    results = [
        evaluate(opps, signals, snap=snap, activity=activity, now=now)
        for opps, signals, snap, activity, now in (reference, shifted)
    ]
    assert repr(results[0]) == repr(results[1])  # byte-identical, incl. evidence text
    company, opportunities = results[0]
    assert company.tier != "none" and company.actions and len(opportunities) == 4


def _original_reason_key(reason: rules.Reason) -> tuple[Any, ...]:
    """The pre-4E-3a implementation, kept verbatim as the reference."""
    rank = {**rules._URGENCY_RANK, **rules._IMPORTANCE_RANK, **rules._ENGAGEMENT_RANK}
    return (
        not reason.contributes,
        rank.get(reason.level, 99),
        reason.code,
        tuple(str(e.id) for e in reason.evidence),
    )


def test_reason_key_is_identical_to_the_original() -> None:
    levels = (
        *rules.URGENCY_LEVELS,
        *rules.IMPORTANCE_LEVELS,
        *rules.ENGAGEMENT_LEVELS,
        "not-a-level",
    )
    assert rules._REASON_LEVEL_RANK == {
        **rules._URGENCY_RANK,
        **rules._IMPORTANCE_RANK,
        **rules._ENGAGEMENT_RANK,
    }
    reasons = [
        rules.Reason(
            code=code,
            dimension="urgency",
            level=level,
            text="t",
            evidence=evidence,
            contributes=contributes,
        )
        for level in levels
        for contributes in (True, False)
        for code in ("b_code", "a_code")
        for evidence in ((), (rules.Evidence("signal", _id(2)), rules.Evidence("signal", _id(1))))
    ]
    for reason in reasons:
        assert rules._reason_key(reason) == _original_reason_key(reason)
    assert sorted(reasons, key=rules._reason_key) == sorted(reasons, key=_original_reason_key)
    # Shared names keep the LAST dictionary's rank ("unknown" -> engagement, "none" -> importance).
    assert rules._REASON_LEVEL_RANK["unknown"] == rules._ENGAGEMENT_RANK["unknown"]
    assert rules._REASON_LEVEL_RANK["none"] == rules._IMPORTANCE_RANK["none"]
