"""Integration tests against real PostgreSQL and Redis servers.

Skipped unless the URLs point at disposable instances, e.g. with Docker running:

    $env:REVNEX_TEST_DATABASE_URL = "postgresql+asyncpg://revnex:<owner-password>@127.0.0.1:5433/revnex_test"
    $env:REVNEX_TEST_APP_DATABASE_URL = "postgresql+asyncpg://revnex_app:<app-password>@127.0.0.1:5433/revnex_test"
    $env:REVNEX_TEST_REDIS_URL = "redis://127.0.0.1:6379/15"
    pytest -m integration
"""

import os
from collections.abc import Callable

import pytest
from httpx import AsyncClient

from app.cache.redis import RedisClient
from app.db.session import Database
from app.main import create_app
from tests.conftest import FakeDatabase, make_settings

pytestmark = pytest.mark.integration


def _required_env(name: str) -> str:
    # These names are not Settings fields, so the autouse fixture leaves them alone.
    value = os.environ.get(name)
    if not value:
        pytest.skip(f"{name} is not set")
    return value


@pytest.fixture
def database_url() -> str:
    """The API's runtime login (restricted role)."""
    return _required_env("REVNEX_TEST_APP_DATABASE_URL")


@pytest.fixture
def owner_database_url() -> str:
    """The database owner (a superuser in local Docker and CI)."""
    return _required_env("REVNEX_TEST_DATABASE_URL")


@pytest.fixture
def redis_url() -> str:
    return _required_env("REVNEX_TEST_REDIS_URL")


async def test_readiness_ok_against_real_postgres(
    database_url: str, client_factory: Callable[..., AsyncClient]
) -> None:
    settings = make_settings(database_url=database_url)
    database = Database.from_settings(settings)
    app = create_app(settings=settings, database=database)
    try:
        async with client_factory(app) as client:
            response = await client.get("/api/v1/health/ready")
    finally:
        await database.dispose()

    assert response.status_code == 200
    assert response.json()["status"] == "ready"
    assert response.json()["checks"] == {"database": "ok"}


async def test_readiness_refuses_a_privileged_database_role(
    owner_database_url: str, client_factory: Callable[..., AsyncClient]
) -> None:
    """Configuring the API with the owner/superuser login must not "just work"."""
    settings = make_settings(database_url=owner_database_url)
    database = Database.from_settings(settings)
    app = create_app(settings=settings, database=database)
    try:
        async with client_factory(app) as client:
            response = await client.get("/api/v1/health/ready")
    finally:
        await database.dispose()

    assert response.status_code == 503
    assert response.json()["checks"]["database"] == "unavailable"


async def test_application_can_read_and_write_real_redis(redis_url: str) -> None:
    redis = RedisClient.from_settings(make_settings(redis_url=redis_url))
    assert redis is not None
    try:
        await redis.ping()
        await redis.client.set("revnex:test:roundtrip", "ok", ex=30)
        assert await redis.client.get("revnex:test:roundtrip") == "ok"
        await redis.client.delete("revnex:test:roundtrip")
    finally:
        await redis.close()


async def test_readiness_ok_against_real_redis(
    redis_url: str, client_factory: Callable[..., AsyncClient]
) -> None:
    settings = make_settings(redis_url=redis_url)
    redis = RedisClient.from_settings(settings)
    assert redis is not None
    app = create_app(settings=settings, database=FakeDatabase(healthy=True), redis=redis)
    try:
        async with client_factory(app) as client:
            response = await client.get("/api/v1/health/ready")
    finally:
        await redis.close()

    assert response.status_code == 200
    assert response.json()["checks"] == {"database": "ok", "redis": "ok"}
