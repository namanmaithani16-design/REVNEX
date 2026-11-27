"""Companies, contacts and leads: CRUD, validation, search, filters, conversion."""

from collections.abc import Callable
from typing import Any

import pytest
from sqlalchemy import func, select

from app.db.session import Database
from app.modules.audit.models import AuditEvent
from app.modules.companies.models import Company
from app.modules.contacts.models import Contact
from tests.integration.conftest import Actor


@pytest.fixture
async def ada(register: Callable[..., Any]) -> Actor:
    actor: Actor = await register("ada")
    return actor


async def _count(database: Database, model: type[Any]) -> int:
    async with database.session_factory() as session:
        return int(await session.scalar(select(func.count()).select_from(model)) or 0)


# --- companies -------------------------------------------------------------------


async def test_company_crud(ada: Actor, database: Database) -> None:
    created = await ada.post(
        "/api/v1/companies",
        json={
            "name": "Acme",
            "website": "https://www.acme.com/about",
            "employee_count": 250,
            "annual_revenue": "1250000.50",
            "country": "us",
            "lifecycle_stage": "customer",
            "linkedin_url": "https://www.linkedin.com/company/acme",
        },
    )
    assert created.status_code == 201, created.text
    company = created.json()
    assert company["domain"] == "acme.com"  # derived from the website and normalized
    assert company["annual_revenue"] == "1250000.50"  # exact decimal, never a float
    assert company["annual_revenue_currency"] == "USD"
    assert company["created_by_user_id"] == ada.user_id
    url = f"/api/v1/companies/{company['id']}"

    assert (await ada.get(url)).json()["name"] == "Acme"
    updated = await ada.patch(
        url, json={"name": "Acme Corp", "industry": "Manufacturing", "city": ""}
    )
    assert updated.status_code == 200
    assert updated.json()["name"] == "Acme Corp" and updated.json()["city"] is None
    assert updated.json()["updated_at"] >= company["updated_at"]

    assert (await ada.delete(url)).status_code == 204
    assert (await ada.get(url)).status_code == 404
    async with database.session_factory() as session:
        events = list(
            await session.scalars(
                select(AuditEvent.event_type).where(AuditEvent.resource_type == "company")
            )
        )
    assert sorted(events) == ["company.created", "company.deleted", "company.updated"]


async def test_company_domain_is_unique_per_organization_only(
    ada: Actor, register: Callable[..., Any]
) -> None:
    first = await ada.post("/api/v1/companies", json={"name": "Acme", "domain": "acme.com"})
    duplicate = await ada.post(
        "/api/v1/companies", json={"name": "Acme 2", "domain": "WWW.ACME.COM"}
    )
    assert duplicate.status_code == 409
    assert duplicate.json()["error"]["code"] == "duplicate_company_domain"
    assert duplicate.json()["error"]["details"]["existing_company_id"] == first.json()["id"]
    # Updating another company onto the same domain is also rejected.
    other = await ada.post("/api/v1/companies", json={"name": "Other"})
    clash = await ada.patch(f"/api/v1/companies/{other.json()['id']}", json={"domain": "acme.com"})
    assert clash.status_code == 409
    # Many companies may have no domain at all.
    assert (await ada.post("/api/v1/companies", json={"name": "No domain 1"})).status_code == 201
    assert (await ada.post("/api/v1/companies", json={"name": "No domain 2"})).status_code == 201
    # A different organization may use the same domain.
    bob: Actor = await register("bob")
    assert (
        await bob.post("/api/v1/companies", json={"name": "Acme", "domain": "acme.com"})
    ).status_code == 201


async def test_company_validation(ada: Actor) -> None:
    for body in (
        {},
        {"name": ""},
        {"name": "X", "domain": "not a domain"},
        {"name": "X", "employee_count": -5},
        {"name": "X", "lifecycle_stage": "unicorn"},
        {"name": "X", "website": "javascript:alert(1)"},
    ):
        response = await ada.post("/api/v1/companies", json=body)
        assert response.status_code == 422, body
        assert response.json()["error"]["code"] == "validation_error"


