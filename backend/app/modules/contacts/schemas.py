"""Contact request/response contracts."""

import uuid
from datetime import datetime
from typing import Annotated, Literal

from pydantic import BaseModel, EmailStr, Field, field_validator, model_validator

from app.modules.contacts.models import ContactLifecycleStage
from app.schemas.common import OptionalPhone, OptionalUrl, ReadModel, RequiredName, Text100, Text150


def _normalize_email(value: str | None) -> str | None:
    return value.strip().lower() if value else None


def _check_linkedin(value: str | None) -> str | None:
    if value is not None and "linkedin.com/" not in value.lower():
        raise ValueError("Must be a linkedin.com URL.")
    return value


class _ContactFields(BaseModel):
    company_id: uuid.UUID | None = None
    email: Annotated[EmailStr, Field(max_length=320)] | None = None
    phone: OptionalPhone = None
    job_title: Text150 = None
    department: Text100 = None
    linkedin_url: OptionalUrl = None
    owner_user_id: uuid.UUID | None = None

    _email = field_validator("email", mode="after")(_normalize_email)
    _linkedin = field_validator("linkedin_url")(_check_linkedin)

    @field_validator("email", mode="before")
    @classmethod
    def _blank_email(cls, value: object) -> object:
        return None if isinstance(value, str) and not value.strip() else value


class ContactCreate(_ContactFields):
    first_name: RequiredName
    last_name: RequiredName
    lifecycle_stage: ContactLifecycleStage = ContactLifecycleStage.LEAD


class ContactUpdate(_ContactFields):
    first_name: RequiredName | None = None
    last_name: RequiredName | None = None
    lifecycle_stage: ContactLifecycleStage | None = None

    @model_validator(mode="after")
    def _required_not_null(self) -> "ContactUpdate":
        for name in ("first_name", "last_name", "lifecycle_stage"):
            if name in self.model_fields_set and getattr(self, name) is None:
                raise ValueError(f"{name} cannot be null.")
        return self


class ContactRead(ReadModel):
    id: uuid.UUID
    organization_id: uuid.UUID
    company_id: uuid.UUID | None
    first_name: str
    last_name: str
    email: str | None
    phone: str | None
    job_title: str | None
    department: str | None
    linkedin_url: str | None
    lifecycle_stage: ContactLifecycleStage
    owner_user_id: uuid.UUID | None
    created_by_user_id: uuid.UUID | None
    created_at: datetime
    updated_at: datetime


ContactSort = Literal[
    "last_name", "-last_name", "created_at", "-created_at", "updated_at", "-updated_at"
]
