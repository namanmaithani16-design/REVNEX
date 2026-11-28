"""/api/v1/integrations and /api/v1/webhooks endpoints.

Every /integrations endpoint is organization-scoped (``X-Organization-ID``):
authentication, active membership and a permission are checked by
``require_permission`` (which also sets the Row-Level Security tenant), and
connections are always looked up inside that organization.

Webhooks are public endpoints. HubSpot's are authenticated by the provider's
signature and routed by the verified account id; Salesforce's (unsigned
Outbound Messages) by a per-connection secret URL plus an org-id check.
"""

import logging
import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, Query, Request, Response, status

from app.core.config import Settings, get_settings
from app.core.exceptions import AppError
from app.core.rate_limit import RateLimiter, client_ip, enforce_rate_limit, get_rate_limiter
from app.db.session import Database, DbSession, get_database
from app.modules.integrations import service
from app.modules.integrations.jobs import IntegrationRuntime
from app.modules.integrations.models import SyncObjectType
from app.modules.integrations.schemas import (
    ConnectionRead,
    ConnectionUpdate,
    ConnectRequest,
    ConnectResponse,
    ExternalObjectRead,
    IntegrationEventRead,
    OAuthCallbackRequest,
    ObjectStatusRead,
    ProviderRead,
    SyncJobRead,
    SyncRequest,
    SyncRequestResponse,
    TestConnectionResponse,
    WebhookAck,
    WebhookEndpointCreated,
)
from app.modules.integrations.webhooks import (
    SALESFORCE_ACK,
    WebhookRejectedError,
    parse_hubspot_events,
    parse_salesforce_outbound,
    route_salesforce_endpoint,
    same_salesforce_id,
    store_events,
    verify_hubspot_request,
)
from app.modules.organizations.dependencies import OrganizationContext, require_permission
from app.modules.organizations.permissions import Permission
from app.schemas.common import Page, PageParams, page_params

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/integrations", tags=["integrations"])
webhook_router = APIRouter(prefix="/webhooks", tags=["webhooks"])

MAX_WEBHOOK_BYTES = 1_000_000


def get_integration_runtime(request: Request) -> IntegrationRuntime:
    runtime: IntegrationRuntime = request.app.state.integrations
    return runtime


RuntimeDep = Annotated[IntegrationRuntime, Depends(get_integration_runtime)]
SettingsDep = Annotated[Settings, Depends(get_settings)]
LimiterDep = Annotated[RateLimiter, Depends(get_rate_limiter)]
ReadCtx = Annotated[OrganizationContext, Depends(require_permission(Permission.INTEGRATIONS_READ))]
SyncCtx = Annotated[OrganizationContext, Depends(require_permission(Permission.INTEGRATIONS_SYNC))]
ManageCtx = Annotated[
    OrganizationContext, Depends(require_permission(Permission.INTEGRATIONS_MANAGE))
]
Paging = Annotated[PageParams, Depends(page_params)]

_ERRORS: dict[int | str, dict[str, str]] = {
    404: {"description": "No such integration in this organization"},
    502: {"description": "The provider failed or refused (sanitized message)"},
    503: {"description": "Provider or credential encryption not configured"},
}


@router.get("/providers", response_model=list[ProviderRead], summary="Available connectors")
async def list_providers(ctx: ReadCtx, runtime: RuntimeDep) -> list[ProviderRead]:
    return service.list_providers(runtime)


@router.get("", response_model=list[ConnectionRead], summary="This organization's integrations")
async def list_connections(
    ctx: ReadCtx, session: DbSession, runtime: RuntimeDep
) -> list[ConnectionRead]:
    return await service.list_connections(session, ctx, runtime)


@router.post(
    "/{provider}/connect",
    response_model=ConnectResponse,
    summary="Start OAuth: returns the provider consent URL",
    responses=_ERRORS,
)
async def start_connect(
    provider: str,
    data: ConnectRequest,
    ctx: ManageCtx,
    session: DbSession,
    runtime: RuntimeDep,
    limiter: LimiterDep,
) -> ConnectResponse:
    await enforce_rate_limit(
        limiter, f"integrations:connect:{ctx.user_id}", limit=20, window_seconds=600
    )
    url, expires_at = await service.start_connect(
        session, ctx, runtime, runtime.registry.get(provider), data.connection_name
    )
    return ConnectResponse(authorization_url=url, expires_at=expires_at)


