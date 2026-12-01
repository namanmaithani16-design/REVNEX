"""Next actions foundation (Sprint 5.2a): category mapping, stable ids and the
response schemas. Pure unit tests (no database)."""

import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from pydantic import ValidationError

from app.modules.intelligence.actions import (
    ACTION_CATEGORIES,
    ACTION_CATEGORIES_ORDER,
    ACTION_ENTITY_TYPES,
    UnknownActionCodeError,
    action_category,
    action_id,
    check_categories,
)
from app.modules.intelligence.rules import ACTION_CATALOG
from app.modules.intelligence.schemas import NextActionRead, NextActionSource, NextActionsPage

COMPANY = uuid.UUID("b3d3396b-2378-4656-97ba-1ac6eba9fd3b")
DEAL = uuid.UUID("3bdda8cc-7619-4df7-ab60-a7aa517fea1c")
NOW = datetime(2026, 12, 1, 9, 0, tzinfo=UTC)

APPROVED = {
    "reply_to_customer": "customer_response",
    "update_close_date": "deal_hygiene",
    "confirm_probability": "deal_hygiene",
    "set_close_date": "deal_hygiene",
    "link_company": "deal_hygiene",
    "reengage_account": "engagement",
    "schedule_meeting": "engagement",
    "review_signal": "signals",
    "assign_owner": "ownership",
}


# --- category mapping -------------------------------------------------------------------------


def test_every_catalog_code_has_exactly_one_category() -> None:
    # Exhaustive both ways: no catalog code uncategorized, no invented code.
    assert set(ACTION_CATEGORIES) == set(ACTION_CATALOG)
    assert len(ACTION_CATEGORIES) == len(ACTION_CATALOG)
    assert all(category in ACTION_CATEGORIES_ORDER for category in ACTION_CATEGORIES.values())


@pytest.mark.parametrize(("code", "category"), sorted(APPROVED.items()))
def test_each_approved_mapping(code: str, category: str) -> None:
    assert action_category(code) == category


def test_the_approved_mapping_is_the_whole_mapping() -> None:
    assert dict(ACTION_CATEGORIES) == APPROVED
    assert ACTION_CATEGORIES_ORDER == (
        "customer_response",
        "deal_hygiene",
        "engagement",
        "signals",
        "ownership",
    )


def test_the_mapping_cannot_be_modified() -> None:
    with pytest.raises(TypeError):
        ACTION_CATEGORIES["new_code"] = "engagement"  # type: ignore[index]


@pytest.mark.parametrize("code", ["unknown_code", "", "Reply_To_Customer", "follow_up"])
def test_unknown_action_codes_fail_clearly(code: str) -> None:
    with pytest.raises(UnknownActionCodeError, match="unknown action code"):
        action_category(code)
    assert issubclass(UnknownActionCodeError, ValueError)


def test_the_import_time_guard_rejects_an_uncategorized_or_invented_code() -> None:
    """``check_categories`` runs at import of actions.py: a new catalog code
    without a category (or a category for a code the rules do not emit) fails."""
    check_categories(ACTION_CATALOG, ACTION_CATEGORIES)  # the real mapping passes
    with pytest.raises(RuntimeError, match=r"missing=\['brand_new_action'\]"):
        check_categories((*ACTION_CATALOG, "brand_new_action"), ACTION_CATEGORIES)
    with pytest.raises(RuntimeError, match=r"unknown=\['invented'\]"):
        check_categories(ACTION_CATALOG, {**ACTION_CATEGORIES, "invented": "engagement"})


# --- stable ids -------------------------------------------------------------------------------


def test_action_id_format_and_determinism() -> None:
    first = action_id("update_close_date", "opportunity", DEAL)
    assert first == f"update_close_date:opportunity:{DEAL}"
    assert action_id("update_close_date", "opportunity", DEAL) == first
    # A UUID and its string (any case) give the same canonical id.
    assert action_id("update_close_date", "opportunity", str(DEAL).upper()) == first


def test_action_ids_differ_by_code_entity_type_and_entity() -> None:
    ids = {
        action_id("schedule_meeting", "company", COMPANY),
        action_id("assign_owner", "company", COMPANY),
        action_id("update_close_date", "opportunity", COMPANY),
        action_id("schedule_meeting", "company", uuid.UUID(int=1)),
    }
    assert len(ids) == 4


