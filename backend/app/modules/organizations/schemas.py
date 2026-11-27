"""Organization and membership contracts."""

import re
import uuid
from datetime import datetime
from typing import Annotated, Any, Literal

from pydantic import BaseModel, BeforeValidator, EmailStr, Field, field_validator, model_validator

from app.modules.organizations.models import MembershipStatus, OrganizationRole
from app.schemas.common import OptionalCountry, OptionalUrl, ReadModel, Text100, Text2000

CompanySize = Literal["1-10", "11-50", "51-200", "201-500", "501-1000", "1001-5000", "5001+"]

SLUG_PATTERN = r"^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?$"
_TIMEZONE = re.compile(r"^(UTC|[A-Za-z]+(?:/[A-Za-z0-9_+\-]+){1,2})$")


def _strip(value: Any) -> Any:
    return value.strip() if isinstance(value, str) else value


OrgName = Annotated[str, BeforeValidator(_strip), Field(min_length=2, max_length=120)]


def _check_timezone(value: str | None) -> str | None:
    if value is not None and not _TIMEZONE.match(value):
        raise ValueError("Must be an IANA time zone such as 'UTC' or 'Asia/Kolkata'.")
    return value


class _OrganizationFields(BaseModel):
    description: Text2000 = None
    website: OptionalUrl = None
    industry: Text100 = None
    company_size: CompanySize | None = None
    country: OptionalCountry = None
    logo_url: OptionalUrl = None


class OrganizationCreate(_OrganizationFields):
    name: OrgName
    slug: Annotated[str, Field(pattern=SLUG_PATTERN)] | None = None
    timezone: Annotated[str, Field(max_length=64)] = "UTC"

    _tz = field_validator("timezone")(_check_timezone)


class OrganizationUpdate(_OrganizationFields):
    """PATCH: only the fields sent are changed. Send null to clear an optional field."""

    name: OrgName | None = None
    timezone: Annotated[str, Field(max_length=64)] | None = None

    _tz = field_validator("timezone")(_check_timezone)

    @model_validator(mode="after")
    def _required_fields_not_null(self) -> "OrganizationUpdate":
        for name in ("name", "timezone"):
            if name in self.model_fields_set and getattr(self, name) is None:
                raise ValueError(f"{name} cannot be null.")
        return self


class OrganizationRead(ReadModel):
    id: uuid.UUID
    name: str
    slug: str
    description: str | None
    website: str | None
    industry: str | None
    company_size: str | None
    country: str | None
    timezone: str
    logo_url: str | None
    is_active: bool
    created_at: datetime
    updated_at: datetime


class OrganizationMembershipView(BaseModel):
    """An organization as seen by the current user (with their role in it)."""

    organization: OrganizationRead
    membership_id: uuid.UUID
    role: OrganizationRole
    status: MembershipStatus
    permissions: list[str]


class MemberRead(BaseModel):
    membership_id: uuid.UUID
    user_id: uuid.UUID
    email: str
    first_name: str
    last_name: str
    role: OrganizationRole
    status: MembershipStatus
    joined_at: datetime | None
    created_at: datetime


class MemberInvite(BaseModel):
    email: Annotated[EmailStr, Field(max_length=320)]
    role: OrganizationRole = OrganizationRole.MEMBER

    @field_validator("email", mode="after")
    @classmethod
    def _normalize(cls, value: str) -> str:
        return value.strip().lower()


class MembershipUpdate(BaseModel):
    role: OrganizationRole | None = None
    # "invited" cannot be set: only the invited user can accept an invitation.
    status: Literal[MembershipStatus.ACTIVE, MembershipStatus.SUSPENDED] | None = None

    @model_validator(mode="after")
    def _something_to_change(self) -> "MembershipUpdate":
        if self.role is None and self.status is None:
            raise ValueError("Provide a role and/or a status to change.")
        return self


class AuditEventRead(ReadModel):
    id: uuid.UUID
    event_type: str
    actor_user_id: uuid.UUID | None
    resource_type: str | None
    resource_id: uuid.UUID | None
    metadata: dict[str, Any] = Field(validation_alias="event_metadata")
    created_at: datetime
