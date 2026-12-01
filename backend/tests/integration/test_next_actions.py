"""GET /api/v1/intelligence/actions (Sprint 5.2b), real PostgreSQL.

Data is written through the API, the priority worker cycle runs as
``revnex_worker`` (it stores the actions), and the endpoint is read through
the API as ``revnex_app``. The expected actions are read straight from the
stored summaries, never re-derived.
"""

import uuid
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from sqlalchemy import select, update

from app.db.session import Database
from app.modules.intelligence.actions import ACTION_CATEGORIES, action_id
from app.modules.intelligence.schemas import NextActionsPage
from app.modules.organizations.dependencies import OrganizationContext
from app.modules.organizations.permissions import Permission
from tests.integration.conftest import Actor
from tests.integration.test_intelligence_store import C, O, _forget, _post, _seed, _tenant
from tests.integration.test_priority_lists import _cycle, _statements

ACTIONS = "/api/v1/intelligence/actions"


@pytest.fixture
async def ada(register: Callable[..., Any]) -> Actor:
    actor: Actor = await register("ada")
    assert actor.organization_id
    return actor


def _org(actor: Actor) -> uuid.UUID:
    return uuid.UUID(actor.organization_id or "")


async def _get(actor: Actor, **params: Any) -> dict[str, Any]:
    response = await actor.get(ACTIONS, params={"page_size": 100, **params})
    assert response.status_code == 200, response.text
    body: dict[str, Any] = response.json()
    NextActionsPage.model_validate(body)  # the documented contract, exactly
    return body


async def _stored(app_database: Database, org: uuid.UUID) -> dict[str, list[dict[str, Any]]]:
    """source id -> its stored actions (company rows and orphan rows)."""
    async with _tenant(app_database, str(org)) as session:
        companies = await session.execute(
            select(C.c.company_id, C.c.summary).where(C.c.summary.is_not(None))
        )
        orphans = await session.execute(
            select(O.c.opportunity_id, O.c.summary).where(
                O.c.summary.is_not(None), O.c.company_id.is_(None)
            )
        )
        return {str(i): s["actions"] for i, s in [*companies.all(), *orphans.all()]}


def _ids(actions: list[dict[str, Any]]) -> list[str]:
    return [a["id"] for a in actions]


def _expected_ids(stored: dict[str, list[dict[str, Any]]]) -> set[str]:
    return {
        action_id(a["code"], a["entity_type"], a["entity_id"])
        for actions in stored.values()
        for a in actions
    }


async def _owner_set(
    database: Database, table: Any, key: Any, entity_id: str, **values: Any
) -> None:
    """Owner-level change of STORED state only (freshness scenarios)."""
    async with database.session_factory() as session:
        await session.execute(update(table).where(key == uuid.UUID(entity_id)).values(**values))
        await session.commit()


# --- content -----------------------------------------------------------------------------------


async def test_before_the_worker_nothing_is_listed_and_everything_is_not_computed(
    ada: Actor,
) -> None:
    await _seed(ada)  # 10 companies (all pending), 1 open orphan (pending)
    body = await _get(ada)
    assert body["items"] == [] and body["total"] == 0
    assert body["not_computed"] == 11


async def test_actions_are_exactly_the_stored_ones_with_names_and_evidence(
    ada: Actor, app_database: Database, worker_database: Database
) -> None:
    org = _org(ada)
    ids = await _seed(ada)
    await _cycle(worker_database)
    stored = await _stored(app_database, org)
    body = await _get(ada)
    items = body["items"]

    assert set(_ids(items)) == _expected_ids(stored)  # company + orphan actions, nothing else
    assert len(_ids(items)) == len(set(_ids(items)))  # no duplicates
    assert body["total"] == len(items) and body["not_computed"] == 0
    assert all(len(actions) <= 3 for actions in stored.values())  # D6, as stored

    for item in items:
        assert item["category"] == ACTION_CATEGORIES[item["code"]]
        assert item["suggestion_only"] is True and "due_date" not in item
        assert item["source"]["freshness"] == "current" and not item["source"]["refresh_failing"]
        if item["entity_type"] == "opportunity":
            assert item["opportunity_name"]  # live name of an existing deal
    by_code = {(i["code"], i["entity_id"]): i for i in items}
    overdue = by_code[("update_close_date", ids["deal0"])]
    assert overdue["company_name"] == "Acme" and overdue["opportunity_name"] == "Deal 0"
    assert overdue["company_id"] == ids["Acme"] and overdue["source"]["type"] == "company"
    assert overdue["evidence"][0]["type"] == "opportunity"
    assert overdue["evidence"][0]["field"] == "expected_close_date"
    assert overdue["evidence"][0]["id"] == ids["deal0"]
    orphan = by_code[("link_company", ids["orphan"])]
    assert orphan["source"]["type"] == "opportunity" and orphan["company_id"] is None
    assert orphan["company_name"] is None and orphan["opportunity_name"] == "Orphan"


