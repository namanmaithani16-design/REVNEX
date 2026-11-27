"""Root, liveness and readiness endpoints."""

from collections.abc import Callable
from datetime import datetime

from httpx import AsyncClient

from app.cache.redis import RedisClient
from app.db.session import Database
from app.main import create_app
from tests.conftest import (
    UNUSED_DATABASE_URL,
    UNUSED_REDIS_URL,
    FakeDatabase,
    FakeRedis,
    make_settings,
)


async def test_root_returns_service_information(client: AsyncClient) -> None:
    response = await client.get("/")

    assert response.status_code == 200
    body = response.json()
    assert body["name"] == "REVNEX"
    assert body["description"] == "AI-Powered GTM Revenue Intelligence Platform"
    assert body["version"] == "0.1.0"
    assert body["environment"] == "test"
    assert body["docs_url"] == "/docs"
    assert body["health_url"] == "/api/v1/health"


async def test_health_reports_ok_without_touching_database(
    client_factory: Callable[..., AsyncClient],
) -> None:
    database = FakeDatabase(healthy=False)  # liveness must not depend on the DB
    app = create_app(settings=make_settings(), database=database)

    async with client_factory(app) as client:
        response = await client.get("/api/v1/health")

    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "ok"
    assert body["service"] == "REVNEX"
    datetime.fromisoformat(body["timestamp"])
    assert database.ping_calls == 0


async def test_readiness_ok_when_database_available(
    client_factory: Callable[..., AsyncClient],
) -> None:
    database = FakeDatabase(healthy=True)
    app = create_app(settings=make_settings(), database=database)

    async with client_factory(app) as client:
        response = await client.get("/api/v1/health/ready")

    assert response.status_code == 200
    assert response.json()["status"] == "ready"
    assert response.json()["checks"] == {"database": "ok"}
    assert database.ping_calls == 1


async def test_readiness_503_when_database_unavailable(
    client_factory: Callable[..., AsyncClient],
) -> None:
    app = create_app(settings=make_settings(), database=FakeDatabase(healthy=False))

    async with client_factory(app) as client:
        response = await client.get("/api/v1/health/ready")

    assert response.status_code == 503
    assert response.json()["status"] == "not_ready"
    assert response.json()["checks"] == {"database": "unavailable"}


async def test_readiness_503_when_database_hangs_past_timeout(
    client_factory: Callable[..., AsyncClient],
) -> None:
    app = create_app(
        settings=make_settings(readiness_timeout_seconds=0.1),
        database=FakeDatabase(healthy=True, delay_seconds=5),
    )

    async with client_factory(app) as client:
        response = await client.get("/api/v1/health/ready")

    assert response.status_code == 503
    assert response.json()["checks"] == {"database": "unavailable"}


async def test_readiness_with_real_engine_and_unreachable_database_does_not_leak_details(
    client_factory: Callable[..., AsyncClient],
) -> None:
    """Exercise the real SQLAlchemy/asyncpg path against a closed port."""
    settings = make_settings()
    database = Database.from_settings(settings)
    app = create_app(settings=settings, database=database)

    try:
        async with client_factory(app) as client:
            response = await client.get("/api/v1/health/ready")
    finally:
        await database.dispose()

    assert response.status_code == 503
    text = response.text
    assert response.json()["checks"] == {"database": "unavailable"}
    for secret_fragment in ("test-password", "127.0.0.1", "revnex_test", UNUSED_DATABASE_URL):
        assert secret_fragment not in text


async def test_readiness_without_redis_configured_checks_database_only(
    client: AsyncClient,
) -> None:
    response = await client.get("/api/v1/health/ready")

    assert response.status_code == 200
    assert response.json()["checks"] == {"database": "ok"}


async def test_readiness_ok_when_database_and_redis_available(
    client_factory: Callable[..., AsyncClient],
) -> None:
    redis = FakeRedis(healthy=True)
    app = create_app(
        settings=make_settings(redis_url=UNUSED_REDIS_URL),
        database=FakeDatabase(healthy=True),
        redis=redis,
    )

    async with client_factory(app) as client:
        response = await client.get("/api/v1/health/ready")

    assert response.status_code == 200
    assert response.json()["checks"] == {"database": "ok", "redis": "ok"}
    assert redis.ping_calls == 1


async def test_readiness_503_when_redis_unavailable(
    client_factory: Callable[..., AsyncClient],
) -> None:
    app = create_app(
        settings=make_settings(redis_url=UNUSED_REDIS_URL),
        database=FakeDatabase(healthy=True),
        redis=FakeRedis(healthy=False),
    )

    async with client_factory(app) as client:
        response = await client.get("/api/v1/health/ready")

    assert response.status_code == 503
    assert response.json()["status"] == "not_ready"
    assert response.json()["checks"] == {"database": "ok", "redis": "unavailable"}
    assert "6379" not in response.text


async def test_readiness_with_real_redis_client_and_unreachable_server_does_not_leak(
    client_factory: Callable[..., AsyncClient],
) -> None:
    """Exercise the real redis-py client against a closed port."""
    settings = make_settings(redis_url=UNUSED_REDIS_URL)
    redis = RedisClient.from_settings(settings)
    assert redis is not None
    app = create_app(settings=settings, database=FakeDatabase(healthy=True), redis=redis)

    try:
        async with client_factory(app) as client:
            response = await client.get("/api/v1/health/ready")
    finally:
        await redis.close()

    assert response.status_code == 503
    assert response.json()["checks"]["redis"] == "unavailable"
    for secret_fragment in ("redis-test-secret", "127.0.0.1", UNUSED_REDIS_URL):
        assert secret_fragment not in response.text


async def test_lifespan_closes_database_and_redis(
    client_factory: Callable[..., AsyncClient],
) -> None:
    database = FakeDatabase(healthy=True)
    redis = FakeRedis(healthy=True)
    app = create_app(
        settings=make_settings(redis_url=UNUSED_REDIS_URL), database=database, redis=redis
    )

    async with app.router.lifespan_context(app):
        assert not database.disposed

    assert database.disposed
    assert redis.closed


async def test_openapi_documents_system_endpoints(client: AsyncClient) -> None:
    response = await client.get("/openapi.json")

    assert response.status_code == 200
    paths = response.json()["paths"]
    assert {"/", "/api/v1/health", "/api/v1/health/ready"} <= set(paths)


async def test_docs_can_be_disabled(client_factory: Callable[..., AsyncClient]) -> None:
    app = create_app(
        settings=make_settings(docs_enabled=False), database=FakeDatabase(healthy=True)
    )

    async with client_factory(app) as client:
        assert (await client.get("/docs")).status_code == 404
        assert (await client.get("/openapi.json")).status_code == 404
        assert (await client.get("/")).json()["docs_url"] is None
