"""Activities: customer interactions (calls, meetings, emails, notes). Sprint 4B.

This is the customer-interaction history, deliberately separate from
``audit_events`` (the security / administration log).

* Each activity optionally links to ONE company, contact, lead and
  opportunity. Every link is a composite foreign key
  ``(organization_id, x_id) -> x(organization_id, id)``, so it can never point
  into another organization. Deleting a linked record keeps the activity and
  only clears that link (done by the services, like contacts/leads).
* ``occurred_at`` may be in the future (a scheduled call or meeting). Anything
  that measures *completed* engagement (Sprint 4C) must count only
  ``occurred_at <= now``.
* ``source`` / ``integration_connection_id`` prepare for CRM-sourced
  activities (a later sprint, through ``external_record_mappings``); the
  manual API only ever creates ``source = manual``.
"""

import uuid
from datetime import datetime
from enum import StrEnum

from sqlalchemy import (
    CheckConstraint,
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base, OrganizationScopedMixin, TimestampMixin, enum_check


class ActivityType(StrEnum):
    CALL = "call"
    MEETING = "meeting"
    EMAIL = "email"
    NOTE = "note"


class ActivityDirection(StrEnum):
    INBOUND = "inbound"
    OUTBOUND = "outbound"


class ActivitySource(StrEnum):
    MANUAL = "manual"
    HUBSPOT = "hubspot"
    SALESFORCE = "salesforce"


# Which optional details make sense for which type (also enforced in the DB).
DIRECTION_TYPES = (ActivityType.CALL, ActivityType.EMAIL)
DURATION_TYPES = (ActivityType.CALL, ActivityType.MEETING)
MAX_DURATION_MINUTES = 1440


def _same_org(column: str, target: str, name: str) -> ForeignKeyConstraint:
    return ForeignKeyConstraint(
        ["organization_id", column],
        [f"{target}.organization_id", f"{target}.id"],
        name=name,
    )


def _in(types: tuple[ActivityType, ...]) -> str:
    return ", ".join(f"'{t.value}'" for t in types)


class Activity(OrganizationScopedMixin, TimestampMixin, Base):
    __tablename__ = "activities"
    __table_args__ = (
        UniqueConstraint("organization_id", "id"),
        _same_org("company_id", "companies", "fk_activities_company_same_org"),
        _same_org("contact_id", "contacts", "fk_activities_contact_same_org"),
        _same_org("lead_id", "leads", "fk_activities_lead_same_org"),
        _same_org("opportunity_id", "opportunities", "fk_activities_opportunity_same_org"),
        _same_org(
            "integration_connection_id",
            "integration_connections",
            "fk_activities_connection_same_org",
        ),
        ForeignKeyConstraint(
            ["organization_id", "owner_user_id"],
            ["organization_memberships.organization_id", "organization_memberships.user_id"],
            name="fk_activities_owner_is_member",
        ),
        # Timelines: newest first, organization-wide and per linked record.
        Index(None, "organization_id", "occurred_at"),
        Index(None, "organization_id", "company_id", "occurred_at"),
        Index(None, "organization_id", "contact_id", "occurred_at"),
        Index(None, "organization_id", "lead_id", "occurred_at"),
        Index(None, "organization_id", "opportunity_id", "occurred_at"),
        Index(None, "organization_id", "owner_user_id", "occurred_at"),
        CheckConstraint(enum_check("activity_type", ActivityType), name="type_valid"),
        CheckConstraint(enum_check("source", ActivitySource), name="source_valid"),
        CheckConstraint(
            f"direction IS NULL OR ({enum_check('direction', ActivityDirection)} "
            f"AND activity_type IN ({_in(DIRECTION_TYPES)}))",
            name="direction_valid",
        ),
        CheckConstraint(
            f"duration_minutes IS NULL OR (duration_minutes BETWEEN 0 AND {MAX_DURATION_MINUTES} "
            f"AND activity_type IN ({_in(DURATION_TYPES)}))",
            name="duration_valid",
        ),
        # CRM-sourced rows always name their connection; manual rows never do.
        CheckConstraint(
            "(source = 'manual') = (integration_connection_id IS NULL)",
            name="source_matches_connection",
        ),
    )

    activity_type: Mapped[str] = mapped_column(String(20))
    title: Mapped[str] = mapped_column(String(200))
    description: Mapped[str | None] = mapped_column(Text)
    # When it happened (or is scheduled to happen): timezone-aware, stored UTC.
    occurred_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    direction: Mapped[str | None] = mapped_column(String(10))
    duration_minutes: Mapped[int | None] = mapped_column(Integer)
    owner_user_id: Mapped[uuid.UUID | None]
    company_id: Mapped[uuid.UUID | None]
    contact_id: Mapped[uuid.UUID | None]
    lead_id: Mapped[uuid.UUID | None]
    opportunity_id: Mapped[uuid.UUID | None]
    source: Mapped[str] = mapped_column(
        String(30), default=ActivitySource.MANUAL.value, server_default="manual"
    )
    integration_connection_id: Mapped[uuid.UUID | None]
    created_by_user_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL")
    )
    updated_by_user_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL")
    )
