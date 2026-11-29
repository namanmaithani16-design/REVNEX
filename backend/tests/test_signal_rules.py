"""Deterministic buying-signal rules, signals-v1 (Sprint 4D-3): pure functions."""

import uuid
from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest

from app.modules.signals import rules
from app.modules.signals.rules import (
    ActivityFact,
    ChangeRef,
    OpportunityState,
    Rule,
    SkipReason,
    SnapshotFact,
)

NOW = datetime(2026, 11, 29, 12, 0, tzinfo=UTC)
OPP = uuid.UUID("00000000-0000-0000-0000-0000000000aa")
CONNECTION = uuid.UUID("00000000-0000-0000-0000-0000000000cc")


def _act(ago: timedelta, kind: str = "call", direction: str | None = "inbound") -> ActivityFact:
    return ActivityFact(uuid.uuid4(), NOW - ago, kind, direction)


D = timedelta(days=1)


# --- parameters -----------------------------------------------------------------------------


def test_parameters_are_the_approved_signals_v1() -> None:
    assert rules.MODEL_VERSION == "signals-v1"
    assert rules.PARAMETERS == {
        "activity_window_days": 14,
        "min_distinct_days": 2,
        "activity_expiry_days": 14,
        "evidence_max_activity_ids": 20,
        "engagement_lookback_days": 30,
        "engagement_expiry_days": 30,
        "engagement_category_order": ["low", "medium", "high"],
        "new_opportunity_window_days": 14,
        "opportunity_expiry_days": 30,
        "probability_min_increase_points": "10",
        "probability_high_at": "70",
        "value_min_increase_ratio": "1.2",
    }
    assert set(rules.PATTERN_RULES) | set(rules.OPPORTUNITY_RULES) == set(Rule)


# --- inbound_interest / meeting_momentum ----------------------------------------------------


def test_inbound_interest_needs_two_distinct_utc_days() -> None:
    same_day = [_act(2 * D), _act(2 * D + timedelta(hours=1), "email")]
    assert rules.detect_inbound_interest(same_day, NOW) is None
    found = rules.detect_inbound_interest([_act(2 * D), _act(5 * D, "email")], NOW)
    assert found is not None and found.rule is Rule.INBOUND_INTEREST
    assert (found.severity, found.confidence) == ("medium", "medium")
    assert found.evidence["days"] == ["2026-11-24", "2026-11-27"]
    assert found.evidence["counts"] == {"call": 1, "email": 1}
    assert found.last_observed_at == NOW - 2 * D
    assert found.observed_at == NOW - 5 * D
    assert found.expires_at == NOW - 2 * D + 14 * D  # 14 days after the latest
    assert found.dedup_key is None  # pattern rule: one active per company instead
    assert set(found.evidence) == set(rules.evidence_keys(Rule.INBOUND_INTEREST))


def test_utc_midnight_splits_days() -> None:
    before = ActivityFact(
        uuid.uuid4(), datetime(2026, 11, 27, 23, 59, tzinfo=UTC), "call", "inbound"
    )
    after = ActivityFact(uuid.uuid4(), datetime(2026, 11, 28, 0, 1, tzinfo=UTC), "email", "inbound")
    found = rules.detect_inbound_interest([before, after], NOW)
    assert found is not None and found.evidence["days"] == ["2026-11-27", "2026-11-28"]


@pytest.mark.parametrize(
    "facts",
    [
        [_act(1 * D, direction="outbound"), _act(3 * D, direction="outbound")],  # outbound
        [_act(1 * D, "note", None), _act(3 * D, "note", None)],  # notes
        [_act(1 * D, "meeting", None), _act(3 * D, "meeting", None)],  # meetings aren't inbound
        [_act(-1 * D), _act(3 * D)],  # one is scheduled in the future
        [_act(14 * D), _act(3 * D)],  # exactly now-14d is OUTSIDE (half-open window)
    ],
)
def test_inbound_interest_ignores(facts: list[ActivityFact]) -> None:
    assert rules.detect_inbound_interest(facts, NOW) is None


