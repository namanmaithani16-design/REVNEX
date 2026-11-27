"""Input normalization and validation (no database)."""

import pytest
from pydantic import SecretStr, ValidationError

from app.core.rate_limit import InMemoryRateLimiter
from app.modules.audit.service import _check_metadata
from app.modules.companies.schemas import CompanyCreate, CompanyUpdate
from app.modules.identity.schemas import LoginRequest, RegisterRequest, check_password_policy
from app.modules.leads.schemas import LeadConvertRequest, LeadCreate, LeadUpdate
from app.modules.organizations.service import slugify
from app.schemas.common import like_pattern, normalize_domain


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("acme.com", "acme.com"),
        ("ACME.com", "acme.com"),
        ("https://www.acme.com/about?x=1", "acme.com"),
        ("http://sub.acme.co.uk:8080/", "sub.acme.co.uk"),
        ("  www.Acme.io.  ", "acme.io"),
        ("", None),
    ],
)
def test_normalize_domain(raw: str, expected: str | None) -> None:
    assert normalize_domain(raw) == expected


@pytest.mark.parametrize("raw", ["not a domain", "acme", "-acme.com", "acme..com"])
def test_invalid_domains_rejected(raw: str) -> None:
    with pytest.raises(ValueError):
        normalize_domain(raw)


def test_email_is_normalized_to_lower_case() -> None:
    request = LoginRequest(email="  Ada.Lovelace@Example.COM ", password=SecretStr("x"))
    assert request.email == "ada.lovelace@example.com"


@pytest.mark.parametrize(
    "password",
    ["short", "aaaaaaaaaaaa", "          ", "x" * 129],
    ids=["short", "same", "blank", "long"],
)
def test_weak_passwords_rejected(password: str) -> None:
    with pytest.raises(ValueError):
        check_password_policy(SecretStr(password))


def test_good_password_accepted_and_masked() -> None:
    request = RegisterRequest(
        email="a@example.com",
        password=SecretStr("a long passphrase 42"),
        first_name="Ada",
        last_name="Lovelace",
        organization_name="Analytical Engines",
    )
    assert "a long passphrase" not in repr(request)


def test_company_input_is_cleaned() -> None:
    company = CompanyCreate(
        name="  Acme  ", domain="https://www.ACME.com/", country="us", website="", industry="  "
    )
    assert company.name == "Acme"
    assert company.domain == "acme.com"
    assert company.country == "US"
    assert company.website is None
    assert company.industry is None


@pytest.mark.parametrize(
    "fields",
    [
        {"employee_count": -1},
        {"annual_revenue": "-5"},
        {"annual_revenue": "1.234"},
        {"website": "ftp://acme.com"},
        {"linkedin_url": "https://example.com/acme"},
        {"country": "USA"},
        {"annual_revenue_currency": "dollars"},
    ],
)
def test_invalid_company_fields_rejected(fields: dict[str, object]) -> None:
    with pytest.raises(ValidationError):
        CompanyCreate(name="Acme", **fields)  # type: ignore[arg-type]


def test_patch_cannot_null_required_fields() -> None:
    with pytest.raises(ValidationError, match="name cannot be null"):
        CompanyUpdate(name=None)
    with pytest.raises(ValidationError, match="status cannot be null"):
        LeadUpdate(status=None)


def test_lead_cannot_be_created_or_patched_as_converted() -> None:
    with pytest.raises(ValidationError):
        LeadCreate(first_name="A", last_name="B", source="website", status="converted")  # type: ignore[arg-type]
    with pytest.raises(ValidationError):
        LeadUpdate(status="converted")  # type: ignore[arg-type]


def test_conversion_cannot_both_link_and_create_a_company() -> None:
    with pytest.raises(ValidationError, match="not both"):
        LeadConvertRequest(
            company_id="00000000-0000-0000-0000-000000000001",  # type: ignore[arg-type]
            create_company={"name": "Acme"},  # type: ignore[arg-type]
        )


def test_like_pattern_escapes_wildcards() -> None:
    assert like_pattern("50%_off\\") == "%50\\%\\_off\\\\%"


@pytest.mark.parametrize(
    ("name", "slug"), [("Acme Inc.", "acme-inc"), ("  ¡Hola!  ", "hola"), ("!!!", "org")]
)
def test_slugify(name: str, slug: str) -> None:
    assert slugify(name) == slug


def test_audit_metadata_refuses_secrets() -> None:
    for key in ("password", "new_password", "refresh_token", "api_secret", "password_hash"):
        with pytest.raises(ValueError, match="sensitive"):
            _check_metadata({key: "x"})
    assert _check_metadata({"changed_fields": ["name"]}) == {"changed_fields": ["name"]}


async def test_in_memory_rate_limiter_blocks_after_limit() -> None:
    limiter = InMemoryRateLimiter()
    results = [await limiter.hit("login:1.2.3.4", limit=3, window_seconds=60) for _ in range(4)]
    assert results[:3] == [None, None, None]
    assert results[3] is not None and 0 < results[3] <= 61
    # Different keys are counted separately.
    assert await limiter.hit("login:5.6.7.8", limit=3, window_seconds=60) is None


@pytest.mark.parametrize("value", [None, "", "   "])
def test_optional_fields_accept_null_and_blank(value: str | None) -> None:
    """Regression: length limits on optional fields must not crash on None."""
    company = CompanyCreate(
        name="Acme", website=value, domain=value, industry=value, description=value
    )
    assert company.website is None and company.domain is None and company.industry is None
    lead = LeadCreate(first_name="A", last_name="B", source="website", email=value, notes=value)  # type: ignore[arg-type]
    assert lead.email is None and lead.notes is None
