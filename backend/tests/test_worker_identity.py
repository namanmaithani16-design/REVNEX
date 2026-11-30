"""The worker's database configuration (Sprint 4E-3b.2b), no database needed."""

import pytest

from app.db.provision import ProvisioningError, worker_credentials
from app.db.worker_identity import WORKER_ROLE, WorkerIdentityError, validate_worker_settings
from tests.conftest import make_settings

API = "postgresql+asyncpg://revnex_app:a-long-enough-password-123@db.example:5432/revnex"
WORKER = f"postgresql+asyncpg://{WORKER_ROLE}:another-long-password-456@db.example:5432/revnex"


def test_a_valid_worker_configuration_passes() -> None:
    settings = make_settings(database_url=API, worker_database_url=WORKER)
    validate_worker_settings(settings)
    assert worker_credentials(settings) == (WORKER_ROLE, "another-long-password-456")


@pytest.mark.parametrize(
    ("worker_url", "message"),
    [
        (None, "WORKER_DATABASE_URL is not set"),
        (  # never the API's login
            "postgresql+asyncpg://revnex_app:a-long-enough-password-123@db.example:5432/revnex",
            f"must connect as '{WORKER_ROLE}'",
        ),
        (
            "postgresql+asyncpg://revnex:owner-password-1234567@db.example:5432/revnex",
            f"must connect as '{WORKER_ROLE}'",
        ),
        (f"postgresql+asyncpg://{WORKER_ROLE}@db.example:5432/revnex", "no password"),
        # What docker-compose renders when POSTGRES_WORKER_PASSWORD is unset: an
        # empty password must be refused, never treated as "no password needed".
        (f"postgresql+asyncpg://{WORKER_ROLE}:@db.example:5432/revnex", "no password"),
        (  # another host
            f"postgresql+asyncpg://{WORKER_ROLE}:another-long-password-456@other.example:5432/revnex",
            "same host, port and database",
        ),
        (  # another port
            f"postgresql+asyncpg://{WORKER_ROLE}:another-long-password-456@db.example:5433/revnex",
            "same host, port and database",
        ),
        (  # another database
            f"postgresql+asyncpg://{WORKER_ROLE}:another-long-password-456@db.example:5432/other",
            "same host, port and database",
        ),
    ],
)
def test_unsafe_worker_configurations_are_refused(worker_url: str | None, message: str) -> None:
    settings = make_settings(database_url=API, worker_database_url=worker_url)
    with pytest.raises(WorkerIdentityError, match=message):
        validate_worker_settings(settings)


def test_errors_never_contain_the_password() -> None:
    other_host = WORKER.replace("db.example", "other.example")
    with pytest.raises(WorkerIdentityError) as caught:
        validate_worker_settings(make_settings(database_url=API, worker_database_url=other_host))
    assert "another-long-password-456" not in str(caught.value)


def test_the_worker_url_is_validated_like_the_others() -> None:
    with pytest.raises(ValueError, match="async driver"):
        make_settings(worker_database_url=f"postgresql://{WORKER_ROLE}:pw@db.example:5432/x")
    settings = make_settings(database_url=API, worker_database_url=WORKER)
    assert "another-long-password-456" not in repr(settings.worker_database_url)  # SecretStr


def test_provisioning_without_a_worker_url_is_unchanged() -> None:
    assert worker_credentials(make_settings(database_url=API)) is None


def test_provisioning_refuses_short_or_wrong_worker_logins() -> None:
    short = f"postgresql+asyncpg://{WORKER_ROLE}:short@db.example:5432/revnex"
    with pytest.raises(ProvisioningError, match="at least 16"):
        worker_credentials(make_settings(database_url=API, worker_database_url=short))
    with pytest.raises(ProvisioningError, match=f"must connect as '{WORKER_ROLE}'"):
        worker_credentials(make_settings(database_url=API, worker_database_url=API))