def test_window_edges_are_half_open() -> None:
    edge = [_act(14 * D - timedelta(seconds=1)), _act(0 * D)]  # just inside; exactly now counts
    assert rules.detect_inbound_interest(edge, NOW) is not None


def test_meeting_momentum() -> None:
    meetings = [_act(1 * D, "meeting", None), _act(6 * D, "meeting", None)]
    found = rules.detect_meeting_momentum(meetings, NOW)
    assert found is not None and found.evidence["counts"] == {"meeting": 2}
    future = [_act(1 * D, "meeting", None), _act(-2 * D, "meeting", None)]
    assert rules.detect_meeting_momentum(future, NOW) is None
    assert rules.detect_meeting_momentum([_act(1 * D), _act(2 * D)], NOW) is None  # calls


def test_evidence_lists_at_most_20_activity_ids() -> None:
    facts = [_act(timedelta(hours=h)) for h in range(1, 60)]
    found = rules.detect_inbound_interest(facts, NOW)
    assert found is not None and len(found.evidence["activity_ids"]) == 20


def test_naive_datetimes_are_refused() -> None:
    with pytest.raises(ValueError, match="naive"):
        rules.detect_inbound_interest([_act(D)], NOW.replace(tzinfo=None))


# --- engagement_rising -------------------------------------------------------------------


def _snap(category: str | None, days_ago: float, *, confidence: str = "normal") -> SnapshotFact:
    return SnapshotFact(
        uuid.uuid4(),
        "scored" if category else "insufficient_data",
        {"low": 30, "medium": 55, "high": 80}.get(category or "", None),
        category,
        confidence,
        NOW - timedelta(days=days_ago),
    )


@pytest.mark.parametrize(
    ("past", "current", "expected"),
    [
        ("low", "medium", ("medium", "medium")),
        ("low", "high", ("high", "medium")),
        ("medium", "high", ("high", "medium")),
        ("medium", "medium", None),  # equal
        ("high", "medium", None),  # fell
        (None, "high", None),  # insufficient data in the past
        ("low", None, None),  # insufficient data now
    ],
)
def test_engagement_rising(
    past: str | None, current: str | None, expected: tuple[str, str] | None
) -> None:
    found = rules.detect_engagement_rising(_snap(current, 1), _snap(past, 31), NOW)
    if expected is None:
        assert found is None
    else:
        assert found is not None and (found.severity, found.confidence) == expected
        assert found.expires_at == NOW + 30 * D
        assert set(found.evidence) == set(rules.evidence_keys(Rule.ENGAGEMENT_RISING))


def test_engagement_rising_needs_a_historical_snapshot_and_respects_confidence() -> None:
    assert rules.detect_engagement_rising(_snap("high", 1), None, NOW) is None
    low = rules.detect_engagement_rising(_snap("high", 1, confidence="low"), _snap("low", 40), NOW)
    assert low is not None and low.confidence == "low"
    with pytest.raises(ValueError, match="cutoff"):
        rules.detect_engagement_rising(_snap("high", 1), _snap("low", 29), NOW)


# --- new_opportunity -------------------------------------------------------------------------


def _new(**kw: object) -> rules.Detection | None:
    values: dict[str, object] = {
        "status": "open",
        "source": "manual",
        "created_at": NOW - 3 * D,
        "external_created_at": None,
        "now": NOW,
    }
    values.update(kw)
    return rules.detect_new_opportunity(OPP, **values)  # type: ignore[arg-type]


def test_new_opportunity_manual_and_crm_bases() -> None:
    manual = _new()
    assert manual is not None and manual.dedup_key == f"new_opportunity:{OPP}"
    assert (manual.severity, manual.confidence) == ("medium", "high")
    assert manual.evidence["created_at_basis"] == "revnex"
    assert manual.expires_at == NOW - 3 * D + 30 * D
    crm = _new(source="hubspot", created_at=NOW, external_created_at=NOW - 2 * D)
    assert crm is not None and crm.evidence["created_at_basis"] == "crm"
    assert crm.observed_at == NOW - 2 * D


