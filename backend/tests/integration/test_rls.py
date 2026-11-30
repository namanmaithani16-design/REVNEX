"""PostgreSQL Row-Level Security: the DATABASE blocks cross-tenant access.

The API-level isolation tests (test_tenant_isolation.py) prove that the
application never *asks* for another tenant's rows. These tests prove the
second layer: even a query that forgets ``WHERE organization_id = ...``, or
deliberately targets another tenant, gets nothing, when run with the
runtime credentials the API uses (``revnex_app``).

Raw SQL is used on purpose: it bypasses every application-level filter.
"""

import uuid
from collections.abc import AsyncIterator, Callable
from typing import Any

import pytest
from sqlalchemy import func, select, text
from sqlalchemy.exc import DBAPIError, ProgrammingError
from sqlalchemy.ext.asyncio import AsyncConnection

from app.db.session import Database
from app.db.tenancy import set_current_organization, set_current_user
from app.modules.companies.models import Company
from app.modules.intelligence import models as intelligence_models
from app.modules.intelligence import store
from tests.conftest import make_settings
from tests.integration.test_tenant_isolation import Tenant, _tenant

TENANT_TABLES = ("companies", "contacts", "leads", "opportunities", "activities")
ALL_RLS_TABLES = (*TENANT_TABLES, "organizations", "organization_memberships", "audit_events")


@pytest.fixture
async def tenants(register: Callable[..., Any]) -> tuple[Tenant, Tenant]:
    return await _tenant(register, "alpha"), await _tenant(register, "beta")


async def _as_tenant(
    connection: AsyncConnection, organization_id: str | None, user_id: str | None = None
) -> None:
    """Set the transaction-local tenant context exactly like the API does."""
    await connection.execute(
        text(
            "SELECT set_config('app.current_organization_id', :org, true), "
            "set_config('app.current_user_id', :user, true)"
        ),
        {"org": organization_id or "", "user": user_id or ""},
    )


async def _count(
    connection: AsyncConnection, table: str, where: str = "true", **params: Any
) -> int:
    value = await connection.scalar(text(f"SELECT count(*) FROM {table} WHERE {where}"), params)
    return int(value or 0)


@pytest.fixture
async def runtime(app_database: Database) -> AsyncIterator[AsyncConnection]:
    async with app_database.engine.connect() as connection:
        yield connection


# --- The runtime role cannot bypass RLS ------------------------------------------


async def test_runtime_role_is_restricted(runtime: AsyncConnection) -> None:
    row = (
        await runtime.execute(
            text(
                "SELECT current_user, rolsuper, rolbypassrls, rolcreaterole, rolcreatedb, "
                "rolreplication FROM pg_roles WHERE rolname = current_user"
            )
        )
    ).one()
    assert row[0] == "revnex_app"
    assert row[1:] == (False, False, False, False, False)


@pytest.mark.parametrize(
    "statement",
    [
        "ALTER TABLE companies DISABLE ROW LEVEL SECURITY",  # only the owner may
        "ALTER TABLE companies NO FORCE ROW LEVEL SECURITY",
        "DROP POLICY companies_tenant_select ON companies",
        "SET ROLE revnex",  # cannot become the owner
        "CREATE TABLE sneaky (id int)",  # no DDL
        "TRUNCATE companies",  # TRUNCATE ignores RLS, so it is not granted
        "UPDATE audit_events SET event_type = 'tampered'",  # audit log is append-only
        "DELETE FROM audit_events",
        "DELETE FROM organizations",
        "ALTER ROLE revnex_app BYPASSRLS",
    ],
)
async def test_runtime_role_cannot_bypass_or_disable_rls(
    app_database: Database, statement: str
) -> None:
    async with app_database.engine.connect() as connection:
        with pytest.raises(DBAPIError) as caught:
            await connection.execute(text(statement))
    assert "permission denied" in str(caught.value) or "must be" in str(caught.value)


async def test_turning_row_security_off_is_refused(
    runtime: AsyncConnection, tenants: tuple[Tenant, Tenant]
) -> None:
    await runtime.execute(text("SET row_security = off"))
    # PostgreSQL raises instead of silently returning unfiltered rows.
    with pytest.raises(ProgrammingError, match="row-level security"):
        await _count(runtime, "companies")


