"""Integration tables: connections, encrypted credentials, OAuth states, sync
jobs and cursors, external-record mappings, staged external objects,
integration events and webhook events.

Every table is organization-owned (``organization_id`` NOT NULL, Row-Level
Security in migration 0004) and links to its connection with a *composite*
foreign key ``(organization_id, integration_connection_id)``, so a row can
never point at another organization's connection.

Secrets are never stored in readable form: OAuth tokens and PKCE verifiers
are AES-256-GCM ciphertext (``app/modules/integrations/crypto.py``), and OAuth
``state`` values are stored only as SHA-256 hashes.
"""

import uuid
from datetime import datetime
from enum import StrEnum
from typing import Any

from sqlalchemy import (
    CheckConstraint,
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    Integer,
    LargeBinary,
    String,
    Text,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base, OrganizationScopedMixin, TimestampMixin, enum_check


class ConnectionStatus(StrEnum):
    CONNECTED = "connected"
    ERROR = "error"  # last sync failed; credentials still work
    REAUTH_REQUIRED = "reauth_required"  # refresh token revoked/expired
    DISCONNECTED = "disconnected"


class SyncObjectType(StrEnum):
    COMPANY = "company"  # HubSpot company, Salesforce Account
    CONTACT = "contact"
    LEAD = "lead"  # Salesforce Lead
    DEAL = "deal"  # HubSpot deal, Salesforce Opportunity (staged only)


class SyncType(StrEnum):
    FULL = "full"
    INCREMENTAL = "incremental"


class SyncTrigger(StrEnum):
    MANUAL = "manual"
    SCHEDULED = "scheduled"
    WEBHOOK = "webhook"


class SyncStatus(StrEnum):
    PENDING = "pending"
    RUNNING = "running"
    COMPLETED = "completed"
    COMPLETED_WITH_ERRORS = "completed_with_errors"
    FAILED = "failed"
    CANCELLED = "cancelled"


ACTIVE_SYNC_STATUSES = (SyncStatus.PENDING, SyncStatus.RUNNING)


class InternalRecordType(StrEnum):
    COMPANY = "company"
    CONTACT = "contact"
    LEAD = "lead"
    # Legacy staging (Sprint 3); new deals map to opportunities (Sprint 4A-2).
    EXTERNAL_OBJECT = "external_object"
    OPPORTUNITY = "opportunity"


class WebhookStatus(StrEnum):
    RECEIVED = "received"
    PROCESSED = "processed"
    IGNORED = "ignored"
    FAILED = "failed"


def _same_org_connection(name: str) -> ForeignKeyConstraint:
    return ForeignKeyConstraint(
        ["organization_id", "integration_connection_id"],
        ["integration_connections.organization_id", "integration_connections.id"],
        name=name,
        ondelete="CASCADE",
    )


class IntegrationConnection(OrganizationScopedMixin, TimestampMixin, Base):
    """One organization's link to one external account (e.g. a HubSpot portal)."""

    __tablename__ = "integration_connections"
    __table_args__ = (
        UniqueConstraint("organization_id", "id"),
        # Reconnecting the same external account reuses its connection, so
        # existing record mappings (and idempotency) survive a reconnect.
        UniqueConstraint(
            "organization_id",
            "provider",
            "external_account_id",
            name="uq_integration_connections_account",
        ),
        CheckConstraint(enum_check("status", ConnectionStatus), name="status_valid"),
        CheckConstraint(
            "sync_interval_minutes IS NULL OR sync_interval_minutes BETWEEN 15 AND 10080",
            name="sync_interval_valid",
        ),
        Index(None, "provider", "external_account_id"),
        # Deliberately GLOBAL (like refresh-token hashes): the hash of a random
        # endpoint secret must identify exactly one connection.
        UniqueConstraint("webhook_secret_hash", name="uq_integration_connections_webhook_secret"),
    )

    provider: Mapped[str] = mapped_column(String(50))
    connection_name: Mapped[str] = mapped_column(String(200))
    external_account_id: Mapped[str] = mapped_column(String(255))
    external_account_name: Mapped[str | None] = mapped_column(String(255))
    status: Mapped[str] = mapped_column(String(30))
    # Non-secret provider data needed to call the API (e.g. Salesforce
    # instance_url, HubSpot hub_domain, granted scopes). Never tokens.
    provider_metadata: Mapped[dict[str, Any]] = mapped_column(
        JSONB, default=dict, server_default="{}"
    )
    connected_by_user_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL")
    )
    connected_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    disconnected_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_synced_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_error_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_error_code: Mapped[str | None] = mapped_column(String(64))
    # A short, sanitized message (never a provider response body).
    last_error_message: Mapped[str | None] = mapped_column(String(500))
    # Scheduled sync: NULL = manual only.
    sync_interval_minutes: Mapped[int | None] = mapped_column(Integer)
    last_scheduled_sync_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # Inbound change-notification endpoint (Salesforce Outbound Messages):
    # SHA-256 of the random secret in the endpoint URL. The secret itself is
    # shown once and never stored. NULL = endpoint disabled.
    webhook_secret_hash: Mapped[str | None] = mapped_column(String(64))
    webhook_secret_created_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class IntegrationCredential(OrganizationScopedMixin, Base):
    """Encrypted OAuth tokens, kept apart from the connection metadata."""

    __tablename__ = "integration_credentials"
    __table_args__ = (
        # Unique keys lead with organization_id (project rule; also serves the
        # composite foreign key below as its index).
        UniqueConstraint(
            "organization_id",
            "integration_connection_id",
            name="uq_integration_credentials_connection",
        ),
        _same_org_connection("fk_integration_credentials_connection_same_org"),
    )

    integration_connection_id: Mapped[uuid.UUID]
    encrypted_access_token: Mapped[bytes] = mapped_column(LargeBinary)
    encrypted_refresh_token: Mapped[bytes | None] = mapped_column(LargeBinary)
    token_expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    encryption_key_version: Mapped[str] = mapped_column(String(32))
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )


