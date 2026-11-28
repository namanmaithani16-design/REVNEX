"""Integration operations used by the API (all within the caller's organization).

OAuth "Connect" flow (why each step exists):

1. ``start_connect``: create a random 256-bit ``state`` and (for providers that
   support it) a PKCE ``code_verifier``. Store ONLY the state's SHA-256 hash,
   bound to the organization, the user, the provider and a 10-minute expiry;
   the verifier is stored encrypted. Return the provider's consent URL.
2. The browser visits the provider and comes back to
   ``<frontend>/integrations/oauth/callback?code=...&state=...``.
3. The REVNEX page POSTs ``code`` + ``state`` to ``complete_connect`` WITH the
   user's normal access token and organization header. The state must match
   this organization AND this user, be unused and unexpired: a stolen or
   replayed callback URL is useless to anyone else (login-CSRF protection).
   The organization id is never taken from the provider's redirect.
4. Exchange the code (+ verifier) for tokens server-side, ask the provider
   which account they belong to, encrypt and store them. The frontend never
   sees a token.
"""

import base64
import hashlib
import secrets
import uuid
from datetime import UTC, datetime, timedelta

from fastapi import status
from sqlalchemy import Exists, delete, func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import AppError, ConflictError, NotFoundError
from app.modules.audit.service import AuditEventType, record_event
from app.modules.integrations.credentials import (
    decrypt_refresh_token,
    get_access,
    get_connection,
    load_credential,
    store_tokens,
)
from app.modules.integrations.crypto import (
    CredentialCipher,
    DecryptionError,
    oauth_state_aad,
)
from app.modules.integrations.jobs import (
    IntegrationRuntime,
    create_sync_jobs,
    publish_jobs,
    record_integration_event,
)
from app.modules.integrations.models import (
    ACTIVE_SYNC_STATUSES,
    ConnectionStatus,
    ExternalObject,
    ExternalRecordMapping,
    IntegrationConnection,
    IntegrationEvent,
    IntegrationOAuthState,
    SyncCursor,
    SyncJob,
    SyncObjectType,
    SyncStatus,
    SyncTrigger,
)
from app.modules.integrations.providers.base import (
    ConnectionAccess,
    IntegrationProvider,
    ProviderError,
    ProviderErrorCode,
)
from app.modules.integrations.schemas import (
    ConnectionRead,
    ConnectionUpdate,
    ObjectStatusRead,
    ProviderObjectRead,
    ProviderRead,
    SyncJobRead,
    SyncRequest,
    SyncRequestResponse,
    TestConnectionResponse,
    WebhookEndpointCreated,
)
from app.modules.integrations.webhooks import endpoint_secret_hash
from app.modules.organizations.dependencies import OrganizationContext
from app.schemas.common import PageParams

RESOURCE = "integration_connection"


# --- errors ---------------------------------------------------------------------------


class IntegrationNotConfiguredError(AppError):
    status_code = status.HTTP_503_SERVICE_UNAVAILABLE
    code = "integration_not_configured"


class ProviderRequestError(AppError):
    """The provider refused or failed. Message is sanitized (no bodies, no tokens)."""

    status_code = status.HTTP_502_BAD_GATEWAY
    code = "provider_error"


def provider_error(exc: ProviderError) -> AppError:
    if exc.code is ProviderErrorCode.NOT_CONFIGURED:
        return IntegrationNotConfiguredError(exc.message)
    error = ProviderRequestError(
        f"The provider request failed: {exc.message}", details={"provider_error": exc.code.value}
    )
    if exc.code is ProviderErrorCode.AUTH_REVOKED:
        error.code = "provider_authorization_failed"
    elif exc.code is ProviderErrorCode.RATE_LIMITED:
        error.code = "provider_rate_limited"
    return error


def _state_hash(state: str) -> str:
    return hashlib.sha256(state.encode("utf-8")).hexdigest()


def _pkce_pair() -> tuple[str, str]:
    verifier = secrets.token_urlsafe(64)  # 86 chars from the unreserved set (RFC 7636: 43-128)
    challenge = (
        base64.urlsafe_b64encode(hashlib.sha256(verifier.encode("ascii")).digest())
        .decode("ascii")
        .rstrip("=")
    )
    return verifier, challenge


