"""Stored priorities (Sprint 4E-3b.1): projection, summary, validity, freshness.

Pure tests (no database). The projection must reproduce the rules' ranking
keys EXACTLY, so ordering stored rows gives the rules' order.
"""

import itertools
import json
import uuid
from dataclasses import replace
from datetime import UTC, datetime, timedelta, timezone
from typing import Any

import pytest

from app.modules.intelligence import models, rules, store
from app.modules.intelligence.store import Freshness, RowState
from tests.test_intelligence_rules import NOW, D, evaluate, opp, sig, snapshot

HOUR = timedelta(hours=1)
VALID = NOW + HOUR
# Case folding and Unicode: ties ("Straße" == "STRASSE" == "strasse"), dotted
# capitals, accents, title-case digraphs, emoji, plain ASCII.
NAMES = ("Straße", "STRASSE", "strasse", "İzmir", "izmir", "Émile", "emile", "ǅemal", "Zed")
NAMES += ("zed", "😀 Smile", "a")


def _scenarios() -> list[tuple[rules.CompanyPriority, list[rules.OpportunityPriority]]]:
    """Companies with every tier, missing / present scores and dates."""
    many = [opp(name=f"Deal {i}", probability=str(10 * i), close_in=i * 7 - 10) for i in range(6)]
    cases: list[tuple[Any, ...]] = [
        ([], [], None),
        ([opp(probability="80", amount="250.00", close_in=10)], [], snapshot("high")),
        (
            [opp(probability=None, amount=None, close_in=None)],
            [sig("budget_confirmed", severity="high")],
            snapshot("medium", score=55),
        ),
        (
            [opp(close_in=-5, probability="10")],
            [sig("inbound_interest", latest_inbound_at=NOW - D)],
            snapshot(None),
        ),
        (
            [opp(close_in=30, probability="50", amount="150.00")],
            [sig("engagement_rising")],
            snapshot("low"),
        ),
        (many, [sig("competitor_evaluation", severity="high", expires_in=2 * D)], None),
    ]
    return [evaluate(o, s, snap=snap) for o, s, snap in cases]


def _companies() -> list[rules.CompanyPriority]:
    """Every scenario under every name, distinct ids, and microsecond-apart facts."""
    results = []
    for n, ((company, _), name) in enumerate(itertools.product(_scenarios(), NAMES)):
        latest = company.latest_fact_at
        if latest is not None and n % 3 == 0:
            latest = latest + timedelta(microseconds=n % 2)  # float ties of -timestamp()
        results.append(
            replace(company, company_id=uuid.UUID(int=1000 + n), name=name, latest_fact_at=latest)
        )
    return results


def _opportunities() -> list[rules.OpportunityPriority]:
    results = []
    pairs = itertools.product((o for _, opps in _scenarios() for o in opps), NAMES[:6])
    for n, (opportunity, name) in enumerate(pairs):
        results.append(replace(opportunity, opportunity_id=uuid.UUID(int=5000 + n), name=name))
    return results


# --- projection = the rules' keys --------------------------------------------------------------


def test_company_rows_reproduce_the_rules_sort_key_exactly() -> None:
    results = _companies()
    assert {r.tier for r in results} >= {"P1", "P2", "P3", "none"}
    rows = [store.project_company(r, owner_user_id=None, valid_until=VALID) for r in results]
    for result, row in zip(results, rows, strict=True):
        assert row.sort_key() == rules.company_sort_key(result)
    by_rules = [r.company_id for r in sorted(results, key=rules.company_sort_key)]
    assert [row.company_id for row in sorted(rows, key=lambda r: r.sort_key())] == by_rules


def test_opportunity_rows_reproduce_the_rules_sort_key_exactly() -> None:
    results = _opportunities()
    assert any(r.expected_close_date is None for r in results)
    assert any(r.probability is None for r in results)
    rows = [store.project_opportunity(r, valid_until=VALID) for r in results]
    for result, row in zip(results, rows, strict=True):
        assert row.sort_key() == rules.opportunity_sort_key(result)
    by_rules = [r.opportunity_id for r in sorted(results, key=rules.opportunity_sort_key)]
    assert [row.opportunity_id for row in sorted(rows, key=lambda r: r.sort_key())] == by_rules