@pytest.mark.parametrize("entity_type", ["account", "Company", "", "signal"])
def test_invalid_entity_types_are_rejected(entity_type: str) -> None:
    with pytest.raises(ValueError, match="entity_type"):
        action_id("assign_owner", entity_type, COMPANY)
    assert ACTION_ENTITY_TYPES == ("company", "opportunity")


def test_unknown_code_or_malformed_entity_id_is_rejected() -> None:
    with pytest.raises(UnknownActionCodeError):
        action_id("follow_up", "company", COMPANY)
    with pytest.raises(ValueError):
        action_id("assign_owner", "company", "not-a-uuid")


# --- schemas ----------------------------------------------------------------------------------


def _source(**overrides: Any) -> dict[str, Any]:
    return {
        "type": "company",
        "tier": "P1",
        "urgency": "now",
        "freshness": "current",
        "refresh_failing": False,
        "evaluated_at": NOW,
        "valid_until": NOW + timedelta(hours=12),
        **overrides,
    }


def _action(**overrides: Any) -> dict[str, Any]:
    code = overrides.get("code", "update_close_date")
    entity_type = overrides.get("entity_type", "opportunity")
    entity_id = overrides.get("entity_id", DEAL)
    return {
        "id": action_id(code, entity_type, entity_id),
        "code": code,
        "category": action_category(code),
        "entity_type": entity_type,
        "entity_id": entity_id,
        "company_id": COMPANY,
        "company_name": "E2E Alpha",
        "opportunity_name": "E2E Alpha - Overdue renewal",
        "text": "Update the expected close date of E2E Alpha - Overdue renewal",
        "reason": "The close date (2026-11-21) passed 10 days ago while the deal is still open",
        "evidence": [
            {
                "type": "opportunity",
                "id": DEAL,
                "field": "expected_close_date",
                "value": "2026-11-21",
            }
        ],
        "suggestion_only": True,
        "source": _source(),
        **overrides,
    }


def test_a_complete_action_validates_and_serializes() -> None:
    action = NextActionRead.model_validate(_action())
    assert action.category == "deal_hygiene"
    assert action.evidence[0].field == "expected_close_date"
    assert action.source.freshness == "current"
    dumped = action.model_dump(mode="json")
    assert dumped["id"] == f"update_close_date:opportunity:{DEAL}"
    assert dumped["entity_id"] == str(DEAL)


def test_company_and_opportunity_fields_are_optional() -> None:
    action = NextActionRead.model_validate(
        _action(
            code="link_company",
            company_id=None,
            company_name=None,
            opportunity_name=None,
            source=_source(type="opportunity", tier="P2", urgency="soon"),
        )
    )
    assert action.company_id is None and action.company_name is None
    minimal = _action(code="assign_owner", entity_type="company", entity_id=COMPANY)
    del minimal["company_name"], minimal["opportunity_name"]
    parsed = NextActionRead.model_validate(minimal)
    assert parsed.company_name is None and parsed.opportunity_name is None


def test_suggestion_only_defaults_to_true() -> None:
    payload = _action()
    del payload["suggestion_only"]
    assert NextActionRead.model_validate(payload).suggestion_only is True


def test_id_and_category_must_be_the_derived_ones() -> None:
    with pytest.raises(ValidationError, match="id must be"):
        NextActionRead.model_validate(_action(id="random-id"))
    with pytest.raises(ValidationError, match="category does not match"):
        NextActionRead.model_validate(_action(category="engagement"))
    unknown = {**_action(), "code": "follow_up"}  # an action code the rules never emit
    with pytest.raises(ValidationError, match="unknown action code"):
        NextActionRead.model_validate(unknown)
    with pytest.raises(ValidationError):
        NextActionRead.model_validate(_action(category="revenue_risk"))


@pytest.mark.parametrize("freshness", ["current", "dirty", "expired"])
def test_source_accepts_results_with_metrics(freshness: str) -> None:
    source = NextActionSource.model_validate(_source(freshness=freshness, refresh_failing=True))
    assert source.freshness == freshness and source.refresh_failing is True


@pytest.mark.parametrize("freshness", ["pending", "missing", "outdated_model", "unknown"])
def test_source_rejects_results_without_metrics(freshness: str) -> None:
    with pytest.raises(ValidationError):
        NextActionSource.model_validate(_source(freshness=freshness))


