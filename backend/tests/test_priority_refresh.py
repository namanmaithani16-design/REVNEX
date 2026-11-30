"""Priority batch processors (Sprint 4E-3b.2c, Phase 2b-2b), no database.

Error classification, id normalization, input validation, redacted logging,
and the batch -> per-entity fallback -> failure-recording driver with fake
attempts (the PostgreSQL behaviour is in tests/integration/test_priority_refresh.py).
"""

import logging
import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from typing import Any

import pytest
from sqlalchemy.exc import DBAPIError, OperationalError

from app.modules.intelligence import refresh
from app.modules.intelligence.refresh import BatchResult, Outcome, _Attempt

ORG = uuid.uuid4()
NOW = datetime(2026, 12, 1, 12, 0, tzinfo=UTC)
SECRET = "Acme Secret Holdings"


class _DriverError(Exception):
    def __init__(self, sqlstate: str | None) -> None:
        super().__init__(f"duplicate key value violates ... ({SECRET})")
        self.sqlstate = sqlstate


def _db_error(sqlstate: str | None) -> DBAPIError:
    return OperationalError(
        f"UPDATE companies SET name = '{SECRET}'", {"name": SECRET}, _DriverError(sqlstate)
    )


def _ids(n: int) -> list[uuid.UUID]:
    return sorted((uuid.uuid4() for _ in range(n)), key=str)


# --- classification and validation ----------------------------------------------------------


@pytest.mark.parametrize(
    ("sqlstate", "code", "transient"),
    [
        ("55P03", "lock_timeout", True),
        ("40P01", "deadlock", True),
        ("40001", "serialization_failure", True),
        ("57014", "statement_timeout", False),
        ("23503", "database_error", False),
        ("22012", "database_error", False),
        (None, "database_error", False),
    ],
)
def test_database_errors_are_classified_by_sqlstate(
    sqlstate: str | None, code: str, transient: bool
) -> None:
    assert refresh.classify_database_error(_db_error(sqlstate)) == (code, transient)


def test_evaluation_errors_are_classified() -> None:
    assert refresh.classify_evaluation_error(ValueError("bad window")) == "validity_error"
    assert refresh.classify_evaluation_error(KeyError("x")) == "evaluation_error"
    assert refresh.classify_evaluation_error(ZeroDivisionError()) == "evaluation_error"


def test_ids_are_unique_ascending_uuids() -> None:
    a, b = _ids(2)
    assert refresh.normalize_ids([b, a, b]) == [a, b]
    with pytest.raises(TypeError, match=r"uuid\.UUID"):
        refresh.normalize_ids([str(a)])  # type: ignore[list-item]


@pytest.mark.parametrize("value", [0, -1, 600_001, True, 1.5])
async def test_timeouts_are_validated_before_anything_runs(value: Any) -> None:
    for process in (refresh.process_company_batch, refresh.process_orphan_batch):
        with pytest.raises(ValueError, match="lock_timeout_ms"):
            await process(_NO_DATABASE, ORG, _ids(1), lock_timeout_ms=value)
        with pytest.raises(ValueError, match="statement_timeout_ms"):
            await process(_NO_DATABASE, ORG, _ids(1), statement_timeout_ms=value)


def test_the_clock_must_be_aware() -> None:
    with pytest.raises(ValueError, match="timezone-aware"):
        refresh._aware_now(lambda: datetime(2026, 12, 1))
    assert refresh._aware_now(lambda: NOW) == NOW


class _NoDatabase:
    @property
    def session_factory(self) -> Any:
        raise AssertionError("the database must not be used")


_NO_DATABASE: Any = _NoDatabase()


async def test_empty_batches_touch_nothing() -> None:
    assert (await refresh.process_company_batch(_NO_DATABASE, ORG, [])).outcomes == {}
    assert (await refresh.process_orphan_batch(_NO_DATABASE, ORG, [])).outcomes == {}


def test_failure_logs_are_redacted(caplog: pytest.LogCaptureFixture) -> None:
    entity = uuid.uuid4()
    with caplog.at_level(logging.WARNING, logger=refresh.logger.name):
        refresh._log_failure("company", ORG, entity, "database_error", _db_error("23503"))
        refresh._log_failure("orphan", ORG, entity, "evaluation_error", RuntimeError(SECRET))
    assert len(caplog.records) == 2
    for record in caplog.records:
        rendered = record.getMessage() + repr(record.__dict__)
        assert SECRET not in rendered and "UPDATE companies" not in rendered
        assert record.__dict__["entity_id"] == str(entity)  # type: ignore[index]
    assert caplog.records[0].__dict__["sqlstate"] == "23503"
    assert caplog.records[1].__dict__["error_type"] == "RuntimeError"


def test_batch_result_counts() -> None:
    a, b, c = _ids(3)
    result = BatchResult(
        entity="company",
        outcomes={a: Outcome.WRITTEN, b: Outcome.BUSY, c: Outcome.WRITTEN},
    )
    assert result.ids(Outcome.WRITTEN) == [a, c]
    assert result.counts() == {"written": 2, "busy": 1}


