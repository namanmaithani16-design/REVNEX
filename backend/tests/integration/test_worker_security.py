"""Worker security foundation (Sprint 4E-3b.2b, migration 0014), real PostgreSQL.

Roles and membership, the discovery-owner role's exact privileges and RLS
policies, the SECURITY DEFINER discovery function (definition, owner, search
path, EXECUTE privileges, every kind, keyset paging, argument errors),
temporary-table and search-path protection, and the worker's live identity.
"""

import uuid
from datetime import UTC, date, datetime, timedelta
from typing import Any

import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncConnection

from app.db import session as session_module
from app.db.session import Database, UnsafeDatabaseRoleError
from app.db.worker_identity import (
    APP_ROLE,
    DISCOVERY_ROLE,
    WORKER_ROLE,
    WorkerIdentityError,
    verify_worker_connection,
)
from app.modules.intelligence.rules import MODEL_VERSION
from tests.conftest import make_settings
from tests.integration.conftest import CONNECT_TIMEOUT

FUNCTION = "public.revnex_priority_due_work(text, text, timestamptz, uuid, uuid, integer)"
KINDS = ("company_due", "company_missing", "orphan_due", "orphan_missing", "fanout")
DISCOVERY_COLUMNS = {
    "companies": {"organization_id", "id"},
    "opportunities": {"organization_id", "id", "company_id", "status"},
    "company_priorities": {
        "organization_id",
        "company_id",
        "model_version",
        "dirty",
        "valid_until",
        "retry_after",
    },
    "opportunity_priorities": {
        "organization_id",
        "opportunity_id",
        "company_id",
        "model_version",
        "dirty",
        "valid_until",
        "retry_after",
    },
    "priority_fanout_requests": {
        "organization_id",
        "id",
        "generation",
        "processed_generation",
        "retry_after",
    },
}
US = timedelta(microseconds=1)
H = timedelta(hours=1)


def _sqlstate(error: DBAPIError) -> str | None:
    for candidate in (error.orig, getattr(error.orig, "__cause__", None)):
        state = getattr(candidate, "sqlstate", None) or getattr(candidate, "pgcode", None)
        if state:
            return str(state)
    return None


async def _due(
    connection: AsyncConnection,
    kind: str,
    now: datetime,
    *,
    after: tuple[uuid.UUID | None, uuid.UUID | None] = (None, None),
    limit: int = 1000,
    model: str = MODEL_VERSION,
) -> list[tuple[uuid.UUID, uuid.UUID]]:
    result = await connection.execute(
        text("SELECT * FROM public.revnex_priority_due_work(:k, :m, :n, :ao, :ai, :l)"),
        {"k": kind, "m": model, "n": now, "ao": after[0], "ai": after[1], "l": limit},
    )
    assert list(result.keys()) == ["organization_id", "entity_id"]  # identifiers only
    return [(row[0], row[1]) for row in result]


# --- seeding (owner SQL) -------------------------------------------------------------------------


async def _org(owner: AsyncConnection, name: str) -> uuid.UUID:
    org: uuid.UUID = await owner.scalar(
        text("INSERT INTO organizations (name, slug) VALUES (:n, :s) RETURNING id"),
        {"n": name, "s": f"{name.lower()}-{uuid.uuid4().hex[:8]}"},
    )
    return org


async def _company(owner: AsyncConnection, org: uuid.UUID, name: str) -> uuid.UUID:
    company: uuid.UUID = await owner.scalar(
        text("INSERT INTO companies (organization_id, name) VALUES (:o, :n) RETURNING id"),
        {"o": org, "n": name},
    )
    return company


async def _opportunity(
    owner: AsyncConnection, org: uuid.UUID, *, company: uuid.UUID | None, status: str = "open"
) -> uuid.UUID:
    opportunity: uuid.UUID = await owner.scalar(
        text(
            "INSERT INTO opportunities (organization_id, name, company_id, status, "
            "actual_close_date) VALUES (:o, 'Deal', :c, :s, :closed) RETURNING id"
        ),
        {"o": org, "c": company, "s": status, "closed": None if status == "open" else date.today()},
    )
    return opportunity


