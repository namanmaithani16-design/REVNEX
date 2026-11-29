"""Deterministic buying signals, signals-v1 (Sprint 4D-3), end to end.

Real PostgreSQL (API, worker and ingestion as ``revnex_app`` under RLS), real
Redis for the worker. CRM data comes from the MOCKED providers in
tests/fake_crm.py (synthetic): nothing here proves live HubSpot/Salesforce
behaviour. The owner connection (``database``) only arranges history the API
cannot create (old snapshots, expired signals) and inspects results.

The integration fixtures (``crm``, ``worker``...) are imported from
test_integrations.py and injected by pytest BY NAME (ruff F811 is expected).
"""

# ruff: noqa: F811

import asyncio
import dataclasses
import uuid
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from sqlalchemy import select, text
from sqlalchemy.exc import IntegrityError

from app.db.session import Database
from app.db.tenancy import set_current_organization
from app.modules.audit.models import AuditEvent
from app.modules.engagement.refresh import refresh_all
from app.modules.integrations import ingestion
from app.modules.integrations.providers.base import ExternalRecord, parse_timestamp
from app.modules.integrations.worker import IntegrationWorker
from app.modules.opportunities import service as opportunities_service
from app.modules.signals import detection
from app.modules.signals.detection import detect_engagement_rising
from app.modules.signals.models import BuyingSignal, BuyingSignalEvent
from app.modules.signals.rules import Rule
from tests.fake_crm import FakeCRM, sf_stamp
from tests.integration.conftest import Actor
from tests.integration.test_integrations import (  # noqa: F401 - fixtures used by name
    app,
    connect_hubspot,
    connect_salesforce,
    crm,
    redis_client,
    runtime,
    settings,
    sync,
    worker,
)

SIGNALS = "/api/v1/signals"
OPPS = "/api/v1/opportunities"


def _ago(days: float) -> str:
    return (datetime.now(UTC) - timedelta(days=days)).isoformat()


async def _company(actor: Actor, name: str = "Acme") -> str:
    response = await actor.post("/api/v1/companies", json={"name": name})
    assert response.status_code == 201, response.text
    company_id: str = response.json()["id"]
    return company_id


async def _activity(actor: Actor, company: str, kind: str, days: float, **extra: Any) -> str:
    response = await actor.post(
        "/api/v1/activities",
        json={
            "activity_type": kind,
            "title": f"{kind} {days}",
            "occurred_at": _ago(days),
            "company_id": company,
            **extra,
        },
    )
    assert response.status_code == 201, response.text
    activity_id: str = response.json()["id"]
    return activity_id


async def _derived(database: Database, company: str, rule: str | None = None) -> list[BuyingSignal]:
    async with database.session_factory() as session:
        query = select(BuyingSignal).where(
            BuyingSignal.company_id == uuid.UUID(company), BuyingSignal.source == "derived"
        )
        if rule:
            query = query.where(BuyingSignal.signal_type == rule)
        rows = await session.scalars(query.order_by(BuyingSignal.created_at, BuyingSignal.id))
        return list(rows)


async def _events(database: Database, signal_id: uuid.UUID | str) -> list[BuyingSignalEvent]:
    async with database.session_factory() as session:
        rows = await session.scalars(
            select(BuyingSignalEvent)
            .where(BuyingSignalEvent.signal_id == uuid.UUID(str(signal_id)))
            .order_by(BuyingSignalEvent.created_at, BuyingSignalEvent.id)
        )
        return list(rows)


async def _owner_sql(database: Database, sql: str, **params: Any) -> None:
    async with database.engine.begin() as connection:
        await connection.execute(text(sql), params)


# --- inbound_interest / meeting_momentum ------------------------------------------------------


def _utc(days_ago: int, hour: int = 12, minute: int = 0) -> datetime:
    """A fixed UTC time on the calendar day ``days_ago`` days before today
    (days_ago >= 1 is always in the past, so it counts as completed)."""
    day = datetime.now(UTC).date() - timedelta(days=days_ago)
    return datetime(day.year, day.month, day.day, hour, minute, tzinfo=UTC)


async def _activity_at(actor: Actor, company: str, kind: str, at: datetime, **extra: Any) -> str:
    response = await actor.post(
        "/api/v1/activities",
        json={
            "activity_type": kind,
            "title": kind,
            "occurred_at": at.isoformat(),
            "company_id": company,
            **extra,
        },
    )
    assert response.status_code == 201, response.text
    activity_id: str = response.json()["id"]
    return activity_id