async def test_api_refuses_privileged_credentials(migrated_database: str) -> None:
    """The owner login is a superuser: the API's connection guard rejects it."""
    database = Database.from_settings(make_settings(database_url=migrated_database))
    try:
        with pytest.raises(Exception, match="superuser"):
            await database.ping()
    finally:
        await database.dispose()


# --- Missing or invalid tenant context exposes nothing ----------------------------


async def test_missing_tenant_context_returns_no_rows(
    runtime: AsyncConnection, database: Database, tenants: tuple[Tenant, Tenant]
) -> None:
    async with database.engine.connect() as owner:
        for table in ALL_RLS_TABLES:
            assert await _count(owner, table) > 0, f"test data missing in {table}"
    for table in ALL_RLS_TABLES:
        assert await _count(runtime, table) == 0, table


async def test_invalid_tenant_context_fails_closed(
    app_database: Database, tenants: tuple[Tenant, Tenant]
) -> None:
    async with app_database.engine.connect() as connection:
        await _as_tenant(connection, "not-a-uuid")
        with pytest.raises(DBAPIError, match="uuid"):
            await _count(connection, "companies")
    async with app_database.engine.connect() as connection:
        await _as_tenant(connection, str(uuid.uuid4()))  # an organization that does not exist
        for table in ALL_RLS_TABLES:
            assert await _count(connection, table) == 0, table


# --- Cross-tenant reads and writes are blocked by the database --------------------


async def test_rls_hides_other_tenants_rows_even_without_a_where_clause(
    runtime: AsyncConnection, tenants: tuple[Tenant, Tenant]
) -> None:
    a, b = tenants
    await _as_tenant(runtime, a.org)
    for table in TENANT_TABLES:
        assert await _count(runtime, table) == 1, table  # only A's row
        assert await _count(runtime, table, "organization_id = :b", b=b.org) == 0, table
    assert await _count(runtime, "organizations") == 1
    assert await _count(runtime, "organization_memberships", "organization_id = :b", b=b.org) == 0
    assert await _count(runtime, "audit_events", "organization_id = :b", b=b.org) == 0


async def test_rls_blocks_cross_tenant_updates_and_deletes(
    app_database: Database, database: Database, tenants: tuple[Tenant, Tenant]
) -> None:
    a, b = tenants
    targets = {
        "companies": b.company["id"],
        "contacts": b.contact["id"],
        "leads": b.lead["id"],
        "opportunities": b.opportunity["id"],
        "activities": b.activity["id"],
    }
    async with app_database.engine.begin() as connection:
        await _as_tenant(connection, a.org)
        for table, record_id in targets.items():
            updated = await connection.execute(
                text(f"UPDATE {table} SET updated_at = now() WHERE id = :id"), {"id": record_id}
            )
            assert updated.rowcount == 0, table
            deleted = await connection.execute(
                text(f"DELETE FROM {table} WHERE organization_id = :b"), {"b": b.org}
            )
            assert deleted.rowcount == 0, table
        renamed = await connection.execute(
            text("UPDATE organizations SET name = 'hijacked' WHERE id = :b"), {"b": b.org}
        )
        assert renamed.rowcount == 0
        removed = await connection.execute(
            text("DELETE FROM organization_memberships WHERE organization_id = :b"), {"b": b.org}
        )
        assert removed.rowcount == 0

    # B's data is untouched (checked as the owner, who sees everything).
    async with database.engine.connect() as owner:
        for table, record_id in targets.items():
            assert await _count(owner, table, "id = :id", id=record_id) == 1, table
        assert await _count(owner, "organizations", "id = :b AND name = 'Org BETA'", b=b.org) == 1
        assert await _count(owner, "organization_memberships", "organization_id = :b", b=b.org) == 1


