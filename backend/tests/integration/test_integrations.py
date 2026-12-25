"""Integrations end to end: OAuth, encryption, sync worker, ingestion, webhooks,
tenant isolation. Real PostgreSQL (API as revnex_app under RLS), real Redis
streams, real worker code; ONLY the CRM APIs are mocked (tests/fake_crm.py).
"""

import asyncio
import dataclasses
import json
import os
import uuid
from collections.abc import AsyncIterator, Callable
from datetime import UTC, datetime, timedelta
from typing import Any
from urllib.parse import parse_qs, urlsplit

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from redis.asyncio import Redis
from sqlalchemy import select, text, update
from sqlalchemy.exc import DBAPIError

from app.core.config import Settings
from app.db.repository import is_data_error
from app.db.session import Database
from app.db.tenancy import set_current_organization
from app.modules.audit.models import AuditEvent
from app.modules.companies.models import Company
from app.modules.contacts.models import Contact
from app.modules.integrations.credentials import get_access, get_connection, load_credential
from app.modules.integrations.crypto import generate_key
from app.modules.integrations.jobs import IntegrationRuntime
from app.modules.integrations.models import (
    ExternalObject,
    ExternalRecordMapping,
    IntegrationConnection,
    IntegrationCredential,
    SyncCursor,
    SyncJob,
    WebhookEvent,
)
from app.modules.integrations.queue import STREAM
from app.modules.integrations.runtime import build_runtime
from app.modules.integrations.sync import CURSOR_OVERLAP, JobResult, run_sync_job
from app.modules.integrations.webhooks import hubspot_signature
from app.modules.integrations.worker import IntegrationWorker
from app.modules.leads.models import Lead
from app.modules.opportunities.models import Opportunity
from tests.conftest import make_settings
from tests.fake_crm import SF_INSTANCE, FakeCRM, salesforce_outbound_message, sf_stamp
from tests.integration.conftest import Actor

WEBHOOK_URL = "https://api.example.com/api/v1/webhooks/hubspot"
SF_WEBHOOK_BASE = "https://api.example.com/api/v1/webhooks/salesforce"
OVERRIDES: dict[str, Any] = {
    "hubspot_client_id": "hs-client",
    "hubspot_client_secret": "hs-secret",
    "salesforce_client_id": "sf-client",
    "salesforce_client_secret": "sf-secret",
    "integration_encryption_keys": f"v1:{generate_key()}",
    "hubspot_webhook_target_url": WEBHOOK_URL,
    "salesforce_webhook_base_url": SF_WEBHOOK_BASE,
    "sync_retry_base_seconds": 1,
    "sync_retry_max_seconds": 5,
    "sync_lease_seconds": 30,
    "sync_max_attempts": 3,
    "database_connect_timeout_seconds": 10.0,
}
BASE = "/api/v1/integrations"


# --- fixtures ---


@pytest.fixture
def crm() -> FakeCRM:
    return FakeCRM()


@pytest.fixture
async def redis_client() -> AsyncIterator[Redis]:
    url = os.environ.get("REVNEX_TEST_REDIS_URL")
    if not url:
        pytest.skip("REVNEX_TEST_REDIS_URL is not set")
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
def settings(test_app_database_url: str) -> Settings:
    return make_settings(database_url=test_app_database_url, **OVERRIDES)


@pytest.fixture
async def runtime(
    settings: Settings, crm: FakeCRM, redis_client: Redis
) -> AsyncIterator[IntegrationRuntime]:
    http = crm.client()
    built, _ = build_runtime(settings, redis_client, http=http)
    assert built.queue is not None
    await built.queue.ensure_group()
    try:
        yield built
    finally:
        await http.aclose()


@pytest.fixture
def app(make_app: Callable[..., FastAPI], runtime: IntegrationRuntime) -> FastAPI:
    """Overrides the default app: every API client in this module uses integrations."""
    return make_app(integrations=runtime, **OVERRIDES)


@pytest.fixture
def worker(app_database: Database, runtime: IntegrationRuntime) -> IntegrationWorker:
    return IntegrationWorker(app_database, runtime, worker_id="test-worker", concurrency=1)


async def drain(worker: IntegrationWorker, rounds: int = 20) -> list[str | None]:
    """Process everything currently in the stream (like a running worker would)."""
    results: list[str | None] = []
    for _ in range(rounds):
        messages = await worker.queue.read("test-consumer", block_ms=20, count=50)
        if not messages:
            break
        for message in messages:
            results.append(await worker.handle_and_ack(message))
    return results


async def connect_hubspot(actor: Actor, crm: FakeCRM, *, code: str = "good-code") -> dict[str, Any]:
    crm.hubspot.valid_codes.add(code)
    started = await actor.post(f"{BASE}/hubspot/connect", json={"connection_name": "Main HubSpot"})
    assert started.status_code == 200, started.text
    state = parse_qs(urlsplit(started.json()["authorization_url"]).query)["state"][0]
    done = await actor.post(f"{BASE}/hubspot/callback", json={"code": code, "state": state})
    assert done.status_code == 201, done.text
    body: dict[str, Any] = done.json()
    return body


def seed_hubspot(crm: FakeCRM, when: datetime | None = None) -> None:
    now = when or datetime.now(UTC) - timedelta(hours=1)
    crm.hubspot.put(
        "companies",
        "c1",
        now,
        name="Acme",
        domain="acme.com",
        industry="COMPUTER_SOFTWARE",
        numberofemployees="120",
        country="US",
        website="acme.com",
    )
    crm.hubspot.put("companies", "c2", now, name="Globex", domain="globex.com")
    crm.hubspot.put(
        "contacts",
        "p1",
        now,
        firstname="Ada",
        lastname="Lovelace",
        email="ADA@acme.com",
        jobtitle="CTO",
        associatedcompanyid="c1",
    )
    crm.hubspot.put(
        "contacts",
        "p2",
        now,
        firstname="Grace",
        lastname="Hopper",
        email="grace@globex.com",
        associatedcompanyid="c2",
    )
    crm.hubspot.put(
        "deals",
        "d1",
        now,
        _company="c1",
        dealname="Acme renewal",
        amount="12000.50",
        dealstage="contractsent",
        pipeline="default",
        deal_currency_code="USD",
    )


async def sync(
    actor: Actor, connection_id: str, worker: IntegrationWorker, **body: Any
) -> list[dict[str, Any]]:
    response = await actor.post(f"{BASE}/{connection_id}/sync", json=body or {"sync_type": "full"})
    assert response.status_code == 202, response.text
    await drain(worker)
    jobs = await actor.get(f"{BASE}/{connection_id}/sync-jobs")
    items: list[dict[str, Any]] = jobs.json()["items"]
    return items


async def count(database: Database, model: type[Any], organization_id: str) -> int:
    async with database.session_factory() as session:
        rows = await session.scalars(
            select(model).where(model.organization_id == uuid.UUID(organization_id))
        )
        return len(list(rows))


# --- providers / configuration --------------------------------------------------------------


async def test_providers_and_honest_not_configured_state(
    register: Callable[..., Any], make_app: Callable[..., FastAPI]
) -> None:
    ada: Actor = await register("ada")
    providers = (await ada.get(f"{BASE}/providers")).json()
    assert {p["key"]: p["configured"] for p in providers} == {"hubspot": True, "salesforce": True}
    hubspot = next(p for p in providers if p["key"] == "hubspot")
    assert hubspot["supports_webhooks"] and hubspot["encryption_configured"]
    # Sprint 4A-2: deals are imported as opportunities (no longer "staged").
    assert [o["maps_to"] for o in hubspot["objects"]] == ["company", "contact", "opportunity"]

    # Same user against a server WITHOUT provider credentials or encryption keys.
    plain = AsyncClient(transport=ASGITransport(app=make_app()), base_url="http://testserver")
    async with plain:
        headers = ada.headers()
        listed = (await plain.get(f"{BASE}/providers", headers=headers)).json()
        assert all(not p["configured"] and not p["encryption_configured"] for p in listed)
        refused = await plain.post(f"{BASE}/hubspot/connect", json={}, headers=headers)
        assert refused.status_code == 503
        assert refused.json()["error"]["code"] == "integration_not_configured"
        unknown = await plain.post(f"{BASE}/pipedrive/connect", json={}, headers=headers)
        assert unknown.status_code == 404


# --- OAuth ---