async def test_inbound_interest_detect_refresh_and_evidence_removed(
    register: Callable[..., Any], database: Database
) -> None:
    ada: Actor = await register("ada")
    company = await _company(ada)
    inbound = {"direction": "inbound"}
    await _activity_at(ada, company, "call", _utc(1), direction="outbound")  # never intent
    await _activity_at(ada, company, "note", _utc(2))  # notes never count
    future = datetime.now(UTC) + timedelta(days=2)
    await _activity_at(ada, company, "call", future, **inbound)  # scheduled: never counts
    first = await _activity_at(ada, company, "call", _utc(5, 12, 0), **inbound)
    same_day = await _activity_at(ada, company, "email", _utc(5, 12, 30), **inbound)
    # Two inbound activities on ONE UTC calendar day: not enough.
    assert await _derived(database, company, "inbound_interest") == []

    second = await _activity_at(ada, company, "email", _utc(2), **inbound)
    (signal,) = await _derived(database, company, "inbound_interest")
    assert signal.status == "active" and signal.model_version == "signals-v1"
    assert signal.created_by_user_id is None and signal.reason.startswith("Inbound calls")
    assert (signal.severity, signal.confidence) == ("medium", "medium")
    assert signal.evidence["days"] == [_utc(5).date().isoformat(), _utc(2).date().isoformat()]
    assert signal.evidence["counts"] == {"call": 1, "email": 2}
    assert set(signal.evidence["activity_ids"]) == {first, same_day, second}
    assert signal.observed_at == _utc(5) and signal.last_observed_at == _utc(2)
    assert signal.expires_at == _utc(2) + timedelta(days=14)
    shown = (await ada.get(f"{SIGNALS}/{signal.id}")).json()
    assert shown["source"] == "derived" and shown["model_version"] == "signals-v1"
    assert datetime.fromisoformat(shown["last_observed_at"]) == signal.last_observed_at

    # A newer inbound activity refreshes the SAME signal (no duplicate).
    third = await _activity_at(ada, company, "call", _utc(1), **inbound)
    (refreshed,) = await _derived(database, company, "inbound_interest")
    assert refreshed.id == signal.id and third in refreshed.evidence["activity_ids"]
    assert refreshed.last_observed_at == _utc(1)
    assert refreshed.expires_at == _utc(1) + timedelta(days=14)
    assert [e.event_type for e in await _events(database, signal.id)] == ["detected", "refreshed"]

    # Deleting the later activities leaves only ONE inbound day: auto-resolved.
    for activity in (third, second):
        assert (await ada.delete(f"/api/v1/activities/{activity}")).status_code == 204
    (resolved,) = await _derived(database, company, "inbound_interest")
    assert resolved.status == "resolved" and resolved.status_changed_by_user_id is None
    last = (await _events(database, resolved.id))[-1]
    assert last.event_type == "auto_resolved" and last.details == {
        "reason_code": "evidence_removed"
    }
    assert str(last.actor_user_id) == ada.user_id  # whose change caused it
    # Automatic detection never writes audit events.
    async with database.session_factory() as session:
        audit = await session.scalars(
            select(AuditEvent.event_type).where(AuditEvent.event_type.startswith("signal."))
        )
        assert list(audit) == []


async def test_meeting_momentum_and_manual_signals_untouched(
    register: Callable[..., Any], database: Database
) -> None:
    ada: Actor = await register("ada")
    company = await _company(ada)
    manual = await ada.post(
        f"/api/v1/companies/{company}/signals",
        json={"signal_type": "champion_identified", "reason": "VP Sales champions us"},
    )
    await _activity(ada, company, "meeting", 1)
    await _activity(ada, company, "meeting", -3)  # scheduled: never counts
    assert await _derived(database, company, "meeting_momentum") == []
    await _activity(ada, company, "meeting", 4)
    (signal,) = await _derived(database, company, "meeting_momentum")
    assert signal.evidence["counts"] == {"meeting": 2}
    after = (await ada.get(f"{SIGNALS}/{manual.json()['id']}")).json()
    assert after == manual.json() | {"updated_at": after["updated_at"]}  # unchanged
    assert after["evidence"] == {} and after["updated_at"] == manual.json()["updated_at"]
    listed = (await ada.get(f"/api/v1/companies/{company}/signals")).json()["items"]
    assert {(i["source"], i["signal_type"]) for i in listed} == {
        ("manual", "champion_identified"),
        ("derived", "meeting_momentum"),
    }


async def test_user_dismissal_keeps_the_pattern_quiet_until_expiry_then_new_episode(
    register: Callable[..., Any], database: Database
) -> None:
    ada: Actor = await register("ada")
    company = await _company(ada)
    await _activity(ada, company, "meeting", 1)
    await _activity(ada, company, "meeting", 3)
    (signal,) = await _derived(database, company, "meeting_momentum")
    assert (await ada.post(f"{SIGNALS}/{signal.id}/dismiss", json={})).status_code == 200
    await _activity(ada, company, "meeting", 0.5)  # pattern still holds: stays quiet
    assert [s.status for s in await _derived(database, company, "meeting_momentum")] == [
        "dismissed"
    ]
    # After the dismissed signal's expiry, a new qualifying activity starts a new episode.
    await _owner_sql(
        database,
        "UPDATE buying_signals SET observed_at = now() - interval '40 days', "
        "expires_at = now() - interval '1 day' WHERE id = :id",
        id=str(signal.id),
    )
    await _activity(ada, company, "meeting", 0.2)
    episodes = await _derived(database, company, "meeting_momentum")
    assert [s.status for s in episodes] == ["dismissed", "active"]
    # Reactivating the old one would create two active -> 409, not a 500.
    response = await ada.post(f"{SIGNALS}/{signal.id}/reactivate", json={})
    assert response.status_code == 409
    assert response.json()["error"]["code"] == "active_signal_exists"


