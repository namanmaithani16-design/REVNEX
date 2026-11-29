"""Intelligence detail endpoints, priority-v1 (Sprint 4E-2), end to end.

Real PostgreSQL: the API runs as ``revnex_app`` under RLS. The owner
connection (``database``) only arranges facts the API cannot create
(expired signals, old engagement snapshots, a missing currency) and counts
rows. Synthetic data only.
"""

import uuid
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from datetime import UTC, date, datetime, timedelta
from types import SimpleNamespace
from typing import Any

import pytest
from sqlalchemy import event, text

from app.db.session import Database
from app.db.tenancy import set_current_organization
from app.modules.intelligence import service
from app.modules.organizations import permissions
from app.modules.organizations.models import OrganizationRole
from app.modules.organizations.permissions import Permission
from tests.integration.conftest import Actor

API = "/api/v1/intelligence"


def _ago(days: float) -> str:
    return (datetime.now(UTC) - timedelta(days=days)).isoformat()


def _in(days: int) -> str:
    return (date.today() + timedelta(days=days)).isoformat()


async def _company(actor: Actor, name: str = "Acme", **extra: Any) -> str:
    response = await actor.post("/api/v1/companies", json={"name": name, **extra})
    assert response.status_code == 201, response.text
    company_id: str = response.json()["id"]
    return company_id


async def _opp(actor: Actor, **fields: Any) -> str:
    response = await actor.post("/api/v1/opportunities", json={"name": "Deal", **fields})
    assert response.status_code == 201, response.text
    opportunity_id: str = response.json()["id"]
    return opportunity_id


async def _activity(actor: Actor, company: str, kind: str, days: float, **extra: Any) -> None:
    response = await actor.post(
        "/api/v1/activities",
        json={
            "activity_type": kind,
            "title": kind,
            "occurred_at": _ago(days),
            "company_id": company,
            **extra,
        },
    )
    assert response.status_code == 201, response.text


async def _signal(actor: Actor, company: str, signal_type: str, **fields: Any) -> str:
    response = await actor.post(
        f"/api/v1/companies/{company}/signals",
        json={"signal_type": signal_type, "reason": f"{signal_type} observed", **fields},
    )
    assert response.status_code == 201, response.text
    signal_id: str = response.json()["id"]
    return signal_id


async def _get(actor: Actor, path: str, status: int = 200, **kw: Any) -> dict[str, Any]:
    response = await actor.get(f"{API}{path}", **kw)
    assert response.status_code == status, response.text
    body: dict[str, Any] = response.json()
    return body


async def _owner_sql(database: Database, sql: str, **params: Any) -> None:
    async with database.engine.begin() as connection:
        await connection.execute(text(sql), params)


async def _snapshot(
    database: Database, org: str, company: str, category: str, *, as_of_hours: float
) -> None:
    """A scored engagement snapshot that is the LATEST one, with an old as_of."""
    await _owner_sql(
        database,
        "INSERT INTO engagement_snapshots (organization_id, company_id, model_version, status, "
        "score, category, factors, coverage, reason, window_start, as_of, trigger, computed_at) "
        "VALUES (:org, :company, 'engagement-v1', 'scored', :score, :category, '[]', "
        "'{\"confidence\": \"normal\"}', NULL, now() - interval '90 days', "
        "now() - make_interval(secs => :secs), 'daily_refresh', now() + interval '1 second')",
        org=org,
        company=company,
        score={"low": 30, "medium": 55, "high": 80}[category],
        category=category,
        secs=as_of_hours * 3600,
    )


def _reasons(dimension: dict[str, Any]) -> set[str]:
    return {r["code"] for r in dimension["reasons"]}


# --- company detail -----------------------------------------------------------------------------


