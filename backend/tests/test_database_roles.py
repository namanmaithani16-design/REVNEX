"""Unit tests for database-role provisioning (no database needed)."""

import base64
import hashlib
import hmac

import pytest

from app.db.provision import (
    APP_ROLE,
    ProvisioningError,
    runtime_credentials,
    scram_sha256_verifier,
)
from tests.conftest import make_settings

GOOD_RUNTIME_URL = f"postgresql+asyncpg://{APP_ROLE}:a-long-enough-password-123@127.0.0.1:1/x_test"


def test_scram_verifier_matches_rfc_7677_construction() -> None:
    salt = b"0123456789abcdef"
    verifier = scram_sha256_verifier("pencil", salt=salt)

    scheme, rest = verifier.split("$", 1)
    iterations_salt, keys = rest.split("$")
    iterations, salt_b64 = iterations_salt.split(":")
    stored_b64, server_b64 = keys.split(":")
    assert scheme == "SCRAM-SHA-256"
    assert iterations == "4096"
    assert base64.b64decode(salt_b64) == salt

    salted = hashlib.pbkdf2_hmac("sha256", b"pencil", salt, 4096)
    client_key = hmac.new(salted, b"Client Key", hashlib.sha256).digest()
    assert base64.b64decode(stored_b64) == hashlib.sha256(client_key).digest()
    server_key = hmac.new(salted, b"Server Key", hashlib.sha256).digest()
    assert base64.b64decode(server_b64) == server_key


def test_scram_verifier_never_contains_the_password_and_is_salted() -> None:
    first = scram_sha256_verifier("my-secret-password-value")
    second = scram_sha256_verifier("my-secret-password-value")
    assert "my-secret-password-value" not in first
    assert first != second  # random salt each time
    assert "'" not in first  # safe inside the quoted ALTER ROLE literal


def test_runtime_credentials_accepts_the_restricted_role() -> None:
    role, password = runtime_credentials(make_settings(database_url=GOOD_RUNTIME_URL))
    assert role == APP_ROLE
    assert password == "a-long-enough-password-123"


@pytest.mark.parametrize(
    ("url", "message"),
    [
        ("postgresql+asyncpg://revnex:a-long-enough-password-1@127.0.0.1:1/x", "restricted role"),
        (f"postgresql+asyncpg://{APP_ROLE}:short@127.0.0.1:1/x", "at least 16"),
        (f"postgresql+asyncpg://{APP_ROLE}@127.0.0.1:1/x", "at least 16"),
    ],
)
def test_runtime_credentials_rejects_unsafe_configuration(url: str, message: str) -> None:
    with pytest.raises(ProvisioningError, match=message):
        runtime_credentials(make_settings(database_url=url))


def test_migration_database_url_is_validated_like_database_url() -> None:
    with pytest.raises(ValueError, match="async driver"):
        make_settings(migration_database_url="postgresql://revnex:pw@127.0.0.1:1/x")
    settings = make_settings(migration_database_url="postgresql+asyncpg://revnex:pw@127.0.0.1:1/x")
    assert settings.migration_database_url is not None
    assert "pw" not in repr(settings.migration_database_url)  # SecretStr