async def test_expired_active_signal_is_superseded_by_a_new_episode(
    register: Callable[..., Any], database: Database
) -> None:
    ada: Actor = await register("ada")
    company = await _company(ada)
    await _activity(ada, company, "meeting", 1)
    await _activity(ada, company, "meeting", 2)
    (old,) = await _derived(database, company, "meeting_momentum")
    await _owner_sql(
        database,
        "UPDATE buying_signals SET observed_at = now() - interval '40 days', "
        "expires_at = now() - interval '1 hour' WHERE id = :id",
        id=str(old.id),
    )
    assert (await ada.get(f"{SIGNALS}/{old.id}")).json()["effective_status"] == "expired"
    await _activity(ada, company, "meeting", 0.1)
    old_now, new = await _derived(database, company, "meeting_momentum")
    assert old_now.id == old.id and old_now.status == "resolved" and new.status == "active"
    assert (await _events(database, old.id))[-1].details == {
        "reason_code": "superseded_after_expiry"
    }


async def test_concurrent_activity_writes_create_one_active_pattern_signal(
    register: Callable[..., Any], database: Database
) -> None:
    ada: Actor = await register("ada")
    company = await _company(ada)
    await _activity(ada, company, "meeting", 5)
    await asyncio.gather(*(_activity(ada, company, "meeting", d) for d in (1, 2, 3)))
    signals = await _derived(database, company, "meeting_momentum")
    assert len(signals) == 1 and signals[0].status == "active"
    assert len(signals[0].evidence["days"]) == 4
    assert [e.event_type for e in await _events(database, signals[0].id)].count("detected") == 1


# --- engagement_rising ------------------------------------------------------------------------


async def _snapshot(
    database: Database, org: str, company: str, category: str | None, days_ago: float
) -> None:
    status = "scored" if category else "insufficient_data"
    score = {"low": 30, "medium": 55, "high": 80}.get(category or "")
    await _owner_sql(
        database,
        "INSERT INTO engagement_snapshots (organization_id, company_id, model_version, status, "
        "score, category, factors, coverage, reason, window_start, as_of, trigger, computed_at) "
        "VALUES (:org, :company, 'engagement-v1', :status, :score, :category, '[]', "
        "'{\"confidence\": \"normal\"}', NULL, now() - interval '90 days', now(), 'daily_refresh', "
        "now() - make_interval(secs => :secs))",
        org=org,
        company=company,
        status=status,
        score=score,
        category=category,
        secs=days_ago * 86400,
    )


async def test_engagement_rising_via_activity_hook_and_daily_refresh(
    register: Callable[..., Any], database: Database, app_database: Database
) -> None:
    ada: Actor = await register("ada")
    assert ada.organization_id
    company = await _company(ada)
    await _snapshot(database, ada.organization_id, company, "low", 40)  # 40 days ago: Low
    # Engagement example A (97, High), logged now -> the hooks snapshot High.
    await _activity(ada, company, "call", 3, direction="inbound")
    await _activity(ada, company, "meeting", 10)
    for days in (17, 18, 24, 25):
        await _activity(ada, company, "email", days, direction="outbound")
    await _activity(ada, company, "meeting", 31)
    # Engagement climbs Low -> Medium -> High while the activities are logged:
    # the Medium signal is superseded by the High one (facts are immutable).
    rising = await _derived(database, company, "engagement_rising")
    assert [(s.status, s.severity) for s in rising][-1] == ("active", "high")
    assert all(s.status == "resolved" for s in rising[:-1])
    signal = rising[-1]
    assert signal.confidence == "medium"
    assert signal.evidence["previous"]["category"] == "low"
    assert signal.evidence["current"]["category"] == "high"

    later = datetime.now(UTC) + timedelta(hours=1)
    await refresh_all(app_database, now=later)
    await refresh_all(app_database, now=later)  # idempotent
    after = await _derived(database, company, "engagement_rising")
    assert [s.id for s in after if s.status == "active"] == [signal.id]
    assert len(after) == len(rising)  # the daily runs added nothing


async def test_engagement_rising_needs_scored_history_and_supersedes_on_new_facts(
    register: Callable[..., Any], database: Database, app_database: Database
) -> None:
    ada: Actor = await register("ada")
    assert ada.organization_id
    org = uuid.UUID(ada.organization_id)
    company = await _company(ada)

    async def evaluate() -> None:
        async with app_database.session_factory() as session:
            await set_current_organization(session, org)
            await detect_engagement_rising(session, org, uuid.UUID(company), now=datetime.now(UTC))
            await session.commit()

    await _snapshot(database, ada.organization_id, company, None, 40)  # insufficient back then
    await _snapshot(database, ada.organization_id, company, "medium", 1)
    await evaluate()
    assert await _derived(database, company, "engagement_rising") == []  # no comparable past

    await _snapshot(database, ada.organization_id, company, "low", 35)  # scored past: Low
    await evaluate()
    (medium,) = await _derived(database, company, "engagement_rising")
    assert medium.severity == "medium"
    await _snapshot(database, ada.organization_id, company, "high", 0.01)  # now High
    await evaluate()
    old, new = await _derived(database, company, "engagement_rising")
    assert old.id == medium.id and old.status == "resolved" and new.severity == "high"
    assert (await _events(database, old.id))[-1].details == {"reason_code": "superseded"}
    await _snapshot(database, ada.organization_id, company, "low", 0.001)  # fell back
    await evaluate()
    assert (await _derived(database, company, "engagement_rising"))[-1].status == "resolved"


