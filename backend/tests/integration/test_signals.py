"""Buying signals foundation (Sprint 4D-2) end to end.

Real PostgreSQL: the API runs as ``revnex_app`` (RLS + column-level UPDATE
grants); the owner connection (``database``) is used only to arrange data
the API cannot create (derived rows, expired signals) and to inspect results.
Synthetic data only.
"""

import asyncio
import uuid
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from sqlalchemy import select, text
from sqlalchemy.exc import DBAPIError

from app.db.session import Database
from app.db.tenancy import set_current_organization
from app.modules.audit.models import AuditEvent
from app.modules.opportunities import service as opportunities_service
from app.modules.signals.models import BuyingSignal, BuyingSignalEvent
from tests.integration.conftest import Actor

SIGNALS = "/api/v1/signals"


async def _company(actor: Actor, name: str = "Acme", **extra: Any) -> str:
    response = await actor.post("/api/v1/companies", json={"name": name, **extra})
    assert response.status_code == 201, response.text
    company_id: str = response.json()["id"]
    return company_id


async def _signal(
    actor: Actor, company_id: str, *, org: str | None = None, **fields: Any
) -> dict[str, Any]:
    body = {"signal_type": "budget_confirmed", "reason": "CFO confirmed budget", **fields}
    response = await actor.post(f"/api/v1/companies/{company_id}/signals", json=body, org=org)
    assert response.status_code == 201, response.text
    created: dict[str, Any] = response.json()
    return created


async def _act(
    actor: Actor, signal_id: str, action: str, *, org: str | None = None, **body: Any
) -> Any:
    return await actor.post(f"{SIGNALS}/{signal_id}/{action}", json=body or None, org=org)


async def _events(database: Database, signal_id: str) -> list[BuyingSignalEvent]:
    async with database.session_factory() as session:
        rows = await session.scalars(
            select(BuyingSignalEvent)
            .where(BuyingSignalEvent.signal_id == uuid.UUID(signal_id))
            .order_by(BuyingSignalEvent.created_at, BuyingSignalEvent.id)
        )
        return list(rows)


async def _audit(database: Database, organization_id: str, prefix: str) -> list[AuditEvent]:
    async with database.session_factory() as session:
        rows = await session.scalars(
            select(AuditEvent)
            .where(
                AuditEvent.organization_id == uuid.UUID(organization_id),
                AuditEvent.event_type.startswith(prefix),
            )
            .order_by(AuditEvent.created_at)
        )
        return list(rows)


async def _owner_sql(database: Database, sql: str, **params: Any) -> None:
    async with database.engine.begin() as connection:
        await connection.execute(text(sql), params)


async def _expire(database: Database, signal_id: str) -> None:
    """Arrange an EXPIRED signal (only the owner may move these timestamps)."""
    await _owner_sql(
        database,
        "UPDATE buying_signals SET observed_at = now() - interval '10 days', "
        "expires_at = now() - interval '1 day' WHERE id = :id",
        id=signal_id,
    )


async def _derived(database: Database, organization_id: str, company_id: str) -> str:
    """A derived signal as Sprint 4D-3 will write it (no creator, a model version)."""
    signal_id = str(uuid.uuid4())
    await _owner_sql(
        database,
        "INSERT INTO buying_signals (id, organization_id, company_id, source, signal_type, "
        "model_version, severity, confidence, reason, evidence, observed_at, expires_at) "
        "VALUES (:id, :org, :company, 'derived', 'meeting_momentum', 'signals-v1', 'medium', "
        "'medium', "
        "'2 meetings in 14 days', '{\"meetings\": 2}', now(), now() + interval '14 days')",
        id=signal_id,
        org=organization_id,
        company=company_id,
    )
    return signal_id


# --- create ----------------------------------------------------------------------------------


