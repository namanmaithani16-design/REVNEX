"""Shared intelligence loader (Sprint 4E-3a), real PostgreSQL as ``revnex_app``.

The loader must give every company EXACTLY the same facts whether it is
loaded organization-wide (future ranked lists) or alone (detail endpoints),
with a fixed number of queries and no data from another organization.
"""

import json
import uuid
from collections.abc import AsyncIterator, Callable, Iterator
from contextlib import asynccontextmanager, contextmanager
from datetime import UTC, date, datetime, timedelta
from typing import Any

import pytest
from sqlalchemy import event, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import NotFoundError
from app.db.session import Database
from app.db.tenancy import set_current_organization
from app.modules.intelligence import rules, service
from tests.integration.conftest import Actor


def _ago(days: float) -> str:
    return (datetime.now(UTC) - timedelta(days=days)).isoformat()


def _in(days: int) -> str:
    return (date.today() + timedelta(days=days)).isoformat()


async def _post(actor: Actor, url: str, body: dict[str, Any]) -> str:
    response = await actor.post(url, json=body)
    assert response.status_code == 201, response.text
    created: str = response.json()["id"]
    return created


async def _owner_sql(database: Database, sql: str, **params: Any) -> None:
    async with database.engine.begin() as connection:
        await connection.execute(text(sql), params)


async def _seed(actor: Actor, database: Database) -> dict[str, Any]:
    """Three companies with varied facts plus an opportunity without company."""
    ids: dict[str, Any] = {}
    for name in ("Acme", "Globex", "Initech"):
        ids[name] = await _post(actor, "/api/v1/companies", {"name": name})
    acme, globex = ids["Acme"], ids["Globex"]
    for i, amount in enumerate(("100.00", "200.00", "300.00", "400.00", "500.00")):
        await _post(
            actor,
            "/api/v1/opportunities",
            {
                "name": f"USD {i}",
                "company_id": (acme, globex)[i % 2],
                "amount": amount,
                "currency": "USD",
                "probability": str(20 * i),
                "expected_close_date": _in(10 * (i + 1)),
            },
        )
    await _post(
        actor,
        "/api/v1/opportunities",
        {"name": "Euro", "company_id": acme, "amount": "50.00", "currency": "EUR"},
    )
    await _post(
        actor, "/api/v1/opportunities", {"name": "Won", "company_id": acme, "status": "won"}
    )
    orphan = await _post(
        actor,
        "/api/v1/opportunities",
        {"name": "Orphan", "probability": "60", "expected_close_date": _in(5)},
    )
    ids["orphan"] = orphan
    for days, kind, direction in (
        (1, "call", "inbound"),
        (3, "email", "inbound"),
        (5, "meeting", None),
    ):
        body: dict[str, Any] = {
            "activity_type": kind,
            "title": kind,
            "occurred_at": _ago(days),
            "company_id": acme,
        }
        if direction:
            body["direction"] = direction
        await _post(actor, "/api/v1/activities", body)
    ids["active"] = await _post(
        actor,
        f"/api/v1/companies/{acme}/signals",
        {"signal_type": "budget_confirmed", "reason": "Budget", "severity": "high"},
    )
    ids["orphan_signal"] = await _post(
        actor,
        f"/api/v1/companies/{globex}/signals",
        {"signal_type": "funding", "reason": "Funding", "severity": "low"},
    )
    await _owner_sql(
        database,
        "UPDATE buying_signals SET opportunity_id = :o WHERE id = :s",
        o=orphan,
        s=ids["orphan_signal"],
    )
    ids["expired"] = await _post(
        actor,
        f"/api/v1/companies/{globex}/signals",
        {"signal_type": "hiring", "reason": "Hiring", "severity": "high"},
    )
    await _owner_sql(
        database,
        "UPDATE buying_signals SET observed_at = now() - interval '9 days', "
        "expires_at = now() - interval '1 minute' WHERE id = :s",
        s=ids["expired"],
    )
    ids["dismissed"] = await _post(
        actor,
        f"/api/v1/companies/{globex}/signals",
        {"signal_type": "expansion_interest", "reason": "Expansion", "severity": "high"},
    )
    assert (
        await actor.post(f"/api/v1/signals/{ids['dismissed']}/dismiss", json={})
    ).status_code == 200
    return ids


