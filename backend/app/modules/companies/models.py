"""Companies (accounts) that an organization sells to."""

import uuid
from decimal import Decimal
from enum import StrEnum

from sqlalchemy import (
    CheckConstraint,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    Integer,
    Numeric,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base, OrganizationScopedMixin, TimestampMixin, enum_check


class CompanyLifecycleStage(StrEnum):
    PROSPECT = "prospect"
    CUSTOMER = "customer"
    FORMER_CUSTOMER = "former_customer"


class Company(OrganizationScopedMixin, TimestampMixin, Base):
    __tablename__ = "companies"
    __table_args__ = (
        # Target of the composite foreign keys from contacts/leads: a child row
        # can only point at a company of the SAME organization.
        UniqueConstraint("organization_id", "id"),
        # Domains are unique per organization (not globally). NULLs are
        # distinct in PostgreSQL, so many companies may have no domain.
        UniqueConstraint("organization_id", "domain"),
        # Account owner (optional, Sprint 4): must be a member of the SAME organization.
        ForeignKeyConstraint(
            ["organization_id", "owner_user_id"],
            ["organization_memberships.organization_id", "organization_memberships.user_id"],
            name="fk_companies_owner_is_member",
        ),
        Index(None, "organization_id", "owner_user_id"),
        Index(None, "organization_id", "name"),
        CheckConstraint(enum_check("lifecycle_stage", CompanyLifecycleStage), name="stage_valid"),
        CheckConstraint("employee_count IS NULL OR employee_count >= 0", name="employees_positive"),
        CheckConstraint("annual_revenue IS NULL OR annual_revenue >= 0", name="revenue_positive"),
    )

    name: Mapped[str] = mapped_column(String(200))
    # Normalized: lower-case host name without scheme, "www." or path.
    domain: Mapped[str | None] = mapped_column(String(253))
    website: Mapped[str | None] = mapped_column(String(2048))
    industry: Mapped[str | None] = mapped_column(String(100))
    employee_count: Mapped[int | None] = mapped_column(Integer)
    # Money is never a float. Currency is an ISO 4217 code.
    annual_revenue: Mapped[Decimal | None] = mapped_column(Numeric(18, 2))
    annual_revenue_currency: Mapped[str] = mapped_column(
        String(3), default="USD", server_default="USD"
    )
    country: Mapped[str | None] = mapped_column(String(2))  # ISO 3166-1 alpha-2
    state: Mapped[str | None] = mapped_column(String(100))
    city: Mapped[str | None] = mapped_column(String(100))
    description: Mapped[str | None] = mapped_column(Text)
    linkedin_url: Mapped[str | None] = mapped_column(String(2048))
    lifecycle_stage: Mapped[str] = mapped_column(
        String(30), default=CompanyLifecycleStage.PROSPECT.value, server_default="prospect"
    )
    owner_user_id: Mapped[uuid.UUID | None]
    created_by_user_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL")
    )
