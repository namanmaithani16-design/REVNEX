"""Worker store primitives (Sprint 4E-3b.2c, Phase 2b-2a), real PostgreSQL.

Runs as ``revnex_app`` under Row-Level Security (and ``revnex_worker`` for the
discovery cross-checks). Covers: try-locks, revision captures under row
locks, the group lock set, pending rows, failure back-off (B1-B9), the due
condition versus the discovery function (S8b), the orphan delete, fan-out
back-off and the corrected ``write_company_result`` lock order (Q5).
Concurrency is synchronized on a specific backend pid, never on sleeps.
"""

import asyncio
import uuid
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from sqlalchemy import Table, select, text
from sqlalchemy.exc import DBAPIError

from app.db.session import Database
from app.modules.intelligence import store
from app.modules.intelligence.rules import MODEL_VERSION
from tests.integration.conftest import Actor
from tests.integration.test_intelligence_store import (
    WAIT_TIMEOUT,
    C,
    O,
    _background,
    _forget,
    _load_result,
    _persist_all,
    _pid_slot,
    _post,
    _report_pid,
    _seed,
    _tenant,
    _wait_until_waiting,
)

US = timedelta(microseconds=1)
F = store._F
_DISCOVER = text(
    "SELECT organization_id, entity_id FROM public.revnex_priority_due_work("
    ":kind, :model, :now, CAST(NULL AS uuid), CAST(NULL AS uuid), 1000)"
)


@pytest.fixture
async def ada(register: Callable[..., Any]) -> Actor:
    actor: Actor = await register("ada")
    assert actor.organization_id
    return actor


@pytest.fixture
async def stored(ada: Actor, app_database: Database) -> dict[str, str]:
    """As in test_intelligence_store: Acme (deal0, deal1), Globex (deal2), Zed
    (deal3) and the Unicode companies computed and current, one computed
    orphan, and one PENDING company."""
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


async def _locked_elsewhere(
    app_database: Database, org: uuid.UUID, table: Table, entity_id: uuid.UUID
) -> bool:
    """Probe from a THIRD session with NOWAIT: is the row locked by someone else?"""
    key = table.c.company_id if table is C else table.c.opportunity_id
    async with _tenant(app_database, str(org)) as probe:
        try:
            await probe.execute(
                select(table.c.id).where(key == entity_id).with_for_update(nowait=True)
            )
        except DBAPIError as exc:
            assert "could not obtain lock" in str(exc.orig)
            return True
        finally:
            await probe.rollback()
        return False


async def _due(worker_database: Database, kind: str, now: datetime, model: str) -> set[uuid.UUID]:
    async with worker_database.engine.connect() as connection:
        rows = await connection.execute(_DISCOVER, {"kind": kind, "model": model, "now": now})
        return {row[1] for row in rows}


# --- try_lock_companies ----------------------------------------------------------------------


async def test_try_lock_companies_skips_held_companies_without_waiting(
    app_database: Database, stored: dict[str, str]
) -> None:
    org = uuid.UUID(stored["org"])
    acme, globex = _ids(stored, "Acme", "Globex")
    async with _tenant(app_database, str(org)) as holder:
        await store.lock_companies(holder, org, [acme])  # a lock-taking writer's blocking lock
        async with _tenant(app_database, str(org)) as worker:
            locked = await asyncio.wait_for(
                store.try_lock_companies(worker, org, [globex, acme]), timeout=5
            )
            assert locked == [globex]  # acme skipped, never waited for
            assert await store.try_lock_companies(worker, org, [globex]) == [globex]  # re-entrant
            async with _tenant(app_database, str(org)) as third:  # the worker's lock excludes too
                assert await store.try_lock_companies(third, org, [acme, globex]) == []
                await third.rollback()
            await worker.rollback()
        await holder.rollback()
    async with _tenant(app_database, str(org)) as again:  # released when the transactions ended
        assert await store.try_lock_companies(again, org, [globex, acme]) == sorted(
            [acme, globex], key=str
        )
        await again.rollback()


async def test_a_try_lock_blocks_lock_taking_writers_until_the_transaction_ends(
    app_database: Database, stored: dict[str, str]
) -> None:
    org = uuid.UUID(stored["org"])
    [acme] = _ids(stored, "Acme")
    slot = _pid_slot()

    async def lock_taking_writer() -> dict[uuid.UUID, int]:
        async with _tenant(app_database, str(org)) as session:
            await _report_pid(session, slot)
            captured = await store.capture_company_revisions(session, org, [acme], mark=False)
            await session.rollback()
            return captured

    async with _background() as tasks, _tenant(app_database, str(org)) as worker:
        assert await store.try_lock_companies(worker, org, [acme]) == [acme]
        writer = asyncio.create_task(lock_taking_writer())
        tasks.append(writer)
        await _wait_until_waiting(app_database, slot, writer)  # blocked on the SAME key
        assert not writer.done()
        await worker.commit()
        assert acme in await asyncio.wait_for(writer, timeout=WAIT_TIMEOUT)


