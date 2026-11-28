"""Provider registry: resolves connectors by their stable key.

To add a connector (e.g. "pipedrive"): implement ``IntegrationProvider`` in
``providers/pipedrive.py`` and add it to ``build_registry``. Nothing in the
OAuth service, sync engine or ingestion needs to change.
"""

import ssl
from collections.abc import Iterator
from functools import lru_cache

import certifi
import httpx
from fastapi import Request

from app.core.config import Settings
from app.core.exceptions import NotFoundError
from app.modules.integrations.providers.base import IntegrationProvider
from app.modules.integrations.providers.hubspot import HubSpotProvider
from app.modules.integrations.providers.salesforce import SalesforceProvider


class ProviderRegistry:
    def __init__(self, providers: list[IntegrationProvider]) -> None:
        self._providers = {provider.key: provider for provider in providers}

    def get(self, key: str) -> IntegrationProvider:
        provider = self._providers.get(key)
        if provider is None:
            raise NotFoundError("Unknown integration provider.", code="unknown_provider")
        return provider

    def __iter__(self) -> Iterator[IntegrationProvider]:
        return iter(self._providers.values())

    def keys(self) -> list[str]:
        return list(self._providers)


@lru_cache(maxsize=1)
def _tls_context() -> ssl.SSLContext:
    """One certificate-verifying TLS context per process (building one loads
    the whole CA bundle, which is slow)."""
    return ssl.create_default_context(cafile=certifi.where())


def build_http_client(settings: Settings) -> httpx.AsyncClient:
    """One shared client (connection pooling) for all provider calls.

    No base URL, no default auth: every request names its full URL and token.
    Redirects are NOT followed, so a provider response can never bounce a
    bearer token to another host.
    """
    return httpx.AsyncClient(
        timeout=httpx.Timeout(settings.integration_http_timeout_seconds),
        follow_redirects=False,
        verify=_tls_context(),
        headers={"User-Agent": "REVNEX-Integrations/1.0", "Accept": "application/json"},
    )


def build_registry(settings: Settings, http: httpx.AsyncClient) -> ProviderRegistry:
    return ProviderRegistry([HubSpotProvider(http, settings), SalesforceProvider(http, settings)])


def get_provider_registry(request: Request) -> ProviderRegistry:
    registry: ProviderRegistry = request.app.state.integration_providers
    return registry
