"""Initial baseline.

Establishes the migration history for REVNEX. Sprint 1 deliberately creates no
business tables; applying this revision only creates Alembic's own
``alembic_version`` bookkeeping table. Sprint 2 (tenants, users, auth) builds
on top of this revision.

Revision ID: 0001
Revises:
Create Date: 2026-11-26
"""

from collections.abc import Sequence

revision: str = "0001"
down_revision: str | None = None
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    pass


def downgrade() -> None:
    pass
