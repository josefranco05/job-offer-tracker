from __future__ import annotations

import os
import socket
from collections.abc import AsyncIterator, Iterator
from pathlib import Path
from typing import Any

import pytest
from alembic.config import Config
from sqlalchemy import make_url, text
from sqlalchemy.ext.asyncio import AsyncEngine

from finder import aio
from finder.config import get_settings
from finder.models.database import create_engine

ROOT = Path(__file__).resolve().parent.parent
TEST_DATABASE_URL = os.environ.get(
    "FINDER_TEST_DATABASE_URL", "postgresql+psycopg://finder:finder@localhost:5433/finder_test"
)


@pytest.fixture(autouse=True)
def _isolated_settings(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """Tests never read the developer's .env or FINDER_* environment."""
    for key in list(os.environ):
        if key.startswith("FINDER_") and key != "FINDER_TEST_DATABASE_URL":
            monkeypatch.delenv(key)
    monkeypatch.chdir(ROOT / "tests")  # no .env here
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()


@pytest.fixture
def alembic_config() -> Config:
    cfg = Config(str(ROOT / "alembic.ini"))
    cfg.set_main_option("script_location", str(ROOT / "migrations"))
    cfg.attributes["configure_logger"] = False
    cfg.attributes["database_url"] = TEST_DATABASE_URL
    return cfg


def pytest_asyncio_loop_factories(config: pytest.Config, item: pytest.Item) -> dict[str, Any]:
    return {"loop": aio.loop_factory}


def _port_open(host: str, port: int) -> bool:
    try:
        with socket.create_connection((host, port), timeout=1):
            return True
    except OSError:
        return False


@pytest.fixture
async def db_engine() -> AsyncIterator[AsyncEngine]:
    """Engine on the test database.

    Skips only when nothing listens on the test DB port. If something answers, any error (wrong
    password, missing database, wrong server) fails the test instead of hiding a misconfiguration.
    """
    url = make_url(TEST_DATABASE_URL)
    host, port = url.host or "localhost", url.port or 5432
    if not _port_open(host, port):
        pytest.skip(f"PostgreSQL not listening on {host}:{port} (run `docker compose up -d`)")
    engine = create_engine(TEST_DATABASE_URL, connect_timeout=5)
    async with engine.connect() as conn:
        await conn.execute(text("SELECT 1"))
    yield engine
    await engine.dispose()
