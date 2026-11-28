"""Encrypted credential storage and safe token refresh.

Token refresh coordination: two workers (or a worker and an API request)
may notice an expired access token at the same moment. Refreshing twice is
wasteful, and with providers that rotate refresh tokens it can even
invalidate the first refresh. So a refresh happens under a row lock
(``SELECT ... FOR UPDATE``) on the credential, and after getting the lock we
re-check: if someone else already refreshed, we simply use their token.
"""

import logging
import uuid
from datetime import UTC, datetime, timedelta

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.integrations.crypto import Cipher, credential_aad
from app.modules.integrations.models import (
    ConnectionStatus,
    IntegrationConnection,
    IntegrationCredential,
)
from app.modules.integrations.providers.base import (
    ConnectionAccess,
    IntegrationProvider,
    ProviderError,
    ProviderErrorCode,
    TokenSet,
)

logger = logging.getLogger(__name__)

# Refresh a little before the provider's expiry, so a token never expires
# in the middle of a request.
EXPIRY_MARGIN = timedelta(seconds=120)


class CredentialsMissingError(ProviderError):
    def __init__(self) -> None:
        super().__init__(
            ProviderErrorCode.AUTH_REVOKED, "No stored credentials; reconnect the integration"
        )


def store_tokens(
    session: AsyncSession,
    cipher: Cipher,
    connection: IntegrationConnection,
    tokens: TokenSet,
    existing: IntegrationCredential | None,
) -> IntegrationCredential:
    """Encrypt ``tokens`` into the connection's credential row (insert or update)."""
    access = cipher.encrypt(tokens.access_token, aad=credential_aad(connection.id, "access_token"))
    refresh = (
        cipher.encrypt(tokens.refresh_token, aad=credential_aad(connection.id, "refresh_token"))
        if tokens.refresh_token
        else None
    )
    credential = existing or IntegrationCredential(
        organization_id=connection.organization_id, integration_connection_id=connection.id
    )
    credential.encrypted_access_token = access.ciphertext
    credential.encrypted_refresh_token = refresh.ciphertext if refresh else None
    credential.token_expires_at = tokens.expires_at
    credential.encryption_key_version = access.key_version
    if existing is None:
        session.add(credential)
    return credential


async def load_credential(
    session: AsyncSession, connection: IntegrationConnection, *, lock: bool = False
) -> IntegrationCredential | None:
    query = select(IntegrationCredential).where(
        IntegrationCredential.organization_id == connection.organization_id,
        IntegrationCredential.integration_connection_id == connection.id,
    )
    if lock:
        # populate_existing: if this session already loaded the row, SQLAlchemy
        # would otherwise hand back its stale in-memory copy instead of the
        # values read under the lock (e.g. a token another worker just refreshed).
        query = query.with_for_update().execution_options(populate_existing=True)
    credential: IntegrationCredential | None = await session.scalar(query)
    return credential


def decrypt_access_token(
    cipher: Cipher, connection: IntegrationConnection, credential: IntegrationCredential
) -> str:
    return cipher.decrypt(
        credential.encrypted_access_token,
        key_version=credential.encryption_key_version,
        aad=credential_aad(connection.id, "access_token"),
    )


def decrypt_refresh_token(
    cipher: Cipher, connection: IntegrationConnection, credential: IntegrationCredential
) -> str | None:
    if credential.encrypted_refresh_token is None:
        return None
    return cipher.decrypt(
        credential.encrypted_refresh_token,
        key_version=credential.encryption_key_version,
        aad=credential_aad(connection.id, "refresh_token"),
    )


def _expiring(credential: IntegrationCredential) -> bool:
    expires_at = credential.token_expires_at
    return expires_at is not None and expires_at <= datetime.now(UTC) + EXPIRY_MARGIN


async def get_access(
    session: AsyncSession,
    cipher: Cipher,
    provider: IntegrationProvider,
    connection: IntegrationConnection,
    *,
    force_refresh: bool = False,
    rejected_access_token: str | None = None,
) -> ConnectionAccess:
    """A usable access token for ``connection``, refreshing it if needed.

    ``force_refresh`` is used after the provider answered 401 for
    ``rejected_access_token``. Commits are left to the caller; the worker calls
    this in its own short transaction so the row lock is released quickly.

    If the provider says the refresh token is no longer valid, the connection
    is marked ``reauth_required`` (the caller must commit) and
    ``ProviderError(AUTH_REVOKED)`` is raised.
    """
    credential = await load_credential(session, connection)
    if credential is None:
        raise CredentialsMissingError()
    access_token = decrypt_access_token(cipher, connection, credential)

    needs_refresh = force_refresh or _expiring(credential)
    if needs_refresh:
        credential = await load_credential(session, connection, lock=True)
        if credential is None:
            raise CredentialsMissingError()
        access_token = decrypt_access_token(cipher, connection, credential)
        already_refreshed = (
            force_refresh
            and rejected_access_token is not None
            and access_token != rejected_access_token
        ) or (not force_refresh and not _expiring(credential))
        if not already_refreshed:
            refresh_token = decrypt_refresh_token(cipher, connection, credential)
            if refresh_token is None:
                mark_reauth_required(connection, "No refresh token available")
                raise ProviderError(
                    ProviderErrorCode.AUTH_REVOKED, "No refresh token; reconnect the integration"
                )
            try:
                tokens = await provider.refresh(refresh_token, connection.provider_metadata)
            except ProviderError as exc:
                if exc.code is ProviderErrorCode.AUTH_REVOKED:
                    mark_reauth_required(connection, exc.message)
                raise
            store_tokens(session, cipher, connection, tokens, credential)
            if tokens.metadata:
                connection.provider_metadata = {**connection.provider_metadata, **tokens.metadata}
            access_token = tokens.access_token
            logger.info(
                "Integration access token refreshed",
                extra={"connection_id": str(connection.id), "provider": connection.provider},
            )
    elif cipher.needs_reencryption(credential.encryption_key_version):
        # Key rotation: re-encrypt with the active key whenever we touch it.
        refresh_token = decrypt_refresh_token(cipher, connection, credential)
        store_tokens(
            session,
            cipher,
            connection,
            TokenSet(access_token, refresh_token, credential.token_expires_at),
            credential,
        )
    return ConnectionAccess(access_token=access_token, metadata=dict(connection.provider_metadata))


def mark_reauth_required(connection: IntegrationConnection, message: str) -> None:
    connection.status = ConnectionStatus.REAUTH_REQUIRED.value
    connection.last_error_at = datetime.now(UTC)
    connection.last_error_code = ProviderErrorCode.AUTH_REVOKED.value
    connection.last_error_message = message[:500]


async def get_connection(
    session: AsyncSession,
    organization_id: uuid.UUID,
    connection_id: uuid.UUID,
    *,
    lock: bool = False,
) -> IntegrationConnection | None:
    query = select(IntegrationConnection).where(
        IntegrationConnection.organization_id == organization_id,
        IntegrationConnection.id == connection_id,
    )
    if lock:
        query = query.with_for_update().execution_options(populate_existing=True)
    connection: IntegrationConnection | None = await session.scalar(query)
    return connection