@pytest.mark.parametrize(
    "statement",
    [
        "INSERT INTO companies (id, organization_id, name) VALUES (gen_random_uuid(), :b, 'x')",
        "INSERT INTO leads (id, organization_id, first_name, last_name, email, status, source) "
        "VALUES (gen_random_uuid(), :b, 'x', 'y', 'x@y.com', 'new', 'website')",
        "INSERT INTO organization_memberships (id, organization_id, user_id, role, status) "
        "VALUES (gen_random_uuid(), :b, :user, 'owner', 'active')",
        "INSERT INTO opportunities (id, organization_id, name) VALUES (gen_random_uuid(), :b, 'x')",
        "INSERT INTO activities (id, organization_id, activity_type, title, occurred_at) "
        "VALUES (gen_random_uuid(), :b, 'note', 'x', now())",
        "INSERT INTO audit_events (id, organization_id, event_type) "
        "VALUES (gen_random_uuid(), :b, 'forged')",
        # Moving one of A's rows into B is an UPDATE that fails WITH CHECK.
        "UPDATE companies SET organization_id = :b",
        "UPDATE opportunities SET organization_id = :b",
        "UPDATE activities SET organization_id = :b",
    ],
)
async def test_rls_rejects_writing_rows_into_another_tenant(
    app_database: Database, tenants: tuple[Tenant, Tenant], statement: str
) -> None:
    a, b = tenants
    async with app_database.engine.connect() as connection:
        await _as_tenant(connection, a.org, a.owner.user_id)
        with pytest.raises(DBAPIError, match="row-level security"):
            await connection.execute(text(statement), {"b": b.org, "user": a.owner.user_id})


async def test_user_context_only_reveals_the_users_own_memberships(
    runtime: AsyncConnection, tenants: tuple[Tenant, Tenant]
) -> None:
    a, _b = tenants
    await _as_tenant(runtime, None, a.owner.user_id)  # signed in, no organization selected
    assert await _count(runtime, "organization_memberships") == 1
    assert await _count(runtime, "organizations") == 1
    for table in (*TENANT_TABLES, "audit_events"):
        assert await _count(runtime, table) == 0, table


# --- The application's sessions: unscoped ORM queries and connection pooling ------


async def test_unscoped_orm_query_in_an_api_session_only_sees_the_current_tenant(
    app_database: Database, tenants: tuple[Tenant, Tenant]
) -> None:
    """Simulates a developer forgetting the organization filter."""
    a, b = tenants
    async with app_database.session_factory() as session:
        await set_current_user(session, uuid.UUID(a.owner.user_id))
        await set_current_organization(session, uuid.UUID(a.org))
        names = set(await session.scalars(select(Company.name)))  # no WHERE at all
        assert names == {a.company["name"]}
        await session.commit()
        # A NEW transaction in the same request: the context is re-applied.
        names = set(await session.scalars(select(Company.name)))
        assert names == {a.company["name"]}
        assert b.company["name"] not in names


async def test_pooled_connections_never_leak_tenant_context(
    test_app_database_url: str, tenants: tuple[Tenant, Tenant]
) -> None:
    a, _b = tenants
    # One physical connection, so every session below reuses it.
    database = Database.from_settings(
        make_settings(
            database_url=test_app_database_url, database_pool_size=1, database_max_overflow=0
        )
    )
    company_count = select(func.count()).select_from(Company)
    setting = text("SELECT current_setting('app.current_organization_id', true)")
    backend_pid = text("SELECT pg_backend_pid()")
    try:
        async with database.session_factory() as session:
            await set_current_organization(session, uuid.UUID(a.org))
            first_pid = await session.scalar(backend_pid)
            assert await session.scalar(company_count) == 1
            await session.commit()

        async with database.session_factory() as session:  # next "request"
            assert await session.scalar(backend_pid) == first_pid  # same connection
            assert await session.scalar(setting) in (None, "")
            assert await session.scalar(company_count) == 0

        # A request that fails half-way (exception -> rollback) leaks nothing either.
        with pytest.raises(RuntimeError):
            async with database.session_factory() as session:
                await set_current_organization(session, uuid.UUID(a.org))
                assert await session.scalar(company_count) == 1
                raise RuntimeError("request crashed")

        async with database.session_factory() as session:
            assert await session.scalar(backend_pid) == first_pid
            assert await session.scalar(company_count) == 0
    finally:
        await database.dispose()


# --- Engagement snapshots (Sprint 4C): tenant-scoped AND append-only ----------------