async def test_create_with_defaults_records_event_and_label_only_audit(
    register: Callable[..., Any], database: Database
) -> None:
    ada: Actor = await register("ada")
    assert ada.organization_id
    company = await _company(ada)
    before = datetime.now(UTC)
    created = await _signal(
        ada,
        company,
        reason="  Board approved a 2027 budget, see Jane's note  ",
        evidence_url="https://acme.com/news?ref=secret-token",
    )
    assert created["source"] == "manual" and created["model_version"] is None
    assert created["last_observed_at"] is None
    assert created["evidence"] == {} and created["status"] == "active"
    assert created["effective_status"] == "active" and created["is_expired"] is False
    assert (created["severity"], created["confidence"]) == ("medium", "medium")
    assert created["reason"] == "Board approved a 2027 budget, see Jane's note"
    assert created["company_name"] == "Acme" and created["opportunity_name"] is None
    assert created["created_by_user_id"] == ada.user_id
    observed = datetime.fromisoformat(created["observed_at"])
    expires = datetime.fromisoformat(created["expires_at"])
    assert before <= observed <= datetime.now(UTC)
    assert timedelta(days=89, hours=23) < expires - before < timedelta(days=90, minutes=5)

    (event,) = await _events(database, created["id"])
    assert (event.event_type, event.from_status, event.to_status) == ("created", None, "active")
    assert str(event.actor_user_id) == ada.user_id
    (audit,) = await _audit(database, ada.organization_id, "signal.")
    assert audit.event_type == "signal.created" and str(audit.resource_id) == created["id"]
    assert audit.event_metadata == {
        "signal_type": "budget_confirmed",
        "source": "manual",
        "severity": "medium",
        "confidence": "medium",
        "has_evidence_url": True,
        "has_opportunity": False,
    }
    assert "Jane" not in repr(audit.event_metadata) and "acme.com" not in repr(audit.event_metadata)


async def test_create_validation(register: Callable[..., Any]) -> None:
    ada: Actor = await register("ada")
    bob: Actor = await register("bob")
    acme = await _company(ada, "Acme")
    globex = await _company(ada, "Globex")
    url = f"/api/v1/companies/{acme}/signals"
    base = {"signal_type": "hiring", "reason": "Posted 12 sales roles"}
    for extra in (
        {"source": "derived"},
        {"model_version": "signals-v1"},
        {"evidence": {"a": 1}},
        {"dedup_key": "k"},
        {"status": "resolved"},
        {"evidence_url": "javascript:alert(1)"},
        {"reason": "   "},
        {"observed_at": (datetime.now(UTC) + timedelta(days=1)).isoformat()},
    ):
        response = await ada.post(url, json={**base, **extra})
        assert response.status_code == 422, extra

    opp_globex = await ada.post(
        "/api/v1/opportunities", json={"name": "Globex deal", "company_id": globex}
    )
    response = await ada.post(url, json={**base, "opportunity_id": opp_globex.json()["id"]})
    assert response.status_code == 422
    assert response.json()["error"]["code"] == "inconsistent_associations"
    bob_company = await _company(bob, "Bco")
    bob_opp = await bob.post("/api/v1/opportunities", json={"name": "B", "company_id": bob_company})
    response = await ada.post(url, json={**base, "opportunity_id": bob_opp.json()["id"]})
    assert response.status_code == 422  # another organization's opportunity: never linked
    assert (await bob.post(url, json=base)).status_code == 404  # Ada's company is invisible

    opp_acme = await ada.post(
        "/api/v1/opportunities", json={"name": "Acme deal", "company_id": acme}
    )
    linked = await _signal(ada, acme, opportunity_id=opp_acme.json()["id"], severity="high")
    assert linked["opportunity_name"] == "Acme deal" and linked["severity"] == "high"


# --- lists, expiry, lifecycle ----------------------------------------------------------------


