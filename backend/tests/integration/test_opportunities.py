"""Opportunities (Sprint 4A-1) and the company account owner, end to end.

Real PostgreSQL with the API running as the restricted role ``revnex_app``
(RLS enforced). Cross-tenant attempts live in test_tenant_isolation.py and
test_rls.py; this file covers the business rules, RBAC, audit and integrity.
"""

import uuid
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any

import pytest
from sqlalchemy import select, text
from sqlalchemy.exc import IntegrityError

from app.db.session import Database
from app.modules.audit.models import AuditEvent
from app.modules.opportunities.models import Opportunity
from tests.integration.conftest import Actor

BASE = "/api/v1/opportunities"


async def _company(actor: Actor, name: str = "Initech", **extra: Any) -> dict[str, Any]:
    response = await actor.post(
        "/api/v1/companies", json={"name": name, "domain": f"{name.lower()}.com", **extra}
    )
    assert response.status_code == 201, response.text
    body: dict[str, Any] = response.json()
    return body


async def _contact(actor: Actor, company_id: str | None = None) -> dict[str, Any]:
    response = await actor.post(
        "/api/v1/contacts",
        json={"first_name": "Peter", "last_name": "Gibbons", "company_id": company_id},
    )
    assert response.status_code == 201, response.text
    body: dict[str, Any] = response.json()
    return body


async def _opportunity(actor: Actor, **fields: Any) -> dict[str, Any]:
    response = await actor.post(BASE, json={"name": "Expansion", **fields})
    assert response.status_code == 201, response.text
    body: dict[str, Any] = response.json()
    return body


async def _audit(database: Database, organization_id: str, event_type: str) -> list[AuditEvent]:
    async with database.session_factory() as session:
        rows = await session.scalars(
            select(AuditEvent)
            .where(
                AuditEvent.organization_id == uuid.UUID(organization_id),
                AuditEvent.event_type == event_type,
            )
            .order_by(AuditEvent.created_at, AuditEvent.id)
        )
        return list(rows)


# --- create / read --------------------------------------------------------------------------


async def test_create_and_read_a_manual_opportunity(
    register: Callable[..., Any], database: Database
) -> None:
    ada: Actor = await register("ada")
    assert ada.organization_id
    company = await _company(ada)
    contact = await _contact(ada, company["id"])
    created = await _opportunity(
        ada,
        name="  Initech renewal  ",
        company_id=company["id"],
        contact_id=contact["id"],
        stage="Negotiation",
        amount="48000.50",
        currency="eur",
        probability="60",
        expected_close_date="2027-03-31",
        description="Three-year renewal",
    )
    assert created["name"] == "Initech renewal"  # trimmed
    assert created["status"] == "open" and created["actual_close_date"] is None
    assert created["currency"] == "EUR"  # normalized
    assert created["amount"] == "48000.50" and created["probability"] == "60.00"
    assert created["source"] == "manual" and created["integration_connection_id"] is None
    assert created["owner_user_id"] == ada.user_id  # defaults to the creator
    assert created["created_by_user_id"] == ada.user_id

    fetched = await ada.get(f"{BASE}/{created['id']}")
    assert fetched.status_code == 200 and fetched.json() == created
    events = await _audit(database, ada.organization_id, "opportunity.created")
    assert len(events) == 1 and events[0].resource_id == uuid.UUID(created["id"])
    assert events[0].event_metadata == {"status": "open", "source": "manual"}


@pytest.mark.parametrize(
    ("payload", "fragment"),
    [
        ({"name": ""}, "name"),
        ({"amount": "100"}, "currency is required"),
        ({"amount": "-1", "currency": "USD"}, "amount"),
        ({"probability": "101"}, "probability"),
        ({"currency": "dollars"}, "currency"),
        ({"actual_close_date": "2026-01-01"}, "open opportunity"),
        ({"status": "pending"}, "status"),
        ({"source": "hubspot"}, None),  # ignored: API-created rows are always manual
    ],
)
async def test_create_validates_input(
    register: Callable[..., Any], payload: dict[str, Any], fragment: str | None
) -> None:
    ada: Actor = await register("ada")
    response = await ada.post(BASE, json={"name": "Deal", **payload})
    if fragment is None:
        assert response.status_code == 201 and response.json()["source"] == "manual"
        return
    assert response.status_code == 422, response.text
    assert fragment in response.text