# --- lock_and_read_*_revisions ---------------------------------------------------------------


async def test_lock_and_read_company_revisions_returns_committed_values_in_ascending_order(
    app_database: Database, stored: dict[str, str]
) -> None:
    """The holder MARKS the lower company (uncommitted). A reader asking for
    [higher, lower] waits on the lower row BEFORE locking the higher one (a
    NOWAIT probe on the higher row succeeds), then returns the holder's
    COMMITTED revision."""
    org = uuid.UUID(stored["org"])
    low, high = sorted(_ids(stored, "Acme", "Globex"), key=str)
    async with _tenant(app_database, str(org)) as session:
        start = await store.read_company_revisions(session, org, [low, high])
        assert (
            await store.lock_and_read_company_revisions(session, org, [high, uuid.uuid4(), low])
            == start
        )  # a company without a row is absent
        assert await _locked_elsewhere(app_database, org, C, low)  # held until the end
        await session.rollback()
    assert not await _locked_elsewhere(app_database, org, C, low)

    marked, release, slot = asyncio.Event(), asyncio.Event(), _pid_slot()

    async def holder() -> None:
        async with _tenant(app_database, str(org)) as session:
            await store.mark_companies_dirty(session, org, [low])
            marked.set()
            await release.wait()
            await session.commit()

    async def reader() -> dict[uuid.UUID, int]:
        async with _tenant(app_database, str(org)) as session:
            await _report_pid(session, slot)
            revisions = await store.lock_and_read_company_revisions(session, org, [high, low])
            await session.rollback()
            return revisions

    async with _background() as tasks:
        tasks.append(asyncio.create_task(holder()))
        await asyncio.wait_for(marked.wait(), timeout=WAIT_TIMEOUT)
        tasks.append(asyncio.create_task(reader()))
        await _wait_until_waiting(app_database, slot, tasks[1])
        assert not await _locked_elsewhere(app_database, org, C, high)  # ascending: high untouched
        release.set()
        _, revisions = await asyncio.wait_for(asyncio.gather(*tasks), timeout=WAIT_TIMEOUT)
    assert revisions == {low: start[low] + 1, high: start[high]}  # the committed mark


async def test_lock_and_read_orphan_revisions_rechecks_rows_that_joined_a_group(
    app_database: Database, stored: dict[str, str]
) -> None:
    """Only orphan rows are returned; a row that becomes a GROUP row while
    the reader waits for it is re-checked and left out."""
    org = uuid.UUID(stored["org"])
    globex, orphan, deal0, deal2 = _ids(stored, "Globex", "orphan", "deal0", "deal2")
    async with _tenant(app_database, str(org)) as session:
        # deal2 (Globex's) becomes an orphan row, as after a move away from Globex.
        await store.mark_orphans_dirty(session, org, [deal2])
        await session.commit()
        revisions = await store.read_orphan_revisions(session, org, [orphan, deal2, deal0])
        assert set(revisions) == {orphan, deal2}  # deal0 is a group row
        assert (
            await store.lock_and_read_orphan_revisions(session, org, [deal0, deal2, orphan])
            == revisions
        )
        await session.rollback()

    written, release, slot = asyncio.Event(), asyncio.Event(), _pid_slot()

    async def regroup() -> None:  # Globex's write takes deal2 back into its group
        async with _tenant(app_database, str(org)) as session:
            seen = await store.capture_company_revisions(session, org, [globex], mark=True)
            row, group = await _load_result(session, org, str(globex), datetime.now(UTC))
            assert deal2 in {o.opportunity_id for o in group}
            assert await store.write_company_result(
                session, org, row, seen_revision=seen[globex], opportunities=group
            )
            written.set()
            await release.wait()
            await session.commit()

    async def reader() -> dict[uuid.UUID, int]:
        async with _tenant(app_database, str(org)) as session:
            await _report_pid(session, slot)
            result = await store.lock_and_read_orphan_revisions(session, org, [deal2, orphan])
            await session.rollback()
            return result

    async with _background() as tasks:
        tasks.append(asyncio.create_task(regroup()))
        await asyncio.wait_for(written.wait(), timeout=WAIT_TIMEOUT)
        tasks.append(asyncio.create_task(reader()))
        await _wait_until_waiting(app_database, slot, tasks[1])
        release.set()
        _, result = await asyncio.wait_for(asyncio.gather(*tasks), timeout=WAIT_TIMEOUT)
    assert result == {orphan: revisions[orphan]}  # deal2 is a group row again