def _require_ready(runtime: IntegrationRuntime, provider: IntegrationProvider) -> CredentialCipher:
    if not provider.is_configured():
        raise IntegrationNotConfiguredError(
            f"{provider.display_name} is not configured on this server "
            "(OAuth client id/secret missing). See docs/integrations.md."
        )
    if not isinstance(runtime.cipher, CredentialCipher):
        raise IntegrationNotConfiguredError(
            "Credential encryption is not configured (INTEGRATION_ENCRYPTION_KEYS), so "
            "integration credentials cannot be stored safely."
        )
    return runtime.cipher


# --- providers ------------------------------------------------------------------------


def list_providers(runtime: IntegrationRuntime) -> list[ProviderRead]:
    encryption = isinstance(runtime.cipher, CredentialCipher)
    return [
        ProviderRead(
            key=provider.key,
            display_name=provider.display_name,
            description=provider.description,
            configured=provider.is_configured(),
            encryption_configured=encryption,
            supports_webhooks=provider.supports_webhooks,
            objects=[
                ProviderObjectRead(
                    object_type=obj.object_type,
                    external_name=obj.external_name,
                    maps_to=obj.maps_to,
                    description=obj.description,
                )
                for obj in provider.objects()
            ],
        )
        for provider in runtime.registry
    ]


# --- OAuth ----------------------------------------------------------------------------


async def start_connect(
    session: AsyncSession,
    ctx: OrganizationContext,
    runtime: IntegrationRuntime,
    provider: IntegrationProvider,
    connection_name: str | None,
) -> tuple[str, datetime]:
    cipher = _require_ready(runtime, provider)
    now = datetime.now(UTC)
    # Opportunistic clean-up of this organization's expired states.
    await session.execute(
        delete(IntegrationOAuthState).where(
            IntegrationOAuthState.organization_id == ctx.organization_id,
            IntegrationOAuthState.expires_at < now - timedelta(hours=1),
        )
    )
    state = secrets.token_urlsafe(32)
    state_hash = _state_hash(state)
    verifier, challenge = _pkce_pair() if provider.uses_pkce else (None, None)
    encrypted = cipher.encrypt(verifier, aad=oauth_state_aad(state_hash)) if verifier else None
    redirect_uri = str(runtime.settings.oauth_redirect_url)
    expires_at = now + timedelta(minutes=runtime.settings.integration_oauth_state_ttl_minutes)
    session.add(
        IntegrationOAuthState(
            organization_id=ctx.organization_id,
            user_id=ctx.user_id,
            provider=provider.key,
            state_hash=state_hash,
            encrypted_code_verifier=encrypted.ciphertext if encrypted else None,
            encryption_key_version=cipher.active_version,
            redirect_uri=redirect_uri,
            connection_name=connection_name or provider.display_name,
            expires_at=expires_at,
        )
    )
    try:
        url = provider.authorization_url(
            state=state, redirect_uri=redirect_uri, code_challenge=challenge
        )
    except ProviderError as exc:
        raise provider_error(exc) from exc
    record_event(
        session,
        AuditEventType.INTEGRATION_CONNECT_STARTED,
        actor_user_id=ctx.user_id,
        organization_id=ctx.organization_id,
        resource_type=RESOURCE,
        metadata={"provider": provider.key},
    )
    await session.commit()
    return url, expires_at


def _invalid_state() -> AppError:
    # One generic answer for every failure reason (unknown, expired, used,
    # other user, other provider): nothing to learn by probing.
    return AppError(
        "This connection attempt is invalid or has expired. "
        "Start again from the Integrations page.",
        code="invalid_oauth_state",
    )