async def test_lists_filter_by_effective_status(
    register: Callable[..., Any], database: Database
) -> None:
    ada: Actor = await register("ada")
    acme = await _company(ada, "Acme")
    globex = await _company(ada, "Globex")
    active = await _signal(ada, acme, signal_type="funding", severity="high")
    expired = await _signal(ada, acme)
    dismissed = await _signal(ada, globex)
    resolved = await _signal(ada, globex)
    await _expire(database, expired["id"])
    assert (await _act(ada, dismissed["id"], "dismiss")).status_code == 200
    assert (await _act(ada, resolved["id"], "resolve")).status_code == 200

    async def ids(url: str, **params: Any) -> set[str]:
        response = await ada.get(url, params=params)
        assert response.status_code == 200, response.text
        return {item["id"] for item in response.json()["items"]}

    assert await ids(SIGNALS) == {active["id"]}  # default: active only
    assert await ids(SIGNALS, status="expired") == {expired["id"]}
    assert await ids(SIGNALS, status="dismissed") == {dismissed["id"]}
    assert await ids(SIGNALS, status="resolved") == {resolved["id"]}
    assert len(await ids(SIGNALS, status="all")) == 4
    assert await ids(SIGNALS, status="all", severity="high") == {active["id"]}
    assert await ids(SIGNALS, status="all", signal_type="funding") == {active["id"]}
    assert await ids(SIGNALS, status="all", source="derived") == set()
    assert await ids(f"/api/v1/companies/{globex}/signals", status="all") == {
        dismissed["id"],
        resolved["id"],
    }
    one = (await ada.get(f"{SIGNALS}/{expired['id']}")).json()
    assert one["status"] == "active" and one["effective_status"] == "expired" and one["is_expired"]
    paged = await ada.get(SIGNALS, params={"status": "all", "page_size": 1, "page": 2})
    assert paged.json()["total"] == 4 and len(paged.json()["items"]) == 1
    assert (await ada.get(SIGNALS, params={"status": "bogus"})).status_code == 422


async def test_lifecycle_transitions_and_history(
    register: Callable[..., Any], database: Database
) -> None:
    ada: Actor = await register("ada")
    assert ada.organization_id
    company = await _company(ada)
    signal = await _signal(ada, company)
    sid = signal["id"]

    for action in ("reactivate",):  # active -> reactivate is not allowed
        response = await _act(ada, sid, action)
        assert response.status_code == 409
        assert response.json()["error"]["details"] == {"current_status": "active", "action": action}

    dismissed = await _act(ada, sid, "dismiss", reason="Wrong contact")
    assert dismissed.status_code == 200
    body = dismissed.json()
    assert body["status"] == "dismissed" and body["status_reason"] == "Wrong contact"
    assert body["status_changed_by_user_id"] == ada.user_id
    # The facts never change.
    for key in ("signal_type", "severity", "confidence", "reason", "observed_at", "evidence"):
        assert body[key] == signal[key], key
    assert datetime.fromisoformat(body["updated_at"]) > datetime.fromisoformat(signal["updated_at"])

    for action in ("dismiss", "resolve"):  # no dismissed -> dismissed/resolved
        response = await _act(ada, sid, action)
        assert response.status_code == 409, action

    reactivated = await _act(ada, sid, "reactivate", reason="Confirmed again")
    assert reactivated.status_code == 200 and reactivated.json()["effective_status"] == "active"
    resolved = await _act(ada, sid, "resolve")
    assert resolved.json()["status"] == "resolved" and resolved.json()["status_reason"] is None

    events = await _events(database, sid)
    assert [(e.event_type, e.from_status, e.to_status) for e in events] == [
        ("created", None, "active"),
        ("dismissed", "active", "dismissed"),
        ("reactivated", "dismissed", "active"),
        ("resolved", "active", "resolved"),
    ]
    assert events[1].reason == "Wrong contact" and events[2].reason == "Confirmed again"
    history = await ada.get(f"{SIGNALS}/{sid}/events")
    assert [e["event_type"] for e in history.json()["items"]] == [
        "created",
        "dismissed",
        "reactivated",
        "resolved",
    ]
    audits = [a.event_type for a in await _audit(database, ada.organization_id, "signal.")]
    assert audits == ["signal.created", "signal.dismissed", "signal.reactivated", "signal.resolved"]
    # A refused transition wrote nothing.
    assert len(events) == 4


