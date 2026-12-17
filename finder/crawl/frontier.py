"""URL frontier in Postgres (CLAUDE.md §5, §7.2).

Rows survive between runs: a crawl that hits its page cap continues where it stopped, and pages come
due again at ``next_fetch_at``. ``claim`` uses ``FOR UPDATE SKIP LOCKED``, so several workers (or an
overlapping run) never take the same URL.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any, Literal

from sqlalchemy import and_, case, func, or_, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from finder.crawl.blocklist import Blocklist
from finder.crawl.classify import PageType
from finder.models.database import FrontierUrl

MAX_URL_CHARS = 2000
# A run that died leaves URLs `in_progress`; after this long they're taken again.
ABANDONED_AFTER = timedelta(hours=2)
OTHER_ROLE_INTERVAL = timedelta(days=30)


@dataclass(frozen=True)
class FoundUrl:
    url: str  # canonical
    depth: int
    priority: float
    discovered_from: str | None = None
    lastmod: datetime | None = None


async def enqueue(
    session: AsyncSession,
    site: str,
    found: Iterable[FoundUrl],
    *,
    blocklist: Blocklist,
    now: datetime,
) -> None:
    """Add URLs. A known one keeps its schedule, unless its sitemap says it changed since."""
    best: dict[str, FoundUrl] = {}
    for item in found:
        if len(item.url) > MAX_URL_CHARS or blocklist.is_blocked(item.url):
            continue
        if item.url not in best or item.priority > best[item.url].priority:
            best[item.url] = item
    if not best:
        return
    statement = insert(FrontierUrl).values(
        [
            {
                "url": item.url,
                "domain": site,
                "depth": item.depth,
                "priority": item.priority,
                "discovered_from": item.discovered_from,
                "sitemap_lastmod": item.lastmod,
                "next_fetch_at": now,
            }
            for item in best.values()
        ]
    )
    new = statement.excluded
    changed = and_(
        FrontierUrl.status.in_(("done", "failed")),
        new.sitemap_lastmod > FrontierUrl.last_fetched_at,
    )
    await session.execute(
        statement.on_conflict_do_update(
            index_elements=[FrontierUrl.url],
            set_={
                "depth": func.least(FrontierUrl.depth, new.depth),
                "priority": func.greatest(FrontierUrl.priority, new.priority),
                "sitemap_lastmod": func.coalesce(new.sitemap_lastmod, FrontierUrl.sitemap_lastmod),
                "status": case((changed, "pending"), else_=FrontierUrl.status),
                "next_fetch_at": case((changed, now), else_=FrontierUrl.next_fetch_at),
            },
        )
    )


async def drop(session: AsyncSession, urls: Iterable[str], *, now: datetime) -> None:
    """Take URLs off the queue: a listing says they're for other roles."""
    await session.execute(
        update(FrontierUrl)
        .where(FrontierUrl.url.in_(list(urls)), FrontierUrl.status == "pending")
        .values(
            status="skipped",
            skip_reason="other_role",
            next_fetch_at=now + OTHER_ROLE_INTERVAL,
            updated_at=now,
        )
    )


async def requeue_due(
    session: AsyncSession, site: str, *, now: datetime, everything: bool = False
) -> None:
    """Make pages whose time has come ``pending`` again. ``everything`` doesn't wait for pages
    that list jobs or that failed, only for postings."""
    due = FrontierUrl.next_fetch_at <= now
    if everything:
        due = or_(
            due, FrontierUrl.page_type.in_(("listing", "other")), FrontierUrl.status == "failed"
        )
    await session.execute(
        update(FrontierUrl)
        .where(
            FrontierUrl.domain == site,
            or_(
                and_(
                    FrontierUrl.status.in_(("done", "failed", "skipped")),
                    due,
                ),
                and_(
                    FrontierUrl.status == "in_progress",
                    FrontierUrl.updated_at <= now - ABANDONED_AFTER,
                ),
            ),
        )
        .values(
            status="pending",
            next_fetch_at=func.least(FrontierUrl.next_fetch_at, now),
            updated_at=now,
        )
    )


async def claim(
    session: AsyncSession, site: str, *, now: datetime, run_id: int, max_depth: int
) -> FrontierUrl | None:
    """Take the best pending URL of a site."""
    row = await session.scalar(
        select(FrontierUrl)
        .where(
            FrontierUrl.domain == site,
            FrontierUrl.status == "pending",
            FrontierUrl.next_fetch_at <= now,
            FrontierUrl.depth <= max_depth,
        )
        .order_by(FrontierUrl.priority.desc(), FrontierUrl.depth, FrontierUrl.id)
        .limit(1)
        .with_for_update(skip_locked=True)
    )
    if row is not None:
        row.status, row.last_run_id, row.updated_at = "in_progress", run_id, now
        row.attempts += 1
    return row


@dataclass
class Outcome:
    """What happened to a claimed URL."""

    status: Literal["done", "skipped", "failed"]
    retry_in: timedelta
    reason: str | None = None
    page_type: PageType | None = None
    http_status: int | None = None
    etag: str | None = None
    last_modified: str | None = None
    content_hash: str | None = None
    dated: bool = False  # states until when it's valid


async def finish(session: AsyncSession, url_id: int, outcome: Outcome, *, now: datetime) -> None:
    values: dict[str, Any] = {
        "status": outcome.status,
        "skip_reason": outcome.reason,
        "next_fetch_at": now + outcome.retry_in,
        "updated_at": now,
    }
    if outcome.http_status is not None:
        values |= {"http_status": outcome.http_status, "last_fetched_at": now}
    for name in ("page_type", "etag", "last_modified", "content_hash"):
        if (value := getattr(outcome, name)) is not None:
            values[name] = value
    await session.execute(update(FrontierUrl).where(FrontierUrl.id == url_id).values(values))
