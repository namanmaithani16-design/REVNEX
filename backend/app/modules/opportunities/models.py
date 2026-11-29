"""Opportunities: a potential deal with one company (Sprint 4).

An opportunity is "money we might win". It is the single REVNEX model for
deals, whether they were entered by hand (``source = manual``) or come from a
connected CRM (HubSpot deal, Salesforce Opportunity; mapped in Sprint 4A-2
through ``external_record_mappings``, which keeps the external ids).

Revenue rules that the schema helps enforce:

* ``status`` is the business outcome (open / won / lost). ``stage`` is only a
  label (CRM pipelines have their own stage names), so revenue reports never
  guess an outcome from a stage name.
* Amounts are stored with their own ``currency``; reports never add up
  different currencies.
* An open opportunity cannot have an actual close date.
"""

import uuid
from datetime import date, datetime
from decimal import Decimal
from enum import StrEnum

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    Date,
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    Numeric,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base, OrganizationScopedMixin, TimestampMixin, enum_check


class OpportunityStatus(StrEnum):
    OPEN = "open"
    WON = "won"
    LOST = "lost"


class OpportunitySource(StrEnum):
    MANUAL = "manual"  # entered in REVNEX
    HUBSPOT = "hubspot"
    SALESFORCE = "salesforce"


class Opportunity(OrganizationScopedMixin, TimestampMixin, Base):
    __tablename__ = "opportunities"
    __table_args__ = (
        UniqueConstraint("organization_id", "id"),
        # Links can never point into another organization (composite FKs).
        ForeignKeyConstraint(
            ["organization_id", "company_id"],
            ["companies.organization_id", "companies.id"],
            name="fk_opportunities_company_same_org",
        ),
        ForeignKeyConstraint(
            ["organization_id", "contact_id"],
            ["contacts.organization_id", "contacts.id"],
            name="fk_opportunities_contact_same_org",
        ),
        ForeignKeyConstraint(
            ["organization_id", "owner_user_id"],
            ["organization_memberships.organization_id", "organization_memberships.user_id"],
            name="fk_opportunities_owner_is_member",
        ),
        ForeignKeyConstraint(
            ["organization_id", "integration_connection_id"],
            ["integration_connections.organization_id", "integration_connections.id"],
            name="fk_opportunities_connection_same_org",
        ),
        Index(None, "organization_id", "company_id"),
        Index(None, "organization_id", "contact_id"),
        Index(None, "organization_id", "owner_user_id"),
        Index(None, "organization_id", "status"),
        Index(None, "organization_id", "expected_close_date"),
        Index(None, "organization_id", "created_at"),
        CheckConstraint(enum_check("status", OpportunityStatus), name="status_valid"),
        CheckConstraint(enum_check("source", OpportunitySource), name="source_valid"),
        CheckConstraint("amount IS NULL OR amount >= 0", name="amount_positive"),
        CheckConstraint(
            "probability IS NULL OR (probability >= 0 AND probability <= 100)",
            name="probability_range",
        ),
        CheckConstraint("currency IS NULL OR currency ~ '^[A-Z]{3}$'", name="currency_format"),
        CheckConstraint(
            "status <> 'open' OR actual_close_date IS NULL", name="open_has_no_close_date"
        ),
        # CRM-sourced rows always name their connection; manual rows never do.
        CheckConstraint(
            "(source = 'manual') = (integration_connection_id IS NULL)",
            name="source_matches_connection",
        ),
        # Sprint 4D-3: only CRM opportunities carry the CRM's creation time.
        CheckConstraint(
            "source <> 'manual' OR external_created_at IS NULL",
            name="manual_has_no_external_created_at",
        ),
        CheckConstraint("change_revision >= 0", name="change_revision_positive"),
    )

    name: Mapped[str] = mapped_column(String(200))
    company_id: Mapped[uuid.UUID | None]
    contact_id: Mapped[uuid.UUID | None]
    owner_user_id: Mapped[uuid.UUID | None]
    # Free-text stage label (e.g. "Negotiation", or a CRM pipeline stage).
    stage: Mapped[str | None] = mapped_column(String(100))
    # Pipeline the stage belongs to (CRM pipelines; HubSpot stage ids are only
    # unique within a pipeline). A label, like stage (Sprint 4A-2).
    pipeline: Mapped[str | None] = mapped_column(String(100))
    status: Mapped[str] = mapped_column(
        String(10), default=OpportunityStatus.OPEN.value, server_default="open"
    )
    amount: Mapped[Decimal | None] = mapped_column(Numeric(18, 2))
    # ISO 4217. NULL only when the source did not say (some CRM records).
    currency: Mapped[str | None] = mapped_column(String(3))
    # 0-100, as given by a person or the CRM. NULL = unknown (never guessed).
    probability: Mapped[Decimal | None] = mapped_column(Numeric(5, 2))
    expected_close_date: Mapped[date | None] = mapped_column(Date)
    actual_close_date: Mapped[date | None] = mapped_column(Date)
    description: Mapped[str | None] = mapped_column(Text)
    source: Mapped[str] = mapped_column(
        String(30), default=OpportunitySource.MANUAL.value, server_default="manual"
    )
    integration_connection_id: Mapped[uuid.UUID | None]
    created_by_user_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL")
    )
    # When the deal was created IN THE CRM (HubSpot createdate / Salesforce
    # CreatedDate), filled once by the sync; NULL = the CRM did not say (never
    # replaced by REVNEX's import time). Always NULL for manual rows.
    external_created_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # +1 for every applied change (manual edit or CRM merge), under the row
    # lock: a stable identity for "this change" (buying-signal dedup, D1/D13).
    change_revision: Mapped[int] = mapped_column(BigInteger, default=0, server_default="0")
