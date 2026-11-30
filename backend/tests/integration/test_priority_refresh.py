"""Priority batch processors (Sprint 4E-3b.2c, Phase 2b-2b), real PostgreSQL.

The processors run as ``revnex_worker`` (``worker_database``), as the worker
will; setup and assertions use ``revnex_app`` (``app_database``). Races are
injected through hooks that wrap the real functions at exact points of the
sequence; every wait is synchronized on a PostgreSQL backend's lock state.
"""

import asyncio
import logging
import uuid
from collections.abc import Callable
from dataclasses import fields
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any

import pytest
from sqlalchemy import Table, select, text

from app.db.session import Database
from app.modules.intelligence import refresh, rules, service, store
from app.modules.intelligence.refresh import Outcome
from app.modules.intelligence.rules import MODEL_VERSION
from app.modules.intelligence.validity import next_change_at
from tests.integration.conftest import Actor
from tests.integration.test_intelligence_store import (
    WAIT_TIMEOUT,
    C,
    O,
    _background,
    _persist_all,
    _pid_slot,
    _post,
    _seed,
    _tenant,
    _wait_until_waiting,
)

COMPANY_FIELDS = [f.name for f in fields(store.CompanyRow)]
OPPORTUNITY_FIELDS = [f.name for f in fields(store.OpportunityRow)]


@pytest.fixture
async def ada(register: Callable[..., Any]) -> Actor:
    actor: Actor = await register("ada")
    assert actor.organization_id
    return actor


@pytest.fixture
async def stored(ada: Actor, app_database: Database) -> dict[str, str]:
    """Acme (deal0, deal1), Globex (deal2), Zed (deal3) and the Unicode
    companies computed and current; one computed orphan; one PENDING company."""
    ids = await _seed(ada)
    org = uuid.UUID(ada.organization_id or "")
    async with _tenant(app_database, str(org)) as session:
        await _persist_all(session, org, datetime.now(UTC))
        pending = await _post(ada, "/api/v1/companies", {"name": "Pending"})
        await store.mark_companies_dirty(session, org, [uuid.UUID(pending)])
        await session.commit()
    return ids | {"pending": pending, "org": str(org)}


def _ids(stored: dict[str, str], *names: str) -> list[uuid.UUID]:
    return [uuid.UUID(stored[name]) for name in names]


async def _row(
    app_database: Database, org: uuid.UUID, table: Table, entity_id: uuid.UUID
) -> dict[str, Any] | None:
    key = table.c.company_id if table is C else table.c.opportunity_id
    async with _tenant(app_database, str(org)) as session:
        row = (await session.execute(select(table).where(key == entity_id))).mappings().first()
        return dict(row) if row is not None else None


async def _group(app_database: Database, org: uuid.UUID, company_id: uuid.UUID) -> set[uuid.UUID]:
    async with _tenant(app_database, str(org)) as session:
        return set(
            await session.scalars(select(O.c.opportunity_id).where(O.c.company_id == company_id))
        )


async def _mark(
    app_database: Database,
    org: uuid.UUID,
    *,
    companies: list[uuid.UUID] = [],  # noqa: B006 - never mutated
    orphans: list[uuid.UUID] = [],  # noqa: B006
) -> None:
    """A committed MARK-ONLY writer (no advisory lock), as a CRM sync page."""
    async with _tenant(app_database, str(org)) as session:
        await store.mark_dirty(session, org, company_ids=companies, orphan_ids=orphans)
        await session.commit()


async def _expected_company(
    app_database: Database, org: uuid.UUID, company_id: uuid.UUID, now: datetime
) -> tuple[store.CompanyRow, list[store.OpportunityRow]]:
    """The API's evaluation (load_company_context + evaluate_company_context,
    as service.company_priority) with an independently computed validity."""
    async with _tenant(app_database, str(org)) as session:
        facts = await service.load_intelligence_facts(session, org, now, company_id=company_id)
        await session.rollback()
    context = facts.contexts[company_id]
    company, opportunities = service.evaluate_company_context(context, now)
    valid_until = next_change_at(
        now,
        opportunities=context.opportunities,
        signals=context.signals,
        activity=context.activity,
        snapshot=context.snapshot,
        next_company_activity_at=facts.upcoming.next_company_activity_at.get(company_id),
        next_opportunity_activity_at=facts.upcoming.next_opportunity_activity_at,
    )
    return (
        store.project_company(
            company, owner_user_id=context.company.owner_user_id, valid_until=valid_until
        ),
        [store.project_opportunity(o, valid_until=valid_until) for o in opportunities],
    )


