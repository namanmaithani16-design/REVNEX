"""Database-level tenant context for PostgreSQL Row-Level Security (RLS).

The API connects as the restricted role ``revnex_app``. Row-Level Security
policies (migration 0003) only show that role the rows of the organization
named by two *transaction-local* settings:

* ``app.current_user_id``          set once the user is authenticated
* ``app.current_organization_id``  set once the membership is verified

Why transaction-local (``set_config(..., is_local => true)``)?
    The value disappears when the transaction ends (COMMIT or ROLLBACK). A
    pooled connection handed to the next request therefore starts with NO
    tenant, and sees no tenant rows, even if a request crashed half-way.

Why an ``after_begin`` hook?
    Services sometimes commit and then keep querying, which starts a NEW
    transaction. The ids are remembered on the ``Session`` (``session.info``,
    which lives for one request only) and re-applied at the start of every
    transaction of that session.

This is a second safety net. The application still verifies membership and
filters every query by ``organization_id``; RLS catches a query that forgot to.
"""

import uuid
from typing import Any

from sqlalchemy import event, text
from sqlalchemy.engine import Connection
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Session, SessionTransaction

USER_SETTING = "app.current_user_id"
ORGANIZATION_SETTING = "app.current_organization_id"

_INFO_KEY = "revnex.tenant_context"
_APPLY = text(
    f"SELECT set_config('{USER_SETTING}', :user_id, true), "
    f"set_config('{ORGANIZATION_SETTING}', :organization_id, true)"
)


class TenantSession(Session):
    """Sync session class behind every ``AsyncSession`` of the app."""


def _params(info: dict[str, Any]) -> dict[str, str]:
    context: dict[str, uuid.UUID | None] = info.get(_INFO_KEY, {})
    user_id = context.get("user_id")
    organization_id = context.get("organization_id")
    # '' means "not set"; the SQL helper functions turn it into NULL.
    return {
        "user_id": str(user_id) if user_id else "",
        "organization_id": str(organization_id) if organization_id else "",
    }


@event.listens_for(TenantSession, "after_begin")
def _apply_tenant_context(
    session: Session, transaction: SessionTransaction, connection: Connection
) -> None:
    if session.info.get(_INFO_KEY):
        connection.execute(_APPLY, _params(session.info))


async def _set(session: AsyncSession, key: str, value: uuid.UUID | None) -> None:
    context: dict[str, uuid.UUID | None] = session.info.setdefault(_INFO_KEY, {})
    context[key] = value
    if session.in_transaction():
        # The current transaction already began; apply now. Later
        # transactions get it from the after_begin hook.
        await session.execute(_APPLY, _params(session.info))


async def set_current_user(session: AsyncSession, user_id: uuid.UUID | None) -> None:
    """Declare the authenticated user (lets RLS show them their own memberships)."""
    await _set(session, "user_id", user_id)


async def set_current_organization(
    session: AsyncSession, organization_id: uuid.UUID | None
) -> None:
    """Declare the organization this request acts on.

    Call ONLY after the application has verified the user's access to it.
    """
    await _set(session, "organization_id", organization_id)


def current_tenant(session: AsyncSession) -> dict[str, uuid.UUID | None]:
    """The ids remembered on this session (for tests and diagnostics)."""
    return dict(session.info.get(_INFO_KEY, {}))