@pytest.fixture
async def scored(tenants: tuple[Tenant, Tenant]) -> tuple[Tenant, Tenant]:
    """One engagement snapshot per tenant (written by the activity hook)."""
    for tenant in tenants:
        response = await tenant.owner.post(
            "/api/v1/activities",
            json={
                "activity_type": "email",
                "title": "Follow-up",
                "occurred_at": "2026-11-21T10:00:00+00:00",
                "company_id": tenant.company["id"],
            },
        )
        assert response.status_code == 201, response.text
    return tenants


async def test_engagement_snapshots_are_tenant_scoped(
    app_database: Database, database: Database, scored: tuple[Tenant, Tenant]
) -> None:
    a, b = scored
    async with database.engine.connect() as owner:
        own = await _count(owner, "engagement_snapshots", "organization_id = :a", a=a.org)
        assert own > 0 and await _count(
            owner, "engagement_snapshots", "organization_id = :b", b=b.org
        )
    async with app_database.engine.connect() as connection:
        assert await _count(connection, "engagement_snapshots") == 0  # no context
    async with app_database.engine.connect() as connection:
        await _as_tenant(connection, str(uuid.uuid4()))
        assert await _count(connection, "engagement_snapshots") == 0  # unknown organization
    async with app_database.engine.connect() as connection:
        await _as_tenant(connection, a.org)
        assert await _count(connection, "engagement_snapshots") == own  # only A's rows
        assert (
            await _count(connection, "engagement_snapshots", "organization_id = :b", b=b.org) == 0
        )


async def test_engagement_snapshots_reject_cross_tenant_inserts(
    app_database: Database, scored: tuple[Tenant, Tenant]
) -> None:
    a, b = scored
    async with app_database.engine.connect() as connection:
        await _as_tenant(connection, a.org)
        with pytest.raises(DBAPIError, match="row-level security"):
            await connection.execute(
                text(
                    "INSERT INTO engagement_snapshots (id, organization_id, company_id, "
                    "model_version, status, factors, coverage, window_start, as_of, trigger) "
                    "VALUES (gen_random_uuid(), :b, :company, 'engagement-v1', "
                    "'insufficient_data', '[]', '{}', now(), now(), 'daily_refresh')"
                ),
                {"b": b.org, "company": b.company["id"]},
            )


@pytest.mark.parametrize(
    "statement",
    [
        "UPDATE engagement_snapshots SET score = 100",
        "DELETE FROM engagement_snapshots",
        "TRUNCATE engagement_snapshots",
    ],
)
async def test_engagement_snapshots_are_append_only_for_the_runtime_role(
    app_database: Database, scored: tuple[Tenant, Tenant], statement: str
) -> None:
    a, _ = scored
    async with app_database.engine.connect() as connection:
        await _as_tenant(connection, a.org)  # even the tenant's OWN rows
        with pytest.raises(DBAPIError, match="permission denied"):
            await connection.execute(text(statement))


async def test_engagement_candidates_function_is_narrow(
    runtime: AsyncConnection, scored: tuple[Tenant, Tenant]
) -> None:
    a, b = scored
    row = (
        await runtime.execute(
            text(
                "SELECT p.prosecdef, p.proconfig, "
                "has_function_privilege('revnex_app', p.oid, 'EXECUTE'), "
                "coalesce(array_to_string(p.proacl, ','), '') "
                "FROM pg_proc p WHERE p.proname = 'revnex_engagement_candidates'"
            )
        )
    ).one()
    assert row[0] is True  # SECURITY DEFINER
    assert any(setting.startswith("search_path=") for setting in row[1])
    assert row[2] is True
    assert not any(entry.startswith("=") for entry in row[3].split(",") if entry)  # not PUBLIC
    # Without any tenant context it returns identifiers only: both tenants' companies.
    result = await runtime.execute(
        text(
            "SELECT * FROM public.revnex_engagement_candidates("
            "'engagement-v1', now() - interval '3650 days', now() + interval '1 day', "
            "NULL, NULL, 1000)"
        )
    )
    assert list(result.keys()) == ["organization_id", "company_id"]
    pairs = {(str(r[0]), str(r[1])) for r in result}
    assert {(a.org, a.company["id"]), (b.org, b.company["id"])} <= pairs


