"""Company request/response contracts."""

import uuid
from datetime import datetime
from decimal import Decimal
from typing import Annotated, Any, Literal

from pydantic import BaseModel, BeforeValidator, Field, field_validator, model_validator

from app.modules.companies.models import CompanyLifecycleStage
from app.modules.intelligence.schemas import StoredCompanyPriorityRead
from app.schemas.common import (
    OptionalCountry,
    OptionalDomain,
    OptionalUrl,
    ReadModel,
    Text100,
    Text5000,
)


def _strip(value: Any) -> Any:
    return value.strip() if isinstance(value, str) else value


def _check_linkedin(value: str | None) -> str | None:
    if value is not None and "linkedin.com/" not in value.lower():
        raise ValueError("Must be a linkedin.com URL.")
    return value


CompanyName = Annotated[str, BeforeValidator(_strip), Field(min_length=1, max_length=200)]
Currency = Annotated[str, Field(pattern=r"^[A-Z]{3}$", description="ISO 4217 code, e.g. USD")]
EmployeeCount = Annotated[int, Field(ge=0, le=10_000_000)]
Revenue = Annotated[Decimal, Field(ge=0, max_digits=18, decimal_places=2)]


class _CompanyFields(BaseModel):
    domain: OptionalDomain = None
    website: OptionalUrl = None
    industry: Text100 = None
    employee_count: EmployeeCount | None = None
    annual_revenue: Revenue | None = None
    country: OptionalCountry = None
    state: Text100 = None
    city: Text100 = None
    description: Text5000 = None
    linkedin_url: OptionalUrl = None
    # Account owner (Sprint 4): an active member of this organization, or null.
    owner_user_id: uuid.UUID | None = None

    _linkedin = field_validator("linkedin_url")(_check_linkedin)

    @field_validator("annual_revenue_currency", mode="before", check_fields=False)
    @classmethod
    def _upper_currency(cls, value: object) -> object:
        return value.strip().upper() if isinstance(value, str) else value


class CompanyCreate(_CompanyFields):
    name: CompanyName
    annual_revenue_currency: Currency = "USD"
    lifecycle_stage: CompanyLifecycleStage = CompanyLifecycleStage.PROSPECT


class CompanyUpdate(_CompanyFields):
    """PATCH: only fields that are sent change; null clears an optional field."""

    name: CompanyName | None = None
    annual_revenue_currency: Currency | None = None
    lifecycle_stage: CompanyLifecycleStage | None = None

    @model_validator(mode="after")
    def _required_not_null(self) -> "CompanyUpdate":
        for name in ("name", "annual_revenue_currency", "lifecycle_stage"):
            if name in self.model_fields_set and getattr(self, name) is None:
                raise ValueError(f"{name} cannot be null.")
        return self


class CompanyRead(ReadModel):
    id: uuid.UUID
    organization_id: uuid.UUID
    name: str
    domain: str | None
    website: str | None
    industry: str | None
    employee_count: int | None
    annual_revenue: Decimal | None
    annual_revenue_currency: str
    country: str | None
    state: str | None
    city: str | None
    description: str | None
    linkedin_url: str | None
    lifecycle_stage: CompanyLifecycleStage
    owner_user_id: uuid.UUID | None
    created_by_user_id: uuid.UUID | None
    created_at: datetime
    updated_at: datetime


class CompanyListItem(CompanyRead):
    """A list item: the company plus its STORED priority (Sprint 4E-3b.3).
    ``priority`` is null unless the caller may read companies, opportunities
    and signals; check ``priority.freshness`` before trusting it."""

    priority: StoredCompanyPriorityRead | None = None


CompanySort = Literal[
    "name",
    "-name",
    "created_at",
    "-created_at",
    "updated_at",
    "-updated_at",
    "priority",  # stored priority ranking (Sprint 4E-3b.3); -priority reverses it
    "-priority",
]
