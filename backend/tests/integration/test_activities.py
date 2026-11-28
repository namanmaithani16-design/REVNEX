"""Activities (Sprint 4B) end to end.

Real PostgreSQL with the API as the restricted role ``revnex_app`` (RLS on).
Cross-tenant attempts also live in test_tenant_isolation.py / test_rls.py.
Synthetic data only.
"""

import uuid
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from app.db.session import Database
from app.modules.activities.models import Activity
from app.modules.audit.models import AuditEvent
from app.modules.leads import service as lead_service
from tests.integration.conftest import Actor

BASE = "/api/v1/activities"
PAST = "2026-11-20T10:00:00+00:00"


async def _post(actor: Actor, path: str, **body: Any) -> dict[str, Any]:
    response = await actor.post(path, json=body)
    assert response.status_code == 201, response.text
    data: dict[str, Any] = response.json()
    return data


async def _activity(actor: Actor, **body: Any) -> dict[str, Any]:
    payload = {"activity_type": "note", "title": "Note", "occurred_at": PAST, **body}
    return await _post(actor, BASE, **payload)


async def _company(actor: Actor, name: str) -> dict[str, Any]:
    return await _post(actor, "/api/v1/companies", name=name, domain=f"{name.lower()}.com")


async def _audit(database: Database, org: str, event_type: str) -> list[AuditEvent]:
    async with database.session_factory() as session:
        rows = await session.scalars(
            select(AuditEvent)
            .where(
                AuditEvent.organization_id == uuid.UUID(org), AuditEvent.event_type == event_type
            )
            .order_by(AuditEvent.created_at, AuditEvent.id)
        )
        return list(rows)


# --- CRUD for all four types --------------------------------------------------------------


async def test_crud_for_every_activity_type(
    register: Callable[..., Any], database: Database
) -> None:
    ada: Actor = await register("ada")
    assert ada.organization_id
    call = await _activity(
        ada,
        activity_type="call",
        title="  Discovery call  ",
        direction="outbound",
        duration_minutes=30,
        description="Talked budget: CONFIDENTIAL-42",
    )
    meeting = await _activity(ada, activity_type="meeting", title="Demo", duration_minutes=60)
    email = await _activity(ada, activity_type="email", title="Follow-up", direction="inbound")
    note = await _activity(ada, activity_type="note", title="Remember the CFO")
    assert call["title"] == "Discovery call"  # trimmed
    assert (call["direction"], call["duration_minutes"]) == ("outbound", 30)
    for created in (call, meeting, email, note):
        assert created["source"] == "manual" and created["integration_connection_id"] is None
        assert created["owner_user_id"] == ada.user_id
        assert created["created_by_user_id"] == created["updated_by_user_id"] == ada.user_id
        assert created["is_scheduled"] is False
        assert created["occurred_at"].startswith("2026-11-20T10:00:00")
        fetched = await ada.get(f"{BASE}/{created['id']}")
        assert fetched.status_code == 200 and fetched.json() == created

    updated = await ada.patch(f"{BASE}/{call['id']}", json={"title": "Discovery call (done)"})
    assert updated.status_code == 200 and updated.json()["title"] == "Discovery call (done)"
    assert (await ada.delete(f"{BASE}/{note['id']}")).status_code == 204
    assert (await ada.get(f"{BASE}/{note['id']}")).status_code == 404

    # Audit: identifiers, type and field names only, never titles or descriptions.
    created_events = await _audit(database, ada.organization_id, "activity.created")
    assert len(created_events) == 4
    assert created_events[0].event_metadata == {"activity_type": "call", "source": "manual"}
    updates = await _audit(database, ada.organization_id, "activity.updated")
    assert updates[0].event_metadata == {"changed_fields": ["title"], "activity_type": "call"}
    assert len(await _audit(database, ada.organization_id, "activity.deleted")) == 1
    for event in created_events + updates:
        assert "CONFIDENTIAL" not in str(event.event_metadata)
        assert "Discovery" not in str(event.event_metadata)