@asynccontextmanager
async def _tenant_session(database: Database, organization_id: str) -> AsyncIterator[AsyncSession]:
    async with database.session_factory() as session:
        await set_current_organization(session, uuid.UUID(organization_id))
        yield session


@contextmanager
def _count_queries(database: Database) -> Iterator[list[str]]:
    statements: list[str] = []

    def record(_c: Any, _cursor: Any, statement: str, *_: Any) -> None:
        if not statement.lstrip().upper().startswith(("SELECT SET_CONFIG", "BEGIN", "COMMIT")):
            statements.append(statement)

    engine = database.engine.sync_engine
    event.listen(engine, "before_cursor_execute", record)
    try:
        yield statements
    finally:
        event.remove(engine, "before_cursor_execute", record)


async def test_company_filter_gives_exactly_the_organization_wide_facts(
    register: Callable[..., Any], app_database: Database, database: Database
) -> None:
    ada: Actor = await register("ada")
    assert ada.organization_id
    ids = await _seed(ada, database)
    org = uuid.UUID(ada.organization_id)
    now = datetime.now(UTC)
    async with _tenant_session(app_database, ada.organization_id) as session:
        everything = await service.load_intelligence_facts(session, org, now)
        assert set(map(str, everything.contexts)) == {ids["Acme"], ids["Globex"], ids["Initech"]}
        for company_id, context in everything.contexts.items():
            alone = await service.load_intelligence_facts(session, org, now, company_id=company_id)
            assert alone.contexts == {company_id: context}  # identical facts, incl. thresholds
            assert alone.orphan_opportunities == () and alone.orphan_signals == {}
            assert service.evaluate_company_context(
                alone.contexts[company_id], now
            ) == service.evaluate_company_context(context, now)

    acme = everything.contexts[uuid.UUID(ids["Acme"])]
    assert {o.name for o in acme.opportunities} == {"USD 0", "USD 2", "USD 4", "Euro"}  # open only
    assert set(acme.thresholds) == {"USD", "EUR"}
    assert acme.thresholds["USD"].known_amounts == 5  # ALL open USD amounts of the organization
    assert acme.activity.has_counted_activity_in_window
    assert everything.contexts[uuid.UUID(ids["Initech"])].activity == rules.ActivityFacts()
    assert [o.name for o in everything.orphan_opportunities] == ["Orphan"]
    assert {str(s.id) for s in everything.orphan_signals[uuid.UUID(ids["orphan"])]} == {
        ids["orphan_signal"]
    }


async def test_only_effective_signals_are_loaded(
    register: Callable[..., Any], app_database: Database, database: Database
) -> None:
    ada: Actor = await register("ada")
    assert ada.organization_id
    ids = await _seed(ada, database)
    async with _tenant_session(app_database, ada.organization_id) as session:
        facts = await service.load_intelligence_facts(
            session, uuid.UUID(ada.organization_id), datetime.now(UTC)
        )
    loaded = [s for c in facts.contexts.values() for s in c.signals]
    # The seed also triggers automatic signals (e.g. new_opportunity): they are
    # active and unexpired, so they are loaded too.
    assert {str(s.id) for s in loaded if s.source == "manual"} == {
        ids["active"],
        ids["orphan_signal"],
    }
    assert not {ids["expired"], ids["dismissed"]} & {str(s.id) for s in loaded}
    now = datetime.now(UTC)
    for signal in loaded:
        assert signal.status == "active"
        assert signal.expires_at is None or signal.expires_at > now - timedelta(minutes=1)
    assert {s.signal_type for s in loaded if s.source == "derived"} >= {"new_opportunity"}