def _stored_equals(row: dict[str, Any], expected: Any, names: list[str]) -> None:
    for name in names:
        assert row[name] == getattr(expected, name), name


async def _company_freshness(
    app_database: Database, org: uuid.UUID, company_id: uuid.UUID, now: datetime
) -> str:
    async with _tenant(app_database, str(org)) as session:
        value: str = await session.scalar(
            select(store.company_freshness_sql(now)).where(C.c.company_id == company_id)
        )
        return value


class _Logs(logging.Handler):
    """Collects the processor's log records (attached after the app configured logging)."""

    def __init__(self) -> None:
        super().__init__(logging.DEBUG)
        self.records: list[logging.LogRecord] = []

    def emit(self, record: logging.LogRecord) -> None:
        self.records.append(record)

    def text(self) -> str:
        return "\n".join(r.getMessage() + repr(r.__dict__) for r in self.records)


@pytest.fixture
def logs() -> Any:
    handler = _Logs()
    refresh.logger.addHandler(handler)
    try:
        yield handler
    finally:
        refresh.logger.removeHandler(handler)


# --- company processing ------------------------------------------------------------------------


async def test_every_due_state_becomes_current_and_equals_the_api_evaluation(
    app_database: Database, worker_database: Database, stored: dict[str, str]
) -> None:
    """Pending, dirty, expired and outdated-model rows: one batch makes each
    current; every stored column equals the API's evaluation at the SAME now,
    and valid_until equals next_change_at for those facts."""
    org = uuid.UUID(stored["org"])
    acme, globex, zed, pending = _ids(stored, "Acme", "Globex", "Zed", "pending")
    await _mark(app_database, org, companies=[acme])  # dirty
    async with _tenant(app_database, str(org)) as session:  # outdated model (Zed)
        await session.execute(
            text(
                "UPDATE company_priorities SET model_version = 'priority-v0' WHERE company_id = :c"
            ),
            {"c": zed},
        )
        await session.commit()
    globex_row = await _row(app_database, org, C, globex)
    assert globex_row is not None
    now = globex_row["valid_until"] + timedelta(seconds=1)  # Globex (and the rest) expired
    revisions = {
        c: (await _row(app_database, org, C, c) or {})["dirty_revision"]
        for c in (acme, globex, zed, pending)
    }

    result = await refresh.process_company_batch(
        worker_database, org, [zed, pending, globex, acme], clock=lambda: now
    )

    assert result.outcomes == dict.fromkeys((acme, globex, zed, pending), Outcome.WRITTEN)
    assert not result.fallback and result.errors == {} and result.backed_off == set()
    for company_id in (acme, globex, zed, pending):
        row = await _row(app_database, org, C, company_id)
        assert row is not None
        expected, group = await _expected_company(app_database, org, company_id, now)
        _stored_equals(row, expected, COMPANY_FIELDS[1:])  # every stored result column
        assert row["evaluated_at"] == now and row["valid_until"] > now
        assert row["model_version"] == MODEL_VERSION
        # The worker never marks: the captured revision is the computed one.
        assert row["dirty_revision"] == row["computed_revision"] == revisions[company_id]
        assert await _company_freshness(app_database, org, company_id, now) == "current"
        assert await _company_freshness(app_database, org, company_id, row["valid_until"]) == (
            "expired"
        )
        assert (
            await _company_freshness(
                app_database, org, company_id, row["valid_until"] - (timedelta(microseconds=1))
            )
            == "current"
        )
        for opportunity in group:
            stored_opp = await _row(app_database, org, O, opportunity.opportunity_id)
            assert stored_opp is not None and stored_opp["company_id"] == company_id
            assert stored_opp["company_revision"] == revisions[company_id]
            _stored_equals(stored_opp, opportunity, OPPORTUNITY_FIELDS[2:])
    # The same numbers the API endpoint returns, at the same timestamp.
    async with _tenant(app_database, str(org)) as session:
        api = await service.company_priority(
            session, SimpleNamespace(organization_id=org), acme, now
        )  # type: ignore[arg-type]
        await session.rollback()
    acme_row = await _row(app_database, org, C, acme)
    assert acme_row is not None
    assert (api.tier, api.urgency.level, api.importance.level, api.confidence.level) == (
        acme_row["tier"],
        acme_row["urgency"],
        acme_row["importance"],
        acme_row["confidence"],
    )
    assert api.evaluated_at == acme_row["evaluated_at"]


