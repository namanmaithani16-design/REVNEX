"""Sprint 2.5 authentication hardening: login throttling, device sessions, CSRF origin."""

import re
import uuid
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Any

from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select, update

from app.core.email import DevOutboxEmailSender
from app.db.session import Database
from app.modules.audit.models import AuditEvent
from app.modules.identity.models import AuthSession
from tests.integration.conftest import CSRF, DEFAULT_PASSWORD, Actor

LOGIN = "/api/v1/auth/login"


def _client(app: FastAPI) -> AsyncClient:
    return AsyncClient(transport=ASGITransport(app=app), base_url="http://testserver")


async def _event_count(database: Database, event_type: str) -> int:
    async with database.session_factory() as session:
        rows = await session.scalars(select(AuditEvent).where(AuditEvent.event_type == event_type))
        return len(list(rows))


async def _register(client: AsyncClient, name: str) -> str:
    email = f"{name}@example.com"
    response = await client.post(
        "/api/v1/auth/register",
        json={
            "email": email,
            "password": DEFAULT_PASSWORD,
            "first_name": name.capitalize(),
            "last_name": "Tester",
            "organization_name": f"{name} Org",
        },
    )
    assert response.status_code == 201, response.text
    return email


# --- Failed-login throttling ----------------------------------------------------


async def test_repeated_failures_throttle_the_account_even_with_the_right_password(
    make_app: Callable[..., FastAPI], database: Database
) -> None:
    app = make_app(login_failure_limit=3, login_failure_window_seconds=600)
    async with _client(app) as client:
        ada = await _register(client, "ada")
        bob = await _register(client, "bob")
        for _ in range(3):
            wrong = await client.post(LOGIN, json={"email": ada, "password": "not my password!"})
            assert wrong.status_code == 401

        blocked = await client.post(LOGIN, json={"email": ada, "password": DEFAULT_PASSWORD})
        assert blocked.status_code == 429
        assert blocked.json()["error"]["code"] == "login_throttled"
        assert 0 < int(blocked.headers["Retry-After"]) <= 600
        assert "access_token" not in blocked.text

        # Per account: another user is unaffected.
        other = await client.post(LOGIN, json={"email": bob, "password": DEFAULT_PASSWORD})
        assert other.status_code == 200
    assert await _event_count(database, "auth.login_throttled") == 1


async def test_throttling_does_not_reveal_whether_an_account_exists(
    make_app: Callable[..., FastAPI],
) -> None:
    app = make_app(login_failure_limit=2, login_failure_window_seconds=600)
    async with _client(app) as client:
        real = await _register(client, "ada")
        responses = {}
        for email in (real, "nobody@example.com"):
            for _ in range(2):
                await client.post(LOGIN, json={"email": email, "password": "wrong password!!"})
            responses[email] = await client.post(
                LOGIN, json={"email": email, "password": "wrong password!!"}
            )
    existing, missing = responses[real], responses["nobody@example.com"]
    assert existing.status_code == missing.status_code == 429
    for key in ("code", "message"):  # identical apart from the per-request id
        assert existing.json()["error"][key] == missing.json()["error"][key]
    gap = int(existing.headers["Retry-After"]) - int(missing.headers["Retry-After"])
    assert abs(gap) <= 2  # same window length (seconds may round differently)


async def test_a_successful_sign_in_resets_the_failure_count(
    make_app: Callable[..., FastAPI],
) -> None:
    app = make_app(login_failure_limit=3, login_failure_window_seconds=600)
    async with _client(app) as client:
        ada = await _register(client, "ada")
        for _round in range(3):  # 2 failures + 1 success, three times: never 3 in a row
            for _ in range(2):
                bad = await client.post(LOGIN, json={"email": ada, "password": "wrong password!!"})
                assert bad.status_code == 401
            ok = await client.post(LOGIN, json={"email": ada, "password": DEFAULT_PASSWORD})
            assert ok.status_code == 200


async def test_password_reset_lifts_the_throttle(
    make_app: Callable[..., FastAPI], outbox: DevOutboxEmailSender
) -> None:
    app = make_app(login_failure_limit=2, login_failure_window_seconds=600)
    async with _client(app) as client:
        ada = await _register(client, "ada")
        for _ in range(2):
            await client.post(LOGIN, json={"email": ada, "password": "wrong password!!"})
        assert (
            await client.post(LOGIN, json={"email": ada, "password": DEFAULT_PASSWORD})
        ).status_code == 429

        await client.post("/api/v1/auth/forgot-password", json={"email": ada})
        match = re.search(r"#token=([A-Za-z0-9_\-]+)", outbox.messages[-1].body)
        assert match is not None
        new_password = "a brand new passphrase 42"
        reset = await client.post(
            "/api/v1/auth/reset-password",
            json={"token": match.group(1), "new_password": new_password},
        )
        assert reset.status_code == 200
        ok = await client.post(LOGIN, json={"email": ada, "password": new_password})
        assert ok.status_code == 200


