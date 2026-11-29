"""Revenue intelligence (Sprint 4D-1) end to end.

Real PostgreSQL (the API runs as ``revnex_app`` under RLS). CRM deals come
from the MOCKED HubSpot in tests/fake_crm.py (synthetic data), run through the
real sync + ingestion code. Every expected number below is worked out by hand
from the opportunities the test creates.

The integration fixtures (``crm``, ``worker``...) are imported from
test_integrations.py and injected by pytest BY NAME (ruff F811 is expected).
"""

# ruff: noqa: F811

import uuid
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Any

from app.db.session import Database
from app.modules.integrations.models import ExternalObject
from app.modules.integrations.worker import IntegrationWorker
from tests.fake_crm import FakeCRM
from tests.integration.conftest import Actor
from tests.integration.test_integrations import (  # noqa: F401 - fixtures used by name
    app,
    connect_hubspot,
    crm,
    redis_client,
    runtime,
    settings,
    sync,
    worker,
)

REVENUE = "/api/v1/revenue"


async def _company(actor: Actor, name: str) -> str:
    response = await actor.post("/api/v1/companies", json={"name": name})
    assert response.status_code == 201, response.text
    company_id: str = response.json()["id"]
    return company_id


async def _opp(actor: Actor, **fields: Any) -> dict[str, Any]:
    response = await actor.post("/api/v1/opportunities", json={"name": "Deal", **fields})
    assert response.status_code == 201, response.text
    body: dict[str, Any] = response.json()
    return body


async def _get(actor: Actor, path: str, **params: Any) -> dict[str, Any]:
    response = await actor.get(f"{REVENUE}{path}", params=params)
    assert response.status_code == 200, response.text
    body: dict[str, Any] = response.json()
    return body


def _currency(summary: dict[str, Any], code: str) -> dict[str, Any]:
    matches = [row for row in summary["currencies"] if row["currency"] == code]
    assert len(matches) == 1, summary["currencies"]
    return matches[0]


async def _book(actor: Actor) -> tuple[str, str]:
    """A small, hand-checkable book of manual opportunities in USD and EUR."""
    acme = await _company(actor, "Acme")
    globex = await _company(actor, "Globex")
    usd = {"currency": "USD"}
    await _opp(actor, company_id=acme, amount="1000.10", probability="50", stage="Proposal", **usd)
    await _opp(actor, company_id=acme, amount="2000.20", **usd)  # no probability
    await _opp(actor, company_id=acme, **usd)  # no amount
    await _opp(actor, company_id=globex, amount="0.05", probability="50", **usd)
    await _opp(actor, company_id=globex, amount="0.05", probability="50", **usd)
    await _opp(actor, amount="7.00", **usd)  # no company
    await _opp(actor, company_id=acme, amount="500.00", currency="EUR", probability="100")
    for amount, closed in (("0.10", "2026-10-01"), ("0.20", "2026-11-15")):
        await _opp(
            actor, company_id=acme, status="won", amount=amount, actual_close_date=closed, **usd
        )
    await _opp(
        actor,
        company_id=globex,
        status="lost",
        amount="9500.00",
        actual_close_date="2026-09-15",
        **usd,
    )
    return acme, globex


# --- summary --------------------------------------------------------------------------------


async def test_summary_is_per_currency_exact_and_never_mixed(
    register: Callable[..., Any],
) -> None:
    ada: Actor = await register("ada")
    await _book(ada)
    summary = await _get(ada, "/summary")
    assert [row["currency"] for row in summary["currencies"]] == ["EUR", "USD"]
    assert "never added across currencies" in summary["totals_note"]

    usd = _currency(summary, "USD")
    # 1000.10 + 2000.20 + 0.05 + 0.05 + 7.00 (decimal strings, exact)
    assert usd["open"] == {"count": 6, "amount": "3007.40", "without_amount": 1}
    # (1000.10*50 + 0.05*50 + 0.05*50) / 100 = 500.05 + 0.025 + 0.025 = 500.10, rounded ONCE
    # (rounding each row first would give 500.11).
    assert usd["weighted_open"] == {
        "amount": "500.10",
        "included_count": 3,
        "excluded_missing_probability": 2,  # 2000.20 and 7.00
        "excluded_missing_amount": 1,
    }
    assert usd["won"] == {
        "count": 2,
        "amount": "0.30",
        "without_amount": 0,
        "without_close_date": 0,
    }
    assert usd["lost"]["count"] == 1 and usd["lost"]["amount"] == "9500.00"

    eur = _currency(summary, "EUR")
    assert eur["open"] == {"count": 1, "amount": "500.00", "without_amount": 0}
    assert eur["weighted_open"]["amount"] == "500.00"
    assert eur["won"] == {
        "count": 0,
        "amount": "0.00",
        "without_amount": 0,
        "without_close_date": 0,
    }
    assert summary["unknown_currency"]["open"] == {"count": 0, "with_amount": 0}


