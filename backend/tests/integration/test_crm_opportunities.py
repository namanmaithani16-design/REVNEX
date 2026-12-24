"""CRM deals -> REVNEX opportunities (Sprint 4A-2), end to end.

Real PostgreSQL (the API AND the worker run as the restricted role
``revnex_app`` under RLS), real Redis streams, real worker code. Only the CRM
APIs are MOCKED (``tests/fake_crm.py``, synthetic data): nothing here proves
behaviour against a live HubSpot portal or Salesforce org.

The integration fixtures (``crm``, ``runtime``, ``worker``, ``app``...) are
imported from test_integrations.py and injected by pytest BY NAME, which
ruff reports as redefinitions (F811); that is expected here.
"""

# ruff: noqa: F811

import asyncio
import dataclasses
import logging
import uuid
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from sqlalchemy import select, text, update
from sqlalchemy.exc import IntegrityError

from app.db.session import Database
from app.modules.contacts.models import Contact
from app.modules.integrations import ingestion
from app.modules.integrations.jobs import IntegrationRuntime
from app.modules.integrations.models import (
    ExternalObject,
    ExternalRecordMapping,
    SyncCursor,
    SyncJob,
)
from app.modules.integrations.providers.base import (
    ExternalRecord,
    ProviderError,
    ProviderErrorCode,
    RecordPage,
)
from app.modules.integrations.providers.hubspot import HubSpotProvider
from app.modules.integrations.sync import JobResult, run_sync_job
from app.modules.integrations.worker import IntegrationWorker
from app.modules.opportunities.models import Opportunity
from tests.fake_crm import FakeCRM, sf_stamp
from tests.integration.conftest import Actor
from tests.integration.test_integrations import (  # noqa: F401 - fixtures used by name
    BASE,
    _seed_salesforce,
    app,
    connect_hubspot,
    connect_salesforce,
    count,
    crm,
    redis_client,
    runtime,
    settings,
    sync,
    worker,
)

OPPS = "/api/v1/opportunities"
NOW = datetime.now(UTC)
EARLIER = NOW - timedelta(days=3)


def _company_and_contact(crm: FakeCRM, when: datetime = EARLIER) -> None:
    crm.hubspot.put("companies", "c1", when, name="Acme", domain="acme.com")
    crm.hubspot.put("companies", "c2", when, name="Globex", domain="globex.com")
    crm.hubspot.put(
        "contacts", "p1", when, firstname="Ada", lastname="Lovelace", email="ada@acme.com"
    )


def _deal(crm: FakeCRM, deal_id: str, when: datetime = EARLIER, **props: Any) -> None:
    values: dict[str, Any] = {
        "dealname": f"Deal {deal_id}",
        "amount": "1000",
        "deal_currency_code": "USD",
        "dealstage": "appointmentscheduled",
        "pipeline": "default",
        "closedate": "2027-03-31T00:00:00Z",
        "hs_is_closed_won": "false",
        "hs_is_closed_lost": "false",
        "hs_is_closed": "false",
    }
    values.update(props)
    crm.hubspot.put("deals", deal_id, when, **{k: v for k, v in values.items() if v != "<omit>"})


async def _opps(actor: Actor, connection_id: str) -> dict[str, dict[str, Any]]:
    response = await actor.get(
        OPPS, params={"integration_connection_id": connection_id, "page_size": 100}
    )
    assert response.status_code == 200, response.text
    return {item["name"]: item for item in response.json()["items"]}


async def _deal_job(
    actor: Actor, connection_id: str, worker: IntegrationWorker, sync_type: str = "full"
) -> dict[str, Any]:
    jobs = await sync(actor, connection_id, worker, sync_type=sync_type, object_types=["deal"])
    return jobs[0]


async def _cursor(database: Database, connection_id: str) -> datetime | None:
    async with database.session_factory() as session:
        cursor = await session.scalar(
            select(SyncCursor).where(
                SyncCursor.integration_connection_id == uuid.UUID(connection_id),
                SyncCursor.object_type == "deal",
            )
        )
    if cursor is None or cursor.cursor_value is None:
        return None
    return datetime.fromisoformat(cursor.cursor_value)


# --- HubSpot ------------------------------------------------------------------------------


async def test_hubspot_deals_become_opportunities_with_outcomes_and_links(
    register: Callable[..., Any], crm: FakeCRM, worker: IntegrationWorker, database: Database
) -> None:
    ada: Actor = await register("ada")
    assert ada.organization_id
    _company_and_contact(crm)
    _deal(crm, "d-open", _company="c1", _contact="p1", amount="48000.50")
    _deal(
        crm,
        "d-won",
        _company="c2",
        hs_is_closed_won="true",
        hs_is_closed="true",
        dealstage="closedwon",
        closedate="2026-10-01T00:00:00Z",
    )
    _deal(
        crm,
        "d-lost",
        hs_is_closed_lost="true",
        hs_is_closed="true",
        dealstage="closedlost",
        closedate="2026-09-15T00:00:00Z",
    )
    cid = (await connect_hubspot(ada, crm))["id"]
    jobs = await sync(ada, cid, worker, sync_type="full")
    deal_job = next(j for j in jobs if j["object_type"] == "deal")
    assert deal_job["status"] == "completed" and deal_job["records_created"] == 3

    opps = await _opps(ada, cid)
    companies = {c["name"]: c["id"] for c in (await ada.get("/api/v1/companies")).json()["items"]}
    contact = (await ada.get("/api/v1/contacts")).json()["items"][0]
    open_deal = opps["Deal d-open"]
    assert open_deal["status"] == "open" and open_deal["actual_close_date"] is None
    assert open_deal["expected_close_date"] == "2027-03-31"
    assert open_deal["amount"] == "48000.50" and open_deal["currency"] == "USD"
    assert open_deal["company_id"] == companies["Acme"] and open_deal["contact_id"] == contact["id"]
    assert open_deal["probability"] is None  # HubSpot's probability scale is not documented
    won = opps["Deal d-won"]
    assert won["status"] == "won" and won["actual_close_date"] == "2026-10-01"
    assert won["stage"] == "closedwon" and won["company_id"] == companies["Globex"]
    lost = opps["Deal d-lost"]
    assert lost["status"] == "lost" and lost["actual_close_date"] == "2026-09-15"
    for opp in opps.values():
        assert opp["source"] == "hubspot" and opp["integration_connection_id"] == cid
        assert opp["owner_user_id"] is None
    assert "probability_unknown: 3" in (deal_job["error_summary"] or "")

    # Each opportunity has exactly one mapping (same transaction, same identity).
    async with database.session_factory() as session:
        mappings = list(
            await session.scalars(
                select(ExternalRecordMapping).where(
                    ExternalRecordMapping.internal_record_type == "opportunity"
                )
            )
        )
    assert sorted(m.external_record_id for m in mappings) == ["d-lost", "d-open", "d-won"]
    assert {str(m.internal_record_id) for m in mappings} == {o["id"] for o in opps.values()}
    assert all(m.provider == "hubspot" and m.object_type == "deal" for m in mappings)

    # Idempotent: the same sync again creates and changes nothing.
    again = await _deal_job(ada, cid, worker)
    assert again["records_created"] == 0 and again["records_unchanged"] == 3
    assert await count(database, Opportunity, ada.organization_id) == 3