class IntegrationOAuthState(OrganizationScopedMixin, Base):
    """One pending "Connect" click: binds the OAuth ``state`` to the
    organization, the initiating user, the provider and an expiry. Single use."""

    __tablename__ = "integration_oauth_states"
    # Deliberately GLOBAL (like refresh/reset token hashes): a random secret's
    # hash must identify exactly one pending flow in the whole system.
    __table_args__ = (UniqueConstraint("state_hash"),)

    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    provider: Mapped[str] = mapped_column(String(50))
    state_hash: Mapped[str] = mapped_column(String(64))
    # PKCE code_verifier, encrypted (AAD = state hash). NULL if the provider
    # does not use PKCE.
    encrypted_code_verifier: Mapped[bytes | None] = mapped_column(LargeBinary)
    encryption_key_version: Mapped[str] = mapped_column(String(32))
    redirect_uri: Mapped[str] = mapped_column(String(2048))
    connection_name: Mapped[str] = mapped_column(String(200))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class SyncJob(OrganizationScopedMixin, Base):
    """One synchronization run for one object type. PostgreSQL is the source
    of truth for job state; Redis only carries "wake up, job X is ready"."""

    __tablename__ = "sync_jobs"
    __table_args__ = (
        _same_org_connection("fk_sync_jobs_connection_same_org"),
        CheckConstraint(enum_check("status", SyncStatus), name="status_valid"),
        CheckConstraint(enum_check("object_type", SyncObjectType), name="object_type_valid"),
        CheckConstraint(enum_check("sync_type", SyncType), name="sync_type_valid"),
        CheckConstraint(enum_check("trigger", SyncTrigger), name="trigger_valid"),
        # Duplicate-job protection: at most ONE pending/running job per
        # connection and object type.
        Index(
            "uq_sync_jobs_one_active_per_object",
            "organization_id",
            "integration_connection_id",
            "object_type",
            unique=True,
            postgresql_where=text("status IN ('pending', 'running')"),
        ),
        Index(
            "ix_sync_jobs_org_connection_created",
            "organization_id",
            "integration_connection_id",
            "created_at",
        ),
        Index(None, "status", "run_after"),
    )

    integration_connection_id: Mapped[uuid.UUID]
    object_type: Mapped[str] = mapped_column(String(30))
    sync_type: Mapped[str] = mapped_column(String(20))
    trigger: Mapped[str] = mapped_column(String(20))
    status: Mapped[str] = mapped_column(String(30))
    requested_by_user_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL")
    )
    attempts: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    max_attempts: Mapped[int] = mapped_column(Integer, default=5, server_default="5")
    run_after: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    enqueued_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    cancel_requested: Mapped[bool] = mapped_column(default=False, server_default="false")
    worker_id: Mapped[str | None] = mapped_column(String(100))
    heartbeat_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    records_fetched: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    records_created: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    records_updated: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    # Already up to date (e.g. the second run of the same sync).
    records_unchanged: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    records_skipped: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    # Fields kept because they were edited in REVNEX (see ingestion.py).
    conflicts: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    records_failed: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    error_code: Mapped[str | None] = mapped_column(String(64))
    # Sanitized, bounded summary: record ids and field NAMES, never values.
    error_summary: Mapped[str | None] = mapped_column(Text)


class SyncCursor(OrganizationScopedMixin, Base):
    """Incremental sync position per connection and object type."""

    __tablename__ = "sync_cursors"
    __table_args__ = (
        UniqueConstraint(
            "organization_id",
            "integration_connection_id",
            "object_type",
            name="uq_sync_cursors_connection_object",
        ),
        _same_org_connection("fk_sync_cursors_connection_same_org"),
    )

    integration_connection_id: Mapped[uuid.UUID]
    object_type: Mapped[str] = mapped_column(String(30))
    # Provider-specific opaque value (e.g. the newest modification timestamp).
    cursor_value: Mapped[str | None] = mapped_column(String(255))
    last_successful_sync_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )


