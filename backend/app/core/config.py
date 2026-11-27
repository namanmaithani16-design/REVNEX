"""Environment-based application configuration.

All settings come from environment variables (or a local ``.env`` file in
development). Values are validated once at startup so that a misconfigured
deployment fails fast instead of misbehaving later.
"""

from enum import StrEnum
from functools import lru_cache
from typing import Annotated, Literal, Self

from pydantic import (
    AnyHttpUrl,
    Field,
    PostgresDsn,
    RedisDsn,
    SecretStr,
    field_validator,
    model_validator,
)
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict

from app import __version__

# OWASP Password Storage Cheat Sheet minimum for Argon2id.
_OWASP_MIN_MEMORY_KIB = 19456
_OWASP_MIN_TIME_COST = 2


class Environment(StrEnum):
    DEVELOPMENT = "development"
    TEST = "test"
    STAGING = "staging"
    PRODUCTION = "production"


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=False,
    )

    # --- Application -------------------------------------------------------
    app_name: str = "REVNEX"
    app_description: str = "AI-Powered GTM Revenue Intelligence Platform"
    app_version: str = __version__
    environment: Environment = Environment.DEVELOPMENT
    debug: bool = False
    api_v1_prefix: str = "/api/v1"
    docs_enabled: bool = True

    # --- Logging -----------------------------------------------------------
    log_level: Literal["DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"] = "INFO"
    log_format: Literal["json", "console"] = "json"

    # --- CORS --------------------------------------------------------------
    # Comma-separated list in the environment, e.g.
    # CORS_ORIGINS=http://localhost:5173,https://app.example.com
    cors_origins: Annotated[list[str], NoDecode] = Field(default_factory=list)

    # --- PostgreSQL --------------------------------------------------------
    # Wrapped in SecretStr so the password is never printed by accident.
    # DATABASE_URL is the API's RUNTIME login: the restricted role
    # ``revnex_app`` (no superuser, no DDL, subject to Row-Level Security).
    # The API refuses to use a privileged role (see app/db/session.py).
    database_url: SecretStr
    # The database OWNER, used only by Alembic and `python -m app.db.provision`.
    # Never given to the running API.
    migration_database_url: SecretStr | None = None
    database_pool_size: int = Field(default=5, ge=1, le=100)
    database_max_overflow: int = Field(default=10, ge=0, le=100)
    database_pool_timeout_seconds: float = Field(default=30.0, gt=0)
    database_connect_timeout_seconds: float = Field(default=5.0, gt=0)
    database_echo: bool = False

    # --- Redis -------------------------------------------------------------
    # Optional. When set, the app connects and /health/ready requires Redis.
    # Caching / queues build on it in later sprints.
    redis_url: SecretStr | None = None
    redis_connect_timeout_seconds: float = Field(default=2.0, gt=0)

    # --- Readiness ---------------------------------------------------------
    readiness_timeout_seconds: float = Field(default=3.0, gt=0, le=30)

    # --- Authentication: JWT access tokens ----------------------------------
    # Required, no fallback. Generate with:
    #   python -c "import secrets; print(secrets.token_urlsafe(48))"
    jwt_secret_key: SecretStr = Field(min_length=32)
    jwt_algorithm: Literal["HS256", "HS384", "HS512"] = "HS256"
    jwt_issuer: str = "revnex"
    jwt_audience: str = "revnex-api"
    access_token_ttl_minutes: int = Field(default=15, ge=1, le=60)

    # --- Authentication: refresh tokens / sessions --------------------------
    refresh_token_ttl_days: int = Field(default=14, ge=1, le=90)
    # A login session can be refreshed for at most this long, then the user
    # must sign in again even if they were active the whole time.
    session_max_age_days: int = Field(default=30, ge=1, le=365)
    # Secure=true means the browser only sends the cookie over HTTPS. Must be
    # true outside local development.
    auth_cookie_secure: bool = True
    auth_cookie_samesite: Literal["strict", "lax"] = "strict"

    # --- Passwords -----------------------------------------------------------
    # Argon2id cost parameters. Defaults follow the argon2-cffi / RFC 9106
    # low-memory profile. Values below OWASP's floor are only allowed in tests.
    password_hash_time_cost: int = Field(default=3, ge=1, le=10)
    password_hash_memory_kib: int = Field(default=65536, ge=1024, le=1048576)
    password_hash_parallelism: int = Field(default=4, ge=1, le=16)
    password_reset_ttl_minutes: int = Field(default=30, ge=5, le=1440)

    # --- Email ---------------------------------------------------------------
    # "disabled": no email is sent (and the API says so honestly).
    # "dev_outbox": messages are kept in memory and readable at
    #               GET /api/v1/dev/outbox. Development/test only.
    email_backend: Literal["disabled", "dev_outbox"] = "disabled"
    # Used to build links in emails (e.g. the password-reset page).
    frontend_base_url: AnyHttpUrl = AnyHttpUrl("http://localhost:5173")

    # --- Rate limiting (sensitive auth endpoints) ---------------------------
    auth_rate_limit_attempts: int = Field(default=10, ge=1, le=10000)
    auth_rate_limit_window_seconds: int = Field(default=300, ge=1, le=86400)

    # Failed sign-ins per account before it is temporarily throttled (429),
    # counted per email address whether or not the account exists.
    login_failure_limit: int = Field(default=5, ge=1, le=10000)
    login_failure_window_seconds: int = Field(default=900, ge=60, le=86400)

    # --- Expired session / token cleanup (python -m app.modules.identity.cleanup)
    # Ended sessions and used/expired tokens are kept this long (forensics,
    # reuse detection), then deleted in batches.
    auth_cleanup_retention_days: int = Field(default=7, ge=0, le=365)
    auth_cleanup_batch_size: int = Field(default=1000, ge=1, le=50000)

    @field_validator("cors_origins", mode="before")
    @classmethod
    def _split_cors_origins(cls, value: object) -> object:
        if isinstance(value, str):
            return [origin.strip().rstrip("/") for origin in value.split(",") if origin.strip()]
        return value

    @field_validator("database_url", "migration_database_url")
    @classmethod
    def _validate_database_url(cls, value: SecretStr | None) -> SecretStr | None:
        if value is None:
            return None
        raw = value.get_secret_value()
        PostgresDsn(raw)  # raises a ValidationError if it is not a valid PostgreSQL URL
        if not raw.startswith("postgresql+asyncpg://"):
            raise ValueError(
                "DATABASE_URL must use the async driver: postgresql+asyncpg://user:pass@host:port/db"
            )
        return value

    @field_validator("redis_url")
    @classmethod
    def _validate_redis_url(cls, value: SecretStr | None) -> SecretStr | None:
        if value is not None:
            RedisDsn(value.get_secret_value())
        return value

    @model_validator(mode="after")
    def _enforce_secure_defaults(self) -> Self:
        if "*" in self.cors_origins:
            raise ValueError(
                "CORS_ORIGINS must list explicit origins; '*' is not allowed "
                "because the API allows credentialed requests."
            )
        if self.environment is Environment.PRODUCTION:
            if self.debug:
                raise ValueError("DEBUG must be false in production.")
            if self.database_echo:
                raise ValueError("DATABASE_ECHO must be false in production (it logs SQL).")
        local = self.environment in (Environment.DEVELOPMENT, Environment.TEST)
        if not local:
            if not self.auth_cookie_secure:
                raise ValueError("AUTH_COOKIE_SECURE must be true outside development/test.")
            if self.jwt_secret_key.get_secret_value().startswith("replace-with"):
                raise ValueError("JWT_SECRET_KEY is still the placeholder from .env.example.")
        if self.email_backend == "dev_outbox" and not local:
            raise ValueError("EMAIL_BACKEND=dev_outbox is only allowed in development/test.")
        if self.environment is not Environment.TEST and (
            self.password_hash_memory_kib < _OWASP_MIN_MEMORY_KIB
            or self.password_hash_time_cost < _OWASP_MIN_TIME_COST
        ):
            raise ValueError(
                "Argon2 cost is below the OWASP minimum (19 MiB memory, time cost 2); "
                "weaker values are only allowed when ENVIRONMENT=test."
            )
        return self

    @property
    def is_production(self) -> bool:
        return self.environment is Environment.PRODUCTION


@lru_cache
def get_settings() -> Settings:
    """Return the process-wide settings (loaded and validated once)."""
    return Settings()  # required values (e.g. DATABASE_URL) come from the environment