async def test_closed_on_creation_records_a_close_date(register: Callable[..., Any]) -> None:
    ada: Actor = await register("ada")
    won = await _opportunity(ada, status="won", amount="10", currency="USD")
    assert won["actual_close_date"] == datetime.now(UTC).date().isoformat()
    lost = await _opportunity(ada, status="lost", actual_close_date="2026-10-01")
    assert lost["actual_close_date"] == "2026-10-01"


# --- update: status transitions, consistency, audit -----------------------------------------


async def test_status_transitions_keep_close_dates_consistent(
    register: Callable[..., Any], database: Database
) -> None:
    ada: Actor = await register("ada")
    assert ada.organization_id
    deal = await _opportunity(ada, amount="500", currency="USD")
    url = f"{BASE}/{deal['id']}"

    won = await ada.patch(url, json={"status": "won"})
    assert won.status_code == 200
    assert won.json()["actual_close_date"] == datetime.now(UTC).date().isoformat()
    reopened = await ada.patch(url, json={"status": "open"})
    assert reopened.json()["status"] == "open" and reopened.json()["actual_close_date"] is None
    dated = await ada.patch(url, json={"status": "lost", "actual_close_date": "2026-09-30"})
    assert dated.json()["actual_close_date"] == "2026-09-30"

    # The combined result is validated, not just the fields that were sent.
    bad_open = await ada.patch(url, json={"status": "open", "actual_close_date": "2026-01-01"})
    assert bad_open.status_code == 422
    assert bad_open.json()["error"]["code"] == "invalid_opportunity"
    no_currency = await ada.patch(url, json={"currency": None})
    assert no_currency.status_code == 422 and "currency is required" in no_currency.text
    for field in ("name", "status"):
        assert (await ada.patch(url, json={field: None})).status_code == 422, field

    unchanged = await ada.patch(url, json={"stage": None})  # already null: no change
    assert unchanged.status_code == 200
    updates = await _audit(database, ada.organization_id, "opportunity.updated")
    assert [sorted(e.event_metadata["changed_fields"]) for e in updates] == [
        ["actual_close_date", "status"],
        ["actual_close_date", "status"],
        ["actual_close_date", "status"],
    ]


# --- list: filters, search, sort, pagination ------------------------------------------------


async def test_list_filters_search_sort_and_paginate(register: Callable[..., Any]) -> None:
    ada: Actor = await register("ada")
    acme = await _company(ada, "Acme")
    globex = await _company(ada, "Globex")
    await _opportunity(
        ada,
        name="Acme A",
        company_id=acme["id"],
        amount="300",
        currency="USD",
        expected_close_date="2027-02-01",
    )
    await _opportunity(
        ada,
        name="Acme B",
        company_id=acme["id"],
        status="won",
        amount="100",
        currency="USD",
    )
    await _opportunity(
        ada,
        name="Globex pilot",
        company_id=globex["id"],
        amount="200",
        currency="GBP",
        expected_close_date="2027-01-01",
    )

    async def names(**params: Any) -> list[str]:
        response = await ada.get(BASE, params=params)
        assert response.status_code == 200, response.text
        return [item["name"] for item in response.json()["items"]]

    assert await names(company_id=acme["id"], sort="name") == ["Acme A", "Acme B"]
    assert await names(status="won") == ["Acme B"]
    assert await names(q="glob") == ["Globex pilot"]
    assert await names(source="manual", sort="-amount") == ["Acme A", "Globex pilot", "Acme B"]
    assert await names(owner_user_id=ada.user_id, sort="name") == [
        "Acme A",
        "Acme B",
        "Globex pilot",
    ]
    assert (await names(sort="expected_close_date"))[:2] == ["Globex pilot", "Acme A"]
    page = await ada.get(BASE, params={"page": 2, "page_size": 2, "sort": "name"})
    assert page.json()["total"] == 3 and [i["name"] for i in page.json()["items"]] == [
        "Globex pilot"
    ]
    assert (await ada.get(BASE, params={"sort": "probability"})).status_code == 422


# --- RBAC: members edit their own, managers any; managers delete ----------------------------