async def test_group_replacement_follows_closed_and_moved_opportunities(
    app_database: Database, worker_database: Database, stored: dict[str, str], ada: Actor
) -> None:
    org = uuid.UUID(stored["org"])
    acme, globex, deal1, deal2 = _ids(stored, "Acme", "Globex", "deal1", "deal2")
    response = await ada.patch(f"/api/v1/opportunities/{deal1}", json={"status": "lost"})
    assert response.status_code == 200, response.text
    response = await ada.patch(f"/api/v1/opportunities/{deal2}", json={"company_id": str(acme)})
    assert response.status_code == 200, response.text
    await _mark(app_database, org, companies=[acme, globex])  # rule 4 (wired in 4E-3b.3)

    result = await refresh.process_company_batch(worker_database, org, [acme, globex])

    assert result.outcomes == {acme: Outcome.WRITTEN, globex: Outcome.WRITTEN}
    deal0 = uuid.UUID(stored["deal0"])
    assert await _group(app_database, org, acme) == {deal0, deal2}  # deal2 moved in
    assert await _group(app_database, org, globex) == set()
    assert await _row(app_database, org, O, deal1) is None  # closed: removed
    moved = await _row(app_database, org, O, deal2)
    acme_row = await _row(app_database, org, C, acme)
    assert moved is not None and acme_row is not None
    assert moved["company_revision"] == acme_row["computed_revision"]