async def test_period_filters_won_and_lost_by_close_date_only(
    register: Callable[..., Any],
) -> None:
    ada: Actor = await register("ada")
    await _book(ada)
    november = await _get(ada, "/summary", closed_from="2026-11-01", closed_to="2026-11-30")
    usd = _currency(november, "USD")
    assert usd["won"]["count"] == 1 and usd["won"]["amount"] == "0.20"
    assert usd["lost"]["count"] == 0 and usd["lost"]["amount"] == "0.00"
    assert usd["open"]["amount"] == "3007.40"  # open pipeline is always current
    assert november["period"] == {"closed_from": "2026-11-01", "closed_to": "2026-11-30"}
    since_oct = await _get(ada, "/summary", closed_from="2026-10-01")  # inclusive
    assert _currency(since_oct, "USD")["won"]["amount"] == "0.30"

    bad = await ada.get(
        f"{REVENUE}/summary", params={"closed_from": "2026-12-01", "closed_to": "2026-11-01"}
    )
    assert bad.status_code == 422 and bad.json()["error"]["code"] == "invalid_period"


async def test_company_filter_and_ranking_by_company(register: Callable[..., Any]) -> None:
    ada: Actor = await register("ada")
    acme, globex = await _book(ada)
    only_globex = await _get(ada, "/summary", company_id=globex)
    usd = _currency(only_globex, "USD")
    assert usd["open"] == {"count": 2, "amount": "0.10", "without_amount": 0}
    assert usd["lost"]["amount"] == "9500.00"
    assert [row["currency"] for row in only_globex["currencies"]] == ["USD"]

    ranked = await _get(ada, "/by-company", currency="USD")
    assert ranked["status"] == "open" and ranked["total"] == 2
    assert [
        (r["company_name"], r["count"], r["amount"], r["without_amount"]) for r in ranked["items"]
    ] == [
        ("Acme", 3, "3000.30", 1),
        ("Globex", 2, "0.10", 0),
    ]
    assert ranked["without_company"] == {"count": 1, "amount": "7.00"}
    won = await _get(ada, "/by-company", currency="USD", status="won", closed_from="2026-11-01")
    assert [(r["company_name"], r["amount"]) for r in won["items"]] == [("Acme", "0.20")]
    paged = await _get(ada, "/by-company", currency="USD", page=2, page_size=1)
    assert [r["company_name"] for r in paged["items"]] == ["Globex"] and paged["total"] == 2
    eur_only = await _get(ada, "/by-company", currency="EUR")
    assert [(r["company_id"], r["amount"]) for r in eur_only["items"]] == [(acme, "500.00")]
    for params in ({"currency": "usd"}, {"currency": "US"}, {}):
        response = await ada.get(f"{REVENUE}/by-company", params=params)
        assert response.status_code == 422, params


async def test_pipeline_by_stage(register: Callable[..., Any]) -> None:
    ada: Actor = await register("ada")
    await _book(ada)
    stages = await _get(ada, "/by-stage")
    rows = {(r["pipeline"], r["stage"], r["currency"]): r for r in stages["items"]}
    assert rows[(None, "Proposal", "USD")] == {
        "pipeline": None,
        "stage": "Proposal",
        "currency": "USD",
        "count": 1,
        "with_amount": 1,
        "amount": "1000.10",
    }
    assert (
        rows[(None, None, "USD")]["count"] == 5 and rows[(None, None, "USD")]["amount"] == "2007.30"
    )
    assert rows[(None, None, "EUR")]["amount"] == "500.00"
    assert stages["truncated"] is False
    assert all(
        r["currency"] == "EUR" for r in (await _get(ada, "/by-stage", currency="EUR"))["items"]
    )


# --- CRM deals: unknown currency, missing close dates, no double counting --------------------


def _deal(crm: FakeCRM, deal_id: str, **props: Any) -> None:
    values: dict[str, Any] = {
        "dealname": f"Deal {deal_id}",
        "amount": "1000",
        "dealstage": "appointmentscheduled",
        "pipeline": "default",
        "hs_is_closed_won": "false",
        "hs_is_closed_lost": "false",
        "hs_is_closed": "false",
    }
    values.update(props)
    crm.hubspot.put("deals", deal_id, datetime.now(UTC) - timedelta(days=2), **values)


