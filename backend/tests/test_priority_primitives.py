"""Worker store primitives (Sprint 4E-3b.2c, Phase 2b-2a), no database.

The back-off schedule, the due condition's shape, and that every invalid input
is rejected BEFORE the first statement (a sentinel session fails on any use).
"""

import uuid
from datetime import UTC, datetime, timedelta
from typing import Any, NoReturn

import pytest
from sqlalchemy.dialects import postgresql

from app.modules.intelligence import store
from app.modules.intelligence.models import CompanyPriorityRecord

ORG = uuid.uuid4()
NOW = datetime(2026, 12, 1, 12, 0, tzinfo=UTC)


class _NoStatements:
    """A session that must never be used: validation has to fail first."""

    async def execute(self, *_: Any, **__: Any) -> NoReturn:
        raise AssertionError("a statement was sent before the input was validated")

    async def scalar(self, *_: Any, **__: Any) -> NoReturn:
        raise AssertionError("a statement was sent before the input was validated")

    async def scalars(self, *_: Any, **__: Any) -> NoReturn:
        raise AssertionError("a statement was sent before the input was validated")


SESSION: Any = _NoStatements()


def test_failure_backoff_doubles_from_one_minute_and_caps_at_one_hour() -> None:
    expected = [60, 120, 240, 480, 960, 1920, 3600, 3600, 3600]
    assert [store.failure_backoff(n).total_seconds() for n in range(9)] == expected
    assert store.failure_backoff(10_000) == timedelta(hours=1)  # no overflow, still the cap
    with pytest.raises(ValueError, match="negative"):
        store.failure_backoff(-1)


def test_the_due_condition_has_exactly_the_four_discovery_terms() -> None:
    table = CompanyPriorityRecord.__table__
    sql = str(
        store._due(table, NOW, "priority-v1").compile(  # type: ignore[arg-type]
            dialect=postgresql.dialect(), compile_kwargs={"literal_binds": True}
        )
    )
    assert sql.count(" OR ") == 3
    for term in (
        "company_priorities.dirty",
        "company_priorities.valid_until IS NULL",
        "company_priorities.valid_until <= ",
        "company_priorities.model_version != 'priority-v1'",
    ):
        assert term in sql
    assert "retry_after" not in sql  # discovery filters it separately


@pytest.mark.parametrize(
    "error_code", ["", "A", "has-dash", "has space", "café", "x" * 61, "evaluation_error\n"]
)
async def test_record_failure_rejects_bad_error_codes_before_any_statement(error_code: str) -> None:
    with pytest.raises(ValueError, match="error_code"):
        await store.record_failure(
            SESSION,
            ORG,
            entity="company",
            entity_id=uuid.uuid4(),
            observed_revision=1,
            error_code=error_code,
            now=NOW,
        )


@pytest.mark.parametrize(
    ("overrides", "message"),
    [
        ({"entity": "group"}, "entity"),
        ({"now": datetime(2026, 12, 1, 12, 0)}, "naive"),
        ({"observed_revision": 0}, "observed_revision"),
        ({"observed_revision": -3}, "observed_revision"),
    ],
)
async def test_record_failure_validates_before_any_statement(
    overrides: dict[str, Any], message: str
) -> None:
    arguments: dict[str, Any] = {
        "entity": "company",
        "entity_id": uuid.uuid4(),
        "observed_revision": 1,
        "error_code": "evaluation_error",
        "now": NOW,
        **overrides,
    }
    with pytest.raises(ValueError, match=message):
        await store.record_failure(SESSION, ORG, **arguments)


@pytest.mark.parametrize(
    ("currency", "generation", "now", "message"),
    [
        ("usd", 1, NOW, "currency"),
        ("USD", 0, NOW, "generation"),
        ("USD", 1, datetime(2026, 12, 1), "naive"),
    ],
)
async def test_record_fanout_failure_validates_before_any_statement(
    currency: str, generation: int, now: datetime, message: str
) -> None:
    with pytest.raises(ValueError, match=message):
        await store.record_fanout_failure(SESSION, ORG, currency, generation, now=now)


async def test_delete_orphan_result_validates_before_any_statement() -> None:
    with pytest.raises(ValueError, match="seen_revision"):
        await store.delete_orphan_result(SESSION, ORG, uuid.uuid4(), seen_revision=0)


async def test_empty_inputs_send_no_statement() -> None:
    assert await store.try_lock_companies(SESSION, ORG, []) == []
    assert await store.lock_and_read_company_revisions(SESSION, ORG, []) == {}
    assert await store.lock_and_read_orphan_revisions(SESSION, ORG, []) == {}
    assert await store.lock_group_rows(SESSION, ORG) == []
    assert await store.ensure_pending_companies(SESSION, ORG, []) == []
    assert await store.ensure_pending_orphans(SESSION, ORG, []) == []


def test_the_try_lock_uses_the_lock_takers_key() -> None:
    company = uuid.uuid4()
    assert store._priority_lock_key(ORG, company) == f"revnex:priority:{ORG}:{company}"