# --- manual opportunities ---------------------------------------------------------------------


async def test_manual_opportunity_rules_and_stable_revision_keys(
    register: Callable[..., Any], database: Database
) -> None:
    ada: Actor = await register("ada")
    company = await _company(ada)
    created = await ada.post(
        OPPS,
        json={
            "name": "Renewal",
            "company_id": company,
            "amount": "1000.00",
            "currency": "USD",
            "probability": "40",
        },
    )
    opp = created.json()
    assert opp["change_revision"] == 0 and opp["external_created_at"] is None
    (new,) = await _derived(database, company, "new_opportunity")
    assert new.dedup_key == f"new_opportunity:{opp['id']}" and str(new.opportunity_id) == opp["id"]
    assert (await ada.post(OPPS, json={"name": "No company"})).status_code == 201  # no signal

    async def patch(**body: Any) -> dict[str, Any]:
        response = await ada.patch(f"{OPPS}/{opp['id']}", json=body)
        assert response.status_code == 200, response.text
        result: dict[str, Any] = response.json()
        return result

    assert (await patch(probability="60"))["change_revision"] == 1
    await patch(probability="60")  # identical replay: no change, no revision, no signal
    assert (await patch(probability="70"))["change_revision"] == 2  # 60 -> 70: +10
    await patch(probability="40")
    await patch(probability="60")  # a genuine repeat of 40 -> 60 (new revision)
    probability = await _derived(database, company, "opportunity_probability_increased")
    assert [
        (s.evidence["from"], s.evidence["to"], s.evidence["revision"]) for s in probability
    ] == [
        ("40.00", "60.00", 1),
        ("60.00", "70.00", 2),
        ("40.00", "60.00", 4),
    ]
    assert [s.severity for s in probability] == ["medium", "high", "medium"]
    assert len({s.dedup_key for s in probability}) == 3

    await patch(amount="1199.99")  # +19.999 %: no
    await patch(amount="1440.00")  # +20 % of 1199.99 (= 1439.988): yes
    await patch(amount="5000.00", currency="EUR")  # currency changed: never compared
    value = await _derived(database, company, "opportunity_value_increased")
    assert [(s.evidence["from"], s.evidence["to"], s.evidence["currency"]) for s in value] == [
        ("1199.99", "1440.00", "USD")
    ]

    # Won: the deal's active DERIVED signals are resolved; manual ones untouched.
    manual = await ada.post(
        f"/api/v1/companies/{company}/signals",
        json={
            "signal_type": "budget_confirmed",
            "reason": "Budget ok",
            "opportunity_id": opp["id"],
        },
    )
    await patch(status="won")
    deal_signals = [
        s for s in await _derived(database, company) if s.opportunity_id == uuid.UUID(opp["id"])
    ]
    # new_opportunity + three probability signals + one value signal, all active before.
    assert sorted(s.signal_type for s in deal_signals) == [
        "new_opportunity",
        "opportunity_probability_increased",
        "opportunity_probability_increased",
        "opportunity_probability_increased",
        "opportunity_value_increased",
    ]
    for signal in deal_signals:
        assert signal.status == "resolved" and signal.status_changed_by_user_id is None
        last = (await _events(database, signal.id))[-1]
        assert (last.event_type, last.details) == (
            "auto_resolved",
            {"reason_code": "opportunity_closed"},
        )
    assert (await ada.get(f"{SIGNALS}/{manual.json()['id']}")).json()["status"] == "active"


async def test_failed_update_rolls_back_signal_and_revision(
    register: Callable[..., Any], database: Database, monkeypatch: pytest.MonkeyPatch
) -> None:
    ada: Actor = await register("ada")
    company = await _company(ada)
    opp = (
        await ada.post(OPPS, json={"name": "R", "company_id": company, "probability": "10"})
    ).json()
    real = opportunities_service.detect_opportunity_signals

    async def detect_then_fail(*args: Any, **kwargs: Any) -> Any:
        await real(*args, **kwargs)
        raise RuntimeError("injected failure")

    monkeypatch.setattr(opportunities_service, "detect_opportunity_signals", detect_then_fail)
    failed = await ada.patch(f"{OPPS}/{opp['id']}", json={"probability": "50"})
    assert failed.status_code == 500
    monkeypatch.undo()
    current = (await ada.get(f"{OPPS}/{opp['id']}")).json()
    assert current["probability"] == "10.00" and current["change_revision"] == 0
    assert await _derived(database, company, "opportunity_probability_increased") == []
    # The retry is the same change (revision 1) and records exactly one signal.
    assert (await ada.patch(f"{OPPS}/{opp['id']}", json={"probability": "50"})).status_code == 200
    (signal,) = await _derived(database, company, "opportunity_probability_increased")
    assert signal.evidence["revision"] == 1


