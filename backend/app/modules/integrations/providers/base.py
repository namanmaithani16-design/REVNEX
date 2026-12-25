"""The provider interface every CRM connector implements.

Shared code (OAuth service, sync engine, ingestion) only ever talks to this
interface and to the provider-neutral data types below. HubSpot- and
Salesforce-specific details (URLs, field names, query languages, error
formats) stay inside their own modules. Adding a connector = adding a
subclass + one line in the registry.

Records are handed over in a *neutral* shape: e.g. every provider returns a
company as ``{"name", "domain", "website", "industry", "employee_count",
"country", "description"}``, whatever its own field names are.
"""

import asyncio
import logging
from abc import ABC, abstractmethod
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation
from email.utils import parsedate_to_datetime
from enum import StrEnum
from typing import Any

import httpx

from app.modules.integrations.models import SyncObjectType

logger = logging.getLogger(__name__)


class ProviderErrorCode(StrEnum):
    NOT_CONFIGURED = "provider_not_configured"
    AUTH_REVOKED = "auth_revoked"  # refresh token invalid: user must reconnect
    UNAUTHORIZED = "unauthorized"  # access token rejected: refresh and retry
    PERMISSION_DENIED = "permission_denied"  # missing scope / object access
    RATE_LIMITED = "rate_limited"
    NOT_FOUND = "not_found"
    BAD_REQUEST = "bad_request"
    UNAVAILABLE = "provider_unavailable"  # 5xx, timeouts, network errors
    INVALID_RESPONSE = "invalid_response"
    INCOMPLETE_RESPONSE = "incomplete_response"  # part of an answer is missing: ask again
    UNSUPPORTED = "unsupported"


_RETRYABLE = {
    ProviderErrorCode.RATE_LIMITED,
    ProviderErrorCode.UNAVAILABLE,
    ProviderErrorCode.INCOMPLETE_RESPONSE,
}