async def complete_connect(
    session: AsyncSession,
    ctx: OrganizationContext,
    runtime: IntegrationRuntime,
    provider: IntegrationProvider,
    code: str,
    state: str,
) -> IntegrationConnection:
    cipher = _require_ready(runtime, provider)
    now = datetime.now(UTC)
    pending: IntegrationOAuthState | None = await session.scalar(
        select(IntegrationOAuthState)
        .where(
            IntegrationOAuthState.organization_id == ctx.organization_id,
            IntegrationOAuthState.state_hash == _state_hash(state),
        )
        .with_for_update()
    )
    if (
        pending is None
        or pending.provider != provider.key
        or pending.user_id != ctx.user_id
        or pending.used_at is not None
        or pending.expires_at <= now
    ):
        raise _invalid_state()
    # One-time use: burn the state before talking to the provider.
    pending.used_at = now
    await session.commit()

    verifier = None
    if pending.encrypted_code_verifier is not None:
        try:
            verifier = cipher.decrypt(
                pending.encrypted_code_verifier,
                key_version=pending.encryption_key_version,
                aad=oauth_state_aad(pending.state_hash),
            )
        except DecryptionError as exc:
            raise _invalid_state() from exc
    try:
        tokens = await provider.exchange_code(
            code=code, redirect_uri=pending.redirect_uri, code_verifier=verifier
        )
        account = await provider.fetch_account(
            ConnectionAccess(tokens.access_token, dict(tokens.metadata))
        )
    except ProviderError as exc:
        raise provider_error(exc) from exc

    connection: IntegrationConnection | None = await session.scalar(
        select(IntegrationConnection)
        .where(
            IntegrationConnection.organization_id == ctx.organization_id,
            IntegrationConnection.provider == provider.key,
            IntegrationConnection.external_account_id == account.external_account_id,
        )
        .with_for_update()
    )
    reconnected = connection is not None
    if connection is None:
        connection = IntegrationConnection(
            organization_id=ctx.organization_id,
            provider=provider.key,
            connection_name=pending.connection_name,
            external_account_id=account.external_account_id,
        )
        session.add(connection)
    connection.external_account_name = account.name
    connection.status = ConnectionStatus.CONNECTED.value
    connection.provider_metadata = {**dict(tokens.metadata), **account.metadata}
    connection.connected_by_user_id = ctx.user_id
    connection.connected_at = now
    connection.disconnected_at = None
    connection.last_error_at = None
    connection.last_error_code = None
    connection.last_error_message = None
    await session.flush()
    existing = await load_credential(session, connection, lock=True)
    store_tokens(session, cipher, connection, tokens, existing)
    record_integration_event(
        session,
        connection,
        "connection.reconnected" if reconnected else "connection.connected",
        f"{provider.display_name} account {account.name or account.external_account_id} connected",
    )
    record_event(
        session,
        AuditEventType.INTEGRATION_CONNECTED,
        actor_user_id=ctx.user_id,
        organization_id=ctx.organization_id,
        resource_type=RESOURCE,
        resource_id=connection.id,
        metadata={"provider": provider.key, "reconnected": reconnected},
    )
    await session.commit()
    return connection


# --- connections ----------------------------------------------------------------------


async def require_connection(
    session: AsyncSession, ctx: OrganizationContext, connection_id: uuid.UUID, *, lock: bool = False
) -> IntegrationConnection:
    connection = await get_connection(session, ctx.organization_id, connection_id, lock=lock)
    if connection is None:
        raise NotFoundError("Integration not found.")
    return connection


def _staged_is_mapped() -> Exists:
    """A legacy staged deal that already became an opportunity (Sprint 4A-2):
    counted once, as the opportunity, not twice."""
    return (
        select(ExternalRecordMapping.id)
        .where(
            ExternalRecordMapping.organization_id == ExternalObject.organization_id,
            ExternalRecordMapping.integration_connection_id
            == ExternalObject.integration_connection_id,
            ExternalRecordMapping.object_type == ExternalObject.object_type,
            ExternalRecordMapping.external_record_id == ExternalObject.external_record_id,
        )
        .exists()
    )


def _job_read(job: SyncJob | None) -> SyncJobRead | None:
    return SyncJobRead.model_validate(job) if job is not None else None


