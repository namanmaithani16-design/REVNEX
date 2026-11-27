"""Environment configuration validation."""

import pytest
from pydantic import ValidationError

from app.core.config import Environment, Settings
from tests.conftest import TEST_JWT_SECRET, UNUSED_DATABASE_URL, make_settings


def test_settings_load_from_environment_variables(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DATABASE_URL", UNUSED_DATABASE_URL)
    monkeypatch.setenv("ENVIRONMENT", "staging")
    monkeypatch.setenv("CORS_ORIGINS", "http://localhost:5173, https://app.revnex.example/")
    monkeypatch.setenv("REDIS_URL", "redis://localhost:6379/0")
    monkeypatch.setenv("JWT_SECRET_KEY", TEST_JWT_SECRET)

    settings = Settings(_env_file=None)  # type: ignore[call-arg]

    assert settings.environment is Environment.STAGING
    assert settings.cors_origins == ["http://localhost:5173", "https://app.revnex.example"]
    assert settings.redis_url is not None
    # Secure defaults apply when not overridden.
    assert settings.auth_cookie_secure is True
    assert settings.email_backend == "disabled"
    assert settings.access_token_ttl_minutes == 15


def test_database_url_is_required() -> None:
    with pytest.raises(ValidationError, match="database_url"):
        Settings(_env_file=None)  # type: ignore[call-arg]


def test_database_url_must_use_asyncpg_driver() -> None:
    with pytest.raises(ValidationError, match="postgresql\\+asyncpg"):
        make_settings(database_url="postgresql://revnex:pw@localhost:5432/revnex")


def test_database_url_must_be_postgres() -> None:
    with pytest.raises(ValidationError):
        make_settings(database_url="mysql+aiomysql://u:p@localhost/db")


def test_invalid_redis_url_rejected() -> None:
    with pytest.raises(ValidationError):
        make_settings(redis_url="http://localhost:6379")


def test_wildcard_cors_rejected() -> None:
    with pytest.raises(ValidationError, match="explicit origins"):
        make_settings(cors_origins=["*"])


def test_debug_forbidden_in_production() -> None:
    with pytest.raises(ValidationError, match="DEBUG"):
        make_settings(environment=Environment.PRODUCTION, debug=True)


def test_sql_echo_forbidden_in_production() -> None:
    with pytest.raises(ValidationError, match="DATABASE_ECHO"):
        make_settings(environment=Environment.PRODUCTION, database_echo=True)


def test_invalid_environment_rejected() -> None:
    with pytest.raises(ValidationError):
        make_settings(environment="prod")


def test_pool_size_bounds_enforced() -> None:
    with pytest.raises(ValidationError):
        make_settings(database_pool_size=0)


def test_secrets_are_masked_in_repr() -> None:
    settings = make_settings(redis_url="redis://:redis-secret@localhost:6379/0")
    rendered = repr(settings) + str(settings.model_dump())
    assert "test-password" not in rendered
    assert "redis-secret" not in rendered


# --- Sprint 2: authentication settings -------------------------------------


def test_jwt_secret_is_required(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DATABASE_URL", UNUSED_DATABASE_URL)
    with pytest.raises(ValidationError, match="jwt_secret_key"):
        Settings(_env_file=None)  # type: ignore[call-arg]


def test_short_jwt_secret_rejected() -> None:
    with pytest.raises(ValidationError, match="jwt_secret_key"):
        make_settings(jwt_secret_key="too-short")


def test_placeholder_jwt_secret_rejected_outside_development() -> None:
    with pytest.raises(ValidationError, match="placeholder"):
        make_settings(
            environment=Environment.STAGING,
            auth_cookie_secure=True,
            password_hash_time_cost=3,
            password_hash_memory_kib=65536,
            email_backend="disabled",
            jwt_secret_key="replace-with-output-of-secrets-token-urlsafe-48",
        )


def test_insecure_cookie_rejected_outside_development() -> None:
    with pytest.raises(ValidationError, match="AUTH_COOKIE_SECURE"):
        make_settings(
            environment=Environment.PRODUCTION,
            auth_cookie_secure=False,
            password_hash_time_cost=3,
            password_hash_memory_kib=65536,
            email_backend="disabled",
        )


def test_dev_outbox_rejected_in_production() -> None:
    with pytest.raises(ValidationError, match="dev_outbox"):
        make_settings(
            environment=Environment.PRODUCTION,
            auth_cookie_secure=True,
            password_hash_time_cost=3,
            password_hash_memory_kib=65536,
            email_backend="dev_outbox",
        )


def test_weak_argon2_cost_only_allowed_in_tests() -> None:
    with pytest.raises(ValidationError, match="OWASP"):
        make_settings(environment=Environment.DEVELOPMENT, password_hash_memory_kib=1024)
    # The same values are accepted when ENVIRONMENT=test.
    assert make_settings(password_hash_memory_kib=1024).password_hash_memory_kib == 1024


def test_jwt_algorithm_must_be_an_hmac_sha2_variant() -> None:
    with pytest.raises(ValidationError):
        make_settings(jwt_algorithm="none")