async def test_oauth_connect_stores_only_encrypted_tokens(
    register: Callable[..., Any], crm: FakeCRM, database: Database
) -> None:
    ada: Actor = await register("ada")
    started = await ada.post(f"{BASE}/hubspot/connect", json={})
    url = started.json()["authorization_url"]
    query = parse_qs(urlsplit(url).query)
    assert query["redirect_uri"] == ["http://localhost:5173/integrations/oauth/callback"]
    assert len(query["state"][0]) >= 43

    connection = await connect_hubspot(ada, crm)
    assert connection["status"] == "connected"
    assert connection["external_account_id"] == "12345"
    assert connection["external_account_name"] == "acme.hubspot.com"
    assert connection["connection_name"] == "Main HubSpot"
    text_body = json.dumps(connection)
    assert "hs-access" not in text_body and "hs-refresh" not in text_body

    async with database.session_factory() as session:
        credential = await session.scalar(select(IntegrationCredential))
        assert credential is not None
        assert b"hs-access" not in credential.encrypted_access_token
        assert credential.encrypted_refresh_token is not None
        assert b"hs-refresh" not in credential.encrypted_refresh_token
        assert credential.encryption_key_version == "v1"
        assert credential.token_expires_at is not None
        states = list(
            await session.execute(text("SELECT state_hash, used_at FROM integration_oauth_states"))
        )
        assert all(len(row[0]) == 64 for row in states)  # only hashes are stored
        assert sum(row[1] is not None for row in states) == 1  # the completed flow is burned

    # Nothing secret anywhere in the API.
    for path in ("", f"/{connection['id']}", f"/{connection['id']}/events"):
        assert "hs-access" not in (await ada.get(f"{BASE}{path}")).text


async def test_oauth_state_is_single_use_and_bound_to_user_and_organization(
    register: Callable[..., Any], add_member: Callable[..., Any], crm: FakeCRM
) -> None:
    ada: Actor = await register("ada")
    bob: Actor = await register("bob")
    eve: Actor = await register("eve")
    await add_member(ada, eve, "admin")
    crm.hubspot.valid_codes |= {"c1", "c2", "c3", "c4"}

    async def new_state(actor: Actor, org: str | None = None) -> str:
        response = await actor.post(f"{BASE}/hubspot/connect", json={}, org=org)
        assert response.status_code == 200, response.text
        return parse_qs(urlsplit(response.json()["authorization_url"]).query)["state"][0]

    state = await new_state(ada)
    # Another admin of the SAME organization cannot finish Ada's flow.
    stolen = await eve.post(
        f"{BASE}/hubspot/callback", json={"code": "c1", "state": state}, org=ada.organization_id
    )
    assert stolen.status_code == 400 and stolen.json()["error"]["code"] == "invalid_oauth_state"
    # A different organization cannot use it either.
    other_org = await bob.post(f"{BASE}/hubspot/callback", json={"code": "c1", "state": state})
    assert other_org.status_code == 400
    # Wrong provider.
    wrong = await ada.post(f"{BASE}/salesforce/callback", json={"code": "c1", "state": state})
    assert wrong.status_code == 400
    # The rightful user succeeds once...
    ok = await ada.post(f"{BASE}/hubspot/callback", json={"code": "c1", "state": state})
    assert ok.status_code == 201
    # ...and a replay fails.
    replay = await ada.post(f"{BASE}/hubspot/callback", json={"code": "c2", "state": state})
    assert replay.status_code == 400
    # Forged / random state.
    forged = await ada.post(f"{BASE}/hubspot/callback", json={"code": "c2", "state": "x" * 43})
    assert forged.status_code == 400
    # Reconnecting the same HubSpot account reuses the connection (mappings survive).
    fresh = await new_state(ada)
    again = await ada.post(f"{BASE}/hubspot/callback", json={"code": "c3", "state": fresh})
    assert again.status_code == 201
    assert again.json()["id"] == ok.json()["id"]


async def test_expired_oauth_state_is_rejected(
    register: Callable[..., Any], crm: FakeCRM, database: Database
) -> None:
    ada: Actor = await register("ada")
    started = await ada.post(f"{BASE}/hubspot/connect", json={})
    state = parse_qs(urlsplit(started.json()["authorization_url"]).query)["state"][0]
    async with database.session_factory() as session:
        await session.execute(
            text("UPDATE integration_oauth_states SET expires_at = now() - interval '1 minute'")
        )
        await session.commit()
    response = await ada.post(
        f"{BASE}/hubspot/callback", json={"code": "good-code", "state": state}
    )
    assert response.status_code == 400
    assert crm.hubspot.token_requests == []  # the provider was never called


async def test_provider_rejecting_the_code_is_reported_without_details(
    register: Callable[..., Any], crm: FakeCRM
) -> None:
    ada: Actor = await register("ada")
    started = await ada.post(f"{BASE}/hubspot/connect", json={})
    state = parse_qs(urlsplit(started.json()["authorization_url"]).query)["state"][0]
    response = await ada.post(f"{BASE}/hubspot/callback", json={"code": "bad-code", "state": state})
    assert response.status_code == 502
    assert response.json()["error"]["code"] == "provider_authorization_failed"
    assert (await ada.get(BASE)).json() == []  # nothing pretended to be connected


# --- RBAC ---


async def test_roles_view_sync_and_manage(
    register: Callable[..., Any], add_member: Callable[..., Any], crm: FakeCRM
) -> None:
    owner: Actor = await register("ada")
    manager: Actor = await register("mike")
    member: Actor = await register("mo")
    await add_member(owner, manager, "manager")
    await add_member(owner, member, "member")
    org = owner.organization_id
    connection = await connect_hubspot(owner, crm)
    cid = connection["id"]

    assert (await member.get(BASE, org=org)).status_code == 200
    assert (await member.post(f"{BASE}/{cid}/sync", json={}, org=org)).status_code == 403
    assert (await member.post(f"{BASE}/hubspot/connect", json={}, org=org)).status_code == 403
    assert (await manager.post(f"{BASE}/{cid}/sync", json={}, org=org)).status_code == 202
    assert (await manager.delete(f"{BASE}/{cid}", org=org)).status_code == 403
    assert (await manager.post(f"{BASE}/hubspot/connect", json={}, org=org)).status_code == 403
    assert (
        await manager.patch(f"{BASE}/{cid}", json={"sync_interval_minutes": 60}, org=org)
    ).status_code == 403
    assert (
        await owner.patch(f"{BASE}/{cid}", json={"sync_interval_minutes": 60})
    ).status_code == 200


# --- sync + ingestion ----------------------------------------------------------------------------


async def test_full_sync_imports_records_and_is_idempotent(
    register: Callable[..., Any], crm: FakeCRM, worker: IntegrationWorker, database: Database
) -> None:
    ada: Actor = await register("ada")
    assert ada.organization_id
    seed_hubspot(crm)
    cid = (await connect_hubspot(ada, crm))["id"]

    jobs = await sync(ada, cid, worker, sync_type="full")
    by_type = {job["object_type"]: job for job in jobs}
    assert set(by_type) == {"company", "contact", "deal"}
    assert all(job["status"] == "completed" for job in jobs), jobs
    assert by_type["company"]["records_created"] == 2
    assert by_type["contact"]["records_created"] == 2
    assert by_type["deal"]["records_created"] == 1

    companies = (await ada.get("/api/v1/companies")).json()["items"]
    acme = next(c for c in companies if c["name"] == "Acme")
    assert acme["domain"] == "acme.com" and acme["website"] == "https://acme.com"
    assert acme["industry"] == "Computer Software" and acme["employee_count"] == 120
    assert acme["country"] == "US"
    contacts = (await ada.get("/api/v1/contacts")).json()["items"]
    ada_contact = next(c for c in contacts if c["first_name"] == "Ada")
    assert ada_contact["email"] == "ada@acme.com"  # normalized
    assert ada_contact["company_id"] == acme["id"]  # relationship preserved
    # Sprint 4A-2: the deal is a CRM-sourced opportunity (no longer staged).
    deals = (
        await ada.get("/api/v1/opportunities", params={"integration_connection_id": cid})
    ).json()["items"]
    assert len(deals) == 1
    deal = deals[0]
    assert deal["name"] == "Acme renewal" and deal["amount"] == "12000.50"
    assert deal["currency"] == "USD" and deal["company_id"] == acme["id"]
    assert deal["source"] == "hubspot" and deal["integration_connection_id"] == cid
    assert deal["stage"] == "contractsent" and deal["pipeline"] == "default"
    assert deal["owner_user_id"] is None  # CRM owners are never mapped to REVNEX users
    staged = await ada.get(f"{BASE}/{cid}/external-records", params={"object_type": "deal"})
    assert staged.json()["total"] == 0  # nothing new is staged any more
    # A deal is NOT turned into a lead.
    assert (await ada.get("/api/v1/leads")).json()["total"] == 0

    # Run the very same sync again: nothing is duplicated or rewritten.
    jobs2 = await sync(ada, cid, worker, sync_type="full")
    latest = jobs2[:3]
    assert sum(j["records_created"] for j in latest) == 0
    assert sum(j["records_unchanged"] for j in latest) == 5
    assert await count(database, Company, ada.organization_id) == 2
    assert await count(database, Contact, ada.organization_id) == 2
    assert await count(database, Opportunity, ada.organization_id) == 1
    assert await count(database, ExternalObject, ada.organization_id) == 0

    objects = (await ada.get(f"{BASE}/{cid}/objects")).json()
    assert {o["object_type"]: o["records_linked"] for o in objects} == {
        "company": 2,
        "contact": 2,
        "deal": 1,
    }
    connection = (await ada.get(f"{BASE}/{cid}")).json()
    assert connection["records_synced"] == 5 and connection["last_synced_at"] is not None
    events = (await ada.get(f"{BASE}/{cid}/events")).json()["items"]
    assert any(e["event_type"] == "sync.completed" for e in events)