async def test_hubspot_pages_through_many_deals(
    register: Callable[..., Any],
    crm: FakeCRM,
    runtime: IntegrationRuntime,
    app_database: Database,
    database: Database,
) -> None:
    small = dataclasses.replace(
        runtime, settings=runtime.settings.model_copy(update={"sync_page_size": 2})
    )
    small_worker = IntegrationWorker(app_database, small, worker_id="paging", concurrency=1)
    ada: Actor = await register("ada")
    assert ada.organization_id
    for i in range(5):
        _deal(crm, f"d{i}")
    cid = (await connect_hubspot(ada, crm))["id"]
    job = await _deal_job(ada, cid, small_worker)
    assert job["records_created"] == 5
    list_calls = [c for c in crm.hubspot.calls if c == ("GET", "/crm/v3/objects/deals")]
    assert len(list_calls) == 3  # 2 + 2 + 1
    assert await count(database, Opportunity, ada.organization_id) == 5


async def test_hubspot_missing_currency_and_outcome_properties_are_reported(
    register: Callable[..., Any], crm: FakeCRM, worker: IntegrationWorker
) -> None:
    # A single-currency portal (no currency property) where the outcome
    # properties do not exist either: the sync must still work, assume nothing.
    crm.hubspot.undefined_properties = {
        "deal_currency_code",
        "hs_is_closed_won",
        "hs_is_closed_lost",
        "hs_is_closed",
    }
    ada: Actor = await register("ada")
    _deal(crm, "d1", amount="999.99")
    cid = (await connect_hubspot(ada, crm))["id"]
    job = await _deal_job(ada, cid, worker)
    assert job["status"] == "completed" and job["records_created"] == 1
    opp = (await _opps(ada, cid))["Deal d1"]
    assert opp["amount"] == "999.99" and opp["currency"] is None  # never assumed
    assert opp["status"] == "open"
    summary = job["error_summary"] or ""
    assert "currency_unknown: 1" in summary and "outcome_unknown: 1" in summary


async def test_hubspot_incremental_update_clears_and_keeps_fields_correctly(
    register: Callable[..., Any], crm: FakeCRM, worker: IntegrationWorker
) -> None:
    ada: Actor = await register("ada")
    _company_and_contact(crm)
    _deal(crm, "d1", _company="c1", _contact="p1")
    cid = (await connect_hubspot(ada, crm))["id"]
    await sync(ada, cid, worker, sync_type="full")
    before = (await _opps(ada, cid))["Deal d1"]
    assert before["company_id"] is not None and before["stage"] == "appointmentscheduled"

    # In HubSpot: amount changed, the stage emptied, and the deal closed-won.
    _deal(
        crm,
        "d1",
        NOW,
        _company="c1",
        _contact="p1",
        amount="2500",
        dealstage=None,
        hs_is_closed_won="true",
        hs_is_closed="true",
        closedate="2026-11-20T00:00:00Z",
    )
    job = await _deal_job(ada, cid, worker, sync_type="incremental")
    assert job["records_updated"] == 1
    after = (await _opps(ada, cid))["Deal d1"]
    assert after["amount"] == "2500.00"
    assert after["stage"] is None  # explicitly empty in HubSpot -> cleared
    assert after["status"] == "won" and after["actual_close_date"] == "2026-11-20"
    assert after["expected_close_date"] == "2027-03-31"  # not provided again: kept
    # Links are read again by every sync: unchanged in HubSpot, unchanged here.
    assert after["company_id"] == before["company_id"]
    assert after["contact_id"] == before["contact_id"]


async def test_hubspot_deal_retry_after_a_provider_outage(
    register: Callable[..., Any], crm: FakeCRM, worker: IntegrationWorker, database: Database
) -> None:
    ada: Actor = await register("ada")
    assert ada.organization_id
    _deal(crm, "d1")
    cid = (await connect_hubspot(ada, crm))["id"]
    crm.hubspot.fail("/crm/v3/objects/deals", 503)
    job = await _deal_job(ada, cid, worker)
    assert job["status"] == "pending" and job["error_code"] == "provider_unavailable"
    assert job["attempts"] == 1  # back-off scheduled through the existing retry path
    assert await count(database, Opportunity, ada.organization_id) == 0  # nothing half-written