# --- the driver: batch, fallback, failure recording ------------------------------------------


class _Recorder:
    """Stands in for the database and store.record_failure."""

    def __init__(self) -> None:
        self.recorded: list[dict[str, Any]] = []
        self.commits = 0

    @property
    def session_factory(self) -> Any:
        recorder = self

        @asynccontextmanager
        async def factory() -> AsyncIterator[Any]:
            class _Session:
                async def commit(self) -> None:
                    recorder.commits += 1

            yield _Session()

        return factory


@pytest.fixture
def recorder(monkeypatch: pytest.MonkeyPatch) -> _Recorder:
    rec = _Recorder()

    async def no_tenant(*_: Any) -> None:
        return None

    async def record_failure(_session: Any, _org: uuid.UUID, **kwargs: Any) -> bool:
        rec.recorded.append(kwargs)
        return True

    monkeypatch.setattr(refresh, "set_current_organization", no_tenant)
    monkeypatch.setattr(refresh.store, "record_failure", record_failure)
    return rec


async def test_a_successful_batch_records_only_its_evaluation_failures(recorder: _Recorder) -> None:
    a, b = _ids(2)

    async def attempt_for(batch: list[uuid.UUID], attempt: _Attempt) -> None:
        attempt.observed = {a: 4, b: 9}
        attempt.outcomes = {a: Outcome.WRITTEN, b: Outcome.FAILED}
        attempt.errors = {b: "evaluation_error"}

    result = BatchResult(entity="company")
    await refresh._run(recorder, ORG, [a, b], result, attempt_for, clock=lambda: NOW)  # type: ignore[arg-type]
    assert not result.fallback
    assert result.outcomes == {a: Outcome.WRITTEN, b: Outcome.FAILED}
    assert recorder.recorded == [
        {
            "entity": "company",
            "entity_id": b,
            "observed_revision": 9,  # the revision captured BEFORE the attempt
            "error_code": "evaluation_error",
            "now": NOW,
        }
    ]
    assert result.backed_off == {b}


async def test_a_failed_batch_falls_back_to_fresh_per_entity_attempts(recorder: _Recorder) -> None:
    """The batch fails; each entity is retried in a NEW attempt that captures
    its own revision (never the batch's). Transient = busy, no back-off;
    other database errors = failed, backed off with THAT attempt's revision."""
    ok, busy, broken = _ids(3)
    calls: list[list[uuid.UUID]] = []

    async def attempt_for(batch: list[uuid.UUID], attempt: _Attempt) -> None:
        calls.append(batch)
        assert attempt.observed == {}  # every attempt starts empty: nothing reused
        if len(batch) > 1:
            attempt.observed = {i: 1 for i in batch}  # the batch's (now stale) capture
            raise _db_error("22012")
        entity = batch[0]
        attempt.observed = {entity: 7}  # recaptured by this attempt
        if entity == busy:
            raise _db_error("55P03")
        if entity == broken:
            raise _db_error("23503")
        attempt.outcomes = {entity: Outcome.WRITTEN}

    result = BatchResult(entity="orphan")
    await refresh._run(recorder, ORG, [ok, busy, broken], result, attempt_for, clock=lambda: NOW)  # type: ignore[arg-type]
    assert calls == [[ok, busy, broken], [ok], [busy], [broken]]
    assert result.fallback
    assert result.outcomes == {ok: Outcome.WRITTEN, busy: Outcome.BUSY, broken: Outcome.FAILED}
    assert result.errors == {busy: "lock_timeout", broken: "database_error"}
    assert [
        (r["entity_id"], r["observed_revision"], r["error_code"]) for r in recorder.recorded
    ] == [(broken, 7, "database_error")]
    assert result.backed_off == {broken}


async def test_a_single_entity_failure_needs_no_fallback(recorder: _Recorder) -> None:
    [entity] = _ids(1)

    async def attempt_for(batch: list[uuid.UUID], attempt: _Attempt) -> None:
        attempt.observed = {entity: 3}
        raise _db_error("40P01")

    result = BatchResult(entity="company")
    await refresh._run(recorder, ORG, [entity], result, attempt_for, clock=lambda: NOW)  # type: ignore[arg-type]
    assert not result.fallback
    assert result.outcomes == {entity: Outcome.BUSY} and result.errors == {entity: "deadlock"}
    assert recorder.recorded == []  # transient: never a back-off


async def test_a_failure_before_the_capture_is_not_backed_off(recorder: _Recorder) -> None:
    """Without a captured revision there is nothing safe to guard on."""
    [entity] = _ids(1)

    async def attempt_for(batch: list[uuid.UUID], attempt: _Attempt) -> None:
        raise _db_error("57014")  # e.g. a statement timeout before the capture

    result = BatchResult(entity="company")
    await refresh._run(recorder, ORG, [entity], result, attempt_for, clock=lambda: NOW)  # type: ignore[arg-type]
    assert result.outcomes == {entity: Outcome.FAILED}
    assert result.errors == {entity: "statement_timeout"}
    assert recorder.recorded == [] and result.backed_off == set()
