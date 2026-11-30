"""Priority worker loop (Sprint 4E-3b.2c, Phase 2b-2c), real PostgreSQL.

The loop runs as ``revnex_worker`` (``worker_database``); setup and assertions
use ``revnex_app``. Covers the real deadlock-safety check, whole cycles
(missing rows, dirty rows, fan-out), generation-safe fan-out completion,
fan-out failure back-off and retry scheduling, busy fan-out, rotation past a
permanently busy company, per-organization batches, and the integration
into ``IntegrationWorker.run``.
"""

import asyncio
import os
import uuid
from collections.abc import AsyncIterator, Callable
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from redis.asyncio import Redis
from sqlalchemy import Table, select, text

from app.db.session import Database
from app.modules.integrations.queue import STREAM
from app.modules.integrations.runtime import build_runtime
from app.modules.integrations.worker import IntegrationWorker
from app.modules.intelligence import loop as loop_module
from app.modules.intelligence import refresh, store
from app.modules.intelligence.loop import PriorityLoop, PrioritySafetyError
from app.modules.intelligence.refresh import FanoutStatus
from tests.conftest import make_settings
from tests.integration.conftest import Actor
from tests.integration.test_intelligence_store import (
    WAIT_TIMEOUT,
    C,
    O,
    _forget,
    _persist_all,
    _post,
    _seed,
    _tenant,
)

F = store._F
USD_COMPANIES = ("Acme", "Globex", "Zed")  # the seed's open USD opportunities belong to these


@pytest.fixture
async def ada(register: Callable[..., Any]) -> Actor:
    actor: Actor = await register("ada")
    assert actor.organization_id
    return actor


@pytest.fixture
async def stored(ada: Actor, app_database: Database) -> dict[str, str]:
    """Every seeded company and the orphan computed and current."""
    ids = await _seed(ada)
    org = uuid.UUID(ada.organization_id or "")
    async with _tenant(app_database, str(org)) as session:
        await _persist_all(session, org, datetime.now(UTC))
        await session.commit()
    return ids | {"org": str(org)}


def _loop(database: Database, **overrides: Any) -> PriorityLoop:
    return PriorityLoop(database, make_settings(**overrides))


def _ids(stored: dict[str, str], *names: str) -> list[uuid.UUID]:
    return [uuid.UUID(stored[name]) for name in names]


async def _row(
    app_database: Database, org: uuid.UUID, table: Table, entity_id: uuid.UUID
) -> dict[str, Any] | None:
    key = table.c.company_id if table is C else table.c.opportunity_id
    async with _tenant(app_database, str(org)) as session:
        row = (await session.execute(select(table).where(key == entity_id))).mappings().first()
        return dict(row) if row is not None else None


async def _fanout_row(app_database: Database, org: uuid.UUID, currency: str) -> dict[str, Any]:
    async with _tenant(app_database, str(org)) as session:
        row = (await session.execute(select(F).where(F.c.currency == currency))).mappings().one()
        return dict(row)


async def _request(app_database: Database, org: uuid.UUID, currency: str) -> int:
    async with _tenant(app_database, str(org)) as session:
        generation = await store.request_fanout(session, org, currency)
        await session.commit()
        return generation


async def _mark(app_database: Database, org: uuid.UUID, companies: list[uuid.UUID]) -> None:
    async with _tenant(app_database, str(org)) as session:
        await store.mark_companies_dirty(session, org, companies)
        await session.commit()


# --- deadlock safety on the real server -------------------------------------------------------


async def test_the_deadlock_safety_check_reads_the_real_server(worker_database: Database) -> None:
    async with worker_database.engine.connect() as connection:
        effective = await connection.scalar(
            text("SELECT setting::numeric FROM pg_settings WHERE name = 'deadlock_timeout'")
        )
    effective_ms = float(effective)
    safety = await _loop(worker_database).verify()  # the default 500 ms, as revnex_worker
    assert safety.deadlock_timeout_ms == effective_ms and "session" in safety.sources
    assert safety.lock_timeout_ms == 500 < effective_ms
    with pytest.raises(PrioritySafetyError, match="strictly below"):  # equal: refused
        await _loop(worker_database, priority_lock_timeout_ms=int(effective_ms)).verify()
    with pytest.raises(PrioritySafetyError, match="strictly below"):
        await _loop(worker_database, priority_lock_timeout_ms=int(effective_ms) + 1).verify()