async def test_expired_signals_can_be_closed_or_renewed(
    register: Callable[..., Any], database: Database
) -> None:
    ada: Actor = await register("ada")
    company = await _company(ada)
    first = await _signal(ada, company)
    second = await _signal(ada, company)
    for signal in (first, second):
        await _expire(database, signal["id"])

    dismissed = await _act(ada, first["id"], "dismiss")
    assert dismissed.status_code == 200 and dismissed.json()["status"] == "dismissed"
    assert (await _events(database, first["id"]))[-1].details == {"was_expired": True}

    old_expiry = (await ada.get(f"{SIGNALS}/{second['id']}")).json()["expires_at"]
    wanted = (datetime.now(UTC) + timedelta(days=30)).replace(microsecond=0)
    renewed = await _act(ada, second["id"], "reactivate", expires_at=wanted.isoformat())
    assert renewed.status_code == 200, renewed.text
    assert renewed.json()["effective_status"] == "active"
    assert datetime.fromisoformat(renewed.json()["expires_at"]) == wanted
    event = (await _events(database, second["id"]))[-1]
    assert event.event_type == "reactivated" and event.from_status == "active"
    assert event.details["was_expired"] is True
    assert datetime.fromisoformat(event.details["expires_at"]["from"]) == datetime.fromisoformat(
        old_expiry
    )
    for bad in ({"expires_at": "2020-01-01T00:00:00Z"}, {"severity": "low"}):
        response = await _act(ada, second["id"], "reactivate", **bad)
        assert response.status_code == 422, bad


# --- permissions: lifecycle only, own = creator or CURRENT account owner ----------------------


async def test_permissions_creator_account_owner_and_manager(
    register: Callable[..., Any], add_member: Callable[..., Any], database: Database
) -> None:
    ada: Actor = await register("ada")  # owner
    mia: Actor = await register("mia")
    max_: Actor = await register("max")
    meg: Actor = await register("meg")
    for member, role in ((mia, "member"), (max_, "member"), (meg, "manager")):
        await add_member(ada, member, role)
    assert ada.organization_id
    org = ada.organization_id
    company = await _company(ada)

    mias = await _signal(mia, company, org=org)
    assert (await _act(max_, mias["id"], "dismiss", org=org)).status_code == 403
    assert (await _act(mia, mias["id"], "dismiss", org=org)).status_code == 200  # creator

    derived = await _derived(database, org, company)
    shown = (await mia.get(f"{SIGNALS}/{derived}", org=org)).json()
    assert shown["source"] == "derived" and shown["model_version"] == "signals-v1"
    response = await _act(max_, derived, "dismiss", org=org)
    assert response.status_code == 403 and response.json()["error"]["code"] == "not_record_owner"

    # Max becomes the company's account owner: "own" now covers its signals.
    assigned = await ada.patch(f"/api/v1/companies/{company}", json={"owner_user_id": max_.user_id})
    assert assigned.status_code == 200, assigned.text
    assert (await _act(max_, derived, "dismiss", org=org)).status_code == 200
    # Ownership moves to Mia: Max loses "own" access at once.
    await ada.patch(f"/api/v1/companies/{company}", json={"owner_user_id": mia.user_id})
    assert (await _act(max_, derived, "reactivate", org=org)).status_code == 403
    assert (await _act(mia, derived, "reactivate", org=org)).status_code == 200

    other = await _signal(max_, company, org=org)
    assert (await _act(meg, other["id"], "resolve", org=org)).status_code == 200  # manager: any
    for actor in (mia, max_, meg):  # every role reads and creates
        assert (await actor.get(SIGNALS, org=org, params={"status": "all"})).status_code == 200
        await _signal(actor, company, org=org)

    # No update endpoint at all: facts are immutable.
    assert (
        await ada.patch(f"{SIGNALS}/{other['id']}", json={"severity": "low"})
    ).status_code == 405