# --- lock_group_rows and the corrected write_company_result lock order (Q5) ---------------------


async def test_lock_group_rows_locks_the_union_in_ascending_order(
    app_database: Database, stored: dict[str, str]
) -> None:
    org = uuid.UUID(stored["org"])
    acme, deal0, deal1, deal2, deal3 = _ids(stored, "Acme", "deal0", "deal1", "deal2", "deal3")
    union = sorted([deal0, deal1, deal2], key=str)
    async with _tenant(app_database, str(org)) as session:
        locked = await store.lock_group_rows(
            session, org, opportunity_ids=[deal2], company_ids=[acme]
        )
        assert locked == union  # Acme's rows plus the listed group, ascending
        assert all([await _locked_elsewhere(app_database, org, O, o) for o in union])
        assert not await _locked_elsewhere(app_database, org, O, deal3)  # Zed's row: untouched
        await session.rollback()

    lowest, highest = union[0], union[-1]
    holding, release, slot = asyncio.Event(), asyncio.Event(), _pid_slot()

    async def holder() -> None:
        async with _tenant(app_database, str(org)) as session:
            await session.execute(
                select(O.c.id).where(O.c.opportunity_id == lowest).with_for_update()
            )
            holding.set()
            await release.wait()
            await session.rollback()

    async def batch() -> list[uuid.UUID]:
        async with _tenant(app_database, str(org)) as session:
            await _report_pid(session, slot)
            result = await store.lock_group_rows(
                session, org, opportunity_ids=[deal2], company_ids=[acme]
            )
            await session.rollback()
            return result

    async with _background() as tasks:
        tasks.append(asyncio.create_task(holder()))
        await asyncio.wait_for(holding.wait(), timeout=WAIT_TIMEOUT)
        tasks.append(asyncio.create_task(batch()))
        await _wait_until_waiting(app_database, slot, tasks[1])  # waits on the LOWEST row ...
        assert not await _locked_elsewhere(app_database, org, O, highest)  # ... holding none above
        release.set()
        _, result = await asyncio.wait_for(asyncio.gather(*tasks), timeout=WAIT_TIMEOUT)
    assert result == union


async def test_write_company_result_locks_leaving_rows_in_the_same_ascending_sequence(
    app_database: Database, stored: dict[str, str]
) -> None:
    """Q5 regression. Acme keeps only its HIGHER opportunity, so the LOWER one
    is a leaving row its replacement deletes. While another transaction holds
    the lower row, the write must wait on it WITHOUT holding the higher row
    (before the fix it locked the kept row first and the leaving row only at
    the DELETE - descending order, a deadlock risk with ascending lockers)."""
    org = uuid.UUID(stored["org"])
    acme, deal0, deal1 = _ids(stored, "Acme", "deal0", "deal1")
    low, high = sorted([deal0, deal1], key=str)
    holding, release, slot = asyncio.Event(), asyncio.Event(), _pid_slot()

    async def holder() -> None:
        async with _tenant(app_database, str(org)) as session:
            await session.execute(select(O.c.id).where(O.c.opportunity_id == low).with_for_update())
            holding.set()
            await release.wait()
            await session.rollback()

    async def writer() -> bool:
        async with _tenant(app_database, str(org)) as session:
            seen = await store.capture_company_revisions(session, org, [acme], mark=True)
            row, group = await _load_result(session, org, str(acme), datetime.now(UTC))
            kept = [o for o in group if o.opportunity_id == high]
            await _report_pid(session, slot)
            written = await store.write_company_result(
                session, org, row, seen_revision=seen[acme], opportunities=kept
            )
            await session.commit()
            return written

    async with _background() as tasks:
        tasks.append(asyncio.create_task(holder()))
        await asyncio.wait_for(holding.wait(), timeout=WAIT_TIMEOUT)
        tasks.append(asyncio.create_task(writer()))
        await _wait_until_waiting(app_database, slot, tasks[1])
        assert not await _locked_elsewhere(app_database, org, O, high)  # nothing above low held
        release.set()
        _, written = await asyncio.wait_for(asyncio.gather(*tasks), timeout=WAIT_TIMEOUT)
    assert written
    assert await _row(app_database, org, O, low) is None  # the leaving row went
    kept_row = await _row(app_database, org, O, high)
    assert kept_row is not None and kept_row["company_id"] == acme