def test_sort_columns_are_consistent_with_the_display_values() -> None:
    for result in _companies():
        row = store.project_company(result, owner_user_id=None, valid_until=VALID)
        assert row.tier_rank == rules.TIERS.index(row.tier)
        assert row.engagement_rank == rules.ENGAGEMENT_LEVELS.index(row.engagement_level)
        assert row.score_missing == (row.engagement_score is None)
        assert row.neg_score == -(row.engagement_score or 0)
        assert row.latest_fact_missing == (row.latest_fact_at is None)
        if row.latest_fact_at is None:
            assert row.latest_fact_key == 0.0
        assert row.name_casefold == result.name.casefold()
    for result in _opportunities():
        orow = store.project_opportunity(result, valid_until=VALID)
        assert orow.close_missing == (orow.expected_close_date is None)
        assert orow.close_key == (orow.expected_close_date or datetime.min.date())
        assert orow.neg_probability == -(orow.probability or 0)
        assert orow.neg_days_overdue == -result.days_overdue <= 0


def test_casefold_ties_fall_back_to_the_id() -> None:
    a, b = (
        store.project_company(
            replace(_companies()[0], company_id=uuid.UUID(int=i), name=name),
            owner_user_id=None,
            valid_until=VALID,
        )
        for i, name in ((2, "Straße"), (1, "STRASSE"))
    )
    assert a.name_casefold == b.name_casefold == "strasse"
    assert sorted([a, b], key=lambda r: r.sort_key()) == [b, a]


def test_the_owner_is_stored_but_never_part_of_the_order() -> None:
    result = _companies()[1]
    owner = uuid.uuid4()
    with_owner = store.project_company(result, owner_user_id=owner, valid_until=VALID)
    without = store.project_company(result, owner_user_id=None, valid_until=VALID)
    assert with_owner.owner_user_id == owner
    assert with_owner.sort_key() == without.sort_key()


# --- summary -----------------------------------------------------------------------------------


def test_summaries_are_deterministic_json_bounded_and_in_rules_order() -> None:
    company, opportunities = _scenarios()[-1]  # six opportunities: many urgency reasons
    assert len(company.urgency.reasons) > store.SUMMARY_REASONS
    summary = store.summarize_company(company)
    assert summary == store.summarize_company(company)  # deterministic
    assert json.loads(json.dumps(summary)) == summary  # JSON-safe, no lossy types
    urgency = summary["urgency"]
    assert urgency["level"] == company.urgency.level
    assert urgency["reasons_total"] == len(company.urgency.reasons)
    assert [r["code"] for r in urgency["reasons"]] == [
        r.code for r in company.urgency.reasons[: store.SUMMARY_REASONS]
    ]
    assert [a["code"] for a in summary["actions"]] == [a.code for a in company.actions]
    assert summary["v"] == store.SUMMARY_VERSION
    assert summary["model_version"] == rules.MODEL_VERSION
    assert summary["confidence"]["level"] == company.confidence.level
    assert len(json.dumps(summary)) < 16_000  # bounded
    for opportunity in opportunities:
        osummary = store.summarize_opportunity(opportunity)
        assert json.loads(json.dumps(osummary)) == osummary
        assert osummary["days_overdue"] == opportunity.days_overdue
        assert osummary["engagement"]["level"] == opportunity.engagement.level  # inherited
        assert osummary["company_id"] == str(opportunity.company_id)


# --- validity (24-hour cap) --------------------------------------------------------------------


def test_validity_window_and_the_24_hour_cap() -> None:
    store.check_validity(NOW, NOW + timedelta(hours=24))  # exactly the cap: allowed
    store.check_validity(NOW, NOW + timedelta(microseconds=1))
    store.check_validity(NOW.astimezone(timezone(timedelta(hours=5))), NOW + HOUR)  # any zone
    for valid_until in (NOW, NOW - HOUR, NOW + timedelta(hours=24, microseconds=1)):
        with pytest.raises(ValueError, match="valid_until"):
            store.check_validity(NOW, valid_until)
    with pytest.raises(ValueError, match="naive"):
        store.check_validity(NOW.replace(tzinfo=None), NOW + HOUR)
    with pytest.raises(ValueError, match="naive"):
        store.check_validity(NOW, (NOW + HOUR).replace(tzinfo=None))
    with pytest.raises(ValueError, match="24 hours"):
        store.project_company(
            _companies()[0], owner_user_id=None, valid_until=NOW + timedelta(hours=25)
        )