class ProviderError(Exception):
    """A provider failure in neutral terms.

    ``message`` must never contain tokens or record contents: only what
    happened (status, provider error code), so it is safe to log and store.
    """

    def __init__(
        self,
        code: ProviderErrorCode,
        message: str,
        *,
        status_code: int | None = None,
        retry_after: float | None = None,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.message = message[:300]
        self.status_code = status_code
        self.retry_after = retry_after

    @property
    def retryable(self) -> bool:
        return self.code in _RETRYABLE


# Turns a provider's failed HTTP response into a neutral ProviderError.
type ErrorMapper = Callable[[httpx.Response], ProviderError]


@dataclass(frozen=True, slots=True)
class TokenSet:
    access_token: str
    refresh_token: str | None
    expires_at: datetime | None  # None: the provider does not say (Salesforce)
    # Non-secret values the provider returned with the tokens (e.g. instance_url).
    metadata: dict[str, Any] = field(default_factory=dict)

    def __repr__(self) -> str:  # never print tokens, even by accident
        return f"TokenSet(expires_at={self.expires_at!r}, metadata={self.metadata!r})"


@dataclass(frozen=True, slots=True)
class AccountInfo:
    external_account_id: str
    name: str | None
    metadata: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class ExternalRecord:
    """One provider record in REVNEX field names.

    Every object type uses **presence semantics** (deals since Sprint 4A-2, the
    others since N7-02.1): a key that is ABSENT means "the provider did not say" (the
    property does not exist in that CRM account, or this endpoint does not
    return it) and REVNEX leaves that field alone; a key that is present with
    ``None`` means "the CRM value is empty" (cleared). Deal values are passed
    raw (strings, Decimals, booleans) and parsed by the ingestion engine. Keys:
    ``name, amount, currency, stage, pipeline, close_date, probability,
    is_won, is_lost, is_closed, company_external_id, contact_external_id,
    created_at`` (the CRM's own creation time; Sprint 4D-3).
    """

    object_type: SyncObjectType
    external_id: str
    updated_at: datetime | None
    fields: dict[str, Any]
    # Links ("company", "contact") the provider should have named but could not
    # read: left alone and reported, never taken for "no company".
    unknown_links: tuple[str, ...] = ()
    # True when reading them FAILED, so another attempt may succeed.
    retry_links: bool = False


@dataclass(frozen=True, slots=True)
class RecordPage:
    records: list[ExternalRecord]
    next_page_token: str | None
    # True when an incremental read cannot prove that it returns every changed
    # record (e.g. more than 10,000 HubSpot records with one modification
    # time): the engine reads the whole object type instead.
    needs_full_read: bool = False


@dataclass(frozen=True, slots=True)
class ObjectDescription:
    object_type: SyncObjectType
    external_name: str
    maps_to: str  # "company" / "contact" / "lead" / "opportunity"
    description: str


@dataclass(frozen=True, slots=True)
class ConnectionAccess:
    """What a provider needs to call its API for one connection."""

    access_token: str
    metadata: Mapping[str, Any]

    def __repr__(self) -> str:
        return f"ConnectionAccess(metadata={dict(self.metadata)!r})"


class IntegrationProvider(ABC):
    key: str
    display_name: str
    description: str
    uses_pkce: bool = False
    supports_webhooks: bool = False
    # Per-connection secret inbound URL (Salesforce Outbound Messages); HubSpot
    # webhooks are configured once per app instead.
    supports_webhook_endpoint: bool = False

    def __init__(self, http: httpx.AsyncClient) -> None:
        self.http = http

    # --- configuration / discovery -----------------------------------------------

    @abstractmethod
    def is_configured(self) -> bool: ...

    @abstractmethod
    def objects(self) -> list[ObjectDescription]: ...

    @property
    def supported_objects(self) -> list[SyncObjectType]:
        return [obj.object_type for obj in self.objects()]

    # --- OAuth ----------------------------------------------------------------------

    @abstractmethod
    def authorization_url(
        self, *, state: str, redirect_uri: str, code_challenge: str | None
    ) -> str: ...

    @abstractmethod
    async def exchange_code(
        self, *, code: str, redirect_uri: str, code_verifier: str | None
    ) -> TokenSet: ...

    @abstractmethod
    async def refresh(self, refresh_token: str, metadata: Mapping[str, Any]) -> TokenSet: ...

    @abstractmethod
    async def revoke(self, refresh_token: str, metadata: Mapping[str, Any]) -> None: ...

    # --- data -----------------------------------------------------------------------

    @abstractmethod
    async def fetch_account(self, access: ConnectionAccess) -> AccountInfo: ...

    @abstractmethod
    async def fetch_page(
        self,
        access: ConnectionAccess,
        object_type: SyncObjectType,
        *,
        since: datetime | None,
        page_token: str | None,
        page_size: int,
    ) -> RecordPage: ...

    # --- shared HTTP helper -----------------------------------------------------------

    async def _send(
        self,
        method: str,
        url: str,
        *,
        error_mapper: ErrorMapper,
        max_rate_limit_waits: int = 2,
        **kwargs: Any,
    ) -> httpx.Response:
        """Send a request, waiting briefly on short rate limits, and translate
        failures into ``ProviderError``. Never logs bodies or headers."""
        for attempt in range(max_rate_limit_waits + 1):
            try:
                response = await self.http.request(method, url, **kwargs)
            except httpx.TimeoutException as exc:
                raise ProviderError(
                    ProviderErrorCode.UNAVAILABLE, f"{self.display_name} request timed out"
                ) from exc
            except httpx.HTTPError as exc:
                raise ProviderError(
                    ProviderErrorCode.UNAVAILABLE,
                    f"{self.display_name} could not be reached ({type(exc).__name__})",
                ) from exc
            if response.is_success:
                return response
            error = error_mapper(response)
            short_wait = (
                error.code is ProviderErrorCode.RATE_LIMITED
                and error.retry_after is not None
                and error.retry_after <= 10
            )
            if short_wait and attempt < max_rate_limit_waits:
                logger.info(
                    "Provider rate limit; waiting",
                    extra={"provider": self.key, "seconds": error.retry_after},
                )
                await asyncio.sleep(error.retry_after or 1)
                continue
            raise error
        raise AssertionError("unreachable")  # pragma: no cover

    @staticmethod
    def _json(response: httpx.Response, provider: str) -> dict[str, Any]:
        try:
            data = response.json()
        except ValueError as exc:
            raise ProviderError(
                ProviderErrorCode.INVALID_RESPONSE, f"{provider} returned invalid JSON"
            ) from exc
        if not isinstance(data, dict):
            raise ProviderError(
                ProviderErrorCode.INVALID_RESPONSE, f"{provider} returned an unexpected shape"
            )
        return data


def retry_after_seconds(response: httpx.Response) -> float | None:
    """Parse a ``Retry-After`` header (seconds or HTTP date)."""
    value = response.headers.get("retry-after")
    if not value:
        return None
    try:
        return max(float(value), 0.0)
    except ValueError:
        pass
    try:
        when = parsedate_to_datetime(value)
    except (TypeError, ValueError):
        return None
    return max((when - datetime.now(UTC)).total_seconds(), 0.0)


def parse_timestamp(value: Any) -> datetime | None:
    """ISO-8601 (with Z or offset) or epoch milliseconds -> aware UTC datetime."""
    if value is None or value == "":
        return None
    try:
        if isinstance(value, int | float) or (isinstance(value, str) and value.isdigit()):
            return datetime.fromtimestamp(int(value) / 1000, tz=UTC)
        text_value = str(value).replace("Z", "+00:00")
        # Salesforce uses "+0000" (no colon), which fromisoformat accepts in 3.11+.
        parsed = datetime.fromisoformat(text_value)
    except (ValueError, OverflowError):
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=UTC)
    return parsed.astimezone(UTC)


def clean_str(value: Any) -> str | None:
    if value is None:
        return None
    text_value = str(value).strip()
    return text_value or None


def int_or_raw(value: Any) -> int | str | None:
    """A whole number; None when empty; unusable text unchanged, so that
    validation drops and reports it instead of treating it as cleared."""
    text_value = clean_str(value)
    if text_value is None:
        return None
    try:
        return int(Decimal(text_value))
    except (InvalidOperation, ValueError, OverflowError):
        return text_value