async def test_crm_deals_with_unknown_currency_are_counted_never_summed(
    register: Callable[..., Any], crm: FakeCRM, worker: IntegrationWorker, database: Database
) -> None:
    ada: Actor = await register("ada")
    # A single-currency HubSpot account sends no deal_currency_code at all.
    _deal(crm, "d-unknown-open", amount="1000")
    _deal(crm, "d-usd-open", amount="250", deal_currency_code="USD")
    _deal(  # won, no close date, no currency
        crm, "d-unknown-won", amount="300", hs_is_closed_won="true", hs_is_closed="true"
    )
    _deal(
        crm,
        "d-usd-won",
        amount="400",
        deal_currency_code="USD",
        hs_is_closed_won="true",
        hs_is_closed="true",
        closedate="2026-10-01T00:00:00Z",
    )
    cid = (await connect_hubspot(ada, crm))["id"]
    await sync(ada, cid, worker, sync_type="full", object_types=["deal"])
    await _opp(ada, amount="100.00", currency="USD")  # a manual deal next to CRM ones

    async def check() -> None:
        summary = await _get(ada, "/summary")
        assert [row["currency"] for row in summary["currencies"]] == ["USD"]
        usd = _currency(summary, "USD")
        assert usd["open"]["count"] == 2 and usd["open"]["amount"] == "350.00"
        assert usd["won"]["count"] == 1 and usd["won"]["amount"] == "400.00"
        assert summary["unknown_currency"] == {
            "open": {"count": 1, "with_amount": 1},
            "won": {"count": 1, "with_amount": 1, "without_close_date": 1},
            "lost": {"count": 0, "with_amount": 0, "without_close_date": 0},
        }
        stages = await _get(ada, "/by-stage")
        unknown = [r for r in stages["items"] if r["currency"] is None]
        assert unknown and all(r["amount"] is None for r in unknown)  # never summed

    await check()
    # Running the same sync again must not double count anything.
    await sync(ada, cid, worker, sync_type="full", object_types=["deal"])
    await check()
    # A legacy Sprint 3 staged deal (external_objects) is never revenue.
    assert ada.organization_id
    async with database.session_factory() as session:
        session.add(
            ExternalObject(
                organization_id=uuid.UUID(ada.organization_id),
                integration_connection_id=uuid.UUID(cid),
                provider="hubspot",
                object_type="deal",
                external_record_id="legacy-1",
                name="Legacy staged deal",
                data={"amount": "999999", "deal_currency_code": "USD"},
            )
        )
        await session.commit()
    await check()

    # With a period, the won deal without a close date drops out (it is in
    # all-time figures only) but is still reported as such.
    october = await _get(ada, "/summary", closed_from="2026-10-01", closed_to="2026-10-31")
    assert october["unknown_currency"]["won"] == {
        "count": 0,
        "with_amount": 0,
        "without_close_date": 1,
    }
    assert _currency(october, "USD")["won"]["amount"] == "400.00"


# --- tenancy and permissions ------------------------------------------------------------------


async def test_revenue_is_tenant_scoped_and_needs_opportunity_read(
    register: Callable[..., Any], add_member: Callable[..., Any]
) -> None:
    ada: Actor = await register("ada")
    bob: Actor = await register("bob")
    mo: Actor = await register("mo")
    await add_member(ada, mo, "member")
    acme, _ = await _book(ada)

    empty = await _get(bob, "/summary")
    assert empty["currencies"] == [] and empty["unknown_currency"]["open"]["count"] == 0
    assert (await _get(bob, "/by-company", currency="USD"))["total"] == 0
    assert (await _get(bob, "/by-stage"))["items"] == []
    for path in ("/summary", "/by-stage"):
        response = await bob.get(f"{REVENUE}{path}", params={"company_id": acme})
        assert response.status_code == 404, path  # Ada's company is invisible to Bob

    member_view = await mo.get(f"{REVENUE}/summary", org=ada.organization_id)
    assert member_view.status_code == 200  # every role may read opportunities
    assert _currency(member_view.json(), "USD")["open"]["amount"] == "3007.40"

    for path in ("/summary", "/by-stage", "/by-company?currency=USD"):
        assert (await ada.client.get(f"{REVENUE}{path}")).status_code == 401, path