# --- ensure_pending_* (B1) --------------------------------------------------------------------


async def test_ensure_pending_companies_creates_only_missing_rows(
    app_database: Database, stored: dict[str, str], ada: Actor, register: Callable[..., Any]
) -> None:
    org = uuid.UUID(stored["org"])
    [acme] = _ids(stored, "Acme")
    new = uuid.UUID(await _post(ada, "/api/v1/companies", {"name": "Newcomer"}))
    bob: Actor = await register("bob")
    foreign = uuid.UUID(await _post(bob, "/api/v1/companies", {"name": "Bob Co"}))
    await _forget(app_database, org, companies=[new])  # created before invalidation existed
    acme_before = await _row(app_database, org, C, acme)
    async with _tenant(app_database, str(org)) as session:
        created = await store.ensure_pending_companies(
            session, org, [foreign, uuid.uuid4(), acme, new]
        )
        assert created == [new]  # deleted / foreign / existing rows are skipped
        await session.commit()  # its own short transaction
    pending = await _row(app_database, org, C, new)  # committed: visible elsewhere
    assert pending is not None
    assert pending["evaluated_at"] is None and pending["valid_until"] is None
    assert (pending["dirty_revision"], pending["computed_revision"]) == (1, 0)
    assert pending["model_version"] == MODEL_VERSION and pending["failed_attempts"] == 0
    assert await _row(app_database, org, C, acme) == acme_before  # untouched
    async with _tenant(app_database, str(org)) as session:
        assert await store.ensure_pending_companies(session, org, [new, acme]) == []  # idempotent
        await session.commit()
    assert await _row(app_database, org, C, new) == pending


async def test_ensure_pending_orphans_creates_only_open_orphans(
    app_database: Database, stored: dict[str, str], ada: Actor
) -> None:
    org = uuid.UUID(stored["org"])
    acme, orphan = _ids(stored, "Acme", "orphan")
    open_orphan = uuid.UUID(await _post(ada, "/api/v1/opportunities", {"name": "New orphan"}))
    closed = uuid.UUID(
        await _post(ada, "/api/v1/opportunities", {"name": "Lost one", "status": "lost"})
    )
    grouped = uuid.UUID(
        await _post(ada, "/api/v1/opportunities", {"name": "Acme deal", "company_id": str(acme)})
    )
    await _forget(app_database, org, opportunities=[open_orphan])
    orphan_before = await _row(app_database, org, O, orphan)
    async with _tenant(app_database, str(org)) as session:
        created = await store.ensure_pending_orphans(
            session, org, [closed, grouped, orphan, uuid.uuid4(), open_orphan]
        )
        assert created == [open_orphan]
        await session.commit()
    row = await _row(app_database, org, O, open_orphan)
    assert row is not None and row["company_id"] is None and row["evaluated_at"] is None
    assert (row["dirty_revision"], row["computed_revision"]) == (1, 0)
    assert await _row(app_database, org, O, closed) is None
    assert await _row(app_database, org, O, grouped) is None
    assert await _row(app_database, org, O, orphan) == orphan_before


async def test_ensure_pending_creates_several_rows_in_one_call(
    app_database: Database, stored: dict[str, str], ada: Actor
) -> None:
    """Regression (found in Phase 2b-2b): with INSERT ... SELECT, the model's
    Python id default was rendered as ONE bound value shared by every row, so
    creating two or more rows in one call violated the primary key."""
    org = uuid.UUID(stored["org"])
    companies = [
        uuid.UUID(await _post(ada, "/api/v1/companies", {"name": f"Batch {i}"})) for i in range(3)
    ]
    orphans = [
        uuid.UUID(await _post(ada, "/api/v1/opportunities", {"name": f"Batch deal {i}"}))
        for i in range(3)
    ]
    await _forget(app_database, org, companies=companies, opportunities=orphans)
    async with _tenant(app_database, str(org)) as session:
        assert await store.ensure_pending_companies(session, org, companies) == sorted(
            companies, key=str
        )
        assert await store.ensure_pending_orphans(session, org, orphans) == sorted(orphans, key=str)
        await session.commit()
    ids = {
        (await _row(app_database, org, table, entity_id) or {})["id"]
        for table, group in ((C, companies), (O, orphans))
        for entity_id in group
    }
    assert len(ids) == 6  # every row has its own primary key


# --- record_failure (B2-B8) -------------------------------------------------------------------


async def _revisions(
    app_database: Database, org: uuid.UUID, table: Table, entity_id: uuid.UUID
) -> tuple[int, int]:
    row = await _row(app_database, org, table, entity_id)
    assert row is not None
    return row["dirty_revision"], row["computed_revision"]