class ExternalRecordMapping(OrganizationScopedMixin, TimestampMixin, Base):
    """ "External record X of this connection is internal record Y".

    ``synced_values`` holds the values the integration last wrote for the
    fields it manages. A later sync only overwrites a field whose current
    REVNEX value still equals that snapshot, so edits made in REVNEX are never
    silently overwritten.
    """

    __tablename__ = "external_record_mappings"
    __table_args__ = (
        UniqueConstraint(
            "organization_id",
            "integration_connection_id",
            "object_type",
            "external_record_id",
            name="uq_external_record_mappings_external_id",
        ),
        _same_org_connection("fk_external_record_mappings_connection_same_org"),
        CheckConstraint(enum_check("object_type", SyncObjectType), name="object_type_valid"),
        CheckConstraint(
            enum_check("internal_record_type", InternalRecordType), name="internal_type_valid"
        ),
        Index(
            "ix_external_record_mappings_internal",
            "organization_id",
            "internal_record_type",
            "internal_record_id",
        ),
    )

    integration_connection_id: Mapped[uuid.UUID]
    provider: Mapped[str] = mapped_column(String(50))
    object_type: Mapped[str] = mapped_column(String(30))
    external_record_id: Mapped[str] = mapped_column(String(255))
    internal_record_type: Mapped[str] = mapped_column(String(30))
    internal_record_id: Mapped[uuid.UUID]
    synced_values: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict, server_default="{}")
    external_updated_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_synced_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )


class ExternalObject(OrganizationScopedMixin, TimestampMixin, Base):
    """Staged external records with no REVNEX model yet (deals, opportunities).

    Only an allow-list of normalized business fields is stored (``data``),
    never the raw provider payload. Rows are deleted with their connection.
    """

    __tablename__ = "external_objects"
    __table_args__ = (
        UniqueConstraint(
            "organization_id",
            "integration_connection_id",
            "object_type",
            "external_record_id",
            name="uq_external_objects_external_id",
        ),
        _same_org_connection("fk_external_objects_connection_same_org"),
        CheckConstraint(enum_check("object_type", SyncObjectType), name="object_type_valid"),
        Index(None, "organization_id", "object_type"),
    )

    integration_connection_id: Mapped[uuid.UUID]
    provider: Mapped[str] = mapped_column(String(50))
    object_type: Mapped[str] = mapped_column(String(30))
    external_record_id: Mapped[str] = mapped_column(String(255))
    name: Mapped[str | None] = mapped_column(String(255))
    data: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict, server_default="{}")
    external_updated_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_synced_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )


class IntegrationEvent(OrganizationScopedMixin, Base):
    """Human-readable integration timeline (connected, sync failed, ...)."""

    __tablename__ = "integration_events"
    __table_args__ = (
        _same_org_connection("fk_integration_events_connection_same_org"),
        Index(
            "ix_integration_events_org_connection_created",
            "organization_id",
            "integration_connection_id",
            "created_at",
        ),
    )
    # Append-only: written without RETURNING, like audit events.
    __mapper_args__ = {"eager_defaults": False}  # noqa: RUF012

    integration_connection_id: Mapped[uuid.UUID]
    event_type: Mapped[str] = mapped_column(String(64))
    level: Mapped[str] = mapped_column(String(10), default="info", server_default="info")
    message: Mapped[str] = mapped_column(String(500))
    event_metadata: Mapped[dict[str, Any]] = mapped_column(
        "metadata", JSONB, default=dict, server_default="{}"
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class WebhookEvent(OrganizationScopedMixin, Base):
    """One verified webhook event, per connection it was routed to.

    Only a SHA-256 hash of the event is stored (for audit/duplicate checks),
    not the payload.
    """

    __tablename__ = "webhook_events"
    __table_args__ = (
        # Replay/duplicate protection: an event id is processed once per connection.
        UniqueConstraint(
            "organization_id",
            "integration_connection_id",
            "external_event_id",
            name="uq_webhook_events_connection_event",
        ),
        _same_org_connection("fk_webhook_events_connection_same_org"),
        CheckConstraint(enum_check("processing_status", WebhookStatus), name="status_valid"),
        Index(
            "ix_webhook_events_org_connection_received",
            "organization_id",
            "integration_connection_id",
            "received_at",
        ),
    )

    integration_connection_id: Mapped[uuid.UUID]
    provider: Mapped[str] = mapped_column(String(50))
    external_event_id: Mapped[str] = mapped_column(String(255))
    subscription_type: Mapped[str | None] = mapped_column(String(100))
    object_type: Mapped[str | None] = mapped_column(String(30))
    payload_hash: Mapped[str] = mapped_column(String(64))
    received_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    processed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    processing_status: Mapped[str] = mapped_column(String(20))
    error_summary: Mapped[str | None] = mapped_column(String(500))
