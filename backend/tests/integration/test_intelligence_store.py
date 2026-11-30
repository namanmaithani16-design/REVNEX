"""Stored priorities (Sprint 4E-3b.1), real PostgreSQL as ``revnex_app``.

Persistence and read-back, the stored order versus the rules' order,
every CHECK constraint, compare-and-swap under concurrency, opportunity
groups and orphans, fan-out generations, SQL versus Python freshness, the
savepoint fallback and the cascades.
"""

import asyncio
import uuid
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from typing import Any

import pytest
from sqlalchemy import and_, event, select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.session import Database
from app.db.tenancy import set_current_organization
from app.modules.companies.models import Company
from app.modules.intelligence import rules, service, store
from app.modules.intelligence.models import CompanyPriorityRecord, OpportunityPriorityRecord
from app.modules.intelligence.store import Freshness, RowState
from app.modules.opportunities.models import Opportunity, OpportunityStatus
from tests.integration.conftest import Actor

HOUR = timedelta(hours=1)
C = CompanyPriorityRecord.__table__
O = OpportunityPriorityRecord.__table__  # noqa: E741
COMPANY_ORDER = (
    "tier_rank",
    "urgency_rank",
    "importance_rank",
    "confidence_rank",
    "engagement_rank",
    "score_missing",
    "neg_score",
    "latest_fact_missing",
    "latest_fact_key",
    "name_casefold",
    "company_id",
)
OPPORTUNITY_ORDER = (
    "tier_rank",
    "urgency_rank",
    "neg_days_overdue",
    "close_missing",
    "close_key",
    "prob_missing",
    "neg_probability",
    "importance_rank",
    "name_casefold",
    "opportunity_id",
)
UNICODE_NAMES = ("Straße", "STRASSE", "İzmir", "izmir", "Émile", "emile", "😀 Smile", "Zed")


async def _post(actor: Actor, url: str, body: dict[str, Any]) -> str:
    response = await actor.post(url, json=body)
    assert response.status_code == 201, response.text
    created: str = response.json()["id"]
    return created


def _in(days: int) -> str:
    return (date.today() + timedelta(days=days)).isoformat()


async def _seed(actor: Actor) -> dict[str, str]:
    """Companies with varied priorities, Unicode names, a group and an orphan."""
    ids: dict[str, str] = {}
    for name in ("Acme", "Globex", *UNICODE_NAMES):
        ids[name] = await _post(actor, "/api/v1/companies", {"name": name})
    for i, (company, close, probability) in enumerate(
        (("Acme", -3, "90"), ("Acme", 10, "10"), ("Globex", 40, None), ("Zed", None, "75"))
    ):
        body: dict[str, Any] = {
            "name": f"Deal {i}",
            "company_id": ids[company],
            "amount": str(100 * (i + 1)),
            "currency": "USD",
        }
        if close is not None:
            body["expected_close_date"] = _in(close)
        if probability is not None:
            body["probability"] = probability
        ids[f"deal{i}"] = await _post(actor, "/api/v1/opportunities", body)
    ids["orphan"] = await _post(
        actor, "/api/v1/opportunities", {"name": "Orphan", "expected_close_date": _in(5)}
    )
    await _post(
        actor,
        f"/api/v1/companies/{ids['Acme']}/signals",
        {"signal_type": "budget_confirmed", "reason": "Budget", "severity": "high"},
    )
    return ids


@asynccontextmanager
async def _tenant(database: Database, organization_id: str) -> AsyncIterator[AsyncSession]:
    async with database.session_factory() as session:
        await set_current_organization(session, uuid.UUID(organization_id))
        yield session


async def _forget(
    database: Database,
    organization_id: uuid.UUID,
    *,
    companies: list[uuid.UUID] = [],  # noqa: B006 - never mutated
    opportunities: list[uuid.UUID] = [],  # noqa: B006
) -> None:
    """Remove the priority rows the API's write paths created (Sprint
    4E-3b.3): simulates data from before invalidation existed, which has NO
    row (the worker's missing-row stage creates them)."""
    async with _tenant(database, str(organization_id)) as session:
        await session.execute(C.delete().where(C.c.company_id.in_(companies)))
        await session.execute(O.delete().where(O.c.opportunity_id.in_(opportunities)))
        await session.commit()


async def _persist_all(
    session: AsyncSession, organization_id: uuid.UUID, now: datetime
) -> tuple[list[rules.CompanyPriority], list[rules.OpportunityPriority]]:
    """Evaluate the whole organization with the shared loader and store it,
    following the caller contract: capture FIRST (``mark_dirty``: advisory
    locks, then company rows, then orphan rows), THEN load the facts, THEN
    write with the captured revisions."""
    company_ids = list(
        await session.scalars(select(Company.id).where(Company.organization_id == organization_id))
    )
    orphan_ids = list(
        await session.scalars(
            select(Opportunity.id).where(
                Opportunity.organization_id == organization_id,
                Opportunity.company_id.is_(None),
                Opportunity.status == OpportunityStatus.OPEN.value,
            )
        )
    )
    revisions, orphan_revisions = await store.mark_dirty(
        session, organization_id, company_ids=company_ids, orphan_ids=orphan_ids
    )
    facts = await service.load_intelligence_facts(session, organization_id, now)
    assert set(facts.contexts) == set(company_ids)  # the captured entities are the loaded ones
    assert {o.id for o in facts.orphan_opportunities} == set(orphan_ids)
    companies: list[rules.CompanyPriority] = []
    opportunities: list[rules.OpportunityPriority] = []
    for company_id, context in facts.contexts.items():
        company, opps = service.evaluate_company_context(context, now)
        companies.append(company)
        opportunities.extend(opps)
        assert await store.write_company_result(
            session,
            organization_id,
            store.project_company(
                company, owner_user_id=context.company.owner_user_id, valid_until=now + HOUR
            ),
            seen_revision=revisions[company_id],
            opportunities=[store.project_opportunity(o, valid_until=now + HOUR) for o in opps],
        )
    for orphan in facts.orphan_opportunities:
        result = rules.evaluate_opportunity(
            orphan,
            signals=facts.orphan_signals.get(orphan.id, ()),
            company_activity=None,
            engagement=None,
            thresholds=facts.thresholds,
            now=now,
        )
        assert result is not None
        opportunities.append(result)
        assert await store.write_orphan_result(
            session,
            organization_id,
            store.project_opportunity(result, valid_until=now + HOUR),
            seen_revision=orphan_revisions[orphan.id],
        )
    return companies, opportunities