async def test_detail_endpoints_match_the_organization_wide_evaluation(
    register: Callable[..., Any], app_database: Database, database: Database
) -> None:
    ada: Actor = await register("ada")
    assert ada.organization_id
    ids = await _seed(ada, database)
    org = uuid.UUID(ada.organization_id)
    detail = (await ada.get(f"/api/v1/intelligence/companies/{ids['Acme']}")).json()
    now = datetime.fromisoformat(detail["evaluated_at"])
    async with _tenant_session(app_database, ada.organization_id) as session:
        facts = await service.load_intelligence_facts(session, org, now)
    company, opportunities = service.evaluate_company_context(
        facts.contexts[uuid.UUID(ids["Acme"])], now
    )
    assert detail["tier"] == company.tier
    for dimension in ("urgency", "importance"):
        assert detail[dimension]["level"] == getattr(company, dimension).level
    assert detail["confidence"]["level"] == company.confidence.level
    assert [a["code"] for a in detail["actions"]] == [a.code for a in company.actions]
    assert {o["opportunity_id"] for o in detail["opportunities"]} == {
        str(o.opportunity_id) for o in opportunities
    }


def test_linked_signals_only_give_the_same_result_as_all_company_signals() -> None:
    """Passing each opportunity only its linked signals (4E-3a) cannot change
    the rules' outcome: they filter by opportunity_id anyway."""
    now = datetime(2026, 11, 29, 12, tzinfo=UTC)
    company_id, opp_id = uuid.uuid4(), uuid.uuid4()
    opp = rules.OpportunityFacts(
        opp_id, "Deal", company_id, "open", None, None, None, date(2026, 12, 20)
    )

    def signal(signal_type: str, opportunity_id: uuid.UUID | None) -> rules.SignalFacts:
        return rules.SignalFacts(
            uuid.uuid4(),
            company_id,
            opportunity_id,
            "manual",
            signal_type,
            "high",
            "medium",
            "active",
            now - timedelta(days=1),
            now + timedelta(days=5),
        )

    signals = (signal("budget_confirmed", opp_id), signal("funding", None), signal("other", None))
    common: dict[str, Any] = {
        "company_activity": rules.ActivityFacts(),
        "engagement": None,
        "thresholds": {},
        "now": now,
    }
    assert rules.evaluate_opportunity(opp, signals=signals, **common) == rules.evaluate_opportunity(
        opp, signals=signals[:1], **common
    )


async def test_other_organizations_never_appear(
    register: Callable[..., Any], app_database: Database, database: Database
) -> None:
    ada: Actor = await register("ada")
    bob: Actor = await register("bob")
    assert ada.organization_id and bob.organization_id
    await _seed(ada, database)
    bob_company = await _post(bob, "/api/v1/companies", {"name": "Bob Co"})
    for amount in ("1.00", "2.00", "3.00", "4.00", "5.00", "6.00"):
        await _post(
            bob,
            "/api/v1/opportunities",
            {"name": "b", "amount": amount, "currency": "USD", "company_id": bob_company},
        )
    now = datetime.now(UTC)
    async with _tenant_session(app_database, ada.organization_id) as session:
        facts = await service.load_intelligence_facts(session, uuid.UUID(ada.organization_id), now)
        assert uuid.UUID(bob_company) not in facts.contexts
        assert facts.thresholds["USD"].known_amounts == 5  # Bob's six amounts never count
        # Bob's company through Ada's tenant session: 404 (explicit filter + RLS).
        with pytest.raises(NotFoundError):
            await service.load_intelligence_facts(
                session, uuid.UUID(ada.organization_id), now, company_id=uuid.UUID(bob_company)
            )
        # Even asking for Bob's ORGANIZATION in Ada's tenant session: RLS returns nothing.
        leaked = await service.load_intelligence_facts(session, uuid.UUID(bob.organization_id), now)
        assert (
            leaked.contexts == {} and leaked.orphan_opportunities == () and leaked.thresholds == {}
        )


async def test_the_loader_always_runs_seven_queries(
    register: Callable[..., Any], app_database: Database, database: Database
) -> None:
    ada: Actor = await register("ada")
    assert ada.organization_id
    org = uuid.UUID(ada.organization_id)
    lonely = await _post(ada, "/api/v1/companies", {"name": "Lonely"})  # nothing else at all
    now = datetime.now(UTC)

    async def count(company_id: uuid.UUID | None = None) -> int:
        async with _tenant_session(app_database, ada.organization_id or "") as session:
            await session.execute(text("SELECT 1"))  # begin the transaction outside the count
            with _count_queries(app_database) as statements:
                await service.load_intelligence_facts(session, org, now, company_id=company_id)
            return len(statements)

    small_org = await count()
    small_company = await count(uuid.UUID(lonely))  # no opportunities, signals or activity
    ids = await _seed(ada, database)
    assert (small_org, small_company, await count(), await count(uuid.UUID(ids["Acme"]))) == (
        7,
        7,
        7,
        7,
    )