# --- concurrency ----------------------------------------------------------------------------


async def test_concurrent_actions_have_exactly_one_winner(
    register: Callable[..., Any], database: Database
) -> None:
    ada: Actor = await register("ada")
    company = await _company(ada)
    for pair in (("dismiss", "dismiss"), ("dismiss", "resolve")):
        signal = await _signal(ada, company)
        results = await asyncio.gather(*(_act(ada, signal["id"], action) for action in pair))
        assert sorted(r.status_code for r in results) == [200, 409], pair
        events = await _events(database, signal["id"])
        assert [e.event_type for e in events][:1] == ["created"] and len(events) == 2


# --- database guarantees under the real runtime role ------------------------------------------


async def test_runtime_role_can_only_update_lifecycle_columns(
    register: Callable[..., Any], app_database: Database
) -> None:
    ada: Actor = await register("ada")
    assert ada.organization_id
    org = uuid.UUID(ada.organization_id)
    signal = await _signal(ada, await _company(ada))
    sid = uuid.UUID(signal["id"])

    for column, value in (
        ("severity", "'low'"),
        ("confidence", "'high'"),
        ("reason", "'rewritten'"),
        ("signal_type", "'other'"),
        ("source", "'derived'"),
        ("evidence_url", "NULL"),
        ("observed_at", "now()"),
        ("company_id", "company_id"),
        ("created_by_user_id", "NULL"),
        ("dedup_key", "NULL"),
    ):
        async with app_database.session_factory() as session:
            await set_current_organization(session, org)
            with pytest.raises(DBAPIError, match="permission denied"):
                await session.execute(
                    text(f"UPDATE buying_signals SET {column} = {value} WHERE id = :id"),
                    {"id": sid},
                )
    for statement in ("DELETE FROM buying_signals", "TRUNCATE buying_signals"):
        async with app_database.session_factory() as session:
            await set_current_organization(session, org)
            with pytest.raises(DBAPIError, match="permission denied"):
                await session.execute(text(statement))
    # Sprint 4D-3 grants UPDATE (evidence, last_observed_at) to refresh DERIVED
    # signals; a manual signal still cannot get either (database CHECKs).
    for column, value, constraint in (
        ("evidence", "'{\"x\": 1}'::jsonb", "manual_has_no_derived_data"),
        ("last_observed_at", "now()", "manual_has_no_last_observed"),
    ):
        async with app_database.session_factory() as session:
            await set_current_organization(session, org)
            with pytest.raises(DBAPIError, match=constraint):
                await session.execute(
                    text(f"UPDATE buying_signals SET {column} = {value} WHERE id = :id"),
                    {"id": sid},
                )

    # The ORM's own UPDATE (changed columns + updated_at via onupdate) works...
    async with app_database.session_factory() as session:
        await set_current_organization(session, org)
        row = await session.get(BuyingSignal, sid)
        assert row is not None
        before = row.updated_at
        row.status_reason = "note"
        await session.commit()
        await session.refresh(row)
        assert row.updated_at > before
    # ...but an ORM change of an immutable fact is refused by the database.
    async with app_database.session_factory() as session:
        await set_current_organization(session, org)
        row = await session.get(BuyingSignal, sid)
        assert row is not None
        row.severity = "low"
        with pytest.raises(DBAPIError, match="permission denied"):
            await session.flush()


