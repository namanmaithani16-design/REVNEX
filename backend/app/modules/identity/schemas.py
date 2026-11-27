"""Request/response contracts for authentication and the current user.

Passwords are ``SecretStr``: they print as '**********', so they cannot leak
through logs, tracebacks or reprs by accident.
"""

import uuid
from datetime import datetime
from typing import Annotated, Literal

from pydantic import BaseModel, EmailStr, Field, SecretStr, field_validator

from app.core.email import EmailDelivery
from app.schemas.common import ReadModel, RequiredName

PASSWORD_MIN_LENGTH = 10
PASSWORD_MAX_LENGTH = 128


def normalize_email(value: str) -> str:
    """One canonical form per address: trimmed and lower-cased."""
    return value.strip().lower()


def check_password_policy(password: SecretStr) -> SecretStr:
    """NIST SP 800-63B style: length matters most; no arbitrary composition rules."""
    raw = password.get_secret_value()
    if len(raw) < PASSWORD_MIN_LENGTH:
        raise ValueError(f"Password must be at least {PASSWORD_MIN_LENGTH} characters long.")
    if len(raw) > PASSWORD_MAX_LENGTH:
        raise ValueError(f"Password must be at most {PASSWORD_MAX_LENGTH} characters long.")
    if raw.strip() == "" or len(set(raw)) < 4:
        raise ValueError("Password is too simple; use a longer phrase with varied characters.")
    return password


NormalizedEmail = Annotated[EmailStr, Field(max_length=320)]


class _EmailInput(BaseModel):
    email: NormalizedEmail

    @field_validator("email", mode="after")
    @classmethod
    def _normalize(cls, value: str) -> str:
        return normalize_email(value)


class RegisterRequest(_EmailInput):
    password: SecretStr
    first_name: RequiredName
    last_name: RequiredName
    organization_name: Annotated[str, Field(min_length=2, max_length=120)]

    @field_validator("password")
    @classmethod
    def _password_policy(cls, value: SecretStr) -> SecretStr:
        return check_password_policy(value)

    @field_validator("organization_name", mode="before")
    @classmethod
    def _strip_org(cls, value: object) -> object:
        return value.strip() if isinstance(value, str) else value


class LoginRequest(_EmailInput):
    # No policy check on login: just compare with the stored hash.
    password: Annotated[SecretStr, Field(max_length=PASSWORD_MAX_LENGTH)]


class ForgotPasswordRequest(_EmailInput):
    pass


class ResetPasswordRequest(BaseModel):
    token: Annotated[str, Field(min_length=20, max_length=200)]
    new_password: SecretStr

    @field_validator("new_password")
    @classmethod
    def _password_policy(cls, value: SecretStr) -> SecretStr:
        return check_password_policy(value)


class ChangePasswordRequest(BaseModel):
    current_password: Annotated[SecretStr, Field(max_length=PASSWORD_MAX_LENGTH)]
    new_password: SecretStr

    @field_validator("new_password")
    @classmethod
    def _password_policy(cls, value: SecretStr) -> SecretStr:
        return check_password_policy(value)


class UserRead(ReadModel):
    """Public view of a user. Never includes password_hash."""

    id: uuid.UUID
    email: str
    first_name: str
    last_name: str
    is_active: bool
    is_verified: bool
    created_at: datetime
    last_login_at: datetime | None


class AuthTokenResponse(BaseModel):
    """Returned by register/login/refresh. The refresh token is NOT in the body:
    it is set as an HttpOnly cookie that JavaScript cannot read."""

    access_token: str
    token_type: Literal["bearer"] = "bearer"  # noqa: S105 - OAuth2 token type
    expires_in: int = Field(description="Access-token lifetime in seconds.")
    user: UserRead


class ForgotPasswordResponse(BaseModel):
    message: str
    # Tells the UI honestly whether an email could have been sent at all.
    # It is the same for every address, so it does not reveal which exist.
    delivery: EmailDelivery


class MembershipSummary(BaseModel):
    membership_id: uuid.UUID
    organization_id: uuid.UUID
    organization_name: str
    organization_slug: str
    role: str
    status: str
    permissions: list[str] = Field(
        description="What this role may do. For UI hints only; the API enforces it."
    )


class MeResponse(BaseModel):
    user: UserRead
    memberships: list[MembershipSummary]


class SessionRead(BaseModel):
    """One signed-in device. Never includes tokens."""

    id: uuid.UUID
    created_at: datetime
    last_used_at: datetime | None
    expires_at: datetime
    user_agent: str | None
    current: bool = Field(description="True for the session making this request")


class RevokeSessionsResponse(BaseModel):
    revoked: int
