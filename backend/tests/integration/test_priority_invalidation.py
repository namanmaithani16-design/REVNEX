"""Stored-priority invalidation from application write paths (Sprint
4E-3b.3, Phase A), real PostgreSQL. Every write goes through the real API (or
the real CRM sync / engagement refresh); the assertions read the stored rows
as ``revnex_app`` under Row-Level Security.

The fixtures ``crm`` / ``worker`` / ... are imported from
test_integrations.py and injected by pytest BY NAME (ruff F811 expected).
"""

# ruff: noqa: F811

import uuid
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any

import pytest
from sqlalchemy import select, update

from app.db.session import Database
from app.modules.engagement.refresh import refresh_all
from app.modules.integrations.worker import IntegrationWorker
from app.modules.intelligence import rules, service, store
from app.modules.intelligence.invalidation import PriorityInvalidation, effective_thresholds
from app.modules.intelligence.models import PriorityFanoutRequest
from app.modules.opportunities.models import Opportunity
from tests.fake_crm import FakeCRM
from tests.integration.conftest import Actor
from tests.integration.test_crm_opportunities import _deal
from tests.integration.test_integrations import (  # noqa: F401 - fixtures used by name
    app,
    connect_hubspot,
    crm,
    redis_client,
    runtime,
    settings,
    sync,
    worker,
)
from tests.integration.test_intelligence_store import C, O, _persist_all, _post, _tenant

MIN = rules.PARAMETERS["amount_min_known_per_currency"]
F = PriorityFanoutRequest.__table__


@pytest.fixture
async def ada(register: Callable[..., Any]) -> Actor:
    actor: Actor = await register("ada")
    assert actor.organization_id
    return actor


def _org(actor: Actor) -> uuid.UUID:
    return uuid.UUID(actor.organization_id or "")


async def _companies(db: Database, org: uuid.UUID) -> dict[uuid.UUID, int]:
    async with _tenant(db, str(org)) as session:
        rows = await session.execute(select(C.c.company_id, C.c.dirty_revision))
        return {r[0]: r[1] for r in rows}


async def _opps(db: Database, org: uuid.UUID) -> dict[uuid.UUID, tuple[uuid.UUID | None, int]]:
    async with _tenant(db, str(org)) as session:
        rows = await session.execute(select(O.c.opportunity_id, O.c.company_id, O.c.dirty_revision))
        return {r[0]: (r[1], r[2]) for r in rows}


async def _fanouts(db: Database, org: uuid.UUID) -> dict[str, int]:
    async with _tenant(db, str(org)) as session:
        rows = await session.execute(select(F.c.currency, F.c.generation))
        return {r[0]: r[1] for r in rows}


async def _patch(actor: Actor, url: str, body: dict[str, Any]) -> None:
    response = await actor.patch(url, json=body)
    assert response.status_code == 200, response.text


async def _delete(actor: Actor, url: str) -> None:
    response = await actor.delete(url)
    assert response.status_code == 204, response.text


async def _persist(db: Database, org: uuid.UUID) -> None:
    """Store a computed result for everything (as the worker would)."""
    async with _tenant(db, str(org)) as session:
        await _persist_all(session, org, datetime.now(UTC))
        await session.commit()


def _uuid(value: str) -> uuid.UUID:
    return uuid.UUID(value)


# --- companies ---------------------------------------------------------------------------


async def test_company_create_update_and_irrelevant_update(
    ada: Actor, app_database: Database
) -> None:
    org = _org(ada)
    acme = _uuid(await _post(ada, "/api/v1/companies", {"name": "Acme"}))
    assert (await _companies(app_database, org))[acme] == 1  # pending row, same transaction
    await _patch(ada, f"/api/v1/companies/{acme}", {"name": "Acme Inc"})
    assert (await _companies(app_database, org))[acme] == 2
    await _patch(ada, f"/api/v1/companies/{acme}", {"industry": "Software"})  # not an input
    assert (await _companies(app_database, org))[acme] == 2