async def test_company_without_anything(register: Callable[..., Any]) -> None:
    ada: Actor = await register("ada")
    company = await _company(ada)
    body = await _get(ada, f"/companies/{company}")
    assert body["model_version"] == "priority-v1" and body["company_id"] == company
    assert datetime.fromisoformat(body["evaluated_at"]).tzinfo is not None
    assert (body["tier"], body["urgency"]["level"], body["importance"]["level"]) == (
        "none",
        "none",
        "none",
    )
    assert body["engagement"]["level"] == "unknown"  # no snapshot yet: never "low" or 0
    assert body["engagement"]["fresh"]["status"] == "insufficient_data"
    assert body["confidence"]["level"] == "high"
    assert body["opportunities"] == [] and body["actions"] == []


async def test_company_with_open_deals_excludes_won_and_lost(
    register: Callable[..., Any],
) -> None:
    ada: Actor = await register("ada")
    company = await _company(ada)
    await _activity(ada, company, "call", 1, direction="outbound")
    soon = await _opp(
        ada,
        name="Soon",
        company_id=company,
        probability="80",
        amount="300.00",
        currency="USD",
        expected_close_date=_in(10),
    )
    later = await _opp(
        ada, name="Later", company_id=company, probability="10", expected_close_date=_in(100)
    )
    await _opp(ada, name="Won", company_id=company, status="won", amount="999.00", currency="USD")
    await _opp(ada, name="Lost", company_id=company, status="lost")
    body = await _get(ada, f"/companies/{company}")
    assert [o["opportunity_id"] for o in body["opportunities"]] == [soon, later]  # ranked
    assert body["urgency"]["level"] == "now" and "closing_soon" in _reasons(body["urgency"])
    # Fewer than 5 USD amounts: the amount band is unknown, the level is kept
    # (high probability, one step down) and the gap is explicit.
    assert body["importance"]["level"] == "medium"
    value = next(r for r in body["importance"]["reasons"] if r["level"] == "medium")
    assert value["incomplete"] == ["currency_threshold_unavailable"]
    assert "incomplete_commercial_evidence" in body["importance"]["notes"]
    assert body["tier"] == "P1"


async def test_currency_specific_thresholds(
    register: Callable[..., Any], database: Database
) -> None:
    ada: Actor = await register("ada")
    company = await _company(ada)
    for amount in ("100.00", "200.00", "300.00", "400.00", "500.00"):
        await _opp(ada, name=f"usd {amount}", amount=amount, currency="USD")  # other deals
    big = await _opp(
        ada,
        name="Big",
        company_id=company,
        probability="80",
        amount="450.00",
        currency="USD",
        expected_close_date=_in(60),
    )
    eur = await _opp(
        ada,
        name="Euro",
        company_id=company,
        probability="80",
        amount="999999.00",
        currency="EUR",
        expected_close_date=_in(60),
    )
    nocurrency = await _opp(
        ada,
        name="NoCurrency",
        company_id=company,
        probability="80",
        amount="10.00",
        currency="USD",
        expected_close_date=_in(60),
    )
    await _owner_sql(
        database, "UPDATE opportunities SET currency = NULL WHERE id = :id", id=nocurrency
    )

    big_body = await _get(ada, f"/opportunities/{big}")
    assert big_body["importance"]["level"] == "high"  # 80 % + p75 band of 6 USD amounts
    deal = next(r for r in big_body["importance"]["reasons"] if r["code"] == "deal_value")
    assert deal["incomplete"] == [] and "high band for USD" in deal["text"]
    eur_body = await _get(ada, f"/opportunities/{eur}")
    eur_deal = next(r for r in eur_body["importance"]["reasons"] if r["code"] == "deal_value")
    assert eur_deal["incomplete"] == ["currency_threshold_unavailable"]  # never compared to USD
    assert eur_body["importance"]["level"] == "medium"
    nc_body = await _get(ada, f"/opportunities/{nocurrency}")
    nc_deal = next(r for r in nc_body["importance"]["reasons"] if r["code"] == "deal_value")
    assert nc_deal["incomplete"] == ["currency_unknown"]


