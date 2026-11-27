"""Contacts: individual people, optionally linked to a company."""

import uuid
from enum import StrEnum

from sqlalchemy import (
    CheckConstraint,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    String,
    UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base, OrganizationScopedMixin, TimestampMixin, enum_check


class ContactLifecycleStage(StrEnum):
    LEAD = "lead"
    PROSPECT = "prospect"
    CUSTOMER = "customer"
    FORMER_CUSTOMER = "former_customer"


class Contact(OrganizationScopedMixin, TimestampMixin, Base):
    __tablename__ = "contacts"
    __table_args__ = (
        UniqueConstraint("organization_id", "id"),
        # One contact per email address inside an organization.
        UniqueConstraint("organization_id", "email"),
        # Tenant-safe links, enforced by PostgreSQL itself: the company must
        # belong to the same organization, and the owner must be a member of
        # it. (If company_id / owner_user_id is NULL the check is skipped.)
        ForeignKeyConstraint(
            ["organization_id", "company_id"],
            ["companies.organization_id", "companies.id"],
            name="fk_contacts_company_same_org",
        ),
        ForeignKeyConstraint(
            ["organization_id", "owner_user_id"],
            ["organization_memberships.organization_id", "organization_memberships.user_id"],
            name="fk_contacts_owner_is_member",
        ),
        Index(None, "organization_id", "company_id"),
        Index(None, "organization_id", "owner_user_id"),
        Index(None, "organization_id", "last_name", "first_name"),
        CheckConstraint(enum_check("lifecycle_stage", ContactLifecycleStage), name="stage_valid"),
    )

    company_id: Mapped[uuid.UUID | None]
    first_name: Mapped[str] = mapped_column(String(100))
    last_name: Mapped[str] = mapped_column(String(100))
    email: Mapped[str | None] = mapped_column(String(320))  # normalized lower-case
    phone: Mapped[str | None] = mapped_column(String(50))
    job_title: Mapped[str | None] = mapped_column(String(150))
    department: Mapped[str | None] = mapped_column(String(100))
    linkedin_url: Mapped[str | None] = mapped_column(String(2048))
    lifecycle_stage: Mapped[str] = mapped_column(
        String(30), default=ContactLifecycleStage.LEAD.value, server_default="lead"
    )
    owner_user_id: Mapped[uuid.UUID | None]
    created_by_user_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL")
    )