# --- conflict resolution (shared rules) --------------------------------------------------


async def test_manual_opportunities_are_never_touched(
    register: Callable[..., Any], crm: FakeCRM, worker: IntegrationWorker, database: Database
) -> None:
    ada: Actor = await register("ada")
    assert ada.organization_id
    manual = await ada.post(
        OPPS, json={"name": "Deal d1", "amount": "5", "currency": "EUR", "stage": "Mine"}
    )
    assert manual.status_code == 201
    _deal(crm, "d1")  # same name as the manual one
    cid = (await connect_hubspot(ada, crm))["id"]
    await _deal_job(ada, cid, worker)
    await _deal_job(ada, cid, worker)
    assert await count(database, Opportunity, ada.organization_id) == 2  # never merged by name
    untouched = (await ada.get(f"{OPPS}/{manual.json()['id']}")).json()
    assert untouched == manual.json()  # byte-for-byte the same


async def test_revnex_edits_win_per_field_group(
    register: Callable[..., Any], crm: FakeCRM, worker: IntegrationWorker
) -> None:
    ada: Actor = await register("ada")
    _deal(crm, "d1", amount="1000", deal_currency_code="USD")
    cid = (await connect_hubspot(ada, crm))["id"]
    await _deal_job(ada, cid, worker)
    opp = (await _opps(ada, cid))["Deal d1"]
    # A user re-prices the deal in REVNEX (amount + currency) and marks it lost.
    edited = await ada.patch(
        f"{OPPS}/{opp['id']}", json={"amount": "800", "currency": "EUR", "status": "lost"}
    )
    assert edited.status_code == 200
    # HubSpot then changes the amount, the outcome (won) and the stage.
    _deal(
        crm,
        "d1",
        NOW,
        amount="1200",
        deal_currency_code="GBP",
        dealstage="contractsent",
        hs_is_closed_won="true",
        hs_is_closed="true",
        closedate="2026-11-01T00:00:00Z",
    )
    job = await _deal_job(ada, cid, worker, sync_type="incremental")
    after = (await _opps(ada, cid))["Deal d1"]
    # Edited groups are kept WHOLE: never 1200 EUR, never "lost" with a CRM date.
    assert (after["amount"], after["currency"]) == ("800.00", "EUR")
    assert after["status"] == "lost"
    assert after["actual_close_date"] == edited.json()["actual_close_date"]
    assert after["stage"] == "contractsent"  # untouched field: CRM value applied
    assert job["conflicts"] == 2


async def test_stale_updates_are_ignored(
    register: Callable[..., Any], crm: FakeCRM, worker: IntegrationWorker
) -> None:
    ada: Actor = await register("ada")
    _deal(crm, "d1", NOW, amount="2000")
    cid = (await connect_hubspot(ada, crm))["id"]
    await _deal_job(ada, cid, worker)
    # An OLDER version of the deal shows up (e.g. a delayed replica / retry).
    _deal(crm, "d1", NOW - timedelta(hours=5), amount="1")
    job = await _deal_job(ada, cid, worker)
    assert job["records_unchanged"] == 1 and "stale_update: 1" in (job["error_summary"] or "")
    assert (await _opps(ada, cid))["Deal d1"]["amount"] == "2000.00"


async def test_opportunity_deleted_in_revnex_is_not_recreated(
    register: Callable[..., Any], crm: FakeCRM, worker: IntegrationWorker, database: Database
) -> None:
    ada: Actor = await register("ada")
    assert ada.organization_id
    _deal(crm, "d1")
    cid = (await connect_hubspot(ada, crm))["id"]
    await _deal_job(ada, cid, worker)
    opp = (await _opps(ada, cid))["Deal d1"]
    assert (await ada.delete(f"{OPPS}/{opp['id']}")).status_code == 204
    job = await _deal_job(ada, cid, worker)
    assert job["records_skipped"] == 1 and "deleted_in_revnex" in (job["error_summary"] or "")
    assert await count(database, Opportunity, ada.organization_id) == 0


# --- company links and currency corrections (N7-02.1) ----------------------------------------


async def _contact(actor: Actor, last_name: str = "Lovelace") -> dict[str, Any]:
    items = (await actor.get("/api/v1/contacts")).json()["items"]
    found: dict[str, Any] = next(c for c in items if c["last_name"] == last_name)
    return found


async def _company_id(actor: Actor, name: str) -> str:
    items = (await actor.get("/api/v1/companies")).json()["items"]
    return str(next(c["id"] for c in items if c["name"] == name))