async def test_role_based_access(
    register: Callable[..., Any], add_member: Callable[..., Any], database: Database
) -> None:
    owner: Actor = await register("ada")
    manager: Actor = await register("mike")
    member: Actor = await register("mo")
    other: Actor = await register("mia")
    await add_member(owner, manager, "manager")
    await add_member(owner, member, "member")
    await add_member(owner, other, "member")
    org = owner.organization_id
    assert org

    mine = await member.post(BASE, json={"name": "Mo's deal"}, org=org)
    assert mine.status_code == 201
    mine_url = f"{BASE}/{mine.json()['id']}"
    theirs = await _opportunity(owner, name="Owner's deal")
    theirs_url = f"{BASE}/{theirs['id']}"

    assert (await member.get(BASE, org=org)).json()["total"] == 2  # everyone can read
    assert (await member.patch(mine_url, json={"stage": "Demo"}, org=org)).status_code == 200
    denied = await member.patch(theirs_url, json={"stage": "Demo"}, org=org)
    assert denied.status_code == 403
    # Assigning to someone else needs records:assign (managers and up).
    assign = await member.patch(mine_url, json={"owner_user_id": other.user_id}, org=org)
    assert assign.status_code == 403
    assert (await member.delete(mine_url, org=org)).status_code == 403
    # Managers may edit anyone's and delete.
    assert (await manager.patch(theirs_url, json={"stage": "Proposal"}, org=org)).status_code == 200
    reassigned = await manager.patch(mine_url, json={"owner_user_id": other.user_id}, org=org)
    assert reassigned.status_code == 200 and reassigned.json()["owner_user_id"] == other.user_id
    assert (await manager.delete(mine_url, org=org)).status_code == 204
    assert (await manager.get(mine_url, org=org)).status_code == 404
    deleted = await _audit(database, org, "opportunity.deleted")
    assert len(deleted) == 1 and deleted[0].actor_user_id == uuid.UUID(manager.user_id)


# --- links and owners must be valid in this organization ------------------------------------


async def test_links_and_owner_are_validated(register: Callable[..., Any]) -> None:
    ada: Actor = await register("ada")
    stranger: Actor = await register("sam")  # another organization
    foreign_company = await _company(stranger, "Foreign")
    for payload, field in (
        ({"company_id": str(uuid.uuid4())}, "company_id"),
        ({"company_id": foreign_company["id"]}, "company_id"),
        ({"contact_id": str(uuid.uuid4())}, "contact_id"),
        ({"owner_user_id": stranger.user_id}, "owner_user_id"),
    ):
        response = await ada.post(BASE, json={"name": "X", **payload})
        assert response.status_code == 422, payload
        assert response.json()["error"]["details"] == {"field": field}
    unowned = await _opportunity(ada, owner_user_id=None)
    assert unowned["owner_user_id"] is None


# --- related records: deleting keeps opportunities, unlinks them ---------------------------


async def test_deleting_company_or_contact_unlinks_but_keeps_opportunities(
    register: Callable[..., Any], database: Database
) -> None:
    ada: Actor = await register("ada")
    assert ada.organization_id
    company = await _company(ada)
    contact = await _contact(ada, company["id"])
    deal = await _opportunity(ada, company_id=company["id"], contact_id=contact["id"])

    assert (await ada.delete(f"/api/v1/contacts/{contact['id']}")).status_code == 204
    after_contact = (await ada.get(f"{BASE}/{deal['id']}")).json()
    assert after_contact["contact_id"] is None and after_contact["company_id"] == company["id"]
    assert (await ada.delete(f"/api/v1/companies/{company['id']}")).status_code == 204
    after_company = (await ada.get(f"{BASE}/{deal['id']}")).json()
    assert after_company["company_id"] is None
    company_deleted = await _audit(database, ada.organization_id, "company.deleted")
    assert company_deleted[0].event_metadata["opportunities_unlinked"] == 1
    contact_deleted = await _audit(database, ada.organization_id, "contact.deleted")
    assert contact_deleted[0].event_metadata["opportunities_unlinked"] == 1


# --- company account owner ------------------------------------------------------------------