@pytest.mark.parametrize(
    ("payload", "fragment"),
    [
        ({"activity_type": "note", "direction": "inbound"}, "direction is only allowed"),
        ({"activity_type": "meeting", "direction": "outbound"}, "direction is only allowed"),
        ({"activity_type": "email", "duration_minutes": 5}, "duration_minutes is only allowed"),
        ({"activity_type": "note", "duration_minutes": 5}, "duration_minutes is only allowed"),
        ({"activity_type": "call", "duration_minutes": 1441}, "duration_minutes"),
        ({"activity_type": "call", "duration_minutes": -1}, "duration_minutes"),
        ({"activity_type": "call", "direction": "sideways"}, "direction"),
        ({"activity_type": "sms"}, "activity_type"),
        ({"title": ""}, "title"),
        ({"occurred_at": "2026-11-20T10:00:00"}, "timezone"),  # naive: refused
    ],
)
async def test_invalid_activities_are_rejected(
    register: Callable[..., Any], payload: dict[str, Any], fragment: str
) -> None:
    ada: Actor = await register("ada")
    body = {"activity_type": "call", "title": "X", "occurred_at": PAST, **payload}
    response = await ada.post(BASE, json=body)
    assert response.status_code == 422, response.text
    assert fragment in response.text


async def test_manual_api_never_creates_crm_activities(register: Callable[..., Any]) -> None:
    ada: Actor = await register("ada")
    created = await _activity(ada, source="hubspot", integration_connection_id=str(uuid.uuid4()))
    assert created["source"] == "manual" and created["integration_connection_id"] is None


async def test_update_validates_the_combined_result(register: Callable[..., Any]) -> None:
    ada: Actor = await register("ada")
    call = await _activity(ada, activity_type="call", direction="inbound", duration_minutes=10)
    url = f"{BASE}/{call['id']}"
    to_note = await ada.patch(url, json={"activity_type": "note"})
    assert to_note.status_code == 422 and to_note.json()["error"]["code"] == "invalid_activity"
    cleared = await ada.patch(
        url, json={"activity_type": "note", "direction": None, "duration_minutes": None}
    )
    assert cleared.status_code == 200 and cleared.json()["activity_type"] == "note"
    for field in ("activity_type", "title", "occurred_at"):
        assert (await ada.patch(url, json={field: None})).status_code == 422, field


async def test_future_activities_are_marked_scheduled(register: Callable[..., Any]) -> None:
    ada: Actor = await register("ada")
    later = (datetime.now(UTC) + timedelta(days=2)).isoformat()
    meeting = await _activity(ada, activity_type="meeting", title="QBR", occurred_at=later)
    assert meeting["is_scheduled"] is True
    past = await ada.get(BASE, params={"occurred_to": datetime.now(UTC).isoformat()})
    assert meeting["id"] not in {i["id"] for i in past.json()["items"]}


# --- associations: company inference and consistency --------------------------------------


async def test_company_is_inferred_only_when_unambiguous(register: Callable[..., Any]) -> None:
    ada: Actor = await register("ada")
    acme = await _company(ada, "Acme")
    globex = await _company(ada, "Globex")
    contact = await _post(
        ada, "/api/v1/contacts", first_name="Ada", last_name="L", company_id=acme["id"]
    )
    loose = await _post(ada, "/api/v1/contacts", first_name="No", last_name="Company")
    lead = await _post(
        ada,
        "/api/v1/leads",
        first_name="Lee",
        last_name="L",
        source="website",
        company_id=acme["id"],
    )
    acme_deal = await _post(ada, "/api/v1/opportunities", name="Acme deal", company_id=acme["id"])
    globex_deal = await _post(
        ada, "/api/v1/opportunities", name="Globex deal", company_id=globex["id"]
    )

    inferred = await _activity(ada, contact_id=contact["id"])
    assert inferred["company_id"] == acme["id"]
    agreeing = await _activity(
        ada, contact_id=contact["id"], lead_id=lead["id"], opportunity_id=acme_deal["id"]
    )
    assert agreeing["company_id"] == acme["id"]
    assert (await _activity(ada, contact_id=loose["id"]))["company_id"] is None
    explicit = await _activity(ada, company_id=acme["id"], contact_id=contact["id"])
    assert explicit["company_id"] == acme["id"]

    for body in (
        {"contact_id": contact["id"], "opportunity_id": globex_deal["id"]},  # ambiguous
        {"company_id": globex["id"], "contact_id": contact["id"]},  # explicit mismatch
    ):
        response = await ada.post(
            BASE, json={"activity_type": "note", "title": "X", "occurred_at": PAST, **body}
        )
        assert response.status_code == 422, body
        assert response.json()["error"]["code"] == "inconsistent_associations"

    # Changing links re-validates; an unrelated edit does not.
    moved = await ada.patch(f"{BASE}/{inferred['id']}", json={"opportunity_id": globex_deal["id"]})
    assert moved.status_code == 422
    retitled = await ada.patch(f"{BASE}/{inferred['id']}", json={"title": "Still fine"})
    assert retitled.status_code == 200


