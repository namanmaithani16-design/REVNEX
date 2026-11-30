"""Fixtures for API tests against a REAL PostgreSQL database.

Every test here is marked ``integration`` automatically and is skipped unless
REVNEX_TEST_DATABASE_URL is set. Two logins are used, exactly as in production:

* REVNEX_TEST_DATABASE_URL     - the database OWNER: runs migrations, empties
                                 tables, and lets tests inspect every tenant.
* REVNEX_TEST_APP_DATABASE_URL - the restricted runtime role ``revnex_app``:
                                 the API under test uses ONLY this, so every
                                 test also runs under Row-Level Security.
* REVNEX_TEST_WORKER_DATABASE_URL - the worker role ``revnex_worker``
                                 (Sprint 4E-3b.2b): worker-security tests.

Safety rules:

* The database name MUST end in ``_test``; otherwise the run is aborted, so
  a typo can never wipe a development or production database.
* Migrations are applied once per run with Alembic (the same migrations as
  production; never ``create_all``).
* Each test starts from empty tables (TRUNCATE).
* The runtime role's password is provisioned beforehand
  (``python -m app.db.provision``); tests never change roles or passwords.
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
from app.modules.integrations.jobs import IntegrationRuntime
from tests.conftest import make_settings

# Real servers on a developer laptop can take more than the unit tests' 1 s to
# accept a first connection; this is a timeout, not an assertion.
CONNECT_TIMEOUT = {"database_connect_timeout_seconds": 10.0}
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
    _require_test_database(url, "REVNEX_TEST_DATABASE_URL")
    return url


def _require_test_database(url: str, variable: str) -> None:
    name = urlsplit(url).path.lstrip("/")
    if not name.endswith("_test"):
        pytest.exit(
            f"Refusing to run: {variable} database name {name!r} must end with '_test' "
            "because the tests delete all rows.",
            returncode=2,
        )


@pytest.fixture(scope="session")
def test_app_database_url(test_database_url: str) -> str:
    url = os.environ.get("REVNEX_TEST_APP_DATABASE_URL")
    if not url:
        # Not a skip: running the API as the owner would silently bypass RLS.
        pytest.exit(
            "REVNEX_TEST_APP_DATABASE_URL is not set. Point it at the same test database "
            "as the restricted role revnex_app (see docs/development-guide.md).",
            returncode=2,
        )
    _require_test_database(url, "REVNEX_TEST_APP_DATABASE_URL")
    if urlsplit(url).path != urlsplit(test_database_url).path:
        pytest.exit("Both test database URLs must name the same database.", returncode=2)
    return url


@pytest.fixture(scope="session")
def test_worker_database_url(test_app_database_url: str) -> str:
    """The worker login ``revnex_worker`` (Sprint 4E-3b.2b, migration 0014)."""
    url = os.environ.get("REVNEX_TEST_WORKER_DATABASE_URL")
    if not url:
        # Not a skip: the worker-security tests must run wherever the suite runs.
        pytest.exit(
            "REVNEX_TEST_WORKER_DATABASE_URL is not set. Point it at the same test database "
            "as the worker role revnex_worker (see docs/development-guide.md).",
            returncode=2,
        )
    _require_test_database(url, "REVNEX_TEST_WORKER_DATABASE_URL")
    if urlsplit(url).path != urlsplit(test_app_database_url).path:
        pytest.exit("All test database URLs must name the same database.", returncode=2)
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
    """OWNER connection: empties the tables, and lets tests inspect all tenants."""
    db = Database.from_settings(
        make_settings(database_url=migrated_database, **CONNECT_TIMEOUT), allow_privileged_role=True
    )
    tables = ", ".join(table.name for table in metadata.sorted_tables)
    async with db.engine.begin() as connection:
        await connection.execute(text(f"TRUNCATE {tables} RESTART IDENTITY CASCADE"))
    try:
        yield db
    finally:
        await db.dispose()


@pytest.fixture
async def app_database(database: Database, test_app_database_url: str) -> AsyncIterator[Database]:
    """RUNTIME connection (revnex_app): what the API under test uses."""
    db = Database.from_settings(
        make_settings(database_url=test_app_database_url, **CONNECT_TIMEOUT)
    )
    try:
        yield db
    finally:
        await db.dispose()


@pytest.fixture
async def worker_database(
    database: Database, test_app_database_url: str, test_worker_database_url: str
) -> AsyncIterator[Database]:
    """WORKER connection (revnex_worker): built exactly like app/worker.py builds
    it (``worker=True``); the privilege guard applies, as in production."""
    db = Database.from_settings(
        make_settings(
            database_url=test_app_database_url,
            worker_database_url=test_worker_database_url,
            **CONNECT_TIMEOUT,
        ),
        worker=True,
    )
    try:
        yield db
    finally:
        await db.dispose()


@pytest.fixture
def outbox() -> DevOutboxEmailSender:
    return DevOutboxEmailSender()


@pytest.fixture
def make_app(
    app_database: Database, outbox: DevOutboxEmailSender, test_app_database_url: str
) -> Callable[..., FastAPI]:
    def factory(
        email_sender: EmailSender | None = None,
        integrations: IntegrationRuntime | None = None,
        **settings_overrides: Any,
    ) -> FastAPI:
        settings = make_settings(database_url=test_app_database_url, **settings_overrides)
        return create_app(
            settings=settings,
            database=app_database,
            rate_limiter=InMemoryRateLimiter(),
            email_sender=email_sender or outbox,
            integrations=integrations,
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