async def test_deleted_companies_are_skipped(
    app_database: Database,
    worker_database: Database,
    stored: dict[str, str],
    ada: Actor,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Deleted before the batch: no row (MISSING). Deleted after the capture,
    before the facts: GONE. The others are written."""
    org = uuid.UUID(stored["org"])
    acme, globex, zed = _ids(stored, "Acme", "Globex", "Zed")
    assert (await ada.delete(f"/api/v1/companies/{zed}")).status_code == 204
    original = refresh.load_intelligence_facts

    async def delete_globex_then_load(*args: Any, **kwargs: Any) -> Any:
        # The worker holds the advisory locks but NO row lock yet: the delete
        # (and its cascade to company_priorities) does not wait for it.
        response = await asyncio.wait_for(
            ada.delete(f"/api/v1/companies/{globex}"), timeout=WAIT_TIMEOUT
        )
        assert response.status_code == 204
        return await original(*args, **kwargs)

    monkeypatch.setattr(refresh, "load_intelligence_facts", delete_globex_then_load)
    await _mark(app_database, org, companies=[acme])
    result = await refresh.process_company_batch(worker_database, org, [acme, globex, zed])
    assert result.outcomes == {
        acme: Outcome.WRITTEN,
        globex: Outcome.GONE,
        zed: Outcome.MISSING,
    }
    assert await _row(app_database, org, C, globex) is None


async def test_a_mark_only_writer_supersedes_the_result_without_waiting(
    app_database: Database,
    worker_database: Database,
    stored: dict[str, str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A mark-only writer commits while the worker evaluates (after its
    capture and facts). It never waits - the worker holds no row lock while
    computing - and the stale result is rejected; the row stays dirty."""
    org = uuid.UUID(stored["org"])
    acme, globex = _ids(stored, "Acme", "Globex")
    await _mark(app_database, org, companies=[acme, globex])
    before = await _row(app_database, org, C, acme)
    assert before is not None
    original = refresh.evaluate_company_context

    async def writer() -> None:
        async with _tenant(app_database, str(org)) as session:
            await session.execute(
                text("UPDATE companies SET name = 'Acme Renamed' WHERE id = :c"), {"c": acme}
            )
            await store.mark_companies_dirty(session, org, [acme])
            await session.commit()

    pending_writes: list[Any] = []

    def evaluate(context: Any, now: datetime) -> Any:
        if context.company.id == acme and not pending_writes:
            pending_writes.append(asyncio.get_running_loop().create_task(writer()))
        return original(context, now)

    monkeypatch.setattr(refresh, "evaluate_company_context", evaluate)
    real_lock = refresh.store.lock_and_read_company_revisions

    async def lock_after_the_writer(*args: Any, **kwargs: Any) -> Any:
        await asyncio.wait_for(pending_writes[0], timeout=WAIT_TIMEOUT)  # committed, never blocked
        return await real_lock(*args, **kwargs)

    monkeypatch.setattr(refresh.store, "lock_and_read_company_revisions", lock_after_the_writer)
    result = await refresh.process_company_batch(worker_database, org, [acme, globex])

    assert result.outcomes == {acme: Outcome.SUPERSEDED, globex: Outcome.WRITTEN}
    after = await _row(app_database, org, C, acme)
    assert after is not None
    assert after["dirty_revision"] == before["dirty_revision"] + 1 and after["dirty"]
    assert after["evaluated_at"] == before["evaluated_at"]  # nothing written
    assert after["failed_attempts"] == 0  # superseded is not a failure
    monkeypatch.undo()
    again = await refresh.process_company_batch(worker_database, org, [acme])
    assert again.outcomes == {acme: Outcome.WRITTEN}
    final = await _row(app_database, org, C, acme)
    assert final is not None and final["name_casefold"] == "acme renamed" and not final["dirty"]


async def test_busy_advisory_locks_are_skipped_without_waiting(
    app_database: Database, worker_database: Database, stored: dict[str, str]
) -> None:
    org = uuid.UUID(stored["org"])
    acme, globex = _ids(stored, "Acme", "Globex")
    await _mark(app_database, org, companies=[acme, globex])
    before = await _row(app_database, org, C, acme)
    async with _tenant(app_database, str(org)) as holder:  # a lock-taking writer
        await store.lock_companies(holder, org, [acme])
        result = await asyncio.wait_for(
            refresh.process_company_batch(worker_database, org, [acme, globex]), timeout=10
        )
        await holder.rollback()
    assert result.outcomes == {acme: Outcome.BUSY, globex: Outcome.WRITTEN}
    assert result.errors == {} and result.backed_off == set()
    assert await _row(app_database, org, C, acme) == before  # untouched, no back-off


async def test_an_uncommitted_mark_times_out_as_busy_and_the_batch_falls_back(
    app_database: Database, worker_database: Database, stored: dict[str, str]
) -> None:
    """With a lock timeout the worker YIELDS: the write phase cannot lock
    Acme's row (a mark-only writer holds it), 55P03 aborts the batch, the
    per-company fallback writes Globex and reports Acme busy - no back-off."""
    org = uuid.UUID(stored["org"])
    acme, globex = _ids(stored, "Acme", "Globex")
    await _mark(app_database, org, companies=[acme, globex])
    async with _tenant(app_database, str(org)) as holder:
        await store.mark_companies_dirty(holder, org, [acme])  # uncommitted, row locked
        result = await asyncio.wait_for(
            refresh.process_company_batch(
                worker_database, org, [acme, globex], lock_timeout_ms=200
            ),
            timeout=WAIT_TIMEOUT,
        )
        await holder.rollback()
    assert result.fallback
    assert result.outcomes == {acme: Outcome.BUSY, globex: Outcome.WRITTEN}
    assert result.errors == {acme: "lock_timeout"} and result.backed_off == set()
    acme_row = await _row(app_database, org, C, acme)
    assert acme_row is not None and acme_row["failed_attempts"] == 0 and acme_row["dirty"]


async def test_without_a_timeout_the_write_phase_waits_and_the_newer_mark_wins(
    app_database: Database,
    worker_database: Database,
    stored: dict[str, str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    org = uuid.UUID(stored["org"])
    [acme] = _ids(stored, "Acme")
    await _mark(app_database, org, companies=[acme])
    before = await _row(app_database, org, C, acme)
    assert before is not None
    slot = _pid_slot()
    real_lock = refresh.store.lock_and_read_company_revisions

    async def report_then_lock(session: Any, *args: Any, **kwargs: Any) -> Any:
        slot.set_result(int(await session.scalar(text("SELECT pg_backend_pid()"))))
        return await real_lock(session, *args, **kwargs)

    monkeypatch.setattr(refresh.store, "lock_and_read_company_revisions", report_then_lock)
    async with _background() as tasks, _tenant(app_database, str(org)) as holder:
        await store.mark_companies_dirty(holder, org, [acme])  # uncommitted
        worker = asyncio.create_task(refresh.process_company_batch(worker_database, org, [acme]))
        tasks.append(worker)
        await _wait_until_waiting(app_database, slot, worker)  # the write phase waits
        await holder.commit()  # the newer mark commits
        result = await asyncio.wait_for(worker, timeout=WAIT_TIMEOUT)
    assert result.outcomes == {acme: Outcome.SUPERSEDED}
    after = await _row(app_database, org, C, acme)
    assert after is not None and after["dirty_revision"] == before["dirty_revision"] + 1
    assert after["evaluated_at"] == before["evaluated_at"] and after["dirty"]


async def test_an_evaluation_failure_is_isolated_backed_off_and_retried(
    app_database: Database,
    worker_database: Database,
    stored: dict[str, str],
    monkeypatch: pytest.MonkeyPatch,
    logs: Any,
) -> None:
    org = uuid.UUID(stored["org"])
    acme, globex, zed = _ids(stored, "Acme", "Globex", "Zed")
    await _mark(app_database, org, companies=[acme, globex, zed])
    before = {c: await _row(app_database, org, C, c) for c in (globex, zed)}
    now = datetime.now(UTC)
    original_evaluate, original_validity = refresh.evaluate_company_context, refresh.next_change_at

    def evaluate(context: Any, at: datetime) -> Any:
        if context.company.id == globex:
            raise RuntimeError("could not evaluate Globex Secret Plans")
        return original_evaluate(context, at)

    def validity(at: datetime, **kwargs: Any) -> datetime:
        if (
            kwargs.get("snapshot") is None
            and kwargs["opportunities"]
            and any(o.company_id == zed for o in kwargs["opportunities"])
        ):
            return at  # valid_until == evaluated_at: rejected by the projection
        return original_validity(at, **kwargs)

    monkeypatch.setattr(refresh, "evaluate_company_context", evaluate)
    monkeypatch.setattr(refresh, "next_change_at", validity)
    result = await refresh.process_company_batch(
        worker_database, org, [acme, globex, zed], clock=lambda: now
    )

    assert not result.fallback  # isolated: the batch itself committed
    assert result.outcomes == {
        acme: Outcome.WRITTEN,
        globex: Outcome.FAILED,
        zed: Outcome.FAILED,
    }
    assert result.errors == {globex: "evaluation_error", zed: "validity_error"}
    assert result.backed_off == {globex, zed}
    for company_id in (globex, zed):
        row = await _row(app_database, org, C, company_id)
        old = before[company_id]
        assert row is not None and old is not None
        assert row["failed_attempts"] == 1 and row["retry_after"] == now + timedelta(seconds=60)
        assert row["last_error_code"] == result.errors[company_id]
        assert (row["dirty_revision"], row["computed_revision"]) == (
            old["dirty_revision"],
            old["computed_revision"],
        )  # revisions never touched
        assert row["evaluated_at"] == old["evaluated_at"]  # no result written
    assert "Secret Plans" not in logs.text() and "Globex" not in logs.text()
    monkeypatch.undo()
    retry = await refresh.process_company_batch(
        worker_database, org, [globex, zed], clock=lambda: now + timedelta(seconds=61)
    )
    assert retry.outcomes == {globex: Outcome.WRITTEN, zed: Outcome.WRITTEN}
    for company_id in (globex, zed):
        row = await _row(app_database, org, C, company_id)
        assert row is not None and row["failed_attempts"] == 0 and row["retry_after"] is None


async def test_a_database_error_rolls_back_the_batch_and_the_fallback_recaptures(
    app_database: Database,
    worker_database: Database,
    stored: dict[str, str],
    monkeypatch: pytest.MonkeyPatch,
    logs: Any,
) -> None:
    """A real PostgreSQL error (22012) while writing Globex aborts the batch:
    nothing of it remains. Between the batch and the fallback a newer mark is
    committed on Acme; the fallback RECAPTURES it and writes with it. Globex
    fails again on its own, is backed off with ITS fallback revision, and
    keeps its old result."""
    org = uuid.UUID(stored["org"])
    acme, globex, zed = _ids(stored, "Acme", "Globex", "Zed")
    await _mark(app_database, org, companies=[acme, globex, zed])
    globex_before = await _row(app_database, org, C, globex)
    assert globex_before is not None
    real_write, real_try = refresh.store.write_company_result, refresh.store.try_lock_companies
    calls = {"try": 0}

    async def write(session: Any, org_id: uuid.UUID, row: Any, **kwargs: Any) -> bool:
        if row.company_id == globex:
            await session.execute(text("SELECT 1 / 0"))  # a real database error
        return await real_write(session, org_id, row, **kwargs)

    async def try_lock(session: Any, org_id: uuid.UUID, ids: Any) -> Any:
        calls["try"] += 1
        if calls["try"] == 2:  # the batch has rolled back; the fallback starts
            await _mark(app_database, org, companies=[acme])
        return await real_try(session, org_id, ids)

    monkeypatch.setattr(refresh.store, "write_company_result", write)
    monkeypatch.setattr(refresh.store, "try_lock_companies", try_lock)
    result = await refresh.process_company_batch(worker_database, org, [acme, globex, zed])

    assert result.fallback
    assert result.outcomes == {
        acme: Outcome.WRITTEN,
        globex: Outcome.FAILED,
        zed: Outcome.WRITTEN,
    }
    assert result.errors == {globex: "database_error"} and result.backed_off == {globex}
    acme_row = await _row(app_database, org, C, acme)
    assert acme_row is not None and not acme_row["dirty"]  # written with the RECAPTURED revision
    globex_row = await _row(app_database, org, C, globex)
    assert globex_row is not None
    assert globex_row["evaluated_at"] == globex_before["evaluated_at"]  # no partial write
    assert globex_row["dirty_revision"] == globex_before["dirty_revision"]
    assert globex_row["computed_revision"] == globex_before["computed_revision"]
    assert globex_row["failed_attempts"] == 1 and globex_row["last_error_code"] == "database_error"
    text_logged = logs.text()
    assert "22012" in text_logged and "1 / 0" not in text_logged and "division" not in text_logged


async def test_a_cancelled_batch_leaves_no_rows_and_no_locks(
    app_database: Database,
    worker_database: Database,
    stored: dict[str, str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    org = uuid.UUID(stored["org"])
    acme, globex = _ids(stored, "Acme", "Globex")
    await _mark(app_database, org, companies=[acme, globex])
    before = {c: await _row(app_database, org, C, c) for c in (acme, globex)}
    reached, never = asyncio.Event(), asyncio.Event()
    real_lock = refresh.store.lock_group_rows

    async def stall(*args: Any, **kwargs: Any) -> Any:  # inside the write phase, rows locked
        locked = await real_lock(*args, **kwargs)
        reached.set()
        await never.wait()
        return locked

    monkeypatch.setattr(refresh.store, "lock_group_rows", stall)
    task = asyncio.create_task(refresh.process_company_batch(worker_database, org, [acme, globex]))
    await asyncio.wait_for(reached.wait(), timeout=WAIT_TIMEOUT)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    async with _tenant(app_database, str(org)) as probe:  # every lock was released
        assert await store.try_lock_companies(probe, org, [acme, globex]) == sorted(
            [acme, globex], key=str
        )
        assert await store.lock_and_read_company_revisions(probe, org, [acme, globex])
        await probe.rollback()
    assert {c: await _row(app_database, org, C, c) for c in (acme, globex)} == before


async def test_company_batches_never_reach_another_organization(
    app_database: Database,
    worker_database: Database,
    stored: dict[str, str],
    register: Callable[..., Any],
) -> None:
    org = uuid.UUID(stored["org"])
    [acme] = _ids(stored, "Acme")
    bob: Actor = await register("bob")
    bob_org = uuid.UUID(bob.organization_id or "")
    bob_company = uuid.UUID(await _post(bob, "/api/v1/companies", {"name": "Bob Co"}))
    async with _tenant(app_database, str(bob_org)) as session:
        await store.mark_companies_dirty(session, bob_org, [bob_company])
        await session.commit()
    await _mark(app_database, org, companies=[acme])
    acme_before, bob_before = (
        await _row(app_database, org, C, acme),
        await _row(app_database, bob_org, C, bob_company),
    )
    in_ada = await refresh.process_company_batch(worker_database, org, [bob_company])
    in_bob = await refresh.process_company_batch(worker_database, bob_org, [acme])
    assert in_ada.outcomes == {bob_company: Outcome.MISSING}
    assert in_bob.outcomes == {acme: Outcome.MISSING}
    assert await _row(app_database, org, C, acme) == acme_before
    assert await _row(app_database, bob_org, C, bob_company) == bob_before


# --- orphan processing -------------------------------------------------------------------------


async def test_orphans_are_evaluated_exactly_as_the_api_does(
    app_database: Database, worker_database: Database, stored: dict[str, str]
) -> None:
    org = uuid.UUID(stored["org"])
    [orphan] = _ids(stored, "orphan")
    await _mark(app_database, org, orphans=[orphan])
    before = await _row(app_database, org, O, orphan)
    assert before is not None
    now = datetime.now(UTC)

    result = await refresh.process_orphan_batch(worker_database, org, [orphan], clock=lambda: now)

    assert result.outcomes == {orphan: Outcome.WRITTEN}
    row = await _row(app_database, org, O, orphan)
    assert row is not None and row["company_id"] is None and not row["dirty"]
    assert row["computed_revision"] == before["dirty_revision"]  # no self-mark
    assert row["evaluated_at"] == now and row["valid_until"] > now
    async with _tenant(app_database, str(org)) as session:
        api = await service.opportunity_priority(
            session,
            SimpleNamespace(organization_id=org),  # type: ignore[arg-type]
            orphan,
            now,
        )
        facts = await service.load_intelligence_facts(session, org, now, orphan_ids=[orphan])
        await session.rollback()
    assert (api.tier, api.urgency.level, api.importance.level, api.confidence.level) == (
        row["tier"],
        row["urgency"],
        row["importance"],
        row["confidence"],
    )
    assert api.expected_close_date == row["expected_close_date"]
    assert api.probability == row["probability"] and api.latest_fact_at == row["latest_fact_at"]
    summary = row["summary"]
    assert summary["days_overdue"] == api.days_overdue
    assert [r["code"] for r in summary["urgency"]["reasons"]] == [
        r.code for r in api.urgency.reasons
    ][: store.SUMMARY_REASONS]
    assert [a["code"] for a in summary["actions"]] == [a.code for a in api.actions]
    [facts_row] = facts.orphan_opportunities
    assert row["valid_until"] == next_change_at(
        now,
        opportunities=[facts_row],
        signals=facts.orphan_signals.get(orphan, ()),
        next_opportunity_activity_at=facts.upcoming.next_opportunity_activity_at,
    )


async def test_obsolete_orphans_are_deleted_and_group_rows_never_touched(
    app_database: Database, worker_database: Database, stored: dict[str, str], ada: Actor
) -> None:
    """Closed or moved into a company: the orphan row is deleted (CAS). Deleted
    opportunity: its row went with it (MISSING). A GROUP row passed to the
    orphan processor is never read, written or deleted."""
    org = uuid.UUID(stored["org"])
    acme, orphan, deal0 = _ids(stored, "Acme", "orphan", "deal0")
    moving = uuid.UUID(await _post(ada, "/api/v1/opportunities", {"name": "Moving"}))
    doomed = uuid.UUID(await _post(ada, "/api/v1/opportunities", {"name": "Doomed"}))
    async with _tenant(app_database, str(org)) as session:
        await store.ensure_pending_orphans(session, org, [moving, doomed])
        await session.commit()
    assert (
        await refresh.process_orphan_batch(worker_database, org, [moving, doomed])
    ).outcomes == {
        moving: Outcome.WRITTEN,
        doomed: Outcome.WRITTEN,
    }
    response = await ada.patch(f"/api/v1/opportunities/{orphan}", json={"status": "lost"})
    assert response.status_code == 200
    response = await ada.patch(f"/api/v1/opportunities/{moving}", json={"company_id": str(acme)})
    assert response.status_code == 200
    assert (await ada.delete(f"/api/v1/opportunities/{doomed}")).status_code == 204
    group_before = await _row(app_database, org, O, deal0)

    result = await refresh.process_orphan_batch(
        worker_database, org, [orphan, moving, doomed, deal0]
    )

    assert result.outcomes == {
        orphan: Outcome.DELETED,
        moving: Outcome.DELETED,
        doomed: Outcome.MISSING,
        deal0: Outcome.MISSING,
    }
    assert await _row(app_database, org, O, orphan) is None
    assert await _row(app_database, org, O, moving) is None
    assert await _row(app_database, org, O, deal0) == group_before  # untouched


async def test_an_orphan_moved_into_a_regrouped_company_is_left_to_its_company(
    app_database: Database, worker_database: Database, stored: dict[str, str], ada: Actor
) -> None:
    """Once the company's write took the row into its group, the orphan
    processor no longer sees an orphan row and never deletes it."""
    org = uuid.UUID(stored["org"])
    acme, orphan = _ids(stored, "Acme", "orphan")
    response = await ada.patch(f"/api/v1/opportunities/{orphan}", json={"company_id": str(acme)})
    assert response.status_code == 200
    await _mark(app_database, org, companies=[acme])
    company = await refresh.process_company_batch(worker_database, org, [acme])
    assert company.outcomes == {acme: Outcome.WRITTEN}
    grouped = await _row(app_database, org, O, orphan)
    assert grouped is not None and grouped["company_id"] == acme
    result = await refresh.process_orphan_batch(worker_database, org, [orphan])
    assert result.outcomes == {orphan: Outcome.MISSING}
    assert await _row(app_database, org, O, orphan) == grouped


async def test_a_newer_orphan_mark_rejects_the_stale_result(
    app_database: Database,
    worker_database: Database,
    stored: dict[str, str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    org = uuid.UUID(stored["org"])
    [orphan] = _ids(stored, "orphan")
    await _mark(app_database, org, orphans=[orphan])
    before = await _row(app_database, org, O, orphan)
    assert before is not None
    original = rules.evaluate_opportunity
    marked: list[Any] = []

    def evaluate(opportunity: Any, **kwargs: Any) -> Any:
        if not marked:
            marked.append(
                asyncio.get_running_loop().create_task(_mark(app_database, org, orphans=[orphan]))
            )
        return original(opportunity, **kwargs)

    real_lock = refresh.store.lock_and_read_orphan_revisions

    async def lock_after_the_mark(*args: Any, **kwargs: Any) -> Any:
        await asyncio.wait_for(marked[0], timeout=WAIT_TIMEOUT)  # committed without waiting
        return await real_lock(*args, **kwargs)

    monkeypatch.setattr(refresh.rules, "evaluate_opportunity", evaluate)
    monkeypatch.setattr(refresh.store, "lock_and_read_orphan_revisions", lock_after_the_mark)
    result = await refresh.process_orphan_batch(worker_database, org, [orphan])
    assert result.outcomes == {orphan: Outcome.SUPERSEDED}
    after = await _row(app_database, org, O, orphan)
    assert after is not None and after["dirty"]
    assert after["dirty_revision"] == before["dirty_revision"] + 1
    assert after["evaluated_at"] == before["evaluated_at"]


async def test_an_orphan_failure_is_backed_off_and_then_retried(
    app_database: Database,
    worker_database: Database,
    stored: dict[str, str],
    ada: Actor,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    org = uuid.UUID(stored["org"])
    [orphan] = _ids(stored, "orphan")
    other = uuid.UUID(await _post(ada, "/api/v1/opportunities", {"name": "Other orphan"}))
    async with _tenant(app_database, str(org)) as session:
        await store.ensure_pending_orphans(session, org, [other])
        await session.commit()
    await _mark(app_database, org, orphans=[orphan])
    before = await _row(app_database, org, O, orphan)
    assert before is not None
    now = datetime.now(UTC)
    original = rules.evaluate_opportunity

    def evaluate(opportunity: Any, **kwargs: Any) -> Any:
        if opportunity.id == orphan:
            raise RuntimeError("boom")
        return original(opportunity, **kwargs)

    monkeypatch.setattr(refresh.rules, "evaluate_opportunity", evaluate)
    result = await refresh.process_orphan_batch(
        worker_database, org, [orphan, other], clock=lambda: now
    )
    assert result.outcomes == {orphan: Outcome.FAILED, other: Outcome.WRITTEN}
    assert result.backed_off == {orphan} and not result.fallback
    row = await _row(app_database, org, O, orphan)
    assert row is not None
    assert (row["failed_attempts"], row["retry_after"], row["last_error_code"]) == (
        1,
        now + timedelta(seconds=60),
        "evaluation_error",
    )
    assert (row["dirty_revision"], row["computed_revision"]) == (
        before["dirty_revision"],
        before["computed_revision"],
    )
    monkeypatch.undo()
    retry = await refresh.process_orphan_batch(
        worker_database, org, [orphan], clock=lambda: now + timedelta(seconds=61)
    )
    assert retry.outcomes == {orphan: Outcome.WRITTEN}
    row = await _row(app_database, org, O, orphan)
    assert row is not None and row["failed_attempts"] == 0 and not row["dirty"]


async def test_orphan_batches_never_reach_another_organization(
    app_database: Database,
    worker_database: Database,
    stored: dict[str, str],
    register: Callable[..., Any],
) -> None:
    org = uuid.UUID(stored["org"])
    [orphan] = _ids(stored, "orphan")
    bob: Actor = await register("bob")
    bob_org = uuid.UUID(bob.organization_id or "")
    bob_orphan = uuid.UUID(await _post(bob, "/api/v1/opportunities", {"name": "Bob deal"}))
    async with _tenant(app_database, str(bob_org)) as session:
        await store.ensure_pending_orphans(session, bob_org, [bob_orphan])
        await session.commit()
    await _mark(app_database, org, orphans=[orphan])
    before = (
        await _row(app_database, org, O, orphan),
        await _row(app_database, bob_org, O, bob_orphan),
    )
    assert (await refresh.process_orphan_batch(worker_database, org, [bob_orphan])).outcomes == {
        bob_orphan: Outcome.MISSING
    }
    assert (await refresh.process_orphan_batch(worker_database, bob_org, [orphan])).outcomes == {
        orphan: Outcome.MISSING
    }
    after = (
        await _row(app_database, org, O, orphan),
        await _row(app_database, bob_org, O, bob_orphan),
    )
    assert after == before