async def test_company_list_pagination_search_filters_and_sorting(ada: Actor) -> None:
    rows = [
        ("Alpha Analytics", "alpha.io", "SaaS", "US", "customer"),
        ("Beta Bakery", "beta.com", "Food", "IN", "prospect"),
        ("Gamma Gears", "gamma.de", "Manufacturing", "DE", "prospect"),
        ("Delta Data", "deltadata.io", "saas", "US", "former_customer"),
        ("50% Off Store", None, "Retail", "GB", "prospect"),
    ]
    for name, domain, industry, country, stage in rows:
        response = await ada.post(
            "/api/v1/companies",
            json={
                "name": name,
                "domain": domain,
                "industry": industry,
                "country": country,
                "lifecycle_stage": stage,
            },
        )
        assert response.status_code == 201, response.text

    async def names(**params: Any) -> list[str]:
        response = await ada.get("/api/v1/companies", params=params)
        assert response.status_code == 200, response.text
        return [c["name"] for c in response.json()["items"]]

    page1 = (await ada.get("/api/v1/companies", params={"page": 1, "page_size": 2})).json()
    page3 = (await ada.get("/api/v1/companies", params={"page": 3, "page_size": 2})).json()
    assert page1["total"] == 5 and len(page1["items"]) == 2 and page1["page"] == 1
    assert len(page3["items"]) == 1
    assert await names() == sorted(r[0] for r in rows)  # default: name ascending
    assert (await names(sort="-name"))[0] == "Gamma Gears"
    assert await names(q="data") == ["Delta Data"]
    assert await names(q=".io") == ["Alpha Analytics", "Delta Data"]  # matches domain
    assert await names(q="%") == ["50% Off Store"]  # wildcard is matched literally
    assert await names(industry="SAAS") == ["Alpha Analytics", "Delta Data"]
    assert await names(country="in") == ["Beta Bakery"]
    assert await names(lifecycle_stage="prospect", country="DE") == ["Gamma Gears"]
    assert (await ada.get("/api/v1/companies", params={"page_size": 101})).status_code == 422
    assert (await ada.get("/api/v1/companies", params={"sort": "password"})).status_code == 422


async def test_deleting_a_company_keeps_but_unlinks_its_contacts_and_leads(ada: Actor) -> None:
    company = (await ada.post("/api/v1/companies", json={"name": "Acme"})).json()
    contact = (
        await ada.post(
            "/api/v1/contacts",
            json={"first_name": "C", "last_name": "D", "company_id": company["id"]},
        )
    ).json()
    lead = (
        await ada.post(
            "/api/v1/leads",
            json={
                "first_name": "L",
                "last_name": "M",
                "source": "website",
                "company_id": company["id"],
            },
        )
    ).json()
    assert (await ada.delete(f"/api/v1/companies/{company['id']}")).status_code == 204
    assert (await ada.get(f"/api/v1/contacts/{contact['id']}")).json()["company_id"] is None
    assert (await ada.get(f"/api/v1/leads/{lead['id']}")).json()["company_id"] is None


# --- contacts --------------------------------------------------------------------


async def test_contact_crud_search_and_filters(ada: Actor) -> None:
    acme = (await ada.post("/api/v1/companies", json={"name": "Acme"})).json()
    created = await ada.post(
        "/api/v1/contacts",
        json={
            "first_name": "Grace",
            "last_name": "Hopper",
            "email": " Grace@Navy.MIL ",
            "phone": "+1 (555) 010-2000",
            "company_id": acme["id"],
            "job_title": "Admiral",
        },
    )
    assert created.status_code == 201, created.text
    grace = created.json()
    assert grace["email"] == "grace@navy.mil"
    assert grace["owner_user_id"] == ada.user_id
    await ada.post("/api/v1/contacts", json={"first_name": "Alan", "last_name": "Turing"})

    async def names(**params: Any) -> list[str]:
        items = (await ada.get("/api/v1/contacts", params=params)).json()["items"]
        return [f"{c['first_name']} {c['last_name']}" for c in items]

    assert await names() == ["Grace Hopper", "Alan Turing"]  # by last name
    assert await names(q="grace hop") == ["Grace Hopper"]  # full-name search
    assert await names(q="NAVY.mil") == ["Grace Hopper"]  # email search
    assert await names(company_id=acme["id"]) == ["Grace Hopper"]
    assert await names(owner_user_id=ada.user_id, sort="-last_name") == [
        "Alan Turing",
        "Grace Hopper",
    ]

    url = f"/api/v1/contacts/{grace['id']}"
    patched = await ada.patch(url, json={"department": "Computing", "company_id": None})
    assert patched.status_code == 200 and patched.json()["company_id"] is None
    assert (await ada.delete(url)).status_code == 204
    assert (await ada.get(url)).status_code == 404


