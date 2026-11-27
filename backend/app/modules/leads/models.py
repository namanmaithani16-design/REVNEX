"""Leads: potential sales opportunities, kept separate from contacts.

A lead is "someone who might buy" (often captured before we know much). A
contact is "a person we have a relationship with". Converting a lead links
it to a contact (and optionally a company) without deleting the lead, so the
history of where revenue came from is preserved.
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
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base, OrganizationScopedMixin, TimestampMixin, enum_check


class LeadStatus(StrEnum):
    NEW = "new"
    CONTACTED = "contacted"
    QUALIFIED = "qualified"
    DISQUALIFIED = "disqualified"
    CONVERTED = "converted"


class LeadSource(StrEnum):
    WEBSITE = "website"
    REFERRAL = "referral"
    LINKEDIN = "linkedin"
    OUTBOUND = "outbound"
    EVENT = "event"
    IMPORT = "import"
    OTHER = "other"


class LeadRating(StrEnum):
    HOT = "hot"
    WARM = "warm"
    COLD = "cold"


class Lead(OrganizationScopedMixin, TimestampMixin, Base):
    __tablename__ = "leads"
    __table_args__ = (
        UniqueConstraint("organization_id", "id"),
        ForeignKeyConstraint(
            ["organization_id", "company_id"],
            ["companies.organization_id", "companies.id"],
            name="fk_leads_company_same_org",
        ),
        ForeignKeyConstraint(
            ["organization_id", "contact_id"],
            ["contacts.organization_id", "contacts.id"],
            name="fk_leads_contact_same_org",
        ),
        ForeignKeyConstraint(
            ["organization_id", "owner_user_id"],
            ["organization_memberships.organization_id", "organization_memberships.user_id"],
            name="fk_leads_owner_is_member",
        ),
        Index(None, "organization_id", "status"),
        Index(None, "organization_id", "owner_user_id"),
        Index(None, "organization_id", "created_at"),
        Index(None, "organization_id", "email"),
        CheckConstraint(enum_check("status", LeadStatus), name="status_valid"),
        CheckConstraint(enum_check("source", LeadSource), name="source_valid"),
        CheckConstraint(
            f"rating IS NULL OR {enum_check('rating', LeadRating)}", name="rating_valid"
        ),
        # A converted lead always records when it was converted. (contact_id
        # is not required here: deleting the contact later unlinks it.)
        CheckConstraint(
            "status <> 'converted' OR converted_at IS NOT NULL", name="conversion_recorded"
        ),
    )

    company_id: Mapped[uuid.UUID | None]
    contact_id: Mapped[uuid.UUID | None]
    first_name: Mapped[str] = mapped_column(String(100))
    last_name: Mapped[str] = mapped_column(String(100))
    email: Mapped[str | None] = mapped_column(String(320))
    phone: Mapped[str | None] = mapped_column(String(50))
    job_title: Mapped[str | None] = mapped_column(String(150))
    # Free-text company name captured with the lead, before a Company exists.
    company_name: Mapped[str | None] = mapped_column(String(200))
    source: Mapped[str] = mapped_column(String(30))
    status: Mapped[str] = mapped_column(
        String(30), default=LeadStatus.NEW.value, server_default="new"
    )
    rating: Mapped[str | None] = mapped_column(String(10))
    owner_user_id: Mapped[uuid.UUID | None]
    notes: Mapped[str | None] = mapped_column(Text)
    created_by_user_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL")
    )
    converted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    converted_by_user_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL")
    )