async def test_missing_probability_and_amount_stay_unknown(register: Callable[..., Any]) -> None:
    ada: Actor = await register("ada")
    company = await _company(ada)
    blank = await _opp(ada, name="Blank", company_id=company, expected_close_date=_in(60))
    body = await _get(ada, f"/opportunities/{blank}")
    assert body["importance"]["level"] == "unknown" and body["probability"] is None
    deal = body["importance"]["reasons"][0]
    assert deal["contributes"] is False
    assert set(deal["incomplete"]) == {"probability_unknown", "amount_unknown"}
    company_body = await _get(ada, f"/companies/{company}")
    assert company_body["importance"]["level"] == "unknown"  # context exists, values missing


# --- engagement ----------------------------------------------------------------------------------


async def test_engagement_missing_insufficient_and_stale(
    register: Callable[..., Any], database: Database
) -> None:
    ada: Actor = await register("ada")
    assert ada.organization_id
    missing = await _company(ada, "Missing")
    assert (await _get(ada, f"/companies/{missing}"))["engagement"]["level"] == "unknown"

    thin = await _company(ada, "Thin")
    await _activity(ada, thin, "note", 1)  # the hook writes an insufficient-data snapshot
    body = await _get(ada, f"/companies/{thin}")
    assert body["engagement"]["level"] == "insufficient" and not body["engagement"]["floor"]

    stale = await _company(ada, "Stale")
    await _activity(ada, stale, "call", 2, direction="outbound")
    await _snapshot(database, ada.organization_id, stale, "high", as_of_hours=72)
    body = await _get(ada, f"/companies/{stale}")
    engagement = body["engagement"]
    assert engagement["level"] == "high" and engagement["possibly_stale"] is True
    assert "engagement_possibly_stale" in engagement["notes"]
    assert body["tier"] == "P3"  # decided by the engagement floor ...
    assert body["confidence"]["level"] == "medium"  # ... so staleness lowers confidence
    assert engagement["fresh"]["status"] == "insufficient_data"  # labelled live comparison


async def test_opportunity_inherits_company_engagement_and_agrees_with_company(
    register: Callable[..., Any], database: Database
) -> None:
    ada: Actor = await register("ada")
    assert ada.organization_id
    company = await _company(ada)
    await _activity(ada, company, "meeting", 1)
    await _snapshot(database, ada.organization_id, company, "high", as_of_hours=1)
    first = await _opp(
        ada, name="A", company_id=company, probability="50", expected_close_date=_in(30)
    )
    second = await _opp(ada, name="B", company_id=company, expected_close_date=_in(200))
    company_body = await _get(ada, f"/companies/{company}")
    summaries = {o["opportunity_id"]: o for o in company_body["opportunities"]}
    for opportunity_id in (first, second):
        body = await _get(ada, f"/opportunities/{opportunity_id}")
        assert body["engagement"]["level"] == company_body["engagement"]["level"] == "high"
        assert body["engagement"]["floor"] is True and body["engagement"]["fresh"] is None
        summary = summaries[opportunity_id]
        assert (body["tier"], body["urgency"]["level"], body["importance"]["level"]) == (
            summary["tier"],
            summary["urgency"],
            summary["importance"],
        )


async def test_opportunity_without_company(register: Callable[..., Any]) -> None:
    ada: Actor = await register("ada")
    orphan = await _opp(ada, name="Orphan", probability="50", expected_close_date=_in(20))
    body = await _get(ada, f"/opportunities/{orphan}")
    assert body["company_id"] is None and body["engagement"]["level"] == "unknown"
    assert body["engagement"]["floor"] is False
    assert [a["code"] for a in body["actions"]] == ["link_company"]


# --- signals ------------------------------------------------------------------------------------