async def test_company_delete_turns_its_group_into_dirty_orphans(
    ada: Actor, app_database: Database
) -> None:
    org = _org(ada)
    acme = await _post(ada, "/api/v1/companies", {"name": "Acme"})
    other = _uuid(await _post(ada, "/api/v1/companies", {"name": "Other"}))
    open_deal = _uuid(await _post(ada, "/api/v1/opportunities", {"name": "A", "company_id": acme}))
    await _post(ada, "/api/v1/opportunities", {"name": "B", "company_id": acme, "status": "won"})
    await _persist(app_database, org)
    before_opps = await _opps(app_database, org)
    assert before_opps[open_deal][0] == _uuid(acme)  # a computed group row
    before_other = (await _companies(app_database, org))[other]

    await _delete(ada, f"/api/v1/companies/{acme}")
    companies = await _companies(app_database, org)
    assert _uuid(acme) not in companies  # removed by the cascade
    assert companies[other] == before_other  # an unrelated company is untouched
    opps = await _opps(app_database, org)
    assert opps[open_deal][0] is None  # kept, now an orphan row ...
    assert opps[open_deal][1] > before_opps[open_deal][1]  # ... and dirty
    assert set(opps) == {open_deal}  # the closed deal had no row; none is created


# --- opportunities -----------------------------------------------------------------------


async def test_opportunity_moves_mark_both_sides_and_orphans(
    ada: Actor, app_database: Database
) -> None:
    org = _org(ada)
    a = _uuid(await _post(ada, "/api/v1/companies", {"name": "A"}))
    b = _uuid(await _post(ada, "/api/v1/companies", {"name": "B"}))
    deal = _uuid(await _post(ada, "/api/v1/opportunities", {"name": "D", "company_id": str(a)}))
    revs = await _companies(app_database, org)
    assert revs[a] == 2 and revs[b] == 1  # the create marked A (pending row + 1)
    assert deal not in await _opps(app_database, org)  # group rows are the worker's

    await _patch(ada, f"/api/v1/opportunities/{deal}", {"company_id": str(b)})  # A -> B
    revs = await _companies(app_database, org)
    assert (revs[a], revs[b]) == (3, 2)

    await _patch(ada, f"/api/v1/opportunities/{deal}", {"company_id": None})  # B -> orphan
    revs = await _companies(app_database, org)
    assert (revs[a], revs[b]) == (3, 3)
    opps = await _opps(app_database, org)
    assert opps[deal][0] is None  # a pending orphan row
    orphan_revision = opps[deal][1]

    await _patch(ada, f"/api/v1/opportunities/{deal}", {"company_id": str(a)})  # orphan -> A
    assert (await _companies(app_database, org))[a] == 4
    # The stale orphan row is marked: it is never reported current.
    assert (await _opps(app_database, org))[deal][1] == orphan_revision + 1

    await _patch(ada, f"/api/v1/opportunities/{deal}", {"description": "notes"})  # no input
    assert (await _companies(app_database, org))[a] == 4

    await _delete(ada, f"/api/v1/opportunities/{deal}")
    assert (await _companies(app_database, org))[a] == 5
    assert deal not in await _opps(app_database, org)  # removed by the cascade


async def test_closing_an_orphan_marks_its_row_for_removal(
    ada: Actor, app_database: Database
) -> None:
    org = _org(ada)
    orphan = _uuid(await _post(ada, "/api/v1/opportunities", {"name": "O"}))
    first = (await _opps(app_database, org))[orphan]
    assert first[0] is None
    await _patch(ada, f"/api/v1/opportunities/{orphan}", {"status": "lost"})
    assert (await _opps(app_database, org))[orphan][1] == first[1] + 1


# --- thresholds --------------------------------------------------------------------------


