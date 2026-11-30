"""Sprint 4E-3b.2b: worker security foundation (worker role, priority discovery).

Revision ID: 0014
Revises: 0013
Create Date: 2026-11-30

Hand-written (no table changes). Two SERVER-WIDE roles, like ``revnex_app``
(migration 0003): created only if missing, their attributes re-asserted on
every upgrade, never dropped (other databases on the server share them).

* ``revnex_worker`` - the background worker's login (password set by
  ``python -m app.db.provision`` from WORKER_DATABASE_URL). NOSUPERUSER,
  NOBYPASSRLS, NOCREATEDB, NOCREATEROLE, NOREPLICATION, NOINHERIT; member of
  ``revnex_app`` WITH INHERIT TRUE, SET FALSE: it inherits exactly the API's
  privileges and Row-Level Security policies (and nothing else), and cannot
  SET ROLE to revnex_app. ``revnex_app`` is never a member of it.
* ``revnex_priority_discovery`` - owner of the discovery function only.
  NOLOGIN, no members, the same NO* attributes, no CREATE / TEMP / CONNECT,
  no write privilege: column-level SELECT on exactly the columns the function
  reads, plus SELECT policies ``<table>_discovery_select`` that apply to this
  role ONLY.

``public.revnex_priority_due_work(kind, model_version, now, after_org,
after_id, limit)`` - SECURITY DEFINER (runs as the discovery role, so even a
flaw could only read those identifier columns), PL/pgSQL, fixed search_path
``pg_catalog, public, pg_temp``, schema-qualified, no dynamic SQL. Returns
IDENTIFIERS ONLY ``(organization_id, entity_id)``, keyset-paged on
``(organization_id, entity_id)``: both cursor values NULL = first page, both
set = after the cursor, exactly one NULL = error 22023. Kinds:
company_due / orphan_due (dirty OR valid_until IS NULL OR valid_until <= now
OR model_version <> expected, and retry_after not in the future; Phase 2b-2's
planned ``store.record_failure``, which does not exist yet, must use exactly
this four-part due condition), company_missing /
orphan_missing (entities without a priority row), fanout (pending requests).
Unknown kinds and NULL arguments raise 22023. EXECUTE: revnex_worker only
(not PUBLIC, not revnex_app).

Requires PostgreSQL 16 or later: ``GRANT ... WITH INHERIT TRUE, SET FALSE``
(per-membership options) does not exist before 16 (local and CI use 17).

The owner change needs a superuser migration owner (as here). On a managed
PostgreSQL whose migration owner is not a superuser, that owner must be able
to SET ROLE to revnex_priority_discovery and the role needs CREATE on
``public`` for ALTER FUNCTION ... OWNER TO; nothing of that is granted here.

Downgrade removes this DATABASE's objects only: the function, the discovery
policies and the discovery role's column grants. Both roles and the
membership are kept (server-wide; dropping them would affect other databases).
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0014"
down_revision: str | None = "0013"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

APP_ROLE = "revnex_app"
WORKER_ROLE = "revnex_worker"
DISCOVERY_ROLE = "revnex_priority_discovery"
FUNCTION = "public.revnex_priority_due_work(text, text, timestamptz, uuid, uuid, integer)"
_NO_PRIVILEGES = "NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS NOINHERIT"
# Exactly the columns the function reads (SELECT list, WHERE, ORDER BY, joins).
DISCOVERY_COLUMNS: dict[str, tuple[str, ...]] = {
    "companies": ("organization_id", "id"),
    "opportunities": ("organization_id", "id", "company_id", "status"),
    "company_priorities": (
        "organization_id",
        "company_id",
        "model_version",
        "dirty",
        "valid_until",
        "retry_after",
    ),
    "opportunity_priorities": (
        "organization_id",
        "opportunity_id",
        "company_id",
        "model_version",
        "dirty",
        "valid_until",
        "retry_after",
    ),
    "priority_fanout_requests": (
        "organization_id",
        "id",
        "generation",
        "processed_generation",
        "retry_after",
    ),
}

_FUNCTION_BODY = r"""
CREATE FUNCTION public.revnex_priority_due_work(
    p_kind text,
    p_model_version text,
    p_now timestamptz,
    p_after_org uuid,
    p_after_id uuid,
    p_limit integer
)
RETURNS TABLE (organization_id uuid, entity_id uuid)
LANGUAGE plpgsql STABLE SECURITY DEFINER
SET search_path = pg_catalog, public, pg_temp
AS $function$
#variable_conflict use_column
DECLARE
  v_limit integer := LEAST(GREATEST(COALESCE(p_limit, 1), 1), 1000);
  v_cursor boolean;
