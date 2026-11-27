"""Fixtures for API tests against a REAL PostgreSQL database.

Every test here is marked ``integration`` automatically and is skipped unless
REVNEX_TEST_DATABASE_URL is set. Safety rules:

* The database name MUST end in ``_test``; otherwise the run is aborted, so
  a typo can never wipe a development or production database.
* Migrations are applied once per run with Alembic (the same migrations as
  production; never ``create_all``).
* Each test starts from empty tables (TRUNCATE).
"""

import os
from collections.abc import AsyncIterator, Callable
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urlsplit

import pytest
from alembic import command
from alembic.config import Config
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient, Response
from sqlalchemy import text

from app.core.email import DevOutboxEmailSender, EmailSender
from app.core.rate_limit import InMemoryRateLimiter
from app.db.models import metadata
from app.db.session import Database
from app.main import create_app
from tests.conftest import make_settings

BACKEND_DIR = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
CSRF = {"X-Requested-With": "revnex-web"}
DEFAULT_PASSWORD = "correct horse battery staple"


def pytest_collection_modifyitems(items: list[pytest.Item]) -> None:
    for item in items:
        if "tests/integration" in item.nodeid.replace("\\", "/"):
            item.add_marker(pytest.mark.integration)


@pytest.fixture(scope="session")
def test_database_url() -> str:
    url = os.environ.get("REVNEX_TEST_DATABASE_URL")
    if not url:
        pytest.skip("REVNEX_TEST_DATABASE_URL is not set")
    name = urlsplit(url).path.lstrip("/")
    if not name.endswith("_test"):
        pytest.exit(
            f"Refusing to run: test database name {name!r} must end with '_test' "
            "because the tests delete all rows.",
            returncode=2,
        )
    return url


@pytest.fixture(scope="session")
def migrated_database(test_database_url: str) -> str:
    # No ini file -> Alembic does not reconfigure logging for the test run.
    config = Config()
    config.set_main_option("script_location", os.path.join(BACKEND_DIR, "alembic"))
    config.attributes["database_url"] = test_database_url
    command.upgrade(config, "head")
    return test_database_url


@pytest.fixture
async def database(migrated_database: str) -> AsyncIterator[Database]:
    db = Database.from_settings(make_settings(database_url=migrated_database))
    tables = ", ".join(table.name for table in metadata.sorted_tables)
    async with db.engine.begin() as connection:
        await connection.execute(text(f"TRUNCATE {tables} RESTART IDENTITY CASCADE"))
    try:
        yield db
    finally:
        await db.dispose()


@pytest.fixture
def outbox() -> DevOutboxEmailSender:
    return DevOutboxEmailSender()


@pytest.fixture
def make_app(
    database: Database, outbox: DevOutboxEmailSender, migrated_database: str
) -> Callable[..., FastAPI]:
    def factory(email_sender: EmailSender | None = None, **settings_overrides: Any) -> FastAPI:
        settings = make_settings(database_url=migrated_database, **settings_overrides)
        return create_app(
            settings=settings,
            database=database,
            rate_limiter=InMemoryRateLimiter(),
            email_sender=email_sender or outbox,
        )

    return factory


@pytest.fixture
def app(make_app: Callable[..., FastAPI]) -> FastAPI:
    return make_app()


@dataclass
class Actor:
    """One signed-in user with their own HTTP client (and so their own cookie jar)."""

    client: AsyncClient
    email: str
    access_token: str
    user_id: str
    organization_id: str | None = None
    extra_headers: dict[str, str] = field(default_factory=dict)

    def headers(self, organization_id: str | None = None) -> dict[str, str]:
        org = organization_id or self.organization_id
        values = {"Authorization": f"Bearer {self.access_token}", **self.extra_headers}
        if org:
            values["X-Organization-ID"] = org
        return values

    async def get(self, url: str, *, org: str | None = None, **kw: Any) -> Response:
        return await self.client.get(url, headers=self.headers(org), **kw)

    async def post(self, url: str, *, org: str | None = None, **kw: Any) -> Response:
        return await self.client.post(url, headers=self.headers(org), **kw)

    async def patch(self, url: str, *, org: str | None = None, **kw: Any) -> Response:
        return await self.client.patch(url, headers=self.headers(org), **kw)

    async def delete(self, url: str, *, org: str | None = None, **kw: Any) -> Response:
        return await self.client.delete(url, headers=self.headers(org), **kw)


@pytest.fixture
async def clients(app: FastAPI) -> AsyncIterator[Callable[[], AsyncClient]]:
    opened: list[AsyncClient] = []

    def new_client() -> AsyncClient:
        client = AsyncClient(transport=ASGITransport(app=app), base_url="http://testserver")
        opened.append(client)
        return client

    try:
        yield new_client
    finally:
        for client in opened:
            await client.aclose()


@pytest.fixture
def register(clients: Callable[[], AsyncClient]) -> Callable[..., Any]:
    """``await register("ada")`` -> Actor who owns a fresh organization."""

    async def _register(
        name: str, *, organization_name: str | None = None, password: str = DEFAULT_PASSWORD
    ) -> Actor:
        client = clients()
        email = f"{name}@example.com"
        response = await client.post(
            "/api/v1/auth/register",
            json={
                "email": email,
                "password": password,
                "first_name": name.capitalize(),
                "last_name": "Tester",
                "organization_name": organization_name or f"{name.capitalize()} Corp",
            },
        )
        assert response.status_code == 201, response.text
        body = response.json()
        me = await client.get(
            "/api/v1/auth/me", headers={"Authorization": f"Bearer {body['access_token']}"}
        )
        assert me.status_code == 200, me.text
        return Actor(
            client=client,
            email=email,
            access_token=body["access_token"],
            user_id=body["user"]["id"],
            organization_id=me.json()["memberships"][0]["organization_id"],
        )

    return _register


@pytest.fixture
def add_member() -> Callable[..., Any]:
    """Invite ``member`` into ``owner``'s organization with ``role`` and accept it."""

    async def _add(owner: Actor, member: Actor, role: str) -> str:
        org = owner.organization_id
        invited = await owner.post(
            f"/api/v1/organizations/{org}/members", json={"email": member.email, "role": role}
        )
        assert invited.status_code == 201, invited.text
        accepted = await member.post(f"/api/v1/organizations/{org}/invitation/accept")
        assert accepted.status_code == 200, accepted.text
        membership_id: str = invited.json()["membership_id"]
        return membership_id

    return _add