async def test_manual_and_derived_rows_are_checked_by_the_database(
    register: Callable[..., Any], database: Database
) -> None:
    ada: Actor = await register("ada")
    assert ada.organization_id
    company = await _company(ada)
    insert = (
        "INSERT INTO buying_signals (organization_id, company_id, source, signal_type, "
        "model_version, severity, confidence, reason, evidence, dedup_key, created_by_user_id, "
        "observed_at) VALUES (:org, :company, :source, :type, :model, 'low', 'low', 'r', "
        "CAST(:evidence AS jsonb), :dedup, :creator, now())"
    )
    base = {
        "org": ada.organization_id,
        "company": company,
        "source": "manual",
        "type": "other",
        "model": None,
        "evidence": "{}",
        "dedup": None,
        "creator": None,
    }
    for bad, constraint in (
        ({"model": "signals-v1"}, "manual_has_no_derived_data"),
        ({"dedup": "k"}, "manual_has_no_derived_data"),
        ({"evidence": '{"x": 1}'}, "manual_has_no_derived_data"),
        ({"evidence": "[]"}, "evidence_is_object"),
        ({"source": "derived", "type": "new_opportunity"}, "derived_has_model"),
        (
            {"source": "derived", "type": "new_opportunity", "model": "v1", "creator": ada.user_id},
            "derived_has_model",
        ),
        # Sprint 4D-3: the type must match the source.
        ({"type": "inbound_interest"}, "signal_type_matches_source"),
        ({"source": "derived", "model": "v1", "dedup": "k"}, "signal_type_matches_source"),
    ):
        with pytest.raises(DBAPIError, match=constraint):
            await _owner_sql(database, insert, **{**base, **bad})
    await _owner_sql(database, insert, **base)  # a valid manual row
    await _owner_sql(
        database,
        insert,
        **{**base, "source": "derived", "type": "new_opportunity", "model": "v1", "dedup": "k"},
    )


# --- opportunity deletion: one transaction ------------------------------------------------------


async def _opportunity_with_signal(ada: Actor) -> tuple[str, str, str]:
    company = await _company(ada)
    opp = await ada.post("/api/v1/opportunities", json={"name": "Renewal", "company_id": company})
    signal = await _signal(ada, company, opportunity_id=opp.json()["id"])
    return company, opp.json()["id"], signal["id"]


async def test_deleting_an_opportunity_unlinks_its_signals_atomically(
    register: Callable[..., Any], database: Database
) -> None:
    ada: Actor = await register("ada")
    assert ada.organization_id
    _, opp, sid = await _opportunity_with_signal(ada)
    assert (await ada.delete(f"/api/v1/opportunities/{opp}")).status_code == 204
    signal = (await ada.get(f"{SIGNALS}/{sid}")).json()
    assert signal["opportunity_id"] is None and signal["status"] == "active"
    event = (await _events(database, sid))[-1]
    assert event.event_type == "opportunity_unlinked" and str(event.actor_user_id) == ada.user_id
    assert event.details == {"opportunity_id": opp}
    (deleted,) = await _audit(database, ada.organization_id, "opportunity.deleted")
    # The manual signal AND (Sprint 4D-3) the derived new_opportunity signal.
    assert deleted.event_metadata["signals_unlinked"] == 2


async def test_a_failure_during_opportunity_deletion_rolls_everything_back(
    register: Callable[..., Any], database: Database, monkeypatch: pytest.MonkeyPatch
) -> None:
    ada: Actor = await register("ada")
    assert ada.organization_id
    _, opp, sid = await _opportunity_with_signal(ada)
    real = opportunities_service.unlink_signals

    async def unlink_then_fail(*args: Any, **kwargs: Any) -> int:
        await real(*args, **kwargs)  # signals unlinked + events flushed...
        raise RuntimeError("injected failure")  # ...then the deletion fails

    monkeypatch.setattr(opportunities_service, "unlink_signals", unlink_then_fail)
    failed = await ada.delete(f"/api/v1/opportunities/{opp}")
    assert failed.status_code == 500  # the generic error handler; details never leak
    assert "injected" not in failed.text
    monkeypatch.undo()

    assert (await ada.get(f"/api/v1/opportunities/{opp}")).status_code == 200
    assert (await ada.get(f"{SIGNALS}/{sid}")).json()["opportunity_id"] == opp
    assert [e.event_type for e in await _events(database, sid)] == ["created"]
    assert await _audit(database, ada.organization_id, "opportunity.deleted") == []