@pytest.fixture
async def ada(register: Callable[..., Any]) -> Actor:
    actor: Actor = await register("ada")
    assert actor.organization_id
    return actor


# --- persistence and order ---------------------------------------------------------------------


async def test_rows_read_back_exactly_as_projected(ada: Actor, app_database: Database) -> None:
    ids = await _seed(ada)
    org = uuid.UUID(ada.organization_id or "")
    now = datetime.now(UTC)
    async with _tenant(app_database, str(org)) as session:
        companies, opportunities = await _persist_all(session, org, now)
        await session.commit()
    async with _tenant(app_database, str(org)) as session:
        for company in companies:
            expected = store.project_company(company, owner_user_id=None, valid_until=now + HOUR)
            row = (
                (await session.execute(select(C).where(C.c.company_id == company.company_id)))
                .mappings()
                .one()
            )
            assert {k: row[k] for k in expected.result_values()} == expected.result_values()
            assert row["computed_revision"] == row["dirty_revision"] and not row["dirty"]
        for opportunity in opportunities:
            oexpected = store.project_opportunity(opportunity, valid_until=now + HOUR)
            orow = (
                (
                    await session.execute(
                        select(O).where(O.c.opportunity_id == opportunity.opportunity_id)
                    )
                )
                .mappings()
                .one()
            )
            assert {k: orow[k] for k in oexpected.result_values()} == oexpected.result_values()
            assert orow["company_id"] == opportunity.company_id
    orphans = [o.opportunity_id for o in opportunities if o.company_id is None]
    assert [str(o) for o in orphans] == [ids["orphan"]]


async def test_stored_order_equals_the_rules_order(ada: Actor, app_database: Database) -> None:
    await _seed(ada)
    org = uuid.UUID(ada.organization_id or "")
    now = datetime.now(UTC)
    async with _tenant(app_database, str(org)) as session:
        companies, opportunities = await _persist_all(session, org, now)
        stored_companies = list(
            await session.scalars(
                select(C.c.company_id)
                .where(C.c.organization_id == org)
                .order_by(*(C.c[name] for name in COMPANY_ORDER))
            )
        )
        stored_opportunities = list(
            await session.scalars(
                select(O.c.opportunity_id)
                .where(O.c.organization_id == org)
                .order_by(*(O.c[name] for name in OPPORTUNITY_ORDER))
            )
        )
        # The SAME (uncommitted) transaction: every row is computed here.
        folded = list(
            await session.scalars(
                select(C.c.name_casefold)
                .where(C.c.organization_id == org)
                .order_by(C.c.name_casefold)
            )
        )
    assert {c.tier for c in companies} >= {"none"} and len({c.tier for c in companies}) >= 2
    assert stored_companies == [
        c.company_id for c in rules.rank_companies(companies, include_none=True)
    ]
    assert stored_opportunities == [
        o.opportunity_id for o in rules.rank_opportunities(opportunities, include_none=True)
    ]
    # The "C" collation orders the case-folded Unicode names exactly as Python does.
    assert len(folded) == len(companies) and None not in folded
    assert folded == sorted(folded)  # type: ignore[type-var]


# --- CHECK constraints -------------------------------------------------------------------------


@pytest.fixture
async def stored(ada: Actor, app_database: Database) -> dict[str, str]:
    """One computed company with a group opportunity, one orphan, one pending company."""
    ids = await _seed(ada)
    org = uuid.UUID(ada.organization_id or "")
    async with _tenant(app_database, str(org)) as session:
        await _persist_all(session, org, datetime.now(UTC))
        pending = await _post(ada, "/api/v1/companies", {"name": "Pending"})
        await store.mark_companies_dirty(session, org, [uuid.UUID(pending)])
        await session.commit()
    return ids | {"pending": pending, "org": str(org)}


CHECK_CASES = [
    # (table, row key, SET clause, violated constraint)
    ("company_priorities", "Acme", "tier = 'P9'", "tier_valid"),
    ("company_priorities", "Acme", "tier = 'zz'", "tier_valid"),  # unknown: array_position() = NULL
    ("company_priorities", "Acme", "tier_rank = tier_rank + 1", "tier_valid"),
    ("company_priorities", "Acme", "urgency = 'asap'", "urgency_valid"),
    ("company_priorities", "Acme", "importance_rank = importance_rank + 1", "importance_valid"),
    ("company_priorities", "Acme", "confidence = 'sure'", "confidence_valid"),
    ("company_priorities", "Acme", "engagement_rank = engagement_rank + 1", "engagement_valid"),
    ("company_priorities", "Acme", "neg_score = neg_score - 1", "score_consistent"),
    (
        "company_priorities",
        "Acme",
        "engagement_score = 101, score_missing = false, neg_score = -101",
        "score_consistent",
    ),
    (
        "company_priorities",
        "Acme",
        "latest_fact_missing = NOT latest_fact_missing",
        "latest_fact_consistent",
    ),
    ("company_priorities", "Acme", "valid_until = evaluated_at", "validity_window"),
    (
        "company_priorities",
        "Acme",
        "valid_until = evaluated_at + interval '24 hours 1 microsecond'",
        "validity_window",
    ),
    ("company_priorities", "Acme", "computed_revision = dirty_revision + 1", "revisions"),
    ("company_priorities", "Acme", "summary = '[]'::jsonb", "summary_object"),
    ("company_priorities", "Acme", "model_version = '  '", "model_version_set"),
    ("company_priorities", "Acme", "retry_after = now()", "retry_state"),
    ("company_priorities", "Acme", "tier = NULL", "computed_state"),
    ("company_priorities", "pending", "tier = 'P1'", "computed_state"),
    ("company_priorities", "pending", "computed_revision = 1", "pending_revision"),
    ("opportunity_priorities", "deal0", "dirty_revision = dirty_revision + 1", "group_state"),
    ("opportunity_priorities", "deal0", "company_revision = NULL", "group_state"),
    ("opportunity_priorities", "orphan", "company_revision = 1", "group_state"),
    ("opportunity_priorities", "deal0", "close_key = close_key + 1", "close_consistent"),
    ("opportunity_priorities", "deal0", "neg_days_overdue = 1", "close_consistent"),
    (
        "opportunity_priorities",
        "deal0",
        "neg_probability = neg_probability - 1",
        "probability_consistent",
    ),
    ("opportunity_priorities", "deal0", "confidence = 'sure'", "confidence_valid"),
    ("opportunity_priorities", "deal0", "urgency_rank = urgency_rank + 1", "urgency_valid"),
]