BEGIN
  IF p_kind IS NULL OR p_now IS NULL OR p_model_version IS NULL THEN
    RAISE EXCEPTION 'invalid priority work request' USING ERRCODE = '22023';
  END IF;
  IF (p_after_org IS NULL) <> (p_after_id IS NULL) THEN
    RAISE EXCEPTION 'invalid priority work cursor' USING ERRCODE = '22023';
  END IF;
  v_cursor := p_after_org IS NOT NULL;

  IF p_kind = 'company_due' THEN
    RETURN QUERY
      SELECT cp.organization_id, cp.company_id
      FROM public.company_priorities cp
      WHERE (cp.dirty OR cp.valid_until IS NULL OR cp.valid_until <= p_now
             OR cp.model_version <> p_model_version)
        AND (cp.retry_after IS NULL OR cp.retry_after <= p_now)
        AND (NOT v_cursor
             OR (cp.organization_id, cp.company_id) > (p_after_org, p_after_id))
      ORDER BY cp.organization_id, cp.company_id
      LIMIT v_limit;
  ELSIF p_kind = 'company_missing' THEN
    RETURN QUERY
      SELECT c.organization_id, c.id
      FROM public.companies c
      WHERE NOT EXISTS (
              SELECT 1 FROM public.company_priorities cp
              WHERE cp.organization_id = c.organization_id AND cp.company_id = c.id)
        AND (NOT v_cursor OR (c.organization_id, c.id) > (p_after_org, p_after_id))
      ORDER BY c.organization_id, c.id
      LIMIT v_limit;
  ELSIF p_kind = 'orphan_due' THEN
    RETURN QUERY
      SELECT op.organization_id, op.opportunity_id
      FROM public.opportunity_priorities op
      WHERE op.company_id IS NULL
        AND (op.dirty OR op.valid_until IS NULL OR op.valid_until <= p_now
             OR op.model_version <> p_model_version)
        AND (op.retry_after IS NULL OR op.retry_after <= p_now)
        AND (NOT v_cursor
             OR (op.organization_id, op.opportunity_id) > (p_after_org, p_after_id))
      ORDER BY op.organization_id, op.opportunity_id
      LIMIT v_limit;
  ELSIF p_kind = 'orphan_missing' THEN
    RETURN QUERY
      SELECT o.organization_id, o.id
      FROM public.opportunities o
      WHERE o.company_id IS NULL
        AND o.status = 'open'
        AND NOT EXISTS (
              SELECT 1 FROM public.opportunity_priorities op
              WHERE op.organization_id = o.organization_id AND op.opportunity_id = o.id)
        AND (NOT v_cursor OR (o.organization_id, o.id) > (p_after_org, p_after_id))
      ORDER BY o.organization_id, o.id
      LIMIT v_limit;
  ELSIF p_kind = 'fanout' THEN
    RETURN QUERY
      SELECT f.organization_id, f.id
      FROM public.priority_fanout_requests f
      WHERE f.processed_generation < f.generation
        AND (f.retry_after IS NULL OR f.retry_after <= p_now)
        AND (NOT v_cursor OR (f.organization_id, f.id) > (p_after_org, p_after_id))
      ORDER BY f.organization_id, f.id
      LIMIT v_limit;
  ELSE
    RAISE EXCEPTION 'unknown priority work kind' USING ERRCODE = '22023';
  END IF;
END
$function$
"""


def _role(name: str, *, nologin: bool) -> None:
    op.execute(
        f"""
        DO $$
        BEGIN
          IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname = '{name}') THEN
            CREATE ROLE {name} NOLOGIN NOINHERIT;
          END IF;
        END
        $$
        """
    )
    # Re-asserted on every run, in case someone changed the role by hand. The
    # worker's LOGIN is left alone (provisioning grants it with a password).
    op.execute(f"ALTER ROLE {name} {_NO_PRIVILEGES}{' NOLOGIN' if nologin else ''}")


def upgrade() -> None:
    _role(WORKER_ROLE, nologin=False)
    _role(DISCOVERY_ROLE, nologin=True)
    op.execute(f"GRANT {APP_ROLE} TO {WORKER_ROLE} WITH INHERIT TRUE, SET FALSE")

    for table, columns in DISCOVERY_COLUMNS.items():
        selected = ", ".join(columns)
        op.execute(f"GRANT SELECT ({selected}) ON TABLE public.{table} TO {DISCOVERY_ROLE}")
        op.execute(
            f"CREATE POLICY {table}_discovery_select ON public.{table} "
            f"FOR SELECT TO {DISCOVERY_ROLE} USING (true)"
        )

    op.execute(_FUNCTION_BODY)
    op.execute(f"ALTER FUNCTION {FUNCTION} OWNER TO {DISCOVERY_ROLE}")
    op.execute(f"REVOKE ALL ON FUNCTION {FUNCTION} FROM PUBLIC")
    op.execute(f"GRANT EXECUTE ON FUNCTION {FUNCTION} TO {WORKER_ROLE}")


def downgrade() -> None:
    # This database's objects only; the server-wide roles and the membership stay.
    op.execute(f"DROP FUNCTION IF EXISTS {FUNCTION}")
    for table in DISCOVERY_COLUMNS:
        op.execute(f"DROP POLICY IF EXISTS {table}_discovery_select ON public.{table}")
        op.execute(f"REVOKE ALL ON TABLE public.{table} FROM {DISCOVERY_ROLE}")
