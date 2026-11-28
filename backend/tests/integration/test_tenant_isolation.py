"""Tenant isolation: Organization A can never see or touch Organization B's data.

Two independent organizations are created, each with an owner, a company, a
contact, a lead, an opportunity and an activity. User A then tries every kind
of cross-tenant access with B's real record ids. Each attempt must fail, and
B's data must be unchanged.
"""

import uuid
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

import pytest
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from app.db.session import Database
from app.modules.contacts.models import Contact
from app.modules.leads.models import Lead
from tests.integration.conftest import Actor


@dataclass
class Tenant:
    owner: Actor
    org: str
    company: dict[str, Any]
    contact: dict[str, Any]
    lead: dict[str, Any]
    opportunity: dict[str, Any]
    activity: dict[str, Any]


async def _tenant(register: Callable[..., Any], name: str) -> Tenant:
    owner: Actor = await register(name, organization_name=f"Org {name.upper()}")
    company = await owner.post(
        "/api/v1/companies",
        json={"name": f"{name} Industries", "domain": f"{name}-industries.com", "industry": "SaaS"},
    )
    assert company.status_code == 201, company.text
    contact = await owner.post(
        "/api/v1/contacts",
        json={
            "first_name": "Casey",
            "last_name": name.capitalize(),
            "email": f"casey@{name}-industries.com",
            "company_id": company.json()["id"],
        },
    )
    assert contact.status_code == 201, contact.text
    lead = await owner.post(
        "/api/v1/leads",
        json={
            "first_name": "Lee",
            "last_name": name.capitalize(),
            "email": f"lee@{name}-prospect.com",
            "source": "website",
        },
    )
    assert lead.status_code == 201, lead.text
    opportunity = await owner.post(
        "/api/v1/opportunities",
        json={
            "name": f"{name} expansion",
            "company_id": company.json()["id"],
            "contact_id": contact.json()["id"],
            "amount": "1000",
            "currency": "USD",
        },
    )
    assert opportunity.status_code == 201, opportunity.text
    activity = await owner.post(
        "/api/v1/activities",
        json={
            "activity_type": "call",
            "title": f"Intro call with {name}",
            "occurred_at": "2026-11-20T10:00:00+00:00",
            "contact_id": contact.json()["id"],
        },
    )
    assert activity.status_code == 201, activity.text
    assert owner.organization_id is not None
    return Tenant(
        owner,
        owner.organization_id,
        company.json(),
        contact.json(),
        lead.json(),
        opportunity.json(),
        activity.json(),
    )


@pytest.fixture
async def tenants(register: Callable[..., Any]) -> tuple[Tenant, Tenant]:
    return await _tenant(register, "alpha"), await _tenant(register, "beta")


async def test_lists_only_show_own_organization(tenants: tuple[Tenant, Tenant]) -> None:
    a, b = tenants
    for resource, key in (
        ("companies", "company"),
        ("contacts", "contact"),
        ("leads", "lead"),
        ("opportunities", "opportunity"),
        ("activities", "activity"),
    ):
        listed = await a.owner.get(f"/api/v1/{resource}")
        assert listed.status_code == 200
        ids = {item["id"] for item in listed.json()["items"]}
        assert ids == {getattr(a, key)["id"]}, resource
        assert getattr(b, key)["id"] not in ids
        assert listed.json()["total"] == 1
    # Search cannot reach across tenants either.
    search = await a.owner.get("/api/v1/companies", params={"q": "beta"})
    assert search.json()["items"] == []


async def test_cannot_use_another_organization_id_in_the_header(
    tenants: tuple[Tenant, Tenant],
) -> None:
    a, b = tenants
    for resource in (
        "companies",
        "contacts",
        "leads",
        "opportunities",
        "activities",
        "dashboard/summary",
    ):
        response = await a.owner.get(f"/api/v1/{resource}", org=b.org)
        # 404, not 403: A cannot even learn that B's organization exists.
        assert response.status_code == 404, resource
        assert response.json()["error"]["message"] == "Organization not found."
    for url in (
        f"/api/v1/organizations/{b.org}",
        f"/api/v1/organizations/{b.org}/members",
        f"/api/v1/organizations/{b.org}/audit-events",
    ):
        assert (await a.owner.get(url)).status_code == 404, url
    patch = await a.owner.patch(f"/api/v1/organizations/{b.org}", json={"name": "Hacked"})
    assert patch.status_code == 404
    invite = await a.owner.post(
        f"/api/v1/organizations/{b.org}/members", json={"email": a.owner.email}
    )
    assert invite.status_code == 404
    # Random, non-existent organization ids look exactly the same.
    random_org = await a.owner.get("/api/v1/companies", org=str(uuid.uuid4()))
    assert random_org.status_code == 404


