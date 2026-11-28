"""Engagement API contracts."""

import uuid
from datetime import datetime
from typing import Any

from pydantic import BaseModel

from app.modules.engagement.models import EngagementCategory, EngagementStatus, SnapshotTrigger
from app.schemas.common import ReadModel


class FactorRead(BaseModel):
    key: str
    points: float
    max_points: int
    explanation: str
    inputs: dict[str, Any]


class EngagementChange(BaseModel):
    """Compared with the previous DIFFERENT result in the history."""

    previous_status: EngagementStatus
    previous_score: int | None
    previous_category: EngagementCategory | None
    previous_computed_at: datetime
    # Current minus previous points, per factor (only factors that moved).
    factor_deltas: dict[str, float]


class EngagementRead(BaseModel):
    company_id: uuid.UUID
    model_version: str
    status: EngagementStatus
    score: int | None
    category: EngagementCategory | None
    as_of: datetime
    window_start: datetime
    last_activity_at: datetime | None
    factors: list[FactorRead]
    coverage: dict[str, Any]
    reason: str | None
    parameters: dict[str, Any]
    change: EngagementChange | None


class EngagementSnapshotRead(ReadModel):
    id: uuid.UUID
    company_id: uuid.UUID
    model_version: str
    status: EngagementStatus
    score: int | None
    category: EngagementCategory | None
    factors: list[FactorRead]
    coverage: dict[str, Any]
    reason: str | None
    window_start: datetime
    as_of: datetime
    last_activity_at: datetime | None
    trigger: SnapshotTrigger
    computed_at: datetime
