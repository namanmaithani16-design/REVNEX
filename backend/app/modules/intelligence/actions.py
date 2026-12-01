"""Next actions (Sprint 5.2): display categories and stable ids for the
priority-v1 suggested actions.

The actions themselves are produced ONLY by ``rules.py`` (``ACTION_CATALOG``,
at most ``PARAMETERS["max_actions"]`` per company) and stored by the worker in
the priority ``summary``. This module adds no rule, score or threshold: it
only groups the existing codes for display and gives every action a stable,
derived id. Actions are read-only suggestions (no dismissal / completion).
"""

import uuid
from collections.abc import Mapping
from types import MappingProxyType
from typing import Literal, get_args

from app.modules.intelligence.rules import ACTION_CATALOG

ActionCategory = Literal["customer_response", "deal_hygiene", "engagement", "signals", "ownership"]
ActionEntityType = Literal["company", "opportunity"]  # rules.Action.entity_type

ACTION_CATEGORIES_ORDER: tuple[ActionCategory, ...] = get_args(ActionCategory)
ACTION_ENTITY_TYPES: tuple[ActionEntityType, ...] = get_args(ActionEntityType)

# Every code of rules.ACTION_CATALOG -> exactly ONE display category.
ACTION_CATEGORIES: Mapping[str, ActionCategory] = MappingProxyType(
    {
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
)


def check_categories(catalog: tuple[str, ...], categories: Mapping[str, str]) -> None:
    """Raises unless ``categories`` covers ``catalog`` exactly (no code missing,
    no unknown code)."""
    missing = sorted(set(catalog) - set(categories))
    unknown = sorted(set(categories) - set(catalog))
    if missing or unknown:
        raise RuntimeError(
            "ACTION_CATEGORIES must cover rules.ACTION_CATALOG exactly; "
            f"missing={missing} unknown={unknown}"
        )


# Exhaustive by construction: a code added to (or removed from) the catalog
# without updating this mapping fails at import, never silently uncategorized.
check_categories(ACTION_CATALOG, ACTION_CATEGORIES)


class UnknownActionCodeError(ValueError):
    """An action code that is not in rules.ACTION_CATALOG."""


def action_category(code: str) -> ActionCategory:
    """The display category of an action code; raises for an unknown code."""
    try:
        return ACTION_CATEGORIES[code]
    except KeyError:
        raise UnknownActionCodeError(f"unknown action code: {code!r}") from None


def action_id(code: str, entity_type: str, entity_id: uuid.UUID | str) -> str:
    """The stable id ``{code}:{entity_type}:{entity_id}``.

    Deterministic (no randomness, no database id): the rules emit each code at
    most once per entity, so the id is unique. The entity id is normalized to
    the canonical lowercase UUID form, so a UUID and its string give the same
    id. Raises ValueError for an unknown code, entity type or malformed id."""
    action_category(code)  # validates the code
    if entity_type not in ACTION_ENTITY_TYPES:
        raise ValueError(f"entity_type must be one of {ACTION_ENTITY_TYPES}, not {entity_type!r}")
    canonical = entity_id if isinstance(entity_id, uuid.UUID) else uuid.UUID(entity_id)
    return f"{code}:{entity_type}:{canonical}"