async def connection_view(
    session: AsyncSession, runtime: IntegrationRuntime, connection: IntegrationConnection
) -> ConnectionRead:
    org = connection.organization_id
    records = await session.scalar(
        select(func.count())
        .select_from(ExternalRecordMapping)
        .where(
            ExternalRecordMapping.organization_id == org,
            ExternalRecordMapping.integration_connection_id == connection.id,
        )
    )
    staged = await session.scalar(
        select(func.count())
        .select_from(ExternalObject)
        .where(
            ExternalObject.organization_id == org,
            ExternalObject.integration_connection_id == connection.id,
            ~_staged_is_mapped(),
        )
    )
    active = await session.scalar(
        select(func.count())
        .select_from(SyncJob)
        .where(
            SyncJob.organization_id == org,
            SyncJob.integration_connection_id == connection.id,
            SyncJob.status.in_([s.value for s in ACTIVE_SYNC_STATUSES]),
        )
    )
    latest = await session.scalar(
        select(SyncJob)
        .where(SyncJob.organization_id == org, SyncJob.integration_connection_id == connection.id)
        .order_by(SyncJob.created_at.desc(), SyncJob.id.desc())
        .limit(1)
    )
    try:
        provider_name = runtime.registry.get(connection.provider).display_name
    except NotFoundError:
        provider_name = connection.provider
    allowed = ("hub_domain", "instance_url", "scopes", "api_version")
    return ConnectionRead(
        id=connection.id,
        provider=connection.provider,
        provider_name=provider_name,
        connection_name=connection.connection_name,
        external_account_id=connection.external_account_id,
        external_account_name=connection.external_account_name,
        status=ConnectionStatus(connection.status),
        connected_by_user_id=connection.connected_by_user_id,
        connected_at=connection.connected_at,
        disconnected_at=connection.disconnected_at,
        last_synced_at=connection.last_synced_at,
        last_error_at=connection.last_error_at,
        last_error_code=connection.last_error_code,
        last_error_message=connection.last_error_message,
        sync_interval_minutes=connection.sync_interval_minutes,
        created_at=connection.created_at,
        updated_at=connection.updated_at,
        details={k: v for k, v in connection.provider_metadata.items() if k in allowed},
        records_synced=int(records or 0) + int(staged or 0),
        active_jobs=int(active or 0),
        latest_job=_job_read(latest),
        supports_webhook_endpoint=_supports_endpoint(runtime, connection),
        webhook_endpoint_configured=connection.webhook_secret_hash is not None,
        webhook_endpoint_created_at=connection.webhook_secret_created_at,
    )


def _supports_endpoint(runtime: IntegrationRuntime, connection: IntegrationConnection) -> bool:
    try:
        return runtime.registry.get(connection.provider).supports_webhook_endpoint
    except NotFoundError:
        return False


# --- inbound change-notification endpoint (Salesforce Outbound Messages) ----------------


async def create_webhook_endpoint(
    session: AsyncSession,
    ctx: OrganizationContext,
    runtime: IntegrationRuntime,
    connection: IntegrationConnection,
) -> WebhookEndpointCreated:
    """Create or rotate the secret endpoint URL. The secret is returned once;
    only its SHA-256 hash is stored. Rotating invalidates the old URL at once."""
    if not _supports_endpoint(runtime, connection):
        raise ConflictError(
            "This provider is configured with app-level webhooks, not a per-connection URL.",
            code="webhook_endpoint_not_supported",
        )
    if connection.status == ConnectionStatus.DISCONNECTED.value:
        raise ConflictError("This integration is disconnected.", code="integration_disconnected")
    base = runtime.settings.salesforce_webhook_base_url
    if base is None:
        raise IntegrationNotConfiguredError(
            "Salesforce change notifications are not configured on this server "
            "(SALESFORCE_WEBHOOK_BASE_URL). See docs/integrations.md."
        )
    secret = secrets.token_urlsafe(32)
    replaced = connection.webhook_secret_hash is not None
    now = datetime.now(UTC)
    connection.webhook_secret_hash = endpoint_secret_hash(secret)
    connection.webhook_secret_created_at = now
    record_integration_event(
        session,
        connection,
        "webhook.endpoint_rotated" if replaced else "webhook.endpoint_created",
        "Change-notification URL "
        + ("rotated: the previous URL no longer works" if replaced else "created"),
    )
    record_event(
        session,
        AuditEventType.INTEGRATION_WEBHOOK_ENDPOINT_CREATED,
        actor_user_id=ctx.user_id,
        organization_id=ctx.organization_id,
        resource_type=RESOURCE,
        resource_id=connection.id,
        metadata={"provider": connection.provider, "replaced_previous": replaced},
    )
    await session.commit()
    return WebhookEndpointCreated(
        url=f"{str(base).rstrip('/')}/{secret}", created_at=now, replaced_previous=replaced
    )