# --- Device sessions ---------------------------------------------------------------


async def test_users_can_list_and_revoke_their_own_sessions(
    register: Callable[..., Any], clients: Callable[[], AsyncClient], database: Database
) -> None:
    ada: Actor = await register("ada")  # session 1 (this "laptop")
    phone = clients()
    login = await phone.post(LOGIN, json={"email": ada.email, "password": DEFAULT_PASSWORD})
    assert login.status_code == 200
    phone_auth = {"Authorization": f"Bearer {login.json()['access_token']}"}

    listed = await ada.get("/api/v1/auth/sessions")
    assert listed.status_code == 200
    sessions = listed.json()
    assert len(sessions) == 2
    assert sum(s["current"] for s in sessions) == 1
    assert all("token" not in key for s in sessions for key in s)
    phone_session = next(s["id"] for s in sessions if not s["current"])

    revoked = await ada.delete(f"/api/v1/auth/sessions/{phone_session}")
    assert revoked.status_code == 204
    # The phone's access token AND its refresh cookie stop working at once.
    assert (await phone.get("/api/v1/auth/me", headers=phone_auth)).status_code == 401
    assert (await phone.post("/api/v1/auth/refresh", headers=CSRF)).status_code == 401
    # The laptop is still signed in.
    assert (await ada.get("/api/v1/auth/me")).status_code == 200
    # Revoking twice: not found (it is no longer active).
    assert (await ada.delete(f"/api/v1/auth/sessions/{phone_session}")).status_code == 404
    assert await _event_count(database, "auth.session_revoked") == 1


async def test_users_cannot_see_or_revoke_someone_elses_sessions(
    register: Callable[..., Any],
) -> None:
    ada: Actor = await register("ada")
    bob: Actor = await register("bob")
    ada_sessions = (await ada.get("/api/v1/auth/sessions")).json()
    bob_sessions = (await bob.get("/api/v1/auth/sessions")).json()
    assert {s["id"] for s in ada_sessions}.isdisjoint({s["id"] for s in bob_sessions})

    attempt = await bob.delete(f"/api/v1/auth/sessions/{ada_sessions[0]['id']}")
    assert attempt.status_code == 404
    assert (await ada.get("/api/v1/auth/me")).status_code == 200


async def test_sign_out_all_other_devices(
    register: Callable[..., Any], clients: Callable[[], AsyncClient]
) -> None:
    ada: Actor = await register("ada")
    devices: list[tuple[AsyncClient, dict[str, str]]] = []
    for _ in range(2):
        device = clients()
        response = await device.post(LOGIN, json={"email": ada.email, "password": DEFAULT_PASSWORD})
        devices.append((device, {"Authorization": f"Bearer {response.json()['access_token']}"}))

    result = await ada.post("/api/v1/auth/sessions/revoke-others")
    assert result.status_code == 200
    assert result.json() == {"revoked": 2}
    for device, auth in devices:
        assert (await device.get("/api/v1/auth/me", headers=auth)).status_code == 401
    assert (await ada.get("/api/v1/auth/me")).status_code == 200
    assert len((await ada.get("/api/v1/auth/sessions")).json()) == 1


# --- CSRF: Origin checks on the cookie endpoints -------------------------------------


async def test_refresh_and_logout_refuse_foreign_origins(register: Callable[..., Any]) -> None:
    ada: Actor = await register("ada")
    for path in ("/api/v1/auth/refresh", "/api/v1/auth/logout"):
        evil = await ada.client.post(path, headers={**CSRF, "Origin": "https://evil.example"})
        assert evil.status_code == 403, path
        assert evil.json()["error"]["code"] == "origin_not_allowed"
        cross_site = await ada.client.post(path, headers={**CSRF, "Sec-Fetch-Site": "cross-site"})
        assert cross_site.status_code == 403, path

    # The real frontend origin still works, and the session survived the attempts.
    ok = await ada.client.post(
        "/api/v1/auth/refresh", headers={**CSRF, "Origin": "http://localhost:5173"}
    )
    assert ok.status_code == 200


# --- Expired sessions --------------------------------------------------------------


async def test_a_session_past_its_absolute_lifetime_cannot_authenticate(
    register: Callable[..., Any], database: Database
) -> None:
    """Even a still-valid access token and refresh cookie die with their session."""
    ada: Actor = await register("ada")
    async with database.session_factory() as session:
        await session.execute(
            update(AuthSession)
            .where(AuthSession.user_id == uuid.UUID(ada.user_id))
            .values(expires_at=datetime.now(UTC) - timedelta(seconds=1))
        )
        await session.commit()

    me = await ada.get("/api/v1/auth/me")
    assert me.status_code == 401
    assert me.json()["error"]["code"] == "session_revoked"
    assert (await ada.client.post("/api/v1/auth/refresh", headers=CSRF)).status_code == 401
    assert (await ada.get("/api/v1/auth/sessions")).status_code == 401
