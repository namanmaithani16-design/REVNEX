"""Tenant-scoped data access.

``OrganizationRepository`` is created with ONE organization id and every
query it builds is filtered by it. There is deliberately no "get by id
without organization" method: looking up another tenant's record id simply
returns nothing (-> 404), which is what prevents IDOR (insecure direct object
reference) attacks.
"""

import uuid
from collections.abc import Sequence
from typing import Any

from sqlalchemy import Select, func, select
from sqlalchemy.exc import DBAPIError, IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import InstrumentedAttribute

from app.db.base import OrganizationScopedMixin
from app.schemas.common import PageParams


class OrganizationRepository[ModelT: OrganizationScopedMixin]:
    model: type[ModelT]

    def __init__(self, session: AsyncSession, organization_id: uuid.UUID) -> None:
        self.session = session
        self.organization_id = organization_id

    def scoped(self) -> Select[ModelT]:
        return select(self.model).where(self.model.organization_id == self.organization_id)

    async def get(self, record_id: uuid.UUID, *, lock: bool = False) -> ModelT | None:
        query = self.scoped().where(self.model.id == record_id)
        if lock:
            query = query.with_for_update()
        record: ModelT | None = await self.session.scalar(query)
        return record

    def add(self, record: ModelT) -> ModelT:
        # Records are always created in the repository's organization,
        # whatever the caller set.
        record.organization_id = self.organization_id
        self.session.add(record)
        return record

    async def paginate(
        self, query: Select[ModelT], paging: PageParams
    ) -> tuple[Sequence[ModelT], int]:
        total = await self.session.scalar(
            select(func.count()).select_from(query.order_by(None).subquery())
        )
        rows = await self.session.scalars(query.limit(paging.page_size).offset(paging.offset))
        return rows.all(), int(total or 0)


def apply_sort(
    query: Select[Any], sort: str, columns: dict[str, InstrumentedAttribute[Any]], tiebreak: Any
) -> Select[Any]:
    """``sort`` is 'field' or '-field' (descending); only whitelisted fields."""
    descending = sort.startswith("-")
    column = columns[sort.lstrip("-")]
    return query.order_by(column.desc() if descending else column.asc(), tiebreak)


def is_data_error(exc: DBAPIError) -> bool:
    """PostgreSQL refused a VALUE (SQLSTATE class 22, "data exception"), or the
    driver could not encode it. Never true for a lost connection, a timeout, a
    deadlock or a wrong statement: those are not the fault of the data."""
    if exc.connection_invalidated:
        return False
    if str(getattr(exc.orig, "sqlstate", None) or "").startswith("22"):
        return True
    # asyncpg's client-side DataError ("invalid input for query argument") is the
    # only one of its errors that is a ValueError.
    return isinstance(getattr(exc.orig, "__cause__", None), ValueError)


def violated_constraint(exc: IntegrityError) -> str | None:
    """Name of the PostgreSQL constraint behind an IntegrityError (asyncpg)."""
    for candidate in (getattr(exc.orig, "__cause__", None), exc.orig):
        name = getattr(candidate, "constraint_name", None)
        if name:
            return str(name)
    return None