async def test_contact_email_unique_per_organization(ada: Actor) -> None:
    first = await ada.post(
        "/api/v1/contacts", json={"first_name": "A", "last_name": "B", "email": "x@y.com"}
    )
    dup = await ada.post(
        "/api/v1/contacts", json={"first_name": "C", "last_name": "D", "email": "X@Y.com"}
    )
    assert dup.status_code == 409
    assert dup.json()["error"]["details"]["existing_contact_id"] == first.json()["id"]
    # Contacts without an email are fine.
    assert (
        await ada.post("/api/v1/contacts", json={"first_name": "E", "last_name": "F"})
    ).status_code == 201
    assert (
        await ada.post("/api/v1/contacts", json={"first_name": "G", "last_name": "H", "email": ""})
    ).status_code == 201


async def test_contact_validation(ada: Actor) -> None:
    for body in (
        {"first_name": "A"},
        {"first_name": "A", "last_name": "B", "email": "not-an-email"},
        {"first_name": "A", "last_name": "B", "phone": "call me maybe"},
        {"first_name": "A", "last_name": "B", "company_id": "not-a-uuid"},
        {"first_name": "A", "last_name": "B", "linkedin_url": "https://evil.example/in/x"},
    ):
        assert (await ada.post("/api/v1/contacts", json=body)).status_code == 422, body


# --- leads -----------------------------------------------------------------------


async def test_lead_crud_filters_and_status_rules(ada: Actor) -> None:
    created = await ada.post(
        "/api/v1/leads",
        json={
            "first_name": "Lin",
            "last_name": "Clark",
            "email": "lin@prospect.io",
            "company_name": "Prospect IO",
            "source": "linkedin",
            "rating": "hot",
            "notes": "Met at the conference",
        },
    )
    assert created.status_code == 201, created.text
    lead = created.json()
    assert lead["status"] == "new" and lead["created_by_user_id"] == ada.user_id
    await ada.post(
        "/api/v1/leads", json={"first_name": "Sam", "last_name": "Ito", "source": "referral"}
    )

    async def last_names(**params: Any) -> list[str]:
        response = await ada.get("/api/v1/leads", params=params)
        assert response.status_code == 200, response.text
        return [item["last_name"] for item in response.json()["items"]]

    assert await last_names(source="linkedin") == ["Clark"]
    assert await last_names(rating="hot") == ["Clark"]
    assert await last_names(q="prospect io") == ["Clark"]  # company name search
    assert await last_names(owner_user_id=ada.user_id, sort="last_name") == ["Clark", "Ito"]
    assert await last_names(status="qualified") == []
    assert (await ada.get("/api/v1/leads", params={"source": "tv"})).status_code == 422

    url = f"/api/v1/leads/{lead['id']}"
    assert (await ada.patch(url, json={"status": "qualified"})).json()["status"] == "qualified"
    assert await last_names(status="qualified") == ["Clark"]
    # "converted" can only be reached through the convert endpoint.
    assert (await ada.patch(url, json={"status": "converted"})).status_code == 422
    assert (await ada.delete(url)).status_code == 204


# --- conversion ------------------------------------------------------------------


async def _lead(ada: Actor, **fields: Any) -> dict[str, Any]:
    body = {
        "first_name": "Lin",
        "last_name": "Clark",
        "email": "lin@prospect.io",
        "source": "website",
        **fields,
    }
    response = await ada.post("/api/v1/leads", json=body)
    assert response.status_code == 201, response.text
    result: dict[str, Any] = response.json()
    return result


