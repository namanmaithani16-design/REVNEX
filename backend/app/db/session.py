"""Async database engine and session management.

``Database`` owns one connection pool for the lifetime of the process. It is
created in the FastAPI lifespan, stored on ``app.state`` and handed to
endpoints through dependency injection, which makes it easy to replace in tests.

Every session is a ``TenantSession`` (see ``app/db/tenancy.py``), which
re-applies the request's tenant context at the start of each transaction.
"""

import logging
from collections.abc import AsyncIterator
from typing import Annotated, Any

from fastapi import Depends, Request
from pydantic import SecretStr
from sqlalchemy import event, text
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

from app.core.config import Settings
from app.db.tenancy import TenantSession

logger = logging.getLogger(__name__)

# Run on every NEW pooled connection: why (if at all) this login is too
# powerful for the API. Row-Level Security does not apply to superusers or
# BYPASSRLS roles, and a table owner could simply switch it off, so the API
# role must be none of these (directly or through role membership).
_PRIVILEGE_CHECK = """
SELECT CASE
  WHEN bool_or(r.rolsuper) THEN 'is (or can become) a superuser'
  WHEN bool_or(r.rolbypassrls) THEN 'can bypass row-level security'
  WHEN bool_or(r.rolcreaterole) THEN 'can create roles'
  WHEN bool_or(r.rolcreatedb) THEN 'can create databases'
  WHEN EXISTS (
    SELECT 1 FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
    WHERE n.nspname = 'public' AND c.relkind IN ('r', 'p')
      AND pg_has_role(current_user, c.relowner, 'MEMBER')
  ) THEN 'owns application tables'
END
FROM pg_roles r
WHERE pg_has_role(current_user, r.oid, 'MEMBER')
"""


# Sprint 4E-3b.2b: run IN ADDITION on every new connection of the API's pool
# (not the worker's). The worker login, and any login that may run the
# cross-tenant priority discovery of migration 0014, must never serve API
# requests. The names are app/db/worker_identity.py's (a test keeps them
# equal; that module imports this one, so they cannot be imported here).
_WORKER_ROLE = "revnex_worker"
_DISCOVERY_FUNCTION = (
    "public.revnex_priority_due_work(text, text, timestamp with time zone, uuid, uuid, integer)"
)
# A plain literal (no string formatting); tests/test_worker_startup.py checks
# that it names exactly _WORKER_ROLE and _DISCOVERY_FUNCTION.
_API_ONLY_CHECK = """
SELECT CASE
  WHEN bool_or(r.rolname = 'revnex_worker')
    THEN 'is (or can become) the worker login revnex_worker'
  WHEN COALESCE(
    has_function_privilege(
      current_user,
      to_regprocedure(
        'public.revnex_priority_due_work(text, text, timestamp with time zone, uuid, uuid, integer)'
      ),
      'EXECUTE'
    ),
    false
  ) THEN 'may run the cross-tenant priority discovery'
END
FROM pg_roles r
WHERE pg_has_role(current_user, r.oid, 'MEMBER')
"""


class UnsafeDatabaseRoleError(RuntimeError):
    """A database login is more powerful than the process using it may be."""


def _refuse_if(dbapi_connection: Any, check: str) -> None:
    cursor = dbapi_connection.cursor()
    try:
        cursor.execute(check)
        row = cursor.fetchone()
    finally:
        cursor.close()
    reason = row[0] if row else "could not be inspected"
    if reason:
        logger.critical(
            "Refusing database connection: the database role %s. The API and the worker "
            "must use their restricted roles (see docs/database-design.md, 'Database roles').",
            reason,
        )
        raise UnsafeDatabaseRoleError(f"The database role {reason}.")


def _reject_privileged_role(dbapi_connection: Any, _connection_record: Any) -> None:
    """Every pool (API and worker): no role that could bypass Row-Level Security."""
    _refuse_if(dbapi_connection, _PRIVILEGE_CHECK)


def _reject_unsafe_api_role(dbapi_connection: Any, _connection_record: Any) -> None:
    """The API's pool: the checks above, and never the worker / discovery identity."""
    _refuse_if(dbapi_connection, _PRIVILEGE_CHECK)
    _refuse_if(dbapi_connection, _API_ONLY_CHECK)


class Database:
    def __init__(self, engine: AsyncEngine) -> None:
        self.engine = engine
        self.session_factory = async_sessionmaker(
            engine,
            class_=AsyncSession,
            sync_session_class=TenantSession,
            expire_on_commit=False,
            autoflush=False,
        )

    @classmethod
    def from_settings(
        cls,
        settings: Settings,
        *,
        allow_privileged_role: bool = False,
        worker: bool = False,
    ) -> "Database":
        """Build the pool.

        ``allow_privileged_role`` exists only for tests that must inspect every
        tenant as the migration owner. The API never sets it: each new
        connection is checked and refused if its role could bypass Row-Level
        Security.

        By default this is the API's pool (``DATABASE_URL``), which also refuses
        the worker login and any login that may run the priority discovery.
        ``worker=True`` builds the worker's pool from ``WORKER_DATABASE_URL``
        ONLY (no fallback to ``DATABASE_URL``); the privilege guard still applies.
        """
        if worker:
            if settings.worker_database_url is None:
                raise ValueError("WORKER_DATABASE_URL is not set (no fallback to DATABASE_URL).")
            url: SecretStr = settings.worker_database_url
        else:
            url = settings.database_url
        engine = create_async_engine(
            url.get_secret_value(),
            pool_size=settings.database_pool_size,
            max_overflow=settings.database_max_overflow,
            pool_timeout=settings.database_pool_timeout_seconds,
            pool_pre_ping=True,  # transparently replace connections dropped by the server
            echo=settings.database_echo,
            connect_args={"timeout": settings.database_connect_timeout_seconds},
        )
        if not allow_privileged_role:
            guard = _reject_privileged_role if worker else _reject_unsafe_api_role
            event.listen(engine.sync_engine, "connect", guard)
        return cls(engine)

    async def ping(self) -> None:
        """Run ``SELECT 1``; raises if the database is unreachable.

        Callers bound the wait with ``asyncio.timeout(...)``.
        """
        async with self.engine.connect() as connection:
            await connection.execute(text("SELECT 1"))

    async def session(self) -> AsyncIterator[AsyncSession]:
        """Yield a session and always close it, rolling back on error."""
        async with self.session_factory() as session:
            try:
                yield session
            except BaseException:
                await session.rollback()
                raise

    async def dispose(self) -> None:
        await self.engine.dispose()


def get_database(request: Request) -> Database:
    """FastAPI dependency: the process-wide ``Database``."""
    database: Database = request.app.state.database
    return database


async def get_db_session(request: Request) -> AsyncIterator[AsyncSession]:
    """FastAPI dependency: one ``AsyncSession`` per request, cleaned up afterwards.

    Services call ``await session.commit()`` at the end of a unit of work; an
    exception before that rolls everything back.
    """
    async for session in get_database(request).session():
        yield session


DbSession = Annotated[AsyncSession, Depends(get_db_session)]