# --- Buying signals (Sprint 4D-2): tenant-scoped, lifecycle-only updates, append-only events --


@pytest.fixture
async def signalled(tenants: tuple[Tenant, Tenant]) -> tuple[Tenant, Tenant]:
    """One manual buying signal (and its "created" event) per tenant."""
    for tenant in tenants:
        response = await tenant.owner.post(
            f"/api/v1/companies/{tenant.company['id']}/signals",
            json={"signal_type": "budget_confirmed", "reason": "Budget approved"},
        )
        assert response.status_code == 201, response.text
    return tenants


SIGNAL_TABLES = ("buying_signals", "buying_signal_events")


async def test_buying_signal_tables_are_tenant_scoped(
    app_database: Database, database: Database, signalled: tuple[Tenant, Tenant]
) -> None:
    a, b = signalled
    own: dict[str, int] = {}
    async with database.engine.connect() as owner:
        for table in SIGNAL_TABLES:
            # Each tenant has its manual signal (and, since Sprint 4D-3, the
            # derived new_opportunity signal of its fixture opportunity).
            own[table] = await _count(owner, table, "organization_id = :a", a=a.org)
            assert own[table] >= 1, table
            assert await _count(owner, table, "organization_id = :b", b=b.org) >= 1, table
        assert (
            await _count(
                owner, "buying_signals", "organization_id = :a AND source = 'manual'", a=a.org
            )
            == 1
        )
    for context in (None, str(uuid.uuid4())):  # no context / an unknown organization
        async with app_database.engine.connect() as connection:
            await _as_tenant(connection, context)
            for table in SIGNAL_TABLES:
                assert await _count(connection, table) == 0, (table, context)
    async with app_database.engine.connect() as connection:
        await _as_tenant(connection, a.org)
        for table in SIGNAL_TABLES:
            assert await _count(connection, table) == own[table], table  # only A's rows
            assert await _count(connection, table, "organization_id = :b", b=b.org) == 0, table
        # A lifecycle UPDATE aimed at B's signal touches nothing.
        result = await connection.execute(
            text("UPDATE buying_signals SET status_reason = 'x' WHERE organization_id = :b"),
            {"b": b.org},
        )
        assert result.rowcount == 0  # type: ignore[attr-defined]


async def test_buying_signal_tables_reject_cross_tenant_inserts(
    app_database: Database, database: Database, signalled: tuple[Tenant, Tenant]
) -> None:
    a, b = signalled
    async with database.engine.connect() as owner:
        b_signal = await owner.scalar(
            text("SELECT id FROM buying_signals WHERE organization_id = :b"), {"b": b.org}
        )
    statements = (
        "INSERT INTO buying_signals (organization_id, company_id, source, signal_type, severity, "
        "confidence, reason, observed_at) VALUES (:b, :company, 'manual', 'other', 'low', 'low', "
        "'r', now())",
        "INSERT INTO buying_signal_events (organization_id, signal_id, event_type) "
        "VALUES (:b, :signal, 'created')",
    )
    for statement in statements:
        async with app_database.engine.connect() as connection:
            await _as_tenant(connection, a.org)
            with pytest.raises(DBAPIError, match="row-level security"):
                await connection.execute(
                    text(statement), {"b": b.org, "company": b.company["id"], "signal": b_signal}
                )


@pytest.mark.parametrize(
    "statement",
    [
        "UPDATE buying_signal_events SET reason = 'rewritten'",  # history is append-only
        "DELETE FROM buying_signal_events",
        "TRUNCATE buying_signal_events",
        "DELETE FROM buying_signals",  # signals go only with their company
        "TRUNCATE buying_signals",
        "UPDATE buying_signals SET severity = 'low'",  # facts are immutable
        "UPDATE buying_signals SET reason = 'rewritten'",
        "UPDATE buying_signals SET organization_id = organization_id",
    ],
)
async def test_buying_signal_tables_refuse_rewrites_even_of_own_rows(
    app_database: Database, signalled: tuple[Tenant, Tenant], statement: str
) -> None:
    a, _ = signalled
    async with app_database.engine.connect() as connection:
        await _as_tenant(connection, a.org)
        with pytest.raises(DBAPIError, match="permission denied"):
            await connection.execute(text(statement))


