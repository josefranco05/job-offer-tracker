"""How every command fails: a readable message on stderr and exit code 1."""

from __future__ import annotations

import asyncio
from collections.abc import Coroutine
from typing import Any, NoReturn

import typer
from sqlalchemy.exc import DBAPIError, OperationalError

EXIT_FAILURE = 1

# PostgreSQL's undefined_table and undefined_column: the code is newer than the database schema.
_SCHEMA_BEHIND = frozenset({"42P01", "42703"})


def fail(message: str) -> NoReturn:
    typer.echo(message, err=True)
    raise typer.Exit(code=EXIT_FAILURE)


def run_db[T](coro: Coroutine[Any, Any, T], *, private: bool = False) -> T:
    """Run a coroutine that uses the database; explain an unreachable one or an old schema.

    Other database errors are bugs and keep their traceback, unless ``private``: the traceback
    includes the statement's values, which for the tailor are CV text. Then only the error's name
    is shown.
    """
    try:
        return asyncio.run(coro)
    except OperationalError as exc:  # any failure to connect (db.engine.create_engine)
        cause = exc.driver_exception
        fail(
            f"Database unavailable ({str(cause) or type(cause).__name__}). "
            "Is Postgres running (`docker compose up -d`)?"
        )
    except DBAPIError as exc:
        cause = exc.driver_exception
        if getattr(cause, "sqlstate", None) in _SCHEMA_BEHIND:
            fail("The database schema is out of date. Run `uv run alembic upgrade head`.")
        if not private:
            raise
        fail(
            f"Database error ({type(cause).__name__}). If you just updated the code, run "
            "`uv run alembic upgrade head`."
        )