def _original_inbound_time(signal_type: str, evidence: dict[str, Any] | None) -> datetime | None:
    """The pre-4E-3a Python parsing of the FULL evidence document (reference)."""
    if signal_type != "inbound_interest":
        return None
    raw = (evidence or {}).get("latest_at")
    if not isinstance(raw, str):
        return None
    try:
        parsed = datetime.fromisoformat(raw)
    except ValueError:
        return None
    return parsed if parsed.tzinfo is not None else None


async def test_signal_evidence_extraction_matches_the_original_parsing(
    register: Callable[..., Any], app_database: Database, database: Database
) -> None:
    """Only ``evidence->>'latest_at'`` of inbound_interest signals is now
    transferred; every shape of evidence must give what the old parser gave."""
    ada: Actor = await register("ada")
    assert ada.organization_id
    ids = await _seed(ada, database)  # Acme's inbound call + email: a REAL detected signal
    org = uuid.UUID(ada.organization_id)
    latest = datetime(2026, 11, 20, 9, 30, tzinfo=UTC)
    variants: dict[str, tuple[str, Any]] = {
        "utc string": ("inbound_interest", {"latest_at": latest.isoformat(), "days": 2}),
        "offset string": ("inbound_interest", {"latest_at": "2026-11-20T15:00:00+05:30"}),
        "naive string": ("inbound_interest", {"latest_at": "2026-11-20T09:30:00"}),
        "number": ("inbound_interest", {"latest_at": 1764000000}),
        "json null": ("inbound_interest", {"latest_at": None}),
        "nested object": ("inbound_interest", {"latest_at": {"at": latest.isoformat()}}),
        "unparsable": ("inbound_interest", {"latest_at": "yesterday"}),
        "missing key": ("inbound_interest", {"days": 2}),
        "empty": ("inbound_interest", {}),
        "other rule": ("meeting_momentum", {"latest_at": latest.isoformat()}),
    }
    expected = {
        "utc string": latest,
        "offset string": datetime(2026, 11, 20, 9, 30, tzinfo=UTC),
    }
    signal_ids: dict[str, str] = {}
    for label, (signal_type, evidence) in variants.items():
        # One active pattern signal per company and rule: a company per variant.
        company = await _post(ada, "/api/v1/companies", {"name": f"Evidence {label}"})
        async with database.engine.begin() as connection:
            signal_ids[label] = str(
                await connection.scalar(
                    text(
                        "INSERT INTO buying_signals (organization_id, company_id, source, "
                        "signal_type, model_version, severity, confidence, reason, evidence, "
                        "observed_at, last_observed_at, expires_at) VALUES (:org, :company, "
                        "'derived', :type, 'signals-v1', 'medium', 'medium', 'test', "
                        "CAST(:evidence AS jsonb), now() - interval '1 day', now(), "
                        "now() + interval '10 days') RETURNING id"
                    ),
                    {
                        "org": org,
                        "company": company,
                        "type": signal_type,
                        "evidence": json.dumps(evidence),
                    },
                )
            )
    async with database.engine.connect() as connection:  # the stored documents (owner)
        stored = {
            str(row.id): (row.signal_type, row.evidence)
            for row in await connection.execute(
                text(
                    "SELECT id, signal_type, evidence FROM buying_signals "
                    "WHERE organization_id = :org"
                ),
                {"org": org},
            )
        }
    async with _tenant_session(app_database, ada.organization_id) as session:
        facts = await service.load_intelligence_facts(session, org, datetime.now(UTC))
    loaded = {str(s.id): s for c in facts.contexts.values() for s in c.signals}
    assert set(signal_ids.values()) <= set(loaded)
    for signal_id, signal in loaded.items():  # EVERY loaded signal, seeded ones included
        assert signal.latest_inbound_at == _original_inbound_time(*stored[signal_id]), signal_id
    for label, signal_id in signal_ids.items():
        assert loaded[signal_id].latest_inbound_at == expected.get(label), label
    detected = [
        s
        for s in facts.contexts[uuid.UUID(ids["Acme"])].signals
        if s.signal_type == "inbound_interest"
    ]
    assert len(detected) == 1 and detected[0].latest_inbound_at is not None  # real example