async def disable_webhook_endpoint(
    session: AsyncSession, ctx: OrganizationContext, connection: IntegrationConnection
) -> None:
    if connection.webhook_secret_hash is None:
        return  # already disabled: idempotent
    connection.webhook_secret_hash = None
    connection.webhook_secret_created_at = None
    record_integration_event(
        session, connection, "webhook.endpoint_disabled", "Change-notification URL disabled"
    )
    record_event(
        session,
        AuditEventType.INTEGRATION_WEBHOOK_ENDPOINT_DISABLED,
        actor_user_id=ctx.user_id,
        organization_id=ctx.organization_id,
        resource_type=RESOURCE,
        resource_id=connection.id,
        metadata={"provider": connection.provider},
    )
    await session.commit()


async def list_connections(
    session: AsyncSession, ctx: OrganizationContext, runtime: IntegrationRuntime
) -> list[ConnectionRead]:
    rows = await session.scalars(
        select(IntegrationConnection)
        .where(IntegrationConnection.organization_id == ctx.organization_id)
        .order_by(IntegrationConnection.created_at, IntegrationConnection.id)
    )
    return [await connection_view(session, runtime, row) for row in rows]


async def update_connection(
    session: AsyncSession,
    ctx: OrganizationContext,
    connection: IntegrationConnection,
    data: ConnectionUpdate,
) -> IntegrationConnection:
    changes = data.model_dump(exclude_unset=True)
    if "connection_name" in changes and changes["connection_name"] is None:
        changes.pop("connection_name")
    for key, value in changes.items():
        setattr(connection, key, value)
    if changes:
        record_event(
            session,
            AuditEventType.INTEGRATION_UPDATED,
            actor_user_id=ctx.user_id,
            organization_id=ctx.organization_id,
            resource_type=RESOURCE,
            resource_id=connection.id,
            metadata={"changed_fields": sorted(changes)},
        )
    await session.commit()
    return connection


async def disconnect(
    session: AsyncSession,
    ctx: OrganizationContext,
    runtime: IntegrationRuntime,
    connection: IntegrationConnection,
) -> None:
    """Revoke at the provider (best effort), delete credentials, stop syncs.

    Imported REVNEX records and the record mappings are kept, so reconnecting
    the same account later does not create duplicates.
    """
    credential = await load_credential(session, connection, lock=True)
    revoked = False
    if credential is not None:
        try:
            provider = runtime.registry.get(connection.provider)
            refresh_token = decrypt_refresh_token(runtime.cipher, connection, credential)
            if refresh_token:
                await provider.revoke(refresh_token, connection.provider_metadata)
                revoked = True
        except (ProviderError, DecryptionError, NotFoundError, RuntimeError):
            revoked = False  # still remove our copy of the credentials
        await session.delete(credential)
    now = datetime.now(UTC)
    connection.status = ConnectionStatus.DISCONNECTED.value
    connection.disconnected_at = now
    # A reconnect must not silently revive an old notification URL.
    connection.webhook_secret_hash = None
    connection.webhook_secret_created_at = None
    await session.execute(
        update(SyncJob)
        .where(
            SyncJob.organization_id == connection.organization_id,
            SyncJob.integration_connection_id == connection.id,
            SyncJob.status == SyncStatus.PENDING.value,
        )
        .values(status=SyncStatus.CANCELLED.value, completed_at=now)
    )
    await session.execute(
        update(SyncJob)
        .where(
            SyncJob.organization_id == connection.organization_id,
            SyncJob.integration_connection_id == connection.id,
            SyncJob.status == SyncStatus.RUNNING.value,
        )
        .values(cancel_requested=True)
    )
    record_integration_event(
        session,
        connection,
        "connection.disconnected",
        "Disconnected; credentials deleted"
        + (" and revoked at the provider" if revoked else " (provider revocation not confirmed)"),
        level="info" if revoked else "warning",
    )
    record_event(
        session,
        AuditEventType.INTEGRATION_DISCONNECTED,
        actor_user_id=ctx.user_id,
        organization_id=ctx.organization_id,
        resource_type=RESOURCE,
        resource_id=connection.id,
        metadata={"provider": connection.provider, "revoked_at_provider": revoked},
    )
    await session.commit()


