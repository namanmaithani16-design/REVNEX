"""Lead request/response contracts, including conversion."""

import uuid
from datetime import datetime
from typing import Annotated, Literal

from pydantic import BaseModel, EmailStr, Field, field_validator, model_validator

from app.modules.companies.schemas import CompanyName, CompanyRead
from app.modules.contacts.schemas import ContactRead
from app.modules.leads.models import LeadRating, LeadSource, LeadStatus
from app.schemas.common import (
    OptionalDomain,
    OptionalPhone,
    OptionalUrl,
    ReadModel,
    RequiredName,
    Text150,
    Text200,
    Text10000,
)

# "converted" is reached only through POST /leads/{id}/convert.
EditableLeadStatus = Literal[
    LeadStatus.NEW, LeadStatus.CONTACTED, LeadStatus.QUALIFIED, LeadStatus.DISQUALIFIED
]


class _LeadFields(BaseModel):
    company_id: uuid.UUID | None = None
    contact_id: uuid.UUID | None = None
    email: Annotated[EmailStr, Field(max_length=320)] | None = None
    phone: OptionalPhone = None
    job_title: Text150 = None
    company_name: Text200 = None
    rating: LeadRating | None = None
    owner_user_id: uuid.UUID | None = None
    notes: Text10000 = None

    @field_validator("email", mode="before")
    @classmethod
    def _blank_email(cls, value: object) -> object:
        return None if isinstance(value, str) and not value.strip() else value

    @field_validator("email", mode="after")
    @classmethod
    def _normalize_email(cls, value: str | None) -> str | None:
        return value.strip().lower() if value else None


class LeadCreate(_LeadFields):
    first_name: RequiredName
    last_name: RequiredName
    source: LeadSource
    status: EditableLeadStatus = LeadStatus.NEW


class LeadUpdate(_LeadFields):
    first_name: RequiredName | None = None
    last_name: RequiredName | None = None
    source: LeadSource | None = None
    status: EditableLeadStatus | None = None

    @model_validator(mode="after")
    def _required_not_null(self) -> "LeadUpdate":
        for name in ("first_name", "last_name", "source", "status"):
            if name in self.model_fields_set and getattr(self, name) is None:
                raise ValueError(f"{name} cannot be null.")
        return self


class LeadRead(ReadModel):
    id: uuid.UUID
    organization_id: uuid.UUID
    company_id: uuid.UUID | None
    contact_id: uuid.UUID | None
    first_name: str
    last_name: str
    email: str | None
    phone: str | None
    job_title: str | None
    company_name: str | None
    source: LeadSource
    status: LeadStatus
    rating: LeadRating | None
    owner_user_id: uuid.UUID | None
    notes: str | None
    created_by_user_id: uuid.UUID | None
    converted_at: datetime | None
    converted_by_user_id: uuid.UUID | None
    created_at: datetime
    updated_at: datetime


class ConversionCompany(BaseModel):
    """A new company to create during conversion."""

    name: CompanyName
    domain: OptionalDomain = None
    website: OptionalUrl = None


class LeadConvertRequest(BaseModel):
    """How to convert the lead. Everything is optional:

    * contact: ``contact_id`` links an existing contact; otherwise a new contact
      is created from the lead. If a contact with the lead's email already
      exists, the API returns 409 with its id instead of creating a duplicate.
    * company: ``company_id`` links an existing company; ``create_company``
      creates one (409 if its domain already exists); with neither, the
      lead's current company (if any) is kept.
    """

    contact_id: uuid.UUID | None = None
    company_id: uuid.UUID | None = None
    create_company: ConversionCompany | None = None

    @model_validator(mode="after")
    def _one_company_choice(self) -> "LeadConvertRequest":
        if self.company_id is not None and self.create_company is not None:
            raise ValueError("Send either company_id or create_company, not both.")
        return self


class LeadConvertResponse(BaseModel):
    lead: LeadRead
    contact: ContactRead
    company: CompanyRead | None
    created_contact: bool
    created_company: bool


LeadSort = Literal[
    "created_at", "-created_at", "updated_at", "-updated_at", "last_name", "-last_name"
]