async def test_company_owner_is_optional_validated_and_filterable(
    register: Callable[..., Any], add_member: Callable[..., Any], database: Database
) -> None:
    owner: Actor = await register("ada")
    manager: Actor = await register("mike")
    stranger: Actor = await register("sam")
    await add_member(owner, manager, "manager")
    org = owner.organization_id
    assert org

    plain = await _company(owner, "Plain")
    assert plain["owner_user_id"] is None  # existing behaviour: no default owner
    owned = await _company(owner, "Owned", owner_user_id=manager.user_id)
    assert owned["owner_user_id"] == manager.user_id
    foreign = await owner.post(
        "/api/v1/companies", json={"name": "Bad", "owner_user_id": stranger.user_id}
    )
    assert foreign.status_code == 422 and foreign.json()["error"]["details"] == {
        "field": "owner_user_id"
    }
    listed = await owner.get("/api/v1/companies", params={"owner_user_id": manager.user_id})
    assert [c["name"] for c in listed.json()["items"]] == ["Owned"]

    claimed = await manager.patch(
        f"/api/v1/companies/{plain['id']}", json={"owner_user_id": manager.user_id}, org=org
    )
    assert claimed.status_code == 200 and claimed.json()["owner_user_id"] == manager.user_id
    updated = await _audit(database, org, "company.updated")
    assert updated[-1].event_metadata == {"changed_fields": ["owner_user_id"]}
    cleared = await owner.patch(f"/api/v1/companies/{plain['id']}", json={"owner_user_id": None})
    assert cleared.json()["owner_user_id"] is None


async def test_removing_a_member_unassigns_their_companies_and_opportunities(
    register: Callable[..., Any], add_member: Callable[..., Any]
) -> None:
    owner: Actor = await register("ada")
    manager: Actor = await register("mike")
    membership_id = await add_member(owner, manager, "manager")
    org = owner.organization_id
    company = await _company(owner, "Owned", owner_user_id=manager.user_id)
    deal = await _opportunity(owner, owner_user_id=manager.user_id, company_id=company["id"])
    removed = await owner.delete(f"/api/v1/organizations/{org}/members/{membership_id}")
    assert removed.status_code == 204, removed.text
    assert (await owner.get(f"/api/v1/companies/{company['id']}")).json()["owner_user_id"] is None
    assert (await owner.get(f"{BASE}/{deal['id']}")).json()["owner_user_id"] is None


# --- database constraints (defense in depth, below the API) --------------------------------


@pytest.mark.parametrize(
    ("values", "constraint"),
    [
        ({"status": "pending"}, "ck_opportunities_status_valid"),
        ({"amount": -5}, "ck_opportunities_amount_positive"),
        ({"probability": 150}, "ck_opportunities_probability_range"),
        ({"currency": "usd"}, "ck_opportunities_currency_format"),
        ({"actual_close_date": datetime(2026, 1, 1).date()}, "ck_opportunities_open_has_no"),
        ({"source": "hubspot"}, "ck_opportunities_source_matches_connection"),
        # Fails source_valid (and source_matches_connection): either name is fine.
        ({"source": "pipedrive"}, "ck_opportunities_source_"),
    ],
)
async def test_database_constraints(
    register: Callable[..., Any], database: Database, values: dict[str, Any], constraint: str
) -> None:
    ada: Actor = await register("ada")
    assert ada.organization_id
    async with database.session_factory() as session:
        session.add(Opportunity(organization_id=uuid.UUID(ada.organization_id), name="x", **values))
        with pytest.raises(IntegrityError, match=constraint):
            await session.flush()


async def test_database_rejects_cross_tenant_links_and_owners(
    register: Callable[..., Any], database: Database
) -> None:
    a: Actor = await register("ada")
    b: Actor = await register("bob")
    assert a.organization_id and b.organization_id
    b_company = await _company(b, "Bco")
    b_contact = await _contact(b, b_company["id"])
    for values, constraint in (
        ({"company_id": uuid.UUID(b_company["id"])}, "fk_opportunities_company_same_org"),
        ({"contact_id": uuid.UUID(b_contact["id"])}, "fk_opportunities_contact_same_org"),
        ({"owner_user_id": uuid.UUID(b.user_id)}, "fk_opportunities_owner_is_member"),
    ):
        async with database.session_factory() as session:
            session.add(
                Opportunity(organization_id=uuid.UUID(a.organization_id), name="x", **values)
            )
            with pytest.raises(IntegrityError, match=constraint):
                await session.flush()
    a_company = await _company(a, "Aco")
    async with database.engine.connect() as connection:
        with pytest.raises(IntegrityError, match="fk_companies_owner_is_member"):
            await connection.execute(
                text("UPDATE companies SET owner_user_id = :u WHERE id = :c"),
                {"u": b.user_id, "c": a_company["id"]},
            )
