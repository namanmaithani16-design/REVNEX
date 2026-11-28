"""Engagement snapshots: the append-only history of company scores (Sprint 4C).

A snapshot is written only when a company's result CHANGES (status, score or
category), either after one of its activities changed or by the worker's
daily refresh. Rows are never updated or deleted by the application (the
runtime role has SELECT and INSERT only); they disappear only with their
company (ON DELETE CASCADE: derived data). Each row names its
``model_version``, so a future engagement-v2 adds rows beside v1 and never
changes the meaning of history.
"""

import uuid
from datetime import datetime
from enum import StrEnum
from typing import Any

from sqlalchemy import CheckConstraint, DateTime, ForeignKeyConstraint, Index, Integer, String, func
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base, OrganizationScopedMixin, enum_check


class EngagementStatus(StrEnum):
    SCORED = "scored"
    INSUFFICIENT_DATA = "insufficient_data"


class EngagementCategory(StrEnum):
    LOW = "low"
    MEDIUM = "medium"
    HIGH = "high"


class SnapshotTrigger(StrEnum):
    ACTIVITY_CHANGE = "activity_change"
    DAILY_REFRESH = "daily_refresh"


class EngagementSnapshot(OrganizationScopedMixin, Base):
    __tablename__ = "engagement_snapshots"
    __table_args__ = (
        ForeignKeyConstraint(
            ["organization_id", "company_id"],
            ["companies.organization_id", "companies.id"],
            name="fk_engagement_snapshots_company_same_org",
            ondelete="CASCADE",
        ),
        Index(
            "ix_engagement_snapshots_company_latest",
            "organization_id",
            "company_id",
            "model_version",
            "computed_at",
        ),
        CheckConstraint(enum_check("status", EngagementStatus), name="status_valid"),
        CheckConstraint(enum_check("trigger", SnapshotTrigger), name="trigger_valid"),
        CheckConstraint(
            f"category IS NULL OR {enum_check('category', EngagementCategory)}",
            name="category_valid",
        ),
        CheckConstraint("score IS NULL OR (score >= 0 AND score <= 100)", name="score_range"),
        # A score (and category) exactly when the status is "scored".
        CheckConstraint(
            "(status = 'scored') = (score IS NOT NULL AND category IS NOT NULL)",
            name="score_matches_status",
        ),
    )

    company_id: Mapped[uuid.UUID]
    model_version: Mapped[str] = mapped_column(String(40))
    status: Mapped[str] = mapped_column(String(20))
    score: Mapped[int | None] = mapped_column(Integer)
    category: Mapped[str | None] = mapped_column(String(10))
    factors: Mapped[list[dict[str, Any]]] = mapped_column(JSONB, default=list)
    coverage: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict)
    reason: Mapped[str | None] = mapped_column(String(500))
    window_start: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    as_of: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    last_activity_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    trigger: Mapped[str] = mapped_column(String(20))
    computed_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