async def test_deleting_linked_records_keeps_activities(
    register: Callable[..., Any], database: Database
) -> None:
    ada: Actor = await register("ada")
    assert ada.organization_id
    acme = await _company(ada, "Acme")
    contact = await _post(
        ada, "/api/v1/contacts", first_name="Ada", last_name="L", company_id=acme["id"]
    )
    lead = await _post(ada, "/api/v1/leads", first_name="Lee", last_name="L", source="website")
    deal = await _post(ada, "/api/v1/opportunities", name="Deal", company_id=acme["id"])
    activity = await _activity(
        ada, contact_id=contact["id"], lead_id=lead["id"], opportunity_id=deal["id"]
    )
    url = f"{BASE}/{activity['id']}"
    for path, field, event in (
        (f"/api/v1/opportunities/{deal['id']}", "opportunity_id", "opportunity.deleted"),
        (f"/api/v1/leads/{lead['id']}", "lead_id", "lead.deleted"),
        (f"/api/v1/contacts/{contact['id']}", "contact_id", "contact.deleted"),
        (f"/api/v1/companies/{acme['id']}", "company_id", "company.deleted"),
    ):
        assert (await ada.delete(path)).status_code == 204, path
        current = (await ada.get(url)).json()
        assert current[field] is None, field  # unlinked...
        events = await _audit(database, ada.organization_id, event)
        assert events[-1].event_metadata["activities_unlinked"] == 1, event
    assert (await ada.get(url)).status_code == 200  # ...but the history is kept
    assert (await ada.get(BASE)).json()["total"] == 1


# --- lead conversion -------------------------------------------------------------------------


async def test_lead_conversion_carries_activities_to_contact_and_company(
    register: Callable[..., Any], database: Database
) -> None:
    ada: Actor = await register("ada")
    assert ada.organization_id
    other = await _post(ada, "/api/v1/contacts", first_name="Other", last_name="Person")
    lead = await _post(
        ada,
        "/api/v1/leads",
        first_name="Lee",
        last_name="Lead",
        source="website",
        email="lee@prospect.com",
    )
    plain = await _activity(ada, lead_id=lead["id"], title="First call")
    already = await _activity(ada, lead_id=lead["id"], contact_id=other["id"], title="Linked")
    elsewhere = await _company(ada, "Elsewhere")
    with_company = await _activity(
        ada, lead_id=lead["id"], company_id=elsewhere["id"], title="Company set"
    )
    converted = await ada.post(
        f"/api/v1/leads/{lead['id']}/convert", json={"create_company": {"name": "Prospect Co"}}
    )
    assert converted.status_code == 200, converted.text
    contact_id = converted.json()["contact"]["id"]
    company_id = converted.json()["company"]["id"]
    after_plain = (await ada.get(f"{BASE}/{plain['id']}")).json()
    assert after_plain["id"] == plain["id"] and after_plain["title"] == "First call"
    assert (after_plain["contact_id"], after_plain["company_id"]) == (contact_id, company_id)
    assert after_plain["lead_id"] == lead["id"]  # the lead link stays (history)
    after_linked = (await ada.get(f"{BASE}/{already['id']}")).json()
    assert after_linked["contact_id"] == other["id"]  # an existing link is never overwritten
    assert after_linked["company_id"] == company_id  # only the empty one is filled
    after_company = (await ada.get(f"{BASE}/{with_company['id']}")).json()
    assert after_company["company_id"] == elsewhere["id"]  # kept
    assert after_company["contact_id"] == contact_id  # filled
    # The audit event counts exactly the activities that changed (all three).
    converted_events = await _audit(database, ada.organization_id, "lead.converted")
    assert converted_events[-1].event_metadata["activities_linked"] == 3


