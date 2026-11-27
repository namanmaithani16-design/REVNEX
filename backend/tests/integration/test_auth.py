"""Authentication flows against a real database."""

import re
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Any

from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select, update

from app.core.email import DevOutboxEmailSender, DisabledEmailSender
from app.db.session import Database
from app.modules.audit.models import AuditEvent
from app.modules.identity.models import AuthSession, PasswordResetToken, RefreshToken, User
from app.modules.identity.security import TokenService
from app.modules.organizations.models import Organization, OrganizationMembership
from tests.conftest import make_settings
from tests.integration.conftest import CSRF, DEFAULT_PASSWORD, Actor

REFRESH_COOKIE = "revnex_refresh"
REGISTER = {
    "email": "Ada.Lovelace@Example.com",
    "password": DEFAULT_PASSWORD,
    "first_name": "Ada",
    "last_name": "Lovelace",
    "organization_name": "Analytical Engines",
}


async def _events(database: Database, event_type: str) -> list[AuditEvent]:
    async with database.session_factory() as session:
        rows = await session.scalars(select(AuditEvent).where(AuditEvent.event_type == event_type))
        return list(rows)


# --- registration -----------------------------------------------------------


async def test_register_creates_user_organization_owner_membership_atomically(
    clients: Callable[[], AsyncClient], database: Database
) -> None:
    client = clients()
    response = await client.post("/api/v1/auth/register", json=REGISTER)

    assert response.status_code == 201
    body = response.json()
    assert body["token_type"] == "bearer"
    assert body["expires_in"] == 15 * 60
    assert body["user"]["email"] == "ada.lovelace@example.com"  # normalized
    assert "password" not in response.text and "password_hash" not in response.text
    # Refresh token: HttpOnly cookie scoped to /api/v1/auth, never in the body.
    cookie = response.headers["set-cookie"]
    assert cookie.startswith(f"{REFRESH_COOKIE}=")
    assert "HttpOnly" in cookie and "Path=/api/v1/auth" in cookie
    assert "samesite=strict" in cookie.lower()
    assert REFRESH_COOKIE not in body

    async with database.session_factory() as session:
        user = await session.scalar(select(User))
        assert user is not None
        assert user.password_hash.startswith("$argon2id$")
        assert DEFAULT_PASSWORD not in user.password_hash
        org = await session.scalar(select(Organization))
        assert org is not None and org.name == "Analytical Engines"
        assert org.slug == "analytical-engines"
        membership = await session.scalar(select(OrganizationMembership))
        assert membership is not None
        assert (membership.user_id, membership.organization_id) == (user.id, org.id)
        assert (membership.role, membership.status) == ("owner", "active")
        stored = await session.scalar(select(RefreshToken))
        assert stored is not None and len(stored.token_hash) == 64
    assert len(await _events(database, "user.registered")) == 1
    assert len(await _events(database, "organization.created")) == 1


async def test_duplicate_email_rejected_case_insensitively(
    clients: Callable[[], AsyncClient], database: Database
) -> None:
    client = clients()
    assert (await client.post("/api/v1/auth/register", json=REGISTER)).status_code == 201
    again = await client.post(
        "/api/v1/auth/register", json={**REGISTER, "email": "ADA.LOVELACE@example.com"}
    )
    assert again.status_code == 409
    assert again.json()["error"]["code"] == "email_taken"
    async with database.session_factory() as session:
        # The failed attempt created no second organization.
        assert len(list(await session.scalars(select(Organization)))) == 1


async def test_register_validates_input(clients: Callable[[], AsyncClient]) -> None:
    client = clients()
    weak = await client.post("/api/v1/auth/register", json={**REGISTER, "password": "short"})
    assert weak.status_code == 422
    assert weak.json()["error"]["code"] == "validation_error"
    assert "short" not in weak.text  # submitted values are not echoed back
    bad_email = await client.post("/api/v1/auth/register", json={**REGISTER, "email": "nope"})
    assert bad_email.status_code == 422


