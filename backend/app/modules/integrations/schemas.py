"""Integration API contracts. No schema here contains a token or secret."""

import uuid
from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, Field, field_validator

from app.modules.integrations.models import (
    ConnectionStatus,
    SyncObjectType,
    SyncStatus,
    SyncTrigger,
    SyncType,
)
from app.schemas.common import ReadModel


class ProviderObjectRead(BaseModel):
    object_type: SyncObjectType
    external_name: str
    maps_to: str
    description: str


class ProviderRead(BaseModel):
    key: str
    display_name: str
    description: str
    configured: bool = Field(description="False until the server has OAuth client credentials")
    encryption_configured: bool
    supports_webhooks: bool
    objects: list[ProviderObjectRead]


class ConnectRequest(BaseModel):
    connection_name: str | None = Field(default=None, max_length=200)

    @field_validator("connection_name")
    @classmethod
    def _strip(cls, value: str | None) -> str | None:
        return value.strip() or None if value else None


class ConnectResponse(BaseModel):
    authorization_url: str
    expires_at: datetime


class OAuthCallbackRequest(BaseModel):
    code: str = Field(min_length=1, max_length=4096)
    state: str = Field(min_length=20, max_length=512)


class SyncJobRead(ReadModel):
    id: uuid.UUID
    integration_connection_id: uuid.UUID
    object_type: SyncObjectType
    sync_type: SyncType
    trigger: SyncTrigger
    status: SyncStatus
    attempts: int
    max_attempts: int
    run_after: datetime
    created_at: datetime
    started_at: datetime | None
    completed_at: datetime | None
    records_fetched: int
    records_created: int
    records_updated: int
    records_unchanged: int
    records_skipped: int
    records_failed: int
    conflicts: int
    error_code: str | None
    error_summary: str | None
    cancel_requested: bool


class ConnectionRead(ReadModel):
    id: uuid.UUID
    provider: str
    provider_name: str
    connection_name: str
    external_account_id: str
    external_account_name: str | None
    status: ConnectionStatus
    connected_by_user_id: uuid.UUID | None
    connected_at: datetime | None
    disconnected_at: datetime | None
    last_synced_at: datetime | None
    last_error_at: datetime | None
    last_error_code: str | None
    last_error_message: str | None
    sync_interval_minutes: int | None
    created_at: datetime
    updated_at: datetime
    # Non-secret extras only (hub domain / instance URL / scopes).
    details: dict[str, Any]
    records_synced: int = Field(description="REVNEX records currently linked to this connection")
    active_jobs: int
    latest_job: SyncJobRead | None
    # Inbound change-notification endpoint (Salesforce). The secret URL is
    # never returned here, only whether one is active.
    supports_webhook_endpoint: bool = False
    webhook_endpoint_configured: bool = False
    webhook_endpoint_created_at: datetime | None = None


class ConnectionUpdate(BaseModel):
    connection_name: str | None = Field(default=None, min_length=1, max_length=200)
    # NULL = manual syncs only; otherwise an incremental sync every N minutes.
    sync_interval_minutes: int | None = Field(default=None, ge=15, le=10080)


class SyncRequest(BaseModel):
    object_types: list[SyncObjectType] | None = Field(
        default=None, description="Default: every object type the provider supports"
    )
    sync_type: SyncType = SyncType.INCREMENTAL


class SyncRequestResponse(BaseModel):
    jobs: list[SyncJobRead]
    already_queued: list[SyncObjectType]


class TestConnectionResponse(BaseModel):
    ok: bool
    status: ConnectionStatus
    external_account_name: str | None
    message: str


class IntegrationEventRead(ReadModel):
    id: uuid.UUID
    event_type: str
    level: Literal["info", "warning", "error"]
    message: str
    created_at: datetime
    metadata: dict[str, Any] = Field(validation_alias="event_metadata")


class ObjectStatusRead(BaseModel):
    object_type: SyncObjectType
    external_name: str
    maps_to: str
    description: str
    records_linked: int
    cursor: str | None
    last_successful_sync_at: datetime | None


class ExternalObjectRead(ReadModel):
    id: uuid.UUID
    object_type: SyncObjectType
    external_record_id: str
    name: str | None
    data: dict[str, Any]
    external_updated_at: datetime | None
    last_synced_at: datetime


class WebhookEndpointCreated(BaseModel):
    """Returned ONCE when the endpoint is created or rotated: REVNEX keeps
    only a hash of the secret, so it cannot show this URL again."""

    url: str
    created_at: datetime
    replaced_previous: bool


class WebhookAck(BaseModel):
    accepted: int
    duplicates: int
    unrouted: int
