"""Expired session / token cleanup (app/modules/identity/cleanup.py)."""

import uuid
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from sqlalchemy import func, select

from app.db.session import Database
from app.modules.identity.cleanup import cleanup_expired_auth_data
from app.modules.identity.models import AuthSession, PasswordResetToken, RefreshToken
from tests.integration.conftest import Actor

NOW = datetime.now(UTC)
OLD = NOW - timedelta(days=10)  # beyond the 7-day retention
RECENT = NOW - timedelta(days=1)  # within the retention
FUTURE = NOW + timedelta(days=10)
RETENTION = timedelta(days=7)


def _hash() -> str:
    return uuid.uuid4().hex + uuid.uuid4().hex  # 64 chars, unique


async def _seed(database: Database, user_id: uuid.UUID) -> dict[str, uuid.UUID]:
    """Sessions in every state, each with refresh tokens; reset tokens in every state."""
    spec: dict[str, tuple[datetime, datetime | None, int]] = {
        # name: (expires_at, revoked_at, number of refresh tokens)
        "active": (FUTURE, None, 3),
        "expired_long_ago": (OLD, None, 3),
        "revoked_long_ago": (FUTURE, OLD, 2),
        "revoked_recently": (FUTURE, RECENT, 1),
        "expired_recently": (RECENT, None, 1),
    }
    ids: dict[str, uuid.UUID] = {}
    async with database.session_factory() as session:
        for name, (expires_at, revoked_at, tokens) in spec.items():
            auth_session = AuthSession(
                user_id=user_id, expires_at=expires_at, revoked_at=revoked_at
            )
            session.add(auth_session)
            await session.flush()
            ids[name] = auth_session.id
            for index in range(tokens):
                session.add(
                    RefreshToken(
                        session_id=auth_session.id,
                        token_hash=_hash(),
                        expires_at=min(expires_at, FUTURE),
                        # All but the newest token were rotated (used): they
                        # must survive while the session lives (reuse detection).
                        used_at=OLD if index < tokens - 1 else None,
                    )
                )
        for name, expires_at, used_at in (
            ("reset_expired_long_ago", OLD, None),
            ("reset_used_long_ago", FUTURE, OLD),
            ("reset_active", FUTURE, None),
            ("reset_expired_recently", RECENT, None),
        ):
            token = PasswordResetToken(
                user_id=user_id, token_hash=_hash(), expires_at=expires_at, used_at=used_at
            )
            session.add(token)
            await session.flush()
            ids[name] = token.id
        await session.commit()
    return ids


async def _remaining(database: Database) -> tuple[set[uuid.UUID], set[uuid.UUID], int]:
    async with database.session_factory() as session:
        sessions = set(await session.scalars(select(AuthSession.id)))
        resets = set(await session.scalars(select(PasswordResetToken.id)))
        tokens = int(await session.scalar(select(func.count()).select_from(RefreshToken)) or 0)
    return sessions, resets, tokens


@pytest.fixture
async def seeded(
    register: Callable[..., Any], database: Database
) -> tuple[Actor, dict[str, uuid.UUID]]:
    ada: Actor = await register("ada")  # also creates one real, active session
    return ada, await _seed(database, uuid.UUID(ada.user_id))


async def test_cleanup_deletes_only_long_ended_sessions_and_tokens(
    seeded: tuple[Actor, dict[str, uuid.UUID]], database: Database, app_database: Database
) -> None:
    ada, ids = seeded
    sessions_before, _, tokens_before = await _remaining(database)

    # Runs as the restricted runtime role, exactly like the CLI.
    result = await cleanup_expired_auth_data(app_database, retention=RETENTION, batch_size=2)

    assert result.sessions == 2
    assert result.refresh_tokens == 5  # 3 + 2 tokens of the two long-ended sessions
    assert result.password_reset_tokens == 2
    sessions, resets, tokens = await _remaining(database)
    assert sessions == sessions_before - {ids["expired_long_ago"], ids["revoked_long_ago"]}
    assert {ids["active"], ids["revoked_recently"], ids["expired_recently"]} <= sessions
    assert tokens == tokens_before - 5
    assert resets == {ids["reset_active"], ids["reset_expired_recently"]}

    # The real session is untouched: the user is still signed in.
    assert (await ada.get("/api/v1/auth/me")).status_code == 200


async def test_cleanup_keeps_used_tokens_of_active_sessions_for_reuse_detection(
    seeded: tuple[Actor, dict[str, uuid.UUID]], database: Database, app_database: Database
) -> None:
    _ada, ids = seeded
    await cleanup_expired_auth_data(app_database, retention=RETENTION)
    async with database.session_factory() as session:
        kept = await session.scalar(
            select(func.count())
            .select_from(RefreshToken)
            .where(RefreshToken.session_id == ids["active"], RefreshToken.used_at.is_not(None))
        )
    assert kept == 2


async def test_cleanup_is_idempotent(
    seeded: tuple[Actor, dict[str, uuid.UUID]], database: Database, app_database: Database
) -> None:
    await cleanup_expired_auth_data(app_database, retention=RETENTION)
    before = await _remaining(database)
    again = await cleanup_expired_auth_data(app_database, retention=RETENTION)
    assert (again.sessions, again.refresh_tokens, again.password_reset_tokens) == (0, 0, 0)
    assert await _remaining(database) == before


async def test_cleanup_work_per_run_is_bounded(
    seeded: tuple[Actor, dict[str, uuid.UUID]], app_database: Database
) -> None:
    # 1 row per batch, at most 2 batches: a huge backlog cannot turn one run
    # into one long, lock-holding transaction.
    first = await cleanup_expired_auth_data(
        app_database, retention=RETENTION, batch_size=1, max_batches=2
    )
    assert first.refresh_tokens == 2
    assert first.sessions == 0  # their tokens are not all gone yet
    rest = await cleanup_expired_auth_data(app_database, retention=RETENTION, batch_size=1)
    assert (rest.refresh_tokens, rest.sessions, rest.password_reset_tokens) == (3, 2, 0)


async def test_cleanup_rejects_invalid_batch_settings(app_database: Database) -> None:
    with pytest.raises(ValueError, match="positive"):
        await cleanup_expired_auth_data(app_database, retention=RETENTION, batch_size=0)
