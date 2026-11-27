"""Centralized error handling, request IDs and CORS."""

from collections.abc import Callable

from fastapi import FastAPI
from httpx import AsyncClient

from app.core.exceptions import NotFoundError
from app.main import create_app
from tests.conftest import FakeDatabase, make_settings


def _app_with_failing_routes() -> FastAPI:
    app = create_app(settings=make_settings(), database=FakeDatabase(healthy=True))

    @app.get("/boom")
    async def boom() -> None:
        raise RuntimeError("secret internal detail: password=hunter2")

    @app.get("/missing-thing")
    async def missing() -> None:
        raise NotFoundError("Company not found.")

    return app


async def test_unknown_route_uses_error_envelope(client: AsyncClient) -> None:
    response = await client.get("/does-not-exist")

    assert response.status_code == 404
    error = response.json()["error"]
    assert error["code"] == "not_found"
    assert error["request_id"] == response.headers["x-request-id"]


async def test_app_error_maps_to_status_and_code(
    client_factory: Callable[..., AsyncClient],
) -> None:
    async with client_factory(_app_with_failing_routes()) as client:
        response = await client.get("/missing-thing")

    assert response.status_code == 404
    assert response.json()["error"]["code"] == "not_found"
    assert response.json()["error"]["message"] == "Company not found."


async def test_unhandled_exception_returns_generic_500_without_internals(
    client_factory: Callable[..., AsyncClient],
) -> None:
    async with client_factory(_app_with_failing_routes()) as client:
        response = await client.get("/boom", headers={"Origin": "http://localhost:5173"})

    assert response.status_code == 500
    error = response.json()["error"]
    assert error["code"] == "internal_error"
    assert error["message"] == "An unexpected error occurred."
    assert "hunter2" not in response.text
    assert "Traceback" not in response.text
    assert error["request_id"] == response.headers["x-request-id"]
    # The browser must be able to read the error, so CORS headers are present.
    assert response.headers["access-control-allow-origin"] == "http://localhost:5173"


async def test_validation_error_envelope(client_factory: Callable[..., AsyncClient]) -> None:
    app = create_app(settings=make_settings(), database=FakeDatabase(healthy=True))

    @app.get("/items/{item_id}")
    async def item(item_id: int) -> dict[str, int]:
        return {"item_id": item_id}

    async with client_factory(app) as client:
        response = await client.get("/items/not-a-number")

    assert response.status_code == 422
    error = response.json()["error"]
    assert error["code"] == "validation_error"
    assert error["details"][0]["loc"] == ["path", "item_id"]


async def test_request_id_is_generated_and_echoed(client: AsyncClient) -> None:
    generated = await client.get("/api/v1/health")
    assert len(generated.headers["x-request-id"]) == 32

    supplied = await client.get("/api/v1/health", headers={"X-Request-ID": "trace-abc.123"})
    assert supplied.headers["x-request-id"] == "trace-abc.123"


async def test_unsafe_request_id_is_replaced(client: AsyncClient) -> None:
    response = await client.get("/api/v1/health", headers={"X-Request-ID": "bad id\nwith newline"})
    assert response.headers["x-request-id"] != "bad id\nwith newline"
    assert len(response.headers["x-request-id"]) == 32


async def test_cors_allows_configured_origin_only(client: AsyncClient) -> None:
    preflight = {"Access-Control-Request-Method": "GET"}

    allowed = await client.options(
        "/api/v1/health", headers={"Origin": "http://localhost:5173", **preflight}
    )
    assert allowed.status_code == 200
    assert allowed.headers["access-control-allow-origin"] == "http://localhost:5173"
    assert allowed.headers["access-control-allow-credentials"] == "true"

    denied = await client.options(
        "/api/v1/health", headers={"Origin": "https://evil.example", **preflight}
    )
    assert "access-control-allow-origin" not in denied.headers