async def test_threshold_fanout_only_when_effective_thresholds_change(
    ada: Actor, app_database: Database
) -> None:
    org = _org(ada)
    deals = []
    for i in range(MIN - 1):  # below the minimum: thresholds unused, no fan-out
        body = {"name": f"D{i}", "amount": str(100 * (i + 1)), "currency": "USD"}
        deals.append(await _post(ada, "/api/v1/opportunities", body))
    assert await _fanouts(app_database, org) == {}
    last = {"name": "Dn", "amount": "1000", "currency": "USD"}
    deals.append(await _post(ada, "/api/v1/opportunities", last))  # reaches the minimum
    assert await _fanouts(app_database, org) == {"USD": 1}

    await _patch(ada, f"/api/v1/opportunities/{deals[0]}", {"probability": "50"})
    assert await _fanouts(app_database, org) == {"USD": 1}  # not a threshold input
    await _patch(ada, f"/api/v1/opportunities/{deals[-1]}", {"amount": "1001"})
    assert await _fanouts(app_database, org) == {"USD": 1}  # p50 / p75 unchanged
    await _patch(ada, f"/api/v1/opportunities/{deals[0]}", {"amount": "900"})
    assert await _fanouts(app_database, org) == {"USD": 2}  # p50 / p75 moved

    # Currency transfer: USD falls below the minimum (changed); EUR stays unused.
    await _patch(ada, f"/api/v1/opportunities/{deals[1]}", {"currency": "EUR"})
    assert await _fanouts(app_database, org) == {"USD": 3}
    # Closing an open opportunity removes it from the thresholds too.
    await _patch(ada, f"/api/v1/opportunities/{deals[1]}", {"currency": "USD"})
    assert await _fanouts(app_database, org) == {"USD": 4}
    await _patch(ada, f"/api/v1/opportunities/{deals[2]}", {"status": "won"})
    assert await _fanouts(app_database, org) == {"USD": 5}
    await _delete(ada, f"/api/v1/opportunities/{deals[3]}")  # below the minimum again
    assert await _fanouts(app_database, org) == {"USD": 5}  # was unused, still unused


async def test_effective_thresholds_match_the_loader(ada: Actor, app_database: Database) -> None:
    org = _org(ada)
    for i in range(MIN + 2):
        body = {"name": f"D{i}", "amount": str(37 * (i + 3)), "currency": "EUR"}
        await _post(ada, "/api/v1/opportunities", body)
    await _post(ada, "/api/v1/opportunities", {"name": "X", "amount": "5", "currency": "GBP"})
    async with _tenant(app_database, str(org)) as session:
        mine = await effective_thresholds(session, org, ["EUR", "GBP", "JPY"])
        theirs = await service.currency_thresholds(session, org, ["EUR", "GBP", "JPY"])
    eur = theirs["EUR"]
    assert mine["EUR"] == (eur.p50, eur.p75) and isinstance(eur.p50, Decimal)
    assert theirs["GBP"].known_amounts < MIN and mine["GBP"] is None
    assert mine["JPY"] is None


# --- activities, signals, leads, members --------------------------------------------------


async def test_activities_mark_companies_and_orphans(ada: Actor, app_database: Database) -> None:
    org = _org(ada)
    a = _uuid(await _post(ada, "/api/v1/companies", {"name": "A"}))
    b = _uuid(await _post(ada, "/api/v1/companies", {"name": "B"}))
    orphan = _uuid(await _post(ada, "/api/v1/opportunities", {"name": "O"}))
    orphan_rev = (await _opps(app_database, org))[orphan][1]
    when = (datetime.now(UTC) - timedelta(days=1)).isoformat()
    activity = await _post(
        ada,
        "/api/v1/activities",
        {"activity_type": "note", "title": "t", "occurred_at": when, "company_id": str(a)},
    )
    assert (await _companies(app_database, org))[a] == 2
    await _patch(ada, f"/api/v1/activities/{activity}", {"title": "only the title"})
    assert (await _companies(app_database, org))[a] == 2  # not an input
    await _patch(ada, f"/api/v1/activities/{activity}", {"company_id": str(b)})  # moved
    revs = await _companies(app_database, org)
    assert (revs[a], revs[b]) == (3, 2)
    await _patch(
        ada,
        f"/api/v1/activities/{activity}",
        {"company_id": None, "opportunity_id": str(orphan)},
    )
    assert (await _companies(app_database, org))[b] == 3  # the previous company
    assert (await _opps(app_database, org))[orphan][1] == orphan_rev + 1
    await _delete(ada, f"/api/v1/activities/{activity}")
    assert (await _companies(app_database, org))[b] == 3
    assert (await _opps(app_database, org))[orphan][1] == orphan_rev + 2