async def check_connection(
    session: AsyncSession, runtime: IntegrationRuntime, connection: IntegrationConnection
) -> TestConnectionResponse:
    if connection.status == ConnectionStatus.DISCONNECTED.value:
        raise ConflictError("This integration is disconnected.", code="integration_disconnected")
    provider = runtime.registry.get(connection.provider)
    try:
        access = await get_access(session, runtime.cipher, provider, connection)
        try:
            account = await provider.fetch_account(access)
        except ProviderError as exc:
            if exc.code is not ProviderErrorCode.UNAUTHORIZED:
                raise
            access = await get_access(
                session,
                runtime.cipher,
                provider,
                connection,
                force_refresh=True,
                rejected_access_token=access.access_token,
            )
            account = await provider.fetch_account(access)
    except ProviderError as exc:
        connection.last_error_at = datetime.now(UTC)
        connection.last_error_code = exc.code.value
        connection.last_error_message = exc.message
        record_integration_event(
            session,
            connection,
            "connection.test_failed",
            f"Connection test failed ({exc.code})",
            level="error",
        )
        await session.commit()
        return TestConnectionResponse(
            ok=False,
            status=ConnectionStatus(connection.status),
            external_account_name=connection.external_account_name,
            message=exc.message,
        )
    if account.external_account_id != connection.external_account_id:
        raise ConflictError(
            "The credentials now belong to a different account; reconnect the integration.",
            code="integration_account_changed",
        )
    connection.external_account_name = account.name or connection.external_account_name
    if connection.status == ConnectionStatus.ERROR.value:
        connection.status = ConnectionStatus.CONNECTED.value
    record_integration_event(
        session, connection, "connection.test_succeeded", "Connection test succeeded"
    )
    await session.commit()
    return TestConnectionResponse(
        ok=True,
        status=ConnectionStatus(connection.status),
        external_account_name=connection.external_account_name,
        message=f"Connected to {provider.display_name}.",
    )


# --- syncs ----------------------------------------------------------------------------


async def request_sync(
    session: AsyncSession,
    ctx: OrganizationContext,
    runtime: IntegrationRuntime,
    connection: IntegrationConnection,
    data: SyncRequest,
) -> SyncRequestResponse:
    if connection.status in (
        ConnectionStatus.DISCONNECTED.value,
        ConnectionStatus.REAUTH_REQUIRED.value,
    ):
        raise ConflictError(
            "Reconnect this integration before syncing.", code=f"integration_{connection.status}"
        )
    if runtime.queue is None:
        raise IntegrationNotConfiguredError(
            "Background sync needs Redis (REDIS_URL) and a running worker (python -m app.worker)."
        )
    provider = runtime.registry.get(connection.provider)
    supported = provider.supported_objects
    requested = data.object_types or supported
    unsupported = [t for t in requested if t not in supported]
    if unsupported:
        raise AppError(
            f"{provider.display_name} cannot sync: {', '.join(t.value for t in unsupported)}.",
            code="unsupported_object_type",
        )
    result = await create_sync_jobs(
        session,
        connection,
        list(requested),
        sync_type=data.sync_type,
        trigger=SyncTrigger.MANUAL,
        requested_by_user_id=ctx.user_id,
        max_attempts=runtime.settings.sync_max_attempts,
    )
    if result.created:
        record_integration_event(
            session,
            connection,
            "sync.requested",
            f"{data.sync_type.value.title()} sync requested for "
            + ", ".join(job.object_type for job in result.created),
            metadata={"user_id": str(ctx.user_id)},
        )
        record_event(
            session,
            AuditEventType.INTEGRATION_SYNC_REQUESTED,
            actor_user_id=ctx.user_id,
            organization_id=ctx.organization_id,
            resource_type=RESOURCE,
            resource_id=connection.id,
            metadata={
                "sync_type": data.sync_type.value,
                "object_types": [job.object_type for job in result.created],
            },
        )
    await session.commit()
    await publish_jobs(session, runtime.queue, result.created)
    return SyncRequestResponse(
        jobs=[SyncJobRead.model_validate(job) for job in result.created],
        already_queued=result.already_active,
    )


