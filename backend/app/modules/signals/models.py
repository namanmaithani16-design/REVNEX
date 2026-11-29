"""Buying signals: evidence that a company may be ready to buy (Sprint 4D-2).

A signal is a FACT ("the CFO confirmed budget", later in 4D-3 also derived
facts such as "two meetings in 14 days"). Its facts never change after
creation: the runtime role may UPDATE only the lifecycle columns
(``LIFECYCLE_COLUMNS``, enforced by column-level GRANTs in migration 0011).
A user who disagrees with a signal dismisses it and records a new one.

Lifecycle: ``active`` -> ``dismissed`` / ``resolved`` -> (reactivate) ``active``.
"Expired" is never stored: an active signal whose ``expires_at`` has passed
is reported as expired at read time.

Retention (deliberate): signals and their events are deleted with their
company (ON DELETE CASCADE). Every lifecycle change is kept in the
append-only ``buying_signal_events``.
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
    String,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base, OrganizationScopedMixin, TimestampMixin, enum_check


class SignalSource(StrEnum):
    MANUAL = "manual"  # entered by a person
    DERIVED = "derived"  # computed from REVNEX data by a versioned rule (Sprint 4D-3)


class SignalType(StrEnum):
    """Manual signal types. Derived signals use the rule names in
    ``app.modules.signals.rules.Rule`` (Sprint 4D-3)."""

    BUDGET_CONFIRMED = "budget_confirmed"
    CHAMPION_IDENTIFIED = "champion_identified"
    EXPANSION_INTEREST = "expansion_interest"
    COMPETITOR_EVALUATION = "competitor_evaluation"
    EXECUTIVE_ENGAGEMENT = "executive_engagement"
    HIRING = "hiring"
    FUNDING = "funding"
    OTHER = "other"


class SignalLevel(StrEnum):
    """Severity and confidence: fixed labels, never a numeric score."""

    LOW = "low"
    MEDIUM = "medium"
    HIGH = "high"


class SignalStatus(StrEnum):
    ACTIVE = "active"
    DISMISSED = "dismissed"
    RESOLVED = "resolved"


class SignalEventType(StrEnum):
    CREATED = "created"
    DISMISSED = "dismissed"
    RESOLVED = "resolved"
    REACTIVATED = "reactivated"
    OPPORTUNITY_UNLINKED = "opportunity_unlinked"
    # Sprint 4D-3 (automatic, no audit event):
    DETECTED = "detected"
    REFRESHED = "refreshed"
    AUTO_RESOLVED = "auto_resolved"


class AutoResolveReason(StrEnum):
    EVIDENCE_REMOVED = "evidence_removed"  # an edit/delete removed what the pattern needs
    NO_LONGER_RISING = "no_longer_rising"  # engagement no longer higher than 30 days ago
    SUPERSEDED_AFTER_EXPIRY = "superseded_after_expiry"  # a new episode replaces it
    SUPERSEDED = "superseded"  # facts changed (e.g. Medium -> High): a new signal replaces it
    OPPORTUNITY_CLOSED = "opportunity_closed"  # the deal was won or lost


# The only columns the application may change after a signal is created
# (migration 0011 grants UPDATE on exactly these to revnex_app).
LIFECYCLE_COLUMNS = (
    "status",
    "status_changed_at",
    "status_changed_by_user_id",
    "status_reason",
    "expires_at",
    "opportunity_id",
    "updated_at",
)
# Sprint 4D-3: refreshing a DERIVED pattern signal. Manual rows cannot use
# them (CHECKs: manual evidence must stay '{}', last_observed_at NULL).
REFRESH_COLUMNS = ("evidence", "last_observed_at")

MANUAL_TYPES = tuple(t.value for t in SignalType)
DERIVED_TYPES = (
    "inbound_interest",
    "meeting_momentum",
    "engagement_rising",
    "new_opportunity",
    "opportunity_probability_increased",
    "opportunity_value_increased",
)
PATTERN_TYPES = ("inbound_interest", "meeting_momentum", "engagement_rising")


def _in(column: str, values: tuple[str, ...]) -> str:
    return f"{column} IN ({', '.join(repr(v) for v in values)})"


class BuyingSignal(OrganizationScopedMixin, TimestampMixin, Base):
    __tablename__ = "buying_signals"
    __table_args__ = (
        UniqueConstraint("organization_id", "id"),
        UniqueConstraint("organization_id", "dedup_key"),
        # Deliberate retention policy: a company's signals go with it.
        ForeignKeyConstraint(
            ["organization_id", "company_id"],
            ["companies.organization_id", "companies.id"],
            name="fk_buying_signals_company_same_org",
            ondelete="CASCADE",
        ),
        # No cascade: deleting an opportunity unlinks its signals (service).
        ForeignKeyConstraint(
            ["organization_id", "opportunity_id"],
            ["opportunities.organization_id", "opportunities.id"],
            name="fk_buying_signals_opportunity_same_org",
        ),
        Index(None, "organization_id", "company_id", "status", "observed_at"),
        Index(None, "organization_id", "status", "expires_at"),
        Index(None, "organization_id", "opportunity_id"),
        CheckConstraint(enum_check("source", SignalSource), name="source_valid"),
        # Manual signals use manual types, derived signals rule names (4D-3).
        CheckConstraint(
            f"(source = 'manual' AND {_in('signal_type', MANUAL_TYPES)}) OR "
            f"(source = 'derived' AND {_in('signal_type', DERIVED_TYPES)})",
            name="signal_type_matches_source",
        ),
        CheckConstraint(
            "source <> 'manual' OR last_observed_at IS NULL", name="manual_has_no_last_observed"
        ),
        # At most ONE active derived pattern signal per company and rule.
        Index(
            "uq_buying_signals_active_pattern",
            "organization_id",
            "company_id",
            "signal_type",
            unique=True,
            postgresql_where=text(
                f"source = 'derived' AND status = 'active' AND {_in('signal_type', PATTERN_TYPES)}"
            ),
        ),
        CheckConstraint(enum_check("severity", SignalLevel), name="severity_valid"),
        CheckConstraint(enum_check("confidence", SignalLevel), name="confidence_valid"),
        CheckConstraint(enum_check("status", SignalStatus), name="status_valid"),
        # Manual signals carry no derived data; derived ones always name their model.
        CheckConstraint(
            "source <> 'manual' OR (model_version IS NULL AND dedup_key IS NULL "
            "AND evidence = '{}'::jsonb)",
            name="manual_has_no_derived_data",
        ),
        CheckConstraint(
            "source <> 'derived' OR (model_version IS NOT NULL AND created_by_user_id IS NULL)",
            name="derived_has_model",
        ),
        CheckConstraint("jsonb_typeof(evidence) = 'object'", name="evidence_is_object"),
        CheckConstraint(
            "status = 'active' OR status_changed_at IS NOT NULL", name="closed_has_timestamp"
        ),
        CheckConstraint(
            "evidence_url IS NULL OR evidence_url ~* '^https?://'", name="evidence_url_http"
        ),
        CheckConstraint("char_length(btrim(reason)) > 0", name="reason_not_blank"),
        CheckConstraint(
            "expires_at IS NULL OR expires_at > observed_at", name="expires_after_observed"
        ),
    )

    company_id: Mapped[uuid.UUID]
    opportunity_id: Mapped[uuid.UUID | None]
    source: Mapped[str] = mapped_column(String(10))
    signal_type: Mapped[str] = mapped_column(String(40))
    model_version: Mapped[str | None] = mapped_column(String(40))
    severity: Mapped[str] = mapped_column(String(10))
    confidence: Mapped[str] = mapped_column(String(10))
    status: Mapped[str] = mapped_column(
        String(10), default=SignalStatus.ACTIVE.value, server_default="active"
    )
    reason: Mapped[str] = mapped_column(String(500))
    evidence: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict, server_default="{}")
    evidence_url: Mapped[str | None] = mapped_column(String(2048))
    observed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # Derived pattern signals: the latest qualifying fact (Sprint 4D-3).
    last_observed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    dedup_key: Mapped[str | None] = mapped_column(String(200))
    status_changed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    status_changed_by_user_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL")
    )
    status_reason: Mapped[str | None] = mapped_column(String(500))
    created_by_user_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL")
    )


class BuyingSignalEvent(OrganizationScopedMixin, Base):
    """Append-only history of a signal (runtime role: SELECT and INSERT only)."""

    __tablename__ = "buying_signal_events"
    __table_args__ = (
        ForeignKeyConstraint(
            ["organization_id", "signal_id"],
            ["buying_signals.organization_id", "buying_signals.id"],
            name="fk_buying_signal_events_signal_same_org",
            ondelete="CASCADE",
        ),
        Index(None, "organization_id", "signal_id", "created_at"),
        CheckConstraint(enum_check("event_type", SignalEventType), name="event_type_valid"),
        CheckConstraint(
            f"from_status IS NULL OR {enum_check('from_status', SignalStatus)}",
            name="from_status_valid",
        ),
        CheckConstraint(
            f"to_status IS NULL OR {enum_check('to_status', SignalStatus)}",
            name="to_status_valid",
        ),
        CheckConstraint("jsonb_typeof(details) = 'object'", name="details_is_object"),
    )

    signal_id: Mapped[uuid.UUID]
    event_type: Mapped[str] = mapped_column(String(30))
    from_status: Mapped[str | None] = mapped_column(String(10))
    to_status: Mapped[str | None] = mapped_column(String(10))
    actor_user_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL")
    )
    reason: Mapped[str | None] = mapped_column(String(500))
    details: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict, server_default="{}")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
