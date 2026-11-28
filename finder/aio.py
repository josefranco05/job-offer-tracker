"""Event-loop helpers.

psycopg's async mode can't run on Windows' default ``ProactorEventLoop``; it needs a selector loop.
Every entry point (CLI, Alembic, tests) creates its loop through ``loop_factory``.
"""

from __future__ import annotations

import asyncio
import selectors
import sys
from collections.abc import Coroutine
from typing import Any


def loop_factory() -> asyncio.AbstractEventLoop:
    if sys.platform == "win32":
        return asyncio.SelectorEventLoop(selectors.SelectSelector())
    return asyncio.new_event_loop()


def run[T](coro: Coroutine[Any, Any, T]) -> T:
    """``asyncio.run`` with a psycopg-compatible event loop on every platform."""
    return asyncio.run(coro, loop_factory=loop_factory)