@router.post(
    "/{provider}/callback",
    response_model=ConnectionRead,
    status_code=status.HTTP_201_CREATED,
    summary="Finish OAuth with the code + state the provider sent back",
    responses={400: {"description": "invalid_oauth_state"}, **_ERRORS},
)
async def complete_connect(
    provider: str,
    data: OAuthCallbackRequest,
    ctx: ManageCtx,
    session: DbSession,
    runtime: RuntimeDep,
    limiter: LimiterDep,
) -> ConnectionRead:
    await enforce_rate_limit(
        limiter, f"integrations:callback:{ctx.user_id}", limit=20, window_seconds=600
    )
    connection = await service.complete_connect(
        session, ctx, runtime, runtime.registry.get(provider), data.code, data.state
    )
    return await service.connection_view(session, runtime, connection)


@router.get("/{connection_id}", response_model=ConnectionRead, responses=_ERRORS)
async def get_connection(
    connection_id: uuid.UUID, ctx: ReadCtx, session: DbSession, runtime: RuntimeDep
) -> ConnectionRead:
    connection = await service.require_connection(session, ctx, connection_id)
    return await service.connection_view(session, runtime, connection)


@router.patch("/{connection_id}", response_model=ConnectionRead, responses=_ERRORS)
async def update_connection(
    connection_id: uuid.UUID,
    data: ConnectionUpdate,
    ctx: ManageCtx,
    session: DbSession,
    runtime: RuntimeDep,
) -> ConnectionRead:
    connection = await service.require_connection(session, ctx, connection_id, lock=True)
    connection = await service.update_connection(session, ctx, connection, data)
    return await service.connection_view(session, runtime, connection)


@router.delete(
    "/{connection_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Disconnect: revoke at the provider, delete credentials, stop syncs",
    responses=_ERRORS,
)
async def disconnect(
    connection_id: uuid.UUID, ctx: ManageCtx, session: DbSession, runtime: RuntimeDep
) -> Response:
    connection = await service.require_connection(session, ctx, connection_id, lock=True)
    await service.disconnect(session, ctx, runtime, connection)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post(
    "/{connection_id}/webhook-endpoint",
    response_model=WebhookEndpointCreated,
    status_code=status.HTTP_201_CREATED,
    summary="Create (or rotate) the change-notification URL; the secret is shown ONCE",
    responses={409: {"description": "Provider has no per-connection endpoint"}, **_ERRORS},
)
async def create_webhook_endpoint(
    connection_id: uuid.UUID,
    response: Response,
    ctx: ManageCtx,
    session: DbSession,
    runtime: RuntimeDep,
    limiter: LimiterDep,
) -> WebhookEndpointCreated:
    await enforce_rate_limit(
        limiter, f"integrations:endpoint:{ctx.user_id}", limit=10, window_seconds=600
    )
    connection = await service.require_connection(session, ctx, connection_id, lock=True)
    created = await service.create_webhook_endpoint(session, ctx, runtime, connection)
    response.headers["Cache-Control"] = "no-store"  # the body contains a secret
    return created


@router.delete(
    "/{connection_id}/webhook-endpoint",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Disable the change-notification URL (Salesforce calls are then refused)",
    responses=_ERRORS,
)
async def disable_webhook_endpoint(
    connection_id: uuid.UUID, ctx: ManageCtx, session: DbSession
) -> Response:
    connection = await service.require_connection(session, ctx, connection_id, lock=True)
    await service.disable_webhook_endpoint(session, ctx, connection)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post(
    "/{connection_id}/test",
    response_model=TestConnectionResponse,
    summary="Check the credentials against the provider",
    responses=_ERRORS,
)
async def test_connection(
    connection_id: uuid.UUID,
    ctx: SyncCtx,
    session: DbSession,
    runtime: RuntimeDep,
    limiter: LimiterDep,
) -> TestConnectionResponse:
    await enforce_rate_limit(
        limiter, f"integrations:test:{connection_id}", limit=10, window_seconds=60
    )
    connection = await service.require_connection(session, ctx, connection_id)
    return await service.check_connection(session, runtime, connection)