def test_source_requires_its_metadata() -> None:
    for field in ("tier", "urgency", "evaluated_at", "valid_until", "refresh_failing"):
        payload = _source()
        del payload[field]
        with pytest.raises(ValidationError):
            NextActionSource.model_validate(payload)
    with pytest.raises(ValidationError):
        NextActionSource.model_validate(_source(type="signal"))


def test_evidence_is_validated() -> None:
    with pytest.raises(ValidationError):
        NextActionRead.model_validate(
            _action(evidence=[{"type": "opportunity", "id": "not-a-uuid"}])
        )


def test_no_due_date_field_exists() -> None:
    assert not any("due" in name for name in NextActionRead.model_fields)
    assert not any("due" in name for name in NextActionSource.model_fields)
    # Extra input is ignored, never surfaced.
    action = NextActionRead.model_validate(_action(due_date="2026-12-05"))
    assert "due_date" not in action.model_dump()


def test_the_page_carries_not_computed() -> None:
    page = NextActionsPage.model_validate(
        {"items": [_action()], "total": 1, "page": 1, "page_size": 25, "not_computed": 2}
    )
    assert page.total == 1 and page.not_computed == 2 and len(page.items) == 1
    empty = NextActionsPage.model_validate(
        {"items": [], "total": 0, "page": 1, "page_size": 25, "not_computed": 0}
    )
    assert empty.items == []
    with pytest.raises(ValidationError):
        NextActionsPage.model_validate(
            {"items": [], "total": 0, "page": 1, "page_size": 25, "not_computed": -1}
        )
    with pytest.raises(ValidationError):
        NextActionsPage.model_validate({"items": [], "total": 0, "page": 1, "page_size": 25})


# --- source contract: the exact persisted vocabularies and timestamps --------------------------


def test_source_vocabularies_are_the_rules_vocabularies() -> None:
    from typing import get_args

    from app.modules.intelligence import rules
    from app.modules.intelligence.schemas import PriorityTier, UrgencyLevel

    assert get_args(PriorityTier) == rules.TIERS == ("P1", "P2", "P3", "none")
    assert get_args(UrgencyLevel) == rules.URGENCY_LEVELS == ("now", "soon", "later", "none")


@pytest.mark.parametrize("tier", ["P1", "P2", "P3", "none"])
@pytest.mark.parametrize("urgency", ["now", "soon", "later", "none"])
def test_source_accepts_every_stored_tier_and_urgency(tier: str, urgency: str) -> None:
    source = NextActionSource.model_validate(_source(tier=tier, urgency=urgency))
    assert (source.tier, source.urgency) == (tier, urgency)


@pytest.mark.parametrize("tier", ["P0", "P4", "p1", "None", "", None, "high"])
def test_source_rejects_an_unknown_tier(tier: object) -> None:
    with pytest.raises(ValidationError):
        NextActionSource.model_validate(_source(tier=tier))


@pytest.mark.parametrize("urgency", ["urgent", "Now", "later ", "", None, "high"])
def test_source_rejects_an_unknown_urgency(urgency: object) -> None:
    with pytest.raises(ValidationError):
        NextActionSource.model_validate(_source(urgency=urgency))


@pytest.mark.parametrize("field", ["evaluated_at", "valid_until"])
def test_source_timestamps_are_never_null(field: str) -> None:
    # A stored result with metrics always has both (CHECK computed_state).
    with pytest.raises(ValidationError):
        NextActionSource.model_validate(_source(**{field: None}))


def test_source_timestamps_must_be_timezone_aware() -> None:
    naive = datetime(2026, 12, 1, 9, 0)
    with pytest.raises(ValidationError):
        NextActionSource.model_validate(
            _source(evaluated_at=naive, valid_until=naive + timedelta(hours=1))
        )


def test_source_respects_the_stored_validity_window() -> None:
    # CHECK validity_window: evaluated_at < valid_until <= evaluated_at + 24 hours.
    NextActionSource.model_validate(
        _source(valid_until=NOW + timedelta(hours=24))
    )  # the cap itself
    NextActionSource.model_validate(_source(valid_until=NOW + timedelta(seconds=1)))
    for valid_until in (NOW, NOW - timedelta(hours=1), NOW + timedelta(hours=24, seconds=1)):
        with pytest.raises(ValidationError, match="valid_until"):
            NextActionSource.model_validate(_source(valid_until=valid_until))