async def test_failed_attempt_rolls_back_then_backs_off_with_the_pre_attempt_revision(
    app_database: Database, stored: dict[str, str]
) -> None:
    """B2/B3/B6: the attempt captures the last committed revision R FIRST,
    writes, then fails: everything it did rolls back. record_failure(R) in its
    own transaction backs off; the revisions stay exactly as committed."""
    org = uuid.UUID(stored["org"])
    [acme] = _ids(stored, "Acme")
    async with _tenant(app_database, str(org)) as session:  # make Acme due (dirty), committed
        await store.mark_companies_dirty(session, org, [acme])
        await session.commit()
    committed = await _revisions(app_database, org, C, acme)
    now = datetime.now(UTC)
    with pytest.raises(RuntimeError, match="evaluation failed"):
        async with _tenant(app_database, str(org)) as attempt:
            observed = (await store.capture_company_revisions(attempt, org, [acme], mark=False))[
                acme
            ]
            assert observed == committed[0]  # the last committed revision, explicitly captured
            row, group = await _load_result(attempt, org, str(acme), now)
            assert await store.write_company_result(
                attempt, org, row, seen_revision=observed, opportunities=group
            )
            raise RuntimeError("evaluation failed")  # the session rolls the attempt back
    assert await _revisions(app_database, org, C, acme) == committed  # nothing survived
    async with _tenant(app_database, str(org)) as session:
        assert await store.record_failure(
            session,
            org,
            entity="company",
            entity_id=acme,
            observed_revision=observed,
            error_code="evaluation_error",
            now=now,
        )
        await session.commit()
    row_after = await _row(app_database, org, C, acme)
    assert row_after is not None
    assert row_after["failed_attempts"] == 1
    assert row_after["retry_after"] == now + timedelta(seconds=60)
    assert row_after["last_error_code"] == "evaluation_error"
    assert (row_after["dirty_revision"], row_after["computed_revision"]) == committed  # B6


async def test_a_newer_mark_prevents_a_stale_back_off(
    app_database: Database, stored: dict[str, str]
) -> None:
    """B4: a mark-only writer commits after the failed attempt captured R:
    record_failure(R) changes nothing, so the newer revision is due at once."""
    org = uuid.UUID(stored["org"])
    [acme] = _ids(stored, "Acme")
    async with _tenant(app_database, str(org)) as session:
        observed = (await store.read_company_revisions(session, org, [acme]))[acme]
        await session.rollback()
    async with _tenant(app_database, str(org)) as writer:  # a concurrent mark-only writer
        await writer.execute(
            text("UPDATE companies SET name = 'Acme 2' WHERE id = :c"), {"c": acme}
        )
        await store.mark_companies_dirty(writer, org, [acme])
        await writer.commit()
    before = await _row(app_database, org, C, acme)
    async with _tenant(app_database, str(org)) as session:
        assert not await store.record_failure(
            session,
            org,
            entity="company",
            entity_id=acme,
            observed_revision=observed,
            error_code="evaluation_error",
            now=datetime.now(UTC),
        )
        await session.commit()
    after = await _row(app_database, org, C, acme)
    assert after == before and after is not None
    assert after["failed_attempts"] == 0 and after["retry_after"] is None
    assert after["dirty_revision"] == observed + 1


async def test_a_row_that_is_not_due_gets_no_back_off_and_each_due_reason_does(
    app_database: Database, stored: dict[str, str]
) -> None:
    """B5: Acme is current at the same revision: False. B5a: each due reason
    on its own (dirty, pending, expired, another model) makes it True."""
    org = uuid.UUID(stored["org"])
    acme, pending = _ids(stored, "Acme", "pending")
    acme_row = await _row(app_database, org, C, acme)
    assert acme_row is not None and not acme_row["dirty"]
    revision, valid_until = acme_row["dirty_revision"], acme_row["valid_until"]
    before_expiry = valid_until - timedelta(minutes=1)

    async def attempt(
        entity_id: uuid.UUID, observed: int, now: datetime, *, model: str = MODEL_VERSION
    ) -> bool:
        async with _tenant(app_database, str(org)) as session:
            result = await store.record_failure(
                session,
                org,
                entity="company",
                entity_id=entity_id,
                observed_revision=observed,
                error_code="database_error",
                now=now,
                model_version=model,
            )
            await session.rollback()  # every case starts from the same state
            return result

    assert not await attempt(acme, revision, before_expiry)  # current
    assert await attempt(acme, revision, valid_until)  # expired (valid_until <= now)
    assert not await attempt(acme, revision, valid_until - US)  # one microsecond before
    assert await attempt(acme, revision, before_expiry, model="priority-v0")  # other model
    pending_revision = (await _revisions(app_database, org, C, pending))[0]
    assert await attempt(pending, pending_revision, before_expiry)  # pending
    async with _tenant(app_database, str(org)) as session:
        marked = (await store.mark_companies_dirty(session, org, [acme]))[acme]
        await session.commit()
    assert await attempt(acme, marked, before_expiry)  # dirty
    assert not await attempt(acme, revision, before_expiry)  # the old revision: never


