"""``next_change_at`` against the REAL loader (Sprint 4E-3b.2a, review M1).

The pure validity tests use a test-side loader simulator (``World.facts``).
Here each boundary is checked with the PostgreSQL loader itself
(``load_intelligence_facts`` takes any ``now``): at the boundary minus one
microsecond, exactly at it and one microsecond after it,
* the real facts are compared with the simulator's facts for the same raw
  data, so the simulator cannot silently repeat a loader mistake;
* the rules' result from the REAL facts is unchanged before the boundary and
  different at / after it;
* ``next_change_at`` computed from the REAL facts predicts the boundary.
"""

import uuid
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.session import Database
from app.db.tenancy import set_current_organization
from app.modules.intelligence import service, validity
from app.modules.intelligence.service import OrganizationFacts
from tests.integration.conftest import Actor
from tests.test_intelligence_validity import Act, World

US = timedelta(microseconds=1)
H = timedelta(hours=1)
D = timedelta(days=1)
EPOCH = datetime(2000, 1, 1, tzinfo=UTC)


def _base() -> datetime:
    """The evaluation instant: now, whole seconds (boundaries are exact offsets)."""
    return datetime.now(UTC).replace(microsecond=0)


async def _post(actor: Actor, url: str, body: dict[str, Any]) -> str:
    response = await actor.post(url, json=body)
    assert response.status_code == 201, response.text
    created: str = response.json()["id"]
    return created


@asynccontextmanager
async def _tenant(database: Database, organization_id: str) -> AsyncIterator[AsyncSession]:
    async with database.session_factory() as session:
        await set_current_organization(session, uuid.UUID(organization_id))
        yield session


async def _load(
    app_database: Database, org: str, company: uuid.UUID, at: datetime
) -> OrganizationFacts:
    async with _tenant(app_database, org) as session:
        return await service.load_intelligence_facts(
            session, uuid.UUID(org), at, company_ids=[company]
        )


def _real_facts(facts: OrganizationFacts, company: uuid.UUID) -> dict[str, Any]:
    """The real loader's facts in the simulator's shape (``World.facts``)."""
    context = facts.contexts[company]
    opportunity_ids = {o.id for o in context.opportunities}
    return {
        "opportunities": list(context.opportunities),
        "signals": list(context.signals),
        "activity": context.activity,
        "snapshot": context.snapshot,
        "next_company_activity_at": facts.upcoming.next_company_activity_at.get(company),
        "next_opportunity_activity_at": {
            k: v
            for k, v in facts.upcoming.next_opportunity_activity_at.items()
            if k in opportunity_ids
        },
    }


def _result(facts: OrganizationFacts, company: uuid.UUID, at: datetime) -> str:
    """The rules' result from REAL facts (``evaluated_at`` excluded)."""
    evaluated, opportunities = service.evaluate_company_context(facts.contexts[company], at)
    return repr(
        (
            replace(evaluated, evaluated_at=EPOCH),
            [(replace(o, evaluated_at=EPOCH), o.date_urgency, o.deal_value) for o in opportunities],
        )
    )


async def _check_boundary(
    app_database: Database,
    org: str,
    company: uuid.UUID,
    world: World,
    start: datetime,
    boundary: datetime,
) -> None:
    """The three-way check at start, boundary - 1us, boundary, boundary + 1us."""
    initial = await _load(app_database, org, company, start)
    assert world.facts(start) == _real_facts(initial, company)  # simulator == real loader
    assert validity.next_change_at(start, **_real_facts(initial, company)) == boundary
    unchanged = _result(initial, company, start)
    for instant, changed in ((boundary - US, False), (boundary, True), (boundary + US, True)):
        facts = await _load(app_database, org, company, instant)
        real = _real_facts(facts, company)
        assert world.facts(instant) == real, instant  # simulator == real loader
        assert (_result(facts, company, instant) != unchanged) is changed, instant
        if not changed:  # still the same boundary one microsecond before it
            assert validity.next_change_at(instant, **real) == boundary


async def _owner_sql(database: Database, sql: str, **params: Any) -> None:
    async with database.engine.begin() as connection:
        await connection.execute(text(sql), params)