async def test_cannot_read_update_or_delete_known_record_ids(
    tenants: tuple[Tenant, Tenant],
) -> None:
    a, b = tenants
    targets = {
        "companies": (b.company["id"], {"name": "Hacked"}),
        "contacts": (b.contact["id"], {"first_name": "Hacked"}),
        "leads": (b.lead["id"], {"first_name": "Hacked"}),
        "opportunities": (b.opportunity["id"], {"name": "Hacked"}),
        "activities": (b.activity["id"], {"title": "Hacked"}),
    }
    for resource, (record_id, change) in targets.items():
        url = f"/api/v1/{resource}/{record_id}"
        assert (await a.owner.get(url)).status_code == 404, f"GET {resource}"
        assert (await a.owner.patch(url, json=change)).status_code == 404, f"PATCH {resource}"
        assert (await a.owner.delete(url)).status_code == 404, f"DELETE {resource}"
    convert = await a.owner.post(f"/api/v1/leads/{b.lead['id']}/convert", json={})
    assert convert.status_code == 404

    # B's records are untouched.
    for resource, (record_id, change) in targets.items():
        current = await b.owner.get(f"/api/v1/{resource}/{record_id}")
        assert current.status_code == 200
        field = next(iter(change))
        assert current.json()[field] != "Hacked"
    lead = await b.owner.get(f"/api/v1/leads/{b.lead['id']}")
    assert lead.json()["status"] == "new"


async def test_cannot_link_records_to_another_organizations_records(
    tenants: tuple[Tenant, Tenant],
) -> None:
    a, b = tenants
    # Contact pointing at B's company.
    contact = await a.owner.post(
        "/api/v1/contacts",
        json={"first_name": "X", "last_name": "Y", "company_id": b.company["id"]},
    )
    assert contact.status_code == 422
    assert contact.json()["error"]["code"] == "invalid_reference"
    # Same message as for an id that does not exist at all (no probing).
    assert contact.json()["error"]["message"] == "Company not found in this organization."
    moved = await a.owner.patch(
        f"/api/v1/contacts/{a.contact['id']}", json={"company_id": b.company["id"]}
    )
    assert moved.status_code == 422
    # Lead pointing at B's company / contact.
    for field, value in (("company_id", b.company["id"]), ("contact_id", b.contact["id"])):
        lead = await a.owner.post(
            "/api/v1/leads",
            json={"first_name": "X", "last_name": "Y", "source": "other", field: value},
        )
        assert lead.status_code == 422, field
    # Assigning a record to a user who is not a member of this organization.
    foreign_owner = await a.owner.post(
        "/api/v1/leads",
        json={
            "first_name": "X",
            "last_name": "Y",
            "source": "other",
            "owner_user_id": b.owner.user_id,
        },
    )
    assert foreign_owner.status_code == 422
    assert foreign_owner.json()["error"]["details"] == {"field": "owner_user_id"}
    # Opportunities pointing at B's company / contact / member, created or moved.
    for field, value in (
        ("company_id", b.company["id"]),
        ("contact_id", b.contact["id"]),
        ("owner_user_id", b.owner.user_id),
    ):
        created = await a.owner.post("/api/v1/opportunities", json={"name": "X", field: value})
        assert created.status_code == 422, field
        assert created.json()["error"]["details"] == {"field": field}
        moved = await a.owner.patch(
            f"/api/v1/opportunities/{a.opportunity['id']}", json={field: value}
        )
        assert moved.status_code == 422, field
    # Activities pointing at B's company / contact / lead / opportunity / member.
    for field, value in (
        ("company_id", b.company["id"]),
        ("contact_id", b.contact["id"]),
        ("lead_id", b.lead["id"]),
        ("opportunity_id", b.opportunity["id"]),
        ("owner_user_id", b.owner.user_id),
    ):
        logged = await a.owner.post(
            "/api/v1/activities",
            json={
                "activity_type": "note",
                "title": "X",
                "occurred_at": "2026-11-20T10:00:00Z",
                field: value,
            },
        )
        assert logged.status_code == 422, field
        assert logged.json()["error"]["details"] == {"field": field}
        relinked = await a.owner.patch(
            f"/api/v1/activities/{a.activity['id']}", json={field: value}
        )
        assert relinked.status_code == 422, field
    # A company's account owner must be a member of THIS organization too.
    company_owner = await a.owner.patch(
        f"/api/v1/companies/{a.company['id']}", json={"owner_user_id": b.owner.user_id}
    )
    assert company_owner.status_code == 422