# --- login -------------------------------------------------------------------


async def test_login_success_updates_last_login(
    register: Callable[..., Any], clients: Callable[[], AsyncClient], database: Database
) -> None:
    await register("grace")
    client = clients()
    response = await client.post(
        "/api/v1/auth/login", json={"email": "GRACE@example.com", "password": DEFAULT_PASSWORD}
    )
    assert response.status_code == 200
    assert response.json()["user"]["last_login_at"] is not None
    assert response.headers["cache-control"] == "no-store"
    assert len(await _events(database, "auth.login_succeeded")) == 1


async def test_login_errors_are_generic(
    register: Callable[..., Any], clients: Callable[[], AsyncClient], database: Database
) -> None:
    await register("grace")
    client = clients()
    wrong_password = await client.post(
        "/api/v1/auth/login", json={"email": "grace@example.com", "password": "wrong password!"}
    )
    unknown_user = await client.post(
        "/api/v1/auth/login", json={"email": "nobody@example.com", "password": "wrong password!"}
    )
    for response in (wrong_password, unknown_user):
        assert response.status_code == 401
        assert response.json()["error"]["message"] == "Invalid email or password."
        assert response.json()["error"]["code"] == "invalid_credentials"
    failed = await _events(database, "auth.login_failed")
    assert sorted(e.event_metadata["reason"] for e in failed) == ["unknown_email", "wrong_password"]
    assert all(
        "password" not in str(e.event_metadata).replace("wrong_password", "") for e in failed
    )


async def test_disabled_account_cannot_login_or_use_tokens(
    register: Callable[..., Any], clients: Callable[[], AsyncClient], database: Database
) -> None:
    grace: Actor = await register("grace")
    async with database.session_factory() as session:
        await session.execute(update(User).values(is_active=False))
        await session.commit()

    login = await clients().post(
        "/api/v1/auth/login", json={"email": grace.email, "password": DEFAULT_PASSWORD}
    )
    assert login.status_code == 403
    assert login.json()["error"]["code"] == "account_disabled"
    # An access token issued before the account was disabled stops working at once.
    me = await grace.get("/api/v1/auth/me")
    assert me.status_code == 401
    assert me.json()["error"]["code"] == "account_disabled"


# --- access tokens -----------------------------------------------------------


async def test_me_requires_a_valid_access_token(clients: Callable[[], AsyncClient]) -> None:
    client = clients()
    missing = await client.get("/api/v1/auth/me")
    assert missing.status_code == 401
    assert missing.headers["www-authenticate"] == "Bearer"
    garbage = await client.get("/api/v1/auth/me", headers={"Authorization": "Bearer garbage"})
    assert garbage.status_code == 401
    assert garbage.json()["error"]["code"] == "invalid_token"


async def test_expired_access_token_rejected(register: Callable[..., Any]) -> None:
    ada: Actor = await register("ada")
    claims = TokenService(make_settings()).decode_access_token(ada.access_token)
    expired, _ = TokenService(make_settings()).create_access_token(
        claims.user_id, claims.session_id, now=datetime.now(UTC) - timedelta(hours=1)
    )
    response = await ada.client.get(
        "/api/v1/auth/me", headers={"Authorization": f"Bearer {expired}"}
    )
    assert response.status_code == 401
    assert response.json()["error"]["code"] == "token_expired"


async def test_me_lists_memberships_with_permissions(register: Callable[..., Any]) -> None:
    ada: Actor = await register("ada")
    body = (await ada.get("/api/v1/auth/me")).json()
    assert body["user"]["email"] == "ada@example.com"
    [membership] = body["memberships"]
    assert membership["role"] == "owner"
    assert "members:manage_owners" in membership["permissions"]
    assert "password_hash" not in str(body)


# --- refresh rotation & reuse detection ---------------------------------------