@pytest.mark.parametrize(("table", "key", "assignment", "constraint"), CHECK_CASES)
async def test_check_constraints_reject_invalid_states(
    database: Database,
    stored: dict[str, str],
    table: str,
    key: str,
    assignment: str,
    constraint: str,
) -> None:
    column = "company_id" if table == "company_priorities" else "opportunity_id"
    async with database.engine.begin() as owner:  # the owner: CHECKs still apply
        with pytest.raises(IntegrityError, match=f"ck_{table}_{constraint}"):
            await owner.execute(
                text(f"UPDATE {table} SET {assignment} WHERE {column} = :id"), {"id": stored[key]}
            )


@pytest.mark.parametrize(
    ("statement", "constraint"),
    [
        (
            "INSERT INTO priority_fanout_requests (organization_id, currency) VALUES (:org, 'usd')",
            "currency_format",
        ),
        (
            "UPDATE priority_fanout_requests SET processed_generation = generation + 1",
            "generations",
        ),
        ("UPDATE priority_fanout_requests SET retry_after = now()", "retry_state"),
    ],
)
async def test_fanout_check_constraints(
    database: Database, app_database: Database, ada: Actor, statement: str, constraint: str
) -> None:
    org = ada.organization_id or ""
    async with _tenant(app_database, org) as session:
        await store.request_fanout(session, uuid.UUID(org), "USD")
        await session.commit()
    async with database.engine.begin() as owner:
        with pytest.raises(IntegrityError, match=f"ck_priority_fanout_requests_{constraint}"):
            await owner.execute(text(statement), {"org": org})


# --- compare-and-swap --------------------------------------------------------------------------


async def _company_row(session: AsyncSession, company_id: str) -> dict[str, Any]:
    return dict(
        (await session.execute(select(C).where(C.c.company_id == uuid.UUID(company_id))))
        .mappings()
        .one()
    )


async def _load_result(
    session: AsyncSession, org: uuid.UUID, company_id: str, now: datetime
) -> tuple[store.CompanyRow, list[store.OpportunityRow]]:
    """Step 2 of the caller contract only: load the facts and compute."""
    facts = await service.load_intelligence_facts(
        session, org, now, company_id=uuid.UUID(company_id)
    )
    company, opps = service.evaluate_company_context(facts.contexts[uuid.UUID(company_id)], now)
    return (
        store.project_company(company, owner_user_id=None, valid_until=now + HOUR),
        [store.project_opportunity(o, valid_until=now + HOUR) for o in opps],
    )


async def _acme_result(
    session: AsyncSession, org: uuid.UUID, company_id: str, now: datetime, *, mark: bool = False
) -> tuple[store.CompanyRow, list[store.OpportunityRow], int]:
    """The SAFE sequence: capture the revision (under the advisory lock) FIRST,
    then load the facts and compute. Returns the result and the captured revision."""
    captured = await store.capture_company_revisions(
        session, org, [uuid.UUID(company_id)], mark=mark
    )
    row, group = await _load_result(session, org, company_id, now)
    return row, group, captured[uuid.UUID(company_id)]


async def test_compare_and_swap(app_database: Database, stored: dict[str, str]) -> None:
    org, acme = uuid.UUID(stored["org"]), stored["Acme"]
    now = datetime.now(UTC)
    async with _tenant(app_database, str(org)) as session:
        before = await _company_row(session, acme)
        row, group, seen = await _acme_result(session, org, acme, now)
        # A mark between capturing the revision and writing: the write loses.
        marked = await store.mark_companies_dirty(session, org, [uuid.UUID(acme)])
        assert marked[uuid.UUID(acme)] == seen + 1
        assert not await store.write_company_result(
            session, org, row, seen_revision=seen, opportunities=group
        )
        lost = await _company_row(session, acme)
        assert lost["computed_revision"] == before["computed_revision"] and lost["dirty"]
        assert lost["evaluated_at"] == before["evaluated_at"]  # nothing written
        # With the current revision it wins.
        assert await store.write_company_result(
            session, org, row, seen_revision=seen + 1, opportunities=group
        )
        won = await _company_row(session, acme)
        assert won["computed_revision"] == won["dirty_revision"] == seen + 1 and not won["dirty"]
        # A mark AFTER the write leaves the row dirty again.
        await store.mark_companies_dirty(session, org, [uuid.UUID(acme)])
        assert (await _company_row(session, acme))["dirty"]
        await session.commit()


async def test_writers_validate_their_inputs(
    app_database: Database, stored: dict[str, str]
) -> None:
    org, acme = uuid.UUID(stored["org"]), stored["Acme"]
    now = datetime.now(UTC)
    async with _tenant(app_database, str(org)) as session:
        row, group, _ = await _acme_result(session, org, acme, now)
        with pytest.raises(ValueError, match="seen_revision"):
            await store.write_company_result(session, org, row, seen_revision=0, opportunities=[])
        stranger = replace(group[0], company_id=uuid.uuid4())
        with pytest.raises(ValueError, match="belong"):
            await store.write_company_result(
                session, org, row, seen_revision=1, opportunities=[stranger]
            )
        with pytest.raises(ValueError, match="orphan"):
            await store.write_orphan_result(session, org, group[0], seen_revision=1)
        with pytest.raises(ValueError, match="currency"):
            await store.request_fanout(session, org, "usd")


# --- M3: invalid input writes nothing ----------------------------------------------------------


async def _snapshot(session: AsyncSession, company_id: uuid.UUID) -> tuple[Any, ...]:
    company = (await session.execute(select(C).where(C.c.company_id == company_id))).one()
    group = (
        await session.execute(
            select(O).where(O.c.company_id == company_id).order_by(O.c.opportunity_id)
        )
    ).all()
    return tuple(company), tuple(tuple(r) for r in group)