async def _company_row(
    owner: AsyncConnection,
    org: uuid.UUID,
    company: uuid.UUID,
    *,
    valid_until: datetime | None,
    dirty: bool = False,
    model: str = MODEL_VERSION,
    retry_after: datetime | None = None,
) -> None:
    if valid_until is None:  # pending: never computed
        await owner.execute(
            text(
                "INSERT INTO company_priorities (organization_id, company_id, model_version) "
                "VALUES (:o, :c, :m)"
            ),
            {"o": org, "c": company, "m": model},
        )
        return
    await owner.execute(
        text(
            "INSERT INTO company_priorities (organization_id, company_id, model_version, tier, "
            "urgency, importance, confidence, engagement_level, tier_rank, urgency_rank, "
            "importance_rank, confidence_rank, engagement_rank, score_missing, neg_score, "
            "latest_fact_missing, latest_fact_key, name_casefold, summary, evaluated_at, "
            "valid_until, dirty_revision, computed_revision, retry_after, failed_attempts) "
            "VALUES (:o, :c, :m, 'none', 'none', 'none', 'high', 'unknown', 3, 3, 4, 0, 4, "
            "true, 0, true, 0, 'x', '{}', :e, :v, :d, 1, :r, :f)"
        ),
        {
            "o": org,
            "c": company,
            "m": model,
            "e": valid_until - H,
            "v": valid_until,
            "d": 2 if dirty else 1,
            "r": retry_after,
            "f": 1 if retry_after else 0,
        },
    )


async def _orphan_row(
    owner: AsyncConnection,
    org: uuid.UUID,
    opportunity: uuid.UUID,
    *,
    valid_until: datetime,
    dirty: bool = False,
) -> None:
    await owner.execute(
        text(
            "INSERT INTO opportunity_priorities (organization_id, opportunity_id, company_id, "
            "company_revision, model_version, tier, urgency, importance, confidence, tier_rank, "
            "urgency_rank, neg_days_overdue, close_missing, close_key, prob_missing, "
            "neg_probability, importance_rank, name_casefold, summary, evaluated_at, "
            "valid_until, dirty_revision, computed_revision) "
            "VALUES (:o, :p, NULL, NULL, :m, 'none', 'none', 'none', 'high', 3, 3, 0, true, "
            "'-infinity', true, 0, 4, 'x', '{}', :e, :v, :d, 1)"
        ),
        {
            "o": org,
            "p": opportunity,
            "m": MODEL_VERSION,
            "e": valid_until - H,
            "v": valid_until,
            "d": 2 if dirty else 1,
        },
    )


async def _fanout(
    owner: AsyncConnection,
    org: uuid.UUID,
    currency: str,
    *,
    generation: int,
    processed: int,
    retry_after: datetime | None = None,
) -> uuid.UUID:
    request: uuid.UUID = await owner.scalar(
        text(
            "INSERT INTO priority_fanout_requests (organization_id, currency, generation, "
            "processed_generation, retry_after, failed_attempts) VALUES (:o, :c, :g, :p, :r, :f) "
            "RETURNING id"
        ),
        {
            "o": org,
            "c": currency,
            "g": generation,
            "p": processed,
            "r": retry_after,
            "f": 1 if retry_after else 0,
        },
    )
    return request