async def test_signal_create_and_lifecycle_mark_the_company(
    ada: Actor, app_database: Database
) -> None:
    org = _org(ada)
    a = _uuid(await _post(ada, "/api/v1/companies", {"name": "A"}))
    signal = await _post(
        ada,
        f"/api/v1/companies/{a}/signals",
        {"signal_type": "budget_confirmed", "reason": "Budget", "severity": "high"},
    )
    assert (await _companies(app_database, org))[a] == 2
    for action in ("dismiss", "reactivate", "resolve"):
        response = await ada.post(f"/api/v1/signals/{signal}/{action}", json={})
        assert response.status_code == 200, response.text
    assert (await _companies(app_database, org))[a] == 5


async def test_lead_conversion_marks_the_new_company(ada: Actor, app_database: Database) -> None:
    org = _org(ada)
    lead = await _post(
        ada, "/api/v1/leads", {"first_name": "Ada", "last_name": "L", "source": "website"}
    )
    response = await ada.post(
        f"/api/v1/leads/{lead}/convert", json={"create_company": {"name": "NewCo"}}
    )
    assert response.status_code == 200, response.text
    company = _uuid(response.json()["company"]["id"])
    assert (await _companies(app_database, org))[company] >= 1


async def test_member_removal_marks_owned_companies_and_orphans(
    ada: Actor,
    register: Callable[..., Any],
    add_member: Callable[..., Any],
    app_database: Database,
) -> None:
    org = _org(ada)
    bob: Actor = await register("bob")
    membership = await add_member(ada, bob, "admin")
    mine = _uuid(await _post(ada, "/api/v1/companies", {"name": "Mine"}))
    his_body = {"name": "His", "owner_user_id": bob.user_id}
    his = _uuid(await _post(ada, "/api/v1/companies", his_body))
    orphan = _uuid(
        await _post(ada, "/api/v1/opportunities", {"name": "O", "owner_user_id": bob.user_id})
    )
    before, before_opp = await _companies(app_database, org), (await _opps(app_database, org))
    await _delete(ada, f"/api/v1/organizations/{org}/members/{membership}")
    after, after_opp = await _companies(app_database, org), (await _opps(app_database, org))
    assert after[his] == before[his] + 1
    assert after[mine] == before[mine]  # not owned by the departing member
    assert after_opp[orphan][1] == before_opp[orphan][1] + 1


# --- transactions, concurrency, isolation ---------------------------------------------------


async def test_marks_roll_back_with_the_change(ada: Actor, app_database: Database) -> None:
    org = _org(ada)
    a = _uuid(await _post(ada, "/api/v1/companies", {"name": "A"}))
    deal = _uuid(await _post(ada, "/api/v1/opportunities", {"name": "D", "company_id": str(a)}))
    before = await _companies(app_database, org)
    async with _tenant(app_database, str(org)) as session:
        await session.execute(
            update(Opportunity).where(Opportunity.id == deal).values(name="changed")
        )
        result = await PriorityInvalidation(org).opportunities(deal).apply(session)
        assert result.companies == {a: before[a] + 1}
        await session.rollback()
    assert await _companies(app_database, org) == before