async def test_invalid_input_leaves_company_and_group_untouched(
    app_database: Database, stored: dict[str, str]
) -> None:
    """Outside any savepoint: every invalid input is rejected BEFORE the first
    statement, so nothing changes and the session stays usable."""
    org, acme = uuid.UUID(stored["org"]), uuid.UUID(stored["Acme"])
    now = datetime.now(UTC)
    statements: list[str] = []

    def record(_c: Any, _cursor: Any, statement: str, *_: Any) -> None:
        statements.append(statement)

    async with _tenant(app_database, str(org)) as session:
        row, group, seen = await _acme_result(session, org, str(acme), now)
        assert len(group) == 2
        before = await _snapshot(session, acme)
        over_cap = group[0].evaluated_at + timedelta(hours=24, microseconds=1)
        invalid: list[tuple[store.CompanyRow, list[store.OpportunityRow], str]] = [
            (row, [replace(group[0], valid_until=over_cap), group[1]], "24 hours"),
            (row, [group[0], group[1], group[0]], "duplicate"),
            (replace(row, valid_until=row.evaluated_at), group, "valid_until"),
            (row, [replace(group[1], company_id=uuid.uuid4())], "belong"),
        ]
        engine = app_database.engine.sync_engine
        for bad_row, bad_group, message in invalid:
            event.listen(engine, "before_cursor_execute", record)
            try:
                with pytest.raises(ValueError, match=message):
                    await store.write_company_result(
                        session, org, bad_row, seen_revision=seen, opportunities=bad_group
                    )
            finally:
                event.remove(engine, "before_cursor_execute", record)
            assert statements == [], message  # not a single statement was sent
            assert await _snapshot(session, acme) == before, message
        # The session is still usable: the valid write succeeds afterwards.
        assert await store.write_company_result(
            session, org, row, seen_revision=seen, opportunities=group
        )
        await session.commit()


# --- M1: capture the revision first ------------------------------------------------------------


# --- deterministic synchronization for the concurrency tests -----------------------------------

WAIT_TIMEOUT = 20.0


@asynccontextmanager
async def _background() -> AsyncIterator[list[asyncio.Task[Any]]]:
    """Collects the concurrent tasks a test starts. If the block fails (an
    assertion, a timeout), every task is cancelled and awaited, so no
    transaction, lock or connection outlives the failed test."""
    tasks: list[asyncio.Task[Any]] = []
    try:
        yield tasks
    except BaseException:
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        raise


def _pid_slot() -> asyncio.Future[int]:
    return asyncio.get_running_loop().create_future()


async def _report_pid(session: AsyncSession, slot: asyncio.Future[int]) -> None:
    """The waiting transaction's backend pid, published BEFORE it may block.
    (The statement also begins the session's transaction on its connection.)"""
    pid = await session.scalar(text("SELECT pg_backend_pid()"))
    slot.set_result(int(pid))


async def _wait_until_waiting(
    app_database: Database, slot: asyncio.Future[int], task: asyncio.Task[Any]
) -> None:
    """Deterministic synchronization on ONE backend: take the pid ``task``'s
    transaction reported, then poll pg_locks until THAT backend has a lock
    request that is not granted. A waiting session of another test, or of
    the development database on the same server, can never satisfy it. Fails
    if the task finishes first or nothing waits within WAIT_TIMEOUT."""
    pid = await asyncio.wait_for(asyncio.shield(slot), timeout=WAIT_TIMEOUT)
    loop = asyncio.get_running_loop()
    deadline = loop.time() + WAIT_TIMEOUT
    while True:
        async with app_database.engine.connect() as connection:
            waiting = await connection.scalar(
                text("SELECT count(*) FROM pg_locks WHERE pid = :pid AND NOT granted"),
                {"pid": pid},
            )
        if waiting:
            return
        if task.done():
            pytest.fail("the concurrent transaction finished without ever waiting for a lock")
        if loop.time() > deadline:
            pytest.fail(f"backend {pid} did not wait for a lock within {WAIT_TIMEOUT} s")
        await asyncio.sleep(0.05)


async def _capture_and_commit(
    app_database: Database, org: uuid.UUID, company_id: uuid.UUID, slot: asyncio.Future[int]
) -> dict[uuid.UUID, int]:
    async with _tenant(app_database, str(org)) as session:
        await _report_pid(session, slot)
        captured = await store.capture_company_revisions(session, org, [company_id], mark=True)
        await session.commit()
        return captured


async def test_capture_holds_the_advisory_lock_until_the_transaction_ends(
    app_database: Database, stored: dict[str, str]
) -> None:
    org, acme = uuid.UUID(stored["org"]), uuid.UUID(stored["Acme"])
    for end in ("commit", "rollback"):
        async with _background() as tasks, _tenant(app_database, str(org)) as holder:
            await store.capture_company_revisions(holder, org, [acme], mark=False)
            slot = _pid_slot()
            waiting = asyncio.create_task(_capture_and_commit(app_database, org, acme, slot))
            tasks.append(waiting)
            await _wait_until_waiting(app_database, slot, waiting)  # blocked on the advisory lock
            assert not waiting.done(), end
            await (holder.commit() if end == "commit" else holder.rollback())
            captured = await asyncio.wait_for(waiting, timeout=WAIT_TIMEOUT)
            assert acme in captured, end


async def _mark_only_writer(app_database: Database, org: uuid.UUID, company_id: uuid.UUID) -> None:
    """A MARK-ONLY writer (like a CRM sync page): in its own transaction it
    changes a priority input (the company name) and marks the priority row
    dirty (rule 4) WITHOUT taking the advisory lock, then commits. It never
    waits for a lock holder; compare-and-swap is what protects against it."""
    async with _tenant(app_database, str(org)) as session:
        await session.execute(
            text("UPDATE companies SET name = 'Renamed Corp' WHERE id = :c"), {"c": company_id}
        )
        await store.mark_companies_dirty(session, org, [company_id])
        await session.commit()


