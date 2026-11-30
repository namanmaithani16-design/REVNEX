"""Opportunity request/response contracts."""

import uuid
from datetime import date, datetime
from decimal import Decimal
from typing import Annotated, Any, Literal

from pydantic import AfterValidator, BaseModel, BeforeValidator, Field, model_validator

from app.modules.intelligence.schemas import StoredOpportunityPriorityRead
from app.modules.opportunities.models import OpportunitySource, OpportunityStatus
from app.schemas.common import ReadModel, Text100, Text10000


def _strip(value: Any) -> Any:
    return value.strip() if isinstance(value, str) else value


def _upper(value: Any) -> Any:
    return value.strip().upper() if isinstance(value, str) else value


def _two_places(value: Decimal) -> Decimal:
    # Same representation as the NUMERIC(.., 2) column, so POST and GET agree.
    return value.quantize(Decimal("0.01"))


OpportunityName = Annotated[str, BeforeValidator(_strip), Field(min_length=1, max_length=200)]
Amount = Annotated[
    Decimal, Field(ge=0, max_digits=18, decimal_places=2), AfterValidator(_two_places)
]
Currency = Annotated[
    str, BeforeValidator(_upper), Field(pattern=r"^[A-Z]{3}$", description="ISO 4217, e.g. USD")
]
Probability = Annotated[
    Decimal,
    Field(ge=0, le=100, max_digits=5, decimal_places=2, description="0-100 (%)"),
    AfterValidator(_two_places),
]


class _OpportunityFields(BaseModel):
    company_id: uuid.UUID | None = None
    contact_id: uuid.UUID | None = None
    owner_user_id: uuid.UUID | None = None
    stage: Text100 = None
    pipeline: Text100 = None
    amount: Amount | None = None
    currency: Currency | None = None
    probability: Probability | None = None
    expected_close_date: date | None = None
    actual_close_date: date | None = None
    description: Text10000 = None


class OpportunityCreate(_OpportunityFields):
    """Manual opportunity. ``source`` is always ``manual`` (CRM deals arrive
    through the integration sync, never through this endpoint)."""

    name: OpportunityName
    status: OpportunityStatus = OpportunityStatus.OPEN

    @model_validator(mode="after")
    def _consistent(self) -> "OpportunityCreate":
        check_consistency(
            status=self.status,
            amount=self.amount,
            currency=self.currency,
            actual_close_date=self.actual_close_date,
        )
        return self


class OpportunityUpdate(_OpportunityFields):
    """PATCH: only fields that are sent change; null clears an optional field.
    The combined result is validated in the service."""

    name: OpportunityName | None = None
    status: OpportunityStatus | None = None

    @model_validator(mode="after")
    def _required_not_null(self) -> "OpportunityUpdate":
        for name in ("name", "status"):
            if name in self.model_fields_set and getattr(self, name) is None:
                raise ValueError(f"{name} cannot be null.")
        return self


def check_consistency(
    *,
    status: OpportunityStatus | str,
    amount: Decimal | None,
    currency: str | None,
    actual_close_date: date | None,
) -> None:
    """Rules shared by create and update (the database enforces them too)."""
    if amount is not None and currency is None:
        # A number without a currency cannot be reported honestly.
        raise ValueError("currency is required when amount is set.")
    if status == OpportunityStatus.OPEN and actual_close_date is not None:
        raise ValueError("An open opportunity cannot have an actual_close_date.")


class OpportunityRead(ReadModel):
    id: uuid.UUID
    organization_id: uuid.UUID
    name: str
    company_id: uuid.UUID | None
    contact_id: uuid.UUID | None
    owner_user_id: uuid.UUID | None
    stage: str | None
    pipeline: str | None
    status: OpportunityStatus
    amount: Decimal | None
    currency: str | None
    probability: Decimal | None
    expected_close_date: date | None
    actual_close_date: date | None
    description: str | None
    source: OpportunitySource
    integration_connection_id: uuid.UUID | None
    created_by_user_id: uuid.UUID | None
    # Read-only (Sprint 4D-3): set by the CRM sync / on every change.
    external_created_at: datetime | None
    change_revision: int
    created_at: datetime
    updated_at: datetime


OpportunitySort = Literal[
    "name",
    "-name",
    "created_at",
    "-created_at",
    "updated_at",
    "-updated_at",
    "expected_close_date",
    "-expected_close_date",
    "amount",
    "-amount",
    "priority",  # stored priority ranking (Sprint 4E-3b.3); -priority reverses it
    "-priority",
]


class OpportunityListItem(OpportunityRead):
    """A list item plus its STORED priority (Sprint 4E-3b.3): null for closed
    opportunities and for callers who may not read companies, opportunities
    and signals; check ``priority.freshness`` before trusting it."""

    priority: StoredOpportunityPriorityRead | None = None