async def test_an_unsafe_setting_skips_the_whole_cycle(
    app_database: Database, worker_database: Database, stored: dict[str, str]
) -> None:
    org = uuid.UUID(stored["org"])
    [acme] = _ids(stored, "Acme")
    await _mark(app_database, org, [acme])
    loop = _loop(worker_database, priority_lock_timeout_ms=5000)
    report = await loop.run_cycle()
    assert report.skipped == "deadlock_safety" and report.counts == {}
    row = await _row(app_database, org, C, acme)
    assert row is not None and row["dirty"]  # nothing processed


# --- whole cycles -------------------------------------------------------------------------------


async def test_one_cycle_creates_missing_rows_and_makes_everything_current(
    app_database: Database, worker_database: Database, stored: dict[str, str], ada: Actor
) -> None:
    org = uuid.UUID(stored["org"])
    [acme] = _ids(stored, "Acme")
    rowless = uuid.UUID(await _post(ada, "/api/v1/companies", {"name": "Rowless"}))
    orphan = uuid.UUID(await _post(ada, "/api/v1/opportunities", {"name": "Rowless orphan"}))
    # Data from before invalidation existed (Sprint 4E-3b.3) has no row.
    await _forget(app_database, org, companies=[rowless], opportunities=[orphan])
    await _mark(app_database, org, [acme])

    report = await _loop(worker_database).run_cycle()

    assert report.skipped is None and not report.budget_exhausted
    assert report.counts["pending_created"] == 2
    assert report.counts["company_written"] == 2  # Acme (dirty) + Rowless (pending)
    assert report.counts["orphan_written"] == 1
    now = datetime.now(UTC)
    async with _tenant(app_database, str(org)) as session:
        states = dict(
            (await session.execute(select(C.c.company_id, store.company_freshness_sql(now)))).all()
        )
        orphan_dirty = await session.scalar(select(O.c.dirty).where(O.c.opportunity_id == orphan))
    assert set(states.values()) == {"current"} and rowless in states
    assert orphan_dirty is False
    second = await _loop(worker_database).run_cycle()  # nothing left to do
    assert not any(k.endswith("_written") for k in second.counts)


async def test_a_fanout_marks_exactly_the_affected_companies_and_completes(
    app_database: Database, worker_database: Database, stored: dict[str, str]
) -> None:
    org = uuid.UUID(stored["org"])
    usd = _ids(stored, *USD_COMPANIES)
    others = [uuid.UUID(stored[n]) for n in ("Straße", "İzmir", "😀 Smile")]
    before = {
        c: (await _row(app_database, org, C, c) or {})["dirty_revision"] for c in usd + others
    }
    generation = await _request(app_database, org, "USD")

    report = await _loop(worker_database).run_cycle()

    assert report.counts["fanout_completed"] == 1
    assert report.counts["company_written"] == len(usd)  # recomputed in the same cycle
    request = await _fanout_row(app_database, org, "USD")
    assert request["processed_generation"] == request["generation"] == generation
    assert request["failed_attempts"] == 0
    for company_id in usd:
        row = await _row(app_database, org, C, company_id)
        assert row is not None and not row["dirty"]
        assert row["dirty_revision"] == before[company_id] + 1  # marked once, then computed
    for company_id in others:  # no USD opportunity: untouched
        row = await _row(app_database, org, C, company_id)
        assert row is not None and row["dirty_revision"] == before[company_id]