async def test_buying_signals_grants_are_exactly_lifecycle_columns(
    runtime: AsyncConnection,
) -> None:
    table_privileges = (
        await runtime.execute(
            text(
                "SELECT table_name, privilege_type FROM information_schema.role_table_grants "
                "WHERE grantee = 'revnex_app' AND table_name = ANY(:tables) ORDER BY 1, 2"
            ),
            {"tables": list(SIGNAL_TABLES)},
        )
    ).all()
    assert [tuple(row) for row in table_privileges] == [
        ("buying_signal_events", "INSERT"),
        ("buying_signal_events", "SELECT"),
        ("buying_signals", "INSERT"),
        ("buying_signals", "SELECT"),
    ]
    updatable = (
        await runtime.execute(
            text(
                "SELECT column_name FROM information_schema.column_privileges "
                "WHERE grantee = 'revnex_app' AND table_name = 'buying_signals' "
                "AND privilege_type = 'UPDATE'"
            )
        )
    ).scalars()
    assert set(updatable) == {
        "status",
        "status_changed_at",
        "status_changed_by_user_id",
        "status_reason",
        "expires_at",
        "opportunity_id",
        "updated_at",
        # Sprint 4D-3 (refresh derived signals; manual rows protected by CHECKs):
        "evidence",
        "last_observed_at",
    }
    forced = (
        await runtime.execute(
            text(
                "SELECT relname FROM pg_class WHERE relname = ANY(:tables) "
                "AND relrowsecurity AND relforcerowsecurity"
            ),
            {"tables": list(SIGNAL_TABLES)},
        )
    ).scalars()
    assert set(forced) == set(SIGNAL_TABLES)


# --- Stored priorities (Sprint 4E-3b.1): tenant-scoped, column-restricted, no new functions --

PRIORITY_TABLES = ("company_priorities", "opportunity_priorities", "priority_fanout_requests")


@pytest.fixture
async def prioritized(
    app_database: Database, tenants: tuple[Tenant, Tenant]
) -> tuple[Tenant, Tenant]:
    """Per tenant: a pending company row, a pending orphan row, a fan-out request."""
    for tenant in tenants:
        org = uuid.UUID(tenant.org)
        async with app_database.session_factory() as session:
            await set_current_organization(session, org)
            await store.mark_companies_dirty(session, org, [uuid.UUID(tenant.company["id"])])
            await store.mark_orphans_dirty(session, org, [uuid.UUID(tenant.opportunity["id"])])
            await store.request_fanout(session, org, "USD")
            await session.commit()
    return tenants


async def test_priority_tables_are_tenant_scoped(
    app_database: Database, database: Database, prioritized: tuple[Tenant, Tenant]
) -> None:
    a, b = prioritized
    async with database.engine.connect() as owner:
        for table in PRIORITY_TABLES:
            assert await _count(owner, table, "organization_id = :a", a=a.org) == 1, table
            assert await _count(owner, table, "organization_id = :b", b=b.org) == 1, table
    for context in (None, str(uuid.uuid4())):  # no context / an unknown organization
        async with app_database.engine.connect() as connection:
            await _as_tenant(connection, context)
            for table in PRIORITY_TABLES:
                assert await _count(connection, table) == 0, (table, context)
    async with app_database.engine.begin() as connection:
        await _as_tenant(connection, a.org)
        for table in PRIORITY_TABLES:
            assert await _count(connection, table) == 1, table  # only A's row
            assert await _count(connection, table, "organization_id = :b", b=b.org) == 0, table
            updated = await connection.execute(
                text(f"UPDATE {table} SET updated_at = now() WHERE organization_id = :b"),
                {"b": b.org},
            )
            assert updated.rowcount == 0, table  # type: ignore[attr-defined]
        for table in PRIORITY_TABLES[:2]:  # the fan-out table has no DELETE at all
            deleted = await connection.execute(
                text(f"DELETE FROM {table} WHERE organization_id = :b"), {"b": b.org}
            )
            assert deleted.rowcount == 0, table  # type: ignore[attr-defined]
    async with database.engine.connect() as owner:  # B's rows are untouched
        for table in PRIORITY_TABLES:
            assert await _count(owner, table, "organization_id = :b", b=b.org) == 1, table