async def test_order_is_deterministic_and_pages_have_no_gaps_or_repeats(
    ada: Actor, app_database: Database, worker_database: Database
) -> None:
    org = _org(ada)
    await _seed(ada)
    await _cycle(worker_database)
    stored = await _stored(app_database, org)
    full = (await _get(ada))["items"]
    assert _ids((await _get(ada))["items"]) == _ids(full)  # stable

    tiers = {"P1": 0, "P2": 1, "P3": 2, "none": 3}
    urgency = {"now": 0, "soon": 1, "later": 2, "none": 3}
    keys = [(tiers[i["source"]["tier"]], urgency[i["source"]["urgency"]]) for i in full]
    assert keys == sorted(keys)  # tier, then urgency
    # Within one source, the stored order of its actions is kept.
    for source, actions in stored.items():
        listed = [i["id"] for i in full if i["company_id"] == source or i["entity_id"] == source]
        expected = [action_id(a["code"], a["entity_type"], a["entity_id"]) for a in actions]
        assert [i for i in listed if i in expected] == expected

    paged: list[str] = []
    for page in range(1, len(full) + 2):
        response = await ada.get(ACTIONS, params={"page_size": 2, "page": page})
        body = response.json()
        assert body["total"] == len(full)
        paged += _ids(body["items"])
    assert paged == _ids(full)


async def test_code_filter_and_invalid_codes(ada: Actor, worker_database: Database) -> None:
    await _seed(ada)
    await _cycle(worker_database)
    full = (await _get(ada))["items"]
    wanted = {"update_close_date", "link_company"}
    filtered = (await _get(ada, code=sorted(wanted)))["items"]
    assert filtered and {i["code"] for i in filtered} == wanted
    assert _ids(filtered) == [i["id"] for i in full if i["code"] in wanted]  # same order

    response = await ada.get(ACTIONS, params={"code": ["update_close_date", "follow_up"]})
    assert response.status_code == 422, response.text
    error = response.json()["error"]
    assert error["code"] == "invalid_action_code"
    assert error["details"]["unsupported"] == ["follow_up"]


async def test_owner_filter_uses_company_owner_and_orphan_opportunity_owner(
    ada: Actor,
    register: Callable[..., Any],
    add_member: Callable[..., Any],
    worker_database: Database,
) -> None:
    ids = await _seed(ada)
    bob: Actor = await register("bob")
    await add_member(ada, bob, "member")
    for url in (f"/api/v1/companies/{ids['Globex']}", f"/api/v1/opportunities/{ids['orphan']}"):
        response = await ada.patch(url, json={"owner_user_id": bob.user_id})
        assert response.status_code == 200, response.text
    await _cycle(worker_database)

    full = (await _get(ada))["items"]
    mine = (await _get(ada, owner_user_id=bob.user_id))["items"]
    expected = [
        i["id"]
        for i in full
        if (i["source"]["type"] == "company" and i["company_id"] == ids["Globex"])
        or (i["source"]["type"] == "opportunity" and i["entity_id"] == ids["orphan"])
    ]
    assert expected and _ids(mine) == expected
    nobody = await _get(ada, owner_user_id=str(uuid.uuid4()))
    assert nobody["items"] == [] and nobody["not_computed"] == 0


# --- freshness and not_computed ---------------------------------------------------------------


