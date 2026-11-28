"""REVNEX FastAPI application factory.

Run locally with:

    uvicorn app.main:create_app --factory --reload

Using a factory (instead of a module-level ``app``) means importing this module
has no side effects: settings are read and the database pool is created only
when the server actually starts.
"""

import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app.api.v1.router import build_api_router
from app.cache.redis import RedisClient
from app.core.config import Settings, get_settings
from app.core.email import EmailSender, build_email_sender
from app.core.exceptions import register_exception_handlers
from app.core.logging import configure_logging
from app.core.middleware import REQUEST_ID_HEADER, RequestContextMiddleware
from app.core.rate_limit import InMemoryRateLimiter, RateLimiter, RedisRateLimiter
from app.db.session import Database
from app.modules.identity.router import CSRF_HEADER
from app.modules.identity.security import PasswordService, TokenService
from app.modules.integrations.jobs import IntegrationRuntime
from app.modules.integrations.runtime import build_runtime
from app.modules.organizations.dependencies import ORGANIZATION_HEADER
from app.schemas.system import RootResponse

logger = logging.getLogger(__name__)


def create_app(
    settings: Settings | None = None,
    database: Database | None = None,
    redis: RedisClient | None = None,
    rate_limiter: RateLimiter | None = None,
    email_sender: EmailSender | None = None,
    integrations: IntegrationRuntime | None = None,
) -> FastAPI:
    """Build the application. Tests pass their own dependencies.

    When ``redis`` is not given, it is built from ``REDIS_URL`` (or is ``None``
    if that setting is empty). The rate limiter uses Redis when available and
    an in-process limiter otherwise.
    """
    settings = settings or get_settings()
    configure_logging(settings)

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        logger.info(
            "Starting %s",
            settings.app_name,
            extra={"version": settings.app_version, "environment": settings.environment.value},
        )
        # No tables are created here: schema changes go through Alembic only.
        yield
        if app.state.integration_http is not None:
            await app.state.integration_http.aclose()
        await app.state.database.dispose()
        if app.state.redis is not None:
            await app.state.redis.close()
        logger.info("Shutdown complete")

    docs_url = "/docs" if settings.docs_enabled else None
    app = FastAPI(
        title=settings.app_name,
        description=settings.app_description,
        version=settings.app_version,
        debug=settings.debug,
        docs_url=docs_url,
        redoc_url="/redoc" if settings.docs_enabled else None,
        openapi_url="/openapi.json" if settings.docs_enabled else None,
        lifespan=lifespan,
    )
    # Both clients connect lazily, so creating them here opens no connections.
    app.state.settings = settings
    app.state.database = database or Database.from_settings(settings)
    app.state.redis = redis or RedisClient.from_settings(settings)
    app.state.rate_limiter = rate_limiter or (
        RedisRateLimiter(app.state.redis) if app.state.redis is not None else InMemoryRateLimiter()
    )
    app.state.email_sender = email_sender or build_email_sender(settings)
    app.state.password_service = PasswordService(settings)
    app.state.token_service = TokenService(settings)
    # Integrations: provider registry, credential cipher, Redis work queue.
    if integrations is None:
        # No Redis (or a test double without a raw client) -> no work queue:
        # sync endpoints then answer 503 instead of pretending to queue work.
        redis_client = getattr(app.state.redis, "client", None)
        integrations, app.state.integration_http = build_runtime(settings, redis_client)
    else:
        app.state.integration_http = None  # owned by the caller (tests)
    app.state.integrations = integrations
    app.dependency_overrides[get_settings] = lambda: settings

    # Middleware added last runs first (outermost). CORS wraps RequestContext,
    # so even the 500 responses produced by RequestContext carry CORS headers.
    app.add_middleware(RequestContextMiddleware)
    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.cors_origins,
        allow_credentials=True,
        allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
        allow_headers=[
            "Authorization",
            "Content-Type",
            REQUEST_ID_HEADER,
            ORGANIZATION_HEADER,
            CSRF_HEADER,
        ],
        expose_headers=[REQUEST_ID_HEADER],
    )
    register_exception_handlers(app)

    @app.get("/", response_model=RootResponse, tags=["system"], summary="Service information")
    async def root() -> RootResponse:
        return RootResponse(
            name=settings.app_name,
            description=settings.app_description,
            version=settings.app_version,
            environment=settings.environment.value,
            docs_url=docs_url,
            health_url=f"{settings.api_v1_prefix}/health",
        )

    app.include_router(build_api_router(settings), prefix=settings.api_v1_prefix)
    return app