@router.post(
    "/{connection_id}/sync",
    response_model=SyncRequestResponse,
    status_code=status.HTTP_202_ACCEPTED,
    summary="Queue a background sync (runs in the worker, not in this request)",
    responses=_ERRORS,
)
async def request_sync(
    connection_id: uuid.UUID,
    data: SyncRequest,
    ctx: SyncCtx,
    session: DbSession,
    runtime: RuntimeDep,
    limiter: LimiterDep,
) -> SyncRequestResponse:
    await enforce_rate_limit(
        limiter,
        f"integrations:sync:{ctx.organization_id}",
        limit=runtime.settings.integration_sync_rate_limit_per_hour,
        window_seconds=3600,
    )
    connection = await service.require_connection(session, ctx, connection_id)
    return await service.request_sync(session, ctx, runtime, connection, data)


@router.get("/{connection_id}/sync-jobs", response_model=Page[SyncJobRead], responses=_ERRORS)
async def list_sync_jobs(
    connection_id: uuid.UUID, ctx: ReadCtx, session: DbSession, paging: Paging
) -> Page[SyncJobRead]:
    connection = await service.require_connection(session, ctx, connection_id)
    rows, total = await service.list_jobs(session, connection, paging)
    return Page(
        items=[SyncJobRead.model_validate(r) for r in rows],
        total=total,
        page=paging.page,
        page_size=paging.page_size,
    )


@router.post(
    "/{connection_id}/sync-jobs/{job_id}/cancel", response_model=SyncJobRead, responses=_ERRORS
)
async def cancel_sync_job(
    connection_id: uuid.UUID, job_id: uuid.UUID, ctx: SyncCtx, session: DbSession
) -> SyncJobRead:
    connection = await service.require_connection(session, ctx, connection_id)
    return SyncJobRead.model_validate(await service.cancel_job(session, connection, job_id))


@router.get("/{connection_id}/events", response_model=Page[IntegrationEventRead], responses=_ERRORS)
async def list_events(
    connection_id: uuid.UUID, ctx: ReadCtx, session: DbSession, paging: Paging
) -> Page[IntegrationEventRead]:
    connection = await service.require_connection(session, ctx, connection_id)
    rows, total = await service.list_events(session, connection, paging)
    return Page(
        items=[IntegrationEventRead.model_validate(r) for r in rows],
        total=total,
        page=paging.page,
        page_size=paging.page_size,
    )


@router.get(
    "/{connection_id}/objects",
    response_model=list[ObjectStatusRead],
    summary="Supported object types with linked-record counts and sync cursors",
    responses=_ERRORS,
)
async def list_objects(
    connection_id: uuid.UUID, ctx: ReadCtx, session: DbSession, runtime: RuntimeDep
) -> list[ObjectStatusRead]:
    connection = await service.require_connection(session, ctx, connection_id)
    return await service.object_status(session, runtime, connection)


@router.get(
    "/{connection_id}/external-records",
    response_model=Page[ExternalObjectRead],
    summary="Staged records without a REVNEX model yet (deals / opportunities)",
    responses=_ERRORS,
)
async def list_external_records(
    connection_id: uuid.UUID,
    ctx: ReadCtx,
    session: DbSession,
    paging: Paging,
    object_type: Annotated[SyncObjectType, Query()] = SyncObjectType.DEAL,
) -> Page[ExternalObjectRead]:
    connection = await service.require_connection(session, ctx, connection_id)
    rows, total = await service.list_external_objects(session, connection, object_type, paging)
    return Page(
        items=[ExternalObjectRead.model_validate(r) for r in rows],
        total=total,
        page=paging.page,
        page_size=paging.page_size,
    )


# --- webhooks ---------------------------------------------------------------------------


def _too_large() -> AppError:
    return AppError("Webhook body too large.", code="payload_too_large").with_status(
        status.HTTP_413_CONTENT_TOO_LARGE
    )


async def _read_limited_body(request: Request, limit: int) -> bytes:
    """Read at most ``limit`` bytes: an unauthenticated caller must not be able
    to make us buffer an arbitrarily large body before the signature check."""
    declared = request.headers.get("content-length")
    if declared is not None and (not declared.isdigit() or int(declared) > limit):
        raise _too_large()
    chunks: list[bytes] = []
    size = 0
    async for chunk in request.stream():
        size += len(chunk)
        if size > limit:
            raise _too_large()
        chunks.append(chunk)
    return b"".join(chunks)


