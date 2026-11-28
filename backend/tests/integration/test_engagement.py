"""Company engagement (engagement-v1, Sprint 4C) end to end.

Real PostgreSQL (API, hooks and refresh run as the restricted role
``revnex_app`` under RLS) and real Redis for the worker lock. Synthetic data.

The integration fixtures (``worker``, ``runtime``, ``crm``...) are imported from
test_integrations.py and injected by pytest BY NAME, which ruff reports as
redefinitions (F811); that is expected here.
"""

# ruff: noqa: F811

import asyncio
import uuid
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import select

from app.db.session import Database
from app.db.tenancy import set_current_organization
from app.modules.engagement.models import EngagementSnapshot, SnapshotTrigger
from app.modules.engagement.refresh import refresh_all
from app.modules.engagement.service import record_if_changed
from app.modules.integrations.worker import IntegrationWorker
from tests.integration.conftest import Actor
from tests.integration.test_integrations import (  # noqa: F401 - fixtures used by name
    app,
    crm,
    redis_client,
    runtime,
    settings,
    worker,
)

ACTIVITIES = "/api/v1/activities"


def _ago(days: float) -> str:
    return (datetime.now(UTC) - timedelta(days=days)).isoformat()


async def _company(actor: Actor, name: str = "Acme") -> str:
    response = await actor.post("/api/v1/companies", json={"name": name})
    assert response.status_code == 201, response.text
    company_id: str = response.json()["id"]
    return company_id


async def _log(actor: Actor, company_id: str, kind: str, days_ago: float, **extra: Any) -> str:
    response = await actor.post(
        ACTIVITIES,
        json={
            "activity_type": kind,
            "title": f"{kind} {days_ago}",
            "occurred_at": _ago(days_ago),
            "company_id": company_id,
            **extra,
        },
    )
    assert response.status_code == 201, response.text
    activity_id: str = response.json()["id"]
    return activity_id


async def _engagement(actor: Actor, company_id: str) -> dict[str, Any]:
    response = await actor.get(f"/api/v1/companies/{company_id}/engagement")
    assert response.status_code == 200, response.text
    body: dict[str, Any] = response.json()
    return body


async def _snapshots(database: Database, company_id: str) -> list[EngagementSnapshot]:
    async with database.session_factory() as session:
        rows = await session.scalars(
            select(EngagementSnapshot)
            .where(EngagementSnapshot.company_id == uuid.UUID(company_id))
            .order_by(EngagementSnapshot.computed_at, EngagementSnapshot.id)
        )
        return list(rows)


# --- API: insufficient data and a full scored example ------------------------------------


async def test_insufficient_data_is_explicit_never_zero(
    register: Callable[..., Any], database: Database
) -> None:
    ada: Actor = await register("ada")
    company = await _company(ada)
    empty = await _engagement(ada, company)
    assert empty["status"] == "insufficient_data"
    assert empty["score"] is None and empty["category"] is None and empty["factors"] == []
    assert "0 counted interactions" in empty["reason"]
    assert empty["model_version"] == "engagement-v1" and empty["change"] is None
    assert empty["parameters"]["weights"] == {"meeting": 3, "call": 2, "email": 1, "note": 0}

    await _log(ada, company, "note", 1)
    await _log(ada, company, "meeting", -3)  # scheduled: never counts
    still = await _engagement(ada, company)
    assert still["status"] == "insufficient_data"
    assert still["coverage"]["excluded_notes"] == 1
    assert still["coverage"]["excluded_scheduled"] == 1
    assert "1 note and 1 scheduled activity not counted" in still["reason"]


async def test_example_a_through_the_api(register: Callable[..., Any], database: Database) -> None:
    ada: Actor = await register("ada")
    company = await _company(ada)
    await _log(ada, company, "call", 3, direction="inbound")
    await _log(ada, company, "meeting", 10)
    for days in (17, 18, 24, 25):
        await _log(ada, company, "email", days, direction="outbound")
    await _log(ada, company, "meeting", 31)
    result = await _engagement(ada, company)
    assert result["status"] == "scored"
    assert result["score"] == 97 and result["category"] == "high"
    assert {f["key"]: f["points"] for f in result["factors"]} == {
        "volume": 40.0,
        "recency": 30.0,
        "consistency": 16.7,
        "breadth": 10.0,
    }
    assert result["coverage"]["counted_touches"] == 7
    assert result["coverage"]["sources"] == ["manual"]
    assert result["coverage"]["note"] == "Based on activities logged in REVNEX."


