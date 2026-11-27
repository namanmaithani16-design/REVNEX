"""Give the restricted runtime role its login password.

    python -m app.db.provision

Run it after ``alembic upgrade head`` (which creates the role without a
password). It connects with MIGRATION_DATABASE_URL (the owner), reads the
runtime role's name and password from DATABASE_URL, and runs
``ALTER ROLE revnex_app LOGIN PASSWORD '<SCRAM verifier>'``.

The password is hashed (SCRAM-SHA-256) *here*, so the plain password is never
sent to PostgreSQL and cannot appear in its logs. Safe to run repeatedly.
Finally it connects as the runtime role and verifies it is NOT privileged.
"""

import asyncio
import base64
import hashlib
import hmac
import secrets
import sys

from sqlalchemy import make_url, pool, text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import create_async_engine

from app.core.config import Settings, get_settings
from app.db.session import Database

APP_ROLE = "revnex_app"  # created by migration 0003
_SCRAM_ITERATIONS = 4096  # PostgreSQL's default (scram_iterations)
_MIN_PASSWORD_LENGTH = 16


class ProvisioningError(RuntimeError):
    pass


def scram_sha256_verifier(password: str, *, salt: bytes | None = None) -> str:
    """The value PostgreSQL stores for a SCRAM-SHA-256 password (RFC 5802/7677)."""
    salt = salt or secrets.token_bytes(16)
    salted = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, _SCRAM_ITERATIONS)
    client_key = hmac.new(salted, b"Client Key", hashlib.sha256).digest()
    stored_key = hashlib.sha256(client_key).digest()
    server_key = hmac.new(salted, b"Server Key", hashlib.sha256).digest()

    def b64(value: bytes) -> str:
        return base64.b64encode(value).decode("ascii")

    return f"SCRAM-SHA-256${_SCRAM_ITERATIONS}:{b64(salt)}${b64(stored_key)}:{b64(server_key)}"


def runtime_credentials(settings: Settings) -> tuple[str, str]:
    url = make_url(settings.database_url.get_secret_value())
    if url.username != APP_ROLE:
        raise ProvisioningError(
            f"DATABASE_URL must connect as the restricted role '{APP_ROLE}' "
            f"(it uses '{url.username}')."
        )
    if not url.password or len(url.password) < _MIN_PASSWORD_LENGTH:
        raise ProvisioningError(
            f"The DATABASE_URL password for '{APP_ROLE}' must be at least "
            f"{_MIN_PASSWORD_LENGTH} characters."
        )
    return url.username, url.password


async def provision(settings: Settings) -> None:
    if settings.migration_database_url is None:
        raise ProvisioningError("MIGRATION_DATABASE_URL (the database owner) is not set.")
    role, password = runtime_credentials(settings)
    owner_url = settings.migration_database_url.get_secret_value()
    if make_url(owner_url).username == role:
        raise ProvisioningError("MIGRATION_DATABASE_URL must use the owner, not the runtime role.")

    engine = create_async_engine(owner_url, poolclass=pool.NullPool)
    try:
        async with engine.begin() as connection:
            exists = await connection.scalar(
                text("SELECT 1 FROM pg_roles WHERE rolname = :role"), {"role": role}
            )
            if not exists:
                raise ProvisioningError(
                    f"Role '{role}' does not exist yet. Run 'alembic upgrade head' first."
                )
            # A verifier contains only base64 characters, digits, '$' and ':',
            # so it is safe inside the quoted literal (ALTER ROLE takes no
            # bind parameters, so it is sent as-is, not parsed by SQLAlchemy).
            verifier = scram_sha256_verifier(password)
            try:
                await connection.exec_driver_sql(
                    f"ALTER ROLE {role} WITH LOGIN PASSWORD '{verifier}'"
                )
            except SQLAlchemyError as exc:
                # Never let the statement (it contains the verifier) reach a traceback.
                raise ProvisioningError(
                    f"ALTER ROLE failed ({type(exc).__name__}); check MIGRATION_DATABASE_URL "
                    "has CREATEROLE or superuser rights."
                ) from None
    finally:
        await engine.dispose()

    # Prove the runtime login works AND is refused nothing by the
    # privileged-role guard (it raises if the role could bypass RLS).
    database = Database.from_settings(settings)
    try:
        await database.ping()
    finally:
        await database.dispose()


def main() -> int:
    try:
        asyncio.run(provision(get_settings()))
    except ProvisioningError as exc:
        print(f"Provisioning failed: {exc}", file=sys.stderr)
        return 1
    print(
        f"OK: role '{APP_ROLE}' can log in with the DATABASE_URL password (not shown) "
        "and is not privileged."
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