async def _seed(database: Database, now: datetime) -> dict[str, set[tuple[uuid.UUID, uuid.UUID]]]:
    """Two tenants with every state; returns the expected ids per kind."""
    expected: dict[str, set[tuple[uuid.UUID, uuid.UUID]]] = {kind: set() for kind in KINDS}
    async with database.engine.begin() as owner:
        for tenant in ("Alpha", "Beta"):
            org = await _org(owner, tenant)

            async def company(name: str) -> uuid.UUID:
                return await _company(owner, org, f"{tenant} {name}")  # noqa: B023

            due = expected["company_due"]
            await _company_row(owner, org, await company("current"), valid_until=now + H)
            c = await company("dirty")
            await _company_row(owner, org, c, valid_until=now + H, dirty=True)
            due.add((org, c))
            c = await company("pending")
            await _company_row(owner, org, c, valid_until=None)
            due.add((org, c))
            c = await company("expired exactly now")
            await _company_row(owner, org, c, valid_until=now)
            due.add((org, c))
            await _company_row(owner, org, await company("valid 1us more"), valid_until=now + US)
            c = await company("outdated model")
            await _company_row(owner, org, c, valid_until=now + H, model="priority-v0")
            due.add((org, c))
            await _company_row(  # dirty, but backing off
                owner,
                org,
                await company("backing off"),
                valid_until=now + H,
                dirty=True,
                retry_after=now + H,
            )
            c = await company("backoff over")
            await _company_row(owner, org, c, valid_until=now + H, dirty=True, retry_after=now - US)
            due.add((org, c))
            c = await company("missing")
            expected["company_missing"].add((org, c))

            o = await _opportunity(owner, org, company=None)
            await _orphan_row(owner, org, o, valid_until=now + H)  # current orphan
            o = await _opportunity(owner, org, company=None)
            await _orphan_row(owner, org, o, valid_until=now + H, dirty=True)
            expected["orphan_due"].add((org, o))
            o = await _opportunity(owner, org, company=None)
            await _orphan_row(owner, org, o, valid_until=now)  # expired exactly now
            expected["orphan_due"].add((org, o))
            o = await _opportunity(owner, org, company=None)  # open orphan without a row
            expected["orphan_missing"].add((org, o))
            await _opportunity(owner, org, company=None, status="won")  # closed: never missing
            await _opportunity(owner, org, company=c)  # has a company: not an orphan

            f = await _fanout(owner, org, "USD", generation=2, processed=1)
            expected["fanout"].add((org, f))
            await _fanout(owner, org, "EUR", generation=1, processed=1)  # done
            await _fanout(owner, org, "GBP", generation=1, processed=0, retry_after=now + H)
    return expected


# --- S1 / S4: roles and membership ---------------------------------------------------------------


async def test_role_attributes(database: Database) -> None:
    async with database.engine.connect() as owner:
        rows = {
            row[0]: tuple(row[1:])
            for row in await owner.execute(
                text(
                    "SELECT rolname, rolsuper, rolbypassrls, rolcreaterole, rolcreatedb, "
                    "rolreplication, rolinherit, rolcanlogin FROM pg_roles "
                    "WHERE rolname = ANY(:r)"
                ),
                {"r": [WORKER_ROLE, DISCOVERY_ROLE]},
            )
        }
    # (super, bypassrls, createrole, createdb, replication, inherit, login)
    assert rows[DISCOVERY_ROLE] == (False, False, False, False, False, False, False)
    assert rows[WORKER_ROLE][:6] == (False, False, False, False, False, False)  # NOINHERIT
    assert rows[WORKER_ROLE][6] is True  # LOGIN after provisioning


async def test_membership_is_exactly_worker_to_app(database: Database) -> None:
    async with database.engine.connect() as owner:
        memberships = {
            (row[0], row[1]): tuple(row[2:])
            for row in await owner.execute(
                text(
                    "SELECT r.rolname, m.rolname, a.inherit_option, a.set_option, a.admin_option "
                    "FROM pg_auth_members a JOIN pg_roles r ON r.oid = a.roleid "
                    "JOIN pg_roles m ON m.oid = a.member "
                    "WHERE r.rolname = ANY(:roles) OR m.rolname = ANY(:roles)"
                ),
                {"roles": [APP_ROLE, WORKER_ROLE, DISCOVERY_ROLE]},
            )
        }
    # (granted role, member): inherit, set, admin
    assert memberships == {(APP_ROLE, WORKER_ROLE): (True, False, False)}
    # So: revnex_app is not a member of revnex_worker, and nobody (worker
    # included) is a member of the discovery role, which is a member of nothing.


# --- S2 / S3: the discovery role's privileges and policies ---------------------------------------