async def test_back_off_progression_caps_at_one_hour_and_success_resets_it(
    app_database: Database, stored: dict[str, str]
) -> None:
    """B7: 60, 120, ... 1920, 3600, 3600 s - computed in SQL, equal to
    failure_backoff; a successful write clears the back-off."""
    org = uuid.UUID(stored["org"])
    [pending] = _ids(stored, "pending")
    observed = (await _revisions(app_database, org, C, pending))[0]
    now = datetime.now(UTC)
    for attempt in range(8):
        async with _tenant(app_database, str(org)) as session:
            assert await store.record_failure(
                session,
                org,
                entity="company",
                entity_id=pending,
                observed_revision=observed,
                error_code="database_error",
                now=now,
            )
            await session.commit()
        row = await _row(app_database, org, C, pending)
        assert row is not None and row["failed_attempts"] == attempt + 1
        assert row["retry_after"] - now == store.failure_backoff(attempt)
    assert row["retry_after"] - now == timedelta(hours=1)
    assert (row["dirty_revision"], row["computed_revision"]) == (observed, 0)  # B6
    async with _tenant(app_database, str(org)) as session:  # success resets the back-off
        seen = (await store.capture_company_revisions(session, org, [pending], mark=False))[pending]
        result, group = await _load_result(session, org, str(pending), datetime.now(UTC))
        assert await store.write_company_result(
            session, org, result, seen_revision=seen, opportunities=group
        )
        await session.commit()
    row = await _row(app_database, org, C, pending)
    assert row is not None
    assert (row["failed_attempts"], row["retry_after"], row["last_error_code"]) == (0, None, None)


async def test_record_failure_without_a_row_inserts_a_pending_row_carrying_the_failure(
    app_database: Database, stored: dict[str, str], ada: Actor
) -> None:
    """B8: observed_revision None = no row when the attempt began."""
    org = uuid.UUID(stored["org"])
    [acme] = _ids(stored, "Acme")
    company = uuid.UUID(await _post(ada, "/api/v1/companies", {"name": "Rowless"}))
    orphan = uuid.UUID(await _post(ada, "/api/v1/opportunities", {"name": "Rowless orphan"}))
    grouped = uuid.UUID(
        await _post(ada, "/api/v1/opportunities", {"name": "Grouped", "company_id": str(acme)})
    )
    await _forget(app_database, org, companies=[company], opportunities=[orphan])
    now = datetime.now(UTC)

    async def record(entity: Any, entity_id: uuid.UUID) -> bool:
        async with _tenant(app_database, str(org)) as session:
            result = await store.record_failure(
                session,
                org,
                entity=entity,
                entity_id=entity_id,
                observed_revision=None,
                error_code="evaluation_error",
                now=now,
            )
            await session.commit()
            return result

    assert await record("company", company)
    assert await record("orphan", orphan)
    for table, entity_id in ((C, company), (O, orphan)):
        row = await _row(app_database, org, table, entity_id)
        assert row is not None and row["evaluated_at"] is None
        assert (row["dirty_revision"], row["computed_revision"]) == (1, 0)
        assert (row["failed_attempts"], row["last_error_code"]) == (1, "evaluation_error")
        assert row["retry_after"] == now + timedelta(seconds=60)
    assert not await record("company", company)  # a row exists by now: left alone
    assert not await record("company", uuid.uuid4())  # no such company
    assert not await record("orphan", grouped)  # has a company: written with it, not here
    assert await _row(app_database, org, O, grouped) is None


