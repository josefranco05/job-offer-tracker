"""Async engine and transactional sessions."""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)


def create_engine(database_url: str, *, connect_timeout: int = 10) -> AsyncEngine:
    # An explicit connect timeout: without it, psycopg's async connect to a closed port on
    # Windows can hang for a very long time.
    return create_async_engine(
        database_url, pool_pre_ping=True, connect_args={"connect_timeout": connect_timeout}
    )


@asynccontextmanager
async def session_scope(engine: AsyncEngine) -> AsyncIterator[AsyncSession]:
    """Transactional session: commits on success, rolls back on error."""
    factory = async_sessionmaker(engine, expire_on_commit=False)
    async with factory() as session, session.begin():
        yield session
