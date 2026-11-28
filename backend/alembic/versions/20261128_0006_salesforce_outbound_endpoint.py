"""Salesforce change notifications: per-connection inbound endpoint secret.

Revision ID: 0006
Revises: 0005
Create Date: 2026-11-28

Salesforce Outbound Messages are not signed, so REVNEX authenticates them
with a random secret that is part of the endpoint URL (shown once to an
admin, who pastes it into Salesforce). Only its SHA-256 hash is stored, like
refresh-token hashes, and the hash is globally unique.

Because the request is unauthenticated, finding the connection is a cross-
tenant lookup. As in 0004, it goes through one narrow SECURITY DEFINER
function that returns identifiers only (plus the Salesforce organization id
needed to check the message), for active Salesforce connections.

Adds two NULLable columns: existing rows are untouched (no endpoint). Grants
and RLS policies are unchanged (revnex_app already has SELECT/INSERT/UPDATE on
integration_connections; RLS still applies to every normal query).
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0006"
down_revision: str | None = "0005"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

APP_ROLE = "revnex_app"
_FUNCTION = "revnex_route_salesforce_webhook(text)"


def upgrade() -> None:
    op.add_column(
        "integration_connections",
        sa.Column("webhook_secret_hash", sa.String(length=64), nullable=True),
    )
    op.add_column(
        "integration_connections",
        sa.Column("webhook_secret_created_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.create_unique_constraint(
        "uq_integration_connections_webhook_secret",
        "integration_connections",
        ["webhook_secret_hash"],
    )
    op.execute(
        """
        CREATE FUNCTION public.revnex_route_salesforce_webhook(p_secret_hash text)
        RETURNS TABLE (connection_id uuid, organization_id uuid, external_account_id text)
        LANGUAGE sql STABLE SECURITY DEFINER
        SET search_path = pg_catalog, public
        AS $$
          SELECT c.id, c.organization_id, c.external_account_id::text
          FROM public.integration_connections c
          WHERE c.provider = 'salesforce'
            AND c.webhook_secret_hash = p_secret_hash
            AND c.status IN ('connected', 'error')
        $$
        """
    )
    op.execute(f"REVOKE ALL ON FUNCTION public.{_FUNCTION} FROM PUBLIC")
    op.execute(f"GRANT EXECUTE ON FUNCTION public.{_FUNCTION} TO {APP_ROLE}")


def downgrade() -> None:
    op.execute(f"DROP FUNCTION IF EXISTS public.{_FUNCTION}")
    op.drop_constraint(
        "uq_integration_connections_webhook_secret", "integration_connections", type_="unique"
    )
    op.drop_column("integration_connections", "webhook_secret_created_at")
    op.drop_column("integration_connections", "webhook_secret_hash")