async def test_loading_is_deterministic(
    register: Callable[..., Any], app_database: Database, database: Database
) -> None:
    ada: Actor = await register("ada")
    assert ada.organization_id
    await _seed(ada, database)
    now = datetime.now(UTC)
    async with _tenant_session(app_database, ada.organization_id) as session:
        first = await service.load_intelligence_facts(session, uuid.UUID(ada.organization_id), now)
        second = await service.load_intelligence_facts(session, uuid.UUID(ada.organization_id), now)
    assert first == second
    assert list(first.contexts) == sorted(first.contexts, key=str)  # stable company order


# --- Sprint 4E-3b.2: company / orphan sets and upcoming activities ---------------------------


async def test_sets_equal_the_organization_wide_subsets(
    register: Callable[..., Any], app_database: Database, database: Database
) -> None:
    ada: Actor = await register("ada")
    assert ada.organization_id
    ids = await _seed(ada, database)
    org = uuid.UUID(ada.organization_id)
    now = datetime.now(UTC)
    acme, globex, initech = (uuid.UUID(ids[n]) for n in ("Acme", "Globex", "Initech"))
    orphan = uuid.UUID(ids["orphan"])
    async with _tenant_session(app_database, ada.organization_id) as session:
        everything = await service.load_intelligence_facts(session, org, now)
        for companies, orphans in (
            ([acme], []),
            ([acme, initech], [orphan]),
            ([], [orphan]),
            ([globex, acme, initech], [orphan]),  # input order does not matter
            ([], []),
        ):
            part = await service.load_intelligence_facts(
                session, org, now, company_ids=companies, orphan_ids=orphans
            )
            assert part.contexts == {c: everything.contexts[c] for c in sorted(companies, key=str)}
            assert list(part.contexts) == sorted(companies, key=str)
            assert part.orphan_opportunities == tuple(
                o for o in everything.orphan_opportunities if o.id in orphans
            )
            assert part.orphan_signals == {
                k: v for k, v in everything.orphan_signals.items() if k in orphans
            }
            for currency, thresholds in part.thresholds.items():
                assert everything.thresholds[currency] == thresholds  # org-wide percentiles
            assert part.upcoming.next_company_activity_at == {
                c: t
                for c, t in everything.upcoming.next_company_activity_at.items()
                if c in companies
            }
    assert everything.orphan_signals[orphan]  # the orphan's linked signal is in the seed


async def test_sets_ignore_unknown_ids_and_never_load_non_orphans_as_orphans(
    register: Callable[..., Any], app_database: Database, database: Database
) -> None:
    ada: Actor = await register("ada")
    bob: Actor = await register("bob")
    assert ada.organization_id and bob.organization_id
    ids = await _seed(ada, database)
    bob_company = uuid.UUID(await _post(bob, "/api/v1/companies", {"name": "Bob Co"}))
    org = uuid.UUID(ada.organization_id)
    now = datetime.now(UTC)
    async with _tenant_session(app_database, ada.organization_id) as session:
        everything = await service.load_intelligence_facts(session, org, now)
        grouped = everything.contexts[uuid.UUID(ids["Acme"])].opportunities[0].id
        part = await service.load_intelligence_facts(
            session,
            org,
            now,
            company_ids=[uuid.uuid4(), bob_company],  # unknown / another organization
            orphan_ids=[grouped, uuid.uuid4()],  # an opportunity WITH a company is no orphan
        )
    assert part.contexts == {} and part.orphan_opportunities == ()
    assert part.upcoming.next_company_activity_at == {}