async def test_a_worker_result_computed_before_a_write_is_rejected(
    ada: Actor, app_database: Database
) -> None:
    org = _org(ada)
    a = _uuid(await _post(ada, "/api/v1/companies", {"name": "A"}))
    await _post(ada, "/api/v1/opportunities", {"name": "D", "company_id": str(a)})
    now = datetime.now(UTC)
    async with _tenant(app_database, str(org)) as session:  # the worker's capture + compute
        seen = (await store.capture_company_revisions(session, org, [a], mark=False))[a]
        facts = await service.load_intelligence_facts(session, org, now, company_id=a)
        await session.commit()
    context = facts.contexts[a]
    company, group = service.evaluate_company_context(context, now)
    await _patch(ada, f"/api/v1/opportunities/{(group[0].opportunity_id)}", {"probability": "5"})
    async with _tenant(app_database, str(org)) as session:  # ... and its late write
        written = await store.write_company_result(
            session,
            org,
            store.project_company(
                company,
                owner_user_id=context.company.owner_user_id,
                valid_until=now + timedelta(hours=1),
            ),
            seen_revision=seen,
            opportunities=[
                store.project_opportunity(o, valid_until=now + timedelta(hours=1)) for o in group
            ],
        )
        await session.commit()
    assert written is False  # the newer revision wins; the row stays dirty


async def test_invalidation_never_crosses_organizations(
    ada: Actor, register: Callable[..., Any], app_database: Database
) -> None:
    eve: Actor = await register("eve")
    org, other = _org(ada), _org(eve)
    theirs = _uuid(await _post(eve, "/api/v1/companies", {"name": "Theirs"}))
    their_deal = _uuid(await _post(eve, "/api/v1/opportunities", {"name": "T"}))
    before = await _companies(app_database, other), await _opps(app_database, other)
    async with _tenant(app_database, str(org)) as session:
        result = (
            await PriorityInvalidation(org)
            .companies(theirs)
            .opportunities(their_deal)
            .apply(session)
        )
        await session.commit()
    assert result.companies == {} and result.orphans == {}
    assert (await _companies(app_database, other), await _opps(app_database, other)) == before
    await _post(ada, "/api/v1/companies", {"name": "Mine"})  # ada's writes stay in her org
    assert (await _companies(app_database, other), await _opps(app_database, other)) == before


# --- background writers -------------------------------------------------------------------


async def test_daily_engagement_refresh_marks_the_company(
    ada: Actor, app_database: Database, worker_database: Database
) -> None:
    org = _org(ada)
    a = _uuid(await _post(ada, "/api/v1/companies", {"name": "A"}))
    when = (datetime.now(UTC) - timedelta(days=2)).isoformat()
    await _post(
        ada,
        "/api/v1/activities",
        {"activity_type": "meeting", "title": "t", "occurred_at": when, "company_id": str(a)},
    )
    before = (await _companies(app_database, org))[a]
    await refresh_all(worker_database, now=datetime.now(UTC))  # as revnex_worker
    assert (await _companies(app_database, org))[a] == before + 1


async def test_crm_sync_marks_companies_opportunities_and_thresholds(
    ada: Actor, crm: FakeCRM, worker: IntegrationWorker, app_database: Database
) -> None:
    org = _org(ada)
    earlier = datetime.now(UTC) - timedelta(days=3)
    crm.hubspot.put("companies", "c1", earlier, name="Acme", domain="acme.com")
    for i in range(MIN):
        _deal(crm, f"d{i}", earlier, _company="c1", amount=str(1000 * (i + 1)))
    _deal(crm, "loose", earlier)  # no company: an orphan
    cid = (await connect_hubspot(ada, crm))["id"]
    await sync(ada, cid, worker, sync_type="full")

    companies, opps, fanouts = (
        await _companies(app_database, org),
        await _opps(app_database, org),
        await _fanouts(app_database, org),
    )
    assert len(companies) == 1  # Acme, marked (pending)
    (acme, acme_rev) = next(iter(companies.items()))
    assert [company for company, _ in opps.values()] == [None]  # the loose deal's orphan row
    assert fanouts == {"USD": 1}  # the USD thresholds became effective

    later = datetime.now(UTC) - timedelta(hours=1)
    # 1000..5000 -> 2000, 3000, 4000, 4500, 5000: p50 3000 -> 4000, p75 4000 -> 4500.
    _deal(crm, "d0", later, _company="c1", amount="4500")
    await sync(ada, cid, worker, sync_type="incremental", object_types=["deal"])
    assert (await _companies(app_database, org))[acme] == acme_rev + 1
    assert await _fanouts(app_database, org) == {"USD": 2}