async def test_safe_sequence_rejects_a_result_made_stale_by_a_mark_only_writer(
    app_database: Database, stored: dict[str, str]
) -> None:
    org, acme = uuid.UUID(stored["org"]), uuid.UUID(stored["Acme"])
    now = datetime.now(UTC)
    async with _tenant(app_database, str(org)) as worker:
        # 1. capture, 2. load + compute (the old name) ...
        row, group, seen = await _acme_result(worker, org, str(acme), now)
        assert row.name_casefold == "acme"
        # ... meanwhile a MARK-ONLY writer (no advisory lock) changes the input and commits.
        await _mark_only_writer(app_database, org, acme)
        # 3. write with the captured revision: rejected, nothing stored.
        assert not await store.write_company_result(
            worker, org, row, seen_revision=seen, opportunities=group
        )
        await worker.commit()
    async with _tenant(app_database, str(org)) as session:
        saved = await _company_row(session, str(acme))
        assert saved["dirty"] and saved["dirty_revision"] == seen + 1
        assert saved["computed_revision"] < saved["dirty_revision"]  # never current
        freshness = await session.scalar(
            select(store.company_freshness_sql(datetime.now(UTC))).where(C.c.company_id == acme)
        )
        assert freshness == Freshness.DIRTY.value
        # A recompute in the safe order then stores the new name as current.
        row, group, seen = await _acme_result(session, org, str(acme), datetime.now(UTC))
        assert row.name_casefold == "renamed corp"
        assert await store.write_company_result(
            session, org, row, seen_revision=seen, opportunities=group
        )
        await session.commit()


async def test_negative_control_reading_the_revision_after_the_facts_is_unsafe(
    app_database: Database, stored: dict[str, str]
) -> None:
    """Why the order matters: with the revision read AFTER loading the facts,
    the same concurrent change is missed and a STALE result is accepted as
    current. (This is the forbidden order; the store cannot detect it.)"""
    org, acme = uuid.UUID(stored["org"]), uuid.UUID(stored["Acme"])
    now = datetime.now(UTC)
    async with _tenant(app_database, str(org)) as worker:
        row, group = await _load_result(worker, org, str(acme), now)  # facts FIRST (wrong)
        await _mark_only_writer(app_database, org, acme)
        seen = (await store.read_company_revisions(worker, org, [acme]))[acme]  # revision LAST
        assert await store.write_company_result(  # accepted ...
            worker, org, row, seen_revision=seen, opportunities=group
        )
        await worker.commit()
    async with _tenant(app_database, str(org)) as session:
        saved = await _company_row(session, str(acme))
        name = await session.scalar(text("SELECT name FROM companies WHERE id = :c"), {"c": acme})
    assert not saved["dirty"]  # ... reported current ...
    assert saved["name_casefold"] == "acme" != name.casefold()  # ... but stale


@pytest.mark.parametrize("recompute", [False, True])
async def test_lock_taking_writer_waits_and_the_holders_write_succeeds(
    app_database: Database, stored: dict[str, str], recompute: bool
) -> None:
    """A LOCK-TAKING writer B (input change, flush, capture with mark=True)
    waits for holder A's advisory lock. A's write succeeds because B's change
    and mark are not committed; after A commits, B marks (revision + 1) and,
    if it recomputes, stores a current result that reflects its change."""
    org, acme = uuid.UUID(stored["org"]), uuid.UUID(stored["Acme"])
    now = datetime.now(UTC)
    slot = _pid_slot()

    async def lock_taking_writer() -> int:
        async with _tenant(app_database, str(org)) as session:
            await _report_pid(session, slot)
            await session.execute(
                text("UPDATE companies SET name = 'Renamed Corp' WHERE id = :c"), {"c": acme}
            )
            await session.flush()
            captured = await store.capture_company_revisions(session, org, [acme], mark=True)
            revision = captured[acme]  # reached only after A released the advisory lock
            if recompute:
                async with session.begin_nested():
                    row, group = await _load_result(session, org, str(acme), datetime.now(UTC))
                    assert row.name_casefold == "renamed corp"  # its own change
                    assert await store.write_company_result(
                        session, org, row, seen_revision=revision, opportunities=group
                    )
            await session.commit()
            return revision

    async with _background() as tasks:
        async with _tenant(app_database, str(org)) as holder:
            row, group, seen = await _acme_result(holder, org, str(acme), now)  # lock+capture+load
            assert row.name_casefold == "acme"
            writer = asyncio.create_task(lock_taking_writer())
            tasks.append(writer)
            await _wait_until_waiting(app_database, slot, writer)  # B blocked on A's lock
            assert not writer.done()
            assert await store.write_company_result(  # B's change and mark are uncommitted
                holder, org, row, seen_revision=seen, opportunities=group
            )
            await holder.commit()  # releases the advisory lock
        revision = await asyncio.wait_for(writer, timeout=WAIT_TIMEOUT)
    assert revision == seen + 1
    async with _tenant(app_database, str(org)) as session:
        saved = await _company_row(session, str(acme))
        freshness = await session.scalar(
            select(store.company_freshness_sql(datetime.now(UTC))).where(C.c.company_id == acme)
        )
    assert saved["dirty_revision"] == seen + 1
    if recompute:
        assert saved["computed_revision"] == seen + 1 and not saved["dirty"]
        assert saved["name_casefold"] == "renamed corp"
        assert freshness == Freshness.CURRENT.value
    else:
        assert saved["computed_revision"] == seen and saved["dirty"]  # A's result, now dirty
        assert saved["name_casefold"] == "acme"
        assert freshness == Freshness.DIRTY.value


# --- M2: global lock order ---------------------------------------------------------------------


async def test_mark_dirty_with_opposite_orders_neither_deadlocks_nor_loses_marks(
    app_database: Database, stored: dict[str, str]
) -> None:
    org = uuid.UUID(stored["org"])
    companies = [uuid.UUID(stored["Acme"]), uuid.UUID(stored["Globex"])]
    orphans = [uuid.UUID(stored["orphan"]), uuid.UUID(stored["deal2"])]

    async def revisions() -> tuple[dict[uuid.UUID, int], dict[uuid.UUID, int]]:
        async with _tenant(app_database, str(org)) as session:
            company = await store.read_company_revisions(session, org, companies)
            rows = await session.execute(
                select(O.c.opportunity_id, O.c.dirty_revision).where(
                    O.c.opportunity_id.in_(orphans)
                )
            )
            return company, {r[0]: r[1] for r in rows}

    start = await revisions()
    marked, release, slot = asyncio.Event(), asyncio.Event(), _pid_slot()

    async def first() -> None:
        async with _tenant(app_database, str(org)) as session:
            await store.mark_dirty(session, org, company_ids=companies, orphan_ids=orphans)
            marked.set()
            await release.wait()  # keep every lock while the other transaction waits
            await session.commit()

    async def second() -> None:
        async with _tenant(app_database, str(org)) as session:
            await _report_pid(session, slot)
            await store.mark_dirty(
                session,
                org,
                company_ids=list(reversed(companies)),
                orphan_ids=list(reversed(orphans)),
            )
            await session.commit()

    async with _background() as tasks:
        tasks.append(asyncio.create_task(first()))
        await asyncio.wait_for(marked.wait(), timeout=WAIT_TIMEOUT)
        tasks.append(asyncio.create_task(second()))
        await _wait_until_waiting(app_database, slot, tasks[1])  # really contended
        release.set()
        await asyncio.wait_for(asyncio.gather(*tasks), timeout=WAIT_TIMEOUT)
    end = await revisions()
    assert end[0] == {c: start[0][c] + 2 for c in companies}
    # dirty_revision >= computed_revision always, so each mark adds exactly one.
    assert end[1] == {o: start[1][o] + 2 for o in orphans}


