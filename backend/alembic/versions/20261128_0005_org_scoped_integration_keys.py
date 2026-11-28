"""Organization-aware unique keys on the integration tables.

Revision ID: 0005
Revises: 0004
Create Date: 2026-11-28

Why: the project rule is "include organization_id in unique constraints".
Migration 0004 keyed six integration constraints on integration_connection_id
alone. That was not a tenant-isolation hole (a connection belongs to exactly
one organization, enforced by the composite (organization_id,
integration_connection_id) foreign keys, and RLS hides other tenants' rows),
but it was inconsistent with the rest of the schema. Leading with
organization_id also gives each composite foreign key a matching index.

Data safety: because every connection belongs to exactly one organization,
(organization_id, connection, x) is unique exactly when (connection, x) is.
Existing rows therefore satisfy the new keys (upgrade) and the old keys
(downgrade); no data is changed or deleted. Grants and RLS policies are
untouched. Everything runs in one transaction (PostgreSQL transactional DDL),
so other sessions never see a moment without the constraint.

Deliberately unchanged: integration_oauth_states.state_hash stays globally
unique (like the refresh/reset token hashes): a random secret's hash must
identify exactly one pending flow.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0005"
down_revision: str | None = "0004"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

# table -> (old name, new name, old columns, new columns)
_CONSTRAINTS = (
    (
        "integration_credentials",
        "uq_integration_credentials_integration_connection_id",
        "uq_integration_credentials_connection",
        ["integration_connection_id"],
        ["organization_id", "integration_connection_id"],
    ),
    (
        "sync_cursors",
        "uq_sync_cursors_integration_connection_id_object_type",
        "uq_sync_cursors_connection_object",
        ["integration_connection_id", "object_type"],
        ["organization_id", "integration_connection_id", "object_type"],
    ),
    (
        "external_record_mappings",
        "uq_external_record_mappings_external_id",
        "uq_external_record_mappings_external_id",
        ["integration_connection_id", "object_type", "external_record_id"],
        ["organization_id", "integration_connection_id", "object_type", "external_record_id"],
    ),
    (
        "external_objects",
        "uq_external_objects_external_id",
        "uq_external_objects_external_id",
        ["integration_connection_id", "object_type", "external_record_id"],
        ["organization_id", "integration_connection_id", "object_type", "external_record_id"],
    ),
    (
        "webhook_events",
        "uq_webhook_events_integration_connection_id_external_event_id",
        "uq_webhook_events_connection_event",
        ["integration_connection_id", "external_event_id"],
        ["organization_id", "integration_connection_id", "external_event_id"],
    ),
)

_ACTIVE_JOB_INDEX = "uq_sync_jobs_one_active_per_object"  # name used by jobs.py
_ACTIVE = sa.text("status IN ('pending', 'running')")


def _swap(*, to_new: bool) -> None:
    for table, old_name, new_name, old_columns, new_columns in _CONSTRAINTS:
        drop_name, create_name = (old_name, new_name) if to_new else (new_name, old_name)
        columns = new_columns if to_new else old_columns
        op.drop_constraint(drop_name, table, type_="unique")
        op.create_unique_constraint(create_name, table, columns)
    op.drop_index(_ACTIVE_JOB_INDEX, table_name="sync_jobs", postgresql_where=_ACTIVE)
    op.create_index(
        _ACTIVE_JOB_INDEX,
        "sync_jobs",
        ["organization_id", "integration_connection_id", "object_type"]
        if to_new
        else ["integration_connection_id", "object_type"],
        unique=True,
        postgresql_where=_ACTIVE,
    )


def upgrade() -> None:
    _swap(to_new=True)


def downgrade() -> None:
    _swap(to_new=False)
