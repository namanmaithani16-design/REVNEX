"""N7-01: proxy-aware auth rate limits.

In Docker, nginx (the ``frontend`` service) forwards every API request, so the
backend's TCP peer is always nginx. uvicorn replaces that peer with the
X-Forwarded-For client ONLY when the peer is listed in FORWARDED_ALLOW_IPS.
These tests read the trust value from the real compose file and run the real
login route behind uvicorn's own proxy-header handling (``uvicorn.Config``,
exactly as the container starts it), so they cover:

* the compose trust boundary (one fixed nginx address, nothing wider);
* separate IP buckets for different clients behind nginx;
* forged X-Forwarded-For values, through nginx and from direct callers;
* the unchanged per-email limit and failed-login throttle.

Only the database-backed ``AuthService`` is replaced (every sign-in fails as
"invalid credentials"); the limiter, throttle and route are the real ones.
"""

import ipaddress
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import pytest
import uvicorn
import yaml
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient

from app.core.exceptions import AuthenticationError
from app.core.rate_limit import InMemoryRateLimiter
from app.main import create_app
from app.modules.identity.router import _service
from tests.conftest import FakeDatabase, make_settings

COMPOSE_FILE = Path(__file__).resolve().parents[2] / "infrastructure" / "docker-compose.yml"
LOGIN = "/api/v1/auth/login"


def _compose() -> dict[str, Any]:
    with COMPOSE_FILE.open(encoding="utf-8") as handle:
        loaded: dict[str, Any] = yaml.safe_load(handle)
    return loaded


def _trusted_proxy() -> str:
    """The backend's FORWARDED_ALLOW_IPS value, as configured in compose."""
    value: str = _compose()["services"]["backend"]["environment"]["FORWARDED_ALLOW_IPS"]
    return value


NGINX = _trusted_proxy()
PROXY_SUBNET = ipaddress.ip_network("172.30.250.0/24")


class _AlwaysWrongPassword:
    """Stands in for AuthService: every sign-in is rejected, nothing is stored."""

    async def login(self, *_: object) -> None:
        raise AuthenticationError("Invalid email or password.", code="invalid_credentials")

    async def record_login_throttled(self) -> None:
        return None


def _app(forwarded_allow_ips: str | None, **settings: object) -> Any:
    """The real app, wrapped the way ``uvicorn app.main:create_app`` wraps it."""
    values: dict[str, object] = {"login_failure_limit": 10_000, **settings}
    app: FastAPI = create_app(
        settings=make_settings(**values),
        database=FakeDatabase(healthy=True),
        rate_limiter=InMemoryRateLimiter(),
    )
    app.dependency_overrides[_service] = _AlwaysWrongPassword
    config = uvicorn.Config(app, forwarded_allow_ips=forwarded_allow_ips, log_config=None)
    config.load()
    return config.loaded_app


ClientFactory = Callable[[str], Any]


@asynccontextmanager
async def _clients(asgi_app: Any) -> AsyncIterator[ClientFactory]:
    """``connect(peer)`` gives an HTTP client whose TCP peer address is ``peer``."""
    opened: list[AsyncClient] = []

    def connect(peer: str) -> AsyncClient:
        client = AsyncClient(
            transport=ASGITransport(app=asgi_app, client=(peer, 40000)),
            base_url="http://testserver",
        )
        opened.append(client)
        return client

    try:
        yield connect
    finally:
        for client in opened:
            await client.aclose()


async def _login(
    client: AsyncClient, email: str, forwarded_for: str | None = None
) -> tuple[int, str]:
    headers = {"X-Forwarded-For": forwarded_for} if forwarded_for is not None else {}
    response = await client.post(
        LOGIN, json={"email": email, "password": "wrong password 123"}, headers=headers
    )
    return response.status_code, response.json()["error"]["code"]


# --- the configured trust boundary ---------------------------------------------


def test_compose_trusts_exactly_the_fixed_nginx_address() -> None:
    compose = _compose()
    services = compose["services"]
    ipam = compose["networks"]["proxy"]["ipam"]["config"]
    assert len(ipam) == 1
    subnet = ipaddress.ip_network(ipam[0]["subnet"])
    gateway = ipaddress.ip_address(ipam[0]["gateway"])
    dynamic_range = ipaddress.ip_network(ipam[0]["ip_range"])
    assert subnet == PROXY_SUBNET

    # One single address: no list, no network, no wildcard.
    assert "*" not in NGINX and "," not in NGINX and "/" not in NGINX
    trusted = ipaddress.ip_address(NGINX)
    assert trusted in subnet
    assert trusted != gateway  # direct calls to the published port arrive from the gateway
    assert trusted not in dynamic_range  # Docker never gives it to another container

    # It IS nginx's address, and nginx sits only on the proxy network.
    assert services["frontend"]["networks"] == {"proxy": {"ipv4_address": NGINX}}
    assert set(services["backend"]["networks"]) == {"default", "proxy"}

    # Only the API process trusts a proxy; the others serve no HTTP.
    for name in ("worker", "migrate"):
        assert "FORWARDED_ALLOW_IPS" not in services[name]["environment"]

    # The developer workflow keeps the published backend port.
    assert any(str(port).endswith(":8000") for port in services["backend"]["ports"])