async def test_incremental_sync_uses_cursor_and_keeps_revnex_edits(
    register: Callable[..., Any], crm: FakeCRM, worker: IntegrationWorker
) -> None:
    ada: Actor = await register("ada")
    seed_hubspot(crm, datetime.now(UTC) - timedelta(days=2))
    cid = (await connect_hubspot(ada, crm))["id"]
    await sync(ada, cid, worker, sync_type="full", object_types=["company"])
    acme = next(
        c for c in (await ada.get("/api/v1/companies")).json()["items"] if c["name"] == "Acme"
    )

    # A user renames the company in REVNEX...
    renamed = await ada.patch(
        f"/api/v1/companies/{acme['id']}", json={"name": "ACME Corp (key account)"}
    )
    assert renamed.status_code == 200
    # ...then HubSpot changes the name AND the industry.
    crm.hubspot.put(
        "companies",
        "c1",
        datetime.now(UTC),
        name="Acme Inc",
        domain="acme.com",
        industry="BANKING",
        numberofemployees="120",
        country="US",
        website="acme.com",
    )
    calls_before = len(crm.hubspot.calls)
    jobs = await sync(ada, cid, worker, sync_type="incremental", object_types=["company"])
    job = jobs[0]
    assert job["sync_type"] == "incremental" and job["status"] == "completed"
    # Only records modified at/after the cursor come back: the changed one, plus
    # the boundary record (">=" re-reads it harmlessly rather than risk missing it).
    assert job["records_fetched"] == 2 and job["records_unchanged"] == 1
    assert job["records_updated"] == 1 and job["conflicts"] == 1
    assert ("POST", "/crm/v3/objects/companies/search") in crm.hubspot.calls[calls_before:]

    after = (await ada.get(f"/api/v1/companies/{acme['id']}")).json()
    assert after["name"] == "ACME Corp (key account)"  # user's edit kept
    assert after["industry"] == "Banking"  # untouched field updated
    objects = (await ada.get(f"{BASE}/{cid}/objects")).json()
    assert next(o for o in objects if o["object_type"] == "company")["cursor"] is not None


async def test_duplicates_are_linked_by_strong_identifiers_only(
    register: Callable[..., Any], crm: FakeCRM, worker: IntegrationWorker, database: Database
) -> None:
    ada: Actor = await register("ada")
    assert ada.organization_id
    existing = await ada.post(
        "/api/v1/companies",
        json={"name": "Acme (ours)", "domain": "acme.com", "description": "Our notes"},
    )
    same_name = await ada.post("/api/v1/companies", json={"name": "Globex"})  # no domain
    assert existing.status_code == 201 and same_name.status_code == 201
    seed_hubspot(crm)
    cid = (await connect_hubspot(ada, crm))["id"]
    jobs = await sync(ada, cid, worker, sync_type="full", object_types=["company"])
    assert jobs[0]["records_created"] == 1  # Globex (matched only by name) -> new record
    assert jobs[0]["records_updated"] == 1  # Acme linked by domain
    assert "linked 1 existing" in (jobs[0]["error_summary"] or "")

    acme = (await ada.get(f"/api/v1/companies/{existing.json()['id']}")).json()
    assert acme["name"] == "Acme (ours)"  # never overwritten when linking
    assert acme["description"] == "Our notes"
    assert acme["industry"] == "Computer Software"  # empty field filled
    assert await count(database, Company, ada.organization_id) == 3  # 2 ours + new Globex


async def test_invalid_records_are_reported_without_personal_data(
    register: Callable[..., Any], crm: FakeCRM, worker: IntegrationWorker
) -> None:
    ada: Actor = await register("ada")
    now = datetime.now(UTC)
    crm.hubspot.put("contacts", "ok", now, firstname="Ok", lastname="Person", email="ok@x.com")
    crm.hubspot.put("contacts", "noname", now, email="only-email@x.com")
    crm.hubspot.put(
        "contacts", "bademail", now, firstname="Bad", lastname="Email", email="secret-not-an-email"
    )
    crm.hubspot.put(
        "contacts", "badphone", now, firstname="Ph", lastname="One", phone="call me maybe!!!" * 10
    )
    cid = (await connect_hubspot(ada, crm))["id"]
    job = (await sync(ada, cid, worker, sync_type="full", object_types=["contact"]))[0]
    assert job["status"] == "completed_with_errors"
    assert job["records_created"] == 2  # ok + badphone (phone dropped)
    assert job["records_skipped"] == 1 and job["records_failed"] == 1
    summary = job["error_summary"]
    assert "missing:first_name,last_name" in summary and "invalid:email" in summary
    assert "noname" in summary and "bademail" in summary  # external ids, for follow-up
    assert "secret-not-an-email" not in summary and "only-email" not in summary
    contacts = {c["first_name"]: c for c in (await ada.get("/api/v1/contacts")).json()["items"]}
    assert contacts["Ph"]["phone"] is None


async def test_one_bad_record_does_not_roll_back_the_others(
    register: Callable[..., Any], crm: FakeCRM, worker: IntegrationWorker
) -> None:
    ada: Actor = await register("ada")
    now = datetime.now(UTC)
    crm.hubspot.put("companies", "a", now, name="First", domain="dup.com")
    crm.hubspot.put("companies", "b", now, name="Second", domain="dup.com")  # same domain in source
    crm.hubspot.put("companies", "c", now, name="Third", domain="third.com")
    cid = (await connect_hubspot(ada, crm))["id"]
    job = (await sync(ada, cid, worker, sync_type="full", object_types=["company"]))[0]
    assert job["records_created"] == 2 and job["records_failed"] == 1
    assert "duplicate_in_source:company" in job["error_summary"]
    names = {c["name"] for c in (await ada.get("/api/v1/companies")).json()["items"]}
    assert names == {"First", "Third"}


async def test_text_postgresql_cannot_store_does_not_stop_the_sync(
    register: Callable[..., Any], crm: FakeCRM, worker: IntegrationWorker
) -> None:
    ada: Actor = await register("ada")
    now = datetime.now(UTC)
    crm.hubspot.put("companies", "a", now, name="Fi\x00rst", domain="first.com")
    crm.hubspot.put("companies", "b", now, name="Second", domain="second.com")
    cid = (await connect_hubspot(ada, crm))["id"]
    job = (await sync(ada, cid, worker, sync_type="full", object_types=["company"]))[0]
    assert job["records_created"] == 2 and "removed_characters:name" in job["error_summary"]
    names = {c["name"] for c in (await ada.get("/api/v1/companies")).json()["items"]}
    assert names == {"First", "Second"}


async def test_real_database_errors_are_told_apart(app_database: Database) -> None:
    async def error(statement: str, **values: Any) -> DBAPIError:
        async with app_database.session_factory() as session:
            with pytest.raises(DBAPIError) as caught:
                await session.execute(text(statement), values)
            return caught.value

    assert is_data_error(await error("SELECT CAST(:v AS text)", v="a\x00b"))
    assert is_data_error(await error("SELECT CAST(:v AS text)", v="\ud83d"))
    assert is_data_error(await error("SELECT CAST(:v AS integer)", v=2**40))
    assert not is_data_error(await error("SELECT * FROM no_such_table"))
    async with app_database.session_factory() as session:
        await session.execute(text("SET LOCAL statement_timeout = 20"))
        with pytest.raises(DBAPIError) as timeout:
            await session.execute(text("SELECT pg_sleep(5)"))
    assert not is_data_error(timeout.value)