async def _orphan_revisions(
    app_database: Database, org: uuid.UUID, ids: list[uuid.UUID]
) -> dict[uuid.UUID, int]:
    async with _tenant(app_database, str(org)) as session:
        rows = await session.execute(
            select(O.c.opportunity_id, O.c.dirty_revision).where(O.c.opportunity_id.in_(ids))
        )
        return {r[0]: r[1] for r in rows}


async def test_mark_orphans_dirty_locks_rows_in_ascending_order(
    app_database: Database, stored: dict[str, str]
) -> None:
    """No advisory lock involved: a holder locks only the LOWER id; a second
    transaction marks [higher, lower] (descending input). It blocks on the
    lower row BEFORE touching the higher one, so a third session can still
    lock the higher row with NOWAIT - which proves ascending lock order."""
    org = uuid.UUID(stored["org"])
    low, high = sorted((uuid.UUID(stored["orphan"]), uuid.UUID(stored["deal2"])), key=str)
    start = await _orphan_revisions(app_database, org, [low, high])
    marked, release, slot = asyncio.Event(), asyncio.Event(), _pid_slot()

    async def holder() -> None:
        async with _tenant(app_database, str(org)) as session:
            await store.mark_orphans_dirty(session, org, [low])
            marked.set()
            await release.wait()
            await session.commit()

    async def descending() -> None:
        async with _tenant(app_database, str(org)) as session:
            await _report_pid(session, slot)
            await store.mark_orphans_dirty(session, org, [high, low])
            await session.commit()

    async with _background() as tasks:
        tasks.append(asyncio.create_task(holder()))
        await asyncio.wait_for(marked.wait(), timeout=WAIT_TIMEOUT)
        tasks.append(asyncio.create_task(descending()))
        await _wait_until_waiting(app_database, slot, tasks[1])  # THIS backend blocked on LOW
        async with _tenant(app_database, str(org)) as probe:
            locked = await probe.scalar(  # raises if the second transaction held HIGH
                select(O.c.id).where(O.c.opportunity_id == high).with_for_update(nowait=True)
            )
            assert locked is not None
            await probe.rollback()
        release.set()
        await asyncio.wait_for(asyncio.gather(*tasks), timeout=WAIT_TIMEOUT)
    assert await _orphan_revisions(app_database, org, [low, high]) == {
        low: start[low] + 2,
        high: start[high] + 1,
    }


async def test_mark_orphans_dirty_with_opposite_orders_neither_deadlocks_nor_loses_marks(
    app_database: Database, stored: dict[str, str]
) -> None:
    org = uuid.UUID(stored["org"])
    ids = [uuid.UUID(stored["orphan"]), uuid.UUID(stored["deal2"])]
    start = await _orphan_revisions(app_database, org, ids)
    marked, release, slot = asyncio.Event(), asyncio.Event(), _pid_slot()

    async def first() -> None:
        async with _tenant(app_database, str(org)) as session:
            await store.mark_orphans_dirty(session, org, ids)
            marked.set()
            await release.wait()  # hold both row locks while the other one waits
            await session.commit()

    async def second() -> None:
        async with _tenant(app_database, str(org)) as session:
            await _report_pid(session, slot)
            await store.mark_orphans_dirty(session, org, list(reversed(ids)))
            await session.commit()

    async with _background() as tasks:
        tasks.append(asyncio.create_task(first()))
        await asyncio.wait_for(marked.wait(), timeout=WAIT_TIMEOUT)
        tasks.append(asyncio.create_task(second()))
        await _wait_until_waiting(app_database, slot, tasks[1])
        release.set()
        await asyncio.wait_for(asyncio.gather(*tasks), timeout=WAIT_TIMEOUT)
    assert await _orphan_revisions(app_database, org, ids) == {o: start[o] + 2 for o in ids}


async def test_concurrent_marks_are_all_counted_without_deadlocks(
    app_database: Database, stored: dict[str, str]
) -> None:
    org = uuid.UUID(stored["org"])
    a, b = uuid.UUID(stored["Acme"]), uuid.UUID(stored["Globex"])
    async with _tenant(app_database, str(org)) as session:
        start = await store.read_company_revisions(session, org, [a, b])

    marked, release, slot = asyncio.Event(), asyncio.Event(), _pid_slot()

    async def first() -> None:
        async with _tenant(app_database, str(org)) as session:
            await store.mark_companies_dirty(session, org, [a, b])
            marked.set()
            await release.wait()  # keep the row locks while the other one waits
            await session.commit()

    async def second() -> None:
        async with _tenant(app_database, str(org)) as session:
            await _report_pid(session, slot)
            await store.mark_companies_dirty(session, org, [b, a])
            await session.commit()

    # Opposite input orders, really contended: both lock in ascending id order, so no deadlock.
    async with _background() as tasks:
        tasks.append(asyncio.create_task(first()))
        await asyncio.wait_for(marked.wait(), timeout=WAIT_TIMEOUT)
        tasks.append(asyncio.create_task(second()))
        await _wait_until_waiting(app_database, slot, tasks[1])
        release.set()
        await asyncio.wait_for(asyncio.gather(*tasks), timeout=WAIT_TIMEOUT)
    async with _tenant(app_database, str(org)) as session:
        end = await store.read_company_revisions(session, org, [a, b])
    assert end == {a: start[a] + 2, b: start[b] + 2}