async def test_priority_tables_reject_cross_tenant_inserts(
    app_database: Database, prioritized: tuple[Tenant, Tenant]
) -> None:
    a, b = prioritized
    params = {
        "a": a.org,
        "b": b.org,
        "company": b.company["id"],
        "opportunity": b.opportunity["id"],
    }
    rls = (
        "INSERT INTO company_priorities (organization_id, company_id, model_version) "
        "VALUES (:b, :company, 'priority-v1')",
        "INSERT INTO opportunity_priorities (organization_id, opportunity_id, model_version) "
        "VALUES (:b, :opportunity, 'priority-v1')",
        "INSERT INTO priority_fanout_requests (organization_id, currency) VALUES (:b, 'EUR')",
    )
    for statement in rls:
        async with app_database.engine.connect() as connection:
            await _as_tenant(connection, a.org)
            with pytest.raises(DBAPIError, match="row-level security"):
                await connection.execute(text(statement), params)
    # Own organization, but ANOTHER tenant's company / opportunity: the composite FKs refuse.
    composite = (
        (
            "INSERT INTO company_priorities (organization_id, company_id, model_version) "
            "VALUES (:a, :company, 'priority-v1')",
            "fk_company_priorities_company_same_org",
        ),
        (
            "INSERT INTO opportunity_priorities (organization_id, opportunity_id, model_version) "
            "VALUES (:a, :opportunity, 'priority-v1')",
            "fk_opportunity_priorities_opportunity_same_org",
        ),
    )
    for statement, constraint in composite:
        async with app_database.engine.connect() as connection:
            await _as_tenant(connection, a.org)
            with pytest.raises(DBAPIError, match=constraint):
                await connection.execute(text(statement), params)


@pytest.mark.parametrize(
    "statement",
    [
        # Identity columns are never updatable (column-level grants).
        "UPDATE company_priorities SET organization_id = organization_id",
        "UPDATE company_priorities SET company_id = company_id",
        "UPDATE company_priorities SET id = id",
        "UPDATE company_priorities SET created_at = now()",
        "UPDATE opportunity_priorities SET organization_id = organization_id",
        "UPDATE opportunity_priorities SET opportunity_id = opportunity_id",
        "UPDATE opportunity_priorities SET created_at = now()",
        "UPDATE priority_fanout_requests SET organization_id = organization_id",
        "UPDATE priority_fanout_requests SET currency = 'EUR'",
        # Fan-out requests go only with their organization.
        "DELETE FROM priority_fanout_requests",
        # TRUNCATE ignores RLS, so it is never granted.
        "TRUNCATE company_priorities",
        "TRUNCATE opportunity_priorities",
        "TRUNCATE priority_fanout_requests",
    ],
)
async def test_priority_tables_refuse_identity_rewrites(
    app_database: Database, prioritized: tuple[Tenant, Tenant], statement: str
) -> None:
    a, _ = prioritized
    async with app_database.engine.connect() as connection:
        await _as_tenant(connection, a.org)
        with pytest.raises(DBAPIError, match="permission denied"):
            await connection.execute(text(statement))


async def test_the_generated_dirty_flag_cannot_be_written(
    app_database: Database, prioritized: tuple[Tenant, Tenant]
) -> None:
    a, _ = prioritized
    for table in PRIORITY_TABLES[:2]:
        async with app_database.engine.connect() as connection:
            await _as_tenant(connection, a.org)
            with pytest.raises(DBAPIError, match=r"permission denied|can only be updated to"):
                await connection.execute(text(f"UPDATE {table} SET dirty = false"))