async def test_a_newer_generation_during_expansion_is_not_lost(
    app_database: Database,
    worker_database: Database,
    stored: dict[str, str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    org = uuid.UUID(stored["org"])
    await _request(app_database, org, "USD")
    request_id = (await _fanout_row(app_database, org, "USD"))["id"]
    real_mark = refresh.store.mark_companies_dirty
    requested: list[int] = []

    async def mark(*args: Any, **kwargs: Any) -> Any:
        if not requested:  # a newer request commits while the expansion runs
            requested.append(await _request(app_database, org, "USD"))
        return await real_mark(*args, **kwargs)

    monkeypatch.setattr(refresh.store, "mark_companies_dirty", mark)
    first = await refresh.process_fanout(worker_database, org, request_id)
    assert first.status is FanoutStatus.NEWER_PENDING and first.generation == 1
    row = await _fanout_row(app_database, org, "USD")
    assert (row["processed_generation"], row["generation"]) == (1, 2)  # still pending
    second = await refresh.process_fanout(worker_database, org, request_id)
    assert second.status is FanoutStatus.COMPLETED and second.generation == 2
    row = await _fanout_row(app_database, org, "USD")
    assert row["processed_generation"] == row["generation"] == 2


async def test_a_failed_fanout_is_backed_off_rescheduled_and_then_completed(
    app_database: Database,
    worker_database: Database,
    stored: dict[str, str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    org = uuid.UUID(stored["org"])
    await _request(app_database, org, "USD")
    request_id = (await _fanout_row(app_database, org, "USD"))["id"]
    now = datetime.now(UTC)
    real_mark = refresh.store.mark_companies_dirty

    async def broken(session: Any, *args: Any, **kwargs: Any) -> Any:
        await session.execute(text("SELECT 1 / 0"))  # a real database error
        return await real_mark(session, *args, **kwargs)

    monkeypatch.setattr(refresh.store, "mark_companies_dirty", broken)
    result = await refresh.process_fanout(worker_database, org, request_id, clock=lambda: now)
    assert result.status is FanoutStatus.FAILED and result.error == "database_error"
    assert result.backed_off
    row = await _fanout_row(app_database, org, "USD")
    assert (row["failed_attempts"], row["retry_after"]) == (1, now + timedelta(seconds=60))
    assert row["processed_generation"] == 0 and row["generation"] == 1  # never changed
    loop = _loop(worker_database)
    assert (org, request_id) not in await loop.discover("fanout", now=now, after=None)
    retry_at = now + timedelta(seconds=60)
    assert (org, request_id) in await loop.discover("fanout", now=retry_at, after=None)
    monkeypatch.undo()
    done = await refresh.process_fanout(worker_database, org, request_id, clock=lambda: retry_at)
    assert done.status is FanoutStatus.COMPLETED
    row = await _fanout_row(app_database, org, "USD")
    assert (row["failed_attempts"], row["retry_after"]) == (0, None)


async def test_a_contended_fanout_is_busy_without_back_off(
    app_database: Database, worker_database: Database, stored: dict[str, str]
) -> None:
    org = uuid.UUID(stored["org"])
    [acme] = _ids(stored, "Acme")
    await _request(app_database, org, "USD")
    request_id = (await _fanout_row(app_database, org, "USD"))["id"]
    async with _tenant(app_database, str(org)) as holder:
        await store.mark_companies_dirty(holder, org, [acme])  # holds Acme's row
        result = await asyncio.wait_for(
            refresh.process_fanout(worker_database, org, request_id, lock_timeout_ms=200),
            timeout=WAIT_TIMEOUT,
        )
        await holder.rollback()
    assert result.status is FanoutStatus.BUSY and result.error == "lock_timeout"
    row = await _fanout_row(app_database, org, "USD")
    assert (row["failed_attempts"], row["retry_after"], row["processed_generation"]) == (0, None, 0)


async def test_a_fanout_of_another_organization_does_nothing(
    worker_database: Database,
    stored: dict[str, str],
    register: Callable[..., Any],
    app_database: Database,
) -> None:
    org = uuid.UUID(stored["org"])
    await _request(app_database, org, "USD")
    request_id = (await _fanout_row(app_database, org, "USD"))["id"]
    bob: Actor = await register("bob")
    bob_org = uuid.UUID(bob.organization_id or "")
    result = await refresh.process_fanout(worker_database, bob_org, request_id)
    assert result.status is FanoutStatus.NOTHING  # RLS: Bob cannot see Ada's request
    assert (await _fanout_row(app_database, org, "USD"))["processed_generation"] == 0


# --- rotation, organizations, worker integration ------------------------------------------------


async def test_rotation_reaches_every_company_past_a_permanently_busy_one(
    app_database: Database, worker_database: Database, stored: dict[str, str]
) -> None:
    """One batch per cycle. The first company in discovery order is held by a
    lock-taking writer for the whole test (always busy): without the rotating
    cursor every cycle would stop at it; with it, every other company is
    processed within one cycle each."""
    org = uuid.UUID(stored["org"])
    names = ["Acme", "Globex", "Zed", "Straße", "İzmir"]
    companies = sorted(_ids(stored, *names), key=str)
    await _mark(app_database, org, companies)
    blocked, rest = companies[0], companies[1:]
    loop = _loop(worker_database, priority_batch_size=1)
    loop._last_missing_scan = 1e18  # no missing scan in this test
    async with _tenant(app_database, str(org)) as holder:
        await store.lock_companies(holder, org, [blocked])
        for _ in range(len(companies)):
            await loop.run_cycle(max_batches=1)
        await holder.rollback()
    for company_id in rest:
        row = await _row(app_database, org, C, company_id)
        assert row is not None and not row["dirty"], company_id
    blocked_row = await _row(app_database, org, C, blocked)
    assert blocked_row is not None and blocked_row["dirty"] and blocked_row["failed_attempts"] == 0


async def test_every_batch_belongs_to_one_organization(
    app_database: Database,
    worker_database: Database,
    database: Database,
    stored: dict[str, str],
    register: Callable[..., Any],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    org = uuid.UUID(stored["org"])
    bob: Actor = await register("bob")
    bob_org = uuid.UUID(bob.organization_id or "")
    bob_companies = [
        uuid.UUID(await _post(bob, "/api/v1/companies", {"name": f"Bob {i}"})) for i in range(3)
    ]
    await _mark(app_database, org, _ids(stored, "Acme", "Globex"))
    async with _tenant(app_database, str(bob_org)) as session:
        await store.mark_companies_dirty(session, bob_org, bob_companies)
        await session.commit()
    calls: list[tuple[uuid.UUID, list[uuid.UUID]]] = []
    real = refresh.process_company_batch

    async def record(db: Database, organization_id: uuid.UUID, ids: Any, **kwargs: Any) -> Any:
        calls.append((organization_id, list(ids)))
        return await real(db, organization_id, ids, **kwargs)

    monkeypatch.setattr(loop_module.refresh, "process_company_batch", record)
    await _loop(worker_database, priority_batch_size=2).run_cycle()
    assert {o for o, _ in calls} == {org, bob_org}
    async with database.engine.connect() as owner:  # the owner sees every tenant
        for organization_id, ids in calls:
            owners = set(
                await owner.scalars(
                    text("SELECT organization_id FROM companies WHERE id = ANY(:ids)"),
                    {"ids": ids},
                )
            )
            assert owners == {organization_id}  # never a mixed batch
            assert len(ids) <= 2


@pytest.fixture
async def redis_client() -> AsyncIterator[Redis]:
    """As in test_integrations: the test Redis (DB 15), work stream cleaned."""
    url = os.environ.get("REVNEX_TEST_REDIS_URL")
    if not url:
        pytest.skip("REVNEX_TEST_REDIS_URL is not set")  # CI fails on any skip
    client = Redis.from_url(url, decode_responses=True)
    await client.delete(STREAM)
    for key in await client.keys("revnex:integrations:lock:*"):
        await client.delete(key)
    try:
        yield client
    finally:
        await client.delete(STREAM)
        await client.aclose()


@pytest.fixture
async def worker_runtime(redis_client: Redis) -> AsyncIterator[Any]:
    built, http = build_runtime(make_settings(), redis_client)
    assert built.queue is not None
    await built.queue.ensure_group()
    try:
        yield built
    finally:
        await http.aclose()


async def test_the_integration_worker_runs_and_stops_the_priority_task(
    app_database: Database,
    worker_database: Database,
    stored: dict[str, str],
    worker_runtime: Any,
) -> None:
    org = uuid.UUID(stored["org"])
    [acme] = _ids(stored, "Acme")
    await _mark(app_database, org, [acme])
    priority = _loop(worker_database, priority_poll_seconds=1)
    worker = IntegrationWorker(
        worker_database,
        worker_runtime,
        worker_id="priority-test",
        concurrency=1,
        priority=priority,
    )
    stop = asyncio.Event()
    task = asyncio.create_task(worker.run(stop, shutdown_grace_seconds=10))
    try:
        deadline = asyncio.get_running_loop().time() + WAIT_TIMEOUT
        while True:  # the priority task processes the dirty company on its own
            row = await _row(app_database, org, C, acme)
            if row is not None and not row["dirty"]:
                break
            assert asyncio.get_running_loop().time() < deadline, "priority task did not run"
            await asyncio.sleep(0.2)
        assert "priority" in {t.get_name() for t in asyncio.all_tasks()}
    finally:
        stop.set()
        await asyncio.wait_for(task, timeout=WAIT_TIMEOUT)  # stops within the grace period
    assert "priority" not in {t.get_name() for t in asyncio.all_tasks() if not t.done()}
