"""Schemas and helpers shared by every module: pagination, messages, input cleanup."""

import re
from dataclasses import dataclass
from typing import Annotated, Any

from fastapi import Query
from pydantic import AfterValidator, BaseModel, BeforeValidator, ConfigDict, Field

# --- Responses ---------------------------------------------------------------


class Page[T](BaseModel):
    items: list[T]
    total: int = Field(description="Number of matching records across all pages.")
    page: int
    page_size: int


class MessageResponse(BaseModel):
    message: str


class ReadModel(BaseModel):
    """Base for response models built from ORM objects."""

    model_config = ConfigDict(from_attributes=True)


# OpenAPI error documentation shared by organization-scoped endpoints.
ORG_SCOPED_ERRORS: dict[int | str, dict[str, str]] = {
    400: {"description": "X-Organization-ID header missing or invalid"},
    401: {"description": "Not authenticated"},
    403: {"description": "Missing permission or inactive membership"},
    404: {"description": "Not found in this organization"},
}


# --- Pagination --------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class PageParams:
    page: int
    page_size: int

    @property
    def offset(self) -> int:
        return (self.page - 1) * self.page_size


def page_params(
    page: Annotated[int, Query(ge=1, le=100_000, description="1-based page number.")] = 1,
    page_size: Annotated[int, Query(ge=1, le=100, description="Items per page (max 100).")] = 25,
) -> PageParams:
    return PageParams(page=page, page_size=page_size)


def like_pattern(term: str) -> str:
    """Escape LIKE wildcards so user input is matched literally (used with escape='\\')."""
    escaped = term.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    return f"%{escaped}%"


# --- Input normalization -----------------------------------------------------


def _blank_to_none(value: Any) -> Any:
    if isinstance(value, str):
        value = value.strip()
        return value or None
    return value


def _strip(value: Any) -> Any:
    return value.strip() if isinstance(value, str) else value


_URL = re.compile(r"^https?://[^\s/$.?#][^\s]*$", re.IGNORECASE)


def _check_url(value: str | None) -> str | None:
    if value is not None and not _URL.match(value):
        raise ValueError("Must be a valid http:// or https:// URL.")
    return value


_DOMAIN = re.compile(r"^(?=.{1,253}$)([a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,63}$")


def normalize_domain(value: str | None) -> str | None:
    """'https://WWW.Acme.com/about' -> 'acme.com'."""
    if value is None:
        return None
    host = value.strip().lower()
    host = re.sub(r"^[a-z][a-z0-9+.-]*://", "", host)  # scheme
    host = re.split(r"[/?#]", host, maxsplit=1)[0]  # path, query, fragment
    host = host.rsplit("@", 1)[-1].split(":", 1)[0].rstrip(".")  # credentials, port
    host = host.removeprefix("www.")
    if not host:
        return None
    if not _DOMAIN.match(host):
        raise ValueError("Must be a valid domain name, e.g. acme.com.")
    return host


def _check_country(value: str | None) -> str | None:
    if value is None:
        return None
    value = value.upper()
    if not re.fullmatch(r"[A-Z]{2}", value):
        raise ValueError("Must be a two-letter ISO 3166-1 country code, e.g. US or IN.")
    return value


_PHONE = re.compile(r"^\+?[0-9 ()\-.]{5,50}$")


def _check_phone(value: str | None) -> str | None:
    if value is not None and not _PHONE.match(value):
        raise ValueError("Must be a phone number (digits, spaces, + ( ) - . only).")
    return value


# Annotated types used by request schemas.
#
# Optional fields: blank strings become None first, and length limits apply to
# the inner ``str`` only. (A limit on the whole ``str | None`` would crash on
# None instead of accepting it.)
RequiredName = Annotated[str, BeforeValidator(_strip), Field(min_length=1, max_length=100)]


Text100 = Annotated[Annotated[str, Field(max_length=100)] | None, BeforeValidator(_blank_to_none)]
Text150 = Annotated[Annotated[str, Field(max_length=150)] | None, BeforeValidator(_blank_to_none)]
Text200 = Annotated[Annotated[str, Field(max_length=200)] | None, BeforeValidator(_blank_to_none)]
Text2000 = Annotated[Annotated[str, Field(max_length=2000)] | None, BeforeValidator(_blank_to_none)]
Text5000 = Annotated[Annotated[str, Field(max_length=5000)] | None, BeforeValidator(_blank_to_none)]
Text10000 = Annotated[
    Annotated[str, Field(max_length=10_000)] | None, BeforeValidator(_blank_to_none)
]
OptionalUrl = Annotated[
    Annotated[str, Field(max_length=2048), AfterValidator(_check_url)] | None,
    BeforeValidator(_blank_to_none),
]
OptionalDomain = Annotated[
    Annotated[str, Field(max_length=2048), AfterValidator(normalize_domain)] | None,
    BeforeValidator(_blank_to_none),
]
OptionalCountry = Annotated[
    Annotated[str, AfterValidator(_check_country)] | None, BeforeValidator(_blank_to_none)
]
OptionalPhone = Annotated[
    Annotated[str, AfterValidator(_check_phone)] | None, BeforeValidator(_blank_to_none)
]