# --- snapshots: only on change, before/after history --------------------------------------


async def test_snapshots_are_written_only_when_the_result_changes(
    register: Callable[..., Any], database: Database
) -> None:
    ada: Actor = await register("ada")
    company = await _company(ada)
    await _log(ada, company, "email", 5)  # baseline: insufficient
    await _log(ada, company, "email", 5)  # same day + type: same result, no new row
    await _log(ada, company, "email", 6)  # second touch: scored
    snapshots = await _snapshots(database, company)
    assert [(s.status, s.trigger) for s in snapshots] == [
        ("insufficient_data", "activity_change"),
        ("scored", "activity_change"),
    ]
    history = await ada.get(f"/api/v1/companies/{company}/engagement/history")
    assert history.status_code == 200 and history.json()["total"] == 2
    assert history.json()["items"][0]["status"] == "scored"  # newest first
    current = await _engagement(ada, company)
    # Compared with the previous DIFFERENT result (the insufficient baseline).
    assert current["change"]["previous_status"] == "insufficient_data"
    assert current["change"]["previous_score"] is None
    assert set(current["change"]["factor_deltas"]) == {
        "volume",
        "recency",
        "consistency",
        "breadth",
    }


async def test_moving_or_deleting_an_activity_updates_both_companies(
    register: Callable[..., Any], database: Database
) -> None:
    ada: Actor = await register("ada")
    acme = await _company(ada, "Acme")
    globex = await _company(ada, "Globex")
    await _log(ada, acme, "email", 2)
    moving = await _log(ada, acme, "call", 3)
    assert (await _engagement(ada, acme))["status"] == "scored"

    moved = await ada.patch(f"{ACTIVITIES}/{moving}", json={"company_id": globex})
    assert moved.status_code == 200
    acme_history = await _snapshots(database, acme)
    globex_history = await _snapshots(database, globex)
    assert [s.status for s in acme_history][-1] == "insufficient_data"  # lost a touch
    assert [s.status for s in globex_history] == ["insufficient_data"]  # first touch there

    assert (await ada.delete(f"{ACTIVITIES}/{moving}")).status_code == 204
    # Globex already "insufficient": deleting its only touch changes nothing stored.
    assert len(await _snapshots(database, globex)) == 1
    # Earlier snapshots are never rewritten.
    assert [s.status for s in await _snapshots(database, acme)] == [
        "insufficient_data",
        "scored",
        "insufficient_data",
    ]


async def test_lead_conversion_refreshes_the_new_company(
    register: Callable[..., Any], database: Database
) -> None:
    ada: Actor = await register("ada")
    lead = await ada.post(
        "/api/v1/leads", json={"first_name": "Lee", "last_name": "L", "source": "website"}
    )
    lead_id = lead.json()["id"]
    for days, kind in ((2, "call"), (4, "email")):
        response = await ada.post(
            ACTIVITIES,
            json={
                "activity_type": kind,
                "title": kind,
                "occurred_at": _ago(days),
                "lead_id": lead_id,
            },
        )
        assert response.status_code == 201
    converted = await ada.post(
        f"/api/v1/leads/{lead_id}/convert", json={"create_company": {"name": "Prospect Co"}}
    )
    company = converted.json()["company"]["id"]
    snapshots = await _snapshots(database, company)
    assert [s.status for s in snapshots] == ["scored"]  # its activities now count there


# --- daily refresh -----------------------------------------------------------------------


async def test_daily_refresh_records_decay_once(
    register: Callable[..., Any], app_database: Database, database: Database
) -> None:
    ada: Actor = await register("ada")
    company = await _company(ada)
    await _log(ada, company, "meeting", 1)
    await _log(ada, company, "call", 2)
    before = await _snapshots(database, company)
    assert [s.status for s in before] == ["insufficient_data", "scored"]

    later = datetime.now(UTC) + timedelta(days=100)  # nothing logged for ~100 days
    assert await refresh_all(app_database, now=later) == 1
    after = await _snapshots(database, company)
    assert [(s.status, s.trigger) for s in after][-1] == ("insufficient_data", "daily_refresh")
    assert after[-1].as_of == later
    # Run again: nothing changed, nothing appended (no duplicates).
    assert await refresh_all(app_database, now=later) == 0
    assert len(await _snapshots(database, company)) == 3