async def test_concurrent_opportunity_deletion_and_reactivation(
    register: Callable[..., Any], database: Database
) -> None:
    ada: Actor = await register("ada")
    _, opp, sid = await _opportunity_with_signal(ada)
    assert (await _act(ada, sid, "dismiss")).status_code == 200
    deleted, reactivated = await asyncio.gather(
        ada.delete(f"/api/v1/opportunities/{opp}"), _act(ada, sid, "reactivate")
    )
    assert (deleted.status_code, reactivated.status_code) == (204, 200)
    final = (await ada.get(f"{SIGNALS}/{sid}")).json()
    assert final["opportunity_id"] is None and final["status"] == "active"
    kinds = [e.event_type for e in await _events(database, sid)]
    assert kinds.count("opportunity_unlinked") == 1 and kinds.count("reactivated") == 1


# --- retention, tenancy ------------------------------------------------------------------------


async def test_deleting_a_company_deletes_its_signals_and_history(
    register: Callable[..., Any], database: Database
) -> None:
    ada: Actor = await register("ada")
    company, opp, sid = await _opportunity_with_signal(ada)
    activity = await ada.post(
        "/api/v1/activities",
        json={
            "activity_type": "note",
            "title": "n",
            "occurred_at": datetime.now(UTC).isoformat(),
            "company_id": company,
        },
    )
    assert (await ada.delete(f"/api/v1/companies/{company}")).status_code == 204
    assert (await ada.get(f"{SIGNALS}/{sid}")).status_code == 404
    assert await _events(database, sid) == []  # deliberate retention policy
    kept = (await ada.get(f"/api/v1/activities/{activity.json()['id']}")).json()
    assert kept["company_id"] is None  # activities are kept
    assert (await ada.get(f"/api/v1/opportunities/{opp}")).status_code == 200


async def test_other_organizations_see_nothing(register: Callable[..., Any]) -> None:
    ada: Actor = await register("ada")
    bob: Actor = await register("bob")
    company = await _company(ada)
    sid = (await _signal(ada, company))["id"]
    for method, url in (
        ("get", f"{SIGNALS}/{sid}"),
        ("get", f"{SIGNALS}/{sid}/events"),
        ("get", f"/api/v1/companies/{company}/signals"),
        ("post", f"{SIGNALS}/{sid}/dismiss"),
        ("post", f"{SIGNALS}/{sid}/resolve"),
        ("post", f"{SIGNALS}/{sid}/reactivate"),
    ):
        response = await getattr(bob, method)(url)
        assert response.status_code == 404, url
    assert (await bob.get(SIGNALS, params={"status": "all"})).json()["total"] == 0
    assert (await bob.get(SIGNALS, params={"company_id": company})).json()["total"] == 0
    for url in (SIGNALS, f"{SIGNALS}/{sid}", f"/api/v1/companies/{company}/signals"):
        assert (await ada.client.get(url)).status_code == 401, url


async def test_signal_type_filter_accepts_manual_types_and_rule_names(
    register: Callable[..., Any], database: Database
) -> None:
    ada: Actor = await register("ada")
    assert ada.organization_id
    company = await _company(ada)
    manual = await _signal(ada, company)  # budget_confirmed
    derived = await _derived(database, ada.organization_id, company)  # meeting_momentum

    async def ids(**params: Any) -> set[str]:
        response = await ada.get(SIGNALS, params={"status": "all", **params})
        assert response.status_code == 200, response.text
        return {item["id"] for item in response.json()["items"]}

    assert await ids(signal_type="budget_confirmed") == {manual["id"]}
    assert await ids(signal_type="meeting_momentum") == {derived}
    assert await ids(signal_type="opportunity_value_increased") == set()
    for bad in ("bogus", "meeting_momentum OR 1=1", "Budget_Confirmed", ""):
        response = await ada.get(SIGNALS, params={"signal_type": bad})
        assert response.status_code == 422, bad
