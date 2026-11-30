"""The background worker's database identity (Sprint 4E-3b.2b).

The worker (``python -m app.worker``) connects ONLY with ``WORKER_DATABASE_URL``
as the role ``revnex_worker`` (migration 0014): a member of ``revnex_app``
(inherited privileges and Row-Level Security, nothing more) that alone may
execute the cross-tenant priority discovery function. It never falls back to
the API's ``DATABASE_URL``.

* ``validate_worker_settings`` checks the configuration offline: the URL is
  set, uses ``revnex_worker``, differs from the API login, and names the same
  host, port and database as ``DATABASE_URL``.
* ``verify_worker_connection`` checks the live login: it IS ``revnex_worker``,
  inherits ``revnex_app``, is NOT a member of the discovery-owner role, and may
  execute the discovery function (so migration 0014 is applied).
The connection itself also passes the privilege guard of ``app/db/session.py``.
Error messages never contain passwords.
"""

from sqlalchemy import make_url, text

from app.core.config import Settings
from app.db.session import Database

WORKER_ROLE = "revnex_worker"
APP_ROLE = "revnex_app"
DISCOVERY_ROLE = "revnex_priority_discovery"
DISCOVERY_FUNCTION = (
    "public.revnex_priority_due_work(text, text, timestamp with time zone, uuid, uuid, integer)"
)

# to_regrole / to_regprocedure return NULL instead of raising, so a database
# without migration 0014 gives a clear answer rather than an error.
_IDENTITY = text(
    """
    SELECT current_user,
           pg_has_role(current_user, :app, 'USAGE') AS inherits_app,
           CASE WHEN to_regrole(:discovery) IS NULL THEN false
                ELSE pg_has_role(current_user, to_regrole(:discovery), 'MEMBER') END
               AS discovery_member,
           CASE WHEN to_regprocedure(:function) IS NULL THEN NULL
                ELSE has_function_privilege(current_user, to_regprocedure(:function), 'EXECUTE')
           END AS can_discover
    """
)


class WorkerIdentityError(RuntimeError):
    """The worker's database configuration or login is not the expected one."""


def validate_worker_settings(settings: Settings) -> None:
    """Offline checks of WORKER_DATABASE_URL against DATABASE_URL."""
    if settings.worker_database_url is None:
        raise WorkerIdentityError(
            "WORKER_DATABASE_URL is not set. The worker connects only as the role "
            f"'{WORKER_ROLE}' and never falls back to DATABASE_URL."
        )
    worker = make_url(settings.worker_database_url.get_secret_value())
    api = make_url(settings.database_url.get_secret_value())
    if worker.username != WORKER_ROLE:
        raise WorkerIdentityError(
            f"WORKER_DATABASE_URL must connect as '{WORKER_ROLE}' (it uses '{worker.username}')."
        )
    if worker.username == api.username:
        raise WorkerIdentityError("WORKER_DATABASE_URL must not use the API's login.")
    if not worker.password:
        raise WorkerIdentityError("WORKER_DATABASE_URL has no password.")
    if (worker.host, worker.port, worker.database) != (api.host, api.port, api.database):
        raise WorkerIdentityError(
            "WORKER_DATABASE_URL must name the same host, port and database as DATABASE_URL."
        )


async def verify_worker_connection(database: Database) -> None:
    """Live checks of the worker login (raises WorkerIdentityError)."""
    async with database.engine.connect() as connection:
        row = (
            await connection.execute(
                _IDENTITY,
                {"app": APP_ROLE, "discovery": DISCOVERY_ROLE, "function": DISCOVERY_FUNCTION},
            )
        ).one()
    user, inherits_app, discovery_member, can_discover = row
    if user != WORKER_ROLE:
        raise WorkerIdentityError(f"The worker connected as '{user}', not '{WORKER_ROLE}'.")
    if not inherits_app:
        raise WorkerIdentityError(
            f"'{WORKER_ROLE}' does not inherit the privileges of '{APP_ROLE}'."
        )
    if discovery_member:
        raise WorkerIdentityError(f"'{WORKER_ROLE}' must not be a member of '{DISCOVERY_ROLE}'.")
    if can_discover is None:
        raise WorkerIdentityError(
            "The priority discovery function does not exist: run 'alembic upgrade head'."
        )
    if not can_discover:
        raise WorkerIdentityError(
            f"'{WORKER_ROLE}' may not execute the priority discovery function."
        )
