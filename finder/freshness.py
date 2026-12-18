"""Closing offers that are gone (CLAUDE.md §7.8).

``poll-ats`` and ``crawl`` close what a board or site stops listing. That leaves:

- feed offers: feeds only show a recent window, so their pages are asked directly (404/410);
- offers nothing has confirmed for 45 days, whatever their source.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable
from datetime import datetime, timedelta

import httpx
from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncEngine

from db.engine import session_scope
from db.models import OfferRow
from finder.crawl.fetcher import Fetcher, FetchError, SkippedError
from finder.pipeline import BoardResult, PollReport, open_run
from finder.store import close_offer

log = logging.getLogger(__name__)

# Longer than any polling interval (30 days), so a board that is just not due yet isn't affected.
UNSEEN_LIMIT = timedelta(days=45)
CHECK_AFTER_UNSEEN = timedelta(days=2)
CHECK_INTERVAL = timedelta(days=3)
MAX_CHECKS = 200
# A Hacker News comment stays up after the job is filled, so asking proves nothing.
UNCHECKABLE_FEEDS = ("hackernews",)


async def refresh(
    engine: AsyncEngine,
    fetcher: Fetcher,
    *,
    max_checks: int = MAX_CHECKS,
    max_concurrency: int = 10,
    clock: Callable[[], datetime] | None = None,
) -> PollReport:
    async with open_run(
        engine, fetcher, kind="freshness", max_concurrency=max_concurrency, clock=clock
    ) as run:
        now = run.now()
        unseen = BoardResult(ats="freshness", slug="unseen")
        pages = BoardResult(ats="freshness", slug="feed-pages")
        run.report.boards = [unseen, pages]
        async with session_scope(engine) as session:
            stale = await session.scalars(
                select(OfferRow).where(
                    OfferRow.status == "open", OfferRow.last_seen < now - UNSEEN_LIMIT
                )
            )
            for row in stale:
                close_offer(row, now=now, reason="unseen")
                unseen.closed += 1

        # DECISION: only eligible offers are checked. Whether an offer nobody sees is still open
        # isn't worth a request; the 45-day rule gets it anyway.
        async with session_scope(engine) as session:
            due = list(
                await session.execute(
                    select(OfferRow.id, OfferRow.source_url)
                    .where(
                        OfferRow.status == "open",
                        OfferRow.eligibility_verdict == "eligible",
                        OfferRow.source_key.is_(None),
                        OfferRow.feed.is_not(None),
                        OfferRow.feed.not_in(UNCHECKABLE_FEEDS),
                        OfferRow.last_seen < now - CHECK_AFTER_UNSEEN,
                        or_(
                            OfferRow.last_checked_at.is_(None),
                            OfferRow.last_checked_at < now - CHECK_INTERVAL,
                        ),
                    )
                    .order_by(OfferRow.last_checked_at.nulls_first(), OfferRow.last_seen)
                    .limit(max_checks)
                )
            )

        async def check(offer_id: str, url: str) -> None:
            async with run.semaphore:
                try:
                    status = (await fetcher.get(url)).status_code
                except SkippedError:
                    status = None  # robots.txt or blocklist: the 45-day rule decides
                except FetchError:
                    return  # try again next run
            gone = status in (httpx.codes.NOT_FOUND, httpx.codes.GONE)
            async with session_scope(engine) as session:
                row = await session.get(OfferRow, offer_id)
                if row is None:
                    return
                row.last_checked_at = now
                if gone:
                    close_offer(row, now=now, reason=f"http_{status}")
                    pages.closed += 1

        await asyncio.gather(*(check(offer_id, url) for offer_id, url in due))
        run.results = {"pages_checked": len(due)}
    return run.report
