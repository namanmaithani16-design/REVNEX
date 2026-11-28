"""Builds the per-process integration runtime (API and worker share this)."""

import httpx
from redis.asyncio import Redis

from app.core.config import Settings
from app.modules.integrations.crypto import build_cipher
from app.modules.integrations.jobs import IntegrationRuntime
from app.modules.integrations.providers.registry import build_http_client, build_registry
from app.modules.integrations.queue import WorkQueue


def build_runtime(
    settings: Settings, redis: Redis | None, http: httpx.AsyncClient | None = None
) -> tuple[IntegrationRuntime, httpx.AsyncClient]:
    client = http or build_http_client(settings)
    keys = settings.integration_encryption_keys
    runtime = IntegrationRuntime(
        settings=settings,
        registry=build_registry(settings, client),
        cipher=build_cipher(
            keys.get_secret_value() if keys else None, settings.integration_encryption_active_key
        ),
        queue=WorkQueue(redis) if redis is not None else None,
    )
    return runtime, client