# --- groups and orphans ------------------------------------------------------------------------


async def test_group_replacement_orphans_and_reattachment(
    app_database: Database, stored: dict[str, str]
) -> None:
    org = uuid.UUID(stored["org"])
    acme, globex = uuid.UUID(stored["Acme"]), uuid.UUID(stored["Globex"])
    deal0, deal1 = uuid.UUID(stored["deal0"]), uuid.UUID(stored["deal1"])
    now = datetime.now(UTC)

    async def group_of(session: AsyncSession, company_id: uuid.UUID) -> set[uuid.UUID]:
        return set(
            await session.scalars(select(O.c.opportunity_id).where(O.c.company_id == company_id))
        )

    async with _tenant(app_database, str(org)) as session:
        # Both companies' advisory locks first (ascending), held for the whole
        # transaction, so the marks below cannot race with another writer.
        await store.capture_company_revisions(session, org, [acme, globex], mark=False)
        row, group = await _load_result(session, org, str(acme), now)
        assert {o.opportunity_id for o in group} == {deal0, deal1}
        assert await group_of(session, acme) == {deal0, deal1}
        # deal1 is re-attached to Globex first (Globex's write) ...
        g_row, g_group = await _load_result(session, org, str(globex), now)
        moved = replace(next(o for o in group if o.opportunity_id == deal1), company_id=globex)
        rev = await store.mark_companies_dirty(session, org, [globex])
        assert await store.write_company_result(
            session, org, g_row, seen_revision=rev[globex], opportunities=[*g_group, moved]
        )
        # ... then Acme is rewritten without it: Globex's row is untouched.
        rev = await store.mark_companies_dirty(session, org, [acme])
        kept = [o for o in group if o.opportunity_id == deal0]
        assert await store.write_company_result(
            session, org, row, seen_revision=rev[acme], opportunities=kept
        )
        assert await group_of(session, acme) == {deal0}
        assert deal1 in await group_of(session, globex)
        # Rewriting Acme with NO opportunities deletes its group rows.
        rev = await store.mark_companies_dirty(session, org, [acme])
        assert await store.write_company_result(
            session, org, row, seen_revision=rev[acme], opportunities=[]
        )
        assert await group_of(session, acme) == set()
        # A group row becoming an orphan keeps its last result, reported dirty.
        orphaned = await store.mark_orphans_dirty(session, org, [deal1])
        orphan = (
            (await session.execute(select(O).where(O.c.opportunity_id == deal1))).mappings().one()
        )
        assert orphan["company_id"] is None and orphan["company_revision"] is None
        assert orphan["dirty"] and orphan["evaluated_at"] is not None
        assert orphaned[deal1] == orphan["dirty_revision"]
        assert await store.write_orphan_result(
            session, org, replace(moved, company_id=None), seen_revision=orphaned[deal1]
        )
        settled = (
            (await session.execute(select(O).where(O.c.opportunity_id == deal1))).mappings().one()
        )
        assert not settled["dirty"]
        # And back into a group: both revisions settle on the same value.
        rev = await store.mark_companies_dirty(session, org, [globex])
        assert await store.write_company_result(
            session, org, g_row, seen_revision=rev[globex], opportunities=[*g_group, moved]
        )
        regrouped = (
            (await session.execute(select(O).where(O.c.opportunity_id == deal1))).mappings().one()
        )
        assert regrouped["company_id"] == globex and regrouped["company_revision"] == rev[globex]
        assert regrouped["dirty_revision"] == regrouped["computed_revision"]
        await session.commit()


# --- fan-out -----------------------------------------------------------------------------------


async def test_fanout_generations_coalesce_and_complete_by_cas(
    app_database: Database, ada: Actor
) -> None:
    org = uuid.UUID(ada.organization_id or "")
    async with _tenant(app_database, str(org)) as session:
        assert await store.request_fanout(session, org, "USD") == 1
        assert await store.request_fanout(session, org, "USD") == 2  # coalesced, same row
        assert await store.request_fanout(session, org, "EUR") == 1
        assert not await store.complete_fanout(session, org, "USD", 1)  # newer request pending
        assert await store.complete_fanout(session, org, "USD", 2)
        assert await store.request_fanout(session, org, "USD") == 3
        assert not await store.complete_fanout(session, org, "USD", 1)  # never moves backwards
        processed = await session.scalar(
            text("SELECT processed_generation FROM priority_fanout_requests WHERE currency='USD'")
        )
        assert processed == 2
        with pytest.raises(LookupError):
            await store.complete_fanout(session, org, "USD", 4)  # not requested yet
        with pytest.raises(LookupError):
            await store.complete_fanout(session, org, "GBP", 1)
        count = await session.scalar(text("SELECT count(*) FROM priority_fanout_requests"))
        assert count == 2
        await session.commit()


# --- freshness: SQL == Python ------------------------------------------------------------------