# --- freshness -----------------------------------------------------------------------------------


def _state(**changes: Any) -> RowState:
    base: dict[str, Any] = {
        "evaluated_at": NOW - HOUR,
        "model_version": rules.MODEL_VERSION,
        "dirty_revision": 3,
        "computed_revision": 3,
        "valid_until": NOW + HOUR,
    }
    return RowState(**(base | changes))


@pytest.mark.parametrize(
    ("changes", "expected"),
    [
        ({}, Freshness.CURRENT),
        ({"evaluated_at": None, "valid_until": None, "computed_revision": 0}, Freshness.PENDING),
        # Precedence: outdated model > dirty > expired.
        ({"model_version": "priority-v0", "dirty_revision": 4}, Freshness.OUTDATED_MODEL),
        ({"dirty_revision": 4, "valid_until": NOW - HOUR}, Freshness.DIRTY),
        ({"valid_until": NOW}, Freshness.EXPIRED),  # boundary: expired AT valid_until
        ({"valid_until": NOW + timedelta(microseconds=1)}, Freshness.CURRENT),
    ],
)
def test_company_freshness(changes: dict[str, Any], expected: Freshness) -> None:
    assert store.company_freshness(_state(**changes), NOW) is expected


def test_only_current_is_current_and_naive_now_is_refused() -> None:
    assert [f for f in Freshness if f is Freshness.CURRENT] == [Freshness.CURRENT]
    assert list(Freshness) == [
        Freshness.PENDING,
        Freshness.OUTDATED_MODEL,
        Freshness.DIRTY,
        Freshness.EXPIRED,
        Freshness.CURRENT,
    ]  # declaration order is the precedence
    with pytest.raises(ValueError, match="naive"):
        store.company_freshness(_state(), NOW.replace(tzinfo=None))


COMPANY_ID = uuid.UUID(int=77)


@pytest.mark.parametrize(
    ("own", "company", "expected"),
    [
        # Orphans: their own revisions.
        ({}, None, Freshness.CURRENT),
        ({"dirty_revision": 4}, None, Freshness.DIRTY),
        # Group rows: as fresh as the company row they were written with.
        ({"company_id": COMPANY_ID, "company_revision": 3}, {}, Freshness.CURRENT),
        ({"company_id": COMPANY_ID, "company_revision": 3}, "missing", Freshness.PENDING),
        (
            {"company_id": COMPANY_ID, "company_revision": 3},
            {"dirty_revision": 4},
            Freshness.DIRTY,
        ),
        (
            {"company_id": COMPANY_ID, "company_revision": 3},
            {"valid_until": NOW - HOUR},
            Freshness.EXPIRED,
        ),
        (  # written for an older company revision
            {"company_id": COMPANY_ID, "company_revision": 2},
            {},
            Freshness.DIRTY,
        ),
        (
            {"company_id": COMPANY_ID, "company_revision": 3, "model_version": "priority-v0"},
            {"dirty_revision": 4},
            Freshness.OUTDATED_MODEL,
        ),
    ],
)
def test_opportunity_freshness(
    own: dict[str, Any], company: dict[str, Any] | str | None, expected: Freshness
) -> None:
    company_state = _state(**company) if isinstance(company, dict) else None  # "missing" -> None
    assert store.opportunity_freshness(_state(**own), company_state, NOW) is expected


def test_freshness_works_with_aware_now_in_any_zone() -> None:
    later = (NOW + 2 * HOUR).astimezone(timezone(timedelta(hours=-8)))
    assert store.company_freshness(_state(), later) is Freshness.EXPIRED
    assert store.company_freshness(_state(), datetime.now(UTC) - 10_000 * D) is Freshness.CURRENT


# --- documentation references (L3) -------------------------------------------------------------

DOCUMENTED_FUNCTIONS = (
    "company_freshness",
    "opportunity_freshness",
    "company_freshness_sql",
    "opportunity_freshness_sql",
    "capture_company_revisions",
    "mark_dirty",
)


def test_the_functions_named_in_the_docs_exist() -> None:
    for name in DOCUMENTED_FUNCTIONS:
        assert callable(getattr(store, name)), name
        assert name in (store.__doc__ or "") + (models.__doc__ or ""), name
    for doc in (store.__doc__, models.__doc__):
        assert "store.freshness`" not in (doc or "")  # the function that never existed