async def test_a_completed_activity_leaving_the_90_day_window(
    register: Callable[..., Any], app_database: Database, database: Database
) -> None:
    """The last counted activity leaves the 90-day window exactly at
    occurred_at + 90 days: the (old) snapshot is no longer possibly stale."""
    ada: Actor = await register("ada")
    assert ada.organization_id
    start = _base()
    company = uuid.UUID(await _post(ada, "/api/v1/companies", {"name": "Window Co"}))
    called = start - 90 * D + 4 * H
    await _post(
        ada,
        "/api/v1/activities",
        {
            "activity_type": "call",
            "title": "call",
            "occurred_at": called.isoformat(),
            "company_id": str(company),
        },
    )
    # The latest snapshot (computed last) is old: stale while the window holds an activity.
    await _owner_sql(
        database,
        "INSERT INTO engagement_snapshots (organization_id, company_id, model_version, status, "
        "score, category, factors, coverage, window_start, as_of, trigger, computed_at) "
        "VALUES (:org, :company, 'engagement-v1', 'scored', 55, 'medium', '[]', "
        "'{\"confidence\": \"normal\"}', :window, :as_of, 'daily_refresh', :computed)",
        org=ada.organization_id,
        company=company,
        window=start - 95 * D,
        as_of=start - 5 * D,
        computed=start + H,
    )
    initial = await _load(app_database, ada.organization_id, company, start)
    assert initial.contexts[company].activity.has_counted_activity_in_window
    world = World(
        activities=[Act("call", called)],
        signals=list(initial.contexts[company].signals),
        snapshot=initial.contexts[company].snapshot,
    )
    await _check_boundary(app_database, ada.organization_id, company, world, start, called + 90 * D)


async def test_a_future_activity_becoming_completed(
    register: Callable[..., Any], app_database: Database
) -> None:
    """A planned call counts as completed exactly at its time: the deal
    closing in 10 days moves from "no recent activity" (U4) to U5."""
    ada: Actor = await register("ada")
    assert ada.organization_id
    start = _base()
    company = uuid.UUID(await _post(ada, "/api/v1/companies", {"name": "Future Co"}))
    await _post(
        ada,
        "/api/v1/opportunities",
        {
            "name": "Deal",
            "company_id": str(company),
            "probability": "50",
            "expected_close_date": (start.date() + timedelta(days=10)).isoformat(),
        },
    )
    midnight = validity.next_utc_midnight(start)
    planned = start + (midnight - start) / 2  # before the date-based boundary
    await _post(
        ada,
        "/api/v1/activities",
        {
            "activity_type": "call",
            "title": "planned",
            "occurred_at": planned.isoformat(),
            "company_id": str(company),
        },
    )
    initial = await _load(app_database, ada.organization_id, company, start)
    context = initial.contexts[company]
    assert context.activity.last_completed_at is None  # still in the future
    world = World(
        opportunities=[replace(o, last_activity_at=None) for o in context.opportunities],
        activities=[Act("call", planned)],
        signals=list(context.signals),
        snapshot=context.snapshot,
    )
    await _check_boundary(app_database, ada.organization_id, company, world, start, planned)


async def test_a_signal_expiring(
    register: Callable[..., Any], app_database: Database, database: Database
) -> None:
    """The effective-signal filter (expires_at > now) drops the signal
    exactly at its expiry: the company's importance changes."""
    ada: Actor = await register("ada")
    assert ada.organization_id
    start = _base()
    company = uuid.UUID(await _post(ada, "/api/v1/companies", {"name": "Signal Co"}))
    signal = await _post(
        ada,
        f"/api/v1/companies/{company}/signals",
        {"signal_type": "budget_confirmed", "reason": "Budget", "severity": "high"},
    )
    expires = start + 5 * H
    await _owner_sql(
        database,
        "UPDATE buying_signals SET observed_at = :observed, expires_at = :expires WHERE id = :s",
        observed=start - D,
        expires=expires,
        s=signal,
    )
    initial = await _load(app_database, ada.organization_id, company, start)
    assert [str(s.id) for s in initial.contexts[company].signals] == [signal]
    world = World(
        signals=list(initial.contexts[company].signals), snapshot=initial.contexts[company].snapshot
    )
    await _check_boundary(app_database, ada.organization_id, company, world, start, expires)


async def test_a_signal_entering_its_expiry_warning(
    register: Callable[..., Any], app_database: Database, database: Database
) -> None:
    """review_signal appears exactly 3 days before the expiry."""
    ada: Actor = await register("ada")
    assert ada.organization_id
    start = _base()
    company = uuid.UUID(await _post(ada, "/api/v1/companies", {"name": "Warning Co"}))
    signal = await _post(
        ada,
        f"/api/v1/companies/{company}/signals",
        {"signal_type": "budget_confirmed", "reason": "Budget", "severity": "high"},
    )
    expires = start + 3 * D + 6 * H
    await _owner_sql(
        database,
        "UPDATE buying_signals SET observed_at = :observed, expires_at = :expires WHERE id = :s",
        observed=start - D,
        expires=expires,
        s=signal,
    )
    initial = await _load(app_database, ada.organization_id, company, start)
    world = World(
        signals=list(initial.contexts[company].signals), snapshot=initial.contexts[company].snapshot
    )
    await _check_boundary(app_database, ada.organization_id, company, world, start, expires - 3 * D)