async def test_discovery_role_has_exactly_the_column_grants(database: Database) -> None:
    async with database.engine.connect() as owner:
        columns: dict[str, set[str]] = {}
        for table, column in await owner.execute(
            text(
                "SELECT c.relname, a.attname FROM pg_attribute a "
                "JOIN pg_class c ON c.oid = a.attrelid, aclexplode(a.attacl) x "
                "WHERE x.grantee = to_regrole(:r) AND x.privilege_type = 'SELECT' "
                "AND c.relnamespace = 'public'::regnamespace"
            ),
            {"r": DISCOVERY_ROLE},
        ):
            columns.setdefault(table, set()).add(column)
        assert columns == DISCOVERY_COLUMNS
        other_column_privileges = await owner.scalar(
            text(
                "SELECT count(*) FROM pg_attribute a, aclexplode(a.attacl) x "
                "WHERE x.grantee = to_regrole(:r) AND x.privilege_type <> 'SELECT'"
            ),
            {"r": DISCOVERY_ROLE},
        )
        table_privileges = await owner.scalar(
            text(
                "SELECT count(*) FROM pg_class c, aclexplode(c.relacl) x "
                "WHERE x.grantee = to_regrole(:r)"
            ),
            {"r": DISCOVERY_ROLE},
        )
        assert other_column_privileges == 0 and table_privileges == 0
        flags = (
            await owner.execute(
                text(
                    "SELECT has_database_privilege(:r, current_database(), 'CONNECT'), "
                    "has_database_privilege(:r, current_database(), 'TEMP'), "
                    "has_database_privilege(:r, current_database(), 'CREATE'), "
                    "has_schema_privilege(:r, 'public', 'CREATE')"
                ),
                {"r": DISCOVERY_ROLE},
            )
        ).one()
    assert tuple(flags) == (False, False, False, False)


@pytest.mark.parametrize(
    ("statement", "allowed"),
    [
        ("SELECT count(id) FROM companies", True),
        ("SELECT count(*) FROM company_priorities WHERE dirty", True),
        ("SELECT max(name) FROM companies", False),  # column not granted
        ("SELECT max(summary::text) FROM company_priorities", False),
        (
            "INSERT INTO priority_fanout_requests (organization_id, currency) "
            "SELECT id, 'CHF' FROM organizations LIMIT 1",
            False,
        ),
        ("UPDATE company_priorities SET dirty_revision = dirty_revision", False),
        ("DELETE FROM opportunity_priorities", False),
    ],
)
async def test_discovery_role_can_only_read_its_columns(
    database: Database, statement: str, allowed: bool
) -> None:
    async with database.engine.begin() as owner:  # SET LOCAL: never leaks into the pool
        await owner.execute(text(f"SET LOCAL ROLE {DISCOVERY_ROLE}"))
        if allowed:
            await owner.execute(text(statement))
        else:
            with pytest.raises(DBAPIError, match="permission denied"):
                await owner.execute(text(statement))


async def test_discovery_policies_apply_only_to_the_discovery_role(database: Database) -> None:
    async with database.engine.connect() as owner:
        policies = {
            tuple(row)
            for row in await owner.execute(
                text(
                    "SELECT tablename, policyname, cmd, array_to_string(roles, ','), qual "
                    "FROM pg_policies WHERE policyname LIKE '%\\_discovery\\_select'"
                )
            )
        }
    assert policies == {
        (table, f"{table}_discovery_select", "SELECT", DISCOVERY_ROLE, "true")
        for table in DISCOVERY_COLUMNS
    }


# --- S5: nobody can assume the discovery role ----------------------------------------------------


async def test_runtime_roles_cannot_assume_privileged_roles(
    app_database: Database, worker_database: Database
) -> None:
    for db, role in ((app_database, DISCOVERY_ROLE), (worker_database, DISCOVERY_ROLE)):
        async with db.engine.connect() as connection:
            member = await connection.scalar(
                text("SELECT pg_has_role(current_user, :r, 'MEMBER')"), {"r": role}
            )
            assert member is False
            with pytest.raises(DBAPIError, match="permission denied"):
                await connection.execute(text(f"SET ROLE {role}"))
    async with worker_database.engine.connect() as connection:
        with pytest.raises(DBAPIError, match="permission denied"):
            await connection.execute(text(f"SET ROLE {APP_ROLE}"))  # SET FALSE