async def test_only_effective_signals_count(
    register: Callable[..., Any], database: Database
) -> None:
    ada: Actor = await register("ada")
    company = await _company(ada)
    active = await _signal(ada, company, "funding", severity="low")
    expired = await _signal(ada, company, "budget_confirmed", severity="high")
    dismissed = await _signal(ada, company, "expansion_interest", severity="high")
    resolved = await _signal(ada, company, "competitor_evaluation", severity="high")
    await _owner_sql(
        database,
        "UPDATE buying_signals SET observed_at = now() - interval '10 days', "
        "expires_at = now() - interval '1 minute' WHERE id = :id",
        id=expired,
    )
    assert (await ada.post(f"/api/v1/signals/{dismissed}/dismiss", json={})).status_code == 200
    assert (await ada.post(f"/api/v1/signals/{resolved}/resolve", json={})).status_code == 200
    body = await _get(ada, f"/companies/{company}")
    evidence = {
        e["id"]
        for d in ("urgency", "importance", "engagement")
        for r in body[d]["reasons"]
        for e in r["evidence"]
    }
    assert active in evidence and not {expired, dismissed, resolved} & evidence
    assert body["importance"]["level"] == "low" and body["urgency"]["level"] == "none"
    reason = next(r for r in body["importance"]["reasons"] if r["signal_type"] == "funding")
    assert reason["source"] == "manual"


async def test_actions_are_suggestions_and_nothing_is_written(
    register: Callable[..., Any], database: Database
) -> None:
    ada: Actor = await register("ada")
    company = await _company(ada)
    overdue = await _opp(ada, name="Overdue", company_id=company, probability="60")
    await _owner_sql(
        database,
        "UPDATE opportunities SET expected_close_date = current_date - 5 WHERE id = :id",
        id=overdue,
    )
    tables = (
        "opportunities",
        "activities",
        "buying_signals",
        "buying_signal_events",
        "audit_events",
        "engagement_snapshots",
    )

    async def counts() -> dict[str, int]:
        async with database.engine.connect() as connection:
            return {
                t: int(await connection.scalar(text(f"SELECT count(*) FROM {t}")) or 0)
                for t in tables
            }

    before = await counts()
    company_body = await _get(ada, f"/companies/{company}")
    opportunity_body = await _get(ada, f"/opportunities/{overdue}")
    assert await counts() == before  # read-only: no CRM update, activity, signal or audit row
    assert [a["code"] for a in opportunity_body["actions"]] == ["update_close_date"]
    for action in company_body["actions"] + opportunity_body["actions"]:
        assert action["suggestion_only"] is True and action["evidence"]
    assert {"update_close_date", "assign_owner"} <= {a["code"] for a in company_body["actions"]}


# --- isolation, permissions, errors --------------------------------------------------------------


async def test_other_organizations_get_404(register: Callable[..., Any]) -> None:
    ada: Actor = await register("ada")
    bob: Actor = await register("bob")
    company = await _company(ada)
    opportunity = await _opp(ada, company_id=company, probability="50")
    await _get(bob, f"/companies/{company}", 404)
    await _get(bob, f"/opportunities/{opportunity}", 404)
    # Bob's own data never mixes in: his opportunity amounts do not move Ada's thresholds.
    for amount in ("1.00", "2.00", "3.00", "4.00", "5.00"):
        await _opp(bob, amount=amount, currency="USD")
    body = await _get(ada, f"/opportunities/{opportunity}")
    assert body["opportunity_id"] == opportunity