async def test_sql_freshness_equals_python_freshness(
    app_database: Database, database: Database, stored: dict[str, str]
) -> None:
    org = uuid.UUID(stored["org"])
    now = datetime.now(UTC)
    # Put rows into every state (as the owner, directly).
    async with database.engine.begin() as owner:
        await owner.execute(
            text(
                "UPDATE company_priorities SET model_version = 'priority-v0' WHERE company_id = :c"
            ),
            {"c": stored["Zed"]},
        )
        await owner.execute(
            text(
                "UPDATE company_priorities SET evaluated_at = now() - interval '2 hours', "
                "valid_until = now() - interval '1 hour' WHERE company_id = :c"
            ),
            {"c": stored["Globex"]},
        )
        await owner.execute(
            text(
                "UPDATE company_priorities SET evaluated_at = now() - interval '2 hours', "
                "valid_until = now() - interval '1 hour' WHERE company_id = :c"
            ),
            {"c": stored["Émile"]},
        )
    async with _tenant(app_database, str(org)) as session:
        await store.mark_companies_dirty(session, org, [uuid.UUID(stored["Acme"])])
        await store.mark_orphans_dirty(session, org, [uuid.UUID(stored["orphan"])])
        await session.commit()
    async with database.engine.begin() as owner:  # a group row written for an older revision
        await owner.execute(
            text(
                "UPDATE opportunity_priorities SET company_revision = 0 WHERE opportunity_id = :o"
            ),
            {"o": stored["deal3"]},
        )

    def state(row: Any) -> RowState:
        return RowState(
            evaluated_at=row.evaluated_at,
            model_version=row.model_version,
            dirty_revision=row.dirty_revision,
            computed_revision=row.computed_revision,
            valid_until=row.valid_until,
            company_id=getattr(row, "company_id", None),
            company_revision=getattr(row, "company_revision", None),
        )

    async with _tenant(app_database, str(org)) as session:
        companies = (await session.execute(select(C, store.company_freshness_sql(now)))).all()
        seen = set()
        for row in companies:
            python = store.company_freshness(state(row), now)
            assert row[-1] == python.value, row.company_id
            seen.add(python)
        assert seen == set(Freshness)  # every state covered

        company = C.alias("company")
        opportunities = (
            await session.execute(
                select(O, store.opportunity_freshness_sql(now, company=company), company).join(
                    company,
                    and_(
                        company.c.organization_id == O.c.organization_id,
                        company.c.company_id == O.c.company_id,
                    ),
                    isouter=True,
                )
            )
        ).all()
        by_company = {row.company_id: row for row in companies}
        ostates = set()
        for row in opportunities:
            mapping = row._mapping
            own = RowState(
                evaluated_at=mapping[O.c.evaluated_at],
                model_version=mapping[O.c.model_version],
                dirty_revision=mapping[O.c.dirty_revision],
                computed_revision=mapping[O.c.computed_revision],
                valid_until=mapping[O.c.valid_until],
                company_id=mapping[O.c.company_id],
                company_revision=mapping[O.c.company_revision],
            )
            parent = by_company.get(own.company_id)
            python = store.opportunity_freshness(own, state(parent) if parent else None, now)
            assert row[len(O.c)] == python.value, mapping[O.c.opportunity_id]
            ostates.add(python)
        assert {Freshness.DIRTY, Freshness.EXPIRED} <= ostates


# --- savepoint fallback ------------------------------------------------------------------------


@pytest.mark.parametrize("failure", ["python", "database"])
async def test_savepoint_fallback_keeps_the_write_and_marks_dirty(
    app_database: Database, database: Database, stored: dict[str, str], failure: str
) -> None:
    """The documented pattern: data change + lock + dirty mark OUTSIDE the
    savepoint, recompute INSIDE. A failing recompute rolls back only the
    savepoint; the write commits and the row is dirty, never current."""
    org, acme = uuid.UUID(stored["org"]), uuid.UUID(stored["Acme"])
    now = datetime.now(UTC)
    async with _tenant(app_database, str(org)) as session:
        # The user's data change (any business write of the same transaction).
        await session.execute(
            text("UPDATE companies SET description = 'changed' WHERE id = :c"), {"c": acme}
        )
        await session.flush()
        # Caller contract: capture (lock + mark) OUTSIDE the savepoint, THEN load facts.
        revision = (await store.capture_company_revisions(session, org, [acme], mark=True))[acme]
        row, group = await _load_result(session, org, str(acme), now)
        try:
            async with session.begin_nested():
                if failure == "python":
                    assert await store.write_company_result(
                        session, org, row, seen_revision=revision, opportunities=group
                    )
                    raise RuntimeError("recompute failed")
                # A database error inside the savepoint (CHECK: rank does not match the tier).
                await store.write_company_result(
                    session,
                    org,
                    replace(row, tier_rank=(row.tier_rank + 1) % 4),
                    seen_revision=revision,
                    opportunities=group,
                )
        except (RuntimeError, IntegrityError):
            pass
        # The advisory lock taken before the savepoint is still held.
        held = await session.scalar(
            text(
                "SELECT count(*) FROM pg_locks WHERE locktype = 'advisory' "
                "AND pid = pg_backend_pid()"
            )
        )
        assert held == 1
        await session.commit()
    async with database.engine.connect() as owner:
        description = await owner.scalar(
            text("SELECT description FROM companies WHERE id = :c"), {"c": acme}
        )
        assert description == "changed"  # the write survived
        saved = (
            await owner.execute(
                text(
                    "SELECT dirty, dirty_revision, computed_revision FROM company_priorities "
                    "WHERE company_id = :c"
                ),
                {"c": acme},
            )
        ).one()
        assert saved.dirty and saved.dirty_revision == revision
        assert saved.computed_revision < revision  # the failed result was not kept
        revisions = set(
            (
                await owner.execute(
                    text(
                        "SELECT company_revision FROM opportunity_priorities WHERE company_id = :c"
                    ),
                    {"c": acme},
                )
            ).scalars()
        )
        assert revision not in revisions  # no partial group rows from the failed attempt
    async with _tenant(app_database, str(org)) as session:
        freshness = await session.scalar(
            select(store.company_freshness_sql(datetime.now(UTC))).where(C.c.company_id == acme)
        )
    assert freshness == Freshness.DIRTY.value


# --- cascades ----------------------------------------------------------------------------------


async def test_rows_go_with_their_company_opportunity_and_organization(
    ada: Actor, database: Database, stored: dict[str, str]
) -> None:
    async def count(table: str, where: str, **params: Any) -> int:
        async with database.engine.connect() as owner:
            value = await owner.scalar(text(f"SELECT count(*) FROM {table} WHERE {where}"), params)
            return int(value or 0)

    assert await count("opportunity_priorities", "company_id = :c", c=stored["Acme"]) == 2
    assert (await ada.delete(f"/api/v1/companies/{stored['Acme']}")).status_code == 204
    assert await count("company_priorities", "company_id = :c", c=stored["Acme"]) == 0
    assert await count("opportunity_priorities", "company_id = :c", c=stored["Acme"]) == 0
    assert await count("opportunity_priorities", "opportunity_id = :o", o=stored["orphan"]) == 1
    assert (await ada.delete(f"/api/v1/opportunities/{stored['orphan']}")).status_code == 204
    assert await count("opportunity_priorities", "opportunity_id = :o", o=stored["orphan"]) == 0
    async with database.engine.begin() as owner:
        await owner.execute(text("DELETE FROM organizations WHERE id = :o"), {"o": stored["org"]})
    for table in ("company_priorities", "opportunity_priorities", "priority_fanout_requests"):
        assert await count(table, "organization_id = :o", o=stored["org"]) == 0