async def test_refresh_rotates_the_token(register: Callable[..., Any]) -> None:
    ada: Actor = await register("ada")
    first_cookie = ada.client.cookies[REFRESH_COOKIE]

    response = await ada.client.post("/api/v1/auth/refresh", headers=CSRF)

    assert response.status_code == 200
    new_cookie = ada.client.cookies[REFRESH_COOKIE]
    assert new_cookie != first_cookie
    new_access = response.json()["access_token"]
    assert new_access != ada.access_token
    me = await ada.client.get("/api/v1/auth/me", headers={"Authorization": f"Bearer {new_access}"})
    assert me.status_code == 200


async def test_refresh_requires_csrf_header_and_cookie(
    register: Callable[..., Any], clients: Callable[[], AsyncClient]
) -> None:
    ada: Actor = await register("ada")
    no_header = await ada.client.post("/api/v1/auth/refresh")
    assert no_header.status_code == 400
    assert no_header.json()["error"]["code"] == "csrf_check_failed"
    no_cookie = await clients().post("/api/v1/auth/refresh", headers=CSRF)
    assert no_cookie.status_code == 401
    # "Never signed in here" is distinguishable from "your session ended".
    assert no_cookie.json()["error"]["code"] == "refresh_token_missing"


async def test_invalid_refresh_token_rejected(app: FastAPI) -> None:
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://testserver") as c:
        c.cookies.set(REFRESH_COOKIE, "made-up-token-value", path="/api/v1/auth")
        response = await c.post("/api/v1/auth/refresh", headers=CSRF)
    assert response.status_code == 401
    assert response.json()["error"]["code"] == "invalid_refresh_token"
    # The useless cookie is cleared.
    assert f'{REFRESH_COOKIE}=""' in response.headers["set-cookie"]


async def test_refresh_token_reuse_revokes_the_whole_session(
    register: Callable[..., Any], app: FastAPI, database: Database
) -> None:
    ada: Actor = await register("ada")
    stolen = ada.client.cookies[REFRESH_COOKIE]

    # The legitimate user refreshes: `stolen` is now a used (rotated) token.
    rotated = await ada.client.post("/api/v1/auth/refresh", headers=CSRF)
    assert rotated.status_code == 200
    current_access = rotated.json()["access_token"]

    # An attacker replays the old token.
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://testserver") as evil:
        evil.cookies.set(REFRESH_COOKIE, stolen, path="/api/v1/auth")
        replay = await evil.post("/api/v1/auth/refresh", headers=CSRF)
    assert replay.status_code == 401

    # Reuse detection ended the session for everyone holding it, including
    # the newest refresh token and the newest access token.
    after = await ada.client.post("/api/v1/auth/refresh", headers=CSRF)
    assert after.status_code == 401
    me = await ada.client.get(
        "/api/v1/auth/me", headers={"Authorization": f"Bearer {current_access}"}
    )
    assert me.status_code == 401
    assert me.json()["error"]["code"] == "session_revoked"
    async with database.session_factory() as session:
        auth_session = await session.scalar(select(AuthSession))
        assert auth_session is not None
        assert auth_session.revoked_reason == "refresh_token_reuse"
    assert len(await _events(database, "auth.refresh_token_reuse_detected")) == 1


async def test_expired_refresh_token_rejected(
    register: Callable[..., Any], database: Database
) -> None:
    ada: Actor = await register("ada")
    async with database.session_factory() as session:
        await session.execute(
            update(RefreshToken).values(expires_at=datetime.now(UTC) - timedelta(seconds=1))
        )
        await session.commit()
    response = await ada.client.post("/api/v1/auth/refresh", headers=CSRF)
    assert response.status_code == 401


# --- logout ------------------------------------------------------------------


