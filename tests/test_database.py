from __future__ import annotations

import asyncio
import io
import re
from contextlib import redirect_stdout
from typing import Any, get_args

import pytest
from alembic import command
from alembic.autogenerate import compare_metadata
from alembic.config import Config
from alembic.migration import MigrationContext
from sqlalchemy import CheckConstraint, Connection, inspect, text
from sqlalchemy.exc import IntegrityError, OperationalError
from sqlalchemy.ext.asyncio import AsyncEngine

from db.engine import create_engine, session_scope
from db.models import Base, Domain, LlmCall
from schemas.offer import ExtractionMethod, Offer, RemoteType, SourceType, Verdict

EXPECTED_TABLES = {
    "offers",
    "frontier_urls",
    "domains",
    "companies",
    "ats_boards",
    "crawl_runs",
    "llm_calls",
    "offer_analyses",
    "tailored_cvs",
}


def _check_sql(table: str, name: str) -> str:
    for c in Base.metadata.tables[table].constraints:
        if isinstance(c, CheckConstraint) and c.name == f"ck_{table}_{name}":
            return str(c.sqltext)
    raise AssertionError(f"no check constraint {name} on {table}")


def test_all_tables_declared() -> None:
    assert set(Base.metadata.tables) == EXPECTED_TABLES


@pytest.mark.parametrize(
    ("column", "literal"),
    [
        ("source_type", SourceType),
        ("remote_type", RemoteType),
        ("extraction_method", ExtractionMethod),
        ("eligibility_verdict", Verdict),
    ],
)
def test_offer_check_constraints_follow_pydantic_literals(column: str, literal: Any) -> None:
    sql = _check_sql("offers", column)
    assert set(re.findall(r"'([^']+)'", sql)) == set(get_args(literal))


def test_offers_flat_columns_cover_offer_model() -> None:
    cols = set(Base.metadata.tables["offers"].c.keys())
    nested = {"salary", "eligibility"}
    for field in set(Offer.model_fields) - nested:
        assert field in cols, field
    assert {"salary_min", "salary_max", "salary_currency", "salary_period"} <= cols
    assert {
        "eligibility_verdict",
        "eligibility_confidence",
        "eligibility_regions",
        "eligibility_evidence",
        "eligibility_method",
    } <= cols


def test_offline_migration_creates_every_table_and_index(alembic_config: Config) -> None:
    buf = io.StringIO()
    with redirect_stdout(buf):
        command.upgrade(alembic_config, "head", sql=True)
    sql = buf.getvalue()
    for table in Base.metadata.sorted_tables:
        assert f"CREATE TABLE {table.name} (" in sql
        for index in table.indexes:
            assert f"INDEX {index.name} ON {table.name}" in sql


# --- Live database (skipped when Postgres isn't reachable) ---------------------------------


def _drift(conn: Connection) -> list[Any]:
    ctx = MigrationContext.configure(conn, opts={"compare_type": True})
    return list(compare_metadata(ctx, Base.metadata))


async def _reset(engine: AsyncEngine) -> None:
    async with engine.begin() as conn:
        await conn.execute(text("DROP SCHEMA public CASCADE"))
        await conn.execute(text("CREATE SCHEMA public"))


@pytest.mark.db
async def test_migration_matches_models_and_downgrades(
    db_engine: AsyncEngine, alembic_config: Config
) -> None:
    await _reset(db_engine)
    # Alembic env runs its own event loop; run it in a worker thread.
    await asyncio.to_thread(command.upgrade, alembic_config, "head")
    async with db_engine.connect() as conn:
        tables = await conn.run_sync(lambda c: set(inspect(c).get_table_names()))
        assert tables == EXPECTED_TABLES | {"alembic_version"}
        assert await conn.run_sync(_drift) == []

    await asyncio.to_thread(command.downgrade, alembic_config, "base")
    async with db_engine.connect() as conn:
        tables = await conn.run_sync(lambda c: set(inspect(c).get_table_names()))
        assert tables == {"alembic_version"}


@pytest.mark.db
async def test_check_constraint_enforced_in_db(
    db_engine: AsyncEngine, alembic_config: Config
) -> None:
    await _reset(db_engine)
    await asyncio.to_thread(command.upgrade, alembic_config, "head")
    async with session_scope(db_engine) as session:
        session.add(Domain(domain="example.com"))
    with pytest.raises(IntegrityError):
        async with session_scope(db_engine) as session:
            session.add(Domain(domain="bad.example", status="maybe"))
    async with db_engine.connect() as conn:
        row = (await conn.execute(text("SELECT status, js_required FROM domains"))).one()
        assert tuple(row) == ("active", False)


async def _connect_once(url: str) -> None:
    engine = create_engine(url, connect_timeout=1)
    try:
        async with engine.connect():
            pass
    finally:
        await engine.dispose()


async def test_unreachable_server_is_an_operational_error() -> None:
    with pytest.raises(OperationalError) as caught:
        await _connect_once("postgresql+asyncpg://x:y@127.0.0.1:1/none")
    assert isinstance(caught.value.driver_exception, OSError)


@pytest.mark.db
async def test_refused_login_is_an_operational_error(db_engine: AsyncEngine) -> None:
    url = db_engine.url.set(password="wrong").render_as_string(hide_password=False)
    with pytest.raises(OperationalError) as caught:
        await _connect_once(url)
    assert type(caught.value.driver_exception).__name__ == "InvalidPasswordError"


@pytest.mark.db
async def test_analyze_purpose_is_renamed_both_ways(
    db_engine: AsyncEngine, alembic_config: Config
) -> None:
    async def purposes() -> list[str]:
        async with db_engine.connect() as conn:
            return list(await conn.scalars(text("SELECT purpose FROM llm_calls ORDER BY id")))

    await _reset(db_engine)
    await asyncio.to_thread(command.upgrade, alembic_config, "head")
    async with session_scope(db_engine) as session:
        for purpose in ("analyze", "tailor_write"):
            session.add(LlmCall(purpose=purpose, model="m", mode="json", attempts=1, success=True))
    await asyncio.to_thread(command.downgrade, alembic_config, "0006")
    assert await purposes() == ["tailor_analyze", "tailor_write"]
    await asyncio.to_thread(command.upgrade, alembic_config, "head")
    assert await purposes() == ["analyze", "tailor_write"]