async def test_record_failure_for_an_orphan_never_touches_a_group_row(
    app_database: Database, stored: dict[str, str]
) -> None:
    org = uuid.UUID(stored["org"])
    deal0, orphan = _ids(stored, "deal0", "orphan")
    group_row = await _row(app_database, org, O, deal0)
    assert group_row is not None
    far = group_row["valid_until"] + timedelta(days=1)  # would be due if it were an orphan
    async with _tenant(app_database, str(org)) as session:
        assert not await store.record_failure(
            session,
            org,
            entity="orphan",
            entity_id=deal0,
            observed_revision=group_row["dirty_revision"],
            error_code="database_error",
            now=far,
        )
        assert await store.record_failure(  # the real orphan, expired at ``far``
            session,
            org,
            entity="orphan",
            entity_id=orphan,
            observed_revision=(await _revisions(app_database, org, O, orphan))[0],
            error_code="database_error",
            now=far,
        )
        await session.commit()
    assert await _row(app_database, org, O, deal0) == group_row


# --- the due condition equals the discovery function's (S8b), retry_after (B9) ----------------


async def test_record_failure_and_discovery_agree_on_every_state(
    app_database: Database, worker_database: Database, stored: dict[str, str], ada: Actor
) -> None:
    """S8b: for each state, "returned by company_due / orphan_due" (retry_after
    unset) equals "record_failure succeeds with the row's revision"."""
    org = uuid.UUID(stored["org"])
    acme, pending, orphan = _ids(stored, "Acme", "pending", "orphan")
    new_orphan = uuid.UUID(await _post(ada, "/api/v1/opportunities", {"name": "Pending orphan"}))
    await _forget(app_database, org, opportunities=[new_orphan])
    async with _tenant(app_database, str(org)) as session:
        assert await store.ensure_pending_orphans(session, org, [new_orphan]) == [new_orphan]
        await session.commit()

    async def agree(
        kind: str, entity: Any, table: Table, entity_id: uuid.UUID, now: datetime, model: str
    ) -> bool:
        due = entity_id in await _due(worker_database, kind, now, model)
        async with _tenant(app_database, str(org)) as session:
            recorded = await store.record_failure(
                session,
                org,
                entity=entity,
                entity_id=entity_id,
                observed_revision=(await _revisions(app_database, org, table, entity_id))[0],
                error_code="database_error",
                now=now,
                model_version=model,
            )
            await session.rollback()
        assert due == recorded, (kind, entity_id, now, model)
        return due

    for kind, entity, table, current, pending_id in (
        ("company_due", "company", C, acme, pending),
        ("orphan_due", "orphan", O, orphan, new_orphan),
    ):
        row = await _row(app_database, org, table, current)
        assert row is not None
        valid_until = row["valid_until"]
        early = valid_until - timedelta(minutes=5)
        assert not await agree(kind, entity, table, current, early, MODEL_VERSION)  # current
        assert await agree(kind, entity, table, current, valid_until, MODEL_VERSION)  # expired
        assert not await agree(kind, entity, table, current, valid_until - US, MODEL_VERSION)
        assert await agree(kind, entity, table, current, early, "priority-v0")  # outdated model
        assert await agree(kind, entity, table, pending_id, early, MODEL_VERSION)  # pending
        async with _tenant(app_database, str(org)) as session:  # dirty (committed)
            if table is C:
                await store.mark_companies_dirty(session, org, [current])
            else:
                await store.mark_orphans_dirty(session, org, [current])
            await session.commit()
        assert await agree(kind, entity, table, current, early, MODEL_VERSION)  # dirty


async def test_discovery_skips_backed_off_rows_until_retry_after(
    app_database: Database, worker_database: Database, stored: dict[str, str]
) -> None:
    """B9: after record_failure the row is not returned before retry_after,
    and is returned again from retry_after on (still dirty, never lost)."""
    org = uuid.UUID(stored["org"])
    [pending] = _ids(stored, "pending")
    now = datetime.now(UTC)
    assert pending in await _due(worker_database, "company_due", now, MODEL_VERSION)
    async with _tenant(app_database, str(org)) as session:
        assert await store.record_failure(
            session,
            org,
            entity="company",
            entity_id=pending,
            observed_revision=(await _revisions(app_database, org, C, pending))[0],
            error_code="evaluation_error",
            now=now,
        )
        await session.commit()
    retry_at = now + timedelta(seconds=60)
    assert pending not in await _due(worker_database, "company_due", now, MODEL_VERSION)
    assert pending not in await _due(worker_database, "company_due", retry_at - US, MODEL_VERSION)
    assert pending in await _due(worker_database, "company_due", retry_at, MODEL_VERSION)


# --- delete_orphan_result ---------------------------------------------------------------------