# --- S6: the worker inherits revnex_app, RLS included --------------------------------------------


async def test_worker_inherits_app_privileges_and_row_level_security(
    database: Database, worker_database: Database, app_database: Database
) -> None:
    async with database.engine.begin() as owner:
        alpha, beta = await _org(owner, "Alpha"), await _org(owner, "Beta")
        await _company(owner, alpha, "A1")
        await _company(owner, alpha, "A2")
        await _company(owner, beta, "B1")
    await verify_worker_connection(worker_database)  # identity, inheritance, EXECUTE
    with pytest.raises(WorkerIdentityError, match=f"not '{WORKER_ROLE}'"):
        await verify_worker_connection(app_database)
    async with worker_database.engine.connect() as connection:
        assert await connection.scalar(text("SELECT current_user")) == WORKER_ROLE
        assert await connection.scalar(text("SELECT count(*) FROM companies")) == 0  # no tenant
    async with worker_database.engine.begin() as connection:
        await connection.execute(
            text("SELECT set_config('app.current_organization_id', :o, true)"), {"o": str(alpha)}
        )
        assert await connection.scalar(text("SELECT public.revnex_current_organization_id()")) == (
            alpha
        )
        assert await connection.scalar(text("SELECT count(*) FROM companies")) == 2  # own tenant
        updated = await connection.execute(
            text("UPDATE companies SET updated_at = now() WHERE organization_id = :b"),
            {"b": beta},
        )
        assert updated.rowcount == 0  # type: ignore[attr-defined]


# --- S6b: the API never runs as the worker / discovery identity ----------------------------------


async def test_the_api_refuses_the_worker_login(
    app_database: Database, test_app_database_url: str, test_worker_database_url: str
) -> None:
    """DATABASE_URL = revnex_worker: the API's pool refuses the connection (the
    same URL is accepted by the WORKER pool, see the worker_database fixture)."""
    api = Database.from_settings(
        make_settings(database_url=test_worker_database_url, **CONNECT_TIMEOUT)
    )
    try:
        with pytest.raises(UnsafeDatabaseRoleError, match="worker login revnex_worker"):
            await api.ping()
    finally:
        await api.dispose()
    await app_database.ping()  # the restricted API login still passes the API guard


async def test_the_api_only_check_on_real_roles(database: Database) -> None:
    """The exact SQL the API guard runs, evaluated as each role (SET LOCAL ROLE in a
    transaction that is always rolled back, so no grant survives the test)."""
    check = session_module._API_ONLY_CHECK
    async with database.engine.connect() as owner:
        transaction = await owner.begin()
        try:
            await owner.exec_driver_sql(f"SET LOCAL ROLE {APP_ROLE}")
            assert (await owner.exec_driver_sql(check)).scalar() is None
            await owner.exec_driver_sql("RESET ROLE")
            await owner.exec_driver_sql(f"SET LOCAL ROLE {WORKER_ROLE}")
            assert (await owner.exec_driver_sql(check)).scalar() == (
                "is (or can become) the worker login revnex_worker"
            )
            await owner.exec_driver_sql("RESET ROLE")
            await owner.exec_driver_sql(f"SET LOCAL ROLE {DISCOVERY_ROLE}")  # owns the function
            assert (await owner.exec_driver_sql(check)).scalar() == (
                "may run the cross-tenant priority discovery"
            )
            await owner.exec_driver_sql("RESET ROLE")
            # Any login that is given EXECUTE is refused too, not only revnex_worker.
            await owner.exec_driver_sql(f"GRANT EXECUTE ON FUNCTION {FUNCTION} TO {APP_ROLE}")
            await owner.exec_driver_sql(f"SET LOCAL ROLE {APP_ROLE}")
            assert (await owner.exec_driver_sql(check)).scalar() == (
                "may run the cross-tenant priority discovery"
            )
        finally:
            await transaction.rollback()
    async with database.engine.connect() as owner:  # the rollback really removed the grant
        assert (
            await owner.scalar(
                text("SELECT has_function_privilege(:r, CAST(:f AS regprocedure), 'EXECUTE')"),
                {"r": APP_ROLE, "f": FUNCTION},
            )
            is False
        )