# --- tokens, failures, retries ------------------------------------------------------------


async def test_expired_access_token_is_refreshed_before_use(
    register: Callable[..., Any], crm: FakeCRM, worker: IntegrationWorker, database: Database
) -> None:
    ada: Actor = await register("ada")
    seed_hubspot(crm)
    cid = (await connect_hubspot(ada, crm))["id"]
    async with database.session_factory() as session:
        before = await session.scalar(select(IntegrationCredential))
        assert before is not None
        old_ciphertext = before.encrypted_access_token
        await session.execute(
            update(IntegrationCredential).values(
                token_expires_at=datetime.now(UTC) - timedelta(minutes=1)
            )
        )
        await session.commit()
    job = (await sync(ada, cid, worker, sync_type="full", object_types=["company"]))[0]
    assert job["status"] == "completed"
    grants = [r["grant_type"] for r in crm.hubspot.token_requests]
    assert grants == ["authorization_code", "refresh_token"]  # exactly one refresh
    async with database.session_factory() as session:
        after = await session.scalar(select(IntegrationCredential))
        assert after is not None and after.encrypted_access_token != old_ciphertext
        assert after.token_expires_at is not None and after.token_expires_at > datetime.now(UTC)


async def test_rejected_token_triggers_one_refresh_and_retry(
    register: Callable[..., Any], crm: FakeCRM, worker: IntegrationWorker
) -> None:
    ada: Actor = await register("ada")
    seed_hubspot(crm)
    cid = (await connect_hubspot(ada, crm))["id"]
    crm.hubspot.access_tokens.clear()  # provider invalidated the access token early
    job = (await sync(ada, cid, worker, sync_type="full", object_types=["company"]))[0]
    assert job["status"] == "completed" and job["records_created"] == 2
    assert [r["grant_type"] for r in crm.hubspot.token_requests].count("refresh_token") == 1


async def test_refresh_under_lock_sees_a_token_another_worker_just_refreshed(
    register: Callable[..., Any],
    crm: FakeCRM,
    runtime: IntegrationRuntime,
    app_database: Database,
) -> None:
    # Race: A reads the expired token, B refreshes it and commits, then A takes
    # the lock. A must see B's token (fresh from the database, not its stale
    # in-memory copy) and must NOT refresh a second time.
    ada: Actor = await register("ada")
    seed_hubspot(crm)
    cid = uuid.UUID((await connect_hubspot(ada, crm))["id"])
    assert ada.organization_id
    org = uuid.UUID(ada.organization_id)
    provider = runtime.registry.get("hubspot")
    async with app_database.session_factory() as session:
        await set_current_organization(session, org)
        await session.execute(
            update(IntegrationCredential).values(
                token_expires_at=datetime.now(UTC) - timedelta(minutes=1)
            )
        )
        await session.commit()
    async with app_database.session_factory() as session_a:
        await set_current_organization(session_a, org)
        connection_a = await get_connection(session_a, org, cid)
        assert connection_a is not None
        # Keep a reference, as get_access does between its unlocked and locked
        # reads (the session's identity map only holds objects still in use).
        stale = await load_credential(session_a, connection_a)
        assert stale is not None
        async with app_database.session_factory() as session_b:
            await set_current_organization(session_b, org)
            connection_b = await get_connection(session_b, org, cid)
            assert connection_b is not None
            refreshed = await get_access(session_b, runtime.cipher, provider, connection_b)
            await session_b.commit()
        access = await get_access(session_a, runtime.cipher, provider, connection_a)
        await session_a.commit()
        assert stale.token_expires_at is not None  # (still referenced here)
    assert access.access_token == refreshed.access_token
    grants = [r["grant_type"] for r in crm.hubspot.token_requests]
    assert grants.count("refresh_token") == 1


