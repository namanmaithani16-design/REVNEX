"""Async database engine and session management.

``Database`` owns one connection pool for the lifetime of the process. It is
created in the FastAPI lifespan, stored on ``app.state`` and handed to
endpoints through dependency injection, which makes it easy to replace in tests.
"""

from collections.abc import AsyncIterator
from typing import Annotated

from fastapi import Depends, Request
from sqlalchemy import text
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

from app.core.config import Settings


class Database:
    def __init__(self, engine: AsyncEngine) -> None:
        self.engine = engine
        self.session_factory = async_sessionmaker(
            engine, class_=AsyncSession, expire_on_commit=False, autoflush=False
        )

    @classmethod
    def from_settings(cls, settings: Settings) -> "Database":
        engine = create_async_engine(
            settings.database_url.get_secret_value(),
            pool_size=settings.database_pool_size,
            max_overflow=settings.database_max_overflow,
            pool_timeout=settings.database_pool_timeout_seconds,
            pool_pre_ping=True,  # transparently replace connections dropped by the server
            echo=settings.database_echo,
            connect_args={"timeout": settings.database_connect_timeout_seconds},
        )
        return cls(engine)

    async def ping(self) -> None:
        """Run ``SELECT 1``; raises if the database is unreachable.

        Callers bound the wait with ``asyncio.timeout(...)``.
        """
        async with self.engine.connect() as connection:
            await connection.execute(text("SELECT 1"))

    async def session(self) -> AsyncIterator[AsyncSession]:
        """Yield a session and always close it, rolling back on error."""
        async with self.session_factory() as session:
            try:
                yield session
            except BaseException:
                await session.rollback()
                raise

    async def dispose(self) -> None:
        await self.engine.dispose()


def get_database(request: Request) -> Database:
    """FastAPI dependency: the process-wide ``Database``."""
    database: Database = request.app.state.database
    return database


async def get_db_session(request: Request) -> AsyncIterator[AsyncSession]:
    """FastAPI dependency: one ``AsyncSession`` per request, cleaned up afterwards.

    Services call ``await session.commit()`` at the end of a unit of work; an
    exception before that rolls everything back.
    """
    async for session in get_database(request).session():
        yield session


DbSession = Annotated[AsyncSession, Depends(get_db_session)]