async def test_logout_revokes_session_and_clears_cookie(
    register: Callable[..., Any], database: Database
) -> None:
    ada: Actor = await register("ada")
    old_cookie = ada.client.cookies[REFRESH_COOKIE]

    response = await ada.client.post(
        "/api/v1/auth/logout", headers={**CSRF, "Authorization": f"Bearer {ada.access_token}"}
    )

    assert response.status_code == 204
    assert f'{REFRESH_COOKIE}=""' in response.headers["set-cookie"]
    assert (await ada.get("/api/v1/auth/me")).status_code == 401  # access token dead too
    ada.client.cookies.set(REFRESH_COOKIE, old_cookie, path="/api/v1/auth")
    assert (await ada.client.post("/api/v1/auth/refresh", headers=CSRF)).status_code == 401
    assert len(await _events(database, "auth.logout")) == 1


async def test_logout_only_ends_this_device(
    register: Callable[..., Any], clients: Callable[[], AsyncClient]
) -> None:
    ada: Actor = await register("ada")
    laptop = clients()
    login = await laptop.post(
        "/api/v1/auth/login", json={"email": ada.email, "password": DEFAULT_PASSWORD}
    )
    laptop_token = login.json()["access_token"]

    await ada.client.post(
        "/api/v1/auth/logout", headers={**CSRF, "Authorization": f"Bearer {ada.access_token}"}
    )

    still_in = await laptop.get(
        "/api/v1/auth/me", headers={"Authorization": f"Bearer {laptop_token}"}
    )
    assert still_in.status_code == 200


# --- password reset & change --------------------------------------------------


def _reset_token(outbox: DevOutboxEmailSender) -> str:
    match = re.search(r"/reset-password#token=([A-Za-z0-9_\-]+)", outbox.messages[0].body)
    assert match is not None
    return match.group(1)


async def test_password_reset_flow(
    register: Callable[..., Any],
    clients: Callable[[], AsyncClient],
    outbox: DevOutboxEmailSender,
    database: Database,
) -> None:
    ada: Actor = await register("ada")
    anon = clients()

    requested = await anon.post("/api/v1/auth/forgot-password", json={"email": ada.email})
    assert requested.status_code == 202
    assert requested.json()["delivery"] == "dev_outbox"
    assert len(outbox.messages) == 1 and outbox.messages[0].to == ada.email
    token = _reset_token(outbox)
    assert token not in requested.text  # never in the API response

    new_password = "an entirely new passphrase 7"
    reset = await anon.post(
        "/api/v1/auth/reset-password", json={"token": token, "new_password": new_password}
    )
    assert reset.status_code == 200

    # All existing sessions were signed out; the new password works, the old does not.
    assert (await ada.get("/api/v1/auth/me")).status_code == 401
    old = await anon.post(
        "/api/v1/auth/login", json={"email": ada.email, "password": DEFAULT_PASSWORD}
    )
    assert old.status_code == 401
    new = await anon.post("/api/v1/auth/login", json={"email": ada.email, "password": new_password})
    assert new.status_code == 200

    # One-time use.
    again = await anon.post(
        "/api/v1/auth/reset-password", json={"token": token, "new_password": "yet another pass 99"}
    )
    assert again.status_code == 400
    assert again.json()["error"]["code"] == "invalid_reset_token"

    async with database.session_factory() as session:
        stored = await session.scalar(select(PasswordResetToken))
        assert stored is not None and stored.token_hash != token  # only the hash is stored
    assert len(await _events(database, "auth.password_reset_completed")) == 1


async def test_forgot_password_does_not_reveal_accounts(
    clients: Callable[[], AsyncClient], outbox: DevOutboxEmailSender
) -> None:
    response = await clients().post(
        "/api/v1/auth/forgot-password", json={"email": "nobody@example.com"}
    )
    assert response.status_code == 202
    assert response.json()["message"].startswith("If an account exists")
    assert len(outbox.messages) == 0