async def test_slow_provider_page_does_not_look_like_a_dead_worker(
    register: Callable[..., Any],
    crm: FakeCRM,
    runtime: IntegrationRuntime,
    app_database: Database,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # One provider call takes longer than the lease. The background heartbeat
    # must keep the job alive, so the sweeper does not start it a second time.
    lease = 10
    short = dataclasses.replace(
        runtime, settings=runtime.settings.model_copy(update={"sync_lease_seconds": lease})
    )
    ada: Actor = await register("ada")
    seed_hubspot(crm)
    cid = (await connect_hubspot(ada, crm))["id"]
    assert ada.organization_id
    org = uuid.UUID(ada.organization_id)
    provider = short.registry.get("hubspot")
    original = provider.fetch_page
    started = asyncio.Event()

    async def slow_fetch_page(*args: Any, **kwargs: Any) -> Any:
        started.set()
        await asyncio.sleep(lease + 2)
        return await original(*args, **kwargs)

    monkeypatch.setattr(provider, "fetch_page", slow_fetch_page)
    requested = await ada.post(
        f"{BASE}/{cid}/sync", json={"sync_type": "full", "object_types": ["company"]}
    )
    job_id = uuid.UUID(requested.json()["jobs"][0]["id"])
    running = asyncio.create_task(
        run_sync_job(app_database, short, org, job_id, worker_id="slow-worker")
    )
    await asyncio.wait_for(started.wait(), timeout=10)
    await asyncio.sleep(lease + 1)  # past the lease, page still in flight
    sweeper = IntegrationWorker(app_database, short, worker_id="sweeper")
    counts = await sweeper.sweep_once()
    assert counts["recovered"] == 0
    async with app_database.session_factory() as session:
        await set_current_organization(session, org)
        job = await session.scalar(select(SyncJob).where(SyncJob.id == job_id))
        assert job is not None
        assert job.status == "running" and job.worker_id == "slow-worker"
    assert await running == JobResult.COMPLETED
    final = (await ada.get(f"{BASE}/{cid}/sync-jobs")).json()["items"][0]
    assert final["attempts"] == 1 and final["records_created"] == 2


async def test_cursor_never_passes_job_start_minus_overlap(
    register: Callable[..., Any], crm: FakeCRM, worker: IntegrationWorker, database: Database
) -> None:
    # Records edited in the CRM while a sync is running must be read again by
    # the next incremental sync, so the cursor stays behind the job start.
    ada: Actor = await register("ada")
    seed_hubspot(crm, datetime.now(UTC))  # "just edited" records
    cid = (await connect_hubspot(ada, crm))["id"]
    job = (await sync(ada, cid, worker, sync_type="full", object_types=["company"]))[0]
    assert job["status"] == "completed"
    async with database.session_factory() as session:
        cursor = await session.scalar(select(SyncCursor))
        assert cursor is not None and cursor.cursor_value is not None
        started = datetime.fromisoformat(job["started_at"])
        assert datetime.fromisoformat(cursor.cursor_value) <= started - CURSOR_OVERLAP
    again = await sync(ada, cid, worker, sync_type="incremental", object_types=["company"])
    assert again[0]["records_fetched"] == 2 and again[0]["records_unchanged"] == 2


async def test_revoked_access_requires_reconnect(
    register: Callable[..., Any], crm: FakeCRM, worker: IntegrationWorker
) -> None:
    ada: Actor = await register("ada")
    seed_hubspot(crm)
    cid = (await connect_hubspot(ada, crm))["id"]
    crm.hubspot.access_tokens.clear()
    crm.hubspot.refresh_revoked = True  # user uninstalled the app in HubSpot
    job = (await sync(ada, cid, worker, sync_type="full", object_types=["company"]))[0]
    assert job["status"] == "failed" and job["error_code"] == "auth_revoked"
    assert job["attempts"] == 1  # not retried: retrying cannot help
    connection = (await ada.get(f"{BASE}/{cid}")).json()
    assert connection["status"] == "reauth_required"
    blocked = await ada.post(f"{BASE}/{cid}/sync", json={})
    assert blocked.status_code == 409


async def test_rate_limits_back_off_and_fail_after_max_attempts(
    register: Callable[..., Any], crm: FakeCRM, worker: IntegrationWorker, database: Database
) -> None:
    ada: Actor = await register("ada")
    seed_hubspot(crm)
    cid = (await connect_hubspot(ada, crm))["id"]
    crm.hubspot.fail(
        "/crm",
        429,
        {"errorType": "RATE_LIMIT", "policyName": "DAILY"},
        times=50,
        **{"Retry-After": "30"},
    )
    job = (await sync(ada, cid, worker, sync_type="full", object_types=["company"]))[0]
    assert job["status"] == "pending" and job["attempts"] == 1
    assert job["error_code"] == "rate_limited"
    run_after = datetime.fromisoformat(job["run_after"])
    assert run_after >= datetime.now(UTC) + timedelta(seconds=25)  # Retry-After respected

    # Pretend the back-off elapsed twice more: the sweeper re-publishes, the worker retries.
    for expected_status in ("pending", "failed"):
        async with database.session_factory() as session:
            await session.execute(
                update(SyncJob).values(run_after=datetime.now(UTC) - timedelta(seconds=1))
            )
            await session.commit()
        counts = await worker.sweep_once()
        assert counts["published"] >= 1
        await drain(worker)
        job = (await ada.get(f"{BASE}/{cid}/sync-jobs")).json()["items"][0]
        assert job["status"] == expected_status
    assert job["attempts"] == 3 and job["completed_at"] is not None
    events = [e["event_type"] for e in (await ada.get(f"{BASE}/{cid}/events")).json()["items"]]
    assert events.count("sync.retry_scheduled") == 2 and "sync.failed" in events


async def test_duplicate_sync_requests_are_coalesced(
    register: Callable[..., Any], crm: FakeCRM, worker: IntegrationWorker
) -> None:
    ada: Actor = await register("ada")
    cid = (await connect_hubspot(ada, crm))["id"]
    first = await ada.post(f"{BASE}/{cid}/sync", json={"object_types": ["company"]})
    second = await ada.post(f"{BASE}/{cid}/sync", json={"object_types": ["company", "contact"]})
    assert len(first.json()["jobs"]) == 1
    assert second.json()["already_queued"] == ["company"]
    assert [j["object_type"] for j in second.json()["jobs"]] == ["contact"]
    await drain(worker)
    jobs = (await ada.get(f"{BASE}/{cid}/sync-jobs")).json()["items"]
    assert len(jobs) == 2 and all(j["status"] == "completed" for j in jobs)
    bad = await ada.post(f"{BASE}/{cid}/sync", json={"object_types": ["lead"]})
    assert bad.status_code == 400 and bad.json()["error"]["code"] == "unsupported_object_type"


async def test_cancel_pending_job(
    register: Callable[..., Any], crm: FakeCRM, worker: IntegrationWorker
) -> None:
    ada: Actor = await register("ada")
    cid = (await connect_hubspot(ada, crm))["id"]
    job = (await ada.post(f"{BASE}/{cid}/sync", json={"object_types": ["company"]})).json()["jobs"][
        0
    ]
    cancelled = await ada.post(f"{BASE}/{cid}/sync-jobs/{job['id']}/cancel")
    assert cancelled.status_code == 200 and cancelled.json()["status"] == "cancelled"
    assert await drain(worker) == ["not_pending"]  # the queued message is a no-op
    again = await ada.post(f"{BASE}/{cid}/sync-jobs/{job['id']}/cancel")
    assert again.status_code == 409


# --- worker tenant safety and recovery ----------------------------------------------------------


async def test_worker_refuses_a_job_named_with_the_wrong_organization(
    register: Callable[..., Any],
    crm: FakeCRM,
    app_database: Database,
    runtime: IntegrationRuntime,
    database: Database,
) -> None:
    ada: Actor = await register("ada")
    bob: Actor = await register("bob")
    assert bob.organization_id
    cid = (await connect_hubspot(ada, crm))["id"]
    created = await ada.post(f"{BASE}/{cid}/sync", json={"object_types": ["company"]})
    job_id = created.json()["jobs"][0]["id"]
    # A forged message: Ada's job id, Bob's organization.
    result = await run_sync_job(
        app_database, runtime, uuid.UUID(bob.organization_id), uuid.UUID(job_id), worker_id="w"
    )
    assert result is JobResult.NOT_FOUND
    async with database.session_factory() as session:
        job = await session.get(SyncJob, uuid.UUID(job_id))
        assert job is not None and job.status == "pending" and job.attempts == 0
    assert await count(database, Company, bob.organization_id) == 0


async def test_crashed_worker_job_is_recovered(
    register: Callable[..., Any], crm: FakeCRM, worker: IntegrationWorker, database: Database
) -> None:
    ada: Actor = await register("ada")
    seed_hubspot(crm)
    cid = (await connect_hubspot(ada, crm))["id"]
    created = await ada.post(f"{BASE}/{cid}/sync", json={"object_types": ["company"]})
    job_id = created.json()["jobs"][0]["id"]
    # A worker took the message and died mid-job (no more heartbeats).
    for message in await worker.queue.read("dead-worker", block_ms=20, count=10):
        await worker.queue.ack(message.message_id)
    async with database.session_factory() as session:
        await session.execute(
            update(SyncJob)
            .where(SyncJob.id == uuid.UUID(job_id))
            .values(
                status="running",
                attempts=1,
                worker_id="dead",
                heartbeat_at=datetime.now(UTC) - timedelta(minutes=10),
            )
        )
        await session.commit()
    counts = await worker.sweep_once()
    assert counts["recovered"] == 1
    await drain(worker)
    job = (await ada.get(f"{BASE}/{cid}/sync-jobs")).json()["items"][0]
    assert job["status"] == "completed" and job["attempts"] == 2
    events = [e["event_type"] for e in (await ada.get(f"{BASE}/{cid}/events")).json()["items"]]
    assert "sync.worker_lost" in events


async def test_scheduled_sync_is_created_by_the_sweeper(
    register: Callable[..., Any], crm: FakeCRM, worker: IntegrationWorker
) -> None:
    ada: Actor = await register("ada")
    seed_hubspot(crm)
    cid = (await connect_hubspot(ada, crm))["id"]
    assert (await ada.patch(f"{BASE}/{cid}", json={"sync_interval_minutes": 60})).status_code == 200
    counts = await worker.sweep_once()
    assert counts["scheduled"] == 3
    assert (await worker.sweep_once())["scheduled"] == 0  # not due again for an hour
    await drain(worker)
    jobs = (await ada.get(f"{BASE}/{cid}/sync-jobs")).json()["items"]
    assert {j["trigger"] for j in jobs} == {"scheduled"} and len(jobs) == 3
    assert all(j["status"] == "completed" for j in jobs)


# --- webhooks ---


def _webhook(
    events: list[dict[str, Any]],
    *,
    secret: str = "hs-secret",  # noqa: S107 - fake secret
) -> tuple[bytes, dict[str, str]]:
    body = json.dumps(events).encode()
    timestamp = str(int(datetime.now(UTC).timestamp() * 1000))
    signature = hubspot_signature(secret, "POST", WEBHOOK_URL, body, timestamp)
    return body, {
        "X-HubSpot-Signature-v3": signature,
        "X-HubSpot-Request-Timestamp": timestamp,
        "Content-Type": "application/json",
    }


async def test_hubspot_webhook_is_verified_deduplicated_and_routed(
    register: Callable[..., Any],
    crm: FakeCRM,
    worker: IntegrationWorker,
    clients: Callable[[], AsyncClient],
    database: Database,
) -> None:
    ada: Actor = await register("ada")
    bob: Actor = await register("bob")
    assert ada.organization_id and bob.organization_id
    seed_hubspot(crm)
    cid = (await connect_hubspot(ada, crm))["id"]
    public = clients()  # no credentials: webhooks are authenticated by signature
    event = {
        "eventId": 9001,
        "portalId": 12345,
        "subscriptionType": "contact.propertyChange",
        "objectId": 1,
        "occurredAt": 1,
    }
    hook = "/api/v1/webhooks/hubspot"

    body, headers = _webhook([event])
    first = await public.post(hook, content=body, headers=headers)
    assert first.status_code == 200
    assert first.json() == {"accepted": 1, "duplicates": 0, "unrouted": 0}
    replay = await public.post(hook, content=body, headers=headers)
    assert replay.json()["duplicates"] == 1  # same event id: ignored

    forged_body, forged_headers = _webhook([event], secret="not-the-secret")
    assert (await public.post(hook, content=forged_body, headers=forged_headers)).status_code == 401
    assert (await public.post(hook, content=body + b" ", headers=headers)).status_code == 401
    unknown_body, unknown_headers = _webhook([{**event, "eventId": 1, "portalId": 999}])
    unrouted = await public.post(hook, content=unknown_body, headers=unknown_headers)
    assert unrouted.json() == {"accepted": 0, "duplicates": 0, "unrouted": 1}
    # Oversized bodies are refused before they are buffered or verified.
    huge = b"[" + b" " * 1_000_001 + b"]"
    too_large = await public.post(hook, content=huge, headers=headers)
    assert too_large.status_code == 413
    assert too_large.json()["error"]["code"] == "payload_too_large"

    results = await drain(worker)
    assert "processed" in results  # webhook -> incremental contact sync queued...
    jobs = (await ada.get(f"{BASE}/{cid}/sync-jobs")).json()["items"]
    assert jobs[0]["trigger"] == "webhook" and jobs[0]["object_type"] == "contact"
    assert jobs[0]["status"] == "completed"  # ...and executed
    assert await count(database, WebhookEvent, ada.organization_id) == 1
    assert await count(database, WebhookEvent, bob.organization_id) == 0
    async with database.session_factory() as session:
        stored = await session.scalar(select(WebhookEvent))
        assert stored is not None and stored.processing_status == "processed"
        assert len(stored.payload_hash) == 64

    # Salesforce has its own per-connection secret URLs (tests below): the bare
    # path is not an endpoint any more.
    salesforce = await public.post("/api/v1/webhooks/salesforce", content=b"<soap/>")
    assert salesforce.status_code == 404


async def test_a_notification_during_a_running_sync_queues_another_one(
    register: Callable[..., Any],
    crm: FakeCRM,
    worker: IntegrationWorker,
    clients: Callable[[], AsyncClient],
    database: Database,
) -> None:
    ada: Actor = await register("ada")
    seed_hubspot(crm)
    cid = (await connect_hubspot(ada, crm))["id"]
    created = await ada.post(f"{BASE}/{cid}/sync", json={"object_types": ["contact"]})
    job_id = uuid.UUID(created.json()["jobs"][0]["id"])
    for message in await worker.queue.read("busy-worker", block_ms=20, count=10):
        await worker.queue.ack(message.message_id)

    async def set_job(status: str) -> None:
        async with database.session_factory() as session:
            await session.execute(
                update(SyncJob)
                .where(SyncJob.id == job_id)
                .values(status=status, worker_id="busy", heartbeat_at=datetime.now(UTC))
            )
            await session.commit()

    async def waiting() -> list[str]:
        async with database.session_factory() as session:
            rows = await session.scalars(
                select(WebhookEvent.processing_status).order_by(WebhookEvent.received_at)
            )
            return list(rows)

    await set_job("running")
    public = clients()
    # Two different changes with the same event id: HubSpot allows that.
    for person in (1, 2):
        event = {
            "eventId": 77,
            "portalId": 12345,
            "subscriptionType": "contact.propertyChange",
            "objectId": person,
            "attemptNumber": 0,
        }
        for attempt in (0, 1):  # the second delivery is only a repeat
            body, headers = _webhook([event | {"attemptNumber": attempt}])
            answer = await public.post("/api/v1/webhooks/hubspot", content=body, headers=headers)
            assert answer.json()["duplicates"] == attempt
    assert sorted(str(r) for r in await drain(worker)) == ["coalesced", "deferred"]
    assert await waiting() == ["received", "processed"]  # one waits for all

    await set_job("completed")
    async with database.session_factory() as session:
        await session.execute(
            update(WebhookEvent).values(received_at=WebhookEvent.received_at - timedelta(hours=1))
        )
        await session.commit()
    await worker.sweep_once()
    assert "processed" in await drain(worker)
    assert await waiting() == ["processed", "processed"]
    jobs = (await ada.get(f"{BASE}/{cid}/sync-jobs")).json()["items"]
    assert [(j["trigger"], j["status"]) for j in jobs[:2]] == [
        ("webhook", "completed"),
        ("manual", "completed"),
    ]


# --- tenant isolation ---

_TABLES = (
    "integration_connections",
    "integration_credentials",
    "sync_jobs",
    "sync_cursors",
    "external_record_mappings",
    "external_objects",
    "integration_events",
    "webhook_events",
    "integration_oauth_states",
)


async def test_organizations_cannot_touch_each_others_integrations(
    register: Callable[..., Any], crm: FakeCRM, worker: IntegrationWorker, app_database: Database
) -> None:
    ada: Actor = await register("ada")
    bob: Actor = await register("bob")
    seed_hubspot(crm)
    cid = (await connect_hubspot(ada, crm))["id"]
    await sync(ada, cid, worker, sync_type="full", object_types=["company"])
    job_id = (await ada.get(f"{BASE}/{cid}/sync-jobs")).json()["items"][0]["id"]

    assert (await bob.get(BASE)).json() == []
    attempts: list[tuple[str, str, dict[str, Any] | None]] = [
        ("get", f"{BASE}/{cid}", None),
        ("get", f"{BASE}/{cid}/sync-jobs", None),
        ("get", f"{BASE}/{cid}/events", None),
        ("get", f"{BASE}/{cid}/objects", None),
        ("get", f"{BASE}/{cid}/external-records", None),
        ("post", f"{BASE}/{cid}/sync", {}),
        ("post", f"{BASE}/{cid}/test", None),
        ("post", f"{BASE}/{cid}/sync-jobs/{job_id}/cancel", None),
        ("patch", f"{BASE}/{cid}", {"connection_name": "mine now"}),
        ("delete", f"{BASE}/{cid}", None),
    ]
    for method, path, body in attempts:
        kwargs = {"json": body} if body is not None else {}
        response = await getattr(bob, method)(path, **kwargs)
        assert response.status_code == 404, (method, path, response.status_code)
    assert (await ada.get(f"{BASE}/{cid}")).json()["status"] == "connected"

    # Database level (RLS), as the runtime role with raw SQL.
    async with app_database.engine.connect() as conn:
        for table in _TABLES:
            assert await conn.scalar(text(f"SELECT count(*) FROM {table}")) == 0, table
        set_org = text("SELECT set_config('app.current_organization_id', :o, false)")
        await conn.execute(set_org, {"o": bob.organization_id})
        for table in _TABLES:
            assert await conn.scalar(text(f"SELECT count(*) FROM {table}")) == 0, table
        await conn.execute(set_org, {"o": ada.organization_id})
        assert await conn.scalar(text("SELECT count(*) FROM integration_credentials")) == 1
        with pytest.raises(DBAPIError, match="permission denied"):
            await conn.execute(text("DELETE FROM integration_events"))  # append-only
        await conn.rollback()


async def test_routing_functions_return_identifiers_only(
    register: Callable[..., Any], crm: FakeCRM, app_database: Database
) -> None:
    ada: Actor = await register("ada")
    cid = (await connect_hubspot(ada, crm))["id"]
    async with app_database.engine.connect() as conn:
        result = await conn.execute(
            text("SELECT * FROM public.revnex_route_webhook('hubspot', '12345')")
        )
        assert list(result.keys()) == ["connection_id", "organization_id"]
        assert [(str(r[0]), str(r[1])) for r in result] == [(cid, ada.organization_id)]
        none = await conn.execute(text("SELECT * FROM public.revnex_route_webhook('hubspot', '1')"))
        assert list(none) == []
        due = await conn.execute(
            text("SELECT * FROM public.revnex_integration_due_work(now(), now())")
        )
        assert list(due.keys()) == ["kind", "record_id", "organization_id"]


# --- disconnect ---


async def test_disconnect_revokes_deletes_credentials_and_keeps_data(
    register: Callable[..., Any], crm: FakeCRM, worker: IntegrationWorker, database: Database
) -> None:
    ada: Actor = await register("ada")
    assert ada.organization_id
    seed_hubspot(crm)
    cid = (await connect_hubspot(ada, crm))["id"]
    await sync(ada, cid, worker, sync_type="full", object_types=["company"])
    queued = await ada.post(f"{BASE}/{cid}/sync", json={"object_types": ["contact"]})
    pending = queued.json()["jobs"][0]

    assert (await ada.delete(f"{BASE}/{cid}")).status_code == 204
    assert crm.hubspot.revoked == ["hs-refresh-1"]
    assert (await ada.get(f"{BASE}/{cid}")).json()["status"] == "disconnected"
    jobs = {j["id"]: j for j in (await ada.get(f"{BASE}/{cid}/sync-jobs")).json()["items"]}
    assert jobs[pending["id"]]["status"] == "cancelled"
    async with database.session_factory() as session:
        assert await session.scalar(select(IntegrationCredential)) is None
    assert await count(database, Company, ada.organization_id) == 2  # imported data kept
    assert (await ada.post(f"{BASE}/{cid}/sync", json={})).status_code == 409
    assert (await ada.post(f"{BASE}/{cid}/test")).status_code == 409


# --- Salesforce end to end ---


def _seed_salesforce(crm: FakeCRM) -> None:
    stamp = sf_stamp(datetime.now(UTC) - timedelta(hours=1))
    crm.salesforce.rows["Account"] = [
        {
            "Id": "001A",
            "Name": "Initech",
            "Website": "https://www.initech.com/about",
            "Industry": "Software",
            "NumberOfEmployees": 300,
            "BillingCountry": "United States",
            "SystemModstamp": stamp,
        },
        {"Id": "001B", "Name": "Umbrella", "Website": None, "SystemModstamp": stamp},
        {"Id": "001C", "Name": "Hooli", "Website": "hooli.xyz", "SystemModstamp": stamp},
    ]
    crm.salesforce.rows["Contact"] = [
        {
            "Id": "003A",
            "FirstName": "Peter",
            "LastName": "Gibbons",
            "Email": "peter@initech.com",
            "AccountId": "001A",
            "SystemModstamp": stamp,
        },
    ]
    crm.salesforce.rows["Lead"] = [
        {
            "Id": "00QA",
            "FirstName": "Milton",
            "LastName": "Waddams",
            "Company": "Initech",
            "Email": "milton@initech.com",
            "LeadSource": "Web",
            "SystemModstamp": stamp,
        },
        {
            "Id": "00QB",
            "FirstName": "Conv",
            "LastName": "Erted",
            "Company": "X",
            "IsConverted": True,
            "SystemModstamp": stamp,
        },
        {
            "Id": "00QC",
            "FirstName": None,
            "LastName": "OnlyLast",
            "Company": "Y",
            "SystemModstamp": stamp,
        },
    ]
    crm.salesforce.rows["Opportunity"] = [
        {
            "Id": "006A",
            "Name": "Initech expansion",
            "Amount": 50000,
            "StageName": "Prospecting",
            "CloseDate": "2027-01-31",
            "IsClosed": False,
            "IsWon": False,
            "AccountId": "001A",
            "SystemModstamp": stamp,
        },
    ]


async def test_salesforce_connect_and_sync(
    register: Callable[..., Any], crm: FakeCRM, worker: IntegrationWorker, database: Database
) -> None:
    ada: Actor = await register("ada")
    assert ada.organization_id
    _seed_salesforce(crm)
    started = await ada.post(f"{BASE}/salesforce/connect", json={})
    query = parse_qs(urlsplit(started.json()["authorization_url"]).query)
    crm.salesforce.challenges.append(query["code_challenge"][0])  # what Salesforce remembers
    done = await ada.post(
        f"{BASE}/salesforce/callback", json={"code": "sf-code", "state": query["state"][0]}
    )
    assert done.status_code == 201, done.text
    connection = done.json()
    assert connection["external_account_id"] == crm.salesforce.org_id
    assert connection["external_account_name"] == "Acme Inc"
    assert connection["details"]["instance_url"] == SF_INSTANCE
    assert crm.salesforce.token_requests[0]["code_verifier"]  # PKCE verifier sent

    jobs = await sync(ada, connection["id"], worker, sync_type="full")
    by_type = {j["object_type"]: j for j in jobs}
    assert by_type["company"]["records_created"] == 3  # paged in batches of 2
    assert by_type["contact"]["records_created"] == 1
    assert by_type["lead"]["records_created"] == 1 and by_type["lead"]["records_skipped"] == 1
    assert by_type["deal"]["records_created"] == 1
    companies = {c["name"]: c for c in (await ada.get("/api/v1/companies")).json()["items"]}
    assert companies["Initech"]["domain"] == "initech.com"
    assert companies["Initech"]["country"] is None  # free-text country is not guessed
    assert companies["Hooli"]["website"] == "https://hooli.xyz"
    contact = (await ada.get("/api/v1/contacts")).json()["items"][0]
    assert contact["company_id"] == companies["Initech"]["id"]
    leads = (await ada.get("/api/v1/leads")).json()["items"]
    assert [(x["first_name"], x["source"], x["status"]) for x in leads] == [
        ("Milton", "import", "new")
    ]
    async with database.session_factory() as session:
        mapping = await session.scalar(
            select(ExternalRecordMapping).where(ExternalRecordMapping.external_record_id == "00QA")
        )
        assert mapping is not None and mapping.provider == "salesforce"
        assert mapping.object_type == "lead"
    assert await count(database, Lead, ada.organization_id) == 1
    assert any("IsConverted = false" in q for q in crm.salesforce.queries)
    assert await count(database, IntegrationConnection, ada.organization_id) == 1


async def test_worker_runs_jobs_and_stops_gracefully(
    register: Callable[..., Any], crm: FakeCRM, worker: IntegrationWorker
) -> None:
    """The real consume/sweep loops (not drain()): a queued job is processed,
    then setting the stop event shuts the worker down cleanly."""
    ada: Actor = await register("ada")
    seed_hubspot(crm)
    cid = (await connect_hubspot(ada, crm))["id"]
    worker.settings = worker.settings.model_copy(update={"worker_poll_seconds": 0.2})
    stop = asyncio.Event()
    running = asyncio.create_task(worker.run(stop, shutdown_grace_seconds=5))
    await ada.post(f"{BASE}/{cid}/sync", json={"object_types": ["company"]})
    for _ in range(100):
        jobs = (await ada.get(f"{BASE}/{cid}/sync-jobs")).json()["items"]
        if jobs and jobs[0]["status"] == "completed":
            break
        await asyncio.sleep(0.1)
    assert jobs[0]["status"] == "completed"
    stop.set()
    await asyncio.wait_for(running, timeout=10)  # returns: graceful shutdown
    assert running.done() and running.exception() is None


# --- Salesforce: token refresh, incremental sync, limits (mocked org) ----------------------


async def connect_salesforce(actor: Actor, crm: FakeCRM) -> dict[str, Any]:
    started = await actor.post(f"{BASE}/salesforce/connect", json={})
    assert started.status_code == 200, started.text
    query = parse_qs(urlsplit(started.json()["authorization_url"]).query)
    crm.salesforce.challenges.append(query["code_challenge"][0])
    crm.salesforce.valid_codes.add("sf-code")
    done = await actor.post(
        f"{BASE}/salesforce/callback", json={"code": "sf-code", "state": query["state"][0]}
    )
    assert done.status_code == 201, done.text
    body: dict[str, Any] = done.json()
    return body


async def test_salesforce_expired_session_is_refreshed_once_during_sync(
    register: Callable[..., Any], crm: FakeCRM, worker: IntegrationWorker
) -> None:
    ada: Actor = await register("ada")
    _seed_salesforce(crm)
    cid = (await connect_salesforce(ada, crm))["id"]
    crm.salesforce.access_tokens.clear()  # Salesforce session expired (no expires_in)
    job = (await sync(ada, cid, worker, sync_type="full", object_types=["company"]))[0]
    assert job["status"] == "completed" and job["records_created"] == 3
    grants = [r["grant_type"] for r in crm.salesforce.token_requests]
    assert grants == ["authorization_code", "refresh_token"]


async def test_salesforce_incremental_sync_uses_systemmodstamp_cursor(
    register: Callable[..., Any], crm: FakeCRM, worker: IntegrationWorker
) -> None:
    ada: Actor = await register("ada")
    _seed_salesforce(crm)
    for row in crm.salesforce.rows["Account"]:
        row["SystemModstamp"] = sf_stamp(datetime.now(UTC) - timedelta(days=2))
    cid = (await connect_salesforce(ada, crm))["id"]
    await sync(ada, cid, worker, sync_type="full", object_types=["company"])
    crm.salesforce.rows["Account"][0] = {
        **crm.salesforce.rows["Account"][0],
        "Industry": "Banking",
        "SystemModstamp": sf_stamp(datetime.now(UTC)),
    }
    before = len(crm.salesforce.queries)
    job = (await sync(ada, cid, worker, sync_type="incremental", object_types=["company"]))[0]
    assert job["status"] == "completed" and job["sync_type"] == "incremental"
    soql = [q for q in crm.salesforce.queries[before:] if "FROM Account" in q]
    assert soql and "SystemModstamp >= " in soql[0] and "ORDER BY SystemModstamp ASC" in soql[0]
    # The changed account is updated; boundary records may be re-read harmlessly.
    assert job["records_updated"] == 1 and job["records_created"] == 0
    initech = next(
        c for c in (await ada.get("/api/v1/companies")).json()["items"] if c["name"] == "Initech"
    )
    assert initech["industry"] == "Banking"


async def test_salesforce_api_limit_is_retried_later(
    register: Callable[..., Any], crm: FakeCRM, worker: IntegrationWorker
) -> None:
    ada: Actor = await register("ada")
    _seed_salesforce(crm)
    cid = (await connect_salesforce(ada, crm))["id"]
    crm.salesforce.fail(
        "/services/data", 403, [{"errorCode": "REQUEST_LIMIT_EXCEEDED", "message": "x"}]
    )
    job = (await sync(ada, cid, worker, sync_type="full", object_types=["company"]))[0]
    assert job["status"] == "pending" and job["error_code"] == "rate_limited"
    assert job["attempts"] == 1  # back-off scheduled, not failed
    connection = (await ada.get(f"{BASE}/{cid}")).json()
    assert connection["status"] == "connected"  # a limit is not a broken connection


# --- Salesforce Outbound Messages ------------------------------------------------------------

SF_ACCOUNT = "001000000000001AAA"
SF_CONTACT = "003000000000001AAA"


def _outbound(org_id: str, *notes: tuple[str, str, str]) -> bytes:
    return salesforce_outbound_message(
        org_id,
        [(nid, sobject, rid, {"Name": "ignored value"}) for nid, sobject, rid in notes],
        session_id="00D000000000001!SESSION-MUST-NOT-BE-KEPT",
    )


async def _audit_types(database: Database, organization_id: str) -> list[str]:
    async with database.session_factory() as session:
        rows = await session.scalars(
            select(AuditEvent.event_type).where(
                AuditEvent.organization_id == uuid.UUID(organization_id)
            )
        )
        return list(rows)


async def test_salesforce_outbound_messages_end_to_end(
    register: Callable[..., Any],
    add_member: Callable[..., Any],
    crm: FakeCRM,
    worker: IntegrationWorker,
    clients: Callable[[], AsyncClient],
    database: Database,
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level("INFO")
    ada: Actor = await register("ada")
    mike: Actor = await register("mike")
    bob: Actor = await register("bob")
    await add_member(ada, mike, "manager")
    assert ada.organization_id and bob.organization_id
    _seed_salesforce(crm)
    connection = await connect_salesforce(ada, crm)
    cid, org_id = connection["id"], connection["external_account_id"]
    assert connection["supports_webhook_endpoint"] is True
    assert connection["webhook_endpoint_configured"] is False
    endpoint = f"{BASE}/{cid}/webhook-endpoint"

    # Only admins create it; other organizations cannot even see the connection.
    assert (await mike.post(endpoint, org=ada.organization_id)).status_code == 403
    assert (await bob.post(endpoint)).status_code == 404
    created = await ada.post(endpoint)
    assert created.status_code == 201, created.text
    assert created.headers["cache-control"] == "no-store"
    url = created.json()["url"]
    secret = url.rsplit("/", 1)[1]
    assert url == f"{SF_WEBHOOK_BASE}/{secret}" and len(secret) == 43
    assert created.json()["replaced_previous"] is False
    view = (await ada.get(f"{BASE}/{cid}")).text
    assert secret not in view and '"webhook_endpoint_configured":true' in view

    public = clients()  # Salesforce: no REVNEX credentials
    hook = f"/api/v1/webhooks/salesforce/{secret}"
    body = _outbound(
        org_id,
        ("04l000000000001AAA", "Account", SF_ACCOUNT),
        ("04l000000000002AAA", "Contact", SF_CONTACT),
        ("04l000000000003AAA", "Invoice__c", "a01000000000001AAA"),
    )
    headers = {"Content-Type": "text/xml; charset=utf-8", "SOAPAction": '""'}
    first = await public.post(hook, content=body, headers=headers)
    assert first.status_code == 200, first.text
    assert first.headers["content-type"].startswith("text/xml")
    assert "<Ack>true</Ack>" in first.text
    # Salesforce re-delivers until acknowledged: duplicates are acked, stored once.
    again = await public.post(hook, content=body, headers=headers)
    assert again.status_code == 200 and "<Ack>true</Ack>" in again.text
    assert await count(database, WebhookEvent, ada.organization_id) == 3
    assert await count(database, WebhookEvent, bob.organization_id) == 0

    # Rejections: wrong/unknown secret, other Salesforce org, malformed, DTD.
    wrong = "B" * 43
    assert (
        await public.post(f"/api/v1/webhooks/salesforce/{wrong}", content=body, headers=headers)
    ).status_code == 401
    assert (
        await public.post("/api/v1/webhooks/salesforce/short", content=body, headers=headers)
    ).status_code == 401
    other_org = _outbound("00D000000000009EAA", ("04l000000000009AAA", "Account", SF_ACCOUNT))
    rejected = await public.post(hook, content=other_org, headers=headers)
    assert rejected.status_code == 401
    assert rejected.json()["error"]["code"] == "invalid_webhook_endpoint"
    assert (await public.post(hook, content=b"<oops", headers=headers)).status_code == 400
    dtd = b'<?xml version="1.0"?><!DOCTYPE x [<!ENTITY a "b">]><x>&a;</x>'
    assert (await public.post(hook, content=dtd, headers=headers)).status_code == 400
    assert await count(database, WebhookEvent, ada.organization_id) == 3  # nothing new

    # The worker turns the signals into normal incremental syncs (own credentials).
    results = await drain(worker)
    assert results.count("processed") == 2 and "ignored" in results
    jobs = (await ada.get(f"{BASE}/{cid}/sync-jobs")).json()["items"]
    assert {(j["object_type"], j["trigger"], j["status"]) for j in jobs} == {
        ("company", "webhook", "completed"),
        ("contact", "webhook", "completed"),
    }
    names = {c["name"] for c in (await ada.get("/api/v1/companies")).json()["items"]}
    assert "ignored value" not in names  # message field values are never ingested
    async with database.session_factory() as session:
        events = list(await session.scalars(select(WebhookEvent)))
    assert {e.processing_status for e in events} == {"processed", "ignored"}
    assert all(e.provider == "salesforce" for e in events)

    # Rotation invalidates the old URL at once; disabling and disconnecting too.
    rotated = await ada.post(endpoint)
    assert rotated.json()["replaced_previous"] is True
    new_secret = rotated.json()["url"].rsplit("/", 1)[1]
    assert (await public.post(hook, content=body, headers=headers)).status_code == 401
    new_hook = f"/api/v1/webhooks/salesforce/{new_secret}"
    assert (await public.post(new_hook, content=body, headers=headers)).status_code == 200
    assert (await ada.delete(endpoint)).status_code == 204
    assert (await ada.delete(endpoint)).status_code == 204  # idempotent
    assert (await public.post(new_hook, content=body, headers=headers)).status_code == 401
    third = (await ada.post(endpoint)).json()["url"].rsplit("/", 1)[1]
    assert (await ada.delete(f"{BASE}/{cid}")).status_code == 204  # disconnect
    third_hook = f"/api/v1/webhooks/salesforce/{third}"
    assert (await public.post(third_hook, content=body, headers=headers)).status_code == 401
    assert (await ada.get(f"{BASE}/{cid}")).json()["webhook_endpoint_configured"] is False

    # Audit trail, and no secret or Salesforce session id anywhere in the logs.
    audit = await _audit_types(database, ada.organization_id)
    assert audit.count("integration.webhook_endpoint_created") == 3
    assert audit.count("integration.webhook_endpoint_disabled") == 1
    assert "integration.connected" in audit and "integration.disconnected" in audit
    logged = "\n".join(str(record.__dict__) for record in caplog.records)
    assert "[redacted]" in logged
    for value in (secret, new_secret, third, "SESSION-MUST-NOT-BE-KEPT", "ignored value"):
        assert value not in logged


async def test_hubspot_has_no_per_connection_endpoint(
    register: Callable[..., Any], crm: FakeCRM
) -> None:
    ada: Actor = await register("ada")
    cid = (await connect_hubspot(ada, crm))["id"]
    response = await ada.post(f"{BASE}/{cid}/webhook-endpoint")
    assert response.status_code == 409
    assert response.json()["error"]["code"] == "webhook_endpoint_not_supported"


async def test_salesforce_routing_function_needs_the_secret(app_database: Database) -> None:
    async with app_database.session_factory() as session:
        rows = await session.execute(
            text("SELECT * FROM public.revnex_route_salesforce_webhook(:h)"), {"h": "0" * 64}
        )
        assert list(rows) == []
        public_can_run = await session.scalar(
            text(
                "SELECT has_function_privilege('public', "
                "'public.revnex_route_salesforce_webhook(text)', 'EXECUTE')"
            )
        )
        assert public_can_run is False
