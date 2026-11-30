"""Stored priorities in the company / opportunity list endpoints (Sprint
4E-3b.3, Phase B), real PostgreSQL. Data is written through the API, the
worker cycle runs as ``revnex_worker``, the lists are read through the API.
"""

import uuid
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from sqlalchemy import event, update

from app.db.session import Database
from app.modules.intelligence import rules, service, store
from app.modules.organizations.dependencies import OrganizationContext
from app.modules.organizations.permissions import Permission
from tests.integration.conftest import Actor
from tests.integration.test_intelligence_store import (
    COMPANY_ORDER,
    OPPORTUNITY_ORDER,
    C,
    _forget,
    _post,
    _seed,
    _tenant,
)
from tests.integration.test_priority_loop import _loop

COMPANIES = "/api/v1/companies"
OPPS = "/api/v1/opportunities"
METRICS = ("tier", "urgency", "importance", "confidence", "evaluated_at", "valid_until")


@pytest.fixture
async def ada(register: Callable[..., Any]) -> Actor:
    actor: Actor = await register("ada")
    assert actor.organization_id
    return actor


def _org(actor: Actor) -> uuid.UUID:
    return uuid.UUID(actor.organization_id or "")


async def _list(actor: Actor, url: str, **params: Any) -> list[dict[str, Any]]:
    response = await actor.get(url, params={"page_size": 100, **params})
    assert response.status_code == 200, response.text
    items: list[dict[str, Any]] = response.json()["items"]
    return items


