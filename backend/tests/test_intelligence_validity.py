"""Validity (Sprint 4E-3b.2): ``next_change_at``, proven against the rules.

Every boundary is checked three ways: ``next_change_at`` returns it EXACTLY,
the rules' result one microsecond BEFORE it equals the result at ``now``, and
the result AT it and one microsecond AFTER it differs. The facts at any
instant come from a small loader simulator applying the SAME filters as
``service.py`` (done = ``occurred_at <= t``, the 90-day window, effective
signals, future activities).
"""

import itertools
import uuid
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, timedelta, timezone
from decimal import Decimal
from typing import Any

import pytest

from app.modules.intelligence import rules, validity
from app.modules.intelligence.rules import (
    ActivityFacts,
    CompanyFacts,
    OpportunityFacts,
    SignalFacts,
    SnapshotFacts,
)

NOW = datetime(2026, 11, 29, 12, 0, tzinfo=UTC)
US = timedelta(microseconds=1)
H = timedelta(hours=1)
D = timedelta(days=1)
EPOCH = datetime(2000, 1, 1, tzinfo=UTC)
COMPANY = uuid.UUID(int=1)
COUNTED = ("call", "meeting", "email")


def opp(n: int, *, close_in: int | None = None, probability: str | None = None) -> OpportunityFacts:
    return OpportunityFacts(
        id=uuid.UUID(int=100 + n),
        name=f"Deal {n}",
        company_id=COMPANY,
        status="open",
        probability=Decimal(probability) if probability is not None else None,
        amount=None,
        currency=None,
        expected_close_date=NOW.date() + timedelta(days=close_in) if close_in is not None else None,
    )


def sig(
    signal_type: str = "budget_confirmed",
    *,
    expires_at: datetime | None,
    status: str = "active",
    n: int = 1,
) -> SignalFacts:
    return SignalFacts(
        id=uuid.UUID(int=500 + n),
        company_id=COMPANY,
        opportunity_id=None,
        source="manual",
        signal_type=signal_type,
        severity="high",
        confidence="medium",
        status=status,
        observed_at=NOW - D,
        expires_at=expires_at,
    )


def snap(as_of: datetime) -> SnapshotFacts:
    return SnapshotFacts(uuid.UUID(int=900), "scored", 55, "medium", "normal", as_of, as_of)


@dataclass(frozen=True)
class Act:
    kind: str
    at: datetime
    direction: str | None = None
    company: bool = True  # activities.company_id = COMPANY
    opportunity: uuid.UUID | None = None  # activities.opportunity_id


@dataclass
class World:
    opportunities: list[OpportunityFacts] = field(default_factory=list)
    activities: list[Act] = field(default_factory=list)
    signals: list[SignalFacts] = field(default_factory=list)
    snapshot: SnapshotFacts | None = None
    with_company: bool = True  # False: ONE orphan opportunity (no company facts)

    def facts(self, t: datetime) -> dict[str, Any]:
        """What the loader returns at instant ``t`` (same filters as service.py)."""

        def latest(values: list[datetime]) -> datetime | None:
            return max(values) if values else None

        def earliest(values: list[datetime]) -> datetime | None:
            return min(values) if values else None

        company = [a for a in self.activities if a.company]
        counted = [a for a in company if a.kind in COUNTED]
        done = [a for a in counted if a.at <= t]
        activity = ActivityFacts(
            last_completed_at=latest([a.at for a in done]),
            last_outbound_at=latest(
                [
                    a.at
                    for a in company
                    if a.kind in ("call", "email") and a.direction == "outbound" and a.at <= t
                ]
            ),
            last_meeting_at=latest([a.at for a in company if a.kind == "meeting" and a.at <= t]),
            next_meeting_at=earliest([a.at for a in company if a.kind == "meeting" and a.at > t]),
            has_counted_activity_in_window=any(a.at > t - timedelta(days=90) for a in done),
        )

        def linked(o: OpportunityFacts) -> list[datetime]:
            return [a.at for a in self.activities if a.opportunity == o.id and a.kind in COUNTED]

        upcoming = {}
        for o in self.opportunities:
            nxt = earliest([at for at in linked(o) if at > t])
            if nxt is not None:
                upcoming[o.id] = nxt
        return {
            "opportunities": [
                replace(o, last_activity_at=latest([at for at in linked(o) if at <= t]))
                for o in self.opportunities
            ],
            "signals": [
                s
                for s in self.signals
                if s.status == "active" and (s.expires_at is None or s.expires_at > t)
            ],
            "activity": activity if self.with_company else None,
            "snapshot": self.snapshot,
            "next_company_activity_at": (
                earliest([a.at for a in counted if a.at > t]) if self.with_company else None
            ),
            "next_opportunity_activity_at": upcoming,
        }

    def result(self, t: datetime) -> str:
        """Everything the stored row and its summary derive from, at ``t``
        (``evaluated_at`` excluded: it always changes)."""
        f = self.facts(t)
        if not self.with_company:
            (orphan,) = f["opportunities"]
            alone = rules.evaluate_opportunity(
                orphan,
                signals=f["signals"],
                company_activity=None,
                engagement=None,
                thresholds={},
                now=t,
            )
            assert alone is not None
            return repr((replace(alone, evaluated_at=EPOCH), alone.date_urgency, alone.deal_value))
        engagement = rules.evaluate_engagement(
            f["snapshot"], rules.effective_signals(f["signals"], t), f["activity"], t
        )
        opportunities = []
        for o in f["opportunities"]:
            evaluated = rules.evaluate_opportunity(
                o,
                signals=[s for s in f["signals"] if s.opportunity_id == o.id],
                company_activity=f["activity"],
                engagement=engagement,
                thresholds={},
                now=t,
            )
            assert evaluated is not None
            opportunities.append(evaluated)
        company = rules.evaluate_company(
            CompanyFacts(COMPANY, "Acme", None),
            snapshot=f["snapshot"],
            signals=f["signals"],
            opportunities=opportunities,
            activity=f["activity"],
            now=t,
        )
        return repr(
            (
                replace(company, evaluated_at=EPOCH),
                [
                    (replace(o, evaluated_at=EPOCH), o.date_urgency, o.deal_value)
                    for o in opportunities
                ],
            )
        )

    def next_change(self, t: datetime = NOW) -> datetime:
        return validity.next_change_at(t, **self.facts(t))


