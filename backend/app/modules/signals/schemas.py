"""Buying signal API contracts (Sprint 4D-2).

Requests reject unknown fields (``extra="forbid"``): a client can never set
``source``, ``model_version``, ``evidence``, ``dedup_key`` or ``status``.
The server always creates MANUAL signals here.
"""

import uuid
from datetime import UTC, datetime, timedelta
from typing import Annotated, Any, Literal

from pydantic import AwareDatetime, BaseModel, BeforeValidator, ConfigDict, Field, model_validator

from app.modules.signals.models import (
    SignalEventType,
    SignalLevel,
    SignalSource,
    SignalStatus,
    SignalType,
)
from app.schemas.common import OptionalUrl, ReadModel

# A manual signal stays active this long unless the user chooses otherwise.
DEFAULT_EXPIRY = timedelta(days=90)
# Tolerated clock difference for "observed now" sent by a browser.
CLOCK_SKEW = timedelta(minutes=5)


def _strip(value: Any) -> Any:
    return value.strip() if isinstance(value, str) else value


def _blank_to_none(value: Any) -> Any:
    if isinstance(value, str):
        value = value.strip()
        return value or None
    return value


Reason = Annotated[str, BeforeValidator(_strip), Field(min_length=1, max_length=500)]
OptionalReason = Annotated[
    Annotated[str, Field(max_length=500)] | None, BeforeValidator(_blank_to_none)
]
EffectiveStatus = Literal["active", "expired", "dismissed", "resolved"]
StatusFilter = Literal["active", "expired", "dismissed", "resolved", "all"]


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class SignalCreate(_Strict):
    signal_type: SignalType
    reason: Reason
    severity: SignalLevel = SignalLevel.MEDIUM
    confidence: SignalLevel = SignalLevel.MEDIUM
    observed_at: AwareDatetime | None = Field(
        default=None, description="When it happened (default: now). Not in the future."
    )
    evidence_url: OptionalUrl = None
    opportunity_id: uuid.UUID | None = None
    expires_at: AwareDatetime | None = Field(
        default=None, description="Default: 90 days from now. After now and observed_at."
    )

    @model_validator(mode="after")
    def _times(self) -> "SignalCreate":
        now = datetime.now(UTC)
        if self.observed_at is not None and self.observed_at > now + CLOCK_SKEW:
            raise ValueError("observed_at cannot be in the future.")
        if self.expires_at is not None:
            if self.expires_at <= now:
                raise ValueError("expires_at must be in the future.")
            if self.observed_at is not None and self.expires_at <= self.observed_at:
                raise ValueError("expires_at must be after observed_at.")
        return self


class SignalAction(_Strict):
    """Body of dismiss / resolve: an optional reason, nothing else."""

    reason: OptionalReason = None


class SignalReactivate(SignalAction):
    expires_at: AwareDatetime | None = Field(
        default=None, description="New expiry (default: 90 days from now). Must be in the future."
    )

    @model_validator(mode="after")
    def _future(self) -> "SignalReactivate":
        if self.expires_at is not None and self.expires_at <= datetime.now(UTC):
            raise ValueError("expires_at must be in the future.")
        return self


class SignalRead(ReadModel):
    id: uuid.UUID
    organization_id: uuid.UUID
    company_id: uuid.UUID
    company_name: str
    opportunity_id: uuid.UUID | None
    opportunity_name: str | None
    source: SignalSource
    signal_type: str
    model_version: str | None
    severity: SignalLevel
    confidence: SignalLevel
    status: SignalStatus
    effective_status: EffectiveStatus
    is_expired: bool
    reason: str
    evidence: dict[str, Any]
    evidence_url: str | None
    observed_at: datetime
    expires_at: datetime | None
    # Derived pattern signals: latest qualifying fact (Sprint 4D-3); null for manual.
    last_observed_at: datetime | None
    status_changed_at: datetime | None
    status_changed_by_user_id: uuid.UUID | None
    status_reason: str | None
    created_by_user_id: uuid.UUID | None
    created_at: datetime
    updated_at: datetime


class SignalEventRead(ReadModel):
    id: uuid.UUID
    signal_id: uuid.UUID
    event_type: SignalEventType
    from_status: SignalStatus | None
    to_status: SignalStatus | None
    actor_user_id: uuid.UUID | None
    reason: str | None
    details: dict[str, Any]
    created_at: datetime