@pytest.mark.parametrize(
    "kw",
    [
        {"status": "won"},
        {"created_at": NOW - 15 * D},
        # A CRM deal imported NOW but created long ago, or with no CRM date: never "new".
        {"source": "salesforce", "created_at": NOW, "external_created_at": NOW - 400 * D},
        {"source": "salesforce", "created_at": NOW, "external_created_at": None},
        {"created_at": NOW + D},
    ],
)
def test_new_opportunity_not_detected(kw: dict[str, object]) -> None:
    assert _new(**kw) is None


def test_new_opportunity_window_is_inclusive() -> None:
    assert _new(created_at=NOW - 14 * D) is not None and _new(created_at=NOW) is not None


# --- probability / value transitions ----------------------------------------------------------


def _state(
    probability: str | None = "40",
    amount: str | None = "1000.00",
    currency: str | None = "USD",
    status: str = "open",
) -> OpportunityState:
    return OpportunityState(
        status,
        Decimal(probability) if probability is not None else None,
        Decimal(amount) if amount is not None else None,
        currency,
    )


MANUAL = ChangeRef(via="manual", at=NOW, revision=3)


def _crm(version: datetime | None = NOW - timedelta(minutes=5)) -> ChangeRef:
    return ChangeRef(
        via="salesforce", at=version, connection_id=CONNECTION, external_id="006A", version=version
    )


def test_probability_increase_thresholds_and_severity() -> None:
    found, skipped = rules.detect_opportunity_changes(OPP, _state("40"), _state("50"), MANUAL, NOW)
    assert skipped == [] and [d.rule for d in found] == [Rule.OPPORTUNITY_PROBABILITY_INCREASED]
    assert (found[0].severity, found[0].confidence) == ("medium", "high")
    assert found[0].evidence["from"] == "40.00" and found[0].evidence["to"] == "50.00"
    nearly, _ = rules.detect_opportunity_changes(OPP, _state("40"), _state("49.99"), MANUAL, NOW)
    assert nearly == []
    high, _ = rules.detect_opportunity_changes(OPP, _state("60"), _state("70"), MANUAL, NOW)
    assert high[0].severity == "high"
    for before, after in (("40", None), (None, "60"), ("60", "40")):
        none, _ = rules.detect_opportunity_changes(OPP, _state(before), _state(after), MANUAL, NOW)
        assert none == [], (before, after)


def test_value_increase_same_known_currency_only() -> None:
    found, _ = rules.detect_opportunity_changes(
        OPP, _state(amount="1000.00"), _state(amount="1200.00"), MANUAL, NOW
    )
    assert [d.rule for d in found] == [Rule.OPPORTUNITY_VALUE_INCREASED]
    assert found[0].evidence["currency"] == "USD"
    for before, after in (
        (_state(amount="1000.00"), _state(amount="1199.99")),  # 19.999 %
        (_state(amount="0.00"), _state(amount="500.00")),  # previous zero
        (_state(amount=None), _state(amount="500.00")),  # previous unknown
        (_state(amount="1000.00"), _state(amount="5000.00", currency="EUR")),  # currency changed
        (_state(amount="1000.00", currency=None), _state(amount="5000.00", currency=None)),
        (_state(amount="1000.00"), _state(amount=None)),
    ):
        none, _ = rules.detect_opportunity_changes(OPP, before, after, MANUAL, NOW)
        assert none == []


def test_closed_opportunities_never_signal() -> None:
    found, _ = rules.detect_opportunity_changes(
        OPP, _state("40", "100.00"), _state("90", "900.00", status="won"), MANUAL, NOW
    )
    assert found == []


def test_both_rules_can_fire_in_one_change() -> None:
    found, _ = rules.detect_opportunity_changes(
        OPP, _state("40", "100.00"), _state("60", "200.00"), MANUAL, NOW
    )
    assert {d.rule for d in found} == {
        Rule.OPPORTUNITY_PROBABILITY_INCREASED,
        Rule.OPPORTUNITY_VALUE_INCREASED,
    }
    assert len({d.dedup_key for d in found}) == 2