# --- every boundary: exact, 1 us before (unchanged), at and 1 us after (changed) ---------------

BOUNDARIES: dict[str, tuple[World, datetime]] = {
    # Date-based rules and texts: "closes in 5 days" -> "4 days" at UTC midnight.
    "next UTC midnight": (
        World(opportunities=[opp(1, close_in=5)]),
        datetime(2026, 11, 30, tzinfo=UTC),
    ),
    # U5 closing soon -> U4 closing soon WITHOUT activity (30-day window, strict).
    "U4 last + 30 days + 1us": (
        World(
            opportunities=[opp(1, close_in=10, probability="50")],
            activities=[Act("call", NOW - 30 * D + H)],
        ),
        NOW + H + US,
    ),
    # U8 stalled high probability appears (21-day window, strict).
    "U8 last + 21 days + 1us": (
        World(
            opportunities=[opp(1, probability="80")],
            activities=[Act("call", NOW - 21 * D + 2 * H)],
        ),
        NOW + 2 * H + US,
    ),
    # E4: the snapshot becomes possibly stale (48 hours, strict).
    "E4 as_of + 48 hours + 1us": (
        World(activities=[Act("call", NOW - 10 * D)], snapshot=snap(NOW - 48 * H + 3 * H)),
        NOW + 3 * H + US,
    ),
    # The last counted activity leaves the 90-day window: no longer possibly stale.
    "90-day window: last_completed_at + 90 days": (
        World(activities=[Act("call", NOW - 90 * D + 4 * H)], snapshot=snap(NOW - 5 * D)),
        NOW + 4 * H,
    ),
    # S1: the signal stops being effective at its expiry.
    "S1 expires_at": (
        World(signals=[sig(expires_at=NOW + 5 * H)]),
        NOW + 5 * H,
    ),
    # A7: review_signal appears 3 days before the expiry.
    "A7 expires_at - 3 days": (
        World(signals=[sig(expires_at=NOW + 3 * D + 6 * H)]),
        NOW + 6 * H,
    ),
    # L6 done filter: a planned company call becomes a completed one.
    "L6 next future company activity (call)": (
        World(
            opportunities=[opp(1, close_in=10, probability="50")],
            activities=[Act("call", NOW + 7 * H)],
        ),
        NOW + 7 * H,
    ),
    "L6 next future company activity (meeting)": (
        World(
            opportunities=[opp(1, close_in=10, probability="50")],
            activities=[Act("meeting", NOW + 7 * H)],
        ),
        NOW + 7 * H,
    ),
    # L3 done filter: an activity linked ONLY to the opportunity.
    "L3 next future opportunity activity": (
        World(
            opportunities=[opp(1, close_in=10, probability="50")],
            activities=[Act("email", NOW + 7 * H, company=False, opportunity=uuid.UUID(int=101))],
        ),
        NOW + 7 * H,
    ),
    # An orphan opportunity (no company facts): its own last activity only.
    "orphan U4 last + 30 days + 1us": (
        World(
            opportunities=[replace(opp(1, close_in=10, probability="50"), company_id=None)],
            activities=[
                Act("call", NOW - 30 * D + H, company=False, opportunity=uuid.UUID(int=101))
            ],
            with_company=False,
        ),
        NOW + H + US,
    ),
}


@pytest.mark.parametrize("case", list(BOUNDARIES))
def test_every_boundary_is_exact_and_real(case: str) -> None:
    world, expected = BOUNDARIES[case]
    assert world.next_change() == expected
    unchanged = world.result(NOW)
    assert world.result(expected - US) == unchanged  # still valid one microsecond before
    assert world.result(expected) != unchanged  # changed AT the boundary
    assert world.result(expected + US) != unchanged  # and after it
    # Re-computed one microsecond before, the same boundary is still the next one.
    assert world.next_change(expected - US) == expected