async def test_records_moved_to_an_unknown_company_are_unlinked_then_restored(
    register: Callable[..., Any], crm: FakeCRM, worker: IntegrationWorker
) -> None:
    ada: Actor = await register("ada")
    person = {"firstname": "Ada", "lastname": "Lovelace", "email": "ada@acme.com"}
    crm.hubspot.put("companies", "c1", EARLIER, name="Acme", domain="acme.com")
    crm.hubspot.put("contacts", "p1", EARLIER, **person, associatedcompanyid="c1")
    _deal(crm, "d1", EARLIER, _company="c1")
    cid = (await connect_hubspot(ada, crm))["id"]
    await sync(ada, cid, worker, sync_type="full")
    acme = await _company_id(ada, "Acme")
    assert (await _contact(ada))["company_id"] == acme
    assert (await _opps(ada, cid))["Deal d1"]["company_id"] == acme

    # Both move to a company REVNEX does not have.
    moved = NOW - timedelta(hours=1)
    crm.hubspot.put("contacts", "p1", moved, **person, associatedcompanyid="c9")
    _deal(crm, "d1", moved, _company="c9")
    jobs = await sync(ada, cid, worker, sync_type="full", object_types=["contact", "deal"])
    for job in jobs[:2]:
        assert job["records_updated"] == 1 and job["conflicts"] == 0
        assert "association_pending:company: 1" in (job["error_summary"] or "")
    assert (await _contact(ada))["company_id"] is None
    assert (await _opps(ada, cid))["Deal d1"]["company_id"] is None

    async def warnings() -> list[dict[str, Any]]:
        items = (await ada.get(f"{BASE}/{cid}/events", params={"page_size": 100})).json()["items"]
        return [e for e in items if e["event_type"] == "sync.company_links_missing"]

    first = await warnings()
    assert len(first) == 2 and all(e["level"] == "warning" for e in first)
    await sync(ada, cid, worker, sync_type="full", object_types=["contact", "deal"])
    assert len(await warnings()) == 2  # the same unresolved links are not reported again

    # The company arrives: a COMPANY sync alone restores both links.
    crm.hubspot.put("companies", "c9", NOW, name="Globex", domain="globex.com")
    job = (await sync(ada, cid, worker, sync_type="incremental", object_types=["company"]))[0]
    assert "restored 2 company link(s)" in (job["error_summary"] or "")
    globex = await _company_id(ada, "Globex")
    assert (await _contact(ada))["company_id"] == globex
    assert (await _opps(ada, cid))["Deal d1"]["company_id"] == globex
    again = (await sync(ada, cid, worker, sync_type="full", object_types=["company"]))[0]
    assert "restored" not in (again["error_summary"] or "")  # idempotent


async def test_incremental_syncs_link_new_deals_and_follow_removed_links(
    register: Callable[..., Any], crm: FakeCRM, worker: IntegrationWorker
) -> None:
    ada: Actor = await register("ada")
    _company_and_contact(crm)
    _deal(crm, "d0", EARLIER)
    cid = (await connect_hubspot(ada, crm))["id"]
    await sync(ada, cid, worker, sync_type="full")
    crm.hubspot.calls.clear()
    # Created AFTER the first sync: no full sync is needed any more.
    first, second = NOW - timedelta(hours=2), NOW - timedelta(hours=1)
    for deal_id in ("d1", "d2"):
        _deal(crm, deal_id, first, _company=["c1", "c2"], _primary="c2", _contact="p1")
    await _deal_job(ada, cid, worker, sync_type="incremental")
    assert ("GET", "/crm/v3/objects/deals") not in crm.hubspot.calls  # really incremental
    globex, acme = await _company_id(ada, "Globex"), await _company_id(ada, "Acme")
    deals = await _opps(ada, cid)
    assert {deals[f"Deal {d}"]["company_id"] for d in ("d1", "d2")} == {globex}
    assert deals["Deal d1"]["contact_id"] == (await _contact(ada))["id"]

    # A user picks a company for d2, HubSpot agrees; then it removes all associations.
    chosen = await ada.patch(f"{OPPS}/{deals['Deal d2']['id']}", json={"company_id": acme})
    assert chosen.status_code == 200
    _deal(crm, "d2", second - timedelta(minutes=30), _company="c1", _contact="p1")
    await _deal_job(ada, cid, worker, sync_type="incremental")
    for deal_id in ("d1", "d2"):
        _deal(crm, deal_id, second)
    await _deal_job(ada, cid, worker, sync_type="incremental")
    deals = await _opps(ada, cid)
    assert (deals["Deal d1"]["company_id"], deals["Deal d1"]["contact_id"]) == (None, None)
    assert deals["Deal d2"]["company_id"] == acme


async def test_failed_links_are_read_again_and_deleted_choices_follow_the_crm(
    register: Callable[..., Any], crm: FakeCRM, worker: IntegrationWorker, database: Database
) -> None:
    ada: Actor = await register("ada")
    _company_and_contact(crm)
    _deal(crm, "d1", EARLIER, _company="c1")
    cid = (await connect_hubspot(ada, crm))["id"]
    await sync(ada, cid, worker, sync_type="full")
    acme, globex = await _company_id(ada, "Acme"), await _company_id(ada, "Globex")
    changed = NOW - timedelta(hours=2)
    _deal(crm, "d1", changed, _company="c2")
    crm.hubspot.association_errors = {"d1": 99}
    job = await _deal_job(ada, cid, worker, sync_type="incremental")
    assert "association_unknown:company: 1" in (job["error_summary"] or "")
    deal = (await _opps(ada, cid))["Deal d1"]
    assert deal["company_id"] == acme  # kept
    held = await _cursor(database, cid)
    assert held is not None and held <= changed
    crm.hubspot.association_errors = {}
    await _deal_job(ada, cid, worker, sync_type="incremental")
    assert (await _opps(ada, cid))["Deal d1"]["company_id"] == globex

    # A user picks Acme (seen by a sync), then Acme is deleted: HubSpot is followed again.
    url = f"{OPPS}/{deal['id']}"
    assert (await ada.patch(url, json={"company_id": acme})).status_code == 200
    await _deal_job(ada, cid, worker)
    assert (await _opps(ada, cid))["Deal d1"]["company_id"] == acme
    assert (await ada.delete(f"/api/v1/companies/{acme}")).status_code == 204
    await _deal_job(ada, cid, worker)
    assert (await _opps(ada, cid))["Deal d1"]["company_id"] == globex


async def test_every_sync_order_ends_with_the_same_links(
    register: Callable[..., Any], crm: FakeCRM, worker: IntegrationWorker
) -> None:
    ada: Actor = await register("ada")
    person = {"firstname": "Ada", "lastname": "Lovelace", "email": "ada@acme.com"}
    crm.hubspot.put("companies", "c1", EARLIER, name="Acme", domain="acme.com")
    crm.hubspot.put("contacts", "p1", EARLIER, **person, associatedcompanyid="c1")
    _deal(crm, "d1", EARLIER, _company="c1", _contact="p1")
    cid = (await connect_hubspot(ada, crm))["id"]
    for kind in ("deal", "contact", "company"):  # the worst order, one job each
        jobs = await sync(ada, cid, worker, sync_type="incremental", object_types=[kind])
        assert jobs[0]["status"] == "completed"
    acme, contact = await _company_id(ada, "Acme"), await _contact(ada)
    deal = (await _opps(ada, cid))["Deal d1"]
    assert contact["company_id"] == acme
    assert (deal["company_id"], deal["contact_id"]) == (acme, contact["id"])


