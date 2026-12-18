"""What is remembered about each host between runs, in the ``domains`` table: robots.txt, block
status and consecutive failed runs (finder/CLAUDE.md §3)."""

from __future__ import annotations

import logging
from collections.abc import Callable, Mapping
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncEngine

from db.engine import session_scope
from db.models import Domain
from web.fetch.fetcher import HostOutcome
from web.fetch.robots import StoredRobots

log = logging.getLogger(__name__)


class DomainState:
    """``RobotsStore`` plus block bookkeeping, backed by Postgres."""

    def __init__(self, engine: AsyncEngine, *, clock: Callable[[], datetime] | None = None) -> None:
        self._engine = engine
        self._now = clock or (lambda: datetime.now(UTC))

    async def _upsert(self, host: str, values: dict[str, Any]) -> None:
        statement = insert(Domain).values(domain=host, **values)
        async with session_scope(self._engine) as session:
            await session.execute(
                statement.on_conflict_do_update(index_elements=[Domain.domain], set_=values)
            )

    async def load_robots(self, host: str) -> StoredRobots | None:
        async with session_scope(self._engine) as session:
            row = await session.get(Domain, host)
        if row is None or row.robots_expires_at is None or row.robots_status_code is None:
            return None
        ttl = (row.robots_expires_at - self._now()).total_seconds()
        return StoredRobots(row.robots_status_code, row.robots_txt, ttl)

    async def save_robots(self, host: str, robots: StoredRobots, crawl_delay: float | None) -> None:
        now = self._now()
        await self._upsert(
            host,
            {
                "robots_txt": robots.text,
                "robots_status_code": robots.status,
                "robots_fetched_at": now,
                "robots_expires_at": now + timedelta(seconds=robots.ttl),
                "crawl_delay_seconds": crawl_delay,
                "updated_at": now,
            },
        )

    async def blocked_hosts(self) -> list[str]:
        async with session_scope(self._engine) as session:
            return list(
                await session.scalars(select(Domain.domain).where(Domain.status == "blocked"))
            )

    async def save_outcomes(
        self,
        outcomes: Mapping[str, HostOutcome],
        blocked: Mapping[str, str],
        *,
        block_after: int,
    ) -> None:
        """Record the run: block hosts that challenged us, count runs in which a host only failed.

        DECISION: unreachable hosts count as failed only if some other host answered, so three
        days without internet don't block everything.
        """
        now = self._now()
        online = any(o.answered for o in outcomes.values())
        for host, reason in blocked.items():
            if reason != "blocked_before":
                await self._block(host, reason, now)
        for host, outcome in outcomes.items():
            if host in blocked:
                continue
            async with session_scope(self._engine) as session:
                row = await session.get(Domain, host)
                failed_runs = row.consecutive_failed_runs if row else 0
            if outcome.answered:
                if failed_runs:
                    await self._upsert(host, {"consecutive_failed_runs": 0, "updated_at": now})
            elif outcome.refused or online:
                failed_runs += 1
                await self._upsert(
                    host, {"consecutive_failed_runs": failed_runs, "updated_at": now}
                )
                if failed_runs >= block_after:
                    await self._block(host, f"failed_{failed_runs}_runs", now)

    async def _block(self, host: str, reason: str, now: datetime) -> None:
        log.warning("domain blocked", extra={"host": host, "reason": reason, "stored": True})
        await self._upsert(
            host,
            {"status": "blocked", "block_reason": reason, "blocked_at": now, "updated_at": now},
        )