async def test_permissions_auth_and_not_found(
    register: Callable[..., Any], add_member: Callable[..., Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    ada: Actor = await register("ada")
    mo: Actor = await register("mo")
    await add_member(ada, mo, "member")
    company = await _company(ada)
    opportunity = await _opp(ada, company_id=company)
    org = ada.organization_id
    assert (await mo.get(f"{API}/companies/{company}", org=org)).status_code == 200
    without_signals = permissions.ROLE_PERMISSIONS[OrganizationRole.MEMBER] - {
        Permission.SIGNALS_READ
    }
    monkeypatch.setitem(permissions.ROLE_PERMISSIONS, OrganizationRole.MEMBER, without_signals)
    for path in (f"/companies/{company}", f"/opportunities/{opportunity}"):
        response = await mo.get(f"{API}{path}", org=org)
        assert response.status_code == 403, path
        assert response.json()["error"]["details"]["required_permission"] == "signals:read"
    monkeypatch.undo()
    for path in (f"/companies/{company}", f"/opportunities/{opportunity}"):
        assert (await ada.client.get(f"{API}{path}")).status_code == 401
        no_org = await ada.client.get(
            f"{API}{path}", headers={"Authorization": f"Bearer {ada.access_token}"}
        )
        assert (
            no_org.status_code == 400 and no_org.json()["error"]["code"] == "organization_required"
        )
    await _get(ada, f"/companies/{uuid.uuid4()}", 404)
    await _get(ada, f"/opportunities/{uuid.uuid4()}", 404)
    won = await _opp(ada, company_id=company, status="won")
    conflict = await _get(ada, f"/opportunities/{won}", 409)
    assert conflict["error"]["code"] == "opportunity_not_open"


# --- determinism and query count -----------------------------------------------------------------


async def test_evaluation_is_deterministic_for_the_same_facts_and_now(
    register: Callable[..., Any], app_database: Database
) -> None:
    ada: Actor = await register("ada")
    assert ada.organization_id
    org = uuid.UUID(ada.organization_id)
    company = await _company(ada)
    await _activity(ada, company, "call", 2, direction="inbound")
    await _activity(ada, company, "email", 4, direction="inbound")
    await _opp(
        ada,
        company_id=company,
        probability="70",
        amount="100.00",
        currency="USD",
        expected_close_date=_in(12),
    )
    await _signal(ada, company, "budget_confirmed", severity="high")
    now = datetime.now(UTC)
    ctx = SimpleNamespace(organization_id=org)

    async def evaluate() -> Any:
        async with app_database.session_factory() as session:
            await set_current_organization(session, org)
            context = await service.load_company_context(session, ctx, uuid.UUID(company), now)  # type: ignore[arg-type]
            return context, service.evaluate_company_context(context, now)

    first_context, first = await evaluate()
    second_context, second = await evaluate()
    assert first_context == second_context and first == second
    assert first[0].tier == "P1" and first[0].evaluated_at == now


@contextmanager
def _count_queries(database: Database) -> Iterator[list[str]]:
    statements: list[str] = []

    def record(_c: Any, _cursor: Any, statement: str, *_: Any) -> None:
        statements.append(statement)

    engine = database.engine.sync_engine
    event.listen(engine, "before_cursor_execute", record)
    try:
        yield statements
    finally:
        event.remove(engine, "before_cursor_execute", record)


async def test_query_count_does_not_grow_with_data(
    register: Callable[..., Any], app_database: Database
) -> None:
    ada: Actor = await register("ada")
    small = await _company(ada, "Small")
    await _opp(ada, company_id=small, probability="50", amount="10.00", currency="USD")
    await _signal(ada, small, "funding")
    await _activity(ada, small, "call", 1, direction="inbound")

    big = await _company(ada, "Big")
    for i in range(8):
        await _opp(
            ada,
            name=f"deal {i}",
            company_id=big,
            probability=str(10 * i),
            amount=f"{i + 1}00.00",
            currency=("USD", "EUR")[i % 2],
            expected_close_date=_in(5 * i),
        )
        await _activity(
            ada,
            big,
            ("call", "meeting", "email")[i % 3],
            i + 1,
            **({"direction": "inbound"} if i % 3 != 1 else {}),
        )
    for signal_type in ("funding", "hiring", "budget_confirmed", "other", "champion_identified"):
        await _signal(ada, big, signal_type)

    counts = {}
    for name, company in (("small", small), ("big", big)):
        with _count_queries(app_database) as statements:
            await _get(ada, f"/companies/{company}")
        counts[name] = len(statements)
    assert counts["small"] == counts["big"], counts  # no N+1
    assert counts["big"] <= 20, counts  # auth + tenant context + Q1-Q7 + fresh engagement