def _by_id(items: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    return {item["id"]: item for item in items}


async def _cycle(worker_database: Database) -> None:
    report = await _loop(worker_database).run_cycle()
    assert report.skipped is None


async def _set(database: Database, table: Any, key: Any, entity_id: str, **values: Any) -> None:
    """Owner-level change of stored state (expiry / model) for a test."""
    async with database.session_factory() as session:
        await session.execute(update(table).where(key == uuid.UUID(entity_id)).values(**values))
        await session.commit()


def test_rank_order_constants_are_the_pinned_rules_order() -> None:
    assert store.COMPANY_RANK_ORDER == COMPANY_ORDER
    assert store.OPPORTUNITY_RANK_ORDER == OPPORTUNITY_ORDER


async def test_every_freshness_state_and_metrics_rule(
    ada: Actor, app_database: Database, worker_database: Database, database: Database
) -> None:
    org = _org(ada)
    ids = await _seed(ada)
    lost = await _post(ada, OPPS, {"name": "Lost", "company_id": ids["Acme"], "status": "lost"})
    before = _by_id(await _list(ada, COMPANIES))
    assert {i["priority"]["freshness"] for i in before.values()} == {"pending"}
    assert all(i["priority"]["tier"] is None for i in before.values())  # no metrics

    await _cycle(worker_database)
    companies = _by_id(await _list(ada, COMPANIES))
    assert {i["priority"]["freshness"] for i in companies.values()} == {"current"}
    assert all(i["priority"]["tier"] is not None for i in companies.values())
    opps = _by_id(await _list(ada, OPPS))
    assert opps[lost]["priority"] is None  # closed: never prioritized
    assert opps[ids["deal0"]]["priority"]["freshness"] == "current"
    assert opps[ids["orphan"]]["priority"]["freshness"] == "current"

    # dirty: an input changed; the LAST values stay visible, labelled dirty.
    acme_before = companies[ids["Acme"]]["priority"]
    response = await ada.patch(f"{COMPANIES}/{ids['Acme']}", json={"name": "Acme 2"})
    assert response.status_code == 200
    acme = _by_id(await _list(ada, COMPANIES))[ids["Acme"]]["priority"]
    assert acme["freshness"] == "dirty"
    assert {k: acme[k] for k in METRICS} == {k: acme_before[k] for k in METRICS}
    opps = _by_id(await _list(ada, OPPS))
    assert opps[ids["deal0"]]["priority"]["freshness"] == "dirty"  # its company is dirty

    # expired: last values, labelled expired.
    past = datetime.now(UTC) - timedelta(minutes=1)
    globex = ids["Globex"]
    await _set(
        database,
        C,
        C.c.company_id,
        globex,
        valid_until=past,
        evaluated_at=past - timedelta(hours=1),
    )
    item = _by_id(await _list(ada, COMPANIES))[globex]["priority"]
    assert item["freshness"] == "expired" and item["tier"] is not None

    # outdated_model: NO metrics.
    await _set(database, C, C.c.company_id, ids["Zed"], model_version="priority-v0")
    item = _by_id(await _list(ada, COMPANIES))[ids["Zed"]]["priority"]
    assert item["freshness"] == "outdated_model"
    assert all(item[k] is None for k in (*METRICS, "engagement_level", "engagement_score"))

    # missing: no stored row; NO metrics.
    await _forget(app_database, org, opportunities=[uuid.UUID(ids["orphan"])])
    item = _by_id(await _list(ada, OPPS))[ids["orphan"]]["priority"]
    assert item == {
        "freshness": "missing",
        "refresh_failing": False,
        **{k: None for k in METRICS},
    }


async def _live_order(app_database: Database, org: uuid.UUID) -> tuple[list[str], list[str]]:
    now = datetime.now(UTC)
    async with _tenant(app_database, str(org)) as session:
        facts = await service.load_intelligence_facts(session, org, now)
        await session.rollback()
    companies, opportunities = [], []
    for context in facts.contexts.values():
        company, group = service.evaluate_company_context(context, now)
        companies.append(company)
        opportunities.extend(group)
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
    return (
        [str(c.company_id) for c in rules.rank_companies(companies, include_none=True)],
        [str(o.opportunity_id) for o in rules.rank_opportunities(opportunities, include_none=True)],
    )


async def test_sort_priority_is_the_rules_order_then_unranked_by_name(
    ada: Actor, app_database: Database, worker_database: Database
) -> None:
    org = _org(ada)
    ids = await _seed(ada)
    closed = await _post(
        ada, OPPS, {"name": "AAA closed", "status": "won", "amount": "5", "currency": "USD"}
    )
    await _cycle(worker_database)
    late = await _post(ada, COMPANIES, {"name": "AAA pending"})  # after the cycle: pending
    companies, opportunities = await _live_order(app_database, org)
    companies.remove(late)  # not computed yet: listed last, unranked

    listed = await _list(ada, COMPANIES, sort="priority")
    ranked = [i["id"] for i in listed]
    assert ranked == [*companies, late]  # unranked last
    reverse = [i["id"] for i in await _list(ada, COMPANIES, sort="-priority")]
    assert reverse == [*reversed(companies), late]  # only the ranked part reverses

    ranked_opps = [i["id"] for i in await _list(ada, OPPS, sort="priority")]
    assert ranked_opps == [*opportunities, closed]

    # Paging walks the same deterministic order without gaps or repeats.
    pages = []
    for page in (1, 2, 3, 4):
        response = await ada.get(
            COMPANIES, params={"sort": "priority", "page_size": 4, "page": page}
        )
        body = response.json()
        assert body["total"] == len(ranked)
        pages += [i["id"] for i in body["items"]]
    assert pages == ranked

    # Filters still apply with the priority order.
    filtered = await _list(ada, OPPS, sort="priority", company_id=ids["Acme"])
    assert {i["company_id"] for i in filtered} == {ids["Acme"]}


async def test_end_to_end_change_invalidate_refresh(
    ada: Actor, app_database: Database, worker_database: Database
) -> None:
    ids = await _seed(ada)
    await _cycle(worker_database)
    deal = ids["deal1"]
    before = _by_id(await _list(ada, OPPS))[deal]["priority"]
    response = await ada.patch(f"{OPPS}/{deal}", json={"expected_close_date": "2020-01-01"})
    assert response.status_code == 200
    stale = _by_id(await _list(ada, OPPS))[deal]["priority"]
    assert stale["freshness"] == "dirty" and stale["urgency"] == before["urgency"]

    await _cycle(worker_database)
    fresh = _by_id(await _list(ada, OPPS))[deal]["priority"]
    assert fresh["freshness"] == "current"
    live = (await ada.get(f"/api/v1/intelligence/opportunities/{deal}")).json()
    assert (fresh["tier"], fresh["urgency"]) == (live["tier"], live["urgency"]["level"])
    assert fresh["urgency"] != before["urgency"]  # now overdue


async def test_permissions_hide_priority_and_refuse_the_priority_sort(
    ada: Actor, monkeypatch: pytest.MonkeyPatch
) -> None:
    await _post(ada, COMPANIES, {"name": "Acme"})
    real = OrganizationContext.can

    def no_signals(self: OrganizationContext, permission: Permission) -> bool:
        return permission is not Permission.SIGNALS_READ and real(self, permission)

    monkeypatch.setattr(OrganizationContext, "can", no_signals)
    assert all(i["priority"] is None for i in await _list(ada, COMPANIES))
    assert all(i["priority"] is None for i in await _list(ada, OPPS))
    for url in (COMPANIES, OPPS):
        response = await ada.get(url, params={"sort": "priority"})
        assert response.status_code == 403, response.text


async def test_lists_never_show_another_organizations_priorities(
    ada: Actor, register: Callable[..., Any], worker_database: Database
) -> None:
    await _seed(ada)
    eve: Actor = await register("eve")
    mine = await _post(eve, COMPANIES, {"name": "Eve Co"})
    await _cycle(worker_database)
    items = await _list(eve, COMPANIES, sort="priority")
    assert [i["id"] for i in items] == [mine]
    assert items[0]["priority"]["freshness"] == "current"


@contextmanager
def _statements(database: Database) -> Iterator[list[str]]:
    seen: list[str] = []

    def record(*args: Any) -> None:
        seen.append(args[2])

    event.listen(database.engine.sync_engine, "before_cursor_execute", record)
    try:
        yield seen
    finally:
        event.remove(database.engine.sync_engine, "before_cursor_execute", record)


async def test_query_count_is_constant_per_page(
    ada: Actor, app_database: Database, worker_database: Database
) -> None:
    await _seed(ada)
    await _cycle(worker_database)
    counts = []
    for size in (2, 50):
        for url in (COMPANIES, OPPS):
            with _statements(app_database) as seen:
                response = await ada.get(url, params={"sort": "priority", "page_size": size})
                assert response.status_code == 200
            counts.append((url, len(seen)))
    assert counts[:2] == counts[2:]  # no N+1: same statements for 2 or 50 items