async def list_jobs(
    session: AsyncSession, connection: IntegrationConnection, paging: PageParams
) -> tuple[list[SyncJob], int]:
    scoped = select(SyncJob).where(
        SyncJob.organization_id == connection.organization_id,
        SyncJob.integration_connection_id == connection.id,
    )
    total = await session.scalar(select(func.count()).select_from(scoped.subquery()))
    rows = await session.scalars(
        scoped.order_by(SyncJob.created_at.desc(), SyncJob.id.desc())
        .limit(paging.page_size)
        .offset(paging.offset)
    )
    return list(rows), int(total or 0)


async def cancel_job(
    session: AsyncSession, connection: IntegrationConnection, job_id: uuid.UUID
) -> SyncJob:
    job: SyncJob | None = await session.scalar(
        select(SyncJob)
        .where(
            SyncJob.organization_id == connection.organization_id,
            SyncJob.integration_connection_id == connection.id,
            SyncJob.id == job_id,
        )
        .with_for_update()
    )
    if job is None:
        raise NotFoundError("Sync job not found.")
    if job.status == SyncStatus.PENDING.value:
        job.status = SyncStatus.CANCELLED.value
        job.completed_at = datetime.now(UTC)
    elif job.status == SyncStatus.RUNNING.value:
        job.cancel_requested = True  # the worker stops after the current page
    else:
        raise ConflictError("This sync job has already finished.", code="sync_job_finished")
    await session.commit()
    return job


async def list_events(
    session: AsyncSession, connection: IntegrationConnection, paging: PageParams
) -> tuple[list[IntegrationEvent], int]:
    scoped = select(IntegrationEvent).where(
        IntegrationEvent.organization_id == connection.organization_id,
        IntegrationEvent.integration_connection_id == connection.id,
    )
    total = await session.scalar(select(func.count()).select_from(scoped.subquery()))
    rows = await session.scalars(
        scoped.order_by(IntegrationEvent.created_at.desc(), IntegrationEvent.id.desc())
        .limit(paging.page_size)
        .offset(paging.offset)
    )
    return list(rows), int(total or 0)


async def object_status(
    session: AsyncSession, runtime: IntegrationRuntime, connection: IntegrationConnection
) -> list[ObjectStatusRead]:
    provider = runtime.registry.get(connection.provider)
    org = connection.organization_id
    counts: dict[str, int] = {}
    for object_type, count in await session.execute(
        select(ExternalRecordMapping.object_type, func.count())
        .where(
            ExternalRecordMapping.organization_id == org,
            ExternalRecordMapping.integration_connection_id == connection.id,
        )
        .group_by(ExternalRecordMapping.object_type)
    ):
        counts[object_type] = int(count)
    for object_type, count in await session.execute(
        select(ExternalObject.object_type, func.count())
        .where(
            ExternalObject.organization_id == org,
            ExternalObject.integration_connection_id == connection.id,
            ~_staged_is_mapped(),
        )
        .group_by(ExternalObject.object_type)
    ):
        counts[object_type] = counts.get(object_type, 0) + int(count)
    cursors = {
        cursor.object_type: cursor
        for cursor in await session.scalars(
            select(SyncCursor).where(
                SyncCursor.organization_id == org,
                SyncCursor.integration_connection_id == connection.id,
            )
        )
    }
    return [
        ObjectStatusRead(
            object_type=obj.object_type,
            external_name=obj.external_name,
            maps_to=obj.maps_to,
            description=obj.description,
            records_linked=counts.get(obj.object_type.value, 0),
            cursor=cursors[obj.object_type.value].cursor_value
            if obj.object_type.value in cursors
            else None,
            last_successful_sync_at=cursors[obj.object_type.value].last_successful_sync_at
            if obj.object_type.value in cursors
            else None,
        )
        for obj in provider.objects()
    ]


async def list_external_objects(
    session: AsyncSession,
    connection: IntegrationConnection,
    object_type: SyncObjectType,
    paging: PageParams,
) -> tuple[list[ExternalObject], int]:
    scoped = select(ExternalObject).where(
        ExternalObject.organization_id == connection.organization_id,
        ExternalObject.integration_connection_id == connection.id,
        ExternalObject.object_type == object_type.value,
    )
    total = await session.scalar(select(func.count()).select_from(scoped.subquery()))
    rows = await session.scalars(
        scoped.order_by(ExternalObject.name.asc().nulls_last(), ExternalObject.id)
        .limit(paging.page_size)
        .offset(paging.offset)
    )
    return list(rows), int(total or 0)