# --- S7: the function's definition and EXECUTE privileges ----------------------------------------


async def test_discovery_function_definition(database: Database) -> None:
    async with database.engine.connect() as owner:
        row = (
            await owner.execute(
                text(
                    "SELECT p.prosecdef, pg_get_userbyid(p.proowner), p.proconfig, l.lanname, "
                    "p.provolatile::text FROM pg_proc p JOIN pg_language l ON l.oid = p.prolang "
                    "WHERE p.oid = to_regprocedure(:f)"
                ),
                {"f": FUNCTION},
            )
        ).one()
        acl = {
            tuple(r)
            for r in await owner.execute(
                text(
                    "SELECT CASE WHEN x.grantee = 0 THEN 'PUBLIC' "
                    "ELSE pg_get_userbyid(x.grantee) END, x.privilege_type "
                    "FROM pg_proc p, aclexplode(p.proacl) x WHERE p.oid = to_regprocedure(:f)"
                ),
                {"f": FUNCTION},
            )
        }
    assert row[0] is True  # SECURITY DEFINER
    assert row[1] == DISCOVERY_ROLE  # runs with the narrow role's rights, not the owner's
    assert list(row[2]) == ["search_path=pg_catalog, public, pg_temp"]
    assert row[3] == "plpgsql" and row[4] == "s"  # STABLE
    assert acl == {(DISCOVERY_ROLE, "EXECUTE"), (WORKER_ROLE, "EXECUTE")}  # no PUBLIC


async def test_only_the_worker_may_execute_the_function(
    database: Database, app_database: Database, worker_database: Database
) -> None:
    now = datetime.now(UTC)
    async with app_database.engine.connect() as connection:
        with pytest.raises(DBAPIError, match="permission denied"):
            await _due(connection, "company_due", now)
    async with worker_database.engine.connect() as connection:
        assert await _due(connection, "company_due", now) == []
    async with database.engine.connect() as owner:
        privileges = (
            await owner.execute(
                text(
                    "SELECT has_function_privilege(:app, :f, 'EXECUTE'), "
                    "has_function_privilege(:worker, :f, 'EXECUTE')"
                ),
                {"app": APP_ROLE, "worker": WORKER_ROLE, "f": FUNCTION},
            )
        ).one()
    assert tuple(privileges) == (False, True)


# --- S8 / S8a: behaviour, keyset paging and argument errors ------------------------------------


async def test_every_kind_returns_exactly_the_expected_identifiers(
    database: Database, worker_database: Database
) -> None:
    now = datetime.now(UTC).replace(microsecond=0)
    expected = await _seed(database, now)
    async with worker_database.engine.connect() as connection:
        for kind in KINDS:
            got = await _due(connection, kind, now)
            assert set(got) == expected[kind], kind
            assert got == sorted(got, key=lambda r: (str(r[0]), str(r[1]))), kind  # ordered
            assert len({org for org, _ in got}) == 2, kind  # across tenants (by design)
        # A different expected model makes every computed company row due.
        outdated = await _due(connection, "company_due", now, model="priority-v9")
        assert set(outdated) > expected["company_due"]


async def test_keyset_pages_walk_every_row_once(
    database: Database, worker_database: Database
) -> None:
    now = datetime.now(UTC).replace(microsecond=0)
    expected = await _seed(database, now)
    async with worker_database.engine.connect() as connection:
        for kind in KINDS:
            everything = await _due(connection, kind, now)  # both NULL: the first page
            first = await _due(connection, kind, now, limit=2)
            assert first == everything[:2], kind
            walked: list[tuple[uuid.UUID, uuid.UUID]] = []
            cursor: tuple[uuid.UUID | None, uuid.UUID | None] = (None, None)
            while True:
                page = await _due(connection, kind, now, after=cursor, limit=2)
                if not page:
                    break
                assert all(row > walked[-1] for row in page) if walked else True
                walked.extend(page)
                cursor = page[-1]  # both set: strictly after the cursor
            assert walked == everything and set(walked) == expected[kind], kind


