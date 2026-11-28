"""Activity request/response contracts."""

import uuid
from datetime import UTC, datetime
from typing import Annotated, Any, Literal

from pydantic import (
    AwareDatetime,
    BaseModel,
    BeforeValidator,
    Field,
    computed_field,
    model_validator,
)

from app.modules.activities.models import (
    DIRECTION_TYPES,
    DURATION_TYPES,
    MAX_DURATION_MINUTES,
    ActivityDirection,
    ActivitySource,
    ActivityType,
)
from app.schemas.common import ReadModel, Text10000


def _strip(value: Any) -> Any:
    return value.strip() if isinstance(value, str) else value


ActivityTitle = Annotated[str, BeforeValidator(_strip), Field(min_length=1, max_length=200)]
Duration = Annotated[int, Field(ge=0, le=MAX_DURATION_MINUTES, description="Minutes")]


def check_type_details(
    activity_type: ActivityType | str,
    direction: ActivityDirection | str | None,
    duration_minutes: int | None,
) -> None:
    """Direction only for calls and emails; duration only for calls and meetings."""
    if direction is not None and activity_type not in DIRECTION_TYPES:
        raise ValueError("direction is only allowed for calls and emails.")
    if duration_minutes is not None and activity_type not in DURATION_TYPES:
        raise ValueError("duration_minutes is only allowed for calls and meetings.")


class _ActivityLinks(BaseModel):
    company_id: uuid.UUID | None = None
    contact_id: uuid.UUID | None = None
    lead_id: uuid.UUID | None = None
    opportunity_id: uuid.UUID | None = None
    owner_user_id: uuid.UUID | None = None


class ActivityCreate(_ActivityLinks):
    """A manually logged activity. ``source`` is always ``manual``; CRM
    activities can never be created through this endpoint.

    If ``company_id`` is omitted it is taken from the linked contact, lead or
    opportunity (when they agree); an explicit one must match them."""

    activity_type: ActivityType
    title: ActivityTitle
    description: Text10000 = None
    # Must carry a timezone (e.g. "2026-11-28T14:30:00+01:00"); stored as UTC.
    # May be in the future: a scheduled call or meeting.
    occurred_at: AwareDatetime
    direction: ActivityDirection | None = None
    duration_minutes: Duration | None = None

    @model_validator(mode="after")
    def _details_fit_type(self) -> "ActivityCreate":
        check_type_details(self.activity_type, self.direction, self.duration_minutes)
        return self


class ActivityUpdate(_ActivityLinks):
    """PATCH: only fields that are sent change; null clears an optional field.
    The combined result (type vs direction/duration, links) is validated in
    the service."""

    activity_type: ActivityType | None = None
    title: ActivityTitle | None = None
    description: Text10000 = None
    occurred_at: AwareDatetime | None = None
    direction: ActivityDirection | None = None
    duration_minutes: Duration | None = None

    @model_validator(mode="after")
    def _required_not_null(self) -> "ActivityUpdate":
        for name in ("activity_type", "title", "occurred_at"):
            if name in self.model_fields_set and getattr(self, name) is None:
                raise ValueError(f"{name} cannot be null.")
        return self


class ActivityRead(ReadModel):
    id: uuid.UUID
    organization_id: uuid.UUID
    activity_type: ActivityType
    title: str
    description: str | None
    occurred_at: datetime
    direction: ActivityDirection | None
    duration_minutes: int | None
    owner_user_id: uuid.UUID | None
    company_id: uuid.UUID | None
    contact_id: uuid.UUID | None
    lead_id: uuid.UUID | None
    opportunity_id: uuid.UUID | None
    source: ActivitySource
    integration_connection_id: uuid.UUID | None
    created_by_user_id: uuid.UUID | None
    updated_by_user_id: uuid.UUID | None
    created_at: datetime
    updated_at: datetime

    @computed_field  # type: ignore[prop-decorator]
    @property
    def is_scheduled(self) -> bool:
        """True while ``occurred_at`` is in the future (planned, not completed)."""
        return self.occurred_at > datetime.now(UTC)


ActivitySort = Literal["-occurred_at", "occurred_at", "-created_at", "created_at"]