async def test_cannot_convert_lead_using_cross_tenant_records(
    tenants: tuple[Tenant, Tenant], database: Database
) -> None:
    a, b = tenants
    lead_url = f"/api/v1/leads/{a.lead['id']}/convert"
    with_b_company = await a.owner.post(lead_url, json={"company_id": b.company["id"]})
    assert with_b_company.status_code == 422
    with_b_contact = await a.owner.post(lead_url, json={"contact_id": b.contact["id"]})
    assert with_b_contact.status_code == 422

    # Failed conversions changed nothing (the transaction rolled back).
    lead = await a.owner.get(f"/api/v1/leads/{a.lead['id']}")
    assert lead.json()["status"] == "new"
    assert lead.json()["contact_id"] is None
    contacts = await a.owner.get("/api/v1/contacts")
    assert contacts.json()["total"] == 1


async def test_database_rejects_cross_tenant_links_even_without_the_api(
    tenants: tuple[Tenant, Tenant], database: Database
) -> None:
    """Defense in depth: even code that skipped the service checks could not
    link A's contact to B's company, because the composite foreign key
    (organization_id, company_id) -> companies(organization_id, id) fails."""
    a, b = tenants
    async with database.session_factory() as session:
        session.add(
            Contact(
                organization_id=uuid.UUID(a.org),
                company_id=uuid.UUID(b.company["id"]),
                first_name="Sneaky",
                last_name="Insert",
            )
        )
        with pytest.raises(IntegrityError, match="fk_contacts_company_same_org"):
            await session.flush()
        await session.rollback()

        session.add(
            Lead(
                organization_id=uuid.UUID(a.org),
                owner_user_id=uuid.UUID(b.owner.user_id),
                first_name="Sneaky",
                last_name="Owner",
                source="other",
            )
        )
        with pytest.raises(IntegrityError, match="fk_leads_owner_is_member"):
            await session.flush()
        await session.rollback()

        # B's contact was not modified by any of the attempts above.
        contact = await session.scalar(
            select(Contact).where(Contact.id == uuid.UUID(b.contact["id"]))
        )
        assert contact is not None and contact.organization_id == uuid.UUID(b.org)


async def test_dashboard_counts_are_per_organization(tenants: tuple[Tenant, Tenant]) -> None:
    a, b = tenants
    await b.owner.post("/api/v1/companies", json={"name": "Second B company"})
    summary_a = (await a.owner.get("/api/v1/dashboard/summary")).json()
    summary_b = (await b.owner.get("/api/v1/dashboard/summary")).json()
    assert summary_a["companies_total"] == 1
    assert summary_b["companies_total"] == 2
    assert summary_a["contacts_total"] == summary_b["contacts_total"] == 1
    assert summary_a["leads_open"] == 1


async def test_switching_organizations_changes_accessible_data(
    tenants: tuple[Tenant, Tenant], add_member: Callable[..., Any]
) -> None:
    a, b = tenants
    # B invites A's owner into Org B as a member.
    await add_member(b.owner, a.owner, "member")

    in_a = await a.owner.get("/api/v1/companies", org=a.org)
    in_b = await a.owner.get("/api/v1/companies", org=b.org)
    assert [c["id"] for c in in_a.json()["items"]] == [a.company["id"]]
    assert [c["id"] for c in in_b.json()["items"]] == [b.company["id"]]

    # The role follows the organization: owner in A, only member in B.
    delete_in_b = await a.owner.delete(f"/api/v1/companies/{b.company['id']}", org=b.org)
    assert delete_in_b.status_code == 403
    # A record id from org B is still invisible when acting in org A.
    assert (await a.owner.get(f"/api/v1/companies/{b.company['id']}", org=a.org)).status_code == 404

    memberships = {
        m["organization_id"]: m["role"]
        for m in (await a.owner.get("/api/v1/auth/me")).json()["memberships"]
    }
    assert memberships == {a.org: "owner", b.org: "member"}


async def test_cross_tenant_membership_ids_are_not_found(
    tenants: tuple[Tenant, Tenant], add_member: Callable[..., Any], register: Callable[..., Any]
) -> None:
    a, b = tenants
    helper: Actor = await register("helper")
    b_membership = await add_member(b.owner, helper, "member")
    # A tries to change/remove B's membership via A's own organization path.
    patch = await a.owner.patch(
        f"/api/v1/organizations/{a.org}/members/{b_membership}", json={"role": "admin"}
    )
    assert patch.status_code == 404
    delete = await a.owner.delete(f"/api/v1/organizations/{a.org}/members/{b_membership}")
    assert delete.status_code == 404