async def test_delete_orphan_result_is_compare_and_swap_and_never_deletes_a_group_row(
    app_database: Database, stored: dict[str, str]
) -> None:
    org = uuid.UUID(stored["org"])
    orphan, deal0 = _ids(stored, "orphan", "deal0")
    revision = (await _revisions(app_database, org, O, orphan))[0]
    group_revision = (await _revisions(app_database, org, O, deal0))[0]
    async with _tenant(app_database, str(org)) as session:
        assert not await store.delete_orphan_result(
            session, org, orphan, seen_revision=revision + 1
        )
        assert not await store.delete_orphan_result(
            session, org, deal0, seen_revision=group_revision
        )
        await session.commit()
    assert await _row(app_database, org, O, orphan) is not None
    assert await _row(app_database, org, O, deal0) is not None
    async with _tenant(app_database, str(org)) as session:
        assert await store.delete_orphan_result(session, org, orphan, seen_revision=revision)
        await session.commit()
    assert await _row(app_database, org, O, orphan) is None


# --- record_fanout_failure --------------------------------------------------------------------


async def _fanout(app_database: Database, org: uuid.UUID, currency: str) -> dict[str, Any]:
    async with _tenant(app_database, str(org)) as session:
        row = (await session.execute(select(F).where(F.c.currency == currency))).mappings().one()
        return dict(row)


async def test_record_fanout_failure_backs_off_only_the_newest_pending_generation(
    app_database: Database, ada: Actor
) -> None:
    org = uuid.UUID(ada.organization_id or "")
    now = datetime.now(UTC)

    async def fail(generation: int) -> bool:
        async with _tenant(app_database, str(org)) as session:
            result = await store.record_fanout_failure(session, org, "USD", generation, now=now)
            await session.commit()
            return result

    async with _tenant(app_database, str(org)) as session:
        assert await store.request_fanout(session, org, "USD") == 1
        await session.commit()
    assert await fail(1)
    row = await _fanout(app_database, org, "USD")
    assert (row["failed_attempts"], row["retry_after"]) == (1, now + store.failure_backoff(0))
    assert (row["generation"], row["processed_generation"]) == (1, 0)  # never changed
    async with _tenant(app_database, str(org)) as session:  # a newer request arrives
        assert await store.request_fanout(session, org, "USD") == 2
        await session.commit()
    assert not await fail(1)  # the old generation: the newer one is not backed off
    assert await fail(2)
    row = await _fanout(app_database, org, "USD")
    assert (row["failed_attempts"], row["retry_after"]) == (2, now + store.failure_backoff(1))
    async with _tenant(app_database, str(org)) as session:
        assert await store.complete_fanout(session, org, "USD", 2)  # resets the back-off
        await session.commit()
    row = await _fanout(app_database, org, "USD")
    assert (row["failed_attempts"], row["retry_after"], row["processed_generation"]) == (
        0,
        None,
        2,
    )
    assert not await fail(2)  # completed: nothing to back off
    assert not await fail(3)  # never requested


# --- tenant isolation ---------------------------------------------------------------------------


async def test_primitives_never_reach_another_organization(
    app_database: Database, stored: dict[str, str], register: Callable[..., Any]
) -> None:
    """Under Row-Level Security every primitive called in Bob's tenant with
    Ada's ids (even with Ada's organization id passed explicitly) finds
    nothing and changes nothing."""
    org = uuid.UUID(stored["org"])
    acme, orphan, deal0 = _ids(stored, "Acme", "orphan", "deal0")
    bob: Actor = await register("bob")
    bob_org = uuid.UUID(bob.organization_id or "")
    before = (
        await _row(app_database, org, C, acme),
        await _row(app_database, org, O, orphan),
        await _row(app_database, org, O, deal0),
    )
    acme_revision = before[0]["dirty_revision"] if before[0] else 0
    orphan_revision = before[1]["dirty_revision"] if before[1] else 0
    far = datetime.now(UTC) + timedelta(days=2)
    for target in (org, bob_org):
        async with _tenant(app_database, str(bob_org)) as session:
            assert await store.lock_and_read_company_revisions(session, target, [acme]) == {}
            assert await store.lock_and_read_orphan_revisions(session, target, [orphan]) == {}
            assert await store.lock_group_rows(session, target, company_ids=[acme]) == []
            assert await store.ensure_pending_companies(session, target, [acme]) == []
            assert await store.ensure_pending_orphans(session, target, [orphan]) == []
            assert not await store.record_failure(
                session,
                target,
                entity="company",
                entity_id=acme,
                observed_revision=acme_revision,
                error_code="database_error",
                now=far,
            )
            assert not await store.delete_orphan_result(
                session, target, orphan, seen_revision=orphan_revision
            )
            await session.commit()
    after = (
        await _row(app_database, org, C, acme),
        await _row(app_database, org, O, orphan),
        await _row(app_database, org, O, deal0),
    )
    assert after == before
