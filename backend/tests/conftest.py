"""Shared test fixtures.

Unit tests never touch a real database: they build the app with explicit
test settings and inject a fake ``Database``. Tests marked ``integration``
use a real PostgreSQL only when REVNEX_TEST_DATABASE_URL is set.
"""

import asyncio
import os
from collections.abc import AsyncIterator, Callable
from pathlib import Path

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from redis.exceptions import ConnectionError as RedisConnectionError
from sqlalchemy.exc import OperationalError

from app.cache.redis import RedisClient
from app.core.config import Environment, Settings
from app.db.session import Database
from app.main import create_app

# Nothing listens on port 1; these only satisfy URL validation.
UNUSED_DATABASE_URL = "postgresql+asyncpg://revnex:test-password@127.0.0.1:1/revnex_test"
UNUSED_REDIS_URL = "redis://:redis-test-secret@127.0.0.1:1/0"


@pytest.fixture(autouse=True)
def _isolate_environment(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """Keep the developer's shell variables and .env file out of unit tests."""
    for key in list(os.environ):
        if key.upper() in Settings.model_fields or key.lower() in Settings.model_fields:
            monkeypatch.delenv(key, raising=False)
    monkeypatch.chdir(tmp_path)  # no .env file in the working directory


TEST_JWT_SECRET = "test-only-jwt-secret-0123456789-abcdefghijklmnop"


def make_settings(**overrides: object) -> Settings:
    values: dict[str, object] = {
        "environment": Environment.TEST,
        "database_url": UNUSED_DATABASE_URL,
        "cors_origins": ["http://localhost:5173"],
        "log_format": "console",
        "readiness_timeout_seconds": 2.0,
        "database_connect_timeout_seconds": 1.0,
        "jwt_secret_key": TEST_JWT_SECRET,
        # The test client talks plain http://, so the cookie cannot be Secure.
        "auth_cookie_secure": False,
        # Still Argon2id, with minimal cost so the suite stays fast
        # (only allowed when ENVIRONMENT=test; see config validation).
        "password_hash_time_cost": 1,
        "password_hash_memory_kib": 1024,
        "password_hash_parallelism": 1,
        "email_backend": "dev_outbox",
        # Rate limiting has dedicated tests; other tests must not trip it.
        "auth_rate_limit_attempts": 10_000,
        "login_failure_limit": 10_000,
    }
    values.update(overrides)
    return Settings(_env_file=None, **values)  # type: ignore[call-arg]


class FakeDatabase(Database):
    """A ``Database`` whose ping result is controlled by the test."""

    def __init__(self, *, healthy: bool, delay_seconds: float = 0.0) -> None:
        self.healthy = healthy
        self.delay_seconds = delay_seconds
        self.ping_calls = 0
        self.disposed = False

    async def ping(self) -> None:
        self.ping_calls += 1
        if self.delay_seconds:
            await asyncio.sleep(self.delay_seconds)
        if not self.healthy:
            raise OperationalError("SELECT 1", {}, ConnectionRefusedError("refused"))

    async def dispose(self) -> None:
        self.disposed = True


class FakeRedis(RedisClient):
    """A ``RedisClient`` whose PING result is controlled by the test."""

    def __init__(self, *, healthy: bool) -> None:
        self.healthy = healthy
        self.ping_calls = 0
        self.closed = False

    async def ping(self) -> None:
        self.ping_calls += 1
        if not self.healthy:
            raise RedisConnectionError("Error 10061 connecting to localhost:6379.")

    async def close(self) -> None:
        self.closed = True


@pytest.fixture
def settings() -> Settings:
    return make_settings()


@pytest.fixture
def client_factory() -> Callable[..., AsyncClient]:
    def factory(app: FastAPI) -> AsyncClient:
        return AsyncClient(transport=ASGITransport(app=app), base_url="http://testserver")

    return factory


@pytest.fixture
async def client(
    settings: Settings, client_factory: Callable[..., AsyncClient]
) -> AsyncIterator[AsyncClient]:
    app = create_app(settings=settings, database=FakeDatabase(healthy=True))
    async with client_factory(app) as test_client:
        yield test_client