async def test_concurrent_patches_get_distinct_revisions_and_no_duplicates(
    register: Callable[..., Any], database: Database
) -> None:
    ada: Actor = await register("ada")
    company = await _company(ada)
    opp = (
        await ada.post(OPPS, json={"name": "R", "company_id": company, "probability": "40"})
    ).json()
    results = await asyncio.gather(
        ada.patch(f"{OPPS}/{opp['id']}", json={"probability": "60"}),
        ada.patch(f"{OPPS}/{opp['id']}", json={"probability": "70"}),
    )
    assert all(r.status_code == 200 for r in results)
    # Serialized by the row lock: each PATCH saw the other's result, so both
    # changes were applied (revisions 1 and 2) and nothing was lost.
    assert sorted(r.json()["change_revision"] for r in results) == [1, 2]
    last = max(results, key=lambda r: r.json()["change_revision"]).json()
    final = (await ada.get(f"{OPPS}/{opp['id']}")).json()
    assert final["change_revision"] == 2 and final["probability"] == last["probability"]
    signals = await _derived(database, company, "opportunity_probability_increased")
    transitions = [(s.evidence["from"], s.evidence["to"], s.evidence["revision"]) for s in signals]
    if final["probability"] == "70.00":  # order: 40 -> 60 (rev 1), then 60 -> 70 (rev 2)
        assert transitions == [("40.00", "60.00", 1), ("60.00", "70.00", 2)]
    else:  # order: 40 -> 70 (rev 1), then 70 -> 60 (rev 2, a decrease: no signal)
        assert final["probability"] == "60.00"
        assert transitions == [("40.00", "70.00", 1)]
    assert len({s.dedup_key for s in signals}) == len(signals)


# --- CRM: creation dates, versions, replays ----------------------------------------------------


def _hs_deal(crm: FakeCRM, deal_id: str, modified: datetime, **props: Any) -> None:
    values: dict[str, Any] = {
        "dealname": f"Deal {deal_id}",
        "amount": "1000",
        "deal_currency_code": "USD",
        "dealstage": "appointmentscheduled",
        "pipeline": "default",
        "hs_is_closed_won": "false",
        "hs_is_closed_lost": "false",
        "hs_is_closed": "false",
        "_company": "c1",
    }
    values.update(props)
    crm.hubspot.put("deals", deal_id, modified, **values)


async def _crm_company(database: Database, org: str) -> str:
    async with database.engine.connect() as connection:
        company = await connection.scalar(
            text("SELECT id FROM companies WHERE organization_id = :org AND name = 'Acme'"),
            {"org": org},
        )
    return str(company)


async def test_hubspot_creation_dates_initial_import_and_delayed_fill(
    register: Callable[..., Any], crm: FakeCRM, worker: IntegrationWorker, database: Database
) -> None:
    ada: Actor = await register("ada")
    assert ada.organization_id
    base = datetime.now(UTC) - timedelta(days=1)
    crm.hubspot.put("companies", "c1", base, name="Acme", domain="acme.com")
    _hs_deal(crm, "old", base, createdate=_ago(400))  # long-established deal
    _hs_deal(crm, "recent", base, createdate=_ago(3))  # genuinely new in HubSpot
    _hs_deal(crm, "undated", base)  # HubSpot did not say
    _hs_deal(crm, "late", base)  # the date arrives with a later sync
    _hs_deal(crm, "late-old", base)
    cid = (await connect_hubspot(ada, crm))["id"]
    await sync(ada, cid, worker, sync_type="full")
    company = await _crm_company(database, ada.organization_id)
    news = await _derived(database, company, "new_opportunity")
    assert len(news) == 1 and news[0].evidence["created_at_basis"] == "crm"

    later = datetime.now(UTC) - timedelta(minutes=5)
    _hs_deal(crm, "late", later, createdate=_ago(3))
    _hs_deal(crm, "late-old", later, createdate=_ago(20))
    for _ in range(2):  # the delayed date creates exactly one signal, also after a re-sync
        await sync(ada, cid, worker, sync_type="full", object_types=["deal"])
    news = await _derived(database, company, "new_opportunity")
    assert len(news) == 2
    async with database.engine.connect() as connection:
        filled = dict(
            (
                await connection.execute(
                    text(
                        "SELECT name, external_created_at IS NOT NULL FROM opportunities "
                        "WHERE organization_id = :org"
                    ),
                    {"org": ada.organization_id},
                )
            ).all()
        )
    assert filled == {
        "Deal old": True,
        "Deal recent": True,
        "Deal undated": False,
        "Deal late": True,
        "Deal late-old": True,
    }


