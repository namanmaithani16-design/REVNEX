"""Audit trail of security-relevant and business-relevant actions.

Rows are append-only from the application's point of view. ``metadata`` holds
small, non-sensitive context (changed field *names*, old/new role, ...): never
passwords, tokens or other secrets.
"""

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import DateTime, ForeignKey, Index, String, func
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base, UUIDPrimaryKeyMixin


class AuditEvent(UUIDPrimaryKeyMixin, Base):
    __tablename__ = "audit_events"
    # No INSERT ... RETURNING: Row-Level Security lets the API *write* events
    # that belong to no organization (e.g. failed logins) but never read them
    # back, and RETURNING would count as reading.
    __mapper_args__ = {"eager_defaults": False}  # noqa: RUF012
    __table_args__ = (
        Index(None, "organization_id", "created_at"),
        Index(None, "actor_user_id", "created_at"),
    )

    # Nullable: some events (e.g. a failed login) belong to no organization.
    # SET NULL is deliberately avoided for organization_id: audit rows of a
    # deleted organization are removed with it (organizations are not
    # deletable through the API yet).
    organization_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("organizations.id", ondelete="CASCADE")
    )
    actor_user_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL")
    )
    event_type: Mapped[str] = mapped_column(String(64))
    resource_type: Mapped[str | None] = mapped_column(String(64))
    resource_id: Mapped[uuid.UUID | None]
    request_id: Mapped[str | None] = mapped_column(String(64))
    # "metadata" is reserved on declarative classes, so the attribute is
    # named event_metadata while the column is called metadata.
    event_metadata: Mapped[dict[str, Any]] = mapped_column(
        "metadata", JSONB, default=dict, server_default="{}"
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