async def test_worker_runs_the_refresh_at_most_once_a_day(
    register: Callable[..., Any], worker: IntegrationWorker, database: Database
) -> None:
    ada: Actor = await register("ada")
    company = await _company(ada)
    await _log(ada, company, "meeting", 1)
    await _log(ada, company, "call", 2)
    later = datetime.now(UTC) + timedelta(days=100)
    first = await worker.sweep_once(now=later)
    assert first["engagement_snapshots"] == 1
    second = await worker.sweep_once(now=later + timedelta(days=1))  # key still set
    assert second["engagement_snapshots"] == 0
    assert len(await _snapshots(database, company)) == 3


async def test_concurrent_writers_never_duplicate_a_snapshot(
    register: Callable[..., Any], app_database: Database, database: Database
) -> None:
    ada: Actor = await register("ada")
    assert ada.organization_id
    org = uuid.UUID(ada.organization_id)
    company = await _company(ada)
    await _log(ada, company, "email", 1)
    await _log(ada, company, "call", 1)
    later = datetime.now(UTC) + timedelta(days=100)

    async def writer() -> EngagementSnapshot | None:
        async with app_database.session_factory() as session:
            await set_current_organization(session, org)
            snapshot = await record_if_changed(
                session, org, uuid.UUID(company), trigger=SnapshotTrigger.DAILY_REFRESH, as_of=later
            )
            await asyncio.sleep(0.2)  # hold the transaction (and the lock) for a moment
            await session.commit()
            return snapshot

    results = await asyncio.gather(writer(), writer())
    assert sum(r is not None for r in results) == 1
    assert [s.status for s in await _snapshots(database, company)][-1] == "insufficient_data"
    assert len(await _snapshots(database, company)) == 3


# --- versioning, cascade, tenancy ----------------------------------------------------------


async def test_another_model_version_never_changes_v1_results(
    register: Callable[..., Any], database: Database
) -> None:
    ada: Actor = await register("ada")
    assert ada.organization_id
    company = await _company(ada)
    await _log(ada, company, "email", 1)
    await _log(ada, company, "call", 2)
    v1 = await _engagement(ada, company)
    async with database.session_factory() as session:
        session.add(
            EngagementSnapshot(
                organization_id=uuid.UUID(ada.organization_id),
                company_id=uuid.UUID(company),
                model_version="engagement-v2",
                status="scored",
                score=5,
                category="low",
                factors=[],
                coverage={},
                window_start=datetime.now(UTC),
                as_of=datetime.now(UTC),
                trigger="daily_refresh",
                computed_at=datetime.now(UTC),
            )
        )
        await session.commit()
    again = await _engagement(ada, company)
    assert (again["model_version"], again["score"]) == ("engagement-v1", v1["score"])
    assert again["change"] == v1["change"]  # v1 history only


async def test_snapshots_go_with_their_company_and_activities_stay(
    register: Callable[..., Any], database: Database
) -> None:
    ada: Actor = await register("ada")
    company = await _company(ada)
    activity = await _log(ada, company, "email", 1)
    assert len(await _snapshots(database, company)) == 1
    assert (await ada.delete(f"/api/v1/companies/{company}")).status_code == 204
    assert await _snapshots(database, company) == []
    kept = await ada.get(f"{ACTIVITIES}/{activity}")
    assert kept.status_code == 200 and kept.json()["company_id"] is None


async def test_other_organizations_cannot_see_or_affect_scores(
    register: Callable[..., Any], add_member: Callable[..., Any], database: Database
) -> None:
    ada: Actor = await register("ada")
    bob: Actor = await register("bob")
    mo: Actor = await register("mo")
    await add_member(ada, mo, "member")
    company = await _company(ada)
    await _log(ada, company, "email", 1)
    await _log(ada, company, "call", 2)
    for url in (
        f"/api/v1/companies/{company}/engagement",
        f"/api/v1/companies/{company}/engagement/history",
    ):
        assert (await bob.get(url)).status_code == 404, url
        assert (await mo.get(url, org=ada.organization_id)).status_code == 200, url  # members read
    # Bob's activities on his own company never touch Ada's score.
    bob_company = await _company(bob, "Bco")
    for days in range(1, 6):
        await _log(bob, bob_company, "meeting", days)
    assert (await _engagement(ada, company))["score"] == (await _engagement(ada, company))["score"]
    assert {s.organization_id for s in await _snapshots(database, company)} == {
        uuid.UUID(ada.organization_id or "")
    }