def test_uvicorn_takes_the_trust_value_from_the_environment(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # The container starts plain `uvicorn ... --factory` (no flag), so the
    # environment variable set by compose is what uvicorn uses.
    monkeypatch.setenv("FORWARDED_ALLOW_IPS", NGINX)
    config = uvicorn.Config(FastAPI(), log_config=None)
    assert config.proxy_headers is True
    assert config.forwarded_allow_ips == NGINX


# --- separate buckets per real client ----------------------------------------


async def test_clients_behind_the_proxy_get_separate_ip_buckets() -> None:
    app = _app(NGINX, auth_rate_limit_attempts=3, auth_rate_limit_window_seconds=60)
    async with _clients(app) as connect:
        nginx = connect(NGINX)
        # Distinct emails: only the IP bucket can trip.
        first = [await _login(nginx, f"a{i}@example.com", "198.51.100.1") for i in range(4)]
        other = await _login(nginx, "b0@example.com", "198.51.100.2")
    assert [code for code, _ in first] == [401, 401, 401, 429]
    assert first[-1][1] == "rate_limited"
    assert other == (401, "invalid_credentials")  # its own bucket, not the first client's


async def test_without_trusting_nginx_every_client_shares_one_bucket() -> None:
    """The N7-01 root cause, kept as a guard: uvicorn's default trust (localhost
    only) makes every client behind nginx count as nginx."""
    app = _app("127.0.0.1,::1", auth_rate_limit_attempts=3, auth_rate_limit_window_seconds=60)
    async with _clients(app) as connect:
        nginx = connect(NGINX)
        for i in range(3):
            await _login(nginx, f"a{i}@example.com", "198.51.100.1")
        other = await _login(nginx, "b0@example.com", "198.51.100.2")
    assert other == (429, "rate_limited")


# --- forged X-Forwarded-For -----------------------------------------------------


async def test_a_forged_header_sent_through_nginx_does_not_change_the_bucket() -> None:
    # nginx APPENDS the real peer ($proxy_add_x_forwarded_for), so a forged
    # value ends up on the left; uvicorn takes the rightmost untrusted entry.
    app = _app(NGINX, auth_rate_limit_attempts=3, auth_rate_limit_window_seconds=60)
    async with _clients(app) as connect:
        nginx = connect(NGINX)
        codes = [
            (await _login(nginx, f"a{i}@example.com", f"203.0.113.{i}, 198.51.100.1"))[0]
            for i in range(4)
        ]
    assert codes == [401, 401, 401, 429]


@pytest.mark.parametrize(
    "peer",
    [
        "172.30.250.1",  # proxy-network gateway: direct calls to the published port
        "172.30.250.130",  # any other container on the proxy network
        "172.18.0.6",  # a container on the default network (e.g. the worker)
        "127.0.0.1",  # a host-local caller (Windows development, no nginx)
    ],
)
async def test_a_direct_caller_cannot_choose_its_bucket(peer: str) -> None:
    app = _app(NGINX, auth_rate_limit_attempts=3, auth_rate_limit_window_seconds=60)
    async with _clients(app) as connect:
        direct = connect(peer)
        codes = [
            (await _login(direct, f"a{i}@example.com", f"198.51.100.{i + 1}"))[0] for i in range(4)
        ]
    # A new forged address on every request, yet one bucket: the header is ignored.
    assert codes == [401, 401, 401, 429]


# --- the per-account protections are unchanged ---------------------------------


async def test_the_per_email_limit_still_spans_all_clients() -> None:
    app = _app(NGINX, auth_rate_limit_attempts=3, auth_rate_limit_window_seconds=60)
    async with _clients(app) as connect:
        nginx = connect(NGINX)
        results = [
            await _login(nginx, "target@example.com", f"198.51.100.{i + 1}") for i in range(4)
        ]
    assert [code for code, _ in results] == [401, 401, 401, 429]
    assert results[-1][1] == "rate_limited"


async def test_the_failed_login_throttle_still_spans_all_clients() -> None:
    app = _app(NGINX, auth_rate_limit_attempts=10_000, login_failure_limit=2)
    async with _clients(app) as connect:
        nginx = connect(NGINX)
        results = [
            await _login(nginx, "target@example.com", f"198.51.100.{i + 1}") for i in range(3)
        ]
    assert results == [
        (401, "invalid_credentials"),
        (401, "invalid_credentials"),
        (429, "login_throttled"),
    ]