async def test_many_waiting_deals_are_restored_although_one_fails(
    register: Callable[..., Any],
    crm: FakeCRM,
    worker: IntegrationWorker,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ada: Actor = await register("ada")
    monkeypatch.setattr(ingestion, "RESTORE_BATCH_SIZE", 3)
    for index in range(7):
        _deal(crm, f"d{index}", EARLIER, _contact="p1")
    cid = (await connect_hubspot(ada, crm))["id"]
    await _deal_job(ada, cid, worker)
    original = ingestion.IngestionEngine._restore_link
    failing = {(await _opps(ada, cid))["Deal d2"]["id"]}

    async def flaky(self: ingestion.IngestionEngine, kind: Any, mapping_id: uuid.UUID) -> bool:
        restored = await original(self, kind, mapping_id)
        mapping = await self.session.get(ExternalRecordMapping, mapping_id)
        if mapping is not None and str(mapping.internal_record_id) in failing:
            # A real database error AFTER the link was written: undone by the savepoint.
            await self.session.execute(text("SELECT 1 / 0"))
        return restored

    monkeypatch.setattr(ingestion.IngestionEngine, "_restore_link", flaky)
    crm.hubspot.put("contacts", "p1", EARLIER, firstname="Ada", lastname="Lovelace")
    job = (await sync(ada, cid, worker, sync_type="full", object_types=["contact"]))[0]
    assert job["status"] == "completed"
    assert "restored 6 contact link(s)" in (job["error_summary"] or "")
    assert "link_restore_failed:contact: 1 (e.g. d2)" in (job["error_summary"] or "")
    linked = {name for name, opp in (await _opps(ada, cid)).items() if opp["contact_id"]}
    assert len(linked) == 6 and "Deal d2" not in linked

    failing.clear()  # the next contact sync restores the last one
    await sync(ada, cid, worker, sync_type="incremental", object_types=["contact"])
    assert (await _opps(ada, cid))["Deal d2"]["contact_id"] is not None


async def test_a_duplicate_email_does_not_hold_the_cursor(
    register: Callable[..., Any], crm: FakeCRM, worker: IntegrationWorker, database: Database
) -> None:
    ada: Actor = await register("ada")
    for person in ("p1", "p2"):
        crm.hubspot.put(
            "contacts",
            person,
            EARLIER,
            firstname="A",
            lastname=person,
            email=f"{person}@acme.com",
        )
    cid = (await connect_hubspot(ada, crm))["id"]
    await sync(ada, cid, worker, sync_type="full", object_types=["contact"])
    changed = NOW - timedelta(hours=2)
    crm.hubspot.put(
        "contacts",
        "p1",
        changed,
        firstname="Ada",
        lastname="p1",
        email="p2@acme.com",
    )
    crm.hubspot.put("contacts", "p3", NOW - timedelta(hours=1), firstname="A", lastname="p3")
    job = (await sync(ada, cid, worker, sync_type="incremental", object_types=["contact"]))[0]
    assert job["status"] == "completed" and job["records_failed"] == 0
    assert "duplicate_value:email: 1" in (job["error_summary"] or "")
    people = {c["last_name"]: c for c in (await ada.get("/api/v1/contacts")).json()["items"]}
    assert (people["p1"]["first_name"], people["p1"]["email"]) == ("Ada", "p1@acme.com")
    async with database.session_factory() as session:
        value = await session.scalar(
            select(SyncCursor.cursor_value).where(
                SyncCursor.integration_connection_id == uuid.UUID(cid),
                SyncCursor.object_type == "contact",
            )
        )
    assert value is not None and datetime.fromisoformat(value) > changed


async def test_a_contact_edited_during_a_sync_keeps_the_edit(
    register: Callable[..., Any], crm: FakeCRM, worker: IntegrationWorker, database: Database
) -> None:
    ada: Actor = await register("ada")
    person = {"firstname": "Ada", "lastname": "Lovelace"}
    crm.hubspot.put("contacts", "p1", EARLIER, **person, jobtitle="Engineer")
    cid = (await connect_hubspot(ada, crm))["id"]
    await sync(ada, cid, worker, sync_type="full", object_types=["contact"])
    contact_id = uuid.UUID((await _contact(ada))["id"])
    crm.hubspot.put("contacts", "p1", NOW, **person, jobtitle="CTO")
    async with database.session_factory() as session:
        # An edit in REVNEX that is not committed yet: the sync must wait for it.
        await session.execute(
            update(Contact).where(Contact.id == contact_id).values(job_title="Founder")
        )
        running = asyncio.create_task(
            sync(ada, cid, worker, sync_type="incremental", object_types=["contact"])
        )
        await asyncio.sleep(1)
        assert not running.done()
        await session.commit()
    job = (await running)[0]
    assert job["conflicts"] == 1
    assert (await _contact(ada))["job_title"] == "Founder"


async def test_restoring_links_stays_inside_the_organization(
    register: Callable[..., Any], crm: FakeCRM, worker: IntegrationWorker
) -> None:
    ada: Actor = await register("ada")
    bob: Actor = await register("bob")
    _deal(crm, "d1", EARLIER, _company="c9")
    ada_cid = (await connect_hubspot(ada, crm))["id"]
    await _deal_job(ada, ada_cid, worker)
    # Another organization imports a company with the same CRM id.
    crm.hubspot.portal_id = "777"
    crm.hubspot.put("companies", "c9", EARLIER, name="Globex", domain="globex.com")
    bob_cid = (await connect_hubspot(bob, crm, code="bob-code"))["id"]
    job = (await sync(bob, bob_cid, worker, sync_type="full", object_types=["company"]))[0]
    assert job["records_created"] == 1 and "restored" not in (job["error_summary"] or "")
    assert (await _opps(ada, ada_cid))["Deal d1"]["company_id"] is None


async def test_contacts_of_a_company_deleted_in_revnex_do_not_hold_the_cursor(
    register: Callable[..., Any], crm: FakeCRM, worker: IntegrationWorker
) -> None:
    ada: Actor = await register("ada")
    crm.hubspot.put("companies", "c1", EARLIER, name="Acme", domain="acme.com")
    cid = (await connect_hubspot(ada, crm))["id"]
    await sync(ada, cid, worker, sync_type="full", object_types=["company"])
    deleted = await ada.delete(f"/api/v1/companies/{await _company_id(ada, 'Acme')}")
    assert deleted.status_code == 204
    crm.hubspot.put(
        "contacts", "p1", EARLIER, firstname="Ada", lastname="Lovelace", associatedcompanyid="c1"
    )
    job = (await sync(ada, cid, worker, sync_type="full", object_types=["contact"]))[0]
    assert job["status"] == "completed" and job["records_created"] == 1
    assert "association_deleted_in_revnex:company: 1" in (job["error_summary"] or "")
    assert (await _contact(ada))["company_id"] is None


async def test_filling_in_a_missing_currency_does_not_freeze_the_amount(
    register: Callable[..., Any], crm: FakeCRM, worker: IntegrationWorker
) -> None:
    ada: Actor = await register("ada")
    crm.hubspot.undefined_properties = {"deal_currency_code"}  # single-currency portal
    _deal(crm, "d1", amount="1000")
    cid = (await connect_hubspot(ada, crm))["id"]
    await _deal_job(ada, cid, worker)
    url = f"{OPPS}/{(await _opps(ada, cid))['Deal d1']['id']}"
    # An unrelated edit no longer needs the currency ...
    staged = await ada.patch(url, json={"probability": "40"})
    assert staged.status_code == 200 and staged.json()["currency"] is None
    # ... and adding it does not disconnect the amount from the CRM.
    assert (await ada.patch(url, json={"currency": "USD"})).status_code == 200
    _deal(crm, "d1", NOW, amount="2500")
    job = await _deal_job(ada, cid, worker, sync_type="incremental")
    after = (await _opps(ada, cid))["Deal d1"]
    assert (after["amount"], after["currency"]) == ("2500.00", "USD")
    assert job["conflicts"] == 0
    # The CRM starts to send the same currency, with a new amount.
    crm.hubspot.undefined_properties = set()
    _deal(crm, "d1", datetime.now(UTC), amount="3000", deal_currency_code="USD")
    job = await _deal_job(ada, cid, worker)
    after = (await _opps(ada, cid))["Deal d1"]
    assert (after["amount"], after["currency"]) == ("3000.00", "USD")
    assert job["conflicts"] == 0


async def test_missing_company_warning_survives_a_failed_attempt(
    register: Callable[..., Any],
    crm: FakeCRM,
    worker: IntegrationWorker,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ada: Actor = await register("ada")
    crm.hubspot.put(
        "contacts", "p1", EARLIER, firstname="Ada", lastname="Lovelace", associatedcompanyid="c9"
    )
    cid = (await connect_hubspot(ada, crm))["id"]
    original = HubSpotProvider.fetch_page

    async def limited_after_page_1(self: HubSpotProvider, *args: Any, **kwargs: Any) -> RecordPage:
        if kwargs["page_token"]:
            raise ProviderError(ProviderErrorCode.RATE_LIMITED, "slow down")
        return dataclasses.replace(await original(self, *args, **kwargs), next_page_token="2")

    # Page 1 is committed; the job then fails and is scheduled for a retry.
    monkeypatch.setattr(HubSpotProvider, "fetch_page", limited_after_page_1)
    job = (await sync(ada, cid, worker, sync_type="full", object_types=["contact"]))[0]
    assert job["status"] == "pending"
    assert (await _contact(ada))["company_id"] is None
    events = (await ada.get(f"{BASE}/{cid}/events")).json()["items"]
    warned = [e for e in events if e["event_type"] == "sync.company_links_missing"]
    assert len(warned) == 1 and warned[0]["metadata"]["external_ids"] == ["p1"]


async def test_closed_deals_survive_unusable_crm_values(
    register: Callable[..., Any], crm: FakeCRM, worker: IntegrationWorker
) -> None:
    ada: Actor = await register("ada")
    won = {"hs_is_closed_won": "true", "hs_is_closed": "true"}
    _deal(crm, "d1", EARLIER, **won, closedate="2026-10-01T00:00:00Z")
    cid = (await connect_hubspot(ada, crm))["id"]
    await _deal_job(ada, cid, worker)
    for hours, props in (
        (3, {**won, "closedate": "31/03/2027"}),
        (2, {"hs_is_closed_won": None, "hs_is_closed_lost": None, "hs_is_closed": "true"}),
    ):
        _deal(crm, "d1", NOW - timedelta(hours=hours), **props)
        await _deal_job(ada, cid, worker)
        deal = (await _opps(ada, cid))["Deal d1"]
        assert (deal["status"], deal["actual_close_date"]) == ("won", "2026-10-01")


# --- cursor safety and concurrency ----------------------------------------------------------


async def test_retryable_failures_hold_the_cursor_until_they_succeed(
    register: Callable[..., Any],
    crm: FakeCRM,
    worker: IntegrationWorker,
    database: Database,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ada: Actor = await register("ada")
    assert ada.organization_id
    t1, t2, t3 = (NOW - timedelta(hours=h) for h in (3, 2, 1))
    cid = (await connect_hubspot(ada, crm))["id"]
    _deal(crm, "d0", NOW - timedelta(days=5))
    await _deal_job(ada, cid, worker)  # establishes a cursor
    for deal_id, when in (("d1", t1), ("d2", t2), ("d3", t3)):
        _deal(crm, deal_id, when)
    _deal(crm, "d-noname", t1, dealname=None)  # permanently invalid: never blocks

    original = ingestion.IngestionEngine._apply_opportunity
    failing = {"d2"}

    async def flaky(self: ingestion.IngestionEngine, record: ExternalRecord) -> Any:
        if record.external_id in failing:
            raise IntegrityError("INSERT", {}, Exception("concurrent insert"))
        return await original(self, record)

    monkeypatch.setattr(ingestion.IngestionEngine, "_apply_opportunity", flaky)
    job = await _deal_job(ada, cid, worker, sync_type="incremental")
    assert job["records_created"] == 2 and job["records_failed"] == 1
    assert job["records_skipped"] == 1  # the nameless deal: reported, not retried forever
    held = await _cursor(database, cid)
    assert held is not None and held <= t2  # never past the failed record

    failing.clear()  # the transient problem is gone
    retry = await _deal_job(ada, cid, worker, sync_type="incremental")
    assert retry["records_created"] == 1  # d2 now imported (d1/d3 unchanged)
    names = set(await _opps(ada, cid))
    assert {"Deal d0", "Deal d1", "Deal d2", "Deal d3"} <= names
    moved = await _cursor(database, cid)
    assert moved is not None and moved > held  # and the cursor moves on again


async def test_concurrent_sync_of_the_same_connection_is_refused(
    register: Callable[..., Any],
    crm: FakeCRM,
    runtime: IntegrationRuntime,
    app_database: Database,
    database: Database,
) -> None:
    ada: Actor = await register("ada")
    assert ada.organization_id
    _deal(crm, "d1")
    cid = (await connect_hubspot(ada, crm))["id"]
    requested = await ada.post(
        f"{BASE}/{cid}/sync", json={"sync_type": "full", "object_types": ["deal"]}
    )
    job_id = uuid.UUID(requested.json()["jobs"][0]["id"])
    org = uuid.UUID(ada.organization_id)
    assert runtime.queue is not None
    # Another worker is syncing this connection right now (holds the lock).
    assert await runtime.queue.acquire_connection_lock(uuid.UUID(cid), "other-worker", 30_000)
    assert await run_sync_job(app_database, runtime, org, job_id, worker_id="w1") == JobResult.BUSY
    await runtime.queue.release_connection_lock(uuid.UUID(cid), "other-worker")
    async with database.session_factory() as session:
        job = await session.get(SyncJob, job_id)
    assert job is not None and job.status == "pending"  # re-queued, not lost
    assert await count(database, Opportunity, ada.organization_id) == 0


# --- legacy staged deals ----------------------------------------------------------------


async def test_staged_deals_are_rebuilt_once_and_kept(
    register: Callable[..., Any], crm: FakeCRM, worker: IntegrationWorker, database: Database
) -> None:
    ada: Actor = await register("ada")
    assert ada.organization_id
    _deal(crm, "d-old", EARLIER)
    cid = (await connect_hubspot(ada, crm))["id"]
    await _deal_job(ada, cid, worker)
    # Simulate a Sprint 3 database: a staged deal and no opportunity for it.
    async with database.session_factory() as session:
        session.add(
            ExternalObject(
                organization_id=uuid.UUID(ada.organization_id),
                integration_connection_id=uuid.UUID(cid),
                provider="hubspot",
                object_type="deal",
                external_record_id="d-staged",
                name="Staged deal",
                data={"amount": "10"},
            )
        )
        await session.commit()
    _deal(crm, "d-staged", NOW - timedelta(days=30), dealname="Staged deal")  # older than cursor
    before = len(crm.hubspot.calls)
    job = await _deal_job(ada, cid, worker, sync_type="incremental")
    assert job["status"] == "completed"
    # Forced one FULL read (list endpoint), so even old staged deals come back.
    assert ("GET", "/crm/v3/objects/deals") in crm.hubspot.calls[before:]
    assert "Staged deal" in await _opps(ada, cid)
    assert await count(database, ExternalObject, ada.organization_id) == 1  # kept
    events = (await ada.get(f"{BASE}/{cid}/events")).json()["items"]
    assert any(e["event_type"] == "sync.staged_deals_rebuilt" for e in events)
    connection = (await ada.get(f"{BASE}/{cid}")).json()
    assert connection["records_synced"] == 2  # counted once (as the opportunities)
    # Only once: the next incremental sync uses search again.
    before = len(crm.hubspot.calls)
    await _deal_job(ada, cid, worker, sync_type="incremental")
    assert ("GET", "/crm/v3/objects/deals") not in crm.hubspot.calls[before:]


# --- Salesforce ---------------------------------------------------------------------------


async def test_salesforce_opportunities_exact_amounts_and_outcomes(
    register: Callable[..., Any], crm: FakeCRM, worker: IntegrationWorker
) -> None:
    ada: Actor = await register("ada")
    _seed_salesforce(crm)
    stamp = sf_stamp(EARLIER)
    crm.salesforce.rows["Opportunity"] = [
        {
            "Id": "006A",
            "Name": "Open one",
            "Amount": 1234567.89,
            "StageName": "Prospecting",
            "CloseDate": "2027-01-31",
            "Probability": 20,
            "IsClosed": False,
            "IsWon": False,
            "AccountId": "001A",
            "SystemModstamp": stamp,
        },
        {
            "Id": "006B",
            "Name": "Won one",
            "Amount": 0.1,
            "StageName": "Closed Won",
            "CloseDate": "2026-10-10",
            "Probability": 100,
            "IsClosed": True,
            "IsWon": True,
            "AccountId": None,
            "SystemModstamp": stamp,
        },
        {
            "Id": "006C",
            "Name": "Lost one",
            "Amount": None,
            "StageName": "Closed Lost",
            "CloseDate": "2026-09-09",
            "Probability": 0,
            "IsClosed": True,
            "IsWon": False,
            "AccountId": "001-not-imported",
            "SystemModstamp": stamp,
        },
    ]
    cid = (await connect_salesforce(ada, crm))["id"]
    jobs = await sync(ada, cid, worker, sync_type="full")
    deal_job = next(j for j in jobs if j["object_type"] == "deal")
    assert deal_job["records_created"] == 3
    opps = await _opps(ada, cid)
    initech = next(
        c for c in (await ada.get("/api/v1/companies")).json()["items"] if c["name"] == "Initech"
    )
    open_one = opps["Open one"]
    assert open_one["amount"] == "1234567.89"  # exact: parsed as Decimal, never float
    assert open_one["currency"] is None  # single-currency org: never assumed
    assert open_one["probability"] == "20.00" and open_one["status"] == "open"
    assert open_one["expected_close_date"] == "2027-01-31"
    assert open_one["company_id"] == initech["id"] and open_one["contact_id"] is None
    won = opps["Won one"]
    assert won["amount"] == "0.10" and won["status"] == "won"
    assert won["actual_close_date"] == "2026-10-10" and won["company_id"] is None
    lost = opps["Lost one"]
    assert lost["status"] == "lost" and lost["amount"] is None and lost["currency"] is None
    summary = deal_job["error_summary"] or ""
    assert "currency_unknown: 2" in summary
    assert "association_pending:company: 1" in summary
    assert crm.salesforce.describe_calls == 1
    assert not any("CurrencyIsoCode" in q for q in crm.salesforce.queries)


async def test_salesforce_multi_currency_and_incremental_update(
    register: Callable[..., Any], crm: FakeCRM, worker: IntegrationWorker
) -> None:
    crm.salesforce.multi_currency = True
    ada: Actor = await register("ada")
    _seed_salesforce(crm)
    row = {
        "Id": "006A",
        "Name": "Euro deal",
        "Amount": 5000,
        "CurrencyIsoCode": "EUR",
        "StageName": "Negotiation",
        "CloseDate": "2027-02-01",
        "Probability": 70,
        "IsClosed": False,
        "IsWon": False,
        "AccountId": "001A",
        "SystemModstamp": sf_stamp(EARLIER),
    }
    crm.salesforce.rows["Opportunity"] = [row]
    cid = (await connect_salesforce(ada, crm))["id"]
    await _deal_job(ada, cid, worker)
    opp = (await _opps(ada, cid))["Euro deal"]
    assert (opp["amount"], opp["currency"]) == ("5000.00", "EUR")
    assert any("CurrencyIsoCode" in q for q in crm.salesforce.queries)
    crm.salesforce.rows["Opportunity"] = [
        row
        | {
            "IsClosed": True,
            "IsWon": True,
            "StageName": "Closed Won",
            "CloseDate": "2026-11-25",
            "SystemModstamp": sf_stamp(NOW),
        }
    ]
    job = await _deal_job(ada, cid, worker, sync_type="incremental")
    assert job["records_updated"] == 1
    after = (await _opps(ada, cid))["Euro deal"]
    assert after["status"] == "won" and after["actual_close_date"] == "2026-11-25"
    assert after["expected_close_date"] == "2027-02-01"  # the open-time target is kept


# --- tenancy and logging ------------------------------------------------------------------


async def test_same_crm_record_in_two_organizations_stays_separate(
    register: Callable[..., Any], crm: FakeCRM, worker: IntegrationWorker, database: Database
) -> None:
    ada: Actor = await register("ada")
    bob: Actor = await register("bob")
    assert ada.organization_id and bob.organization_id
    _deal(crm, "d1")
    a_cid = (await connect_hubspot(ada, crm, code="code-a"))["id"]
    b_cid = (await connect_hubspot(bob, crm, code="code-b"))["id"]
    await _deal_job(ada, a_cid, worker)
    await _deal_job(bob, b_cid, worker)
    a_opp = (await _opps(ada, a_cid))["Deal d1"]
    b_opp = (await _opps(bob, b_cid))["Deal d1"]
    assert a_opp["id"] != b_opp["id"]
    assert await count(database, Opportunity, ada.organization_id) == 1
    assert await count(database, Opportunity, bob.organization_id) == 1
    # Neither can read the other's opportunity, nor list it via the other's connection.
    assert (await ada.get(f"{OPPS}/{b_opp['id']}")).status_code == 404
    assert await _opps(ada, b_cid) == {}


async def test_deal_sync_logs_and_summaries_hold_no_secrets_or_values(
    register: Callable[..., Any],
    crm: FakeCRM,
    worker: IntegrationWorker,
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.DEBUG)
    ada: Actor = await register("ada")
    crm.hubspot.undefined_properties = {"deal_currency_code"}
    _deal(crm, "d1", amount="777.77", dealname="Secret Merger Project")
    cid = (await connect_hubspot(ada, crm))["id"]
    job = await _deal_job(ada, cid, worker)
    summary = job["error_summary"] or ""
    assert "d1" in summary  # external ids only...
    assert "777" not in summary and "Secret Merger" not in summary  # ...never values
    logged = "\n".join(str(record.__dict__) for record in caplog.records)
    for secret in ("hs-access-", "hs-refresh-", "hs-secret"):
        assert secret not in logged