@webhook_router.post(
    "/hubspot",
    response_model=WebhookAck,
    summary="HubSpot change notifications (X-HubSpot-Signature-v3 verified)",
    responses={
        401: {"description": "Bad or stale signature"},
        503: {"description": "Not configured"},
    },
)
async def hubspot_webhook(
    request: Request,
    settings: SettingsDep,
    runtime: RuntimeDep,
    limiter: LimiterDep,
    database: Annotated[Database, Depends(get_database)],
) -> WebhookAck:
    await enforce_rate_limit(
        limiter, f"webhooks:hubspot:{client_ip(request)}", limit=600, window_seconds=60
    )
    secret = settings.hubspot_client_secret
    if secret is None or settings.hubspot_webhook_target_url is None:
        raise AppError(
            "HubSpot webhooks are not configured on this server.",
            code="webhooks_not_configured",
        ).with_status(status.HTTP_503_SERVICE_UNAVAILABLE)
    body = await _read_limited_body(request, MAX_WEBHOOK_BYTES)
    # Sign over the exact public URL HubSpot called (we may be behind a proxy).
    uri = str(settings.hubspot_webhook_target_url)
    if request.url.query:
        uri = f"{uri}?{request.url.query}"
    try:
        verify_hubspot_request(
            client_secret=secret.get_secret_value(),
            method=request.method,
            uri=uri,
            body=body,
            signature=request.headers.get("X-HubSpot-Signature-v3"),
            timestamp=request.headers.get("X-HubSpot-Request-Timestamp"),
        )
    except WebhookRejectedError as exc:
        logger.warning("Rejected HubSpot webhook", extra={"reason": str(exc)})
        raise AppError("Invalid webhook signature.", code="invalid_signature").with_status(
            status.HTTP_401_UNAUTHORIZED
        ) from None
    try:
        events = parse_hubspot_events(body)
    except ValueError:
        raise AppError("Malformed webhook body.", code="malformed_webhook") from None
    counts = await store_events(database, runtime, "hubspot", events)
    return WebhookAck(**counts)


def _invalid_endpoint() -> AppError:
    # One answer for unknown secret, disabled endpoint, inactive connection
    # and wrong Salesforce org: nothing to learn by probing.
    return AppError(
        "Unknown or disabled webhook endpoint.", code="invalid_webhook_endpoint"
    ).with_status(status.HTTP_401_UNAUTHORIZED)


@webhook_router.post(
    "/salesforce/{endpoint_secret}",
    summary="Salesforce Outbound Messages (secret endpoint URL + org check)",
    response_class=Response,
    responses={
        200: {"description": "SOAP Ack (also for duplicates)", "content": {"text/xml": {}}},
        400: {"description": "Not a valid Outbound Message"},
        401: {"description": "Unknown/disabled endpoint or wrong Salesforce org"},
    },
)
async def salesforce_webhook(
    endpoint_secret: str,
    request: Request,
    runtime: RuntimeDep,
    limiter: LimiterDep,
    database: Annotated[Database, Depends(get_database)],
) -> Response:
    await enforce_rate_limit(
        limiter, f"webhooks:salesforce:{client_ip(request)}", limit=600, window_seconds=60
    )
    body = await _read_limited_body(request, MAX_WEBHOOK_BYTES)
    # Authenticate BEFORE parsing: unknown callers never reach the XML parser.
    found = await route_salesforce_endpoint(database, endpoint_secret)
    if found is None:
        logger.warning("Rejected Salesforce outbound message", extra={"reason": "endpoint"})
        raise _invalid_endpoint()
    route, connected_org = found
    try:
        message = parse_salesforce_outbound(body)
    except ValueError as exc:
        logger.warning(
            "Rejected Salesforce outbound message",
            extra={"reason": str(exc), "connection_id": str(route.connection_id)},
        )
        raise AppError("Malformed outbound message.", code="malformed_webhook") from None
    if not same_salesforce_id(message.organization_id, connected_org):
        logger.warning(
            "Rejected Salesforce outbound message",
            extra={"reason": "organization", "connection_id": str(route.connection_id)},
        )
        raise _invalid_endpoint()
    counts = await store_events(database, runtime, "salesforce", message.events, route=route)
    logger.info(
        "Salesforce outbound message accepted",
        extra={"connection_id": str(route.connection_id), **counts},
    )
    # Duplicates are acknowledged too, so Salesforce stops re-delivering them.
    return Response(SALESFORCE_ACK, media_type="text/xml; charset=utf-8")