@pytest.mark.parametrize("kind", KINDS)
@pytest.mark.parametrize("which", ["organization only", "id only"])
async def test_a_half_null_cursor_is_rejected(
    worker_database: Database, kind: str, which: str
) -> None:
    after = (uuid.uuid4(), None) if which == "organization only" else (None, uuid.uuid4())
    async with worker_database.engine.connect() as connection:
        with pytest.raises(DBAPIError, match="invalid priority work cursor") as caught:
            await _due(connection, kind, datetime.now(UTC), after=after)
    assert _sqlstate(caught.value) == "22023"


@pytest.mark.parametrize(
    ("arguments", "message"),
    [
        ({"k": "everything"}, "unknown priority work kind"),
        ({"k": None}, "invalid priority work request"),
        ({"n": None}, "invalid priority work request"),
        ({"m": None}, "invalid priority work request"),
    ],
)
async def test_unknown_kinds_and_null_arguments_are_rejected(
    worker_database: Database, arguments: dict[str, Any], message: str
) -> None:
    params = {"k": "company_due", "m": MODEL_VERSION, "n": datetime.now(UTC)}
    params |= arguments
    async with worker_database.engine.connect() as connection:
        with pytest.raises(DBAPIError, match=message) as caught:
            await connection.execute(
                text(
                    "SELECT * FROM public.revnex_priority_due_work("
                    "CAST(:k AS text), CAST(:m AS text), CAST(:n AS timestamptz), NULL, NULL, 10)"
                ),
                params,
            )
    assert _sqlstate(caught.value) == "22023"


async def test_the_limit_is_clamped(database: Database, worker_database: Database) -> None:
    async with database.engine.begin() as owner:
        org = await _org(owner, "Bulk")
        await owner.execute(
            text(
                "INSERT INTO companies (organization_id, name) "
                "SELECT :o, 'C' || g FROM generate_series(1, 1001) g"
            ),
            {"o": org},
        )
    now = datetime.now(UTC)
    async with worker_database.engine.connect() as connection:
        assert len(await _due(connection, "company_missing", now, limit=5000)) == 1000
        assert len(await _due(connection, "company_missing", now, limit=0)) == 1
        assert len(await _due(connection, "company_missing", now, limit=-7)) == 1


# --- S9: temporary tables and search_path --------------------------------------------------------


@pytest.mark.parametrize(
    "statement",
    ["CREATE TEMP TABLE sneaky (id int)", "CREATE TABLE public.sneaky (id int)"],
)
async def test_the_worker_cannot_create_tables(worker_database: Database, statement: str) -> None:
    async with worker_database.engine.connect() as connection:
        with pytest.raises(DBAPIError, match="permission denied"):
            await connection.execute(text(statement))
    async with worker_database.engine.connect() as connection:
        temp = await connection.scalar(
            text("SELECT has_database_privilege(current_database(), 'TEMP')")
        )
    assert temp is False


async def test_a_shadowing_temp_table_cannot_change_the_results(database: Database) -> None:
    """Only the owner can create temp tables here; even then the fixed
    search_path (pg_temp last) and schema-qualified names ignore them."""
    now = datetime.now(UTC).replace(microsecond=0)
    expected = await _seed(database, now)
    async with database.engine.begin() as owner:
        before = await _due(owner, "company_due", now)
        await owner.execute(
            text(
                "CREATE TEMP TABLE company_priorities (organization_id uuid, company_id uuid, "
                "model_version text, dirty boolean, valid_until timestamptz, "
                "retry_after timestamptz) ON COMMIT DROP"
            )
        )
        await owner.execute(
            text(
                "INSERT INTO pg_temp.company_priorities VALUES "
                "(gen_random_uuid(), gen_random_uuid(), 'x', true, NULL, NULL)"
            )
        )
        after = await _due(owner, "company_due", now)
    assert set(before) == set(after) == expected["company_due"]