async def test_company_id_cannot_be_combined_with_sets(
    register: Callable[..., Any], app_database: Database
) -> None:
    ada: Actor = await register("ada")
    assert ada.organization_id
    org = uuid.UUID(ada.organization_id)
    async with _tenant_session(app_database, ada.organization_id) as session:
        for sets in ({"company_ids": []}, {"orphan_ids": []}):
            with pytest.raises(ValueError, match="cannot be combined"):
                await service.load_intelligence_facts(
                    session, org, datetime.now(UTC), company_id=uuid.uuid4(), **sets
                )


async def test_sets_always_run_seven_queries(
    register: Callable[..., Any], app_database: Database, database: Database
) -> None:
    ada: Actor = await register("ada")
    assert ada.organization_id
    ids = await _seed(ada, database)
    org = uuid.UUID(ada.organization_id)
    now = datetime.now(UTC)
    acme, orphan = uuid.UUID(ids["Acme"]), uuid.UUID(ids["orphan"])

    async def count(**sets: Any) -> int:
        async with _tenant_session(app_database, ada.organization_id or "") as session:
            await session.execute(text("SELECT 1"))  # begin the transaction outside the count
            with _count_queries(app_database) as statements:
                await service.load_intelligence_facts(session, org, now, **sets)
            return len(statements)

    for sets in (
        {"company_ids": [acme]},
        {"orphan_ids": [orphan]},
        {"company_ids": [acme], "orphan_ids": [orphan]},
        {"company_ids": [], "orphan_ids": []},
        {"company_ids": [uuid.UUID(ids[n]) for n in ("Acme", "Globex", "Initech")]},
    ):
        assert await count(**sets) == 7, sets


async def test_upcoming_activity_facts(
    register: Callable[..., Any], app_database: Database, database: Database
) -> None:
    """The earliest FUTURE counted activity per company and per open
    opportunity; notes never count; past activities and the rules' inputs
    are unaffected."""
    ada: Actor = await register("ada")
    assert ada.organization_id
    ids = await _seed(ada, database)
    org = uuid.UUID(ada.organization_id)
    acme, orphan = uuid.UUID(ids["Acme"]), uuid.UUID(ids["orphan"])
    now = datetime.now(UTC)
    async with _tenant_session(app_database, ada.organization_id) as session:
        before = await service.load_intelligence_facts(session, org, now)
    deal = before.contexts[acme].opportunities[0].id
    base = now.replace(microsecond=0)
    planned = {
        "note": base + timedelta(days=1),  # notes never count
        "call": base + timedelta(days=2),
        "meeting": base + timedelta(days=3),
    }
    for kind, at in planned.items():
        body: dict[str, Any] = {
            "activity_type": kind,
            "title": kind,
            "occurred_at": at.isoformat(),
            "company_id": str(acme),
        }
        if kind == "meeting":
            body["opportunity_id"] = str(deal)
        await _post(ada, "/api/v1/activities", body)
    orphan_email = base + timedelta(days=4)
    await _post(
        ada,
        "/api/v1/activities",
        {
            "activity_type": "email",
            "title": "orphan",
            "occurred_at": orphan_email.isoformat(),
            "opportunity_id": str(orphan),
        },
    )
    async with _tenant_session(app_database, ada.organization_id) as session:
        facts = await service.load_intelligence_facts(session, org, now)
        alone = await service.load_intelligence_facts(
            session, org, now, company_ids=[acme], orphan_ids=[orphan]
        )
    upcoming = facts.upcoming
    assert upcoming.next_company_activity_at == {acme: planned["call"]}  # earliest counted
    assert upcoming.next_opportunity_activity_at == {
        deal: planned["meeting"],
        orphan: orphan_email,
    }
    assert alone.upcoming == upcoming  # the same facts through the sets
    # The rules' inputs ignore future activities: last activity times unchanged.
    assert facts.contexts[acme].activity.last_completed_at == (
        before.contexts[acme].activity.last_completed_at
    )
    assert {o.id: o.last_activity_at for o in facts.contexts[acme].opportunities} == {
        o.id: o.last_activity_at for o in before.contexts[acme].opportunities
    }
    assert facts.contexts[acme].activity.next_meeting_at == planned["meeting"]
