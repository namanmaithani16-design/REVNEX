"""Least-privilege runtime role and PostgreSQL Row-Level Security.

Revision ID: 0003
Revises: 0002
Create Date: 2026-11-28

What this migration does (reviewed by hand; Alembic cannot autogenerate it):

1. Creates the role ``revnex_app`` if it does not exist: NOLOGIN, no
   superuser / CREATEDB / CREATEROLE / REPLICATION / BYPASSRLS. It gets a
   password and LOGIN separately (``python -m app.db.provision``), so no
   secret ever appears in a migration. Roles are cluster-wide, so the same
   role serves ``revnex`` and ``revnex_test``; grants are per database.
2. Grants that role only the table privileges the API needs (no DDL, no
   TRUNCATE; audit_events is insert/read only; no DELETE on users/organizations).
3. Enables and FORCES Row-Level Security on the organization-owned tables,
   with one policy per command (SELECT / INSERT / UPDATE / DELETE) that only
   matches rows of the organization in the transaction-local setting
   ``app.current_organization_id`` (see app/db/tenancy.py).

Missing context -> the helper functions return NULL -> ``x = NULL`` is never
true -> no rows. A malformed value raises an error (fails closed).

Data is not modified. Downgrade drops the policies and grants, but keeps the
role (other databases in the cluster may still use it).
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0003"
down_revision: str | None = "0002"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

APP_ROLE = "revnex_app"

# Tables whose rows all belong to exactly one organization.
TENANT_TABLES = ("companies", "contacts", "leads")

# Privileges the API needs, table by table (least privilege).
GRANTS = {
    "users": "SELECT, INSERT, UPDATE",
    "auth_sessions": "SELECT, INSERT, UPDATE, DELETE",  # DELETE: expired-session cleanup
    "refresh_tokens": "SELECT, INSERT, UPDATE, DELETE",
    "password_reset_tokens": "SELECT, INSERT, UPDATE, DELETE",
    "organizations": "SELECT, INSERT, UPDATE",
    "organization_memberships": "SELECT, INSERT, UPDATE, DELETE",
    "companies": "SELECT, INSERT, UPDATE, DELETE",
    "contacts": "SELECT, INSERT, UPDATE, DELETE",
    "leads": "SELECT, INSERT, UPDATE, DELETE",
    "audit_events": "SELECT, INSERT",  # append-only for the application
    "alembic_version": "SELECT",
}

RLS_TABLES = (*TENANT_TABLES, "organizations", "organization_memberships", "audit_events")

CURRENT_ORG = "public.revnex_current_organization_id()"
CURRENT_USER = "public.revnex_current_user_id()"


def _policies() -> list[str]:
    statements: list[str] = []
    for table in TENANT_TABLES:
        match = f"organization_id = {CURRENT_ORG}"
        statements += [
            f"CREATE POLICY {table}_tenant_select ON {table} FOR SELECT TO {APP_ROLE} "
            f"USING ({match})",
            f"CREATE POLICY {table}_tenant_insert ON {table} FOR INSERT TO {APP_ROLE} "
            f"WITH CHECK ({match})",
            # WITH CHECK also stops a row from being moved to another tenant.
            f"CREATE POLICY {table}_tenant_update ON {table} FOR UPDATE TO {APP_ROLE} "
            f"USING ({match}) WITH CHECK ({match})",
            f"CREATE POLICY {table}_tenant_delete ON {table} FOR DELETE TO {APP_ROLE} "
            f"USING ({match})",
        ]

    # Organizations: visible when selected, or when the user is a member
    # (needed to list "my organizations" before one is selected).
    statements += [
        f"CREATE POLICY organizations_tenant_select ON organizations FOR SELECT TO {APP_ROLE} "
        f"USING (id = {CURRENT_ORG} OR EXISTS ("
        f"SELECT 1 FROM organization_memberships m "
        f"WHERE m.organization_id = organizations.id AND m.user_id = {CURRENT_USER}))",
        f"CREATE POLICY organizations_tenant_insert ON organizations FOR INSERT TO {APP_ROLE} "
        f"WITH CHECK (id = {CURRENT_ORG})",
        f"CREATE POLICY organizations_tenant_update ON organizations FOR UPDATE TO {APP_ROLE} "
        f"USING (id = {CURRENT_ORG}) WITH CHECK (id = {CURRENT_ORG})",
        # No DELETE policy (and no DELETE privilege): organizations cannot be deleted yet.
    ]

    # Memberships: a user always sees their OWN memberships (organization
    # list, pending invitations); everything else needs the organization.
    match = f"organization_id = {CURRENT_ORG}"
    statements += [
        f"CREATE POLICY organization_memberships_tenant_select ON organization_memberships "
        f"FOR SELECT TO {APP_ROLE} USING ({match} OR user_id = {CURRENT_USER})",
        f"CREATE POLICY organization_memberships_tenant_insert ON organization_memberships "
        f"FOR INSERT TO {APP_ROLE} WITH CHECK ({match})",
        f"CREATE POLICY organization_memberships_tenant_update ON organization_memberships "
        f"FOR UPDATE TO {APP_ROLE} USING ({match}) WITH CHECK ({match})",
        f"CREATE POLICY organization_memberships_tenant_delete ON organization_memberships "
        f"FOR DELETE TO {APP_ROLE} USING ({match})",
    ]

    # Audit events: readable only within the selected organization.
    # Events without an organization (e.g. failed logins) can be written but
    # never read back by the application role. No UPDATE/DELETE policies.
    statements += [
        f"CREATE POLICY audit_events_tenant_select ON audit_events FOR SELECT TO {APP_ROLE} "
        f"USING ({match})",
        f"CREATE POLICY audit_events_tenant_insert ON audit_events FOR INSERT TO {APP_ROLE} "
        f"WITH CHECK (organization_id IS NULL OR {match})",
    ]
    return statements


def upgrade() -> None:
    # 1. The runtime role (no password, no login yet).
    op.execute(
        f"""
        DO $$
        BEGIN
          IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname = '{APP_ROLE}') THEN
            CREATE ROLE {APP_ROLE} NOLOGIN;
          END IF;
        END
        $$
        """
    )
    # Re-asserted on every run, in case someone changed the role by hand.
    op.execute(
        f"ALTER ROLE {APP_ROLE} NOSUPERUSER NOCREATEDB NOCREATEROLE "
        "NOREPLICATION NOBYPASSRLS NOINHERIT"
    )

    # 2. Privileges.
    op.execute(
        f"""
        DO $$
        BEGIN
          EXECUTE format('REVOKE ALL ON DATABASE %I FROM PUBLIC', current_database());
          EXECUTE format('GRANT CONNECT ON DATABASE %I TO {APP_ROLE}', current_database());
        END
        $$
        """
    )
    op.execute("REVOKE CREATE ON SCHEMA public FROM PUBLIC")
    op.execute(f"GRANT USAGE ON SCHEMA public TO {APP_ROLE}")
    for table, privileges in GRANTS.items():
        op.execute(f"GRANT {privileges} ON TABLE {table} TO {APP_ROLE}")

    # 3. Tenant-context helpers. '' (setting cleared at transaction end) and
    #    "never set" both become NULL; anything else must be a valid UUID.
    for name, setting in (
        ("revnex_current_organization_id", "app.current_organization_id"),
        ("revnex_current_user_id", "app.current_user_id"),
    ):
        op.execute(
            f"""
            CREATE FUNCTION public.{name}() RETURNS uuid
            LANGUAGE sql STABLE PARALLEL SAFE
            SET search_path = pg_catalog
            AS $$ SELECT NULLIF(current_setting('{setting}', true), '')::uuid $$
            """
        )
        op.execute(f"REVOKE ALL ON FUNCTION public.{name}() FROM PUBLIC")
        op.execute(f"GRANT EXECUTE ON FUNCTION public.{name}() TO {APP_ROLE}")

    # 4. Row-Level Security. FORCE makes it apply to the table owner too
    #    (superusers still bypass it, which is why the API must not be one).
    for table in RLS_TABLES:
        op.execute(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY")
        op.execute(f"ALTER TABLE {table} FORCE ROW LEVEL SECURITY")
    for statement in _policies():
        op.execute(statement)


def downgrade() -> None:
    for table in RLS_TABLES:
        op.execute(
            f"""
            DO $$
            DECLARE p record;
            BEGIN
              FOR p IN SELECT policyname FROM pg_policies
                       WHERE schemaname = 'public' AND tablename = '{table}'
              LOOP
                EXECUTE format('DROP POLICY %I ON {table}', p.policyname);
              END LOOP;
            END
            $$
            """
        )
        op.execute(f"ALTER TABLE {table} NO FORCE ROW LEVEL SECURITY")
        op.execute(f"ALTER TABLE {table} DISABLE ROW LEVEL SECURITY")
    op.execute("DROP FUNCTION IF EXISTS public.revnex_current_organization_id()")
    op.execute("DROP FUNCTION IF EXISTS public.revnex_current_user_id()")

    for table in GRANTS:
        op.execute(f"REVOKE ALL ON TABLE {table} FROM {APP_ROLE}")
    op.execute(f"REVOKE USAGE ON SCHEMA public FROM {APP_ROLE}")
    op.execute(
        f"""
        DO $$
        BEGIN
          EXECUTE format('REVOKE CONNECT ON DATABASE %I FROM {APP_ROLE}', current_database());
          -- PostgreSQL's defaults for a new database.
          EXECUTE format('GRANT CONNECT, TEMPORARY ON DATABASE %I TO PUBLIC', current_database());
        END
        $$
        """
    )
    # The role itself is kept: it is cluster-wide and may be used by another
    # database (e.g. revnex and revnex_test share it).