async def test_salesforce_probability_transitions_replays_and_missing_versions(
    register: Callable[..., Any],
    crm: FakeCRM,
    worker: IntegrationWorker,
    database: Database,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ada: Actor = await register("ada")
    assert ada.organization_id
    t0 = datetime.now(UTC) - timedelta(hours=5)
    crm.salesforce.rows["Account"] = [
        {"Id": "001A", "Name": "Acme", "Website": "acme.com", "SystemModstamp": sf_stamp(t0)}
    ]

    def opportunity(probability: int, modified: datetime, **extra: Any) -> None:
        crm.salesforce.rows["Opportunity"] = [
            {
                "Id": "006A",
                "Name": "Acme upgrade",
                "Amount": 1000,
                "StageName": "Prospecting",
                "CloseDate": "2027-03-31",
                "Probability": probability,
                "IsClosed": False,
                "IsWon": False,
                "AccountId": "001A",
                "SystemModstamp": sf_stamp(modified),
                "CreatedDate": sf_stamp(t0 - timedelta(days=200)),
                **extra,
            }
        ]

    opportunity(40, t0)
    cid = (await connect_salesforce(ada, crm))["id"]
    await sync(ada, cid, worker, sync_type="full")
    company = await _crm_company(database, ada.organization_id)
    assert await _derived(database, company) == []  # first import: no "before", old deal

    t1 = t0 + timedelta(hours=1)
    opportunity(60, t1)
    for _ in range(3):  # the change, then replays / duplicate notifications of it
        await sync(ada, cid, worker, sync_type="full", object_types=["deal"])
    (signal,) = await _derived(database, company, "opportunity_probability_increased")
    assert signal.evidence["changed_via"] == "salesforce"
    assert signal.evidence["external_id"] == "006A"
    # The provider's version exactly as Salesforce sent it (SystemModstamp).
    assert datetime.fromisoformat(signal.evidence["version"]) == parse_timestamp(sf_stamp(t1))

    opportunity(40, t1 + timedelta(hours=1))
    await sync(ada, cid, worker, sync_type="full", object_types=["deal"])
    opportunity(60, t1 + timedelta(hours=2))  # a genuine repeat, new version
    await sync(ada, cid, worker, sync_type="full", object_types=["deal"])
    assert len(await _derived(database, company, "opportunity_probability_increased")) == 2

    # Without a CRM version the transition is SKIPPED and reported, never keyed on "now".
    original = ingestion.IngestionEngine._apply_opportunity

    async def without_version(self: ingestion.IngestionEngine, record: ExternalRecord) -> Any:
        return await original(self, dataclasses.replace(record, updated_at=None))

    monkeypatch.setattr(ingestion.IngestionEngine, "_apply_opportunity", without_version)
    opportunity(90, t1 + timedelta(hours=3))
    jobs = await sync(ada, cid, worker, sync_type="full", object_types=["deal"])
    monkeypatch.undo()
    assert "signal_skipped:no_provider_version" in (jobs[0]["error_summary"] or "")
    assert len(await _derived(database, company, "opportunity_probability_increased")) == 2
    current = (await ada.get(OPPS, params={"integration_connection_id": cid})).json()["items"][0]
    assert current["probability"] == "90.00"  # the value itself was still applied


async def test_crm_value_increase_user_edits_and_savepoint_rollback(
    register: Callable[..., Any],
    crm: FakeCRM,
    worker: IntegrationWorker,
    database: Database,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ada: Actor = await register("ada")
    assert ada.organization_id
    base = datetime.now(UTC) - timedelta(hours=6)
    crm.hubspot.put("companies", "c1", base, name="Acme", domain="acme.com")
    _hs_deal(crm, "d1", base, amount="1000")
    cid = (await connect_hubspot(ada, crm))["id"]
    await sync(ada, cid, worker, sync_type="full")
    company = await _crm_company(database, ada.organization_id)

    _hs_deal(crm, "d1", base + timedelta(hours=1), amount="1500")
    await sync(ada, cid, worker, sync_type="full", object_types=["deal"])
    (value,) = await _derived(database, company, "opportunity_value_increased")
    assert (value.evidence["from"], value.evidence["to"]) == ("1000.00", "1500.00")

    # A REVNEX user edit wins the three-way merge: the CRM change is not applied,
    # so it cannot create a signal either.
    opp = (await ada.get(OPPS, params={"integration_connection_id": cid})).json()["items"][0]
    assert (
        await ada.patch(f"{OPPS}/{opp['id']}", json={"amount": "1600.00", "currency": "USD"})
    ).status_code == 200
    _hs_deal(crm, "d1", base + timedelta(hours=2), amount="5000")
    await sync(ada, cid, worker, sync_type="full", object_types=["deal"])
    assert (await ada.get(f"{OPPS}/{opp['id']}")).json()["amount"] == "1600.00"
    assert len(await _derived(database, company, "opportunity_value_increased")) == 1

    # A failure after detection inside the record's SAVEPOINT undoes both.
    original = ingestion.IngestionEngine._apply_opportunity

    async def apply_then_fail(self: ingestion.IngestionEngine, record: ExternalRecord) -> Any:
        await original(self, record)
        raise IntegrityError("INSERT", {}, Exception("injected"))

    _hs_deal(crm, "d2", base + timedelta(hours=3), amount="10", createdate=_ago(1))
    monkeypatch.setattr(ingestion.IngestionEngine, "_apply_opportunity", apply_then_fail)
    await sync(ada, cid, worker, sync_type="full", object_types=["deal"])
    monkeypatch.undo()
    names = {
        o["name"]
        for o in (await ada.get(OPPS, params={"integration_connection_id": cid})).json()["items"]
    }
    assert "Deal d2" not in names
    assert await _derived(database, company, "new_opportunity") == []  # rolled back with it
    await sync(ada, cid, worker, sync_type="full", object_types=["deal"])  # retry succeeds
    assert len(await _derived(database, company, "new_opportunity")) == 1


# --- tenancy ----------------------------------------------------------------------------------


async def test_detection_is_tenant_scoped(register: Callable[..., Any], database: Database) -> None:
    ada: Actor = await register("ada")
    bob: Actor = await register("bob")
    company = await _company(ada)
    await _activity(ada, company, "meeting", 1)
    await _activity(ada, company, "meeting", 2)
    (signal,) = await _derived(database, company, "meeting_momentum")
    assert (await bob.get(f"{SIGNALS}/{signal.id}")).status_code == 404
    assert (await bob.get(SIGNALS, params={"status": "all"})).json()["total"] == 0
    bob_company = await _company(bob, "Bco")
    await _activity(bob, bob_company, "meeting", 1)  # one meeting at Bob's: nothing anywhere
    assert await _derived(database, bob_company) == []
    assert len(await _derived(database, company)) == 1


# --- review fixes: F1 engagement refresh, F3 reactivation, F5 races ----------------------------


async def test_engagement_rising_unchanged_snapshots_on_later_days_do_not_refresh(
    register: Callable[..., Any], database: Database, app_database: Database
) -> None:
    ada: Actor = await register("ada")
    assert ada.organization_id
    org = uuid.UUID(ada.organization_id)
    company = await _company(ada)
    await _snapshot(database, ada.organization_id, company, "low", 40)
    await _snapshot(database, ada.organization_id, company, "high", 1)

    async def evaluate(now: datetime) -> None:
        async with app_database.session_factory() as session:
            await set_current_organization(session, org)
            await detect_engagement_rising(session, org, uuid.UUID(company), now=now)
            await session.commit()

    start = datetime.now(UTC)
    await evaluate(start)
    (signal,) = await _derived(database, company, "engagement_rising")
    assert signal.expires_at == start + timedelta(days=30)
    assert set(signal.evidence) == {"current", "previous"}  # no rolling cutoff
    # The daily worker on the next days, same snapshots: nothing is written.
    for days in (1, 2, 5):
        await evaluate(start + timedelta(days=days))
    (same,) = await _derived(database, company, "engagement_rising")
    assert same.expires_at == signal.expires_at  # still detection + 30 days
    assert [e.event_type for e in await _events(database, signal.id)] == ["detected"]

    # A genuinely new scored snapshot (still High) updates the evidence, not the expiry.
    await _snapshot(database, ada.organization_id, company, "high", 0.01)
    await evaluate(start + timedelta(days=6))
    (updated,) = await _derived(database, company, "engagement_rising")
    assert updated.evidence["current"]["snapshot_id"] != signal.evidence["current"]["snapshot_id"]
    assert updated.expires_at == signal.expires_at
    assert [e.event_type for e in await _events(database, signal.id)] == ["detected", "refreshed"]


async def test_reactivation_expiry_manual_vs_automatic(
    register: Callable[..., Any], database: Database
) -> None:
    ada: Actor = await register("ada")
    company = await _company(ada)

    manual = await ada.post(
        f"/api/v1/companies/{company}/signals",
        json={"signal_type": "funding", "reason": "Series B announced"},
    )
    mid = manual.json()["id"]
    assert (await ada.post(f"{SIGNALS}/{mid}/dismiss", json={})).status_code == 200
    before = datetime.now(UTC)
    renewed = (await ada.post(f"{SIGNALS}/{mid}/reactivate", json={})).json()
    expires = datetime.fromisoformat(renewed["expires_at"])
    assert before + timedelta(days=90) <= expires <= datetime.now(UTC) + timedelta(days=90)

    await _activity(ada, company, "meeting", 1)
    await _activity(ada, company, "meeting", 3)
    (auto,) = await _derived(database, company, "meeting_momentum")
    assert (await ada.post(f"{SIGNALS}/{auto.id}/dismiss", json={})).status_code == 200
    custom = (datetime.now(UTC) + timedelta(days=60)).isoformat()
    refused = await ada.post(f"{SIGNALS}/{auto.id}/reactivate", json={"expires_at": custom})
    assert refused.status_code == 422  # automatic signals follow their rule
    before = datetime.now(UTC)
    back = await ada.post(f"{SIGNALS}/{auto.id}/reactivate", json={})
    assert back.status_code == 200
    expires = datetime.fromisoformat(back.json()["expires_at"])
    # meeting_momentum's own period (14 days), not the 90-day manual default.
    assert before + timedelta(days=14) <= expires <= datetime.now(UTC) + timedelta(days=14)

    # The user's reactivation is kept even when the pattern no longer holds:
    # deleting a meeting does not auto-resolve it.
    meetings = (
        await ada.get(
            "/api/v1/activities", params={"company_id": company, "activity_type": "meeting"}
        )
    ).json()["items"]
    assert (await ada.delete(f"/api/v1/activities/{meetings[0]['id']}")).status_code == 204
    (kept,) = await _derived(database, company, "meeting_momentum")
    assert kept.status == "active" and kept.expires_at == expires
    assert [e.event_type for e in await _events(database, kept.id)] == [
        "detected",
        "dismissed",
        "reactivated",
    ]


async def test_crm_merge_waits_for_a_concurrent_manual_edit_no_lost_update(
    register: Callable[..., Any],
    crm: FakeCRM,
    worker: IntegrationWorker,
    database: Database,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """D13: the manual PATCH holds the opportunity row; the CRM merge must WAIT,
    then see the user's edit and keep it (three-way merge), instead of reading
    the old value and overwriting the edit after the PATCH commits."""
    ada: Actor = await register("ada")
    assert ada.organization_id
    base = datetime.now(UTC) - timedelta(hours=6)
    crm.hubspot.put("companies", "c1", base, name="Acme", domain="acme.com")
    _hs_deal(crm, "d1", base, amount="1000")
    cid = (await connect_hubspot(ada, crm))["id"]
    await sync(ada, cid, worker, sync_type="full")
    opp = (await ada.get(OPPS, params={"integration_connection_id": cid})).json()["items"][0]
    assert opp["change_revision"] == 0
    _hs_deal(crm, "d1", base + timedelta(hours=1), amount="5000")  # changed in HubSpot

    holding = asyncio.Event()
    real = opportunities_service.detect_opportunity_signals

    async def hold_the_row(*args: Any, **kwargs: Any) -> Any:
        result = await real(*args, **kwargs)
        holding.set()  # the PATCH transaction holds the row lock (uncommitted)
        await asyncio.sleep(0.8)
        return result

    monkeypatch.setattr(opportunities_service, "detect_opportunity_signals", hold_the_row)

    async def sync_while_held() -> list[dict[str, Any]]:
        await holding.wait()
        return await sync(ada, cid, worker, sync_type="incremental", object_types=["deal"])

    patched, jobs = await asyncio.gather(
        ada.patch(f"{OPPS}/{opp['id']}", json={"amount": "1200.00", "currency": "USD"}),
        sync_while_held(),
    )
    monkeypatch.undo()
    assert patched.status_code == 200 and patched.json()["change_revision"] == 1
    final = (await ada.get(f"{OPPS}/{opp['id']}")).json()
    assert final["amount"] == "1200.00"  # the user's edit survived the concurrent merge
    assert final["change_revision"] == 1  # the merge applied nothing
    assert jobs[0]["conflicts"] >= 1  # the CRM change was recognized as conflicting
    company = await _crm_company(database, ada.organization_id)
    values = await _derived(database, company, "opportunity_value_increased")
    assert [(s.evidence["to"], s.evidence["changed_via"]) for s in values] == [
        ("1200.00", "manual")
    ]


async def _meeting_signal(ada: Actor, database: Database) -> tuple[str, BuyingSignal]:
    company = await _company(ada)
    await _activity(ada, company, "meeting", 2)
    await _activity(ada, company, "meeting", 4)
    (signal,) = await _derived(database, company, "meeting_momentum")
    return company, signal


async def test_dismissal_committed_during_detection_keeps_the_pattern_quiet(
    register: Callable[..., Any], database: Database, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Detection has taken its company lock and read the activities; a dismissal
    commits meanwhile. Detection then reads the committed dismissal (row lock,
    READ COMMITTED) and stays quiet: no refresh, no second active signal."""
    ada: Actor = await register("ada")
    company, signal = await _meeting_signal(ada, database)
    started = asyncio.Event()
    real = detection._activity_facts

    async def slow_facts(*args: Any, **kwargs: Any) -> Any:
        facts = await real(*args, **kwargs)
        started.set()
        await asyncio.sleep(0.8)
        return facts

    monkeypatch.setattr(detection, "_activity_facts", slow_facts)

    async def dismiss_meanwhile() -> Any:
        await started.wait()
        return await ada.post(f"{SIGNALS}/{signal.id}/dismiss", json={})

    _, dismissed = await asyncio.gather(_activity(ada, company, "meeting", 1), dismiss_meanwhile())
    monkeypatch.undo()
    assert dismissed.status_code == 200
    rows = await _derived(database, company, "meeting_momentum")
    assert [(s.id, s.status) for s in rows] == [(signal.id, "dismissed")]
    assert [e.event_type for e in await _events(database, signal.id)] == ["detected", "dismissed"]


async def test_dismissal_waits_for_a_refresh_in_progress(
    register: Callable[..., Any], database: Database, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Detection holds the signal row (refresh written, uncommitted) when the
    dismissal arrives: the dismissal waits, then dismisses the refreshed signal."""
    ada: Actor = await register("ada")
    company, signal = await _meeting_signal(ada, database)
    holding = asyncio.Event()
    real = detection._apply_pattern

    async def hold_after_refresh(*args: Any, **kwargs: Any) -> Any:
        await real(*args, **kwargs)
        if args[3] == Rule.MEETING_MOMENTUM:
            holding.set()
            await asyncio.sleep(0.8)

    monkeypatch.setattr(detection, "_apply_pattern", hold_after_refresh)

    async def dismiss_while_held() -> Any:
        await holding.wait()
        return await ada.post(f"{SIGNALS}/{signal.id}/dismiss", json={})

    _, dismissed = await asyncio.gather(_activity(ada, company, "meeting", 1), dismiss_while_held())
    monkeypatch.undo()
    assert dismissed.status_code == 200
    assert dismissed.json()["last_observed_at"] is not None
    rows = await _derived(database, company, "meeting_momentum")
    assert [(s.id, s.status) for s in rows] == [(signal.id, "dismissed")]
    assert [e.event_type for e in await _events(database, signal.id)] == [
        "detected",
        "refreshed",
        "dismissed",
    ]