async def test_priority_grants_policies_and_forced_rls_are_exact(
    runtime: AsyncConnection,
) -> None:
    tables = list(PRIORITY_TABLES)
    table_privileges = (
        await runtime.execute(
            text(
                "SELECT table_name, privilege_type FROM information_schema.role_table_grants "
                "WHERE grantee = 'revnex_app' AND table_name = ANY(:tables) ORDER BY 1, 2"
            ),
            {"tables": tables},
        )
    ).all()
    assert [tuple(row) for row in table_privileges] == [
        ("company_priorities", "DELETE"),
        ("company_priorities", "INSERT"),
        ("company_priorities", "SELECT"),
        ("opportunity_priorities", "DELETE"),
        ("opportunity_priorities", "INSERT"),
        ("opportunity_priorities", "SELECT"),
        ("priority_fanout_requests", "INSERT"),
        ("priority_fanout_requests", "SELECT"),
    ]
    expected_updates = {
        "company_priorities": set(
            intelligence_models.updatable_columns(
                intelligence_models.CompanyPriorityRecord, intelligence_models.COMPANY_IMMUTABLE
            )
        ),
        "opportunity_priorities": set(
            intelligence_models.updatable_columns(
                intelligence_models.OpportunityPriorityRecord,
                intelligence_models.OPPORTUNITY_IMMUTABLE,
            )
        ),
        "priority_fanout_requests": set(intelligence_models.FANOUT_UPDATABLE),
    }
    for table, expected in expected_updates.items():
        updatable = (
            await runtime.execute(
                text(
                    "SELECT column_name FROM information_schema.column_privileges "
                    "WHERE grantee = 'revnex_app' AND table_name = :table "
                    "AND privilege_type = 'UPDATE'"
                ),
                {"table": table},
            )
        ).scalars()
        assert set(updatable) == expected, table
        assert not {"id", "organization_id", "created_at", "dirty"} & expected
    public = await runtime.scalar(
        text(
            "SELECT count(*) FROM information_schema.role_table_grants "
            "WHERE grantee = 'PUBLIC' AND table_name = ANY(:tables)"
        ),
        {"tables": tables},
    )
    assert public == 0
    forced = (
        await runtime.execute(
            text(
                "SELECT relname FROM pg_class WHERE relname = ANY(:tables) "
                "AND relrowsecurity AND relforcerowsecurity"
            ),
            {"tables": tables},
        )
    ).scalars()
    assert set(forced) == set(PRIORITY_TABLES)
    policies = (
        await runtime.execute(
            text(
                "SELECT tablename, policyname, cmd, array_to_string(roles, ',') "
                "FROM pg_policies WHERE tablename = ANY(:tables) ORDER BY 1, 2"
            ),
            {"tables": tables},
        )
    ).all()
    expected_policies = [
        (table, f"{table}_tenant_{command.lower()}", command, "revnex_app")
        for table, commands in (
            ("company_priorities", ("DELETE", "INSERT", "SELECT", "UPDATE")),
            ("opportunity_priorities", ("DELETE", "INSERT", "SELECT", "UPDATE")),
            ("priority_fanout_requests", ("INSERT", "SELECT", "UPDATE")),
        )
        for command in commands
    ]
    # Migration 0014: one SELECT policy per table for the discovery-owner role ONLY.
    expected_policies += [
        (table, f"{table}_discovery_select", "SELECT", "revnex_priority_discovery")
        for table in PRIORITY_TABLES
    ]
    # No owner policies, nothing for any other role.
    assert [tuple(row) for row in policies] == sorted(expected_policies)


async def test_security_definer_functions_are_exactly_the_reviewed_ones(
    runtime: AsyncConnection,
) -> None:
    """The four existing cross-tenant lookups (owned by the migration owner)
    plus migration 0014's discovery function, owned by the narrow NOLOGIN
    role revnex_priority_discovery (tests/integration/test_worker_security.py)."""
    definers = (
        await runtime.execute(
            text(
                "SELECT p.proname, pg_get_userbyid(p.proowner) FROM pg_proc p "
                "JOIN pg_namespace n ON n.oid = p.pronamespace "
                "WHERE n.nspname = 'public' AND p.prosecdef ORDER BY 1"
            )
        )
    ).all()
    owner = await runtime.scalar(
        text(
            "SELECT pg_get_userbyid(proowner) FROM pg_proc "
            "WHERE proname = 'revnex_engagement_candidates'"
        )
    )
    assert [tuple(row) for row in definers] == [
        ("revnex_engagement_candidates", owner),
        ("revnex_integration_due_work", owner),
        ("revnex_priority_due_work", "revnex_priority_discovery"),
        ("revnex_route_salesforce_webhook", owner),
        ("revnex_route_webhook", owner),
    ]
    assert owner != "revnex_priority_discovery"