async def test_dirty_and_expired_are_listed_and_labelled_unusable_results_are_counted(
    ada: Actor, app_database: Database, worker_database: Database, database: Database
) -> None:
    org = _org(ada)
    ids = await _seed(ada)
    await _cycle(worker_database)
    before = (await _get(ada))["items"]

    # dirty: an input of Acme changed (its actions stay, labelled dirty)
    response = await ada.patch(f"/api/v1/companies/{ids['Acme']}", json={"name": "Acme 2"})
    assert response.status_code == 200
    # expired: Globex's validity ended
    past = datetime.now(UTC) - timedelta(minutes=1)
    await _owner_set(
        database,
        C,
        C.c.company_id,
        ids["Globex"],
        evaluated_at=past - timedelta(hours=1),
        valid_until=past,
    )
    # outdated model: Zed (its actions disappear, it is counted)
    await _owner_set(database, C, C.c.company_id, ids["Zed"], model_version="priority-v0")
    # missing: the orphan's row is gone (its actions disappear, it is counted)
    await _forget(app_database, org, opportunities=[uuid.UUID(ids["orphan"])])
    # pending: a new company
    await _post(ada, "/api/v1/companies", {"name": "Brand new"})

    body = await _get(ada)
    freshness = {
        i["company_id"]: i["source"]["freshness"] for i in body["items"] if i["company_id"]
    }
    assert freshness[ids["Acme"]] == "dirty"
    assert freshness[ids["Globex"]] == "expired"
    assert ids["Zed"] not in freshness
    assert all(i["entity_id"] != ids["orphan"] for i in body["items"])
    assert body["not_computed"] == 3  # Zed + the orphan + the new company: each once
    acme_before = [i["id"] for i in before if i["company_id"] == ids["Acme"]]
    assert [i["id"] for i in body["items"] if i["company_id"] == ids["Acme"]] == acme_before


async def test_obsolete_orphans_and_deleted_deals_contribute_nothing(
    ada: Actor, worker_database: Database
) -> None:
    ids = await _seed(ada)
    await _cycle(worker_database)
    full = (await _get(ada))["items"]
    assert any(i["entity_id"] == ids["orphan"] for i in full)
    assert any(i["entity_id"] == ids["deal0"] for i in full)

    response = await ada.patch(f"/api/v1/opportunities/{ids['orphan']}", json={"status": "lost"})
    assert response.status_code == 200
    response = await ada.delete(f"/api/v1/opportunities/{ids['deal0']}")
    assert response.status_code == 204
    body = await _get(ada)
    assert all(i["entity_id"] not in (ids["orphan"], ids["deal0"]) for i in body["items"])
    assert body["not_computed"] == 0  # a closed orphan is not "not computed": it is done


async def test_an_empty_organization(ada: Actor) -> None:
    body = await _get(ada)
    assert body == {"items": [], "total": 0, "page": 1, "page_size": 100, "not_computed": 0}


# --- security ----------------------------------------------------------------------------------


async def test_actions_never_cross_organizations(
    ada: Actor, register: Callable[..., Any], worker_database: Database
) -> None:
    await _seed(ada)
    eve: Actor = await register("eve")
    await _post(eve, "/api/v1/companies", {"name": "Eve Co"})
    await _cycle(worker_database)
    ada_ids = set(_ids((await _get(ada))["items"]))
    eve_body = await _get(eve)
    assert ada_ids and not ada_ids & set(_ids(eve_body["items"]))
    assert all(i["company_name"] != "Acme" for i in eve_body["items"])
    # Filtering eve's request by one of ada's users returns nothing of ada's.
    assert (await _get(eve, owner_user_id=ada.user_id))["items"] == []


async def test_requires_companies_opportunities_and_signals_read(
    ada: Actor, monkeypatch: pytest.MonkeyPatch
) -> None:
    real = OrganizationContext.can

    def no_signals(self: OrganizationContext, permission: Permission) -> bool:
        return permission is not Permission.SIGNALS_READ and real(self, permission)

    monkeypatch.setattr(OrganizationContext, "can", no_signals)
    response = await ada.get(ACTIONS)
    assert response.status_code == 403, response.text


# --- performance -------------------------------------------------------------------------------


async def test_two_statements_per_request_whatever_the_page_size(
    ada: Actor, app_database: Database, worker_database: Database
) -> None:
    await _seed(ada)
    await _cycle(worker_database)
    counts = []
    for size in (2, 100):
        with _statements(app_database) as seen:
            response = await ada.get(ACTIONS, params={"page_size": size})
            assert response.status_code == 200
        counts.append(sum(1 for sql in seen if "summary" in sql))
    assert counts == [2, 2]  # the page + total / not_computed; never per item
