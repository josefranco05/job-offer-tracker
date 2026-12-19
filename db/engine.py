"""Async engine (asyncpg) and transactional sessions."""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import TYPE_CHECKING, Any

from sqlalchemy import event
from sqlalchemy.exc import OperationalError
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

if TYPE_CHECKING:
    from sqlalchemy.engine.interfaces import DBAPIConnection, Dialect
    from sqlalchemy.pool import ConnectionPoolEntry


def create_engine(database_url: str, *, connect_timeout: int = 10) -> AsyncEngine:
    """An engine for a ``postgresql+asyncpg://`` URL.

    Every failure to connect (server down, unknown host, wrong password or database name) raises
    ``sqlalchemy.exc.OperationalError``, so one ``except`` tells "can't reach the database" apart
    from everything else.
    """
    # asyncpg's own connect timeout is 60 s: too long to sit on a database that isn't running.
    engine = create_async_engine(
        database_url, pool_pre_ping=True, connect_args={"timeout": connect_timeout}
    )
    event.listen(engine.sync_engine, "do_connect", _connect)
    return engine


def _connect(
    dialect: Dialect,
    _record: ConnectionPoolEntry,
    cargs: tuple[Any, ...],
    cparams: dict[str, Any],
) -> DBAPIConnection:
    # DECISION: asyncpg lets network errors (refused, timed out, unknown host) through as a plain
    # OSError, and a refused login as a generic DBAPIError. Turning both into OperationalError here
    # keeps one rule for every component and CLI; catching OSError around a whole command instead
    # would also catch unrelated file errors (a cv.pdf open in a viewer, a missing config file).
    try:
        return dialect.connect(*cargs, **cparams)
    except (OSError, dialect.loaded_dbapi.Error) as exc:
        raise OperationalError(None, None, exc) from exc


@asynccontextmanager
async def session_scope(engine: AsyncEngine) -> AsyncIterator[AsyncSession]:
    """Transactional session: commits on success, rolls back on error."""
    factory = async_sessionmaker(engine, expire_on_commit=False)
    async with factory() as session, session.begin():
        yield session