async def test_convert_lead_creates_contact_and_company(ada: Actor, database: Database) -> None:
    lead = await _lead(ada, phone="+44 20 7946 0000", job_title="CTO")
    response = await ada.post(
        f"/api/v1/leads/{lead['id']}/convert",
        json={"create_company": {"name": "Prospect IO", "website": "https://prospect.io"}},
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["created_contact"] is True and body["created_company"] is True
    assert body["company"]["domain"] == "prospect.io"
    assert body["contact"]["email"] == "lin@prospect.io"
    assert body["contact"]["job_title"] == "CTO"
    assert body["contact"]["company_id"] == body["company"]["id"]
    converted = body["lead"]
    assert converted["status"] == "converted"
    assert converted["converted_at"] and converted["converted_by_user_id"] == ada.user_id
    assert (converted["contact_id"], converted["company_id"]) == (
        body["contact"]["id"],
        body["company"]["id"],
    )
    # The lead is kept (not deleted) after conversion.
    assert (await ada.get(f"/api/v1/leads/{lead['id']}")).status_code == 200
    again = await ada.post(f"/api/v1/leads/{lead['id']}/convert", json={})
    assert again.status_code == 409
    assert again.json()["error"]["code"] == "lead_already_converted"
    async with database.session_factory() as session:
        event = await session.scalar(
            select(AuditEvent).where(AuditEvent.event_type == "lead.converted")
        )
        assert event is not None and event.event_metadata["created_company"] is True


async def test_convert_lead_links_existing_records(ada: Actor, database: Database) -> None:
    company = (await ada.post("/api/v1/companies", json={"name": "Acme"})).json()
    contact = (
        await ada.post(
            "/api/v1/contacts",
            json={"first_name": "Lin", "last_name": "Clark", "email": "other@x.com"},
        )
    ).json()
    lead = await _lead(ada)
    response = await ada.post(
        f"/api/v1/leads/{lead['id']}/convert",
        json={"contact_id": contact["id"], "company_id": company["id"]},
    )
    assert response.status_code == 200, response.text
    assert response.json()["created_contact"] is False
    assert response.json()["created_company"] is False
    assert await _count(database, Contact) == 1
    assert await _count(database, Company) == 1


async def test_conversion_never_silently_merges_duplicates(ada: Actor, database: Database) -> None:
    existing_contact = (
        await ada.post(
            "/api/v1/contacts",
            json={"first_name": "Lin", "last_name": "C", "email": "lin@prospect.io"},
        )
    ).json()
    lead = await _lead(ada)
    dup_contact = await ada.post(f"/api/v1/leads/{lead['id']}/convert", json={})
    assert dup_contact.status_code == 409
    assert dup_contact.json()["error"]["code"] == "duplicate_contact_email"
    assert dup_contact.json()["error"]["details"]["existing_contact_id"] == existing_contact["id"]

    existing_company = (
        await ada.post("/api/v1/companies", json={"name": "P", "domain": "prospect.io"})
    ).json()
    dup_company = await ada.post(
        f"/api/v1/leads/{lead['id']}/convert",
        json={
            "contact_id": existing_contact["id"],
            "create_company": {"name": "Prospect", "domain": "prospect.io"},
        },
    )
    assert dup_company.status_code == 409
    assert dup_company.json()["error"]["details"]["existing_company_id"] == existing_company["id"]

    # The caller then chooses explicitly, and conversion succeeds.
    ok = await ada.post(
        f"/api/v1/leads/{lead['id']}/convert",
        json={"contact_id": existing_contact["id"], "company_id": existing_company["id"]},
    )
    assert ok.status_code == 200
    assert await _count(database, Contact) == 1
    assert await _count(database, Company) == 1


async def test_conversion_is_atomic(ada: Actor, database: Database) -> None:
    """A failure after the company was created must roll the company back too."""
    await ada.post(
        "/api/v1/contacts", json={"first_name": "Lin", "last_name": "C", "email": "lin@prospect.io"}
    )
    lead = await _lead(ada)
    response = await ada.post(
        f"/api/v1/leads/{lead['id']}/convert", json={"create_company": {"name": "Brand New Co"}}
    )
    assert response.status_code == 409  # duplicate contact, detected after the company step
    assert await _count(database, Company) == 0
    assert (await ada.get(f"/api/v1/leads/{lead['id']}")).json()["status"] == "new"


async def test_disqualified_lead_cannot_be_converted(ada: Actor) -> None:
    lead = await _lead(ada, status="disqualified")
    response = await ada.post(f"/api/v1/leads/{lead['id']}/convert", json={})
    assert response.status_code == 409
    assert response.json()["error"]["code"] == "lead_disqualified"


async def test_conversion_keeps_the_leads_existing_company(ada: Actor) -> None:
    company = (await ada.post("/api/v1/companies", json={"name": "Acme"})).json()
    lead = await _lead(ada, company_id=company["id"])
    body = (await ada.post(f"/api/v1/leads/{lead['id']}/convert", json={})).json()
    assert body["company"]["id"] == company["id"]
    assert body["contact"]["company_id"] == company["id"]


async def test_deleting_a_contact_keeps_converted_lead_history(ada: Actor) -> None:
    lead = await _lead(ada)
    body = (await ada.post(f"/api/v1/leads/{lead['id']}/convert", json={})).json()
    assert (await ada.delete(f"/api/v1/contacts/{body['contact']['id']}")).status_code == 204
    after = (await ada.get(f"/api/v1/leads/{lead['id']}")).json()
    assert after["status"] == "converted" and after["contact_id"] is None
    assert after["converted_at"] is not None
