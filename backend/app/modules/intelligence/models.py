"""Stored priorities (Sprint 4E-3b.1): the current priority-v1 result per entity.

DERIVED data: every row can be rebuilt from companies, opportunities,
activities, signals and engagement snapshots by the deterministic rules in
``rules.py``. Rows are written ONLY through ``store.py`` (plain SQL, so a
savepoint rollback never disturbs the caller's ORM objects), and they
disappear with their company / opportunity / organization (ON DELETE
CASCADE).

* ``company_priorities`` - one row per company.
* ``opportunity_priorities`` - one row per OPEN opportunity: either part of
  its company's group (``company_id`` set; its freshness is the company
  row's) or an orphan without company (its own revisions).
* ``priority_fanout_requests`` - one row per organization and currency:
  "the amount thresholds of this currency changed, re-evaluate the affected
  companies" (processed asynchronously from Sprint 4E-3b.2).

Freshness is never stored: ``store.company_freshness`` /
``store.opportunity_freshness`` (Python) and ``store.company_freshness_sql`` /
``store.opportunity_freshness_sql`` (SQL) derive pending / outdated model /
dirty / expired / current at read time. Ranking columns are the
elements of ``rules.company_sort_key`` / ``rules.opportunity_sort_key``
exactly, so ``ORDER BY`` over them equals the rules' order.

Column-level UPDATE grants (migration 0013): the identity columns below can
never be changed by the application.
"""

import uuid
from datetime import date, datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    Computed,
    Date,
    DateTime,
    Double,
    ForeignKeyConstraint,
    Index,
    Integer,
    Numeric,
    SmallInteger,
    String,
    Text,
    UniqueConstraint,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base, OrganizationScopedMixin, TimestampMixin
from app.modules.intelligence import rules

# The 24-hour maximum validity of a stored result (in addition to the exact
# rule boundaries computed from Sprint 4E-3b.2 on).
MAX_VALIDITY_HOURS = 24


def _array(values: tuple[str, ...]) -> str:
    return "ARRAY[" + ", ".join(repr(v) for v in values) + "]::text[]"


def _label_rank(label: str, rank: str, values: tuple[str, ...]) -> str:
    """The label is one of ``values`` AND its rank is its index there (NULL
    labels are pending rows, covered by ``computed_state``). ``IN`` is needed:
    array_position() of an unknown label is NULL, which a CHECK accepts."""
    listed = ", ".join(repr(v) for v in values)
    return (
        f"{label} IS NULL OR ({label} IN ({listed}) "
        f"AND {rank} = array_position({_array(values)}, {label}::text) - 1)"
    )


def _all_or_none(columns: tuple[str, ...]) -> str:
    return f"num_nulls({', '.join(columns)}) IN (0, {len(columns)})"


def _common_checks() -> tuple[CheckConstraint, ...]:
    """Validity window (24-hour cap), revisions, summary, model, retry state:
    fresh objects per table (a constraint belongs to exactly one table)."""
    return (
        CheckConstraint(
            "evaluated_at IS NULL OR (valid_until > evaluated_at "
            f"AND valid_until <= evaluated_at + interval '{MAX_VALIDITY_HOURS} hours')",
            name="validity_window",
        ),
        CheckConstraint(
            "dirty_revision >= 1 AND computed_revision >= 0 "
            "AND computed_revision <= dirty_revision",
            name="revisions",
        ),
        CheckConstraint(
            "(evaluated_at IS NULL) = (computed_revision = 0)", name="pending_revision"
        ),
        CheckConstraint(
            "summary IS NULL OR jsonb_typeof(summary) = 'object'", name="summary_object"
        ),
        CheckConstraint("char_length(btrim(model_version)) > 0", name="model_version_set"),
        CheckConstraint(
            "failed_attempts >= 0 AND (retry_after IS NULL OR failed_attempts > 0)",
            name="retry_state",
        ),
    )