async def test_failed_conversion_leaves_activities_untouched(
    register: Callable[..., Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    ada: Actor = await register("ada")
    lead = await _post(ada, "/api/v1/leads", first_name="Lee", last_name="L", source="website")
    activity = await _activity(ada, lead_id=lead["id"])
    real = lead_service.record_event

    def boom(*args: Any, **kwargs: Any) -> None:
        if kwargs.get("resource_type") == "lead":
            raise RuntimeError("simulated failure after the activities were linked")
        real(*args, **kwargs)

    monkeypatch.setattr(lead_service, "record_event", boom)
    failed = await ada.post(f"/api/v1/leads/{lead['id']}/convert", json={})
    assert failed.status_code == 500
    monkeypatch.undo()
    after = (await ada.get(f"{BASE}/{activity['id']}")).json()
    assert after["contact_id"] is None and after["company_id"] is None  # rolled back
    assert (await ada.get(f"/api/v1/leads/{lead['id']}")).json()["status"] == "new"
    assert (await ada.get("/api/v1/contacts")).json()["total"] == 0


# --- permissions -----------------------------------------------------------------------------


async def test_own_versus_any_permissions(
    register: Callable[..., Any], add_member: Callable[..., Any]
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

    mine = await member.post(
        BASE, json={"activity_type": "call", "title": "Mine", "occurred_at": PAST}, org=org
    )
    assert mine.status_code == 201
    mine_url = f"{BASE}/{mine.json()['id']}"
    theirs = await _activity(owner, title="Owner's")
    theirs_url = f"{BASE}/{theirs['id']}"

    assert (await member.get(BASE, org=org)).json()["total"] == 2  # all members can read
    assert (await member.patch(mine_url, json={"title": "Mine 2"}, org=org)).status_code == 200
    assert (await member.patch(theirs_url, json={"title": "X"}, org=org)).status_code == 403
    assert (await member.delete(theirs_url, org=org)).status_code == 403
    assign = await member.patch(mine_url, json={"owner_user_id": other.user_id}, org=org)
    assert assign.status_code == 403  # assigning someone else needs records:assign
    # Managers can edit and delete anyone's; members delete their own.
    assert (await manager.patch(theirs_url, json={"title": "Y"}, org=org)).status_code == 200
    assert (await member.delete(mine_url, org=org)).status_code == 204
    assert (await manager.delete(theirs_url, org=org)).status_code == 204


async def test_owner_rules_and_member_removal(
    register: Callable[..., Any], add_member: Callable[..., Any]
) -> None:
    owner: Actor = await register("ada")
    manager: Actor = await register("mike")
    stranger: Actor = await register("sam")
    membership = await add_member(owner, manager, "manager")
    assigned = await _activity(owner, owner_user_id=manager.user_id)
    assert assigned["owner_user_id"] == manager.user_id
    foreign = await owner.post(
        BASE,
        json={
            "activity_type": "note",
            "title": "X",
            "occurred_at": PAST,
            "owner_user_id": stranger.user_id,
        },
    )
    assert foreign.status_code == 422 and foreign.json()["error"]["details"] == {
        "field": "owner_user_id"
    }
    org = owner.organization_id
    assert (
        await owner.delete(f"/api/v1/organizations/{org}/members/{membership}")
    ).status_code == 204
    assert (await owner.get(f"{BASE}/{assigned['id']}")).json()["owner_user_id"] is None


# --- timeline: pagination, filters, search ---------------------------------------------------


async def test_timeline_pagination_filters_and_search(
    register: Callable[..., Any], add_member: Callable[..., Any]
) -> None:
    ada: Actor = await register("ada")
    mike: Actor = await register("mike")
    await add_member(ada, mike, "manager")
    acme = await _company(ada, "Acme")
    contact = await _post(
        ada, "/api/v1/contacts", first_name="C", last_name="D", company_id=acme["id"]
    )
    lead = await _post(ada, "/api/v1/leads", first_name="L", last_name="M", source="website")
    deal = await _post(ada, "/api/v1/opportunities", name="Deal")
    start = datetime(2026, 11, 1, 9, 0, tzinfo=UTC)
    specs = [
        ("call", "Kickoff call", None, {"contact_id": contact["id"]}),
        ("email", "Pricing email", "Discount of 15% offered", {"company_id": acme["id"]}),
        ("meeting", "Demo meeting", None, {"opportunity_id": deal["id"]}),
        ("note", "Lead note", "100_percent sure", {"lead_id": lead["id"]}),
        ("call", "Follow-up call", None, {"owner_user_id": mike.user_id}),
    ]
    ids = []
    for i, (kind, title, description, extra) in enumerate(specs):
        created = await _activity(
            ada,
            activity_type=kind,
            title=title,
            description=description,
            occurred_at=(start + timedelta(days=i)).isoformat(),
            **extra,
        )
        ids.append(created["id"])

    async def titles(**params: Any) -> list[str]:
        response = await ada.get(BASE, params=params)
        assert response.status_code == 200, response.text
        return [item["title"] for item in response.json()["items"]]

    assert (await titles())[0] == "Follow-up call"  # newest first by default
    assert (await titles(sort="occurred_at"))[0] == "Kickoff call"
    page = await ada.get(BASE, params={"page": 2, "page_size": 2})
    assert page.json()["total"] == 5 and len(page.json()["items"]) == 2
    assert await titles(activity_type=["call"]) == ["Follow-up call", "Kickoff call"]
    assert len(await titles(activity_type=["call", "email"])) == 3
    assert await titles(owner_user_id=mike.user_id) == ["Follow-up call"]
    assert set(await titles(company_id=acme["id"])) == {"Kickoff call", "Pricing email"}
    assert await titles(contact_id=contact["id"]) == ["Kickoff call"]
    assert await titles(lead_id=lead["id"]) == ["Lead note"]
    assert await titles(opportunity_id=deal["id"]) == ["Demo meeting"]
    assert len(await titles(source="manual")) == 5 and await titles(source="hubspot") == []
    window = await titles(
        occurred_from=(start + timedelta(days=1)).isoformat(),
        occurred_to=(start + timedelta(days=2)).isoformat(),
    )
    assert window == ["Demo meeting", "Pricing email"]
    assert await titles(q="pricing") == ["Pricing email"]  # title, case-insensitive
    assert await titles(q="15%") == ["Pricing email"]  # description; % is literal
    assert await titles(q="100_") == ["Lead note"]  # _ is literal too
    assert await titles(q="%") == ["Pricing email"]
    naive = await ada.get(BASE, params={"occurred_from": "2026-11-01T00:00:00"})
    assert naive.status_code == 422  # dates must carry a timezone


# --- database constraints (below the API) ----------------------------------------------------


@pytest.mark.parametrize(
    ("values", "constraint"),
    [
        ({"activity_type": "sms"}, "ck_activities_type_valid"),
        ({"direction": "inbound"}, "ck_activities_direction_valid"),  # a note
        ({"duration_minutes": 5}, "ck_activities_duration_valid"),  # a note
        ({"source": "hubspot"}, "ck_activities_source_matches_connection"),
    ],
)
async def test_database_constraints(
    register: Callable[..., Any], database: Database, values: dict[str, Any], constraint: str
) -> None:
    ada: Actor = await register("ada")
    assert ada.organization_id
    base = {"activity_type": "note", "title": "x", "occurred_at": datetime.now(UTC)}
    async with database.session_factory() as session:
        session.add(Activity(organization_id=uuid.UUID(ada.organization_id), **(base | values)))
        with pytest.raises(IntegrityError, match=constraint):
            await session.flush()


async def test_database_rejects_cross_tenant_links(
    register: Callable[..., Any], database: Database
) -> None:
    a: Actor = await register("ada")
    b: Actor = await register("bob")
    assert a.organization_id
    b_company = await _company(b, "Bco")
    b_lead = await _post(b, "/api/v1/leads", first_name="L", last_name="M", source="website")
    for values, constraint in (
        ({"company_id": uuid.UUID(b_company["id"])}, "fk_activities_company_same_org"),
        ({"lead_id": uuid.UUID(b_lead["id"])}, "fk_activities_lead_same_org"),
        ({"owner_user_id": uuid.UUID(b.user_id)}, "fk_activities_owner_is_member"),
    ):
        async with database.session_factory() as session:
            session.add(
                Activity(
                    organization_id=uuid.UUID(a.organization_id),
                    activity_type="note",
                    title="x",
                    occurred_at=datetime.now(UTC),
                    **values,
                )
            )
            with pytest.raises(IntegrityError, match=constraint):
                await session.flush()