# --- stable de-duplication keys (D1) ---------------------------------------------------------


def test_keys_are_stable_for_the_same_change_and_distinct_otherwise() -> None:
    def key(change: ChangeRef, before: str = "40", after: str = "60") -> str | None:
        found, _ = rules.detect_opportunity_changes(OPP, _state(before), _state(after), change, NOW)
        return found[0].dedup_key if found else None

    version = NOW - timedelta(minutes=5)
    first = key(_crm(version))
    # A replay of the same CRM version, evaluated at a DIFFERENT time: same key.
    replay, _ = rules.detect_opportunity_changes(
        OPP, _state("40"), _state("60"), _crm(version), NOW + timedelta(days=2)
    )
    assert replay[0].dedup_key == first
    assert first is not None and first.startswith(f"opportunity_probability_increased:{OPP}:")
    assert len(first) <= 200
    # A later, genuinely new 40 -> 60 (new CRM version) is a different key.
    assert key(_crm(version + timedelta(hours=3))) != first
    # 40 -> 60 and 60 -> 70 are distinct transitions.
    assert key(_crm(version), "60", "70") != first
    # Manual: the revision identifies the change.
    assert key(MANUAL) == key(ChangeRef(via="manual", at=NOW + D, revision=3))
    assert key(MANUAL) != key(ChangeRef(via="manual", at=NOW, revision=4))
    assert key(MANUAL) != first


def test_without_a_stable_identity_the_transition_is_skipped() -> None:
    for unstable in (
        _crm(version=None),
        ChangeRef(via="hubspot", at=None, connection_id=CONNECTION, external_id=None, version=NOW),
        ChangeRef(via="manual", at=NOW, revision=None),
        ChangeRef(via="manual", at=NOW, revision=0),
    ):
        found, skipped = rules.detect_opportunity_changes(
            OPP, _state("40"), _state("60"), unstable, NOW
        )
        assert found == [] and skipped == [SkipReason.NO_PROVIDER_VERSION]
    # Nothing to detect -> nothing skipped either.
    found, skipped = rules.detect_opportunity_changes(
        OPP, _state("40"), _state("41"), _crm(None), NOW
    )
    assert (found, skipped) == ([], [])


def test_transition_evidence_is_whitelisted() -> None:
    found, _ = rules.detect_opportunity_changes(
        OPP, _state("40", "100.00"), _state("60", "200.00"), _crm(), NOW
    )
    for detection in found:
        assert set(detection.evidence) <= set(rules.evidence_keys(detection.rule)), detection.rule
        assert detection.evidence["changed_via"] == "salesforce"
        assert detection.evidence["external_id"] == "006A"


# --- review fixes F1 / F3 ---------------------------------------------------------------------


def test_refresh_expiry_policy_per_rule() -> None:
    activity = rules.detect_meeting_momentum(
        [_act(1 * D, "meeting", None), _act(3 * D, "meeting", None)], NOW
    )
    current, past = _snap("high", 1), _snap("low", 31)
    rising = rules.detect_engagement_rising(current, past, NOW)
    assert activity is not None and activity.refresh_extends_expiry is True
    assert rising is not None and rising.refresh_extends_expiry is False
    # The rolling cutoff is not evidence: the same snapshots give the same
    # evidence on different days.
    later = rules.detect_engagement_rising(current, past, NOW + 2 * D)
    assert later is not None and later.evidence == rising.evidence


@pytest.mark.parametrize(
    ("rule", "days"),
    [
        ("inbound_interest", 14),
        ("meeting_momentum", 14),
        ("engagement_rising", 30),
        ("new_opportunity", 30),
        ("opportunity_probability_increased", 30),
        ("opportunity_value_increased", 30),
    ],
)
def test_reactivation_expiry_follows_the_rule(rule: str, days: int) -> None:
    assert rules.reactivation_expiry(rule, NOW) == NOW + timedelta(days=days)


def test_reactivation_expiry_rejects_manual_types() -> None:
    with pytest.raises(ValueError):
        rules.reactivation_expiry("budget_confirmed", NOW)