COMPANY_COMPUTED_COLUMNS = (
    "tier",
    "urgency",
    "importance",
    "confidence",
    "engagement_level",
    "tier_rank",
    "urgency_rank",
    "importance_rank",
    "confidence_rank",
    "engagement_rank",
    "score_missing",
    "neg_score",
    "latest_fact_missing",
    "latest_fact_key",
    "name_casefold",
    "summary",
    "evaluated_at",
    "valid_until",
)
OPPORTUNITY_COMPUTED_COLUMNS = (
    "tier",
    "urgency",
    "importance",
    "confidence",
    "tier_rank",
    "urgency_rank",
    "neg_days_overdue",
    "close_missing",
    "close_key",
    "prob_missing",
    "neg_probability",
    "importance_rank",
    "name_casefold",
    "summary",
    "evaluated_at",
    "valid_until",
)


class _Revisions:
    """Dirty / computed revisions (compare-and-swap) and worker back-off."""

    dirty_revision: Mapped[int] = mapped_column(BigInteger, server_default=text("1"))
    computed_revision: Mapped[int] = mapped_column(BigInteger, server_default=text("0"))
    dirty: Mapped[bool] = mapped_column(
        Boolean, Computed("computed_revision < dirty_revision", persisted=True)
    )
    failed_attempts: Mapped[int] = mapped_column(Integer, server_default=text("0"))
    retry_after: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_error_code: Mapped[str | None] = mapped_column(String(60))