# --- cap, midnight edges, time zones, naive values ---------------------------------------------


def test_the_24_hour_cap() -> None:
    assert World().next_change() == NOW + 24 * H  # nothing time-based at all
    far = World(signals=[sig(expires_at=NOW + 30 * H)])  # expiry beyond the cap
    assert far.next_change() == NOW + 24 * H
    assert validity.MAX_VALIDITY == timedelta(hours=24)


def test_next_utc_midnight_edges() -> None:
    last = datetime(2026, 11, 29, 23, 59, 59, 999999, tzinfo=UTC)
    assert validity.next_utc_midnight(last) == last + US
    midnight = datetime(2026, 11, 30, tzinfo=UTC)
    assert validity.next_utc_midnight(midnight) == midnight + D  # exactly midnight: the next one
    eastern = datetime(2026, 11, 29, 23, 30, tzinfo=timezone(timedelta(hours=-5)))  # 04:30 UTC
    assert validity.next_utc_midnight(eastern) == datetime(2026, 12, 1, tzinfo=UTC)


def test_other_time_zones_give_the_same_utc_instant() -> None:
    world, expected = BOUNDARIES["U4 last + 30 days + 1us"]
    facts = world.facts(NOW)
    zone = timezone(timedelta(hours=5, minutes=30))
    shifted = validity.next_change_at(
        NOW.astimezone(zone),
        opportunities=facts["opportunities"],
        signals=facts["signals"],
        activity=replace(
            facts["activity"],
            last_completed_at=facts["activity"].last_completed_at.astimezone(zone),
        ),
        snapshot=facts["snapshot"],
    )
    assert shifted == expected and shifted.tzinfo is UTC


@pytest.mark.parametrize(
    "facts",
    [
        {"signals": [sig(expires_at=(NOW + H).replace(tzinfo=None))]},
        {"snapshot": snap((NOW - H).replace(tzinfo=None))},
        {"activity": ActivityFacts(last_completed_at=(NOW - D).replace(tzinfo=None))},
        {"next_company_activity_at": (NOW + H).replace(tzinfo=None)},
    ],
)
def test_naive_datetimes_are_refused(facts: dict[str, Any]) -> None:
    with pytest.raises(ValueError, match="naive"):
        validity.next_change_at(NOW, **facts)
    with pytest.raises(ValueError, match="naive"):
        validity.next_change_at(NOW.replace(tzinfo=None))


def test_inactive_signals_signals_without_expiry_and_closed_deals_are_ignored() -> None:
    world = World(
        opportunities=[replace(opp(1, close_in=1), status="won")],
        signals=[
            sig(expires_at=NOW + H, status="dismissed", n=1),
            sig(expires_at=None, n=2),
        ],
    )
    assert world.next_change() == NOW + 24 * H


def test_every_time_parameter_of_the_rules_is_handled() -> None:
    timed = {k for k in rules.PARAMETERS if k.endswith(("_days", "_hours"))}
    assert timed == set(validity.TIME_PARAMETERS)


# --- property: nothing changes before next_change_at -------------------------------------------


def _worlds() -> list[World]:
    worlds = []
    options = itertools.product(
        (None, 3, 20, 60),  # close date (days from today)
        (None, "10", "50", "80"),  # probability
        (None, 5 * D, 25 * D, 29 * D + 20 * H),  # last activity, this long ago
        (None, 10 * H, 3 * D + 2 * H),  # a signal expiring in
        (None, 47 * H, 3 * D),  # snapshot as_of, this long ago
        (None, 6 * H),  # a future company call in
    )
    for close_in, probability, ago, expires_in, snapshot_ago, future_in in options:
        activities = [Act("call", NOW - ago)] if ago else []
        if future_in:
            activities.append(Act("call", NOW + future_in))
        worlds.append(
            World(
                opportunities=[opp(1, close_in=close_in, probability=probability)],
                activities=activities,
                signals=[sig(expires_at=NOW + expires_in)] if expires_in else [],
                snapshot=snap(NOW - snapshot_ago) if snapshot_ago else None,
            )
        )
    return worlds


def test_nothing_changes_before_next_change_at() -> None:
    worlds = _worlds()
    assert len(worlds) == 1152
    changed_at_boundary = 0
    for world in worlds:
        valid_until = world.next_change()
        assert NOW < valid_until <= NOW + 24 * H
        unchanged = world.result(NOW)
        span = valid_until - NOW
        for instant in (NOW + span / 4, NOW + span / 2, NOW + span * 3 / 4, valid_until - US):
            assert world.result(instant) == unchanged, (world, instant)
        changed_at_boundary += world.result(valid_until) != unchanged
    # The boundaries are not just safe but mostly real (errs early only when needed).
    assert changed_at_boundary > len(worlds) // 2


def test_close_dates_far_away_still_expire_at_midnight() -> None:
    """Texts like "closes in 60 days" change daily, so midnight always applies."""
    assert World(opportunities=[opp(1, close_in=60)]).next_change() == datetime(
        2026, 11, 30, tzinfo=UTC
    )