async def test_forgot_password_is_honest_when_email_is_disabled(
    make_app: Callable[..., FastAPI], register: Callable[..., Any]
) -> None:
    app = make_app(email_backend="disabled", email_sender=DisabledEmailSender())
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://testserver") as c:
        response = await c.post("/api/v1/auth/forgot-password", json={"email": "ada@example.com"})
    assert response.status_code == 202
    assert response.json()["delivery"] == "disabled"
    assert "not configured" in response.json()["message"]


async def test_expired_reset_token_rejected(
    register: Callable[..., Any],
    clients: Callable[[], AsyncClient],
    outbox: DevOutboxEmailSender,
    database: Database,
) -> None:
    ada: Actor = await register("ada")
    anon = clients()
    await anon.post("/api/v1/auth/forgot-password", json={"email": ada.email})
    token = _reset_token(outbox)
    async with database.session_factory() as session:
        await session.execute(
            update(PasswordResetToken).values(expires_at=datetime.now(UTC) - timedelta(seconds=1))
        )
        await session.commit()
    response = await anon.post(
        "/api/v1/auth/reset-password", json={"token": token, "new_password": "brand new pass 123"}
    )
    assert response.status_code == 400


async def test_only_the_newest_reset_link_works(
    register: Callable[..., Any], clients: Callable[[], AsyncClient], outbox: DevOutboxEmailSender
) -> None:
    ada: Actor = await register("ada")
    anon = clients()
    await anon.post("/api/v1/auth/forgot-password", json={"email": ada.email})
    first = _reset_token(outbox)
    await anon.post("/api/v1/auth/forgot-password", json={"email": ada.email})
    second = _reset_token(outbox)
    assert first != second
    old = await anon.post(
        "/api/v1/auth/reset-password", json={"token": first, "new_password": "brand new pass 123"}
    )
    assert old.status_code == 400
    new = await anon.post(
        "/api/v1/auth/reset-password", json={"token": second, "new_password": "brand new pass 123"}
    )
    assert new.status_code == 200


async def test_change_password_keeps_this_device_and_signs_out_others(
    register: Callable[..., Any], clients: Callable[[], AsyncClient], database: Database
) -> None:
    ada: Actor = await register("ada")
    phone = clients()
    phone_login = await phone.post(
        "/api/v1/auth/login", json={"email": ada.email, "password": DEFAULT_PASSWORD}
    )
    phone_token = phone_login.json()["access_token"]

    wrong = await ada.post(
        "/api/v1/auth/change-password",
        json={"current_password": "not my password", "new_password": "a brand new phrase 1"},
    )
    assert wrong.status_code == 400
    assert wrong.json()["error"]["code"] == "invalid_current_password"

    changed = await ada.post(
        "/api/v1/auth/change-password",
        json={"current_password": DEFAULT_PASSWORD, "new_password": "a brand new phrase 1"},
    )
    assert changed.status_code == 200
    assert (await ada.get("/api/v1/auth/me")).status_code == 200
    signed_out = await phone.get(
        "/api/v1/auth/me", headers={"Authorization": f"Bearer {phone_token}"}
    )
    assert signed_out.status_code == 401
    assert len(await _events(database, "auth.password_changed")) == 1


# --- rate limiting -------------------------------------------------------------


async def test_login_is_rate_limited(
    make_app: Callable[..., FastAPI], register: Callable[..., Any]
) -> None:
    await register("ada")
    app = make_app(auth_rate_limit_attempts=3, auth_rate_limit_window_seconds=60)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://testserver") as c:
        codes = [
            (
                await c.post(
                    "/api/v1/auth/login", json={"email": "ada@example.com", "password": "nope nope"}
                )
            ).status_code
            for _ in range(4)
        ]
        limited = await c.post(
            "/api/v1/auth/login", json={"email": "ada@example.com", "password": DEFAULT_PASSWORD}
        )
    assert codes == [401, 401, 401, 429]
    # Even the correct password is refused while limited.
    assert limited.status_code == 429
    assert int(limited.headers["retry-after"]) > 0
    assert limited.json()["error"]["code"] == "rate_limited"