class CompanyPriorityRecord(OrganizationScopedMixin, TimestampMixin, _Revisions, Base):
    __tablename__ = "company_priorities"
    __table_args__ = (
        UniqueConstraint("organization_id", "company_id"),
        ForeignKeyConstraint(
            ["organization_id", "company_id"],
            ["companies.organization_id", "companies.id"],
            name="fk_company_priorities_company_same_org",
            ondelete="CASCADE",
        ),
        CheckConstraint(_all_or_none(COMPANY_COMPUTED_COLUMNS), name="computed_state"),
        CheckConstraint(_label_rank("tier", "tier_rank", rules.TIERS), name="tier_valid"),
        CheckConstraint(
            _label_rank("urgency", "urgency_rank", rules.URGENCY_LEVELS), name="urgency_valid"
        ),
        CheckConstraint(
            _label_rank("importance", "importance_rank", rules.IMPORTANCE_LEVELS),
            name="importance_valid",
        ),
        CheckConstraint(
            _label_rank("confidence", "confidence_rank", rules.CONFIDENCE_LEVELS),
            name="confidence_valid",
        ),
        CheckConstraint(
            _label_rank("engagement_level", "engagement_rank", rules.ENGAGEMENT_LEVELS),
            name="engagement_valid",
        ),
        CheckConstraint(
            "(engagement_score IS NULL OR (engagement_score >= 0 AND engagement_score <= 100)) "
            "AND (evaluated_at IS NULL OR (score_missing = (engagement_score IS NULL) "
            "AND neg_score = -coalesce(engagement_score, 0)))",
            name="score_consistent",
        ),
        CheckConstraint(
            "evaluated_at IS NULL OR (latest_fact_missing = (latest_fact_at IS NULL) "
            "AND (NOT latest_fact_missing OR latest_fact_key = 0))",
            name="latest_fact_consistent",
        ),
        *_common_checks(),
        Index(
            "ix_company_priorities_rank",
            "organization_id",
            "model_version",
            "tier_rank",
            "urgency_rank",
            "importance_rank",
            "confidence_rank",
            "engagement_rank",
            "score_missing",
            "neg_score",
            "latest_fact_missing",
            "latest_fact_key",
            "name_casefold",
            "company_id",
            postgresql_where=text("evaluated_at IS NOT NULL"),
        ),
        Index(
            "ix_company_priorities_organization_id_owner_user_id",
            "organization_id",
            "owner_user_id",
            postgresql_where=text("owner_user_id IS NOT NULL"),
        ),
        Index(
            "ix_company_priorities_valid_until",
            "valid_until",
            postgresql_where=text("evaluated_at IS NOT NULL"),
        ),
        Index(
            "ix_company_priorities_dirty",
            "organization_id",
            "company_id",
            postgresql_where=text("dirty"),
        ),
    )

    company_id: Mapped[uuid.UUID]
    model_version: Mapped[str] = mapped_column(String(40))
    # The company's account owner when evaluated (owner filter; no FK: removing
    # a member clears owners and deletes the membership in one transaction).
    owner_user_id: Mapped[uuid.UUID | None]
    tier: Mapped[str | None] = mapped_column(String(4))
    urgency: Mapped[str | None] = mapped_column(String(5))
    importance: Mapped[str | None] = mapped_column(String(7))
    confidence: Mapped[str | None] = mapped_column(String(6))
    engagement_level: Mapped[str | None] = mapped_column(String(12))
    engagement_score: Mapped[int | None] = mapped_column(SmallInteger)
    tier_rank: Mapped[int | None] = mapped_column(SmallInteger)
    urgency_rank: Mapped[int | None] = mapped_column(SmallInteger)
    importance_rank: Mapped[int | None] = mapped_column(SmallInteger)
    confidence_rank: Mapped[int | None] = mapped_column(SmallInteger)
    engagement_rank: Mapped[int | None] = mapped_column(SmallInteger)
    score_missing: Mapped[bool | None] = mapped_column(Boolean)
    neg_score: Mapped[int | None] = mapped_column(SmallInteger)
    latest_fact_missing: Mapped[bool | None] = mapped_column(Boolean)
    # The SAME float the rules sort on (-timestamp(), 0.0 when missing).
    latest_fact_key: Mapped[float | None] = mapped_column(Double)
    latest_fact_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # Python str.casefold(); "C" collation = UTF-8 byte order = Python's code-point order.
    name_casefold: Mapped[str | None] = mapped_column(Text(collation="C"))
    summary: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    evaluated_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    valid_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class OpportunityPriorityRecord(OrganizationScopedMixin, TimestampMixin, _Revisions, Base):
    __tablename__ = "opportunity_priorities"
    __table_args__ = (
        UniqueConstraint("organization_id", "opportunity_id"),
        ForeignKeyConstraint(
            ["organization_id", "opportunity_id"],
            ["opportunities.organization_id", "opportunities.id"],
            name="fk_opportunity_priorities_opportunity_same_org",
            ondelete="CASCADE",
        ),
        ForeignKeyConstraint(
            ["organization_id", "company_id"],
            ["companies.organization_id", "companies.id"],
            name="fk_opportunity_priorities_company_same_org",
            ondelete="CASCADE",
        ),
        CheckConstraint(_all_or_none(OPPORTUNITY_COMPUTED_COLUMNS), name="computed_state"),
        CheckConstraint(_label_rank("tier", "tier_rank", rules.TIERS), name="tier_valid"),
        CheckConstraint(
            _label_rank("urgency", "urgency_rank", rules.URGENCY_LEVELS), name="urgency_valid"
        ),
        CheckConstraint(
            _label_rank("importance", "importance_rank", rules.IMPORTANCE_LEVELS),
            name="importance_valid",
        ),
        CheckConstraint(
            "confidence IS NULL OR confidence IN ("
            + ", ".join(repr(v) for v in rules.CONFIDENCE_LEVELS)
            + ")",
            name="confidence_valid",
        ),
        CheckConstraint(
            "evaluated_at IS NULL OR (close_missing = (expected_close_date IS NULL) "
            "AND close_key = coalesce(expected_close_date, DATE '-infinity') "
            "AND neg_days_overdue <= 0)",
            name="close_consistent",
        ),
        CheckConstraint(
            "evaluated_at IS NULL OR (prob_missing = (probability IS NULL) "
            "AND neg_probability = -coalesce(probability, 0))",
            name="probability_consistent",
        ),
        # A group row exists only as a computed result and is never dirty on
        # its own (its freshness is its company row's); an orphan has no
        # company revision.
        CheckConstraint(
            "(company_id IS NULL OR (company_revision IS NOT NULL AND evaluated_at IS NOT NULL "
            "AND dirty_revision = computed_revision)) "
            "AND (company_id IS NOT NULL OR company_revision IS NULL)",
            name="group_state",
        ),
        *_common_checks(),
        Index(
            "ix_opportunity_priorities_rank",
            "organization_id",
            "model_version",
            "tier_rank",
            "urgency_rank",
            "neg_days_overdue",
            "close_missing",
            "close_key",
            "prob_missing",
            "neg_probability",
            "importance_rank",
            "name_casefold",
            "opportunity_id",
            postgresql_where=text("evaluated_at IS NOT NULL"),
        ),
        Index(
            "ix_opportunity_priorities_organization_id_company_id", "organization_id", "company_id"
        ),
        Index(
            "ix_opportunity_priorities_valid_until",
            "valid_until",
            postgresql_where=text("evaluated_at IS NOT NULL AND company_id IS NULL"),
        ),
        Index(
            "ix_opportunity_priorities_dirty",
            "organization_id",
            "opportunity_id",
            postgresql_where=text("dirty"),
        ),
    )

    opportunity_id: Mapped[uuid.UUID]
    company_id: Mapped[uuid.UUID | None]  # NULL = orphan (no company)
    company_revision: Mapped[int | None] = mapped_column(BigInteger)
    model_version: Mapped[str] = mapped_column(String(40))
    tier: Mapped[str | None] = mapped_column(String(4))
    urgency: Mapped[str | None] = mapped_column(String(5))
    importance: Mapped[str | None] = mapped_column(String(7))
    confidence: Mapped[str | None] = mapped_column(String(6))
    tier_rank: Mapped[int | None] = mapped_column(SmallInteger)
    urgency_rank: Mapped[int | None] = mapped_column(SmallInteger)
    neg_days_overdue: Mapped[int | None] = mapped_column(Integer)
    close_missing: Mapped[bool | None] = mapped_column(Boolean)
    # The close date, or date.min when missing (asyncpg stores date.min as -infinity).
    close_key: Mapped[date | None] = mapped_column(Date)
    prob_missing: Mapped[bool | None] = mapped_column(Boolean)
    neg_probability: Mapped[Decimal | None] = mapped_column(Numeric(5, 2))
    importance_rank: Mapped[int | None] = mapped_column(SmallInteger)
    name_casefold: Mapped[str | None] = mapped_column(Text(collation="C"))
    expected_close_date: Mapped[date | None] = mapped_column(Date)
    probability: Mapped[Decimal | None] = mapped_column(Numeric(5, 2))
    latest_fact_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    summary: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    evaluated_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    valid_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class PriorityFanoutRequest(OrganizationScopedMixin, TimestampMixin, Base):
    """Pending while ``processed_generation < generation``; every new request
    for the same currency increments ``generation`` (requests coalesce)."""

    __tablename__ = "priority_fanout_requests"
    __table_args__ = (
        UniqueConstraint("organization_id", "currency"),
        CheckConstraint("currency ~ '^[A-Z]{3}$'", name="currency_format"),
        CheckConstraint(
            "generation >= 1 AND processed_generation >= 0 AND processed_generation <= generation",
            name="generations",
        ),
        CheckConstraint(
            "failed_attempts >= 0 AND (retry_after IS NULL OR failed_attempts > 0)",
            name="retry_state",
        ),
        Index(
            "ix_priority_fanout_requests_pending",
            "requested_at",
            postgresql_where=text("processed_generation < generation"),
        ),
    )

    currency: Mapped[str] = mapped_column(String(3))
    generation: Mapped[int] = mapped_column(BigInteger, server_default=text("1"))
    processed_generation: Mapped[int] = mapped_column(BigInteger, server_default=text("0"))
    requested_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=text("now()")
    )
    processed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    failed_attempts: Mapped[int] = mapped_column(Integer, server_default=text("0"))
    retry_after: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


# Columns the application may never UPDATE (column-level grants, migration 0013).
COMPANY_IMMUTABLE = ("id", "organization_id", "company_id", "created_at")
OPPORTUNITY_IMMUTABLE = ("id", "organization_id", "opportunity_id", "created_at")
FANOUT_UPDATABLE = (
    "generation",
    "processed_generation",
    "requested_at",
    "processed_at",
    "failed_attempts",
    "retry_after",
    "updated_at",
)


def updatable_columns(model: type[Base], immutable: tuple[str, ...]) -> tuple[str, ...]:
    """Every column except the immutable ones and the generated ``dirty``."""
    return tuple(
        column.name
        for column in model.__table__.columns
        if column.name not in immutable and column.computed is None
    )
